"""Injectable backend boundary for offline replay, virtual-game E2E, and OCR caching.

Live production leaves ``current_backend()`` as ``None`` so existing Win32/RapidOCR
execution and legacy ``unittest.mock.patch`` tests run unchanged.
"""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import patch

from PIL import Image


_ACTIVE_BACKEND: ContextVar[Optional["GameBackend"]] = ContextVar("delta_game_backend", default=None)


def current_backend() -> Optional["GameBackend"]:
    return _ACTIVE_BACKEND.get()


class _ClockProxy:
    """Module-scoped ``time`` proxy that avoids mutating stdlib ``time`` globally."""

    def __init__(self, backend: "GameBackend"):
        self._backend = backend

    def sleep(self, seconds: float) -> None:
        self._backend.sleep(seconds)

    def monotonic(self) -> float:
        return self._backend.monotonic()

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


class GameBackend:
    """Minimal hardware/OS/OCR boundary used by game automation flows."""

    use_virtual_clock: bool = True

    def __init__(self, *, width: int = 1920, height: int = 1080, hwnd: int = 0x10001, pid: int = 4242):
        self.width = width
        self.height = height
        self.hwnd = hwnd
        self.pid = pid
        self.window_open = True
        self.now_monotonic: float = 1000.0
        self.actions: List[Dict[str, Any]] = []

    def record(self, kind: str, **details: Any) -> None:
        self.actions.append({"t": round(self.now_monotonic, 3), "kind": kind, **details})

    # --- Clock ---
    def monotonic(self) -> float:
        return self.now_monotonic

    def sleep(self, seconds: float) -> None:
        delta = max(0.0, float(seconds))
        self.now_monotonic += delta
        self.record("sleep", seconds=delta)

    # --- Permission / deadline ---
    def assert_input_allowed(self) -> None:
        from scripts.round_runtime import require_time
        require_time()

    # --- Window & lifecycle ---
    def get_window_handle(self, window_title: str) -> Optional[int]:
        return self.hwnd if self.window_open else None

    def get_window_info(self, window_title: str) -> Optional[Dict[str, Any]]:
        if not self.window_open:
            return None
        return {
            "hwnd": self.hwnd,
            "title": window_title,
            "left": 0,
            "top": 0,
            "width": self.width,
            "height": self.height,
        }

    def activate_window(self, window_title: str) -> bool:
        self.assert_input_allowed()
        self.record("activate_window", window_title=window_title)
        return self.window_open

    def check_game_size(self) -> Dict[str, Any]:
        info = self.get_window_info("三角洲行动")
        if not info:
            raise RuntimeError("未找到游戏窗口。")
        return info

    def post_wm_close(self, hwnd: int) -> Dict[str, Any]:
        self.assert_input_allowed()
        self.record("wm_close", hwnd=hwnd)
        self.window_open = False
        return {"closed": True, "pid": self.pid}

    def visible_windows(self) -> List[Dict[str, Any]]:
        return [{"hwnd": self.hwnd, "title": "三角洲行动"}] if self.window_open else []

    def find_launcher_window(self, process_name: str) -> Optional[int]:
        return None

    def capture_launcher_hwnd(self, hwnd: int) -> Tuple[Optional[Image.Image], Optional[Tuple[int, int, int, int]]]:
        return None, None

    def click_launcher_client(self, hwnd: int, x: int, y: int) -> bool:
        self.assert_input_allowed()
        self.record("click_launcher", hwnd=hwnd, x=x, y=y)
        return True

    def launch_process(self, executable: str, cwd: str) -> None:
        self.assert_input_allowed()
        self.record("launch_process", executable=executable, cwd=cwd)

    # --- Screen & OCR ---
    def take_screenshot(self, window_title: str = "三角洲行动") -> str:
        raise NotImplementedError("Subclasses must implement take_screenshot()")

    def load_screenshot(self, path: str) -> Image.Image:
        return Image.open(path).convert("RGB")

    def read_rapidocr_items(self, screenshot: Image.Image) -> Dict[str, Any]:
        raise NotImplementedError("Subclasses must implement read_rapidocr_items()")

    # --- Input ---
    def click(self, x: int, y: int, window_title: str, background: bool = False) -> bool:
        self.assert_input_allowed()
        self.record("click", x=int(x), y=int(y), window_title=window_title, background=background)
        return True

    def right_click(
        self, x: int, y: int, window_title: Optional[str] = None, background: bool = False
    ) -> bool:
        self.assert_input_allowed()
        self.record("right_click", x=int(x), y=int(y), window_title=window_title, background=background)
        return True

    def scroll(
        self, x: int, y: int, window_title: str, wheel_delta: int = -720, background: bool = False
    ) -> bool:
        self.assert_input_allowed()
        self.record("scroll", x=int(x), y=int(y), window_title=window_title, wheel_delta=int(wheel_delta))
        return True

    def press_key(self, key_name: str, delay_ms: int = 100, hwnd: Optional[int] = None) -> bool:
        self.assert_input_allowed()
        self.record("press_key", key=key_name, delay_ms=delay_ms, hwnd=hwnd)
        return True

    def key_down(self, key_name: str, hwnd: Optional[int] = None) -> bool:
        self.assert_input_allowed()
        self.record("key_down", key=key_name, hwnd=hwnd)
        return True

    def key_up(self, key_name: str, hwnd: Optional[int] = None) -> bool:
        self.record("key_up", key=key_name, hwnd=hwnd)
        return True


@contextmanager
def use_backend(
    backend: GameBackend,
    *,
    isolate_state_dir: Optional[Path] = None,
    auto_temp_state: bool = True,
):
    """Route automation I/O, OCR, clock, and runtime state to ``backend`` cleanly."""
    import automation
    import production
    from scripts import analytics_db, auto_trade, click, desktop_runtime, keyboard, round_runtime, screenshot, window
    from scripts.games import delta_force as game

    token = _ACTIVE_BACKEND.set(backend)
    with ExitStack() as stack:
        state_root: Optional[Path] = None
        if isolate_state_dir is not None:
            state_root = Path(isolate_state_dir)
            state_root.mkdir(parents=True, exist_ok=True)
        elif auto_temp_state:
            state_root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="delta_backend_")))

        if state_root is not None:
            logs_dir = state_root / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            stack.enter_context(patch.object(game, "PRODUCTION_STATE_PATH", logs_dir / "production_state.json"))
            stack.enter_context(patch.object(round_runtime, "PATH", logs_dir / "active_round.json"))
            stack.enter_context(patch.object(analytics_db, "DB_PATH", logs_dir / "analytics.sqlite3"))
            stack.enter_context(patch.object(automation, "ROOT", state_root))
            stack.enter_context(patch.object(production, "ROOT", state_root))

        if backend.use_virtual_clock:
            proxy = _ClockProxy(backend)
            for mod in (game, desktop_runtime, auto_trade, production, automation,
                        round_runtime, screenshot, click, keyboard, window):
                if hasattr(mod, "time"):
                    stack.enter_context(patch.object(mod, "time", proxy))

        try:
            yield backend
        finally:
            _ACTIVE_BACKEND.reset(token)
