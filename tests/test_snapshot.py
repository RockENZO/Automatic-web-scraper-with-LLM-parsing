"""A changing DOM must not replace the accepted source during cleanup."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, PropertyMock, patch

from scrape import ScrapeOptions, _capture_once


class SnapshotTests(unittest.TestCase):
    def test_dynamic_capture_saves_exact_accepted_bytes(self):
        url = 'https://example.com/'
        driver = Mock(capabilities={}, current_url=url)
        driver.execute_script.return_value = 'Ready'
        source = PropertyMock(side_effect=['<p>€10\r\n</p>', '<p>€20</p>'])
        type(driver).page_source = source
        with tempfile.TemporaryDirectory() as root, patch('scrape._allowed', return_value=True):
            result = _capture_once(url, ScrapeOptions(stable_seconds=0.01),
                                   Path(root), driver_factory=lambda: driver)
            self.assertEqual(result['status'], 'success')
            self.assertEqual(Path(result['artifacts']['html']).read_bytes(), result['html'].encode())
            source.assert_called_once()
