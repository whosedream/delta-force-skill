"""Reusable replay backend backed by real captured screenshots and SQLite OCR cache."""

import os
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Union

from PIL import Image

from scripts.game_backend import GameBackend
from scripts.ocr_cache import DEFAULT_CACHE_PATH, OcrCache


class FrameExhaustedError(RuntimeError):
    """Raised when a replay flow requests more screenshots than provided."""


class ReplayBackend(GameBackend):
    """Feed real captured PNG frames to production code with cached or live RapidOCR."""

    def __init__(
        self,
        frames: Sequence[Union[str, Path]],
        *,
        cache: Optional[OcrCache] = None,
        cache_path: Path = DEFAULT_CACHE_PATH,
        live_ocr: Optional[bool] = None,
        allow_cache_fill: bool = True,
        on_exhausted: str = "raise",
        fail_after_frames: Optional[int] = None,
        fail_exception: Optional[Exception] = None,
        takeover_on_action_index: Optional[int] = None,
        on_capture: Optional[Callable[[int, Path], None]] = None,
    ):
        super().__init__()
        self.frames: List[Path] = [Path(p).resolve() for p in frames]
        self.index = 0
        self._owns_cache = cache is None
        self.cache = cache if cache is not None else OcrCache(cache_path)
        self.live_ocr = (
            os.environ.get("DELTA_REPLAY_LIVE_OCR", "").strip() in ("1", "true", "yes")
            if live_ocr is None
            else bool(live_ocr)
        )
        self.allow_cache_fill = allow_cache_fill
        self.on_exhausted = on_exhausted
        self.fail_after_frames = fail_after_frames
        self.fail_exception = fail_exception
        self.takeover_on_action_index = takeover_on_action_index
        self.on_capture = on_capture
        self.captured_frames: List[Path] = []
        self._input_actions = 0

    def close(self) -> None:
        if self._owns_cache:
            self.cache.close()

    def __enter__(self) -> "ReplayBackend":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    @property
    def remaining_frames(self) -> int:
        return max(0, len(self.frames) - self.index)

    def _check_takeover(self) -> None:
        if self.takeover_on_action_index is not None and self._input_actions >= self.takeover_on_action_index:
            from scripts.device_activity import UserActive
            raise UserActive("回放模拟外部接管")

    def assert_input_allowed(self) -> None:
        super().assert_input_allowed()
        self._check_takeover()

    def take_screenshot(self, window_title: str = "三角洲行动") -> str:
        if self.fail_after_frames is not None and self.index >= self.fail_after_frames:
            self.window_open = False
            raise (self.fail_exception or RuntimeError(f'Unable to capture window: "{window_title}"'))
        if self.index >= len(self.frames):
            if self.on_exhausted == "repeat_last" and self.frames:
                path = self.frames[-1]
            else:
                raise FrameExhaustedError(f"回放帧已耗尽（已消耗 {self.index}/{len(self.frames)} 帧）")
        else:
            path = self.frames[self.index]
            self.index += 1
        self.captured_frames.append(path)
        self.record("capture", frame=path.name, index=self.index - 1)
        if self.on_capture is not None:
            self.on_capture(self.index - 1, path)
        return str(path)

    def load_screenshot(self, path: str) -> Image.Image:
        return Image.open(path).convert("RGB")

    def read_rapidocr_items(self, screenshot: Image.Image) -> Dict[str, Any]:
        result = self.cache.read_items(
            screenshot,
            live_ocr=self.live_ocr,
            allow_fill=self.allow_cache_fill,
        )
        self.record("ocr", size=list(screenshot.size), count=len(result.get("items", [])))
        return result

    def click(self, x: int, y: int, window_title: str, background: bool = False) -> bool:
        self._input_actions += 1
        return super().click(x, y, window_title, background=background)

    def scroll(self, x: int, y: int, window_title: str, wheel_delta: int = -720, background: bool = False) -> bool:
        self._input_actions += 1
        return super().scroll(x, y, window_title, wheel_delta=wheel_delta, background=background)

    def press_key(self, key_name: str, delay_ms: int = 100, hwnd: Optional[int] = None) -> bool:
        self._input_actions += 1
        return super().press_key(key_name, delay_ms=delay_ms, hwnd=hwnd)

    def keys_pressed(self) -> List[str]:
        return [a["key"] for a in self.actions if a["kind"] == "press_key"]

    def clicks_made(self) -> List[tuple]:
        return [(a["x"], a["y"]) for a in self.actions if a["kind"] == "click"]

    def scrolls_made(self) -> List[int]:
        return [a["wheel_delta"] for a in self.actions if a["kind"] == "scroll"]


def list_replay_sessions(replay_root: Path) -> Dict[str, List[Path]]:
    if not replay_root.exists():
        return {}
    return {
        folder.name: sorted(folder.glob("*.png"))
        for folder in sorted(replay_root.iterdir())
        if folder.is_dir() and any(folder.glob("*.png"))
    }
