import unittest

from src.analysis.findings import candidate, unknown
from src.comparison.rules import compare_values
from src.review.stage_types import STAGES, fields_for_stage, validate_case_id, validate_stage
from src.intersection.roads import legacy_stage_road


class ReviewRulesTests(unittest.TestCase):
    def test_direction_suffixes_remain_valid(self):
        for suffix in ("", "_정", "_역"):
            with self.subTest(suffix=suffix):
                self.assertEqual(validate_case_id("Polygon 1- Link 2" + suffix),
                                 "Polygon 1- Link 2" + suffix)

    def test_path_like_ids_are_rejected(self):
        for value in ("", "../sample", "a/b", "a\\b", "a:drive", "한글"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_case_id(value)

    def test_four_manual_stages(self):
        self.assertEqual(len(STAGES), 4)
        for stage in STAGES:
            self.assertEqual(validate_stage(stage), stage)
            self.assertIn("stop_line", fields_for_stage(stage))
            self.assertIsNone(legacy_stage_road(stage)["angle_deg"])
        with self.assertRaises(ValueError):
            validate_stage("missing")

    def test_unknown_is_not_zero(self):
        result = compare_values(candidate(0, "synthetic", "", 1.0),
                                unknown("not visible"), "exit_lane_count")
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertEqual(result["expected_value"], 0)
        self.assertIsNone(result["observed_value"])

    def test_road_obstruction_is_review_not_automatic_approval(self):
        result = compare_values(candidate(True, "synthetic", "", 1.0),
                                candidate(False, "synthetic", "", 1.0), "road_exists")
        self.assertEqual(result["status"], "mismatch_review")
        self.assertIsNone(result["verdict"])

    def test_stop_line_missing_evidence_is_review(self):
        result = compare_values(candidate(True, "synthetic", "", 1.0),
                                unknown("not visible"), "stop_line")
        self.assertEqual(result["verdict"], "REVIEW")
