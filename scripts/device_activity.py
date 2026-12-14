"""Session-local idle detection; retain timestamps only, never key contents."""

import ctypes
from ctypes import wintypes as w
import threading
import time

import win32api
import win32con
import win32service
import win32ts
import pywintypes

from scripts.operation_control import require_permission

INPUT_TAG = 0x44465341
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


class ActivityMonitor:
    session_is_available = staticmethod(session_available)

    def __init__(self, idle_minutes, *, on_external_input=None, is_own_input=None):
        self.on_external_input = on_external_input
        self.is_own_input = is_own_input
        self.idle_seconds = idle_minutes * 60
        info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        idle = ((win32api.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000
        self.last_activity = time.monotonic() - idle
        self.ready = threading.Event()
        self.error = None
        self.was_unavailable = False
        self.thread = threading.Thread(target=self._listen, daemon=True)

    def observe(self, extra, *, own_control=False):
        # Other software/remote-control input also counts as device use.
        if extra != INPUT_TAG:
            self.last_activity = time.monotonic()
            if not own_control and self.on_external_input is not None:
                self.on_external_input()

    def observe_event(self, extra, point):
        if extra == INPUT_TAG:
            return
        try:
            own = bool(self.is_own_input and self.is_own_input(point))
        except (OSError, pywintypes.error) as exc:
            self.error = exc
            if self.on_external_input is not None:
                self.on_external_input()
            return  # The UI and require_idle surface the recorded listener error.
        self.observe(extra, own_control=own)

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
            raise UserActive(f'检测到设备使用，等待连续空闲 {self.idle_seconds // 60} 分钟。')

    def _listen(self):
        hooks = []
        try:
            self.thread_id = win32api.GetCurrentThreadId()
            @HOOKPROC
            def keyboard(code, message, pointer):
                if code >= 0:
                    self.observe_event(ctypes.cast(pointer, ctypes.POINTER(KEY_EVENT)).contents.extra, None)
                return user32.CallNextHookEx(None, code, message, pointer)
            @HOOKPROC
            def mouse(code, message, pointer):
                if code >= 0:
                    event = ctypes.cast(pointer, ctypes.POINTER(MOUSE_EVENT)).contents
                    self.observe_event(event.extra, (event.point.x, event.point.y))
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
