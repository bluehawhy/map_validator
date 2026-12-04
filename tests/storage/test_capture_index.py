from pathlib import Path
import tempfile
import unittest

from src.storage.individual_capture_index import (
    capture_directory, list_individual_capture_files, capture_unavailable_reason,
    require_capture_file, LEGACY_CAPTURE_MESSAGE, analysis_report_path,
)


class CaptureIndexTests(unittest.TestCase):
    def test_sources_are_separated_and_current_files_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "sample"
            input_dir = capture_directory(folder, "input_tool", create=True)
            view_dir = capture_directory(folder, "roadview")
            self.assertTrue(view_dir.is_dir())
            current = input_dir / "input_tool_r001.png"
            current.touch()
            (input_dir / "input_tool_r000.png").touch()
            (input_dir / "input_tool_r002_overlay.png").touch()
            (view_dir / "roadview_r001.png").touch()
            self.assertEqual(list_individual_capture_files(folder), {1: current})
            self.assertEqual(set(list_individual_capture_files(folder, source="roadview")), {1})
            self.assertEqual(analysis_report_path(folder, 1).parent, input_dir)

    def test_legacy_data_is_never_used_for_analysis(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            legacy = folder / "captures" / "individual"
            legacy.mkdir(parents=True)
            raw = legacy / "input_tool_r001.png"
            raw.touch()
            self.assertEqual(capture_unavailable_reason(folder, 1), LEGACY_CAPTURE_MESSAGE)
            self.assertEqual(list_individual_capture_files(folder), {})
            with self.assertRaises(FileNotFoundError):
                require_capture_file(folder, 1)
            self.assertTrue(raw.exists())
