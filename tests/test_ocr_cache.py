import tempfile
import unittest
from pathlib import Path

from PIL import Image

from scripts.game_backend import use_backend
from scripts.ocr_cache import OcrCache, image_content_hash
from tests.replay_harness import FrameExhaustedError, ReplayBackend


class OcrCacheAndReplayHarnessTests(unittest.TestCase):
    def test_content_hash_and_file_index_cache_hits_and_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "cache.sqlite3"
            img_path = root / "frame.png"
            img = Image.new("RGB", (64, 32), (10, 20, 30))
            img.save(img_path)

            sample_items = [{"text": "特勤处", "score": 0.99, "box": {"x": 20, "y": 10, "left": 5, "top": 2, "right": 35, "bottom": 18, "width": 30, "height": 16}}]
            with OcrCache(db) as cache:
                digest = image_content_hash(img)
                self.assertIsNone(cache.get(digest))
                cache.put(digest, 64, 32, sample_items, provider="test")
                hit = cache.read_items(img, live_ocr=False, allow_fill=False)
                self.assertEqual(hit["items"], sample_items)

                # Populate file_index then hit via stat without needing allow_fill
                size1, res1 = cache.read_file_items(img_path, live_ocr=False, allow_fill=False)
                self.assertEqual(size1, (64, 32))
                self.assertEqual(res1["items"], sample_items)
                hits_before = cache.hits
                size2, res2 = cache.read_file_items(img_path, live_ocr=False, allow_fill=False)
                self.assertEqual(size2, (64, 32))
                self.assertEqual(res2["items"], sample_items)
                self.assertEqual(cache.hits, hits_before + 1)

                # Mutating the PNG invalidates file_index and raises KeyError when allow_fill=False
                Image.new("RGB", (64, 32), (200, 100, 50)).save(img_path)
                with self.assertRaises(KeyError):
                    cache.read_file_items(img_path, live_ocr=False, allow_fill=False)

    def test_replay_backend_tracks_frames_and_exhaustion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "cache.sqlite3"
            p1 = root / "f1.png"
            img = Image.new("RGB", (32, 32), (40, 40, 40))
            img.save(p1)
            with OcrCache(db) as cache:
                cache.put(image_content_hash(img), 32, 32, [], provider="test")
                rb = ReplayBackend([p1], cache=cache, live_ocr=False, allow_cache_fill=False)
                with use_backend(rb):
                    self.assertEqual(Path(rb.take_screenshot()), p1.resolve())
                    with self.assertRaises(FrameExhaustedError):
                        rb.take_screenshot()


if __name__ == "__main__":
    unittest.main()
