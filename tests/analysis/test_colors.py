import unittest

import numpy as np

from src.analysis.input_tool.blue_palette import blue_color_mask, blue_palette
from src.analysis.input_tool.line_width import classify_shared_blue, measure_line_width


class ColorTests(unittest.TestCase):
    def test_exact_rgb_distinguishes_all_path_roles(self):
        colors = blue_palette()["colors"]
        names = ["approach_path", "intersection_path", "guidance",
                 "stop_line", "intersection_outline"]
        image = np.array([[list(reversed(colors[n]["rgb"])) for n in names]],
                         dtype=np.uint8)
        before = image.copy()
        for i, name in enumerate(names):
            with self.subTest(name=name):
                expected = np.zeros((1, len(names)), np.uint8)
                expected[0, i] = 255
                np.testing.assert_array_equal(blue_color_mask(image, name), expected)
        np.testing.assert_array_equal(image, before)

    def test_nearby_color_is_not_exact_match(self):
        image = np.array([[[255, 171, 120], [255, 171, 121]]], dtype=np.uint8)
        np.testing.assert_array_equal(blue_color_mask(image, "approach_path"),
                                      np.array([[0, 255]], dtype=np.uint8))

    def test_thin_and_thick_blue_are_classified_separately(self):
        rules = blue_palette()["shared_blue_width"]
        for width, expected in ((3, "guidance"), (9, "exit_path")):
            with self.subTest(width=width):
                mask = np.zeros((80, 32), dtype=np.uint8)
                mask[5:75, 10:10+width] = 255
                result = measure_line_width(mask, (0, 0))
                self.assertEqual(classify_shared_blue(result, rules)[0], expected)

    def test_mixed_width_is_not_forced_into_one_class(self):
        width = {"sample_count": 20, "width_median_px": 7,
                 "width_p25_px": 4, "width_p75_px": 10}
        self.assertEqual(classify_shared_blue(width, blue_palette()["shared_blue_width"])[0],
                         "width_undetermined")
