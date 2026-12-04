"""Authenticity examination aids, calibrated geometry, and vector annotations."""
import math

import cv2 as cv
import numpy as np

from .spatial import byte

TOOLS = {
    "ela": ("JPEG recompression residual", {"quality": (90, 30, 99, 1), "gain": (8, 1, 30, 0.5)}),
    "noise_map": ("Noise residual", {"gain": (6, 1, 30, 0.5)}),
    "histogram": ("Channel histogram", {}),
    "jpeg_blocks": ("JPEG block boundary analysis", {}),
    "copy_move": ("Copy-move feature matches", {"ratio": (0.75, 0.5, 0.95, 0.05)}),
}


def examine(kind, image, opts, origin):
    gray = cv.cvtColor(image, cv.COLOR_BGR2GRAY)
    if kind == "ela":
        ok, encoded = cv.imencode(".jpg", image, [cv.IMWRITE_JPEG_QUALITY, opts["quality"]])
        if not ok:
            raise ValueError("JPEG recompression failed.")
        compressed = cv.imdecode(encoded, cv.IMREAD_COLOR)
        if compressed is None:
            raise ValueError("JPEG recompression could not be decoded.")
        residual = cv.absdiff(image, compressed)
        return byte(residual * opts["gain"]), {"mean_residual": float(residual.mean())}
    if kind == "noise_map":
        residual = gray.astype(np.float32) - cv.medianBlur(gray, 3)
        scale = np.median(np.abs(residual - np.median(residual))) / 0.67449
        return cv.cvtColor(byte(np.abs(residual) * opts["gain"]), cv.COLOR_GRAY2BGR), {"mad_sigma": float(scale)}
    if kind == "histogram":
        return None, {name: np.bincount(image[:, :, index].ravel(), minlength=256).tolist()
                      for index, name in enumerate(("blue", "green", "red"))}
    if kind == "jpeg_blocks":
        measurements = {}
        for axis in (0, 1):
            diff = np.abs(np.diff(gray.astype(np.int16), axis=axis))
            phases = [float(np.take(diff, np.arange(phase, diff.shape[axis], 8), axis=axis).mean())
                      if phase < diff.shape[axis] else None for phase in range(8)]
            measurements["rows" if axis == 0 else "columns"] = phases
        return None, {"mean_boundary_difference_by_phase": measurements, "roi_origin": origin}
    scale = min(1, 1200 / max(gray.shape))
    sampled = cv.resize(gray, None, fx=scale, fy=scale, interpolation=cv.INTER_AREA) if scale < 1 else gray
    keypoints, descriptor = cv.SIFT_create(nfeatures=1600).detectAndCompute(sampled, None)
    if descriptor is None or len(descriptor) < 4:
        return None, {"matches": [], "visualization": "Insufficient repeatable detail."}
    pairs = {}
    for matches in cv.BFMatcher().knnMatch(descriptor, descriptor, k=4):
        choices = [match for match in matches if match.queryIdx != match.trainIdx]
        if len(choices) < 2 or choices[0].distance >= opts["ratio"] * choices[1].distance:
            continue
        match = choices[0]
        a, b = sorted((match.queryIdx, match.trainIdx))
        xy = np.float32([keypoints[a].pt, keypoints[b].pt]) / scale
        if np.linalg.norm(xy[0] - xy[1]) >= 24:
            # Orient both sides consistently before grouping repeated translation.
            xy = xy[np.lexsort((xy[:, 1], xy[:, 0]))]
            pairs[a, b] = xy
    clusters = {}
    for xy in pairs.values():
        bins = tuple(np.rint((xy[1] - xy[0]) / 6).astype(int))
        clusters.setdefault(bins, []).append(xy)
    output = [np.rint(xy + origin).astype(int).tolist()
              for group in sorted(clusters.values(), key=len, reverse=True) if len(group) >= 3 for xy in group]
    return None, {"matches": output[:100], "note": "Repeated textures may produce similar feature matches."}


