"""Unit tests for frozen-EXE path resolution, worker dispatch, and first-run bootstrap."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_entry
import control_panel
from scripts import app_paths


class AppPackagingTests(unittest.TestCase):
    def test_app_paths_source_vs_frozen(self):
        repo_root = Path(__file__).resolve().parent.parent
        self.assertFalse(app_paths.is_frozen())
        self.assertEqual(app_paths.app_root(), repo_root)
        self.assertEqual(app_paths.resource_root(), repo_root)

        with patch.object(sys, "frozen", True, create=True), \
             patch.object(sys, "executable", str(Path("C:/Portable/DeltaForceHelper/DeltaForceHelper.exe"))), \
             patch.object(sys, "_MEIPASS", str(Path("C:/Portable/DeltaForceHelper/_internal")), create=True):
            self.assertTrue(app_paths.is_frozen())
            self.assertEqual(app_paths.app_root(), Path("C:/Portable/DeltaForceHelper").resolve())
            self.assertEqual(app_paths.resource_root(), Path("C:/Portable/DeltaForceHelper/_internal"))

    def test_build_worker_command_switches_cleanly_when_frozen(self):
        with patch.object(control_panel, "is_frozen", return_value=False):
            cmd = control_panel.build_worker_command(["automation.py", "--run"])
            self.assertEqual(cmd, [sys.executable, "-u", "-X", "utf8", "automation.py", "--run"])
        with patch.object(control_panel, "is_frozen", return_value=True):
            cmd = control_panel.build_worker_command(["automation.py", "--run"])
            self.assertEqual(cmd, [sys.executable, "--worker", "automation.py", "--run"])

    def test_ensure_default_config_seeds_once_without_overwriting(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            resources = Path(tmp) / "res"
            root.mkdir()
            resources.mkdir()
            (resources / "config.production.example.json").write_text('{"seeded": true}', encoding="utf-8")

            created = app_entry.ensure_default_config(root=root, resources=resources)
            self.assertEqual(created, root / "config.json")
            self.assertEqual(created.read_text(encoding="utf-8"), '{"seeded": true}')

            created.write_text('{"custom": 1}', encoding="utf-8")
            app_entry.ensure_default_config(root=root, resources=resources)
            self.assertEqual(created.read_text(encoding="utf-8"), '{"custom": 1}')

    def test_dispatch_worker_routes_all_four_panel_workers(self):
        with patch("automation.main") as auto_main:
            self.assertEqual(app_entry.dispatch_worker(["automation.py", "--preview-strategy"]), 0)
            auto_main.assert_called_once()
        with patch("production.main") as prod_main:
            self.assertEqual(app_entry.dispatch_worker(["production.py"]), 0)
            prod_main.assert_called_once()
        with patch("sale_test.main") as sale_main:
            self.assertEqual(app_entry.dispatch_worker(["sale_test.py"]), 0)
            sale_main.assert_called_once()
        with patch("scripts.desktop_runtime.operation_lock") as lock, \
             patch("scripts.desktop_runtime.main") as desk_main:
            self.assertEqual(app_entry.dispatch_worker(["-m", "scripts.desktop_runtime", "check"]), 0)
            lock.assert_called_once()
            desk_main.assert_called_once()
        self.assertEqual(app_entry.dispatch_worker(["unknown.py"]), 2)
        with patch("automation.main", side_effect=RuntimeError("boom")):
            self.assertEqual(app_entry.dispatch_worker(["automation.py"]), 1)


if __name__ == "__main__":
    unittest.main()
