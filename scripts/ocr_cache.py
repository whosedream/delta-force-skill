"""Content-addressed SQLite cache for RapidOCR results on replay frames and crops.

Stored under ``logs/replay_ocr_cache/`` (gitignored) so account-bearing OCR text
never enters version control while offline replay tests execute in milliseconds.
"""

import argparse
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from PIL import Image

from scripts.app_paths import app_root

ROOT_DIR = app_root()
DEFAULT_CACHE_PATH = ROOT_DIR / "logs" / "replay_ocr_cache" / "ocr_cache.sqlite3"


def image_content_hash(image: Image.Image) -> str:
    rgb = image.convert("RGB")
    hasher = hashlib.sha256()
    hasher.update(f"{rgb.width}x{rgb.height}:RGB:".encode("ascii"))
    hasher.update(rgb.tobytes())
    return hasher.hexdigest()


class OcrCache:
    def __init__(self, db_path: Path = DEFAULT_CACHE_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ocr_entries (
                content_hash TEXT PRIMARY KEY,
                width INTEGER NOT NULL,
                height INTEGER NOT NULL,
                items_json TEXT NOT NULL,
                provider TEXT,
                created_at REAL NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS file_index (
                rel_path TEXT PRIMARY KEY,
                file_size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                width INTEGER NOT NULL,
                height INTEGER NOT NULL,
                content_hash TEXT NOT NULL
            )
            """
        )
        self._conn.commit()
        self.hits = 0
        self.misses = 0

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "OcrCache":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def get(self, content_hash: str) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT items_json FROM ocr_entries WHERE content_hash = ?",
            (content_hash,),
        ).fetchone()
        if row is None:
            self.misses += 1
            return None
        self.hits += 1
        items = json.loads(row[0])
        return {"success": bool(items), "items": items, "engine": "rapidocr"}

    def put(self, content_hash: str, width: int, height: int, items: List[Dict[str, Any]], provider: str = "rapidocr") -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO ocr_entries (content_hash, width, height, items_json, provider, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (content_hash, int(width), int(height), json.dumps(items, ensure_ascii=False), provider, time.time()),
        )
        self._conn.commit()

    def count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM ocr_entries").fetchone()
        return int(row[0]) if row else 0

    def read_items(
        self,
        image: Image.Image,
        *,
        live_ocr: bool = False,
        allow_fill: bool = True,
    ) -> Dict[str, Any]:
        digest = image_content_hash(image)
        if not live_ocr:
            cached = self.get(digest)
            if cached is not None:
                return cached
            if not allow_fill:
                raise KeyError(f"OCR cache miss for {image.size} hash={digest[:12]} (run warm-up or set allow_fill=True)")

        # Bypass current_backend to invoke the actual RapidOCR engine directly.
        from scripts.rapidocr_reader import _box_to_rect, _get_engine
        import numpy as np

        rgb = image.convert("RGB")
        engine = _get_engine()
        output = engine(np.array(rgb), use_cls=False)
        raw_txts = getattr(output, "txts", None)
        raw_scores = getattr(output, "scores", None)
        raw_boxes = getattr(output, "boxes", None)
        txts = list(raw_txts) if raw_txts is not None else []
        scores = list(raw_scores) if raw_scores is not None else []
        boxes = list(raw_boxes) if raw_boxes is not None else []
        items: List[Dict[str, Any]] = []
        for index, text in enumerate(txts):
            box = boxes[index] if index < len(boxes) else [[0, 0], [0, 0], [0, 0], [0, 0]]
            score = float(scores[index]) if index < len(scores) else None
            items.append({"text": text, "score": score, "box": _box_to_rect(box)})
        provider = os.environ.get("DELTA_OCR_PROVIDER", "cpu")
        self.put(digest, rgb.width, rgb.height, items, provider=provider)
        return {"success": bool(items), "items": items, "engine": "rapidocr"}

    def read_file_items(
        self,
        path: Path,
        *,
        live_ocr: bool = False,
        allow_fill: bool = True,
    ) -> tuple:
        """Fast full-frame lookup indexed by (rel_path, size, mtime_ns) to avoid PNG decode."""
        resolved = Path(path).resolve()
        try:
            rel = str(resolved.relative_to(ROOT_DIR))
        except ValueError:
            rel = str(resolved)
        stat = resolved.stat()
        if not live_ocr:
            row = self._conn.execute(
                "SELECT width, height, content_hash FROM file_index WHERE rel_path = ? AND file_size = ? AND mtime_ns = ?",
                (rel, stat.st_size, stat.st_mtime_ns),
            ).fetchone()
            if row is not None:
                cached = self.get(row[2])
                if cached is not None:
                    return (int(row[0]), int(row[1])), cached

        img = Image.open(resolved).convert("RGB")
        digest = image_content_hash(img)
        result = self.read_items(img, live_ocr=live_ocr, allow_fill=allow_fill)
        self._conn.execute(
            """
            INSERT OR REPLACE INTO file_index (rel_path, file_size, mtime_ns, width, height, content_hash)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (rel, stat.st_size, stat.st_mtime_ns, img.width, img.height, digest),
        )
        self._conn.commit()
        return img.size, result


def warm_replay_directory(
    replay_root: Path = ROOT_DIR / "logs" / "replay",
    cache_path: Path = DEFAULT_CACHE_PATH,
    *,
    force_live: bool = False,
) -> Dict[str, Any]:
    pngs = sorted(replay_root.rglob("*.png"))
    started = time.perf_counter()
    warmed = 0
    cached_hits = 0
    with OcrCache(cache_path) as cache:
        for index, path in enumerate(pngs, 1):
            img = Image.open(path).convert("RGB")
            before_misses = cache.misses
            cache.read_items(img, live_ocr=force_live, allow_fill=True)
            if force_live or cache.misses > before_misses:
                warmed += 1
            else:
                cached_hits += 1
            if index % 40 == 0 or index == len(pngs):
                elapsed = time.perf_counter() - started
                print(
                    f"[ocr_cache] {index}/{len(pngs)} frames (computed={warmed}, cached={cached_hits}, elapsed={elapsed:.1f}s)",
                    flush=True,
                )
        total_entries = cache.count()
    return {
        "frames": len(pngs),
        "computed": warmed,
        "cachedHits": cached_hits,
        "totalCacheEntries": total_entries,
        "elapsedSeconds": round(time.perf_counter() - started, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Warm or inspect the local RapidOCR replay cache.")
    parser.add_argument("--replay-root", type=Path, default=ROOT_DIR / "logs" / "replay")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE_PATH)
    parser.add_argument("--force", action="store_true", help="Re-run live RapidOCR even if cached")
    args = parser.parse_args()
    summary = warm_replay_directory(args.replay_root, args.cache, force_live=args.force)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
