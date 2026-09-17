import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
from scripts import screenshot


class ScreenshotReadinessTests(unittest.TestCase):
    def test_black_cursor_frame_is_replaced_before_ocr(self):
        black = Image.new("RGB", (1920, 1080))
        ImageDraw.Draw(black).ellipse((950, 530, 975, 555), fill="white")
        visible = Image.new("RGB", (1920, 1080), (50, 50, 50))
        with patch.object(screenshot, "capture_window_by_title", side_effect=[black, visible]), \
             patch.object(screenshot, "save_screenshot", return_value="visible.png") as save, \
             patch.object(screenshot.time, "sleep"):
            self.assertEqual(screenshot.take_screenshot(), "visible.png")
            self.assertIs(save.call_args.args[0], visible)

    def test_persistent_black_frame_raises_instead_of_reaching_navigation(self):
        black = Image.new("RGB", (1920, 1080))
        with patch.object(screenshot, "capture_window_by_title", return_value=black) as capture, \
             patch.object(screenshot, "save_screenshot", return_value="black.png"), \
             patch.object(screenshot.time, "sleep"):
            with self.assertRaisesRegex(screenshot.ScreenshotNotReadyError, "black.png"):
                screenshot.take_screenshot()
            self.assertEqual(capture.call_count, 9)
