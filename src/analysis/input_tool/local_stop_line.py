"""Collect cyan transverse-line candidates around a detected red reference point.

An uncalibrated marker does not identify a road's travel direction. Local
candidate detection must NOT claim a verified stop line or absence.
"""
from __future__ import annotations

import logging

import cv2
import numpy as np

from src.core.app_logging import TRACE
from src.analysis.findings import unknown
from src.analysis.line_grouping import group_line_segments
from src.analysis.input_tool.blue_palette import blue_color_mask, blue_palette

APP_LOG = logging.getLogger("map_validator." + __name__.removeprefix("src."))


def _mask_components(mask: np.ndarray, origin: tuple[int, int]) -> list[dict]:
    """Describe colour components before/after closing, not verified lines."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    ox, oy = origin
    components = []
    for index in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[index])
        ys, xs = np.nonzero(labels[y:y+h, x:x+w] == index)
        points = np.column_stack((xs, ys)).astype(np.float32)
        sides = cv2.minAreaRect(points)[1]
        components.append({
            "bbox": [x+ox, y+oy, w, h],
            "pixels": area,
            "oriented_span_px": round(float(max(sides)), 2),
            "oriented_short_side_px": round(float(min(sides)), 2),
            "touches_roi_edge": bool(x == 0 or y == 0 or x+w == mask.shape[1]
                                     or y+h == mask.shape[0]),
        })
    return sorted(components, key=lambda c: (c["oriented_span_px"], c["pixels"]),
                  reverse=True)


def _skip(reason: str) -> dict:
    APP_LOG.warning("[STOP_ANALYSIS] status=not_analyzed reason=%s", reason)
    return {**unknown(reason), "roi": None}


def local_stop_line_candidates(
    image: np.ndarray, point: list[float] | None, overlay: np.ndarray,
    *, canvas_bounds: list[int] | None = None,
) -> dict:
    if point is None or canvas_bounds is None or len(canvas_bounds) != 4:
        return _skip("현재 위치 또는 도면 경계 미확인")
    h,w = image.shape[:2]
    left,top,right,bottom = map(int,canvas_bounds)
    left,top,right,bottom = max(0,left),max(0,top),min(w,right),min(h,bottom)
    cx,cy = map(float,point)
    if not (left <= cx < right and top <= cy < bottom):
        return _skip("차량 현재 위치가 도면 밖입니다.")
    palette = blue_palette()
    rule = palette["stop_roi"]
    full_canvas = rule.get("scope") == "full_canvas"
    if full_canvas:
        x0,y0,x1,y1 = left,top,right,bottom
    else:
        half = max(int(rule["min_half_width_px"]),
                   round((right-left)*float(rule["half_width_fraction"])))
        above = max(int(rule["min_above_px"]),
                    round((bottom-top)*float(rule["above_position_fraction"])))
        below = max(int(rule["min_below_px"]),
                    round((bottom-top)*float(rule["below_position_fraction"])))
        x0,x1 = max(left,round(cx)-half),min(right,round(cx)+half)
        y0 = max(top,round(cy)-above)
        y1 = min(bottom,round(cy)+below)
    if x1<=x0 or y1<=y0:
        return _skip("STOP ROI가 유효하지 않습니다.")
    roi = image[y0:y1,x0:x1]

    # Line lengths are source-image pixels, independent of window size.
    # Keep the original colour mask and morphology settings.
    detection = palette.get("stop_line_detection", {})
    minimum = int(detection.get("min_line_length_px", 14))
    if minimum < 2:
        raise ValueError("정지선 최소 선분 길이는 2px 이상이어야 합니다.")
    threshold = max(9, minimum // 2)
    max_gap = 5
    previous_minimum = max(14, round(min(h, w) * .042))
    rgb = list(palette["colors"]["stop_line"]["rgb"])
    tolerance = int(palette["tolerance_per_channel"])
    APP_LOG.debug(
        "[STOP_ANALYSIS][1/5] image=%dx%d roi=%s point=%s rgb=%s tolerance=%d "
        "min_length_px=%d previous_scaled_min_px=%d hough_threshold=%d max_gap_px=%d",
        w, h, [x0,y0,x1,y1], [cx,cy], rgb, tolerance,
        minimum, previous_minimum, threshold, max_gap,
    )
    raw_mask = blue_color_mask(roi, "stop_line")
    raw_pixels = int(cv2.countNonZero(raw_mask))
    raw_components = _mask_components(raw_mask, (x0,y0))
    APP_LOG.log(TRACE,
        "[STOP_ANALYSIS][2/5] raw_color_pixels=%d raw_components=%d top20=%s",
        raw_pixels, len(raw_components), raw_components[:20],
    )
    cyan = cv2.morphologyEx(raw_mask, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    closed_pixels = int(cv2.countNonZero(cyan))
    closed_components = _mask_components(cyan, (x0,y0))
    APP_LOG.log(TRACE,
        "[STOP_ANALYSIS][3/5] close_kernel=2x2 before=%d after=%d "
        "pixel_delta=%d closed_components=%d top20=%s",
        raw_pixels, closed_pixels, closed_pixels-raw_pixels,
        len(closed_components), closed_components[:20],
    )
    hough = cv2.HoughLinesP(
        cyan, 1, np.pi / 180, threshold=threshold,
        minLineLength=minimum, maxLineGap=max_gap,
    )
    lines = []
    rejected_lines = []
    hough_count = 0 if hough is None else len(hough)
    if hough is not None:
        for x_a, y_a, x_b, y_b in hough[:, 0]:
            distance = float(np.hypot(int(x_b) - int(x_a), int(y_b) - int(y_a)))
            endpoints = [[int(x_a + x0), int(y_a + y0)],
                         [int(x_b + x0), int(y_b + y0)]]
            item = {"endpoints": endpoints, "length_px": round(distance, 2)}
            if distance < minimum:
                rejected_lines.append({**item, "reason": "below_minimum_length"})
                continue
            lines.append(item)
    APP_LOG.log(TRACE,
        "[STOP_ANALYSIS][4/5] hough_count=%d accepted=%d rejected=%d "
        "accepted_lengths_top20=%s rejected_top20=%s",
        hough_count, len(lines), len(rejected_lines),
        sorted((line["length_px"] for line in lines), reverse=True)[:20],
        rejected_lines[:20],
    )
    lines.sort(key=lambda line: line["length_px"], reverse=True)
    total_segments = len(lines)
    # The geometry grouping is shared with future lane/centre-line detectors.
    # S# denotes raw Hough fragments; G# denotes geometrically aligned groups.
    for index, line in enumerate(lines, 1):
        line["candidate_id"] = f"S{index}"
        first, last = line["endpoints"]
        line["point"] = [round((first[0] + last[0]) / 2, 1),
                         round((first[1] + last[1]) / 2, 1)]
    groups = group_line_segments(lines)
    for group in groups:
        first, last = group["endpoints"]
        group["point"] = [round((first[0] + last[0]) / 2, 1),
                          round((first[1] + last[1]) / 2, 1)]
    member_groups = {
        member_id: group["group_id"]
        for group in groups for member_id in group["member_ids"]
    }
    for line in lines:
        line["group_id"] = member_groups[line["candidate_id"]]

    failure_stage = (
        "no_matching_rgb_pixels" if raw_pixels == 0
        else "empty_after_closing" if closed_pixels == 0
        else "no_hough_segments" if hough_count == 0
        else "all_hough_segments_below_minimum" if not lines
        else "no_groups" if not groups
        else None
    )
    diagnostics = {
        "rgb": rgb, "tolerance_per_channel": tolerance,
        "min_line_length_px": minimum, "previous_scaled_min_length_px": previous_minimum,
        "hough_threshold": threshold, "max_line_gap_px": max_gap,
        "raw_color_pixels": raw_pixels, "raw_component_count": len(raw_components),
        "raw_components": raw_components,
        "closed_color_pixels": closed_pixels, "closed_component_count": len(closed_components),
        "closed_components": closed_components,
        "hough_count": hough_count, "accepted_count": len(lines),
        "rejected_count": len(rejected_lines), "rejected_segments": rejected_lines,
        "group_count": len(groups), "failure_stage": failure_stage,
    }
    APP_LOG.log(TRACE,
        "[STOP_ANALYSIS][5/5] fragments=%d groups=%d failure_stage=%s groups_top20=%s",
        len(lines), len(groups), failure_stage,
        [{"id": g["group_id"], "length_px": g["length_px"],
          "member_ids": g["member_ids"], "endpoints": g["endpoints"]} for g in groups[:20]],
    )

    # Review only fitted groups; raw S fragments remain in the JSON and
    # can be drawn on the separate debug overlay.
    occupied_labels: list[tuple[int, int, int, int]] = []
    for group in groups:
        first, last = group["endpoints"]
        a = tuple(round(value) for value in first)
        b = tuple(round(value) for value in last)
        cv2.line(overlay, a, b, (230, 80, 230), 2, cv2.LINE_AA)
        center_x = round((a[0] + b[0]) / 2)
        center_y = round((a[1] + b[1]) / 2)
        label = group["group_id"]
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale, thickness = .7, 2
        (tw, th), baseline = cv2.getTextSize(label, font, scale, thickness)
        # Keep group labels clear of previously placed group labels.
        for dx, dy in ((12, -28), (-tw - 12, -28), (12, 40),
                       (-tw - 12, 40), (20, -55), (-tw - 20, 65)):
            x = max(4, min(center_x + dx, w - tw - 6))
            y = max(th + 6, min(center_y + dy, h - baseline - 5))
            box = (x - 4, y - th - 4, x + tw + 4, y + baseline + 4)
            if not any(not (
                box[2] < prev[0] or box[0] > prev[2]
                or box[3] < prev[1] or box[1] > prev[3]
            ) for prev in occupied_labels):
                break
        occupied_labels.append(box)
        cv2.rectangle(overlay, (box[0], box[1]),
                      (box[2], box[3]), (20, 20, 20), -1)
        cv2.rectangle(overlay, (box[0], box[1]),
                      (box[2], box[3]), (30, 255, 120), 1)
        cv2.putText(overlay, label, (x, y), font, scale,
                    (30, 255, 120), thickness, cv2.LINE_AA)

    return {
        "value": None,
        "confidence": None,
        "method": "red_marker_local_cyan_lines_v7_fixed_pixel_length",
        "detection_diagnostics": diagnostics,
        "reason": (
            ("전체 도면" if full_canvas else "빨간 기준점 주변") +
            ("의 시안색 선 후보입니다. 정지선/도로 경계의 구별은 수동 검증이 필요합니다."
             if lines else "에서 시안색 선 후보를 찾지 못했습니다. 정지선 없음으로 확정하지 않습니다.")
        ),
        "roi": [x0,y0,x1,y1],
        "palette_source":"color_ranges.json.blue_markings.colors.stop_line",
        "color_rgb":[0,255,255],
        "roi_rules":{
            **dict(rule),
            "positioning":"full_canvas" if full_canvas else "current_position_independent_offsets",
            "anchor":"canvas_bounds" if full_canvas else "red_marker.point",
            "above_fraction":rule["above_position_fraction"],
            "equivalent_to_guide_upward_height_fraction":rule["guide_height_fraction_equivalent"],
            "position_point_px":[round(cx,1),round(cy,1)],
            "canvas_bounds":[left,top,right,bottom],
            "red_line_detection":False,
        },
        "total_segments": total_segments,
        "shown_segments": 0,
        "shown_groups": len(groups),
        "retained_segments": len(lines),
        "omitted_segments": 0,
        "line_candidates": lines,
        "line_groups": groups,
        "group_count": len(groups),
        "grouping_complete": total_segments == len(lines),
        "grouping_rules": {
            "angle_tolerance_deg": 8.0,
            "perpendicular_tolerance_px": 6.0,
            "max_axial_gap_px": 12.0,
            "requires_overlap_or_short_gap": True,
        },
    }



def paint_stop_line_roi_border(overlay: np.ndarray, result: dict) -> None:
    """Draw the precise current-position stop-line search rectangle last.

    Rendering after S/G and A candidate annotations preserves the boundary.
    No separate LINE ROI is drawn.
    This is a visual guide only; it never changes which pixels are analyzed.
    """
    bounds = result.get("roi")
    if not bounds or len(bounds) != 4:
        return  # No vehicle ROI: never invent a search boundary

    height, width = overlay.shape[:2]
    x0, y0, x1, y1 = (int(v) for v in bounds)
    x0, y0, x1, y1 = (
        max(0, x0), max(0, y0), min(width, x1), min(height, y1)
    )
    if x1 <= x0 or y1 <= y0:
        return

    # Dark halo keeps the orange border distinguishable from the colored
    # map geometry; do not fill or dim the area being inspected.
    cv2.rectangle(
        overlay, (x0, y0), (x1 - 1, y1 - 1),
        (16, 16, 16), 5, cv2.LINE_AA,
    )
    cv2.rectangle(
        overlay, (x0, y0), (x1 - 1, y1 - 1),
        (0, 165, 255), 2, cv2.LINE_AA,
    )

    label = "STOP ROI"
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale, thickness = .58, 2
    (tw, th), baseline = cv2.getTextSize(label, font, scale, thickness)
    # Place the label just within the exact search boundary so the evidence
    # crop includes it, even near the right/bottom image edge.
    tx = min(x0 + 8, max(x0 + 2, x1 - tw - 6))
    ty = min(y0 + th + 10, y1 - baseline - 3)
    if ty - th - 4 > y0 and tx + tw + 3 < x1:
        cv2.rectangle(
            overlay,
            (tx - 4, ty - th - 4),
            (tx + tw + 4, ty + baseline + 4),
            (17, 17, 17), -1,
        )
        cv2.putText(
            overlay, label, (tx, ty),
            font, scale, (0, 165, 255), thickness, cv2.LINE_AA,
        )
