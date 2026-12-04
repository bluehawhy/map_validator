"""Read-only RGB diagnostics for individual input-tool review candidates."""
from __future__ import annotations

import json

import cv2
import numpy as np

from src.core.app_logging import TRACE
from src.analysis.input_tool.color_config import load_color_config


def _histogram(bgr: np.ndarray, expected_rgb=None) -> dict:
    rgb = bgr[:, ::-1].astype(np.int32)
    n = len(rgb)
    if not n:
        return {"pixel_count": 0, "unique_rgb_count": 0, "dominant_rgb": None,
                "dominant_ratio": None, "min_rgb": None, "max_rgb": None,
                "exact_match_ratio": None, "histogram": []}
    packed = (rgb[:, 0] << 16) | (rgb[:, 1] << 8) | rgb[:, 2]
    values, counts = np.unique(packed, return_counts=True)
    order = np.argsort(-counts, kind="stable")
    hist = [{"rgb": [int(v >> 16), int((v >> 8) & 255), int(v & 255)],
             "count": int(c), "ratio": round(int(c) / n, 6)}
            for v, c in zip(values[order], counts[order])]
    return {"pixel_count": n, "unique_rgb_count": len(hist),
            "dominant_rgb": hist[0]["rgb"], "dominant_ratio": hist[0]["ratio"],
            "min_rgb": rgb.min(axis=0).tolist(), "max_rgb": rgb.max(axis=0).tolist(),
            "exact_match_ratio": (round(float(np.all(rgb == expected_rgb, axis=1).mean()), 6)
                                  if expected_rgb is not None else None),
            "histogram": hist}


def _profile(source, mask, origin, expected_rgb=None, endpoints=None):
    ys, xs = np.nonzero(mask)
    pixels = source[ys, xs]
    result = _histogram(pixels, expected_rgb)
    x = xs + origin[0]
    y = ys + origin[1]
    if not len(xs):
        result["position_bins"] = {}
        return result
    axes = {"x": (x, float(x.min()), float(x.max())),
            "y": (y, float(y.min()), float(y.max()))}
    if endpoints is not None:
        a, b = np.asarray(endpoints, dtype=float)
        d = b - a
        length = float(np.linalg.norm(d))
        if length:
            axes["along_line"] = (((x-a[0])*d[0] + (y-a[1])*d[1])/length, 0., length)
    bins = {}
    for name, (v, lo, hi) in axes.items():
        if hi == lo:
            indices = np.full(len(v), 2, dtype=int)
        else:
            indices = np.clip(np.floor((v-lo)/(hi-lo)*5).astype(int), 0, 4)
        rows = []
        for i in range(5):
            sel = indices == i
            stats = _histogram(pixels[sel], expected_rgb)
            stats["bin"] = i + 1
            stats["position_range"] = [round(lo + (hi-lo)*i/5, 2),
                                       round(lo + (hi-lo)*(i+1)/5, 2)]
            stats["bbox"] = ([int(x[sel].min()), int(y[sel].min()),
                              int(x[sel].max())+1, int(y[sel].max())+1]
                             if sel.any() else None)
            rows.append(stats)
        bins[name] = rows
    result["position_bins"] = bins
    return result


def _region_profiles(image, origin, geometry, core, expected_rgb=None,
                     endpoints=None, matched=None):
    """Geometry and matched masks are distinct; neither rewrites the source."""
    x0, y0, x1, y1 = geometry
    source = image[y0:y1, x0:x1]
    ring = cv2.dilate(core, np.ones((5, 5), np.uint8))
    ring = cv2.bitwise_and(ring, cv2.bitwise_not(core))
    profiles = {"core": _profile(source, core, origin, expected_rgb, endpoints),
                "surroundings": _profile(source, ring, origin, expected_rgb, endpoints)}
    if matched is not None:
        profiles["mask_matched"] = _profile(source, matched, origin, expected_rgb, endpoints)
    return profiles


