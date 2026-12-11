"""Tests for the traceprinter text parser (build agent 1).

Covers: header parsing, event lines with/without priority (QA Q1),
continuation lines (QA Q4), malformed-line tolerance, timestamp
conversion, empty input.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tracesage.parser import parse_text  # noqa: E402

HEADER = """TRACEPRINTER version 1.02
-- HEADER FILE INFORMATION --
TRACE_SYSNAME:: QNX
TRACE_SYS_RELEASE:: 8.0.0
TRACE_CYCLES_PER_SEC: 1000000000
TRACE_CPU_NUM: 2
-- KERNEL EVENTS --
"""

WIDE_EVENTS = """t:0x00001000 CPU:00 THREAD :THCREATE  pid:3 tid:2 priority:20 policy:8
t:0x00002000 CPU:00 THREAD :THREADY   pid:3 tid:2 priority:20 policy:8
t:0x00003000 CPU:00 THREAD :THRUNNING pid:3 tid:2 priority:20 policy:8
t:0x00004000 CPU:00 THREAD :THSTOPPED pid:3 tid:2 priority:20 policy:8
t:0x00005000 CPU:00 PROCESS :PROCCREATE_NAME ppid:1 pid:3 name:control
t:0x00006000 CPU:01 INT_ENTR :7 int:7
t:0x00007000 CPU:01 INT_EXIT :7 int:7
"""


class TestHeader(unittest.TestCase):
    def test_header_values(self):
        data = parse_text(HEADER + WIDE_EVENTS)
        self.assertEqual(data.version, "1.02")
        self.assertEqual(data.cycles_per_sec, 1_000_000_000)
        self.assertEqual(data.cpu_count, 2)
        self.assertEqual(data.header["TRACE_SYSNAME"], "QNX")
        self.assertEqual(data.header["TRACE_SYS_RELEASE"], "8.0.0")

    def test_version_is_recorded_not_hardcoded(self):
        data = parse_text(HEADER.replace("1.02", "9.99") + WIDE_EVENTS)
        self.assertEqual(data.version, "9.99")
        self.assertEqual(len(data.events), 7)

    def test_events_parsed(self):
        data = parse_text(HEADER + WIDE_EVENTS)
        self.assertEqual(len(data.events), 7)
        first = data.events[0]
        self.assertEqual((first.cls, first.event), ("THREAD", "THCREATE"))
        self.assertEqual((first.pid, first.tid), (3, 2))
        self.assertEqual(first.priority, 20)
        self.assertEqual(first.cpu, 0)

    def test_timestamps_in_seconds(self):
        data = parse_text(HEADER + WIDE_EVENTS)
        # cycles_per_sec = 1e9, so 0x1000 cycles = 4096 ns from first event.
        self.assertAlmostEqual(data.events[0].time_sec, 0.0)
        self.assertAlmostEqual(data.events[1].time_sec, 4096e-9)
        self.assertAlmostEqual(data.duration_sec, (0x7000 - 0x1000) * 1e-9)

    def test_has_priority_true_for_wide_mode(self):
        self.assertTrue(parse_text(HEADER + WIDE_EVENTS).has_priority)


class TestNoPriority(unittest.TestCase):
    """QA Q1: a trace captured without -w must still parse."""

    NARROW = HEADER + (
        "t:0x00001000 CPU:00 THREAD :THRUNNING pid:1 tid:3\n"
        "t:0x00002000 CPU:00 THREAD :THSTOPPED pid:1 tid:3\n"
    )

    def test_parses_without_priority(self):
        data = parse_text(self.NARROW)
        self.assertEqual(len(data.events), 2)
        self.assertIsNone(data.events[0].priority)
        self.assertFalse(data.has_priority)
        self.assertEqual(data.skipped_lines, 0)


class TestTolerance(unittest.TestCase):
    def test_malformed_lines_skipped_not_crash(self):
        text = HEADER + WIDE_EVENTS + (
            "this is not an event line\n"
            "t:zz CPU:00 THREAD :THREADY pid:1 tid:1\n"
            "\n"
        )
        data = parse_text(text)
        self.assertEqual(len(data.events), 7)
        self.assertGreaterEqual(data.skipped_lines, 2)
        self.assertTrue(data.warnings)

    def test_continuation_line_merged(self):
        # QA Q4: PROCCREATE_NAME parameters may arrive on a second line.
        text = HEADER + (
            "t:0x00001000 CPU:00 PROCESS :PROCCREATE_NAME ppid:1 pid:9\n"
            "    name:/proc/boot/myproc\n"
        )
        data = parse_text(text)
        self.assertEqual(len(data.events), 1)
        self.assertEqual(data.events[0].params.get("name"), "/proc/boot/myproc")
        self.assertEqual(data.events[0].params.get("pid"), "9")

    def test_empty_input(self):
        data = parse_text("")
        self.assertEqual(data.events, [])
        self.assertTrue(data.warnings)

    def test_missing_cycles_per_sec(self):
        text = HEADER.replace("TRACE_CYCLES_PER_SEC: 1000000000\n", "")
        data = parse_text(text + WIDE_EVENTS)
        self.assertIsNone(data.cycles_per_sec)
        self.assertIsNone(data.events[0].time_sec)

    def test_no_section_markers_still_parses_events(self):
        data = parse_text(WIDE_EVENTS)
        self.assertEqual(len(data.events), 7)


if __name__ == "__main__":
    unittest.main()
