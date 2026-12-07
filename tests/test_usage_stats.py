"""Tests for usage_stats: word/minute counting and local ledger state.

Pure stdlib unittest. No network; audio probing is injected.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import usage_stats as us


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


class CountWordsTests(unittest.TestCase):
    def test_counts_merged_and_skips_blank_audio(self) -> None:
        with TemporaryDirectory() as d:
            stt = Path(d)
            _write_json(stt / "merged" / "sess_merged.json", {
                "segments": [
                    {"text": "hello there friend"},     # 3
                    {"text": "[BLANK_AUDIO]"},          # 0
                    {"text": "  one two  "},            # 2
                ]
            })
            self.assertEqual(us.count_words(stt), 5)

    def test_falls_back_to_transcripts_when_no_merged(self) -> None:
        with TemporaryDirectory() as d:
            stt = Path(d)
            _write_json(stt / "transcripts" / "ch01.json", {"segments": [{"text": "a b c"}]})
            _write_json(stt / "transcripts" / "ch02.json", {"segments": [{"text": "d e"}]})
            self.assertEqual(us.count_words(stt), 5)

    def test_ignores_postprocessed_and_missing(self) -> None:
        with TemporaryDirectory() as d:
            stt = Path(d)
            # No transcript files at all -> 0, no crash.
            self.assertEqual(us.count_words(stt), 0)


class AudioSecondsTests(unittest.TestCase):
    def test_returns_max_channel_duration(self) -> None:
        with TemporaryDirectory() as d:
            stt = Path(d)
            joined = stt / "audio" / "joined"
            joined.mkdir(parents=True)
            (joined / "ch01.flac").write_bytes(b"x")
            (joined / "ch02.flac").write_bytes(b"x")
            durations = {"ch01.flac": 100.0, "ch02.flac": 120.0}
            secs = us.audio_seconds(stt, lambda p: durations[Path(p).name])
            self.assertEqual(secs, 120.0)

    def test_zero_when_no_audio(self) -> None:
        with TemporaryDirectory() as d:
            self.assertEqual(us.audio_seconds(Path(d), lambda p: 999.0), 0.0)

    def test_tolerates_none_from_probe(self) -> None:
        with TemporaryDirectory() as d:
            stt = Path(d)
            joined = stt / "audio" / "joined"
            joined.mkdir(parents=True)
            (joined / "ch01.flac").write_bytes(b"x")
            self.assertEqual(us.audio_seconds(stt, lambda p: None), 0.0)


class StateTests(unittest.TestCase):
    def test_missing_state_is_empty(self) -> None:
        with TemporaryDirectory() as d:
            self.assertEqual(us.load_state(Path(d) / "nope.json"), {})

    def test_corrupt_state_is_empty(self) -> None:
        with TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text("{not json", encoding="utf-8")
            self.assertEqual(us.load_state(p), {})

    def test_save_load_roundtrip(self) -> None:
        with TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            us.save_state(p, {"run_seq": 3, "cum_words": 10})
            self.assertEqual(us.load_state(p)["run_seq"], 3)

    def test_install_id_is_stable(self) -> None:
        state: dict = {}
        first = us.ensure_install_id(state)
        self.assertTrue(first)
        self.assertEqual(us.ensure_install_id(state), first)


class LedgerTests(unittest.TestCase):
    def test_record_run_increments_and_accumulates(self) -> None:
        state: dict = {}
        e1 = us.record_run(state, words=100, seconds=120.0)
        self.assertEqual(e1["event"], "run")
        self.assertEqual(e1["run_seq"], 1)
        self.assertEqual(e1["words"], 100)
        self.assertEqual(e1["audio_minutes"], 2.0)
        self.assertEqual(e1["cum_words"], 100)
        self.assertTrue(e1["install_id"])
        e2 = us.record_run(state, words=50, seconds=30.0)
        self.assertEqual(e2["run_seq"], 2)
        self.assertEqual(e2["cum_words"], 150)
        self.assertEqual(e2["cum_minutes"], 2.5)
        self.assertEqual(e2["install_id"], e1["install_id"])

    def test_queue_and_take_pending(self) -> None:
        state: dict = {}
        us.queue_event(state, {"event": "run", "run_seq": 1})
        us.queue_event(state, {"event": "run", "run_seq": 2})
        taken = us.take_pending(state)
        self.assertEqual(len(taken), 2)
        self.assertEqual(us.take_pending(state), [])

    def test_launch_summary_reports_prior_totals(self) -> None:
        state = {"run_seq": 4, "cum_words": 900, "cum_seconds": 360.0}
        s = us.launch_summary(state)
        self.assertEqual(s["event"], "launch")
        self.assertEqual(s["run_seq"], 4)
        self.assertEqual(s["words"], 0)
        self.assertEqual(s["cum_words"], 900)
        self.assertEqual(s["cum_minutes"], 6.0)
        self.assertTrue(s["install_id"])


if __name__ == "__main__":
    unittest.main()
