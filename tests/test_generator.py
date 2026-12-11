"""Tests for the synthetic trace generator (build agent 1)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tracesage.generator import SCENARIOS, generate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ENV = dict(os.environ, PYTHONPATH=str(ROOT / "src"))


class TestGeneratorCLI(unittest.TestCase):
    """`tracesage generate` (wired into the CLI 4/12 — README uses it)."""

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "tracesage", *args],
            capture_output=True, text=True, env=ENV, cwd=ROOT, timeout=60)

    def test_generate_to_file_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "demo.txt"
            proc = self.run_cli("generate", "--scenario", "priority-inversion",
                                "--output", str(out))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("TRACE_SYNTHETIC_SCENARIO: priority-inversion",
                          out.read_text())

    def test_generate_to_stdout(self):
        proc = self.run_cli("generate", "--scenario", "healthy")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("TRACEPRINTER version", proc.stdout)

    def test_generate_unknown_scenario_exit_2(self):
        proc = self.run_cli("generate", "--scenario", "no-such-scenario")
        self.assertEqual(proc.returncode, 2)
from tracesage.parser import parse_text  # noqa: E402


class TestGenerator(unittest.TestCase):
    def test_all_scenarios_parse_cleanly(self):
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario):
                text = generate(scenario)
                data = parse_text(text)
                self.assertGreater(len(data.events), 10, scenario)
                self.assertEqual(data.skipped_lines, 0, scenario)
                self.assertTrue(data.has_priority, scenario)
                self.assertEqual(data.cycles_per_sec, 1_000_000_000)

    def test_deterministic(self):
        for scenario in SCENARIOS:
            self.assertEqual(generate(scenario), generate(scenario), scenario)

    def test_unknown_scenario(self):
        with self.assertRaises(ValueError):
            generate("no-such-scenario")

    def test_header_marks_synthetic(self):
        text = generate("healthy")
        self.assertIn("TRACE_SYNTHETIC_SCENARIO: healthy", text)
        self.assertIn("TRACE_TRACELOGGER_ARGS: -w -s 3 -f run.kev", text)

    def test_events_are_chronological(self):
        for scenario in SCENARIOS:
            cycles = [ev.cycles for ev in parse_text(generate(scenario)).events]
            self.assertEqual(cycles, sorted(cycles), scenario)


if __name__ == "__main__":
    unittest.main()
