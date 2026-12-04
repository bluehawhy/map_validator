"""Regression fixtures for original-pixel region joins and green occlusion.

All images are artificial; no workplace screenshots or map coordinates.
Run from the repository root:
    python -m unittest tests.analysis.test_route_region_join -v
"""
import math
import unittest

import cv2
import numpy as np

from src.analysis.input_tool.blue_palette import blue_palette
from src.analysis.input_tool.line_width import measure_line_width
from src.analysis.input_tool.route_graph import analyze_routes


class RegionDrawing:
    """Draw solid RGB regions, then derive the same candidate metadata as detection."""

    def __init__(self):
        self.image = np.zeros((300, 320, 3), dtype=np.uint8)
        self.groups = {role: [] for role in ("P", "I", "E")}
        self.palette = blue_palette()
        self.rules = self.palette["route_linking"]

    def region(self, role, cid, *rectangles):
        names = {"P": "approach_path", "I": "intersection_path", "E": "guidance"}
        rgb = self.palette["colors"][names[role]]["rgb"]
        mask = np.zeros(self.image.shape[:2], dtype=np.uint8)
        for x0, y0, x1, y1 in rectangles:
            cv2.rectangle(mask, (x0, y0), (x1, y1), 255, cv2.FILLED)
        self.image[mask != 0] = rgb[::-1]
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if len(contours) != 1:
            raise ValueError("Each synthetic candidate must be one connected region")
        x, y, w, h = cv2.boundingRect(contours[0])
        pixels = int(np.count_nonzero(mask))
        self.groups[role].append({
            "candidate_id": cid,
            "bbox": [x, y, x + w, y + h],
            "contours": [c.reshape(-1, 2).tolist() for c in contours],
            "width_analysis": measure_line_width(mask[y:y+h, x:x+w], (x, y)),
            "connected_pixels": pixels,
            "original_color_pixels": pixels,
            "color_rgb": list(rgb),
        })

    def green(self, x0, y0, x1, y1, *, rgb=None):
        rgb = self.rules["green_occlusion_rgb"] if rgb is None else rgb
        cv2.rectangle(self.image, (x0, y0), (x1, y1), tuple(reversed(rgb)), cv2.FILLED)

    def analyze(self):
        findings = [{"groups": self.groups[role], "group_count": len(self.groups[role])}
                    for role in ("P", "I", "E")]
        original = self.image.copy()
        result = analyze_routes(self.image, *findings, [100, 260], 1)
        np.testing.assert_array_equal(self.image, original,
                                      err_msg="Route inference must not modify the source image")
        return result


def route_ids(result):
    return {route["route_id"] for route in result["routes"]}


def pair_links(result, first, second):
    return [link for link in result["links"]
            if {link["from_candidate"], link["to_candidate"]} == {first, second}]


def t_junction(*, green_mode="full", long_gap=False):
    drawing = RegionDrawing()
    # A connected orange T (I2), with a separate straight fragment I1.
    # The missing straight portion exceeds the ordinary 40px I-I limit.
    lower = 130 if long_gap else 120
    upper = 64 if long_gap else 79
    drawing.region("P", "P1", (96, 200, 104, 279))
    drawing.region("I", "I2", (96, lower, 104, 199), (96, 146, 180, 154))
    drawing.region("I", "I1", (96, 45 if not long_gap else 30, 104, upper))
    drawing.region("E", "E1", (96, 10, 104, 44 if not long_gap else 29))
    drawing.region("E", "E2", (181, 146, 299, 154))
    if green_mode == "full":
        drawing.green(70, upper + 1, 130, lower - 1)
    elif green_mode == "partial":
        drawing.green(70, 95, 130, 103)
    elif green_mode == "wrong_rgb":
        drawing.green(70, upper + 1, 130, lower - 1, rgb=[0, 127, 0])
    elif green_mode == "off_axis":
        drawing.green(115, upper + 1, 145, lower - 1)
    elif green_mode != "none":
        raise ValueError(green_mode)
    return drawing


