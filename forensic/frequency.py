"""Frequency views and symmetric frequency-domain restoration."""
import cv2 as cv
import numpy as np

from .spatial import byte

CUTOFF = {"cutoff": (0.12, 0.005, 0.7, 0.005)}
BAND = {"low": (0.06, 0.005, 0.65, 0.005), "high": (0.2, 0.01, 0.7, 0.005)}
TOOLS = {
    "fft": ("FFT magnitude spectrum", {}),
    "phase": ("FFT phase spectrum", {}),
    "inverse_fft": ("Inverse FFT", {}),
    "low_pass": ("Low-pass", CUTOFF),
    "high_pass": ("High-pass", CUTOFF),
    "band_pass": ("Band-pass", BAND),
    "band_stop": ("Band-stop", BAND),
    "notch": ("Notch and periodic noise suppression",
              {"frequency_x": (0.12, -0.5, 0.5, 0.005), "frequency_y": (0, -0.5, 0.5, 0.005),
               "radius": (0.025, 0.005, 0.2, 0.005)}),
    "fft_sharpen": ("Frequency sharpening", CUTOFF | {"amount": (0.8, 0, 3, 0.1)}),
}


def apply(kind, image, opts):
    h, w = image.shape[:2]
    if h * w > 4_000_000:
        raise ValueError("Select an ROI below four megapixels for FFT processing.")
    if kind in ("fft", "phase"):
        transformed = np.fft.fftshift(np.fft.fft2(cv.cvtColor(image, cv.COLOR_BGR2GRAY)))
        if kind == "fft":
            view = np.log1p(np.abs(transformed))
            view = view / max(1, view.max()) * 255
        else:
            view = (np.angle(transformed) + np.pi) * (255 / (2 * np.pi))
        return cv.cvtColor(byte(view), cv.COLOR_GRAY2BGR)
    # Reflect before frequency filtering to reduce seams from periodic wrapping.
    pad = 0 if kind == "inverse_fft" else min(32, min(h, w) - 1)
    padded = cv.copyMakeBorder(image, pad, pad, pad, pad, cv.BORDER_REFLECT_101)
    if kind == "inverse_fft":
        transfer = 1
    else:
        y = np.fft.fftfreq(h + 2 * pad)[:, None]
        x = np.fft.fftfreq(w + 2 * pad)[None, :]
        squared = x * x + y * y

        def gaussian(cutoff):
            return np.exp(-0.5 * squared / cutoff ** 2)

        if kind in ("band_pass", "band_stop"):
            if opts["low"] >= opts["high"]:
                raise ValueError("The high band limit must exceed the low limit.")
            band = gaussian(opts["high"]) - gaussian(opts["low"])
            transfer = band if kind == "band_pass" else 1 - band
        elif kind == "notch":
            def notch(cx, cy):
                dx = (x - cx + 0.5) % 1 - 0.5
                dy = (y - cy + 0.5) % 1 - 0.5
                return 1 - np.exp(-0.5 * (dx * dx + dy * dy) / opts["radius"] ** 2)

            transfer = notch(opts["frequency_x"], opts["frequency_y"]) * notch(-opts["frequency_x"], -opts["frequency_y"])
        else:
            low = gaussian(opts["cutoff"])
            transfer = {"low_pass": lambda: low, "high_pass": lambda: 1 - low,
                        "fft_sharpen": lambda: 1 + opts["amount"] * (1 - low)}[kind]()
    offset = 128 if kind in ("high_pass", "band_pass") else 0
    result = np.empty_like(image)
    for channel in range(3):
        frequency = np.fft.fft2(padded[:, :, channel])
        output = np.fft.ifft2(frequency * transfer).real
        result[:, :, channel] = byte(output[pad:pad + h, pad:pad + w] + offset)
    return result
