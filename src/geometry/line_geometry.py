"""Conservative extraction of a colored route from an HD_3D Tool screenshot.

A cyan entry line, orange intersection connector and blue exit line encode
the planned map path. Their ordering and signed turn angle can be estimated
in the 2D map image, without touching the running application.

This does not reconstruct 3D world coordinates or prove lane connectivity.
When the colors are missing, fragmented or ambiguous, return 'unknown'.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
from itertools import product
from math import atan2, degrees
from typing import Any

import cv2
import numpy as np


@dataclass
class _Line:
    name: str
    a: np.ndarray
    b: np.ndarray
    center: np.ndarray
    span: float
    area: int

    @property
    def ends(self) -> tuple[np.ndarray, np.ndarray]:
        return self.a, self.b


def _viewport_edges(image: np.ndarray) -> tuple[int, int] | None:
    """Locate the fixed UI/map transitions, not the longest dark map run.

    Neutral gray UI bands are distinct from the black drawing background.
    Only look for the upper/lower transitions in their respective outer
    portions of the window. Interior road/label rows do not split the map.
    Both boundaries must be supported before the centre can be trusted.
    """
    h, w = image.shape[:2]
    if h < 100 or w < 80:
        return None
    high = image.max(axis=2).astype(np.int16)
    low = image.min(axis=2).astype(np.int16)
    neutral = np.mean((high - low <= 25) & (low >= 32), axis=1) >= .65
    black = high < 30
    side = max(1, round(w * .15))
    map_row = ((black.mean(axis=1) >= .50) |
               ((black[:, :side].mean(axis=1) >= .55) &
                (black[:, -side:].mean(axis=1) >= .55)))

    # Require a band of supporting rows on either side of the transition.
    # The first/last row itself must be consistent with the chosen boundary.
    tops = [
        y for y in range(max(5, round(h * .08)), min(h-5, round(h * .45)))
        if neutral[y-1] and map_row[y]
        and np.count_nonzero(neutral[y-5:y]) >= 3
        and np.count_nonzero(map_row[y:y+5]) >= 3
    ]
    bottoms = [
        y for y in range(max(5, round(h * .70)), h-4)
        if map_row[y-1] and neutral[y]
        and np.count_nonzero(map_row[y-5:y]) >= 3
        and np.count_nonzero(neutral[y:y+5]) >= 3
    ]
    if not tops or not bottoms:
        return None
    top, bottom = tops[0], bottoms[-1]
    if bottom-top < round(h*.45):
        return None
    return top, bottom


def _canvas(image: np.ndarray, *, diagnostics: dict | None = None) -> tuple[int, int]:
    """Identify the dark map viewport, bridging short internal bright bands.

    The map can contain long horizontal road markings and status text. Such
    rows must not turn the lower half of the viewport into a separate canvas.
    Only bridge gaps between observed dark runs; never extend the outside
    edges by padding. A nearly all-bright band is treated as a UI separator.
    """
    h, w = image.shape[:2]
    viewport = _viewport_edges(image)
    if viewport is not None:
        if diagnostics is not None:
            diagnostics.update(method="ui_viewport_edges", edges_confirmed=True)
        logging.getLogger("map_validator." + __name__.removeprefix("src.")).debug(
            "[CANVAS_ANALYSIS] method=ui_viewport_edges image=%dx%d canvas_y=%s edges_confirmed=True",
            w, h, viewport,
        )
        return viewport

    dark = np.mean(np.max(image, axis=2) < 82, axis=1)
    good = dark >= 0.52
    max_gap = max(8, round(h * .05))
    min_gap_dark_median = .15

    # Half-open row intervals, in original image coordinates.
    raw_runs = []
    start = None
    for i in range(h + 1):
        active = i < h and bool(good[i])
        if active and start is None:
            start = i
        if not active and start is not None:
            raw_runs.append((start, i))
            start = None

    merged = []
    bridged_gaps = []
    for top, bottom in raw_runs:
        if merged:
            prev_top, prev_bottom = merged[-1]
            gap = top - prev_bottom
            if (0 < gap <= max_gap
                    and float(np.median(dark[prev_bottom:top])) >= min_gap_dark_median):
                merged[-1] = (prev_top, bottom)
                bridged_gaps.append((prev_bottom, top))
                continue
        merged.append((top, bottom))

    best = max(merged, key=lambda bounds: bounds[1] - bounds[0], default=(0, 0))
    raw_best = max(raw_runs, key=lambda bounds: bounds[1] - bounds[0], default=(0, 0))
    fallback = best[1] - best[0] < max(60, h // 5)
    if fallback:
        best = (max(0, int(h * .15)), max(1, int(h * .97)))

    if diagnostics is not None:
        diagnostics.update(method="ratio_fallback" if fallback else "dark_rows_fallback",
                           edges_confirmed=False)
    logging.getLogger("map_validator." + __name__.removeprefix("src.")).debug(
        "[CANVAS_ANALYSIS] method=dark_rows_fallback image=%dx%d dark_row_threshold=0.52 "
        "max_gap_px=%d min_gap_dark_median=%.2f raw_best=%s "
        "raw_runs=%d merged_runs=%d bridged_gap_count=%d bridged_gaps=%s "
        "canvas_y=%s fallback=%s",
        w, h, max_gap, min_gap_dark_median, raw_best, len(raw_runs),
        len(merged), len(bridged_gaps), bridged_gaps[:30], best, fallback,
    )
    return best


def _components(mask: np.ndarray, name: str, offset: int, limit: int = 22) -> list[_Line]:
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    lines: list[_Line] = []
    for index in range(1, count):
        x, y, w, h, area = (int(x) for x in stats[index])
        if area < 9 or max(w, h) < 9:
            continue
        ys, xs = np.where(labels[y:y + h, x:x + w] == index)
        points = np.column_stack((xs + x, ys + y + offset)).astype(np.float64)
        if len(points) < 3:
            continue
        center = np.mean(points, axis=0)
        _, _, vt = np.linalg.svd(points - center, full_matrices=False)
        axis = vt[0]
        projections = (points - center) @ axis
        lo = np.quantile(projections, .04)
        hi = np.quantile(projections, .96)
        a = center + lo * axis
        b = center + hi * axis
        span = float(np.linalg.norm(b - a))
        if span < 7:
            continue
        lines.append(_Line(name, a, b, center, span, area))
    return sorted(lines, key=lambda item: (item.span, item.area), reverse=True)[:limit]


def _int_pt(point: np.ndarray) -> list[int]:
    return [int(round(float(point[0]))), int(round(float(point[1])))]


def extract_line_geometry(image: np.ndarray) -> tuple[dict[str, Any], np.ndarray]:
    """Trace colored entry -> connector -> exit and draw its evidence overlay."""
    h, w = image.shape[:2]
    if image.ndim != 3 or image.shape[2] < 3:
        raise ValueError("입력도구 이미지가 BGR 컬러 화면이 아닙니다.")
    top, bottom = _canvas(image)
    hsv = cv2.cvtColor(image[top:bottom], cv2.COLOR_BGR2HSV)
    # Cyan entry, orange connector, blue exit. Ignore low saturation text/UI.
    specs = {
        "entry_cyan": ((78, 105, 125), (101, 255, 255)),
        "connector_orange": ((5, 125, 130), (25, 255, 255)),
        "exit_blue": ((103, 110, 90), (134, 255, 255)),
    }
    masks: dict[str, np.ndarray] = {}
    candidates: dict[str, list[_Line]] = {}
    for name, (lower, upper) in specs.items():
        mask = cv2.inRange(hsv, np.array(lower), np.array(upper))
        # Remove single-pixel compression noise while retaining thin paths.
        mask = cv2.morphologyEx(
            mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)
        )
        masks[name] = mask
        candidates[name] = _components(mask, name, top)
    counts = {key: len(value) for key, value in candidates.items()}
    overlay = image.copy()
    report: dict[str, Any] = {
        "status": "unknown",
        "expected_turn": "unknown",
        "turn_angle_deg": None,
        "canvas_rows": [int(top), int(bottom)],
        "component_counts": counts,
        "method": "hsv_route_entry_connector_exit_v1",
        "warning": (
            "색상 기반 2D 선형 추정이며 HD_3D Tool의 실제 3D 좌표, "
            "차선 연결이나 회전 가능성을 확정하지 않습니다."
        ),
    }
    if any(not components for components in candidates.values()):
        report["reason"] = "하늘색 진입선, 주황색 연결선, 파란색 진출선 중 일부를 찾지 못했습니다."
        cv2.putText(overlay, "ROUTE: UNKNOWN (missing color)", (16, max(top + 32, 40)),
                    cv2.FONT_HERSHEY_SIMPLEX, .7, (0, 0, 255), 2)
        return report, overlay

    diagonal = float(np.hypot(w, bottom - top))
    screen_center = np.array([w / 2., (top + bottom) / 2.])
    options = []
    for entry, connector, exit_line in product(
        candidates["entry_cyan"], candidates["connector_orange"],
        candidates["exit_blue"]
    ):
        if entry.span < max(10., diagonal * .012) or exit_line.span < max(10., diagonal * .012):
            continue
        if connector.span < max(7., diagonal * .008):
            continue
        for connector_start, connector_end in (
            (connector.a, connector.b), (connector.b, connector.a)
        ):
            entry_near, entry_far = min(
                ((entry.a, entry.b), (entry.b, entry.a)),
                key=lambda pair: np.linalg.norm(pair[0] - connector_start),
            )
            exit_near, exit_far = min(
                ((exit_line.a, exit_line.b), (exit_line.b, exit_line.a)),
                key=lambda pair: np.linalg.norm(pair[0] - connector_end),
            )
            gap_in = float(np.linalg.norm(entry_near - connector_start))
            gap_out = float(np.linalg.norm(exit_near - connector_end))
            center_offset = float(np.linalg.norm(connector.center - screen_center))
            # Prefer spatial continuity and intersection near the map center.
            cost = gap_in + gap_out + center_offset * .15
            options.append((cost, gap_in, gap_out, entry, connector, exit_line,
                            entry_far, connector_start, connector_end, exit_far))

    if not options:
        report["reason"] = "연결할 수 있는 길이의 색상 선형이 부족합니다."
        return report, overlay
    options.sort(key=lambda item: item[0])
    # Multiple similarly close, differently oriented line chains are common
    # in a full HD map. Do not label an arbitrary chain as the selected route.
    best_cost = options[0][0]
    alternate = next(
        (
            item for item in options[1:]
            if (
                item[3] is not options[0][3]
                or item[4] is not options[0][4]
                or item[5] is not options[0][5]
                or not np.array_equal(item[7], options[0][7])
            )
        ),
        None,
    )
    ambiguous = bool(
        alternate is not None
        and alternate[0] - best_cost < max(9., diagonal * .015)
    )
    report["ambiguous_path_choices"] = ambiguous
    (_, gap_in, gap_out, entry, connector, exit_line,
     entry_far, connector_start, connector_end, exit_far) = options[0]

    max_gap = max(18., diagonal * .055)
    report["join_gaps_px"] = {
        "entry_to_connector": round(gap_in, 1),
        "connector_to_exit": round(gap_out, 1),
        "max_accepted": round(max_gap, 1),
    }
    report["path_points"] = {
        "entry": _int_pt(entry_far),
        "connector_start": _int_pt(connector_start),
        "connector_end": _int_pt(connector_end),
        "exit": _int_pt(exit_far),
    }
    # OpenCV screen coordinates have y pointing down. Cross > 0 => right turn.
    inbound = connector_start - entry_far
    outbound = exit_far - connector_end
    in_norm = float(np.linalg.norm(inbound))
    out_norm = float(np.linalg.norm(outbound))
    if in_norm < 8 or out_norm < 8:
        report["reason"] = "진입 또는 진출 선형 방향을 판단할 수 없습니다."
    else:
        cross = float(inbound[0] * outbound[1] - inbound[1] * outbound[0])
        dot = float(np.dot(inbound, outbound))
        angle = degrees(atan2(cross, dot))
        report["turn_angle_deg"] = round(angle, 1)
        if gap_in > max_gap or gap_out > max_gap:
            report["reason"] = "색상 선형 사이 간격이 커서 하나의 경로로 확인할 수 없습니다."
        elif ambiguous:
            report["reason"] = (
                "연결 가능한 색상 선형이 여러 개라 어느 경로가 선택됐는지 "
                "스크린샷만으로 확정할 수 없습니다."
            )
        else:
            report["status"] = "candidate"
            if abs(angle) < 28:
                report["expected_turn"] = "straight"
            elif 28 <= angle <= 150:
                report["expected_turn"] = "right"
            elif -150 <= angle <= -28:
                report["expected_turn"] = "left"
            else:
                report["status"] = "unknown"
                report["reason"] = "진행 방향이 역방향으로 보입니다. 선택된 경로를 확인하세요."

    palette = ((0, 240, 240), (0, 170, 255), (255, 120, 50))
    for line, color in zip((entry, connector, exit_line), palette):
        cv2.line(overlay, tuple(_int_pt(line.a)), tuple(_int_pt(line.b)), color, 3)
        cv2.circle(overlay, tuple(_int_pt(line.center)), 5, color, -1)
    points = [entry_far, connector_start, connector_end, exit_far]
    for p1, p2 in zip(points, points[1:]):
        cv2.arrowedLine(overlay, tuple(_int_pt(p1)), tuple(_int_pt(p2)),
                        (255, 255, 255), 2, tipLength=.16)
    text = f"ROUTE: {report['expected_turn'].upper()} / {report['status'].upper()}"
    cv2.putText(overlay, text, (16, max(top + 32, 40)),
                cv2.FONT_HERSHEY_SIMPLEX, .65, (255, 255, 255), 2)
    return report, overlay


def compare_with_roadview(
    geometry: dict[str, Any],
    road_candidate: dict[str, Any],
    road_shape: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare map-route turn topology with visual road-shape evidence.

    This is a qualitative candidate comparison, NOT camera calibration,
    coordinate matching, or a definitive road/turn-lane validation.
    """
    expected = geometry.get("expected_turn", "unknown")
    shape = road_shape or {}
    curve = (
        shape.get("curve_direction", "undetermined")
        if shape.get("status") == "candidate"
        else "unknown"
    )
    base: dict[str, Any] = {
        "status": "insufficient_evidence",
        "expected_turn": expected,
        "roadview_curve_direction": curve,
        "input_turn_angle_deg": geometry.get("turn_angle_deg"),
        "warning": (
            "스크린샷만으로 지도 선형을 로드뷰 3D 좌표에 정합할 수 없습니다. "
            "원근·카메라 위치·가림과 실제 차선 분기를 반드시 직접 확인해야 합니다."
        ),
    }
    if geometry.get("status") != "candidate":
        base["reason"] = geometry.get(
            "reason", "입력툴의 하늘색-주황색-파란색 연결 선형 추출이 불완전합니다."
        )
        return base
    if expected not in {"left", "right", "straight"}:
        base["reason"] = "입력툴 경로의 회전 방향이 불명확합니다."
        return base

    if expected == "straight":
        base["reason"] = (
            "입력툴의 진입·연결·진출 경로는 직진 후보입니다. "
            "로드뷰 한 장만으로 동일한 3D 직진 선형인지는 판단할 수 없습니다."
        )
        return base

    side = f"{expected}_candidate"
    score_key = f"{expected}_score"
    side_found = bool(road_candidate.get(side, False))
    base["roadview_side_candidate"] = side_found
    base["roadview_side_score"] = road_candidate.get(score_key)

    if curve == expected and side_found:
        base["status"] = "geometry_consistent_candidate"
        base["reason"] = (
            "입력툴의 예상 회전 방향과 로드뷰의 도로 중심 경로 휘어짐 및 "
            "해당 측면 도로 후보가 같은 방향입니다."
        )
    elif curve in {"left", "right"} and curve != expected and not side_found:
        base["status"] = "possible_mismatch_review"
        base["reason"] = (
            "입력툴의 예상 회전 방향과 로드뷰 중심 도로 경로가 서로 다르고 "
            "해당 측면 도로 후보도 검출되지 않았습니다."
        )
    elif side_found or curve == expected:
        base["status"] = "direction_consistent_candidate"
        base["reason"] = (
            "입력툴 경로의 회전 방향과 로드뷰의 일부 방향 단서가 일치하지만, "
            "같은 도로 선형인지 확정할 수 없습니다."
        )
    else:
        base["reason"] = (
            "입력툴 경로에 대응하는 로드뷰 도로 형태가 충분히 확인되지 않았습니다. "
            "다른 촬영 위치나 더 많은 화면이 필요할 수 있습니다."
        )
    return base