def measure(path, kind, reference=None, distance=None, unit="px"):
    if not isinstance(unit, str) or len(unit) > 12 or not unit.strip():
        raise ValueError("Enter a unit symbol.")
    if kind == "line":
        value = np.linalg.norm(path[1] - path[0])
    elif kind == "angle":
        a, b = path[0] - path[1], path[2] - path[1]
        norm = np.linalg.norm(a) * np.linalg.norm(b)
        if norm == 0:
            raise ValueError("Angle arms must have nonzero length.")
        return {"value": math.degrees(math.acos(np.clip(np.dot(a, b) / norm, -1, 1))), "unit": "deg"}
    elif kind == "area":
        value = abs(cv.contourArea(path))
    else:
        raise ValueError("Choose line, angle or area measurement.")
    if reference is None:
        return {"value": float(value), "unit": "px²" if kind == "area" else "px"}
    pixels = float(np.linalg.norm(reference[1] - reference[0]))
    if pixels < 1 or type(distance) not in (int, float) or not 0 < distance <= 1e9:
        raise ValueError("The calibration reference and distance must be positive.")
    power = 2 if kind == "area" else 1
    return {"value": float(value * (distance / pixels) ** power), "unit": unit + ("²" if power == 2 else ""),
            "calibration": {"points": reference.tolist(), "distance": distance, "unit": unit,
                            "assumption": "Reference and target lie on the same rectified plane."}}


def annotation(kind, points, text):
    if kind not in ("arrow", "rectangle", "circle", "text", "scale", "number"):
        raise ValueError("Choose an annotation type.")
    if not isinstance(text, str) or len(text) > 160:
        raise ValueError("Annotation labels must be 160 characters or fewer.")
    if kind in ("text", "number", "scale") and not text.strip():
        raise ValueError("Enter an annotation label.")
    return {"type": kind, "points": points.tolist(), "text": text}

def render_annotations(image, annotations):
    output = image.copy()
    color = (100, 205, 255)
    width = max(1, round(max(image.shape[:2]) / 600))
    for item in annotations:
        points = [tuple(np.rint(xy).astype(int)) for xy in item["points"]]
        a = points[0]
        kind = item["type"]
        if len(points) == 2:
            b = points[1]
            if kind == "arrow":
                cv.arrowedLine(output, a, b, color, width, cv.LINE_AA, tipLength=0.16)
            elif kind == "rectangle":
                cv.rectangle(output, a, b, color, width, cv.LINE_AA)
            elif kind == "circle":
                cv.circle(output, a, round(math.dist(a, b)), color, width, cv.LINE_AA)
            else:
                cv.line(output, a, b, color, width, cv.LINE_AA)
                dx, dy = b[0] - a[0], b[1] - a[1]
                distance = math.hypot(dx, dy) or 1
                nx, ny = round(5 * width * dy / distance), round(-5 * width * dx / distance)
                for x, y in (a, b):
                    cv.line(output, (x - nx, y - ny), (x + nx, y + ny), color, width, cv.LINE_AA)
        if item["text"]:
            cv.putText(output, item["text"], (a[0] + 3 * width, max(14 * width, a[1] - 4 * width)),
                       cv.FONT_HERSHEY_SIMPLEX, 0.45 * width, color, width, cv.LINE_AA)
    return output

def comparison(before, after):
    """Lay out labeled evidence views without upsampling either image."""
    side, height = 960, 760
    result = np.full((height + 36, side * 2, 3), 21, np.uint8)
    for index, (label, image) in enumerate((("Before", before), ("After", after))):
        h, w = image.shape[:2]
        factor = min(1, side / w, height / h)
        view = cv.resize(image, (max(1, round(w * factor)), max(1, round(h * factor))),
                         interpolation=cv.INTER_AREA) if factor < 1 else image
        vh, vw = view.shape[:2]
        x = index * side + (side - vw) // 2
        result[36:36 + vh, x:x + vw] = view
        cv.putText(result, label, (index * side + 12, 24), cv.FONT_HERSHEY_SIMPLEX, 0.62,
                   (216, 229, 240), 1, cv.LINE_AA)
    return result
