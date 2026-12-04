"""Classical restoration, diagnostics and evidence-frame alignment."""
import math

import cv2 as cv
import numpy as np

from . import examination, frequency, geometry, illumination, spatial


# Each numeric control defines its default, bounds and display increment.
TOOLS = {
    "motion": ("Linear motion", {"length": (15, 1, 101, 1), "angle": (0, -180, 180, 0.1), "thickness": (1, 1, 9, 0.5)}),
    "trajectory": ("Traced motion", {}),
    "spatial_motion": ("Spatially varying motion", {}),
    "optical": ("Optical defocus", {"radius": (3, 1, 30, 0.5)}),
    "retinex": ("Retinex lighting", {"strength": (0.45, 0, 1, 0.05), "scale": (30, 3, 120, 1), "passes": (1, 1, 3, 1)}),
    "rain": ("Rain streaks", {"angle": (75, -180, 180, 1), "length": (17, 5, 61, 2), "threshold": (12, 2, 80, 1), "strength": (0.55, 0, 1, 0.05)}),
    "glare": ("Glare mitigation", {"threshold": (225, 150, 254, 1), "strength": (0.5, 0, 1, 0.05)}),
    "denoise": ("Noise reduction", {"strength": (5, 1, 25, 1)}),
    "contrast": ("Local contrast", {"clip": (2, 1, 5, 0.1)}),
    "levels": ("Levels", {"black": (0, 0, 254, 1), "white": (255, 1, 255, 1), "gamma": (1, 0.1, 5, 0.1)}),
    "unsharp": ("Unsharp masking", {"sigma": (1.2, 0.3, 8, 0.1), "amount": (0.7, 0, 3, 0.1)}),
    "crop": ("Crop to ROI", {}),
    "resize": ("Resize", {"factor": (2, 0.25, 4, 0.25)}),
    "perspective": ("Perspective rectification", {}),
    "ai": ("AI restoration candidate", {}),
}
TOOLS.update(spatial.TOOLS | frequency.TOOLS | geometry.TOOLS | illumination.TOOLS | examination.TOOLS)
TOOLS["rain_mask"] = ("Rain confidence mask", TOOLS["rain"][1])
TOOLS["glare_mask"] = ("Highlight and clipping mask", TOOLS["glare"][1])
TOOLS["rain_inpaint"] = ("Rain inpainting visualization", TOOLS["rain"][1])
DEBLUR = {"motion", "trajectory", "optical", "spatial_motion"}
REGULARIZATION = {"noise": (0.015, 0.001, 0.2, 0.001), "iterations": (0, 0, 15, 1),
                  "damping": (0.75, 0, 0.99, 0.05), "tv": (0, 0, 0.04, 0.005)}
TOOLS = {key: (label, opts | (REGULARIZATION if key in DEBLUR else {}))
         for key, (label, opts) in TOOLS.items()}


def parameters(tool, values):
    if tool not in TOOLS or not isinstance(values, dict):
        raise ValueError("Choose a supported operation and parameter object.")
    result = {}
    for name, (default, low, high, step) in TOOLS[tool][1].items():
        value = values.get(name, default)
        if type(value) not in (float, int) or not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}.")
        if step >= 1:
            if value != int(value):
                raise ValueError(f"{name} must be a whole number.")
            value = int(value)
        result[name] = value
    if tool in DEBLUR:
        result["boundary"] = values.get("boundary", "taper")
        if result["boundary"] not in ("reflect", "taper"):
            raise ValueError("Choose reflect or taper boundaries.")
        result["method"] = values.get("method", "wiener")
        if result["method"] not in ("wiener", "rl"):
            raise ValueError("Choose Wiener or Richardson?Lucy initialization.")
        if result["method"] == "rl" and not result["iterations"]:
            raise ValueError("Richardson?Lucy requires at least one iteration.")
    if tool == "optical":
        result["model"] = values.get("model", "disk")
        if result["model"] not in ("disk", "gaussian"):
            raise ValueError("Choose a disk or Gaussian defocus PSF.")
    return result


def region(roi, shape):
    h, w = shape[:2]
    if roi is None:
        return 0, 0, w, h
    if not isinstance(roi, list) or len(roi) != 4 or any(type(v) is not int for v in roi):
        raise ValueError("ROI must contain four integer image coordinates.")
    x, y, rw, rh = roi
    if min(x, y) < 0 or min(rw, rh) < 8 or x + rw > w or y + rh > h:
        raise ValueError("ROI must fit inside the image and be at least 8 by 8 pixels.")
    return x, y, rw, rh


