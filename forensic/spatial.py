"""Spatial-domain filters with explicit integer kernels and bounded strengths."""
import cv2 as cv
import numpy as np

SIZE = {"size": (5, 3, 21, 2)}
TOOLS = {
    "gaussian": ("Gaussian blur", {"sigma": (1.2, 0.2, 15, 0.1)}),
    "median": ("Median filter", SIZE),
    "bilateral": ("Bilateral filter", SIZE | {"color_sigma": (35, 1, 150, 1)}),
    "mean": ("Mean filter", SIZE),
    "box": ("Box filter", SIZE | {"height": (5, 3, 21, 2)}),
    "laplacian": ("Laplacian sharpening", {"amount": (0.2, 0, 2, 0.05)}),
    "high_boost": ("High boost", SIZE | {"amount": (1.3, 0, 4, 0.1)}),
    "adaptive_median": ("Adaptive median", {"size": (7, 3, 11, 2)}),
    "equalize": ("Histogram equalization", {}),
    "brightness": ("Brightness and contrast", {"offset": (0, -100, 100, 1), "gain": (1, 0.1, 3, 0.1)}),
    "gamma": ("Gamma correction", {"gamma": (1, 0.1, 5, 0.1)}),
    "threshold": ("Binary threshold", {"threshold": (128, 0, 255, 1)}),
    "adaptive_threshold": ("Adaptive threshold", SIZE | {"offset": (3, -20, 20, 1)}),
    "edges": ("Canny edges", {"low": (50, 0, 254, 1), "high": (120, 1, 255, 1)}),
    **{kind: (label, SIZE) for kind, label in (("erode", "Erosion"), ("dilate", "Dilation"),
                                             ("opening", "Opening"), ("closing", "Closing"))}
}


def byte(image):
    return np.rint(np.clip(image, 0, 255)).astype(np.uint8)


def adaptive_median(image, maximum):
    result = image.copy()
    for channel in range(image.shape[2]):
        source = np.ascontiguousarray(image[:, :, channel])
        output = result[:, :, channel]
        pending = np.ones(source.shape, bool)
        for size in range(3, maximum + 1, 2):
            kernel = np.ones((size, size), np.uint8)
            low = cv.erode(source, kernel)
            high = cv.dilate(source, kernel)
            median = cv.medianBlur(source, size)
            usable = pending & (median > low) & (median < high)
            replace = usable & ((source <= low) | (source >= high))
            output[replace] = median[replace]
            pending &= ~usable
        output[pending] = median[pending]
    return result


def apply(kind, image, opts):
    size = opts.get("size", 3)
    if "size" in opts and size % 2 == 0 or "height" in opts and opts["height"] % 2 == 0:
        raise ValueError("Kernel dimensions must be odd.")
    if kind == "gaussian":
        return cv.GaussianBlur(image, (0, 0), opts["sigma"])
    if kind == "median":
        return cv.medianBlur(image, size)
    if kind == "adaptive_median":
        return adaptive_median(image, size)
    if kind == "bilateral":
        return cv.bilateralFilter(image, size, opts["color_sigma"], size / 2)
    if kind in ("mean", "box"):
        return cv.blur(image, (size, opts.get("height", size)))
    if kind == "laplacian":
        return byte(image - opts["amount"] * cv.Laplacian(image.astype(np.float32), cv.CV_32F))
    if kind == "high_boost":
        return cv.addWeighted(image, 1 + opts["amount"], cv.blur(image, (size, size)), -opts["amount"], 0)
    if kind == "brightness":
        return byte((image.astype(np.float32) - 127.5) * opts["gain"] + 127.5 + opts["offset"])
    if kind == "gamma":
        return cv.LUT(image, byte(255 * (np.arange(256) / 255) ** (1 / opts["gamma"])))
    if kind == "equalize":
        lab = cv.cvtColor(image, cv.COLOR_BGR2LAB)
        lab[:, :, 0] = cv.equalizeHist(lab[:, :, 0])
        return cv.cvtColor(lab, cv.COLOR_LAB2BGR)
    morphology = {"erode": cv.MORPH_ERODE, "dilate": cv.MORPH_DILATE,
                  "opening": cv.MORPH_OPEN, "closing": cv.MORPH_CLOSE}
    if kind in morphology:
        return cv.morphologyEx(image, morphology[kind], np.ones((size, size), np.uint8))
    gray = cv.cvtColor(image, cv.COLOR_BGR2GRAY)
    if kind == "threshold":
        output = cv.threshold(gray, opts["threshold"], 255, cv.THRESH_BINARY)[1]
    elif kind == "adaptive_threshold":
        output = cv.adaptiveThreshold(gray, 255, cv.ADAPTIVE_THRESH_GAUSSIAN_C, cv.THRESH_BINARY,
                                      size, opts["offset"])
    else:
        if opts["high"] <= opts["low"]:
            raise ValueError("The high edge threshold must exceed the low threshold.")
        output = cv.Canny(gray, opts["low"], opts["high"])
    return cv.cvtColor(output, cv.COLOR_GRAY2BGR)