class RegionJoinTests(unittest.TestCase):
    def test_offset_touching_caps_recover_entry_despite_strict_tangent(self):
        drawing = RegionDrawing()
        # Offset the centreline by six pixels, but keep three real pixels of
        # overlap along the colour boundary. End caps touch in the source.
        drawing.region("P", "P1", (96, 190, 104, 279))
        drawing.region("I", "I1", (102, 80, 110, 189))
        drawing.region("E", "E1", (102, 10, 110, 79))
        result = drawing.analyze()
        self.assertEqual(route_ids(result), {"P1-E1"})
        links = pair_links(result, "P1", "I1")
        self.assertEqual(len(links), 1)
        link = links[0]
        self.assertEqual(link["connection_evidence"], "outline_contact")
        self.assertLessEqual(link["outline_pixel_distance_px"], math.sqrt(2) + .001)
        strict_cos = math.cos(math.radians(drawing.rules["max_gap_angle_deg"]))
        self.assertLess(min(link["from_tangent_cos"], link["to_tangent_cos"]), strict_cos)
        self.assertLessEqual(link["lateral_offset_px"], link["lateral_limit_px"])

    def test_near_caps_are_distinguished_from_contact(self):
        drawing = RegionDrawing()
        drawing.region("P", "P1", (96, 190, 104, 279))
        drawing.region("I", "I1", (96, 80, 104, 187))
        drawing.region("E", "E1", (96, 10, 104, 79))
        result = drawing.analyze()
        self.assertEqual(route_ids(result), {"P1-E1"})
        link, = pair_links(result, "P1", "I1")
        self.assertEqual(link["connection_evidence"], "outline_near")
        self.assertEqual(link["outline_pixel_distance_px"], 3.0)

    def test_green_occluded_straight_and_observed_turn_both_survive(self):
        drawing = t_junction()
        result = drawing.analyze()
        self.assertEqual(route_ids(result), {"P1-E1", "P1-E2"})
        self.assertEqual(result["route_count"], 2)
        self.assertEqual(result["duplicate_count"], 0)
        link, = pair_links(result, "I1", "I2")
        self.assertEqual(link["connection_evidence"], "green_occlusion")
        self.assertGreater(link["gap_px"], drawing.rules["max_gap_px"])
        self.assertGreaterEqual(link["green_coverage"], drawing.rules["green_occlusion_min_coverage"])
        self.assertLessEqual(link["max_uncovered_samples"], drawing.rules["green_occlusion_max_uncovered_px"])
        routes = {r["route_id"]: r for r in result["routes"]}
        self.assertEqual(routes["P1-E1"]["intersection_ids"], ["I2", "I1"])
        self.assertEqual(routes["P1-E2"]["intersection_ids"], ["I2"])
        for route in routes.values():
            self.assertTrue(route["exit_terminal_reached"])
            self.assertTrue(all(part["role"] in {"P", "I", "E", "gap"}
                                for part in route["parts"]))

    def test_missing_or_insufficient_green_does_not_restore_straight(self):
        for mode in ("none", "partial", "wrong_rgb", "off_axis"):
            with self.subTest(mode=mode):
                result = t_junction(green_mode=mode).analyze()
                self.assertEqual(route_ids(result), {"P1-E2"})
                self.assertFalse(pair_links(result, "I1", "I2"))
                self.assertGreater(result["incomplete_count"], 0)

    def test_green_cannot_extend_beyond_maximum_gap(self):
        result = t_junction(long_gap=True).analyze()
        self.assertEqual(route_ids(result), {"P1-E2"})
        self.assertFalse(pair_links(result, "I1", "I2"))

    def test_green_alone_is_not_an_intersection_or_route(self):
        drawing = RegionDrawing()
        drawing.region("P", "P1", (96, 200, 104, 279))
        drawing.region("E", "E1", (96, 10, 104, 139))
        drawing.green(96, 140, 104, 199)
        result = drawing.analyze()
        self.assertEqual(route_ids(result), set())
        self.assertEqual(result["route_count"], 0)
        self.assertGreater(result["incomplete_count"], 0)
        self.assertFalse(any(node["role"] == "I" for node in result["graph"]["nodes"]))

    def test_close_parallel_lane_caps_do_not_cross(self):
        drawing = RegionDrawing()
        # Only one empty column between these parallel 9px strips. Their
        # caps are close enough for outline evidence, but their axes are not
        # laterally compatible with an end-to-end lane continuation.
        for n, x in enumerate((100, 110), 1):
            drawing.region("P", f"P{n}", (x-4, 190, x+4, 279))
            drawing.region("I", f"I{n}", (x-4, 80, x+4, 189))
            drawing.region("E", f"E{n}", (x-4, 10, x+4, 79))
        result = drawing.analyze()
        self.assertEqual(route_ids(result), {"P1-E1", "P2-E2"})
        for a, b in (("P1", "I2"), ("P2", "I1"), ("I1", "E2"), ("I2", "E1")):
            self.assertFalse(pair_links(result, a, b), (a, b))
        self.assertGreater(result["rejected_link_counts"].get("P_I_parallel_lane_offset", 0), 0)


if __name__ == "__main__":
    unittest.main()
