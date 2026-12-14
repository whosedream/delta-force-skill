"""Static repository hygiene checks enforcing PowerShell encoding and secret boundaries."""

import ast
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parent.parent


class RepoHygieneTests(unittest.TestCase):
    def test_powershell_scripts_with_non_ascii_have_utf8_bom_and_parse_cleanly(self):
        ps1_files = sorted(ROOT.glob("*.ps1"))
        self.assertTrue(ps1_files)
        for path in ps1_files:
            raw = path.read_bytes()
            has_non_ascii = any(b > 127 for b in raw)
            if has_non_ascii:
                self.assertTrue(
                    raw.startswith(b"\xef\xbb\xbf"),
                    f"{path.name} contains non-ASCII text without UTF-8 BOM (breaks Windows PowerShell 5.1)",
                )
        if shutil.which("powershell.exe"):
            cmd = (
                "foreach ($p in Get-ChildItem -LiteralPath '.' -Filter '*.ps1') { "
                "$t=$null; $e=$null; "
                "[void][System.Management.Automation.Language.Parser]::ParseFile($p.FullName,[ref]$t,[ref]$e); "
                "if ($e.Count -gt 0) { Write-Error \"$($p.Name): $($e[0].Message)\"; exit 1 } }"
            )
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", cmd],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_all_python_sources_parse_without_syntax_errors(self):
        for folder in (ROOT, ROOT / "scripts", ROOT / "scripts" / "games", ROOT / "tests"):
            for path in sorted(folder.glob("*.py")):
                source = path.read_text(encoding="utf-8")
                ast.parse(source, filename=str(path))

    def test_sensitive_and_runtime_files_are_never_tracked_by_git(self):
        if not (ROOT / ".git").exists() or not shutil.which("git"):
            self.skipTest("git repo not available")
        proc = subprocess.run(
            ["git", "ls-files"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0)
        tracked = proc.stdout.splitlines()
        forbidden_exact = {".env", "config.json"}
        forbidden_prefixes = ("logs/", "screenshots/")
        offenders = [
            f for f in tracked
            if f in forbidden_exact or f.startswith(forbidden_prefixes)
        ]
        self.assertEqual(offenders, [], f"Sensitive/runtime files tracked in git: {offenders}")


if __name__ == "__main__":
    unittest.main()
