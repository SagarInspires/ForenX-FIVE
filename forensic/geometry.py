"""Coordinate transforms with explicit forward maps."""
import cv2 as cv
import numpy as np

ANGLE = {"angle": (0, -180, 180, 0.1)}
SHIFT = {"dx": (0, -4096, 4096, 1), "dy": (0, -4096, 4096, 1)}
SCALE = {"scale_x": (1, 0.25, 4, 0.05), "scale_y": (1, 0.25, 4, 0.05)}
SHEAR = {"shear_x": (0, -1, 1, 0.05), "shear_y": (0, -1, 1, 0.05)}
TOOLS = {
    "rotate": ("Rotate", ANGLE),
    "deskew": ("Deskew", {"angle": (0, -30, 30, 0.1)}),
    "flip_h": ("Flip horizontally", {}),
    "flip_v": ("Flip vertically", {}),
    "translate": ("Translate", SHIFT),
    "scale_axes": ("Scale and correct aspect ratio", SCALE),
    "shear": ("Shear", SHEAR),
    "affine": ("Affine transformation", ANGLE | SHIFT | SCALE | SHEAR),
}


def apply(kind, image, opts):
    h, w = image.shape[:2]
    center = np.array([(w - 1) / 2, (h - 1) / 2])
    sx = (-1 if kind == "flip_h" else opts.get("scale_x", 1))
    sy = (-1 if kind == "flip_v" else opts.get("scale_y", 1))
    axes = np.array([[sx, opts.get("shear_x", 0)], [opts.get("shear_y", 0), sy]])
    rotation = cv.getRotationMatrix2D((0, 0), opts.get("angle", 0), 1)[:, :2]
    linear = rotation @ axes
    if abs(np.linalg.det(linear)) < 0.05:
        raise ValueError("The affine transformation is too close to singular.")
    offset = center - linear @ center + [opts.get("dx", 0), opts.get("dy", 0)]
    matrix = np.column_stack((linear, offset))
    return cv.warpAffine(image, matrix, (w, h), flags=cv.INTER_CUBIC), np.vstack((matrix, [0, 0, 1])).tolist()