def points(values, shape, low, high):
    h, w = shape[:2]
    if not isinstance(values, list) or not low <= len(values) <= high:
        raise ValueError(f"Select {low} to {high} points on the image.")
    for point in values:
        if not isinstance(point, list) or len(point) != 2:
            raise ValueError("Invalid point.")
        x, y = point
        if type(x) not in (int, float) or type(y) not in (int, float) or not (0 <= x < w and 0 <= y < h):
            raise ValueError("Points must lie inside the image.")
    return np.array(values, np.float32)


def motion_psf(path):
    lengths = np.linalg.norm(np.diff(path, axis=0), axis=1)
    distance = float(lengths.sum())
    if distance > 1800:
        raise ValueError("Trace a shorter blur path (total length up to 1800 pixels).")
    if distance < 0.001:
        return np.ones((1, 1), np.float32)
    cumulative = np.r_[0, np.cumsum(lengths)]
    along = np.linspace(0, distance, max(2, math.ceil(distance * 4) + 1))
    samples = np.column_stack([np.interp(along, cumulative, path[:, axis]) for axis in (0, 1)])
    samples -= samples.mean(axis=0)
    radius = math.ceil(np.abs(samples).max())
    if radius > 128:
        raise ValueError("Path extent is too large. Maximum centered radius is 128 pixels.")
    kernel = np.zeros((2 * radius + 1, 2 * radius + 1), np.float32)
    base = np.floor(samples + radius).astype(int)
    fractions = samples + radius - base
    for dx, dy in ((0, 0), (0, 1), (1, 0), (1, 1)):
        weight = (fractions[:, 0] if dx else 1 - fractions[:, 0]) * (fractions[:, 1] if dy else 1 - fractions[:, 1])
        np.add.at(kernel, (np.minimum(base[:, 1] + dy, 2 * radius),
                           np.minimum(base[:, 0] + dx, 2 * radius)), weight)
    return kernel / kernel.sum()


def linear_path(length, angle):
    angle = math.radians(angle)
    return np.array([[0, 0], [math.cos(angle) * (length - 1), math.sin(angle) * (length - 1)]])


def optical_psf(radius):
    bound = math.ceil(radius)
    y, x = np.mgrid[-bound:bound + 1, -bound:bound + 1].astype(np.float32)
    kernel = np.clip(radius + 0.5 - np.hypot(x, y), 0, 1)
    return kernel / kernel.sum()


def deblur_kernel(kind, opts, trajectory=None):
    if kind == "optical":
        radius = opts["radius"]
        if opts["model"] == "gaussian":
            sigma = max(0.4, radius / 2)
            axis = cv.getGaussianKernel(2 * math.ceil(3 * sigma) + 1, sigma, cv.CV_32F)
            return axis @ axis.T
        return optical_psf(radius)
    path = trajectory if kind == "trajectory" else linear_path(opts["length"], opts["angle"])
    psf = motion_psf(path)
    thickness = opts.get("thickness", 1)
    if thickness > 1:
        sigma = (thickness - 1) / 2.355
        margin = math.ceil(3 * sigma)
        psf = np.pad(psf, margin)
        psf = cv.GaussianBlur(psf, (2 * margin + 1, 2 * margin + 1), sigma)
        psf /= psf.sum()
    return psf


def tv_step(image, strength):
    gx = np.diff(image, axis=1, append=image[:, -1:])
    gy = np.diff(image, axis=0, append=image[-1:, :])
    magnitude = np.sqrt(gx * gx + gy * gy + 1e-5)
    divergence = (np.diff(gx / magnitude, axis=1, prepend=0)
                  + np.diff(gy / magnitude, axis=0, prepend=0))
    return np.clip(image + strength * divergence, 0.001, 1)


