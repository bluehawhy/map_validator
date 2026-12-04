import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.core import app_logging


class LoggingTests(unittest.TestCase):
    def test_level_order(self):
        self.assertLess(app_logging.TRACE, logging.DEBUG)
        self.assertEqual(logging.getLevelName(app_logging.TRACE), "TRACE")
        self.assertEqual(app_logging.LOG_LEVELS["INFO"], logging.INFO)

    def test_project_root_stays_repository_root(self):
        self.assertEqual(app_logging.ROOT, Path(__file__).resolve().parents[2])

    def test_session_names_do_not_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app_logging, "LOG_DIR", Path(directory)):
                first, first_handler = app_logging._open_session_log()
                second, second_handler = app_logging._open_session_log()
                try:
                    self.assertNotEqual(first, second)
                    self.assertTrue(first.name.startswith("map_validator_"))
                    self.assertTrue(first.is_file() and second.is_file())
                finally:
                    first_handler.close()
                    second_handler.close()

    def test_formatter_keeps_trace_level_and_single_line(self):
        record = logging.LogRecord("map_validator.test", app_logging.TRACE,
                                   __file__, 10, "one\ntwo", (), None)
        formatted = app_logging.AppLogFormatter().format(record)
        self.assertTrue(formatted.startswith("TRACE | "))
        self.assertNotIn("\n", formatted)
        self.assertIn("one ↵ two", formatted)
