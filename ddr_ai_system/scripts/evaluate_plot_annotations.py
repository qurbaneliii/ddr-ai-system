"""Score reviewed marker locations and numeric axis anchors against plot extraction."""

from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean

import numpy as np
from scipy.optimize import linear_sum_assignment

from ddr_ai.common.hashing import sha256_file
from ddr_ai.plots import digitize_pressure_profile, digitize_pressure_time
from ddr_ai.plots.common import apply_axis

PARSERS = {
    "pressure_profile": digitize_pressure_profile,
    "pressure_time": digitize_pressure_time,
}


def score(source: Path, rows: list[dict[str, str]], distance: float) -> dict:
    observed = sha256_file(source)
    if any(row["sha256"] != observed or not row["reviewer"].strip() for row in rows):
        raise ValueError(f"Missing reviewer or source hash mismatch for {source.name}.")
    kinds = {row["plot_type"] for row in rows}
    if len(kinds) != 1 or not kinds <= PARSERS.keys():
        raise ValueError(f"Inconsistent or unsupported plot type for {source.name}.")
    result = PARSERS[kinds.pop()](source)
    locations = [(float(row["pixel_x"]), float(row["pixel_y"])) for row in rows]
    if any(not (0 <= x < result["width"] and 0 <= y < result["height"]) for x, y in locations):
        raise ValueError(f"Annotation outside the source image for {source.name}.")
    found = [(point["pixel_x"], point["pixel_y"]) for point in result["points"]]
    matched = []
    if found:
        distances = np.asarray([[math.dist(a, b) for b in found] for a in locations])
        # One-to-one matching maximizes valid matches before minimizing residual distance.
        penalty = (min(distances.shape) + 1) * (distance + 1)
        left, right = linear_sum_assignment(np.where(distances <= distance, distances, penalty))
        matched = [float(distances[i, j]) for i, j in zip(left, right, strict=True)
                   if distances[i, j] <= distance]
    axes = {}
    for axis in ("x", "y"):
        anchors = [(float(row[f"pixel_{axis}"]), float(row[f"axis_{axis}"]))
                   for row in rows if row[f"axis_{axis}"].strip()]
        calibration = result["calibration"].get(axis)
        errors = [abs(value - expected) for pixel, expected in anchors
                  if (value := apply_axis(calibration, pixel)) is not None]
        axes[axis] = {"anchors": len(anchors), "predicted": len(errors),
                      "mean_absolute_error": mean(errors) if errors else None}
    return {
        "source": source.name, "sha256": observed, "annotated_markers": len(rows),
        "detected_markers": len(found), "matches": len(matched),
        "precision": len(matched) / len(found) if found else None,
        "recall": len(matched) / len(rows),
        "mean_marker_error_pixels": mean(matched) if matched else None,
        "max_marker_error_pixels": max(matched, default=None),
        "calibration": axes, "unit_status": result["unit_status"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--annotations", type=Path, required=True)
    parser.add_argument("--image-root", type=Path, required=True)
    parser.add_argument("--tolerance-pixels", type=float, default=12.0)
    args = parser.parse_args()
    if not math.isfinite(args.tolerance_pixels) or args.tolerance_pixels <= 0:
        parser.error("Tolerance must be a positive finite number.")
    grouped = defaultdict(list)
    with args.annotations.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            grouped[row["file_name"]].append(row)
    if not grouped:
        parser.error("At least one plot with independently reviewed markers is required.")
    root = args.image_root.resolve(strict=True)
    results = []
    for name, rows in sorted(grouped.items()):
        source = (root / name).resolve(strict=True)
        if not source.is_relative_to(root):
            parser.error("An image is outside the named annotation root.")
        results.append(score(source, rows, args.tolerance_pixels))
    print(json.dumps({"plots": len(results), "tolerance_pixels": args.tolerance_pixels,
                      "results": results}, indent=2))


if __name__ == "__main__":
    main()
