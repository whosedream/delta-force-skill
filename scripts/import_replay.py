"""Inspect a captured replay session and warm its OCR cache for regression tests."""

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from scripts.games import delta_force as game
from scripts.ocr_cache import DEFAULT_CACHE_PATH, OcrCache


def summarize_session(session_dir: Path, cache: OcrCache, *, live_ocr: bool = False) -> list:
    rows = []
    for idx, path in enumerate(sorted(session_dir.glob("*.png"))):
        (w, h), ocr = cache.read_file_items(path, live_ocr=live_ocr, allow_fill=True)
        img = SimpleNamespace(width=w, height=h, size=(w, h))
        items = ocr["items"]
        screen = game.classify_navigation_screen(img, items)
        mode = game.inspect_mode_select(items, img.size)
        popup = game._detect_structural_popup_dismiss(img, items)
        rows.append({
            "index": idx,
            "frame": path.name,
            "size": list(img.size),
            "ocrCount": len(items),
            "screen": screen,
            "modeSelect": mode["state"] if mode else None,
            "popup": popup["reason"] if popup else None,
            "sampleTexts": [it["text"] for it in items[:6]],
        })
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session_dir", type=Path, help="Replay directory under logs/replay/<stamp>")
    parser.add_argument("--live-ocr", action="store_true", help="Force live RapidOCR instead of cache")
    parser.add_argument("--json-out", type=Path, help="Optional JSON report path")
    args = parser.parse_args()

    with OcrCache(DEFAULT_CACHE_PATH) as cache:
        rows = summarize_session(args.session_dir, cache, live_ocr=args.live_ocr)
    for r in rows:
        print(
            f"[{r['index']:02d}] {r['frame']} screen={r['screen']:12s} "
            f"mode={str(r['modeSelect']):13s} popup={str(r['popup']):18s} "
            f"ocr={r['ocrCount']:2d} {r['sampleTexts'][:4]}"
        )
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
