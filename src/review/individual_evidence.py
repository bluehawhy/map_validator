"""Serializable per-candidate evidence geometry in original PNG coordinates."""
from __future__ import annotations


def build_overlay_candidates(record: dict) -> list[dict]:
    """Use final groups by default; keep original fragments in a debug category.

    Older reports without outlines retain a clearly labelled bounding-box fallback.
    All detection data and confidence/measurement fields remain in checks.
    """
    checks = record.get("checks", {})
    items: list[dict] = []

    def add(category, label, color, *, paths=(), polygons=(), point=None,
            source=None, debug=False, kind="candidate"):
        if not paths and not polygons and point is None:
            return
        items.append({
            "id": f"{category}:{label}", "category": category, "label": label,
            "color": color, "paths": list(paths), "polygons": list(polygons),
            "point": point, "debug": debug, "type": kind,
            "metadata": source or {},
        })

    def rect(bounds):
        if not bounds or len(bounds) != 4:
            return []
        x0, y0, x1, y1 = bounds
        if x1 <= x0 or y1 <= y0:
            return []
        return [[x0, y0], [x1 - 1, y0], [x1 - 1, y1 - 1], [x0, y1 - 1]]

    for key, label, color in (
        ("stop_line", "STOP ROI", "#ffab30"),
        ("guidance_lines", "GUIDE ROI", "#d94beb"),
        ("approach_paths", "PATH ROI", "#65d8e6"),
    ):
        box = rect(checks.get(key, {}).get("roi"))
        if box:
            add("ROI", label, color, polygons=[box], point=box[0], kind="roi")

    marker = record.get("red_marker", {})
    for label, color, point in (
        (("CENTER FALLBACK (빨간점 미확인)" if marker.get("point_source") == "viewport_center"
          else "CURRENT POSITION?"), "#ffff00", marker.get("point")),
        ("CANVAS CENTER", "#00b4ff", marker.get("canvas_center")),
    ):
        if point is not None:
            add("위치", label, color, point=point, kind="point")

    for region in checks.get("ui_text_exclusion", {}).get("regions", []):
        box = rect(region.get("bbox"))
        if box:
            add("UI 문자 제외 영역", str(region.get("id", "UI")), "#aaaaaa",
                polygons=[box], point=box[0], source=region, kind="roi")

    for key, category, color in (
        ("stop_line", "정지선 (G)", "#e650e6"),
        ("center_line", "중앙선 (C)", "#00bfff"),
        ("white_marking_candidates", "흰선 (WG)", "#f54bcd"),
        ("lane_line", "실선 (L)", "#f54bcd"),
        ("dashed_lane_line", "점선 (D)", "#65ff90"),
    ):
        finding = checks.get(key) or {}
        groups = finding.get("line_groups") or []
        segments = finding.get("line_candidates") or []
        if not groups and "line_groups" not in finding:
            groups = segments  # Historical ungrouped W records.
        lookup = {s.get("candidate_id"): s for s in segments}
        for group in groups:
            label = group.get("group_id") or group.get("candidate_id")
            endpoints = group.get("endpoints")
            paths = group.get("paths") or ([endpoints] if endpoints and len(endpoints) >= 2 else [])
            if key == "dashed_lane_line":
                paths = [lookup[mid]["endpoints"] for mid in group.get("member_ids", [])
                         if mid in lookup and lookup[mid].get("endpoints")]
            if label:
                add(category, label, color, paths=paths, point=group.get("point"),
                    source=group)
        if key in ("stop_line", "center_line", "white_marking_candidates"):
            for segment in segments:
                label = segment.get("candidate_id")
                endpoints = segment.get("endpoints")
                if label and endpoints:
                    add("원시 선분 · " + category, label, color, paths=segment.get("paths") or [endpoints],
                        point=segment.get("point"), source=segment, debug=True)

    for key, category, color in (
        ("guidance_lines", "유도선 (U)", "#d255eb"),
        ("approach_paths", "진입 경로 (P)", "#87bedc"),
        ("intersection_paths", "교차로 경로 (I)", "#ffa000"),
        ("exit_paths", "진출 경로 (E)", "#3c96ff"),
        ("width_undetermined_paths", "굵기 판단 보류 (Q)", "#aaaaaa"),
    ):
        for group in (checks.get(key) or {}).get("groups", []):
            label = group.get("candidate_id") or group.get("group_id")
            if not label:
                continue
            outlines = group.get("contours")
            if not outlines:
                box = rect(group.get("bbox"))
                outlines = [box] if box else []
                label += " (기존 경계 상자)"
            add(category, label, color, polygons=outlines, point=group.get("point"),
                source=group)
            if key == "approach_paths":
                for i,bridge in enumerate(group.get("arrow_bridges",[]),1):
                    add("진입 경로 가림 연결 (추정)",f"{label}-A{i}",color,
                        paths=[[bridge["from_point"],bridge["to_point"]]],
                        source=bridge,kind="route")

        if key == "exit_paths":
            route_info = record.get("route_analysis", {})
            routes = record.get("routes", [])
            complete = [r for r in routes if r.get("status") == "connected_candidate"]
            incomplete = route_info.get("incomplete_routes")
            if incomplete is None:
                incomplete = [r for r in routes if r.get("status") != "connected_candidate"]
            for category, candidates in (("경로선",complete),("미완성 경로",incomplete)):
                for route in candidates:
                    label = route["route_id"]
                    parts = route.get("parts", [])
                    # New analyses store branch-specific source-mask contours.
                    # For older records, use candidate contours, not skeleton strokes.
                    outlines = route.get("outline_polygons")
                    if outlines is None:
                        ids = {route["approach_id"], *route.get("intersection_ids",[]), *route.get("exit_ids",[])}
                        outlines = [contour for check in ("approach_paths","intersection_paths","exit_paths")
                                    for group in checks.get(check,{}).get("groups",[])
                                    if group.get("candidate_id") in ids
                                    for contour in group.get("contours",[])]
                    gaps = [p["points"] for p in parts if p.get("kind") == "inferred_gap"]
                    add(category, label, "#ffd700", paths=gaps, polygons=outlines,
                        point=route.get("start_point"), source={
                            k:v for k,v in route.items() if k not in ("parts","outline_polygons")
                        }, kind="route")
                    if not parts and route.get("start_point") is None:
                        continue
                    items[-1]["parent_label"] = route["approach_id"]

    for candidate in (checks.get("road_arrows") or {}).get("candidates", []):
        label = candidate.get("candidate_id")
        if label:
            polygon = candidate.get("polygon") or rect(candidate.get("bbox"))
            add("노면 화살표 (A)", label, "#5fff37",
                polygons=[polygon] if polygon else [], point=candidate.get("point"),
                source=candidate)
    return items
