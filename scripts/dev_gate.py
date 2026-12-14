"""One-command offline quality gate: L0 hygiene, L1 unit, L2 virtual-game E2E, L2 real replay corpus.

Guarantees protected live files (config.json, logs/production_state.json,
logs/active_round.json, logs/analytics.sqlite3) are byte-identical before and after.
"""

import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple


ROOT = Path(__file__).resolve().parent.parent
PROTECTED_FILES = [
    ROOT / "config.json",
    ROOT / "logs" / "production_state.json",
    ROOT / "logs" / "active_round.json",
    ROOT / "logs" / "analytics.sqlite3",
]


def _snapshot_protected() -> Dict[str, Optional[Tuple[int, str]]]:
    snap: Dict[str, Optional[Tuple[int, str]]] = {}
    for path in PROTECTED_FILES:
        rel = str(path.relative_to(ROOT))
        if not path.exists():
            snap[rel] = None
        else:
            data = path.read_bytes()
            snap[rel] = (len(data), hashlib.sha256(data).hexdigest())
    return snap


def _run_stage(name: str, cmd: List[str], *, env_extra: Optional[Dict[str, str]] = None) -> Tuple[bool, float, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    if env_extra:
        env.update(env_extra)
    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    dt = time.perf_counter() - t0
    combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    ok = proc.returncode == 0
    # Extract summary line from unittest output if present
    summary = ""
    for line in reversed(combined.splitlines()):
        stripped = line.strip()
        if stripped.startswith("Ran ") or stripped in ("OK", "FAILED") or stripped.startswith("FAILED"):
            summary = f"{stripped} | {summary}".strip(" |")
            if stripped.startswith("Ran "):
                break
    status = "PASS" if ok else "FAIL"
    print(f"[{status}] {name:34s} {dt:6.2f}s  {summary}", flush=True)
    if not ok:
        tail = "\n".join(combined.splitlines()[-40:])
        print(tail, flush=True)
    return ok, dt, combined


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fast", action="store_true", help="Skip 8-session real replay corpus")
    parser.add_argument("--live-ocr", action="store_true", help="Force live RapidOCR during replay corpus")
    parser.add_argument("--ocr-provider", choices=("cpu", "dml"), default="dml",
                        help="RapidOCR provider when --live-ocr is enabled (default: dml)")
    args = parser.parse_args()

    py = sys.executable
    before = _snapshot_protected()
    t_total0 = time.perf_counter()
    results = []

    # L0: Static hygiene + git diff whitespace check
    results.append(_run_stage("L0 Repo hygiene & PS1 BOM/AST", [py, "-X", "utf8", "-m", "unittest", "tests.test_repo_hygiene"]))
    if (ROOT / ".git").exists():
        results.append(_run_stage("L0 Git diff --check", ["git", "diff", "--check"]))

    # L1: Unit tests (exclude E2E & replay corpus so each layer reports separately)
    unit_modules = sorted(
        f"tests.{p.stem}"
        for p in (ROOT / "tests").glob("test_*.py")
        if p.stem not in ("test_virtual_game_e2e", "test_replay_corpus", "test_repo_hygiene")
    )
    results.append(_run_stage(
        f"L1 Unit suite ({len(unit_modules)} files)",
        [py, "-X", "utf8", "-m", "unittest", *unit_modules],
    ))

    # L2a: Stateful Virtual Game E2E
    results.append(_run_stage(
        "L2a Virtual-Game E2E (10 flows)",
        [py, "-X", "utf8", "-m", "unittest", "tests.test_virtual_game_e2e"],
    ))

    # L2b: 8-Session 321-Frame Real Replay Corpus
    if not args.fast:
        env_extra = {}
        label = "L2b Real Replay Corpus (cached)"
        if args.live_ocr:
            env_extra["DELTA_REPLAY_LIVE_OCR"] = "1"
            env_extra["DELTA_OCR_PROVIDER"] = args.ocr_provider
            label = f"L2b Real Replay Corpus (LIVE {args.ocr_provider})"
        results.append(_run_stage(label, [py, "-X", "utf8", "-m", "unittest", "tests.test_replay_corpus"], env_extra=env_extra))

    after = _snapshot_protected()
    protected_ok = before == after
    if not protected_ok:
        print("[FAIL] Protected live files mutated during test run!", flush=True)
        for key in before:
            if before[key] != after[key]:
                print(f"  MUTATED: {key}: {before[key]} -> {after[key]}", flush=True)
    else:
        print(f"[PASS] Protected live-file SHA256 guard  (4 files unchanged)", flush=True)

    all_ok = protected_ok and all(ok for ok, _, _ in results)
    print(f"--- Dev gate finished in {time.perf_counter() - t_total0:.2f}s : {'ALL PASS' if all_ok else 'FAILED'} ---", flush=True)
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
