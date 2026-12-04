"""Unclassified white line fragments for visual review of saved input-tool images.

This is the detection stage only. No candidate is named a solid or dashed
lane, and no detected object is removed from another detection mask.
The original WGC PNG and other-colour detectors are unchanged.
"""
from __future__ import annotations

import cv2
import numpy as np

from src.analysis.findings import unknown
from src.analysis.line_grouping import group_line_segments
from src.analysis.input_tool.color_config import hsv_mask


def local_white_marking_candidates(
    image: np.ndarray, point: list[float] | None, overlay: np.ndarray,
    *, roi: list[int] | None, exclude_mask: np.ndarray | None = None,
    excluded_objects: list[str] | None = None,
) -> dict:
    if point is None or roi is None:
        return {
            **unknown("현재 위치 또는 ROI가 확인되지 않아 흰색 표시를 검출하지 않았습니다."),
            "line_candidates": [], "total_segments": 0, "shown_segments": 0,
            "omitted_segments": 0, "classification_status": "not_analyzed",
        }

    height, width = image.shape[:2]
    x0, y0, x1, y1 = (int(v) for v in roi)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(width, x1), min(height, y1)
    if x1 <= x0 or y1 <= y0:
        return {
            **unknown("흰색 선 검색 ROI가 유효하지 않습니다."),
            "line_candidates": [], "total_segments": 0, "shown_segments": 0,
            "omitted_segments": 0, "classification_status": "not_analyzed",
        }

    # White is a *colour candidate*, not yet a lane marking. Text, symbols,
    # arrows, and other white objects are deliberately retained for review.
    hsv = cv2.cvtColor(image[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    mask = hsv_mask(hsv, "white")
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    excluded_pixels = 0
    if exclude_mask is not None:
        if exclude_mask.shape != image.shape[:2] or exclude_mask.dtype != np.uint8:
            raise ValueError("제외 마스크는 원본 이미지 크기의 uint8 배열이어야 합니다.")
        local_exclusion = exclude_mask[y0:y1, x0:x1]
        excluded_pixels = cv2.countNonZero(
            cv2.bitwise_and(mask, local_exclusion)
        )
        mask = cv2.bitwise_and(mask, cv2.bitwise_not(local_exclusion))
    min_length = 8
    max_hough_gap = 4
    found = cv2.HoughLinesP(
        mask, 1, np.pi / 180, threshold=5,
        minLineLength=min_length, maxLineGap=max_hough_gap,
    )
    candidates = []
    rejected_overlap_segments = 0
    if found is not None:
        for ax, ay, bx, by in found[:, 0]:
            dx, dy = int(bx) - int(ax), int(by) - int(ay)
            length = float(np.hypot(dx, dy))
            if length < min_length:
                continue
            if exclude_mask is not None:
                # Even if Hough bridges a narrow masked gap, suppress the
                # entire W segment that intersects an excluded object.
                sample_count = max(abs(dx), abs(dy)) + 1
                sx = np.rint(np.linspace(int(ax), int(bx), sample_count)).astype(np.intp)
                sy = np.rint(np.linspace(int(ay), int(by), sample_count)).astype(np.intp)
                if np.any(local_exclusion[sy, sx]):
                    rejected_overlap_segments += 1
                    continue
            angle = float(np.degrees(np.arctan2(dy, dx)) % 180)
            axis = (
                "horizontal" if min(angle, 180 - angle) <= 22.5 else
                "vertical" if abs(angle - 90) <= 22.5 else "diagonal"
            )
            candidates.append({
                "endpoints": [[int(ax + x0), int(ay + y0)],
                              [int(bx + x0), int(by + y0)]],
                "length_px": round(length, 1),
                "angle_deg": round(angle, 2),
                "orientation": axis,
                "classification_status": "unclassified",
            })

    # Keep every raw W fragment, but display only one representative per
    # connected, collinear group. This is geometry, not lane classification.
    candidates.sort(key=lambda item: item["length_px"], reverse=True)
    for number, segment in enumerate(candidates, 1):
        segment["candidate_id"] = f"W{number}"
        a, b = segment["endpoints"]
        segment["point"] = [round((a[0] + b[0]) / 2), round((a[1] + b[1]) / 2)]
    rules = {
        "angle_tolerance_deg": 8.0,
        "perpendicular_tolerance_px": 2.5,
        "max_gap_px": 12.0,
    }
    groups = group_line_segments(candidates, **rules)
    lookup = {}
    for number, group in enumerate(groups, 1):
        group["group_id"] = f"WG{number}"
        group["classification_status"] = "unclassified"
        a, b = group["endpoints"]
        pa, pb = tuple(round(v) for v in a), tuple(round(v) for v in b)
        px, py = round((a[0] + b[0]) / 2), round((a[1] + b[1]) / 2)
        group["point"] = [px, py]
        for member in group["member_ids"]:
            lookup[member] = group["group_id"]
        cv2.line(overlay, pa, pb, (205, 75, 245), 2, cv2.LINE_AA)
        label = group["group_id"]
        (tw, th), baseline = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, .43, 1)
        tx = max(2, min(px + 5, width - tw - 3))
        ty = max(th + 2, min(py - 5, height - baseline - 2))
        cv2.rectangle(overlay, (tx - 1, ty - th - 1),
                      (tx + tw + 1, ty + baseline + 1), (20, 20, 20), -1)
        cv2.putText(overlay, label, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX,
                    .43, (230, 190, 255), 1, cv2.LINE_AA)
    for segment in candidates:
        segment["group_id"] = lookup[segment["candidate_id"]]

    return {
        "value": None,
        "confidence": None,
        "method": "white_hsv_grouped_hough_candidates_v2",
        "classification_status": "unclassified",
        "stage": "detect_color_only",
        "reason": (
            "흰색 선 조각을 동일 직선 후보로 그룹화하여 표시했습니다. "
            "실선·점선·문자·기타 오브젝트 여부는 후속 검수 대상입니다."
            if candidates else
            "ROI에서 흰색 선 조각을 찾지 못했습니다. 흰색 오브젝트 없음으로 확정하지 않습니다."
        ),
        "roi": [x0, y0, x1, y1],
        "line_candidates": candidates,
        "total_segments": len(candidates),
        "shown_segments": 0,
        "retained_segments": len(candidates),
        "omitted_segments": 0,
        "line_groups": groups,
        "group_count": len(groups),
        "shown_groups": len(groups),
        "grouping_rules": rules,
        "grouping_complete": True,
        "excluded_objects": (
            list(excluded_objects) if excluded_objects is not None
            else (["unspecified_white_mask"] if exclude_mask is not None else [])
        ),
        "excluded_white_pixels": excluded_pixels,
        "rejected_mask_overlap_segments": rejected_overlap_segments,
        "palette_source": "color_ranges.json",
        "detection_rules": {
            "hsv_hue_range": [0, 179],
            "hsv_saturation_range": [0, 65],
            "hsv_value_range": [185, 255],
            "min_segment_length_px": min_length,
            "hough_max_gap_px": max_hough_gap,
            "hough_threshold": 5,
            "angle_restriction": None,
            "coverage_filter": None,
            "mask_overlap_filter": "discard_entire_touching_fragment",
            "classification": "deferred",
            "pixel_exclusion": (
                list(excluded_objects) if excluded_objects is not None
                else (["unspecified_white_mask"] if exclude_mask is not None else [])
            ),
        },
    }
