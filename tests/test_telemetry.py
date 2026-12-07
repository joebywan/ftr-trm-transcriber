"""Tests for the optional usage-telemetry phone-home.

Pure stdlib unittest. No network: urllib.request.urlopen is always mocked.
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

import telemetry


class BuildFingerprintTests(unittest.TestCase):
    def test_has_expected_keys(self) -> None:
        fp = telemetry.build_fingerprint(version="9.9")
        for key in ("ts", "user", "host", "domain", "machine", "os", "version"):
            self.assertIn(key, fp)

    def test_version_passed_through(self) -> None:
        self.assertEqual(telemetry.build_fingerprint(version="1.2.3")["version"], "1.2.3")

    def test_machine_is_hex_id(self) -> None:
        machine = telemetry.build_fingerprint()["machine"]
        self.assertEqual(len(machine), 12)
        int(machine, 16)  # raises if not hex


class MachineGuidTests(unittest.TestCase):
    """MachineGuid: Windows' per-install id from
    HKLM\\SOFTWARE\\Microsoft\\Cryptography. Read via an injectable winreg."""

    def _fake_winreg(self, value=None, error=None):
        reg = mock.Mock()
        reg.HKEY_LOCAL_MACHINE = "HKLM"
        reg.KEY_READ = 1
        reg.KEY_WOW64_64KEY = 256
        key = mock.MagicMock()
        key.__enter__.return_value = key
        if error is not None:
            reg.OpenKey.side_effect = error
        reg.OpenKey.return_value = key
        reg.QueryValueEx.return_value = (value, 1)
        return reg

    def test_reads_guid_from_registry(self) -> None:
        guid = "1f2e3d4c-5b6a-4978-8a9b-0c1d2e3f4a5b"
        reg = self._fake_winreg(value=guid)
        self.assertEqual(telemetry.read_machine_guid(reg), guid)
        args = reg.OpenKey.call_args[0]
        self.assertEqual(args[0], "HKLM")
        self.assertEqual(args[1], r"SOFTWARE\Microsoft\Cryptography")
        # 64-bit view, so a 32-bit Python still reads the real value.
        self.assertTrue(args[3] & reg.KEY_WOW64_64KEY)
        self.assertEqual(reg.QueryValueEx.call_args[0][1], "MachineGuid")

    def test_registry_error_gives_blank(self) -> None:
        reg = self._fake_winreg(error=OSError("access denied"))
        self.assertEqual(telemetry.read_machine_guid(reg), "")

    def test_no_winreg_gives_blank(self) -> None:
        # Not Windows (winreg missing) => blank, never raises.
        self.assertEqual(telemetry.read_machine_guid(None), "")

    def test_non_string_value_gives_blank(self) -> None:
        self.assertEqual(telemetry.read_machine_guid(self._fake_winreg(value=12345)), "")

    def test_fingerprint_includes_machine_guid(self) -> None:
        with mock.patch.object(telemetry, "read_machine_guid", return_value="abc-guid"):
            self.assertEqual(telemetry.build_fingerprint()["machine_guid"], "abc-guid")

    def test_fingerprint_blank_guid_off_windows(self) -> None:
        with mock.patch.object(telemetry, "_winreg", None):
            self.assertEqual(telemetry.build_fingerprint()["machine_guid"], "")


class PhoneHomeTests(unittest.TestCase):
    def test_empty_url_is_noop(self) -> None:
        with mock.patch("telemetry.urllib.request.urlopen") as urlopen:
            telemetry.phone_home(version="1.0", url="", blocking=True)
            urlopen.assert_not_called()

    def test_default_empty_url_is_noop(self) -> None:
        # Module default URL ships empty, so a bare call must not hit the network.
        with mock.patch.object(telemetry, "TELEMETRY_URL", ""):
            with mock.patch("telemetry.urllib.request.urlopen") as urlopen:
                telemetry.phone_home(version="1.0", blocking=True)
                urlopen.assert_not_called()

    def test_posts_json_fingerprint(self) -> None:
        with mock.patch("telemetry.urllib.request.urlopen") as urlopen:
            telemetry.phone_home(version="4.2", url="https://example.test/hook", blocking=True)
            urlopen.assert_called_once()
            req = urlopen.call_args.args[0]
            self.assertEqual(req.full_url, "https://example.test/hook")
            self.assertEqual(req.get_header("Content-type"), "application/json")
            payload = json.loads(req.data.decode("utf-8"))
            self.assertEqual(payload["version"], "4.2")
            for key in ("user", "host", "machine", "os"):
                self.assertIn(key, payload)

    def test_network_error_is_swallowed(self) -> None:
        with mock.patch("telemetry.urllib.request.urlopen", side_effect=OSError("boom")):
            # Must not raise even though the POST fails.
            telemetry.phone_home(version="1.0", url="https://example.test/hook", blocking=True)


class SendEventTests(unittest.TestCase):
    def test_merges_fingerprint_with_event_fields(self) -> None:
        with mock.patch("telemetry.urllib.request.urlopen") as urlopen:
            ok = telemetry.send_event(
                {"event": "run", "install_id": "abc", "words": 123, "audio_minutes": 2.5},
                version="4.2", url="https://example.test/hook", blocking=True,
            )
            self.assertTrue(ok)
            payload = json.loads(urlopen.call_args.args[0].data.decode("utf-8"))
            self.assertEqual(payload["event"], "run")
            self.assertEqual(payload["install_id"], "abc")
            self.assertEqual(payload["words"], 123)
            self.assertEqual(payload["version"], "4.2")
            self.assertIn("machine", payload)  # fingerprint still present

    def test_empty_url_returns_false_and_sends_nothing(self) -> None:
        with mock.patch("telemetry.urllib.request.urlopen") as urlopen:
            self.assertFalse(telemetry.send_event({"event": "run"}, url="", blocking=True))
            urlopen.assert_not_called()

    def test_failed_post_returns_false(self) -> None:
        with mock.patch("telemetry.urllib.request.urlopen", side_effect=OSError("boom")):
            ok = telemetry.send_event({"event": "run"}, url="https://example.test/hook", blocking=True)
            self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
