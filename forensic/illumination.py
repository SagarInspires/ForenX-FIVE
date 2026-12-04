"""Illumination correction with bounded blending and explicit color treatment."""
import cv2 as cv
import numpy as np

from .spatial import byte

STRENGTH = {"strength": (0.45, 0, 1, 0.05)}
RETINEX = STRENGTH | {"scale": (24, 3, 80, 0.5), "protect": (0.75, 0, 1, 0.05), "shadow": (0.5, 0, 1, 0.05)}
MULTI = RETINEX | {"scales": (3, 2, 5, 1)}
TOOLS = {
    "ssr": ("Single-scale Retinex", RETINEX),
    "msr": ("Multi-scale Retinex", MULTI),
    "msrcr": ("Multi-scale Retinex with color restoration", MULTI | {"color": (0.5, 0, 1, 0.05)}),
    "adaptive_gamma": ("Adaptive gamma", STRENGTH),
    "white_balance": ("Gray-world white balance", STRENGTH),
    "color_balance": ("Color balance", {name: (1, 0.25, 2, 0.05) for name in ("red", "green", "blue")}),
    "shadows": ("Shadow enhancement", STRENGTH),
    "dehaze": ("Dark-channel dehazing", STRENGTH | {"size": (15, 3, 31, 2)}),
}


def guided(guide, estimate, radius):
    size = (radius, radius)
    mu = cv.blur(guide, size)
    mean = cv.blur(estimate, size)
    covariance = cv.blur(guide * estimate, size) - mu * mean
    variance = cv.blur(guide * guide, size) - mu * mu
    a = covariance / (variance + 0.0025)
    b = mean - a * mu
    return cv.blur(a, size) * guide + cv.blur(b, size)


def apply(kind, image, opts):
    bgr = image.astype(np.float32) / 255
    if kind == "color_balance":
        return byte(image * np.array([opts["blue"], opts["green"], opts["red"]]))
    strength = opts["strength"]
    if not strength:
        return image.copy()
    luma = cv.cvtColor(bgr, cv.COLOR_BGR2GRAY)
    if kind == "white_balance":
        mean = bgr.mean(axis=(0, 1))
        candidate = bgr * np.clip(mean.mean() / np.maximum(mean, 0.02), 0.5, 2)
    elif kind == "dehaze":
        size = opts["size"]
        if not size % 2:
            raise ValueError("Use an odd dark-channel patch size.")
        kernel = np.ones((size, size), np.uint8)
        dark = cv.erode(bgr.min(axis=2), kernel)
        count = max(1, dark.size // 1000)
        brightest = np.argpartition(dark.ravel(), -count)[-count:]
        colors = bgr.reshape(-1, 3)[brightest]
        air = np.maximum(colors[np.argmax(colors.sum(axis=1))], 0.08)
        t = 1 - 0.9 * cv.erode((bgr / air).min(axis=2), kernel)
        t = np.clip(guided(luma, t, 31), 0.18, 1)
        candidate = (bgr - air) / t[:, :, None] + air
    elif kind == "adaptive_gamma":
        gamma = np.clip(np.log(0.45) / np.log(np.clip(np.median(luma), 0.03, 0.95)), 0.35, 1.5)
        candidate = bgr ** gamma
    elif kind == "shadows":
        candidate = bgr * (1 + (1 - luma[:, :, None]) ** 3)
    else:
        if image.shape[0] * image.shape[1] > 4_000_000:
            raise ValueError("Select a region below four megapixels for multiscale illumination correction.")
        source = bgr if kind == "msrcr" else luma
        source = np.maximum(source, 1 / 255)
        sigmas = opts["scale"] * np.geomspace(0.25, 2, opts.get("scales", 1)) if kind != "ssr" else [opts["scale"]]
        reflectance = np.log(source) - sum(np.log(cv.GaussianBlur(source, (0, 0), sigma))
                                          for sigma in sigmas) / len(sigmas)
        if kind == "msrcr":
            restoration = np.log(125 * source) - np.log(source.sum(axis=2, keepdims=True))
            reflectance *= 1 + opts["color"] * (restoration - np.log(125 / 3))
        low, high = np.percentile(reflectance, [1, 99])
        if high - low < 1e-5:
            return image.copy()
        normalized = np.clip((reflectance - low) / (high - low), 0, 1)
        if kind != "msrcr":
            gain = np.clip(normalized / np.maximum(luma, 0.05), 0.4, 2.5)
            candidate = bgr * gain[:, :, None]
        else:
            candidate = normalized
        shadow_gain = opts["shadow"] * (1 - luma) ** 3
        candidate = candidate * (1 + shadow_gain[:, :, None])
        strength = strength * (1 - opts["protect"] * luma ** 3)[:, :, None]
    return byte(255 * (bgr + strength * (np.clip(candidate, 0, 1) - bgr)))
