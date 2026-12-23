"""Unified executable entrypoint for DeltaForceHelper.exe (GUI panel + worker dispatch)."""

import os
import shutil
import sys
import traceback
from pathlib import Path

from scripts.app_paths import app_root, is_frozen, resource_root


def _configure_stdio() -> None:
    os.environ.setdefault("PYTHONUTF8", "1")
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except Exception:
                pass


def ensure_default_config(root: Path | None = None, resources: Path | None = None) -> Path:
    """Seed writable config.json from config.production.example.json on first launch."""
    target_root = root if root is not None else app_root()
    source_root = resources if resources is not None else resource_root()
    config_path = target_root / "config.json"
    if config_path.exists():
        return config_path
    for candidate in (target_root / "config.production.example.json", source_root / "config.production.example.json"):
        if candidate.exists():
            config_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate, config_path)
            return config_path
    return config_path


def dispatch_worker(worker_args: list[str]) -> int:
    """Dispatch control_panel worker invocations inside a frozen single-executable bundle."""
    if not worker_args:
        print("缺少 --worker 目标参数。", file=sys.stderr, flush=True)
        return 2
    target = worker_args[0]
    rest = worker_args[1:]
    try:
        if target == "automation.py":
            import automation
            sys.argv = ["automation.py", *rest]
            automation.main()
            return 0
        if target == "production.py":
            import production
            sys.argv = ["production.py", *rest]
            production.main()
            return 0
        if target == "sale_test.py":
            import sale_test
            sys.argv = ["sale_test.py", *rest]
            sale_test.main()
            return 0
        if target == "-m" and len(rest) >= 1 and rest[0] == "scripts.desktop_runtime":
            from scripts import desktop_runtime
            sys.argv = ["desktop_runtime.py", *rest[1:]]
            with desktop_runtime.operation_lock():
                desktop_runtime.main()
            return 0
        print(f"不支持的 worker 目标：{' '.join(worker_args)}", file=sys.stderr, flush=True)
        return 2
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr, flush=True)
        return 1
    except Exception:
        # Never let a GUI-subsystem PyInstaller worker pop a blocking unhandled-exception dialog.
        traceback.print_exc(file=sys.stderr)
        if sys.stderr is not None:
            sys.stderr.flush()
        return 1


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = list(sys.argv[1:] if argv is None else argv)
    os.environ.setdefault("DELTA_OCR_PROVIDER", "dml")
    if is_frozen():
        os.chdir(app_root())
    if len(args) >= 1 and args[0] == "--worker":
        return dispatch_worker(args[1:])
    ensure_default_config()
    import control_panel
    control_panel.main(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
