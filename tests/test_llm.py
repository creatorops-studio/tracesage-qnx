"""Tests for the Gemini LLM layer — offline fallback is the default path.

No network is used in these tests: the Gemini call is replaced with a
fake function, and the no-key path is exercised directly.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tracesage.findings import AnalysisResult, Finding  # noqa: E402
from tracesage.llm import build_prompt, explain_with_llm, parse_gemini_response  # noqa: E402


def sample_result():
    return AnalysisResult(
        source_file="run.txt", total_events=100, cpu_count=1,
        findings=[Finding(
            id="PI-001", type="priority-inversion", severity="high",
            title="Priority inversion", summary="high thread blocked 1840 us",
            metrics={"ready_wait_us": 1840},
            evidence=["low thread in THMUTEX"])],
    )


class TestLLM(unittest.TestCase):
    def test_no_key_falls_back_to_rule_based(self):
        result, mode, warnings = explain_with_llm(sample_result(), api_key=None)
        self.assertEqual(mode, "rule-based")
        self.assertTrue(warnings)
        self.assertEqual(result.findings[0].explanation_source, "rule-based")
        self.assertIn("1,840", result.findings[0].explanation)

    def test_fake_gemini_response_applies(self):
        def fake_call(prompt, key):
            self.assertIn("PI-001", prompt)
            self.assertIn("1840", prompt)
            return ('[{"id": "PI-001", "explanation": "Gemini says why.", '
                    '"fix": ["Do the Gemini fix."]}]')

        result, mode, warnings = explain_with_llm(
            sample_result(), api_key="fake-key", _call=fake_call)
        self.assertEqual(mode, "gemini")
        self.assertEqual(result.findings[0].explanation, "Gemini says why.")
        self.assertEqual(result.findings[0].fix, ["Do the Gemini fix."])
        self.assertEqual(result.findings[0].explanation_source, "gemini")

    def test_gemini_failure_falls_back(self):
        def failing_call(prompt, key):
            raise ConnectionError("network down")

        result, mode, warnings = explain_with_llm(
            sample_result(), api_key="fake-key", _call=failing_call)
        self.assertEqual(mode, "rule-based")
        self.assertTrue(warnings)
        self.assertTrue(result.findings[0].explanation)  # rule-based kept

    def test_garbage_response_falls_back(self):
        def garbage_call(prompt, key):
            return "not json at all"

        result, mode, _ = explain_with_llm(
            sample_result(), api_key="fake-key", _call=garbage_call)
        self.assertEqual(mode, "rule-based")

    def test_prompt_contains_no_raw_trace(self):
        # The prompt must be built from findings only: a marker that only
        # exists in raw trace text must never appear in it.
        result = sample_result()
        prompt = build_prompt(result)
        self.assertNotIn("TRACEPRINTER version", prompt)
        self.assertNotIn("t:0x", prompt)
        self.assertLessEqual(len(prompt), 12_000)

    def test_parse_handles_code_fences(self):
        parsed = parse_gemini_response(
            '```json\n[{"id": "X", "explanation": "e", "fix": ["f"]}]\n```')
        self.assertEqual(parsed["X"][0], "e")

    def test_parse_rejects_non_array(self):
        with self.assertRaises(ValueError):
            parse_gemini_response('{"id": "X"}')


if __name__ == "__main__":
    unittest.main()