def restore(image, psf, opts):
    radius = psf.shape[0] // 2
    if not radius:
        return image.copy()
    h, w = image.shape[:2]
    pad = max(8, radius * 2)
    rows = cv.getOptimalDFTSize(h + 2 * pad)
    cols = cv.getOptimalDFTSize(w + 2 * pad)
    otf = np.zeros((rows, cols), np.float32)
    otf[:psf.shape[0], :psf.shape[1]] = psf
    transfer = cv.dft(np.roll(otf, (-radius, -radius), axis=(0, 1)), flags=cv.DFT_COMPLEX_OUTPUT)
    power = np.sum(transfer ** 2, axis=2) + opts["noise"]
    inverse = transfer / power[:, :, None]
    result = np.empty_like(image)
    if opts["boundary"] == "taper":
        yy = np.minimum(np.arange(rows), np.arange(rows)[::-1])
        xx = np.minimum(np.arange(cols), np.arange(cols)[::-1])
        blend = np.minimum(1, np.minimum(yy[:, None], xx[None, :]) / pad).astype(np.float32)
    for channel in range(3):
        observed = cv.copyMakeBorder(image[:, :, channel].astype(np.float32) / 255,
                                     pad, rows - h - pad, pad, cols - w - pad, cv.BORDER_REFLECT_101)
        if opts["boundary"] == "taper":
            softened = cv.filter2D(observed, -1, cv.flip(psf, -1))
            observed = observed * blend + softened * (1 - blend)
        spectrum = cv.dft(observed, flags=cv.DFT_COMPLEX_OUTPUT)
        estimate = cv.idft(cv.mulSpectrums(spectrum, inverse, 0, conjB=True),
                           flags=cv.DFT_REAL_OUTPUT | cv.DFT_SCALE)
        if opts.get("method") == "rl":
            estimate = observed.copy()
        estimate = np.clip(estimate, 0.001, 1)
        for _ in range(opts["iterations"]):
            simulated = cv.filter2D(estimate, -1, cv.flip(psf, -1))
            correction = cv.filter2D(observed / np.maximum(simulated, 0.001), -1, psf)
            damping = opts.get("damping", 0.75)
            if damping:
                correction = np.clip(correction, damping, 2 - damping)
            estimate = np.clip(estimate * correction, 0.001, 1)
            if opts.get("tv"):
                estimate = tv_step(estimate, opts["tv"])
        result[:, :, channel] = np.rint(np.clip(estimate[pad:pad + h, pad:pad + w], 0, 1) * 255)
    return result


def retinex(image, opts):
    if opts["strength"] == 0:
        return image.copy()
    lab = cv.cvtColor(image, cv.COLOR_BGR2LAB)
    lum = lab[:, :, 0].astype(np.float32) / 255
    for _ in range(opts["passes"]):
        illumination = cv.GaussianBlur(lum, (0, 0), opts["scale"])
        gain = np.clip((0.55 / (illumination + 0.09)) ** 0.6, 1, 2.5)
        lum = np.clip(lum * (1 + opts["strength"] * (gain - 1)), 0, 1)
    lab[:, :, 0] = np.rint(lum * 255)
    return cv.cvtColor(lab, cv.COLOR_LAB2BGR)


