"""Tests for the CLI — exit codes, --demo, --findings-json, --llm off.

Runs the real CLI as a subprocess with PYTHONPATH=src so the tests
exercise the exact command a reviewer would run.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
ENV = dict(os.environ, PYTHONPATH=str(SRC))


def run_cli(*args, cwd=None):
    return subprocess.run(
        [sys.executable, "-m", "tracesage", *args],
        capture_output=True, text=True, env=ENV,
        cwd=cwd or ROOT, timeout=60)


class TestCLI(unittest.TestCase):
    def test_demo_produces_html_and_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.html"
            proc = run_cli("analyze", "--demo", "--output", str(out), "--llm", "off")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertTrue(out.is_file())
            html_doc = out.read_text()
            self.assertIn("PI-001", html_doc)
            self.assertIn("PTHREAD_PRIO_INHERIT", html_doc)

    def test_healthy_findings_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.html"
            proc = run_cli("analyze", "--findings-json",
                           str(ROOT / "examples" / "findings-healthy.json"),
                           "--output", str(out), "--llm", "off")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("No scheduling problems found", out.read_text())

    def test_mixed_findings_exit_1_and_json_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.html"
            jout = Path(tmp) / "findings.json"
            proc = run_cli("analyze", "--findings-json",
                           str(ROOT / "examples" / "findings-mixed.json"),
                           "--output", str(out), "--json-out", str(jout),
                           "--llm", "off")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            data = json.loads(jout.read_text())
            self.assertEqual(len(data["findings"]), 4)
            self.assertTrue(all(f["explanation"] for f in data["findings"]))

    def test_missing_trace_file_exit_2(self):
        proc = run_cli("analyze", "no-such-file.txt")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("not found", proc.stderr)

    def test_trace_without_analyzer_exit_2_with_clear_message(self):
        # Agent 1 has not built tracesage.analyzer yet: the CLI must say
        # so plainly instead of crashing or pretending to work.
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "run.txt"
            trace.write_text("TRACEPRINTER version 1.02\n")
            proc = run_cli("analyze", str(trace))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("analyzer", proc.stderr.lower())

    def test_explain_subcommand_offline(self):
        proc = run_cli("explain", "--findings-json",
                       str(ROOT / "examples" / "findings-priority-inversion.json"),
                       "--llm", "off")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("PI-001", proc.stdout)

    def test_write_failure_exit_2_no_traceback(self):
        # F8 (QA round 1): a failed output write (missing directory, full
        # disk) must exit 2 with a clear message — never crash with a
        # traceback, and never exit 1 (which means "issues found").
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "no-such-dir" / "report.html"
            proc = run_cli("analyze", "--demo", "--output", str(bad),
                           "--llm", "off")
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertIn("cannot write", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)

    def test_generate_write_failure_exit_2(self):
        # F8, same rule for `tracesage generate --output`.
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "no-such-dir" / "trace.txt"
            proc = run_cli("generate", "--scenario", "healthy",
                           "--output", str(bad))
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertIn("cannot write", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)

    def test_gemini_without_key_exit_2(self):
        env = dict(ENV)
        env.pop("GEMINI_API_KEY", None)
        env.pop("GOOGLE_API_KEY", None)
        proc = subprocess.run(
            [sys.executable, "-m", "tracesage", "analyze", "--demo",
             "--llm", "gemini"],
            capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("API key", proc.stderr)


if __name__ == "__main__":
    unittest.main()
