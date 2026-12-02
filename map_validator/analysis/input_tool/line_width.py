"""Approximate line thickness in original exact-colour image pixels."""
from __future__ import annotations

import cv2
import numpy as np


def _stats(values):
    if not len(values):
        return dict.fromkeys(("width_min_px", "width_max_px", "width_mean_px",
                              "width_median_px", "width_std_px", "width_p25_px",
                              "width_p75_px"))
    return {
        "width_min_px": round(float(values.min()), 3),
        "width_max_px": round(float(values.max()), 3),
        "width_mean_px": round(float(values.mean()), 3),
        "width_median_px": round(float(np.median(values)), 3),
        "width_std_px": round(float(values.std()), 3),
        "width_p25_px": round(float(np.percentile(values, 25)), 3),
        "width_p75_px": round(float(np.percentile(values, 75)), 3),
    }


def measure_line_width(exact_mask, origin, *, touches_roi_edge=False):
    """Measure medial distance peaks; the 1px correction accounts for pixel centres.

    The mask is the original matching pixels of one connected candidate, not
    the closing-filled pixels, its bounding rectangle or neighbouring colours.
    Distance peaks approximate the medial axis and can under-sample tapered
    or highly curved strokes. No physical/map width is inferred.
    """
    raw = np.uint8(exact_mask != 0)
    padded = np.pad(raw, 1, mode="constant")
    dist = cv2.distanceTransform(padded, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)[1:-1, 1:-1]
    peaks = (raw != 0) & (dist >= cv2.dilate(dist, np.ones((3, 3), np.uint8)) - 1e-6)
    ys, xs = np.nonzero(peaks)
    widths = np.maximum(1., 2. * dist[ys, xs] - 1.)
    gx, gy = xs + origin[0], ys + origin[1]
    bins = {}
    for name, coords in (("x", gx), ("y", gy)):
        rows = []
        if len(coords):
            lo, hi = int(coords.min()), int(coords.max())
            idx = (np.full(len(coords), 2, dtype=int) if lo == hi else
                   np.clip(((coords-lo)*5/(hi-lo)).astype(int), 0, 4))
            for i in range(5):
                sel = idx == i
                rows.append({"bin": i+1, "sample_count": int(sel.sum()),
                             "bbox": ([int(gx[sel].min()), int(gy[sel].min()),
                                       int(gx[sel].max())+1, int(gy[sel].max())+1]
                                      if sel.any() else None), **_stats(widths[sel])})
        bins[name] = rows
    return {"method": "exact_mask_l2_local_maxima_diameter_minus_one_v1",
            "unit": "original_image_px", "sample_count": len(widths),
            "touches_roi_edge": bool(touches_roi_edge), **_stats(widths),
            "position_bins": bins,
            "width_samples_px": [{"point": [int(x), int(y)], "width_px": round(float(v), 3)}
                                 for x, y, v in zip(gx, gy, widths)]}


def classify_shared_blue(width, settings):
    threshold = float(settings["split_width_px"])
    minimum = int(settings["min_samples"])
    if not np.isfinite(threshold) or threshold <= 1 or minimum < 1:
        raise ValueError("파란 선 굵기 분리 설정이 잘못되었습니다.")
    median = width["width_median_px"]
    if median is None or width["sample_count"] < minimum:
        return "width_undetermined", "insufficient_width_samples"
    if width["width_p25_px"] < threshold <= width["width_p75_px"]:
        return "width_undetermined", "mixed_width_distribution"
    if median >= threshold:
        return "exit_path", "median_at_or_above_threshold"
    return "guidance", "median_below_threshold"
