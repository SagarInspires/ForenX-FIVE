"""Classical plate restoration candidates and reference-image quality metrics."""
import cv2 as cv
import numpy as np

from . import processing as p


def metrics(reference, result):
    x = reference.astype(np.float64)
    y = result.astype(np.float64)
    mse = float(np.mean((x - y) ** 2))
    mean_x = cv.GaussianBlur(x, (11, 11), 1.5)
    mean_y = cv.GaussianBlur(y, (11, 11), 1.5)
    variance_x = cv.GaussianBlur(x * x, (11, 11), 1.5) - mean_x ** 2
    variance_y = cv.GaussianBlur(y * y, (11, 11), 1.5) - mean_y ** 2
    covariance = cv.GaussianBlur(x * y, (11, 11), 1.5) - mean_x * mean_y
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    ssim = ((2 * mean_x * mean_y + c1) * (2 * covariance + c2)
            / ((mean_x ** 2 + mean_y ** 2 + c1) * (variance_x + variance_y + c2)))
    return {"mse": mse, "psnr_db": float(10 * np.log10(255 ** 2 / mse)) if mse else None,
            "ssim": float(np.clip(ssim.mean(), -1, 1))}


def apparent_defocus(image):
    """Estimate disk radius from isolated luminance edge-spread profiles."""
    gray = cv.cvtColor(image, cv.COLOR_BGR2GRAY).astype(np.float32)
    if min(gray.shape) < 28:
        return None
    gray = cv.GaussianBlur(gray, (3, 3), 0.55)
    gx, gy = (cv.Sobel(gray, cv.CV_32F, dx, dy) for dx, dy in ((1, 0), (0, 1)))
    strength = np.hypot(gx, gy)
    strongest = (strength >= cv.dilate(strength, np.ones((5, 5), np.uint8))) & (strength > 45)
    y, x = np.nonzero(strongest)
    keep = (x >= 11) & (x < gray.shape[1] - 11) & (y >= 11) & (y < gray.shape[0] - 11)
    y, x = y[keep], x[keep]
    if len(x) < 5:
        return None
    ranked = np.argsort(strength[y, x])[-160:]
    y, x = y[ranked], x[ranked]
    offsets = np.linspace(-10, 10, 41, dtype=np.float32)[None, :]
    norm = strength[y, x, None]
    px = x[:, None].astype(np.float32) + offsets * gx[y, x, None] / norm
    py = y[:, None].astype(np.float32) + offsets * gy[y, x, None] / norm
    profiles = cv.remap(gray, px, py, cv.INTER_LINEAR)
    widths = []
    for profile in profiles:
        a, b = float(np.median(profile[:5])), float(np.median(profile[-5:]))
        if b - a < 25 or np.maximum(-np.diff(profile), 0).sum() > (b - a) * 0.25:
            continue
        response = np.maximum.accumulate((profile - a) / (b - a))
        limits = np.searchsorted(response, [0.1, 0.9])
        if limits[0] >= 6 and limits[1] <= 34:
            widths.append((limits[1] - limits[0]) * 0.5)
    if len(widths) < 5:
        return None
    return {"radius": float(np.clip(np.median(widths) / 1.37, 1, 15)), "profiles": len(widths),
            "note": "Apparent edge width can also reflect motion, compression, or scene texture."}


def candidates(crop):
    if crop.shape[0] * crop.shape[1] > 750_000:
        raise ValueError("Select a plate or object ROI below 750,000 pixels.")
    analysis = p.analyze(crop)
    hypothesis = analysis["motion_candidate"]
    defocus = apparent_defocus(crop)
    analysis["defocus_candidate"] = defocus
    radius = defocus["radius"] if defocus else 3
    trials = [
        ("optical", {"radius": 2, "noise": 0.018}),
        ("optical", {"radius": min(30, radius * 1.35), "noise": 0.026, "iterations": 3}),
        ("optical", {"radius": max(1, radius * 0.85), "model": "gaussian", "noise": 0.02}),
    ]
    if hypothesis:
        trials.extend(("motion", hypothesis | {"noise": noise, "iterations": iterations})
                      for noise, iterations in ((0.012, 0), (0.026, 4)))
    results = []
    for kind, trial in trials:
        opts = p.parameters(kind, trial)
        psf = p.deblur_kernel(kind, opts)
        result = p.restore(crop, psf, opts)
        reblurred = cv.filter2D(result, -1, cv.flip(psf, -1), borderType=cv.BORDER_REFLECT_101)
        results.append((kind, opts, psf.tolist(), metrics(crop, reblurred), result))
    return analysis, results