def component_rgb_diagnostics(image, component, original_mask, origin, expected_rgb):
    """U/P: use actual component (including closing gaps), not a filled contour."""
    x, y = origin
    h, w = component.shape
    ih, iw = image.shape[:2]
    x0, y0, x1, y1 = max(0, x-2), max(0, y-2), min(iw, x+w+2), min(ih, y+h+2)
    core = np.zeros((y1-y0, x1-x0), np.uint8)
    matched = np.zeros_like(core)
    core[y-y0:y-y0+h, x-x0:x-x0+w] = component
    matched[y-y0:y-y0+h, x-x0:x-x0+w] = cv2.bitwise_and(component, original_mask)
    return {"source": "original_bgr_image_converted_to_rgb", "sampling": "connected_component_after_close",
            "reference": {"rgb": expected_rgb}, "bounds": [x0,y0,x1,y1],
            "profiles": _region_profiles(image, (x0,y0), (x0,y0,x1,y1), core,
                                         expected_rgb, matched=matched)}


def _geometry_diagnostics(image, candidate, reference, member_paths=None):
    endpoints = candidate.get("endpoints")
    polygon = candidate.get("polygon")
    paths = candidate.get("paths") or member_paths or ([endpoints] if endpoints else [])
    vertices = [p for path in paths for p in path] if paths else polygon
    if not vertices:
        return None
    vertices = np.asarray(vertices, dtype=float)
    h, w = image.shape[:2]
    x0, y0 = max(0, int(np.floor(vertices[:,0].min()))-4), max(0, int(np.floor(vertices[:,1].min()))-4)
    x1, y1 = min(w, int(np.ceil(vertices[:,0].max()))+5), min(h, int(np.ceil(vertices[:,1].max()))+5)
    if x0 >= x1 or y0 >= y1:
        return None
    core = np.zeros((y1-y0, x1-x0), np.uint8)
    offset = np.array([x0, y0])
    if paths:
        for path in paths:
            pts = np.rint(np.asarray(path) - offset).astype(np.int32)
            cv2.polylines(core, [pts], False, 255, 1, cv2.LINE_8)
    else:
        pts = np.rint(vertices-offset).astype(np.int32)
        cv2.fillPoly(core, [pts], 255)
    source = image[y0:y1, x0:x1]
    expected_rgb = reference.get("rgb")
    matched = None
    # A separate reference match inside the 5px-wide sampled vicinity.
    # These are diagnostic matches, not the original detector mask.
    if expected_rgb is not None:
        bgr = tuple(reversed(expected_rgb))
        tolerance = reference.get("tolerance_per_channel", 0)
        matched = cv2.inRange(source, tuple(max(0,v-tolerance) for v in bgr),
                             tuple(min(255,v+tolerance) for v in bgr))
    elif "hsv_lower" in reference:
        hsv = cv2.cvtColor(source, cv2.COLOR_BGR2HSV)
        matched = cv2.inRange(hsv, tuple(reference["hsv_lower"]), tuple(reference["hsv_upper"]))
    if matched is not None:
        matched = cv2.bitwise_and(matched, cv2.dilate(core, np.ones((5,5), np.uint8)))
    profiles = _region_profiles(image, (x0,y0), (x0,y0,x1,y1), core,
                                expected_rgb, endpoints, matched)
    if matched is not None:
        profiles["reference_matched_nearby"] = profiles.pop("mask_matched")
    return {"source": "original_bgr_image_converted_to_rgb",
            "sampling": ("member_centerlines_1px" if member_paths else
                         "candidate_centerline_1px" if paths else "filled_candidate_polygon"),
            "reference": reference, "bounds": [x0,y0,x1,y1], "profiles": profiles}


def _log_summary(stats):
    return {k: v for k, v in stats.items() if k not in ("histogram", "position_bins")} | {
        "top_rgb": stats["histogram"][:8],
        "position_bins": {axis: [{"bin": b["bin"], "bbox": b["bbox"],
                                  "pixel_count": b["pixel_count"],
                                  "dominant_rgb": b["dominant_rgb"],
                                  "dominant_ratio": b["dominant_ratio"],
                                  "exact_match_ratio": b["exact_match_ratio"]}
                                 for b in bins]
                          for axis, bins in stats.get("position_bins", {}).items()}}


