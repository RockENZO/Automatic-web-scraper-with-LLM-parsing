"""Pure API contracts, separate from opt-in browser evidence."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scrape import ScrapeError, ScrapeOptions, ScrapeResult, scrape_page, scrape_website


class _FinishedWorker:
    """Stands in for the spawned capture worker: writes one outcome and exits."""

    def __init__(self, outcomes, args):
        self.outcomes, self.directory, self.pid = outcomes, Path(args[2]), 0

    def start(self):
        outcome = self.outcomes.pop(0)
        (self.directory / "result.json").write_text(
            json.dumps({"status": "failed", "html": "", "artifacts": {}, "error_code": outcome})
        )

    def is_alive(self):
        return False

    def join(self, timeout=None):
        pass

    def close(self):
        pass


class _FakeContext:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)

    def Process(self, target, args):
        return _FinishedWorker(self.outcomes, args)


class CaptureTests(unittest.TestCase):
    def test_invalid_options_fail_before_starting_browser(self):
        for opts in [
            ScrapeOptions(attempts=0),
            ScrapeOptions(overall_timeout=float("nan")),
            ScrapeOptions(content_selector=""),
            ScrapeOptions(headless=1),
        ]:
            with self.assertRaises(ValueError):
                opts.validate()

    def test_metadata_does_not_include_raw_html_and_has_hash(self):
        r = ScrapeResult("success", "https://example.com", html="<main>Hi</main>")
        self.assertNotIn("html", r.as_dict())
        self.assertEqual(len(r.as_dict()["html_sha256"]), 64)

    def test_compatibility_wrapper_preserves_html_or_typed_failure(self):
        with patch(
            "scrape.scrape_page",
            return_value=ScrapeResult("success", "https://example.com", html="value"),
        ):
            self.assertEqual(scrape_website("https://example.com"), "value")
        with patch(
            "scrape.scrape_page",
            return_value=ScrapeResult(
                "failed", "https://example.com", error_code="content_timeout"
            ),
        ):
            with self.assertRaises(ScrapeError) as context:
                scrape_website("https://example.com")
            self.assertEqual(context.exception.result.error_code, "content_timeout")


class RetryLoopTests(unittest.TestCase):
    def _run(self, outcomes, **options):
        with tempfile.TemporaryDirectory() as root, patch(
            "scrape.multiprocessing.get_context", return_value=_FakeContext(outcomes)
        ), patch("scrape.time.sleep") as sleep:
            result = scrape_page(
                "https://example.com", ScrapeOptions(**options), Path(root) / "run"
            )
        return result, sleep

    def test_last_attempt_keeps_its_error_and_does_not_back_off(self):
        # Budget left (1s) is below the backoff (2s): before the fix the final
        # network_error was relabelled overall_timeout.
        result, sleep = self._run(
            ["network_error"], attempts=1, retry_delay=2, overall_timeout=1
        )
        self.assertEqual(result.error_code, "network_error")
        self.assertEqual([a["error_code"] for a in result.attempts], ["network_error"])
        sleep.assert_not_called()

    def test_final_retry_returns_without_extra_backoff(self):
        result, sleep = self._run(
            ["navigation_timeout", "content_timeout"], attempts=2, retry_delay=0.5
        )
        self.assertEqual(result.error_code, "content_timeout")
        self.assertEqual(len(result.attempts), 2)
        self.assertEqual([c.args for c in sleep.call_args_list], [(0.5,)])

    def test_backoff_that_exceeds_the_budget_still_stops_retries(self):
        result, sleep = self._run(
            ["network_error", "network_error"], attempts=2, retry_delay=2, overall_timeout=1
        )
        self.assertEqual(result.error_code, "overall_timeout")
        self.assertEqual(len(result.attempts), 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
