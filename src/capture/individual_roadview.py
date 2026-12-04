"""Independent roadview WGC originals and observed-only review candidates.

No input-tool capture, window motion, or stage assignment is performed here.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

from src.analysis.findings import unknown
from src.analysis.roadview import colored_guidance, guidance_line, lane_arrows, lane_count, road_presence
from src.storage.individual_capture_index import (
    analysis_report_path, capture_directory, list_individual_capture_files,
    list_legacy_capture_files, require_capture_file,
)
from src.review.stage_types import validate_case_id
from src.geometry.stop_line import detect_roadview_stop_line

APP_LOG = logging.getLogger("map_validator." + __name__.removeprefix("src."))


def _write_json(path: Path, record: dict) -> None:
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def capture_roadview(folder: Path, case_id: str, image: np.ndarray, *, unassigned=False) -> dict:
    validate_case_id(case_id)
    if image is None or not image.size:
        raise ValueError("도로뷰 촬영 이미지가 비었습니다.")
    directory = capture_directory(folder, "roadview", create=True)
    revision = max({0, *list_individual_capture_files(folder, source="roadview"),
                    *list_legacy_capture_files(folder, source="roadview")}) + 1
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("도로뷰 원본 PNG 인코딩 실패")
    # Exclusive reservation ensures a previous image is never overwritten.
    while True:
        raw = directory / f"roadview_r{revision:03d}.png"
        try:
            stream = raw.open("xb")
        except FileExistsError:
            revision += 1
            continue
        try:
            with stream:
                stream.write(encoded.tobytes())
        except BaseException:
            raw.unlink(missing_ok=True)
            raise
        break
    result = {
        "kind": "roadview_individual_capture", "folder": str(folder),
        "case_id": case_id, "revision": revision, "unassigned": unassigned,
        "roadview_image": raw.relative_to(folder).as_posix(),
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    _write_json(directory / f"roadview_r{revision:03d}.json",
                {k:v for k,v in result.items() if k != "folder"})
    APP_LOG.info("[ROADVIEW_CAPTURE] r%03d image=%dx%d unassigned=%s", revision,
                 image.shape[1], image.shape[0], unassigned)
    return result


def analyze_roadview(folder: Path, case_id: str, revision: int, *,
                     model_name: str, stop_line_threshold: float,
                     progress, check_stop) -> dict:
    validate_case_id(case_id)
    raw = require_capture_file(folder, revision, source="roadview")
    image = cv2.imdecode(np.fromfile(str(raw), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("선택한 도로뷰 PNG를 읽을 수 없습니다.")
    check_stop()
    progress("도로 선형 분석: 도로·건물 영역 분할")
    from src.analysis.roadview.road_analysis import RoadSegmenter
    masks = RoadSegmenter(model_name).class_masks(image)
    check_stop()
    road, building = masks["road"], masks["building"]
    semantic = {"road_ratio": round(float(np.mean(road)), 4),
                "building_ratio": round(float(np.mean(building)), 4),
                "model_name": model_name}
    progress("도로 선형 분석: 정지선·노면표시 후보")
    observed = {
        "road_exists": road_presence.detect_road_presence(road, building),
        "stop_line": detect_roadview_stop_line(image, road, image.copy(), threshold=stop_line_threshold),
        "center_line": unknown("실도로 중앙선 구분 기준은 아직 검증되지 않았습니다."),
        "white_marking_candidates": unknown("실도로 흰선 그룹 검출은 아직 연결되지 않았습니다."),
        "lane_count": lane_count.detect_lane_count("before"),
        "lane_arrows": lane_arrows.detect_lane_arrows(),
        "guidance_line": guidance_line.detect_guidance_line(),
        "routes": unknown("단일 도로뷰 사진의 주행 경로 연결 검출은 아직 구현되지 않았습니다."),
    }
    # An arbitrary single image has no verified approach pose. The existing
    # approach stop-line detector can offer positive evidence, not absence.
    stop = observed["stop_line"]
    if stop["value"] is False:
        stop["detector_value"] = False
        stop["value"] = None
        stop["reason"] += " 촬영 단계·방향 미지정이므로 부재는 판단 보류합니다."
    observed["colored_guidance"], strokes = colored_guidance.detect_colored_guidance(image)
    check_stop()
    candidates = []

    def add(category, label, color, *, polygons=(), paths=(), metadata=None, kind="candidate"):
        if not polygons and not paths:
            return
        candidates.append({"id": f"{category}:{label}", "category": category,
                           "label": label, "color": color, "polygons": list(polygons),
                           "paths": list(paths), "point": None, "debug": False,
                           "type": kind, "metadata": metadata or {}})

    def rectangle(bounds):
        x0,y0,x1,y1 = map(int,bounds)
        return [[x0,y0],[x1-1,y0],[x1-1,y1-1],[x0,y1-1]] if x1>x0 and y1>y0 else []

    for name, label, color in (("road", "도로 영역", "#28b463"),
                               ("building", "건물 영역", "#ee6666")):
        contours,_ = cv2.findContours(np.uint8(masks[name] != 0), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        polygons = [cv2.approxPolyDP(c,1.2,True).reshape(-1,2).tolist()
                    for c in contours if cv2.contourArea(c) >= 64]
        polygons = [p for p in polygons if len(p)>=3]
        add("의미 분할", label, color, polygons=polygons,
            metadata={"reason":"SegFormer 분할 영역 외곽 후보"})
    presence = observed["road_exists"]
    stop_evidence = stop.get("evidence", {})
    for bounds,label,color in ((presence.get("roi"),"전방 도로 ROI","#28b463"),
                               (stop_evidence.get("roi"),"정지선 ROI","#cc8620")):
        if bounds:
            box = rectangle(bounds)
            if box:
                add("ROI",label,color,polygons=[box],kind="roi")
    endpoints = stop_evidence.get("endpoints")
    if endpoints:
        add("정지선 후보","G1","#d24ad0",paths=[endpoints],metadata=stop)
    for i,(x,y,w,h) in enumerate(strokes,1):
        box = rectangle((x,y,x+w,y+h))
        if box:
            add("컬러 노면선 후보",f"U{i}","#bf7c20",polygons=[box],
                metadata=observed["colored_guidance"])
    check_stop()
    report = {
        "schema_version": 1, "kind": "roadview_individual_analysis",
        "case_id": case_id, "revision": revision,
        "unassigned": folder.parent.name == "_unassigned_roadview",
        "roadview_image": raw.relative_to(folder).as_posix(),
        "analyzed_at_utc": datetime.now(timezone.utc).isoformat(),
        "capture_pose": None, "status": "candidate_needs_review",
        "semantic_evidence": semantic, "roadview_observed": observed,
        "overlay_candidates": candidates,
    }
    capture_directory(folder, "roadview", create=True)
    report_path = analysis_report_path(folder, revision, source="roadview")
    report["analysis_report"] = report_path.relative_to(folder).as_posix()
    _write_json(report_path, report)
    APP_LOG.debug("[ROADVIEW_ANALYSIS] r%03d semantic=%s observed=%s overlays=%d",
                  revision, semantic, observed, len(candidates))
    APP_LOG.info("[ROADVIEW_ANALYSIS] r%03d 완료 · overlays=%d", revision, len(candidates))
    return {**report, "folder": str(folder)}
