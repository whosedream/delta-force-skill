import tempfile
import unittest
from pathlib import Path

from PIL import Image

from scripts import click, desktop_runtime, keyboard, rapidocr_reader, round_runtime, screenshot, window
from scripts.game_backend import GameBackend, current_backend, use_backend
from scripts.games import delta_force as game


class DummyBackend(GameBackend):
    def __init__(self):
        super().__init__()
        self.frames = {}
        self.ocr_map = {}

    def take_screenshot(self, window_title: str = "三角洲行动") -> str:
        self.record("capture", window_title=window_title)
        return "virtual://frame0"

    def load_screenshot(self, path: str) -> Image.Image:
        return self.frames[path]

    def read_rapidocr_items(self, screenshot_img: Image.Image) -> dict:
        self.record("ocr", size=screenshot_img.size)
        return {"success": True, "items": list(self.ocr_map.get(screenshot_img.size, [])), "engine": "dummy"}


class GameBackendTests(unittest.TestCase):
    def test_live_default_is_none_and_context_restores(self):
        self.assertIsNone(current_backend())
        backend = DummyBackend()
        with use_backend(backend):
            self.assertIs(current_backend(), backend)
        self.assertIsNone(current_backend())

    def test_routes_io_ocr_window_clock_and_isolates_state(self):
        orig_prod_path = game.PRODUCTION_STATE_PATH
        orig_round_path = round_runtime.PATH
        backend = DummyBackend()
        backend.frames["virtual://frame0"] = Image.new("RGB", (1920, 1080), (20, 20, 20))
        backend.ocr_map[(1920, 1080)] = [{"text": "特勤处", "score": 0.99, "box": {"x": 1000, "y": 65, "left": 960, "top": 50, "right": 1040, "bottom": 80, "width": 80, "height": 30}}]

        with tempfile.TemporaryDirectory() as tmp, use_backend(backend, isolate_state_dir=Path(tmp)):
            self.assertNotEqual(game.PRODUCTION_STATE_PATH, orig_prod_path)
            self.assertNotEqual(round_runtime.PATH, orig_round_path)
            self.assertEqual(window.get_window_handle(game.WINDOW_TITLE), backend.hwnd)
            self.assertEqual(window.get_window_info(game.WINDOW_TITLE)["width"], 1920)
            self.assertTrue(window.activate_window(game.WINDOW_TITLE))
            self.assertEqual(desktop_runtime.check_game_size()["width"], 1920)

            path = screenshot.take_screenshot(game.WINDOW_TITLE)
            img = game._load_screenshot(path)
            with round_runtime.RoundSession(100000) as session:
                session.start()
                ocr = rapidocr_reader.read_rapidocr_items(img)
                self.assertEqual(ocr["items"][0]["text"], "特勤处")
                self.assertEqual(session.data["metrics"]["ocrCalls"], 1)
                self.assertTrue(click.click(500, 400, game.WINDOW_TITLE))
                self.assertTrue(click.scroll(500, 400, game.WINDOW_TITLE, wheel_delta=-720))
                self.assertTrue(keyboard.press_key("esc"))
                t0 = game.time.monotonic()
                game.time.sleep(2.5)
                self.assertAlmostEqual(game.time.monotonic() - t0, 2.5)
                self.assertAlmostEqual(session.elapsed(), 2.5)

        self.assertEqual(game.PRODUCTION_STATE_PATH, orig_prod_path)
        self.assertEqual(round_runtime.PATH, orig_round_path)
        kinds = [a["kind"] for a in backend.actions]
        self.assertEqual(kinds, ["activate_window", "capture", "ocr", "click", "scroll", "press_key", "sleep"])

    def test_virtual_clock_enforces_round_timeout(self):
        backend = DummyBackend()
        with use_backend(backend), round_runtime.RoundSession(100000) as session:
            session.start()
            game.time.sleep(301)
            with self.assertRaises(round_runtime.RoundTimeout):
                click.click(100, 100, game.WINDOW_TITLE)


if __name__ == "__main__":
    unittest.main()
