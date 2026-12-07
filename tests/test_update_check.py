"""Tests for the GitHub release update check.

Pure stdlib unittest. No network: the HTTP getter is always injected/mocked.
"""
from __future__ import annotations

import json
import unittest
from unittest import mock

import update_check as uc


class ParseVersionTests(unittest.TestCase):
    def test_strips_leading_v(self) -> None:
        self.assertEqual(uc.parse_version("v1.2.3"), (1, 2, 3))

    def test_plain_numbers(self) -> None:
        self.assertEqual(uc.parse_version("1.0"), (1, 0))

    def test_non_numeric_is_empty(self) -> None:
        self.assertEqual(uc.parse_version("nightly"), ())
        self.assertEqual(uc.parse_version(""), ())


class IsNewerTests(unittest.TestCase):
    def test_higher_patch_is_newer(self) -> None:
        self.assertTrue(uc.is_newer("1.0.1", "1.0.0"))

    def test_higher_minor_is_newer(self) -> None:
        self.assertTrue(uc.is_newer("1.2.0", "1.1.9"))

    def test_equal_is_not_newer(self) -> None:
        self.assertFalse(uc.is_newer("1.0.0", "1.0.0"))

    def test_shorter_equal_is_not_newer(self) -> None:
        # "1.0" vs "1.0.0" are equal once zero-padded.
        self.assertFalse(uc.is_newer("1.0", "1.0.0"))

    def test_older_is_not_newer(self) -> None:
        self.assertFalse(uc.is_newer("0.9.0", "1.0.0"))

    def test_leading_v_on_both_sides(self) -> None:
        self.assertTrue(uc.is_newer("v2.0.0", "v1.9.9"))

    def test_unparseable_latest_is_not_newer(self) -> None:
        self.assertFalse(uc.is_newer("", "1.0.0"))
        self.assertFalse(uc.is_newer("latest", "1.0.0"))


def _fake_get(payload):
    def getter(url, timeout):
        getter.url = url
        return json.dumps(payload)
    return getter


class FetchLatestReleaseTests(unittest.TestCase):
    def test_parses_tag_and_url(self) -> None:
        rel = uc.fetch_latest_release(
            repo="o/r",
            fetch=_fake_get({"tag_name": "v1.4.0",
                             "html_url": "https://github.com/o/r/releases/tag/v1.4.0"}),
        )
        self.assertIsNotNone(rel)
        self.assertEqual(rel.tag, "v1.4.0")
        self.assertEqual(rel.version, "1.4.0")
        self.assertEqual(rel.url, "https://github.com/o/r/releases/tag/v1.4.0")

    def test_calls_releases_latest_endpoint(self) -> None:
        getter = _fake_get({"tag_name": "v1.0.0"})
        uc.fetch_latest_release(repo="o/r", fetch=getter)
        self.assertEqual(getter.url, "https://api.github.com/repos/o/r/releases/latest")

    def test_missing_html_url_falls_back_to_repo(self) -> None:
        rel = uc.fetch_latest_release(repo="o/r", fetch=_fake_get({"tag_name": "v1.0.0"}))
        self.assertEqual(rel.url, "https://github.com/o/r")

    def test_no_tag_is_none(self) -> None:
        self.assertIsNone(uc.fetch_latest_release(repo="o/r", fetch=_fake_get({})))

    def test_network_error_is_none(self) -> None:
        def boom(url, timeout):
            raise OSError("offline")
        self.assertIsNone(uc.fetch_latest_release(repo="o/r", fetch=boom))

    def test_bad_json_is_none(self) -> None:
        def bad(url, timeout):
            return "<html>not json</html>"
        self.assertIsNone(uc.fetch_latest_release(repo="o/r", fetch=bad))


class CheckForUpdateTests(unittest.TestCase):
    def test_returns_release_when_newer(self) -> None:
        rel = uc.check_for_update(
            "1.0.0", repo="o/r",
            fetch=_fake_get({"tag_name": "v1.1.0",
                             "html_url": "https://github.com/o/r/releases/tag/v1.1.0"}),
        )
        self.assertIsNotNone(rel)
        self.assertEqual(rel.version, "1.1.0")

    def test_none_when_up_to_date(self) -> None:
        rel = uc.check_for_update(
            "1.1.0", repo="o/r", fetch=_fake_get({"tag_name": "v1.1.0"}),
        )
        self.assertIsNone(rel)

    def test_none_when_no_release(self) -> None:
        def missing(url, timeout):
            raise OSError("404")
        self.assertIsNone(uc.check_for_update("1.0.0", repo="o/r", fetch=missing))

    def test_default_getter_is_not_called_in_tests(self) -> None:
        # With a getter injected, the real network path must never run.
        with mock.patch("update_check.urllib.request.urlopen") as urlopen:
            uc.check_for_update("1.0.0", repo="o/r", fetch=_fake_get({"tag_name": "v0.1"}))
            urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