def line_element(length, angle):
    direction = np.array([math.cos(math.radians(angle)), math.sin(math.radians(angle))])
    xy = np.rint(np.array([-1, 1])[:, None] * direction * (length // 2)).astype(int) + length // 2
    return cv.line(np.zeros((length, length), np.uint8), tuple(xy[0]), tuple(xy[1]), 1)


def derain(image, opts, mode="rain"):
    gray = cv.cvtColor(image, cv.COLOR_BGR2GRAY)
    length = opts["length"] | 1
    angle = opts["angle"]
    streak = cv.morphologyEx(gray, cv.MORPH_TOPHAT, line_element(5, angle + 90))
    coherent = cv.morphologyEx(streak, cv.MORPH_OPEN, line_element(length, angle))
    stable = cv.GaussianBlur(gray, (7, 7), 1.8)
    edges = cv.magnitude(cv.Sobel(stable, cv.CV_32F, 1, 0), cv.Sobel(stable, cv.CV_32F, 0, 1))
    floating = coherent.astype(np.float32)
    baseline = cv.GaussianBlur(floating, (0, 0), 4)
    confidence = np.clip((floating - np.maximum(opts["threshold"], baseline * 1.45)) / 35, 0, 1)
    confidence *= np.clip(1 - edges / 120, 0, 1)
    reduction = np.minimum(streak, 45) * confidence * opts["strength"]
    output = np.clip(np.rint(image.astype(np.float32) - reduction[:, :, None]), 0, 255)
    diagnostics = {"streak_mask_fraction": float(np.mean(confidence > 0.05))}
    if mode == "rain_mask":
        view = cv.cvtColor(np.rint(confidence * 255).astype(np.uint8), cv.COLOR_GRAY2BGR)
        return view, diagnostics | {"note": "Brighter pixels have higher directional streak confidence."}
    if mode == "rain_inpaint":
        candidate = cv.inpaint(image, (confidence > 0.55).astype(np.uint8), 2, cv.INPAINT_TELEA)
        blend = (confidence * opts["strength"])[:, :, None]
        return spatial.byte(image * (1 - blend) + candidate * blend), diagnostics | {
            "note": "Estimated neighboring texture. Use this inpainting output as a visualization."}
    return output.astype(np.uint8), diagnostics


def glare(image, opts, mask=False):
    value = image.max(axis=2).astype(np.float32)
    clipped = np.all(image >= 254, axis=2)
    rolloff = np.clip((value - opts["threshold"]) / (255 - opts["threshold"]), 0, 1)
    spread = cv.GaussianBlur(rolloff, (0, 0), 5)
    reduction = opts["strength"] * np.minimum(0.25, 0.18 * rolloff + 0.08 * spread)
    output = np.rint(image * (1 - reduction[:, :, None])).astype(np.uint8)
    diagnostics = {"fully_clipped_fraction": float(clipped.mean()),
                   "channel_clipped_fraction_bgr": np.mean(image >= 254, axis=(0, 1)).tolist(),
                   "note": "Highlight compression only. Fully clipped detail is unavailable in this frame."}
    if mask:
        output = np.zeros_like(image)
        output[:, :, 1] = np.rint(rolloff * 255)
        output[clipped] = (0, 0, 255)
        diagnostics["note"] = "Green represents highlight strength. Red marks clipping in all three channels."
    return output, diagnostics


def analyze(image):
    h, w = image.shape[:2]
    scale = min(1, 768 / max(h, w))
    sample = cv.resize(image, None, fx=scale, fy=scale, interpolation=cv.INTER_AREA) if scale < 1 else image
    gray = cv.cvtColor(sample, cv.COLOR_BGR2GRAY)
    stats = {
        "shadow_fraction": round(float((gray < 45).mean()), 4),
        "highlight_fraction": round(float((sample.max(axis=2) >= 245).mean()), 4),
        "fully_clipped_fraction": round(float(np.all(sample >= 254, axis=2).mean()), 4),
        "laplacian_variance": round(float(cv.Laplacian(gray, cv.CV_32F).var()), 2),
        "noise_proxy": round(float(np.median(cv.absdiff(gray, cv.medianBlur(gray, 3)))) / 0.6745, 2),
    }
    # Spectral nulls of linear motion tend to repeat along the motion direction.
    suggestion = None
    if min(gray.shape) >= 32:
        f = gray.astype(np.float32) - gray.mean()
        f *= np.outer(np.hanning(f.shape[0]), np.hanning(f.shape[1])).astype(np.float32)
        spectrum = np.log1p(np.abs(np.fft.fft2(f)))
        baseline = np.fft.ifft2(spectrum).real
        baseline = (baseline + np.roll(np.roll(baseline[::-1, ::-1], 1, 0), 1, 1)) / 2
        best = None
        for dy in range(0, min(31, f.shape[0] // 3)):
            for dx in range(-min(30, f.shape[1] // 3), min(31, f.shape[1] // 3)):
                length = math.hypot(dx, dy)
                if 3 <= length <= 30 and (best is None or baseline[dy, dx] < best[0]):
                    best = (baseline[dy, dx], dx, dy)
        if best and best[0] < -0.02:
            suggestion = {"length": min(101, round(math.hypot(*best[1:]) / scale)),
                          "angle": round(math.degrees(math.atan2(best[2], best[1])))}
    hints = []
    if stats["shadow_fraction"] > 0.25:
        hints.append("Low illumination")
    if stats["highlight_fraction"] > 0.02:
        hints.append("Bright highlights or glare")
    if stats["laplacian_variance"] < 90:
        hints.append("Soft detail: inspect for motion or optical blur")
    if stats["noise_proxy"] > 4:
        hints.append("Possible high-frequency noise or texture")
    return stats | {"hints": hints, "motion_candidate": suggestion,
                    "note": "Heuristic measurements. Confirm the degradation visually."}


def rectify(image, path):
    contour = path.reshape(-1, 1, 2)
    if not cv.isContourConvex(contour) or cv.contourArea(contour, oriented=True) < 16:
        raise ValueError("Select four convex corners clockwise, starting at the top left.")
    tl, tr, br, bl = path
    width = max(8, round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))) + 1)
    height = max(8, round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))) + 1)
    if width * height > 12_000_000:
        raise ValueError("Rectified image exceeds the pixel limit.")
    target = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    matrix = cv.getPerspectiveTransform(path, target)
    return cv.warpPerspective(image, matrix, (width, height)), matrix.tolist()


