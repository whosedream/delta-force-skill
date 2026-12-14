"""Reproducible RapidOCR speed & parity benchmark across CPU threads, DirectML, and ROI crops."""

import argparse
import json
import pathlib
import time
from typing import Dict, List, Tuple

import numpy as np
from PIL import Image
from rapidocr import RapidOCR


def _pick_frames(replay_root: pathlib.Path, limit: int) -> List[pathlib.Path]:
    sessions = sorted(d for d in replay_root.iterdir() if d.is_dir())
    chosen: List[pathlib.Path] = []
    for session in sessions:
        pngs = sorted(session.glob("*.png"))
        if not pngs:
            continue
        chosen.append(pngs[len(pngs) // 2])
        if len(pngs) >= 20:
            chosen.append(pngs[len(pngs) // 4])
    return chosen[:limit]


def _bench_engine(
    name: str,
    params: Dict,
    images: List[Tuple[str, np.ndarray]],
) -> Dict:
    t0 = time.perf_counter()
    engine = RapidOCR(params=params)
    init_s = time.perf_counter() - t0
    providers = {
        "det": engine.text_det.session.session.get_providers(),
        "rec": engine.text_rec.session.session.get_providers(),
    }
    w0 = time.perf_counter()
    _ = engine(images[0][1], use_cls=False)
    warm_s = time.perf_counter() - w0

    totals, dets, recs = [], [], []
    texts_by_frame = {}
    for label, arr in images:
        s0 = time.perf_counter()
        out = engine(arr, use_cls=False)
        totals.append(time.perf_counter() - s0)
        elapse = getattr(out, "elapse_list", None) or []
        if len(elapse) >= 3:
            dets.append(float(elapse[0] or 0.0))
            recs.append(float(elapse[2] or 0.0))
        texts_by_frame[label] = list(out.txts) if out.txts is not None else []
    return {
        "name": name,
        "providers": providers,
        "init_s": round(init_s, 3),
        "warm_s": round(warm_s, 3),
        "avg_s": round(sum(totals) / len(totals), 3),
        "det_avg_s": round(sum(dets) / len(dets), 3) if dets else None,
        "rec_avg_s": round(sum(recs) / len(recs), 3) if recs else None,
        "min_s": round(min(totals), 3),
        "max_s": round(max(totals), 3),
        "texts": texts_by_frame,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay-root", type=pathlib.Path, default=pathlib.Path("logs/replay"))
    parser.add_argument("--limit", type=int, default=6)
    parser.add_argument("--json-out", type=pathlib.Path)
    args = parser.parse_args()

    paths = _pick_frames(args.replay_root, args.limit)
    if not paths:
        raise SystemExit(f"No replay frames found under {args.replay_root}")

    full_images = [
        (f"{p.parent.name}/{p.name}", np.array(Image.open(p).convert("RGB")))
        for p in paths
    ]
    left45_images = [
        (label, arr[:, : int(arr.shape[1] * 0.45), :])
        for label, arr in full_images
    ]
    list_strip_images = [
        (label, arr[int(arr.shape[0] * 0.10) : int(arr.shape[0] * 0.95), : int(arr.shape[1] * 0.32), :])
        for label, arr in full_images
    ]

    variants = [
        ("cpu_2t_full", {"EngineConfig.onnxruntime.intra_op_num_threads": 2,
                         "EngineConfig.onnxruntime.inter_op_num_threads": 1}, full_images),
        ("cpu_4t_full", {"EngineConfig.onnxruntime.intra_op_num_threads": 4,
                         "EngineConfig.onnxruntime.inter_op_num_threads": 1}, full_images),
        ("dml_full", {"EngineConfig.onnxruntime.use_dml": True,
                      "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                      "EngineConfig.onnxruntime.inter_op_num_threads": 1}, full_images),
        ("cpu_4t_left45", {"EngineConfig.onnxruntime.intra_op_num_threads": 4,
                           "EngineConfig.onnxruntime.inter_op_num_threads": 1}, left45_images),
        ("cpu_4t_list_strip", {"EngineConfig.onnxruntime.intra_op_num_threads": 4,
                               "EngineConfig.onnxruntime.inter_op_num_threads": 1}, list_strip_images),
    ]

    summary = []
    baseline = None
    for name, params, imgs in variants:
        res = _bench_engine(name, params, imgs)
        if name == "cpu_2t_full":
            baseline = res
        parity = None
        if baseline is not None and name.endswith("_full") and name != "cpu_2t_full":
            exact = sum(res["texts"][k] == baseline["texts"][k] for k in baseline["texts"])
            parity = f"{exact}/{len(baseline['texts'])}"
        row = {k: v for k, v in res.items() if k != "texts"}
        if parity is not None:
            row["exact_text_parity"] = parity
        if baseline is not None:
            row["speedup_vs_cpu2t"] = round(baseline["avg_s"] / max(res["avg_s"], 1e-6), 2)
        summary.append(row)
        print(
            f"{name:18s} avg={row['avg_s']:.3f}s (det={row['det_avg_s']}s rec={row['rec_avg_s']}s) "
            f"min={row['min_s']:.3f}s max={row['max_s']:.3f}s speedup={row.get('speedup_vs_cpu2t')}x "
            f"parity={parity or '-'} ep={row['providers']['det'][0]}"
        )

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
