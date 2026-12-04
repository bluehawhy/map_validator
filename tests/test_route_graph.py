"""Synthetic regressions for the P/I/E route graph.

The fixtures are artificial line drawings, not workplace screenshots or
coordinates. Run with: python -m unittest discover -s tests -v
"""
import unittest

import cv2
import numpy as np

from map_validator.analysis.input_tool.blue_palette import blue_palette
from map_validator.analysis.input_tool.route_graph import (
    _continues_direction,
    _deduplicate_routes,
    analyze_routes,
    merge_arrow_occluded_approaches,
)


class Drawing:
    def __init__(self):
        self.image = np.zeros((300, 320, 3), dtype=np.uint8)
        self.groups = {role: [] for role in ("P", "I", "E")}
        self.colors = blue_palette()["colors"]

    def line(self, role, cid, start, end):
        names = {"P": "approach_path", "I": "intersection_path", "E": "guidance"}
        color = tuple(reversed(self.colors[names[role]]["rgb"]))
        mask = np.zeros(self.image.shape[:2], dtype=np.uint8)
        cv2.line(mask, start, end, 255, 9, cv2.LINE_8)
        self.image[mask != 0] = color
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        x, y, w, h = cv2.boundingRect(contours[0])
        self.groups[role].append({
            "candidate_id": cid,
            "bbox": [x, y, x+w, y+h],
            "contours": [c.reshape(-1, 2).tolist() for c in contours],
            "width_analysis": {"width_median_px": 9.0},
            "connected_pixels": int(np.count_nonzero(mask)),
            "original_color_pixels": int(np.count_nonzero(mask)),
            "color_rgb": list(self.colors[names[role]]["rgb"]),
        })

    def finding(self, role):
        return {"groups": self.groups[role], "group_count": len(self.groups[role])}

    def analyze(self):
        return analyze_routes(self.image, self.finding("P"), self.finding("I"),
                              self.finding("E"), [110, 230], 1)


def parallel_drawing(*, branch=False, branch_x=138):
    drawing = Drawing()
    for n, x in enumerate((96, 120), 1):
        drawing.line("P", f"P{n}", (x, 190), (x, 270))
        drawing.line("I", f"I{n}", (x, 140), (x, 172))
        drawing.line("I", f"I{n+2}", (x, 65), (x, 122))
        drawing.line("E", f"E{n}", (x, 12), (x, 46))
    if branch:
        # The branch starts inside the old 14px-to-new-22px extension range
        # and faces the long I4 stroke, rather than another parallel lane.
        drawing.line("I", "I5", (branch_x, 96), (180, 84))
        drawing.line("I", "I6", (192, 82), (204, 80))
        drawing.line("E", "E4", (219, 78), (290, 78))
    return drawing


def route_ids(result):
    return {r["route_id"] for r in result["routes"]}


