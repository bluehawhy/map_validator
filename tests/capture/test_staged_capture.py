from pathlib import Path
import tempfile
import unittest

import numpy as np

from src.capture.capture_naming import capture_file_name
from src.capture.staged_capture import capture_stage, read_manifest, stage_status, stored_image


class CaptureTests(unittest.TestCase):
    def test_windows_filename_and_multiframe_suffix(self):
        name = capture_file_name("Polygon 1- Link 2", "A:B", 0, 2)
        self.assertEqual(name, "Polygon 1-Link 2_A_B_01.png")

    def test_recapture_preserves_original_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            first = np.zeros((20, 20, 3), dtype=np.uint8)
            second = np.full_like(first, 255)
            a = capture_stage(folder, "sample", "before", "input", "view", first, first)
            original = Path(a["work_image"])
            old_bytes = original.read_bytes()
            b = capture_stage(folder, "sample", "before", "input", "view", second, second)
            self.assertEqual((a["revision"], b["revision"]), (1, 2))
            self.assertNotEqual(a["work_image"], b["work_image"])
            self.assertEqual(original.read_bytes(), old_bytes)
            record = read_manifest(folder, "sample")["stages"]["before"]
            self.assertEqual(stage_status(folder, record), "captured")
            self.assertEqual(record["history"][0]["revision"], 1)

    def test_missing_or_partial_is_not_captured(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(stage_status(folder, {}), "not_captured")
            (folder / "input.png").touch()
            self.assertEqual(stage_status(folder, {"work_image": "input.png"}), "partial_capture")

    def test_record_cannot_escape_capture_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                stored_image(Path(tmp), "../outside.png")

    def test_empty_frame_does_not_publish_partial_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            frame = np.zeros((10, 10, 3), dtype=np.uint8)
            with self.assertRaises(ValueError):
                capture_stage(folder, "sample", "before", "input", "view",
                              frame, np.empty((0, 0, 3), dtype=np.uint8))
            self.assertEqual(read_manifest(folder, "sample")["stages"]["before"]["revision"], 0)
            self.assertFalse(list(folder.rglob("*.png")))