def attach_candidate_rgb_diagnostics(image, checks, logger, revision):
    config = load_color_config()
    palette = config["blue_markings"]
    failures = 0
    failure_examples = []
    trace_enabled = logger.isEnabledFor(TRACE)
    for key, finding in checks.items():
        if key == "ui_text_exclusion" or not isinstance(finding, dict):
            continue
        if key in ("stop_line", "guidance_lines", "approach_paths", "exit_paths",
                   "width_undetermined_paths", "intersection_paths"):
            name = {"stop_line":"stop_line", "guidance_lines":"guidance",
                    "approach_paths":"approach_path", "exit_paths":"guidance",
                    "width_undetermined_paths":"guidance", "intersection_paths":"intersection_path"}[key]
            reference = {"rgb": palette["colors"][name]["rgb"],
                         "tolerance_per_channel": palette["tolerance_per_channel"]}
        elif key == "center_line":
            reference = dict(config["colors"]["yellow"])
        elif key.startswith("white_marking_candidates"):
            reference = dict(config["colors"]["white"])
        elif key == "road_arrows":
            reference = {"green": config["colors"]["green"],
                         "white": config["colors"]["white"],
                         "gray_background": config["road_arrow"]["gray_background"]}
        else:
            continue
        segments = finding.get("line_candidates", [])
        lookup = {s.get("candidate_id"): s for s in segments}
        for stage in ("line_candidates", "first_pass_line_groups", "line_groups", "groups", "candidates"):
            for candidate in finding.get(stage, []):
                cid = candidate.get("group_id") if stage in ("line_groups", "first_pass_line_groups") else candidate.get("candidate_id")
                cid = cid or candidate.get("group_id")
                try:
                    diag = candidate.get("rgb_analysis")
                    if diag is None:
                        paths = [lookup[mid]["endpoints"] for mid in candidate.get("member_ids", [])
                                 if mid in lookup and lookup[mid].get("endpoints")]
                        diag = _geometry_diagnostics(image, candidate, reference, paths)
                    if diag is None:
                        continue
                    width = candidate.get("width_analysis")
                    if width is not None and trace_enabled:
                        summary = {k: v for k, v in width.items() if k != "width_samples_px"}
                        logger.log(TRACE,"[WIDTH_ANALYSIS] revision=%s type=%s candidate=%s source=%s bbox=%s classification=%s reason=%s rules=%s width=%s",
                                    revision, key, cid, candidate.get("source_candidate_id", cid),
                                    candidate.get("bbox"), candidate.get("width_classification", key),
                                    candidate.get("width_classification_reason"), candidate.get("width_rules"),
                                    json.dumps(summary, ensure_ascii=False, separators=(",", ":")))
                    # Keep complete histograms in JSON; log compact per-position summaries.
                    candidate["rgb_analysis"] = diag
                    if trace_enabled:
                        logger.log(TRACE, "[RGB_ANALYSIS] revision=%s type=%s stage=%s candidate=%s geometry=%s reference=%s sampling=%s profiles=%s",
                                   revision, key, stage, cid,
                                   candidate.get("endpoints") or candidate.get("bbox"),
                                   json.dumps(diag["reference"], ensure_ascii=False), diag["sampling"],
                                   json.dumps({k:_log_summary(v) for k,v in diag["profiles"].items()}, ensure_ascii=False, separators=(",", ":")))
                except (ValueError, TypeError, KeyError, IndexError, cv2.error) as exc:
                    failures += 1
                    if len(failure_examples) < 5:
                        failure_examples.append(f"{key}/{stage}/{cid}:{type(exc).__name__}")
                    logger.debug("[RGB_ANALYSIS] revision=%s type=%s stage=%s candidate=%s diagnostics_failed",
                                 revision, key, stage, cid, exc_info=True)
    if failures:
        logger.warning("[RGB_ANALYSIS] revision=%s diagnostics_failed=%d examples=%s",
                       revision, failures, failure_examples)
