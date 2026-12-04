"""Selection validation shared by the evidence operations."""
import cv2 as cv
import numpy as np

from .processing import points, region


def resolve(selection, shape):
    if not isinstance(selection, dict):
        return region(selection, shape), None
    polygons = selection.get("polygons")
    invert = selection.get("invert", False)
    if not isinstance(polygons, list) or not 1 <= len(polygons) <= 8 or type(invert) is not bool:
        raise ValueError("Supply one to eight polygons for a masked ROI.")
    paths = [np.floor(points(path, shape, 3, 256)).astype(np.int32) for path in polygons]
    if any(abs(cv.contourArea(path)) < 4 for path in paths):
        raise ValueError("Each polygon must cover an area.")
    mask = np.zeros(shape[:2], np.uint8)
    for path in paths:
        cv.fillPoly(mask, [path], 1)
    if invert:
        mask ^= 1
    x, y, w, h = cv.boundingRect(mask)
    return region([x, y, w, h], shape), mask[y:y + h, x:x + w].astype(bool)

def source_paths(selection, matrix):
    if selection is None or matrix is None:
        return None
    if isinstance(selection, dict):
        paths = selection["polygons"]
    else:
        x, y, w, h = selection
        paths = [[[x, y], [x + w - 1, y], [x + w - 1, y + h - 1], [x, y + h - 1]]]
    inverse = np.linalg.inv(matrix)
    result = []
    for path in paths:
        vectors = np.c_[np.asarray(path, dtype=np.float64), np.ones(len(path))] @ inverse.T
        if np.any(np.abs(vectors[:, 2]) < 1e-9):
            return None
        result.append((vectors[:, :2] / vectors[:, 2:]).round(5).tolist())
    return result