class RouteGraphTests(unittest.TestCase):
    def test_parallel_lanes_do_not_cross(self):
        result = parallel_drawing().analyze()
        self.assertEqual(route_ids(result), {"P1-E1", "P2-E2"})
        self.assertEqual(result["route_count"], 2)
        self.assertEqual(result["incomplete_count"], 0)
        pairs = {frozenset((l["from_candidate"], l["to_candidate"]))
                 for l in result["links"]}
        for wrong in (("I3", "E2"), ("I4", "E1"),
                      ("I1", "I4"), ("I2", "I3")):
            self.assertNotIn(frozenset(wrong), pairs)

    def test_real_interior_branch_keeps_straight_and_turn(self):
        result = parallel_drawing(branch=True).analyze()
        self.assertEqual(route_ids(result), {"P1-E1", "P2-E2", "P2-E4"})
        self.assertEqual(result["route_count"], 3)
        self.assertEqual(result["connected_count"], 3)
        self.assertTrue(any(
            l["attachment"] == "endpoint_to_interior"
            and {l["from_candidate"], l["to_candidate"]} == {"I4", "I5"}
            and 14 < l["gap_px"] <= 22
            for l in result["links"]))
        turn = next(r for r in result["routes"] if r["route_id"] == "P2-E4")
        self.assertIn("I5", turn["intersection_ids"])
        self.assertIn("I6", turn["intersection_ids"])
        self.assertTrue(turn["exit_terminal_reached"])
        self.assertFalse(any(
            a["kind"] == b["kind"] == "inferred_gap"
            for r in result["routes"] for a, b in zip(r["parts"], r["parts"][1:])))

    def test_does_not_jump_over_observed_orange_fragment(self):
        result = parallel_drawing(branch=True).analyze()
        pairs = {frozenset((l["from_candidate"], l["to_candidate"]))
                 for l in result["links"]}
        self.assertNotIn(frozenset(("I5", "E4")), pairs)
        self.assertIn(frozenset(("I5", "I6")), pairs)
        self.assertIn(frozenset(("I6", "E4")), pairs)
        self.assertGreater(result["rejected_link_counts"].get("I_E_intervening_orange", 0), 0)

    def test_branch_beyond_evidence_limit_stays_disconnected(self):
        result = parallel_drawing(branch=True, branch_x=150).analyze()
        self.assertEqual(route_ids(result), {"P1-E1", "P2-E2"})
        self.assertNotIn("P2-E4", route_ids(result))

    def test_missing_intersection_is_not_completed(self):
        drawing = Drawing()
        drawing.line("P", "P1", (100, 170), (100, 270))
        drawing.line("E", "E1", (100, 15), (100, 90))
        result = drawing.analyze()
        self.assertEqual(result["route_count"], 0)
        self.assertGreater(result["incomplete_count"], 0)
        self.assertTrue(all(r["status"] == "incomplete" and r["route_id"].startswith("P1-Q")
                            for r in result["incomplete_routes"]))

    def test_same_p_e_pair_has_one_id_and_alternatives_remain(self):
        def route(eid, orange, gap):
            return {"approach_id": "P1", "exit_ids": [eid],
                    "start_point": [0, 0], "end_point": [0, 80],
                    "intersection_ids": ["I1"], "review_flags": [],
                    "parts": [{"role": "I", "points": [[0, 0], [0, orange]]},
                              {"role": "gap", "points": [[0, orange], [0, orange+gap]]}]}
        better = route("E1", 60, 8)
        worse = route("E1", 45, 20)
        other_exit = route("E2", 55, 10)
        kept, alternatives = _deduplicate_routes([worse, better, other_exit], {})
        self.assertEqual({r["route_id"] for r in kept}, {"P1-E1", "P1-E2"})
        self.assertEqual(len(kept), 2)
        self.assertEqual(len(alternatives), 1)
        self.assertIs(next(r for r in kept if r["route_id"] == "P1-E1"), better)
        self.assertIs(alternatives[0]["suppressed_route"], worse)
        self.assertEqual(alternatives[0]["reason"], "same_entry_exit_pair")
        self.assertEqual(better["alternative_count"], 1)
        self.assertIn("same_entry_exit_alternatives_review", better["review_flags"])

    def test_reverse_direction_is_rejected_but_right_turn_is_allowed(self):
        incoming = [[0, 20], [0, 10], [0, 0]]
        self.assertTrue(_continues_direction(incoming, [[0, 0], [0, -10]], 105))
        self.assertTrue(_continues_direction(incoming, [[0, 0], [10, 0]], 105))
        self.assertFalse(_continues_direction(incoming, [[0, 0], [0, 10]], 105))

    def test_two_approach_fragments_merge_only_with_same_lane_arrow(self):
        drawing = Drawing()
        drawing.line("P", "P1", (96, 70), (96, 110))
        drawing.line("P", "P2", (120, 70), (120, 110))
        drawing.line("P", "P3", (96, 150), (96, 250))
        drawing.line("P", "P4", (120, 150), (120, 250))
        arrows = {"candidates": [
            {"candidate_id": f"A{n}", "polygon": [[x-6, 109], [x+6, 109],
                                                [x+6, 151], [x-6, 151]],
             "angle_deg": 90, "long_side_px": 42, "mask_margin_px": 3}
            for n, x in enumerate((96, 120), 1)]}
        result = merge_arrow_occluded_approaches(drawing.image, drawing.finding("P"), arrows, 1)
        self.assertEqual(len(result["groups"]), 2)
        self.assertEqual({frozenset(g["member_ids"]) for g in result["groups"]},
                         {frozenset(("P1", "P3")), frozenset(("P2", "P4"))})


if __name__ == "__main__":
    unittest.main()
