"""Session-local idle detection; retain timestamps only, never key contents."""

import ctypes
from ctypes import wintypes as w
from datetime import datetime
import math
import threading
import time

import psutil
import win32api
import win32con
import win32gui
import win32process
import win32service
import win32ts
import pywintypes

from scripts.operation_control import require_permission

INPUT_TAG = 0x44465341
LLKHF_INJECTED = 0x10
LLKHF_LOWER_IL_INJECTED = 0x02
LLMHF_INJECTED = 0x01
LLMHF_LOWER_IL_INJECTED = 0x02
_MOUSE_BUTTON_MESSAGES = {
    0x0201, 0x0202,  # WM_LBUTTONDOWN / UP
    0x0204, 0x0205,  # WM_RBUTTONDOWN / UP
    0x0207, 0x0208,  # WM_MBUTTONDOWN / UP
    0x020B, 0x020C,  # WM_XBUTTONDOWN / UP
}
_MOUSE_WHEEL_MESSAGES = {0x020A, 0x020E}  # WM_MOUSEWHEEL / WM_MOUSEHWHEEL
GAME_CENTER_WARP_PROCESSES = frozenset({'deltaforceclient-win64-shipping.exe'})
GAME_CENTER_WARP_TOLERANCE_PX = 2.0
GAME_CENTER_WARP_MIN_DIST_PX = 20.0
_monitor = None
user32 = ctypes.WinDLL('user32', use_last_error=True)
HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, w.WPARAM, w.LPARAM)
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, w.HINSTANCE, w.DWORD]
user32.SetWindowsHookExW.restype = w.HANDLE
user32.CallNextHookEx.argtypes = [w.HANDLE, ctypes.c_int, w.WPARAM, w.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.UnhookWindowsHookEx.argtypes = [w.HANDLE]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [('cbSize', w.UINT), ('dwTime', w.DWORD)]


class KEY_EVENT(ctypes.Structure):
    _fields_ = [('vk', w.DWORD), ('scan', w.DWORD), ('flags', w.DWORD),
                ('time', w.DWORD), ('extra', ctypes.c_size_t)]


class MOUSE_EVENT(ctypes.Structure):
    _fields_ = [('point', w.POINT), ('data', w.DWORD), ('flags', w.DWORD),
                ('time', w.DWORD), ('extra', ctypes.c_size_t)]


class UserActive(RuntimeError):
    """No further game input may be sent until a new idle round starts."""


def session_available():
    state = win32ts.WTSQuerySessionInformation(None, win32ts.WTS_CURRENT_SESSION, win32ts.WTSConnectState)
    if state != win32ts.WTSActive:
        return False
    try:
        desktop = win32service.OpenInputDesktop(0, False, win32con.DESKTOP_READOBJECTS)
    except win32service.error as exc:
        if exc.winerror == 5:
            return False
        raise
    try:
        return win32service.GetUserObjectInformation(desktop, win32con.UOI_NAME).lower() == 'default'
    finally:
        desktop.CloseDesktop()


def assert_input_allowed():
    from scripts.game_backend import current_backend
    backend = current_backend()
    if backend is not None:
        backend.assert_input_allowed()
        return
    require_permission()
    from scripts.round_runtime import require_time
    require_time()
    if _monitor is not None:
        _monitor.require_idle()


def _classify_input_source(kind, message):
    if kind == 'keyboard':
        return 'keyboard'
    if kind == 'mouse':
        if message == 0x0200:
            return 'mouse_move'
        if message in _MOUSE_BUTTON_MESSAGES:
            return 'mouse_button'
        if message in _MOUSE_WHEEL_MESSAGES:
            return 'mouse_wheel'
        return 'mouse_other'
    return 'unknown'


def _process_name_for_hwnd(hwnd):
    if not hwnd:
        return None
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid:
            return None
        return psutil.Process(pid).name()
    except Exception:
        return None


def format_takeover_event(event):
    if not event:
        return ''
    parts = [f"source={event.get('source', 'unknown')}"]
    if event.get('injected') is not None:
        parts.append(f"injected={event['injected']}")
    delta = event.get('deltaPx')
    if isinstance(delta, dict):
        parts.append(f"delta=({delta.get('dx')},{delta.get('dy')},d={delta.get('dist')})")
    if event.get('extraHex') not in (None, '0x0'):
        parts.append(f"extra={event['extraHex']}")
    proc = event.get('targetProcess') or event.get('foregroundProcess')
    if proc:
        parts.append(f"proc={proc}")
    return ' '.join(parts)


class ActivityMonitor:
    session_is_available = staticmethod(session_available)

    def __init__(self, idle_minutes, *, on_external_input=None, is_own_input=None, on_ignored_event=None):
        self.on_external_input = on_external_input
        self.is_own_input = is_own_input
        self.on_ignored_event = on_ignored_event
        self.idle_seconds = idle_minutes * 60
        info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        idle = ((win32api.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000
        self.last_activity = time.monotonic() - idle
        self.ready = threading.Event()
        self.error = None
        self.was_unavailable = False
        self._last_mouse_point = None
        self.last_external_event = None
        self.last_ignored_event = None
        self.thread = threading.Thread(target=self._listen, daemon=True)

    def _is_zero_delta_injected_mouse_move(self, extra, kind, message, flags, delta_px):
        """Ignore synthetic 0-pixel WM_MOUSEMOVE heartbeats from OS/background apps."""
        return (
            extra == 0
            and kind == 'mouse'
            and message == 0x0200
            and flags is not None
            and bool(int(flags) & LLMHF_INJECTED)
            and isinstance(delta_px, dict)
            and delta_px.get('dx') == 0
            and delta_px.get('dy') == 0
        )

    def _match_game_center_warp(self, extra, kind, message, point, delta_px):
        """Return game process name only for single-step WM_MOUSEMOVE jumps onto the
        active game window's exact client center (e.g. Unreal SetCursorPos recenter).
        Fail-closed (returns None) on any mismatch or Win32 query error.
        """
        if (
            extra != 0
            or kind != 'mouse'
            or message != 0x0200
            or point is None
            or not isinstance(delta_px, dict)
            or float(delta_px.get('dist', 0.0)) < GAME_CENTER_WARP_MIN_DIST_PX
        ):
            return None
        try:
            fg_hwnd = win32gui.GetForegroundWindow()
            if not fg_hwnd:
                return None
            px, py = int(point[0]), int(point[1])
            target_hwnd = win32gui.WindowFromPoint((px, py))
            if not target_hwnd:
                return None
            if target_hwnd != fg_hwnd:
                root_hwnd = win32gui.GetAncestor(target_hwnd, win32con.GA_ROOT)
                if root_hwnd != fg_hwnd:
                    return None
            client_left, client_top = win32gui.ClientToScreen(fg_hwnd, (0, 0))
            _, _, client_w, client_h = win32gui.GetClientRect(fg_hwnd)
            if client_w <= 0 or client_h <= 0:
                return None
            cx = client_left + client_w / 2.0
            cy = client_top + client_h / 2.0
            if abs(px - cx) > GAME_CENTER_WARP_TOLERANCE_PX or abs(py - cy) > GAME_CENTER_WARP_TOLERANCE_PX:
                return None
            proc = _process_name_for_hwnd(fg_hwnd)
            if proc and proc.lower() in GAME_CENTER_WARP_PROCESSES:
                return proc
        except Exception:
            return None
        return None

    def observe(self, extra, *, own_control=False, event_meta=None):
        # Other software/remote-control input also counts as device use.
        if extra != INPUT_TAG:
            self.last_activity = time.monotonic()
            if not own_control:
                if event_meta is not None:
                    self.last_external_event = event_meta
                if self.on_external_input is not None:
                    self.on_external_input()

    def observe_event(self, extra, point, *, kind=None, message=None, flags=None):
        if extra == INPUT_TAG:
            if point is not None:
                self._last_mouse_point = point
            return
        delta_px = None
        if point is not None:
            if self._last_mouse_point is not None:
                dx = int(point[0]) - int(self._last_mouse_point[0])
                dy = int(point[1]) - int(self._last_mouse_point[1])
                delta_px = {'dx': dx, 'dy': dy, 'dist': round(math.hypot(dx, dy), 1)}
            self._last_mouse_point = point
        try:
            own = bool(self.is_own_input and self.is_own_input(point))
        except (OSError, pywintypes.error) as exc:
            self.error = exc
            if self.on_external_input is not None:
                self.on_external_input()
            return  # The UI and require_idle surface the recorded listener error.
        event_meta = None
        if not own and kind is not None:
            injected_mask = LLKHF_INJECTED if kind == 'keyboard' else LLMHF_INJECTED
            lower_il_mask = LLKHF_LOWER_IL_INJECTED if kind == 'keyboard' else LLMHF_LOWER_IL_INJECTED
            raw_flags = int(flags or 0)
            # Never store key codes, scan codes, or window titles.
            event_meta = {
                'at': datetime.now().isoformat(timespec='milliseconds'),
                'source': _classify_input_source(kind, message),
                'msgHex': hex(int(message)) if message is not None else None,
                'injected': bool(raw_flags & injected_mask) if flags is not None else None,
                'lowerIlInjected': bool(raw_flags & lower_il_mask) if flags is not None else None,
                'extraHex': hex(int(extra)),
                'point': [int(point[0]), int(point[1])] if point is not None else None,
                'deltaPx': delta_px,
            }
            if self._is_zero_delta_injected_mouse_move(extra, kind, message, flags, delta_px):
                ignored = {**event_meta, 'ignoredReason': 'zero_delta_injected_move'}
                self.last_ignored_event = ignored
                if self.on_ignored_event is not None:
                    self.on_ignored_event(ignored)
                return
            warp_proc = self._match_game_center_warp(extra, kind, message, point, delta_px)
            if warp_proc is not None:
                ignored = {
                    **event_meta,
                    'ignoredReason': 'game_center_warp',
                    'foregroundProcess': warp_proc,
                    'targetProcess': warp_proc,
                }
                self.last_ignored_event = ignored
                if self.on_ignored_event is not None:
                    self.on_ignored_event(ignored)
                return
        self.observe(extra, own_control=own, event_meta=event_meta)

    def describe_last_external_event(self):
        """Enrich the most recent external event with process basenames outside the hook."""
        if not self.last_external_event:
            return None
        snapshot = dict(self.last_external_event)
        try:
            fg_hwnd = win32gui.GetForegroundWindow()
        except Exception:
            fg_hwnd = 0
        point = snapshot.get('point')
        target_hwnd = fg_hwnd
        if point is not None:
            try:
                target_hwnd = win32gui.WindowFromPoint((int(point[0]), int(point[1]))) or fg_hwnd
            except Exception:
                target_hwnd = fg_hwnd
        snapshot['foregroundProcess'] = _process_name_for_hwnd(fg_hwnd)
        snapshot['targetProcess'] = _process_name_for_hwnd(target_hwnd)
        return snapshot

    def require_idle(self):
        if self.error is not None:
            raise self.error
        if not session_available():
            self.was_unavailable = True
            raise UserActive('桌面已锁定、断开或处于安全桌面，延后操作。')
        if self.was_unavailable:
            self.last_activity = time.monotonic()
            self.was_unavailable = False
        if time.monotonic() - self.last_activity < self.idle_seconds:
            wait_min = max(1, int(math.ceil(self.idle_seconds / 60)))
            raise UserActive(f'检测到你正在使用电脑，将在连续空闲 {wait_min} 分钟后自动开始。')

    def _listen(self):
        hooks = []
        try:
            self.thread_id = win32api.GetCurrentThreadId()
            if self._last_mouse_point is None:
                try:
                    self._last_mouse_point = win32api.GetCursorPos()
                except Exception:
                    pass
            @HOOKPROC
            def keyboard(code, message, pointer):
                if code >= 0:
                    event = ctypes.cast(pointer, ctypes.POINTER(KEY_EVENT)).contents
                    self.observe_event(event.extra, None, kind='keyboard', message=message, flags=event.flags)
                return user32.CallNextHookEx(None, code, message, pointer)
            @HOOKPROC
            def mouse(code, message, pointer):
                if code >= 0:
                    event = ctypes.cast(pointer, ctypes.POINTER(MOUSE_EVENT)).contents
                    self.observe_event(event.extra, (event.point.x, event.point.y),
                                       kind='mouse', message=message, flags=event.flags)
                return user32.CallNextHookEx(None, code, message, pointer)
            for kind, callback in ((13, keyboard), (14, mouse)):
                handle = user32.SetWindowsHookExW(kind, callback, win32api.GetModuleHandle(None), 0)
                if not handle:
                    raise ctypes.WinError(ctypes.get_last_error())
                hooks.append(handle)
            self.ready.set()
            message = w.MSG()
            while True:
                status = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if status == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                if status == 0:
                    break
        except OSError as exc:
            self.error = exc
        finally:
            for handle in hooks:
                if not user32.UnhookWindowsHookEx(handle):
                    self.error = ctypes.WinError(ctypes.get_last_error())
            self.ready.set()

    def __enter__(self):
        global _monitor
        self.thread.start()
        if not self.ready.wait(5):
            raise TimeoutError('设备状态监听启动超时。')
        if self.error is not None:
            raise self.error
        _monitor = self
        return self

    def __exit__(self, *args):
        global _monitor
        _monitor = None
        if not user32.PostThreadMessageW(self.thread_id, win32con.WM_QUIT, 0, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        self.thread.join(5)
        if self.thread.is_alive():
            raise TimeoutError('设备状态监听停止超时。')
        if self.error is not None:
            raise self.error