def fuse(reference, frames, roi=None, method="median"):
    x, y, w, h = region(roi, reference.shape)
    target = reference[y:y + h, x:x + w]
    gray = cv.cvtColor(target, cv.COLOR_BGR2GRAY)
    scale = min(1, 720 / max(h, w))
    shape = (max(8, round(w * scale)), max(8, round(h * scale)))
    template = cv.resize(gray, shape, interpolation=cv.INTER_AREA)
    if min(template.shape) < 24 or template.std() < 3:
        raise ValueError("Fusion needs a textured region at least 24 pixels across at alignment scale.")
    integrate = np.nanmean if method == "mean" else np.nanmedian
    stack = [target]
    weights = [np.ones((h, w), bool)]
    diagnostics = []
    for frame in frames:
        crop = frame[y:y + h, x:x + w]
        moving_gray = cv.cvtColor(crop, cv.COLOR_BGR2GRAY)
        moving = cv.resize(moving_gray, shape, interpolation=cv.INTER_AREA)
        matrix = np.eye(2, 3, dtype=np.float32)
        try:
            score, matrix = cv.findTransformECC(template, moving, matrix, cv.MOTION_AFFINE,
                                                (cv.TERM_CRITERIA_EPS | cv.TERM_CRITERIA_COUNT, 70, 1e-5))
        except cv.error:
            diagnostics.append({"accepted": False, "reason": "alignment failed"})
            continue
        sx, sy = shape[0] / w, shape[1] / h
        matrix[0, 1] *= sy / sx
        matrix[1, 0] *= sx / sy
        matrix[:, 2] /= [sx, sy]
        if (not np.isfinite(score) or score < 0.65 or not 0.75 <= np.linalg.det(matrix[:, :2]) <= 1.25
                or np.any(np.abs(matrix[:, 2]) > [0.3 * w, 0.3 * h])):
            diagnostics.append({"accepted": False, "score": float(score) if np.isfinite(score) else None})
            continue
        flags = cv.INTER_LINEAR | cv.WARP_INVERSE_MAP
        aligned = cv.warpAffine(crop, matrix, (w, h), flags=flags)
        valid = cv.warpAffine(np.full((h, w), 255, np.uint8), matrix, (w, h), flags=flags) == 255
        stack.append(aligned)
        weights.append(valid)
        diagnostics.append({"accepted": True, "score": float(score), "reference_to_frame": matrix.tolist()})
    if len(stack) < 2:
        raise ValueError("No additional frames aligned reliably. Try closer frames or a tighter, textured ROI.")
    output = reference.copy()
    for y0 in range(0, h, 128):
        sl = slice(y0, y0 + 128)
        samples = np.stack([frame[sl] for frame in stack]).astype(np.float32)
        valid = np.stack([mask[sl] for mask in weights])
        usable = valid & np.any(samples < 254, axis=3)
        usable = np.where(np.any(usable, axis=0), usable, valid)
        samples[~usable] = np.nan
        output[y + y0:y + min(y0 + 128, h), x:x + w] = np.rint(integrate(samples, axis=0)).astype(np.uint8)
    return output, diagnostics


def spatial_restore(image, patches, options):
    """Restore local trajectory kernels with feathering at patch boundaries."""
    if not isinstance(patches, list) or not 1 <= len(patches) <= 8:
        raise ValueError("Capture one to eight rectangular blur patches.")
    if image.shape[0] * image.shape[1] > 6_000_000:
        raise ValueError("Crop a working view below six megapixels for spatially varying restoration.")
    total = np.zeros(image.shape, np.float32)
    weights = np.zeros(image.shape[:2], np.float32)
    parameters = []
    for patch in patches:
        if not isinstance(patch, dict) or not isinstance(patch.get("roi"), list):
            raise ValueError("Each blur patch needs a rectangular ROI and its own traced path.")
        x, y, w, h = region(patch["roi"], image.shape)
        path = points(patch.get("points"), image.shape, 2, 64)
        if np.linalg.norm(path - path[0], axis=1).max() < 1:
            raise ValueError("Trace at least one pixel of movement for each patch.")
        kernel = deblur_kernel("trajectory", options, path)
        restored = restore(image[y:y + h, x:x + w], kernel, options)
        xx = np.minimum(np.arange(w) + 1, w - np.arange(w))
        yy = np.minimum(np.arange(h) + 1, h - np.arange(h))
        weight = np.clip(np.minimum(yy[:, None], xx[None, :]) / min(10, max(2, min(w, h) // 4)), 0, 1).astype(np.float32)
        weights[y:y + h, x:x + w] += weight
        total[y:y + h, x:x + w] += restored * weight[:, :, None]
        parameters.append({"roi": patch["roi"], "points": path.tolist(), "psf": kernel.tolist()})
    alpha = weights[:, :, None]
    output = (total + image * np.maximum(1 - alpha, 0)) / np.maximum(alpha, 1)
    return spatial.byte(output), parameters
