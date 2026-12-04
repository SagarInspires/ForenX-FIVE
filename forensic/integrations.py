"""Optional ONNX restoration and Tesseract plate candidate generation."""
import csv
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess

import cv2 as cv
import numpy as np


def tesseract():
    configured = os.environ.get("TESSERACT_CMD")
    detected = shutil.which(configured or "tesseract")
    if detected:
        return detected
    for folder in ("ProgramFiles", "LOCALAPPDATA"):
        candidate = Path(os.environ.get(folder, ".")) / "Tesseract-OCR" / "tesseract.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def ocr(image):
    binary = tesseract()
    if not binary:
        raise ValueError("Install Tesseract with English data or set TESSERACT_CMD and restart.")
    gray = cv.cvtColor(image, cv.COLOR_BGR2GRAY)
    if gray.size > 1_000_000:
        raise ValueError("Select the plate ROI or rectify the plate before OCR.")
    scale = min(3, 1800 / gray.shape[1], 550 / gray.shape[0])
    enlarged = cv.resize(gray, None, fx=scale, fy=scale,
                         interpolation=cv.INTER_CUBIC if scale >= 1 else cv.INTER_AREA)
    contrast = cv.createCLAHE(2, (8, 8)).apply(enlarged)
    _, threshold = cv.threshold(contrast, 0, 255, cv.THRESH_BINARY | cv.THRESH_OTSU)
    candidates = {}
    for label, sample, psm in (("Grayscale", enlarged, 7), ("Local contrast", contrast, 7),
                               ("Otsu", threshold, 7), ("Inverted Otsu", 255 - threshold, 7),
                               ("Single word", contrast, 8), ("Multi-line", contrast, 6)):
        bordered = cv.copyMakeBorder(sample, 12, 12, 12, 12, cv.BORDER_CONSTANT,
                                     value=int(np.median(sample)))
        encoded = cv.imencode(".png", bordered)[1].tobytes()
        try:
            result = subprocess.run([binary, "stdin", "stdout", "-l", "eng", "--psm", str(psm),
                                     "-c", "tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", "tsv"],
                                    input=encoded, capture_output=True, timeout=20)
        except (subprocess.TimeoutExpired, OSError) as error:
            raise ValueError("Tesseract could not finish OCR.") from error
        if result.returncode:
            raise ValueError("Tesseract OCR failed. Check that English language data is installed.")
        words = []
        for row in csv.DictReader(io.StringIO(result.stdout.decode("utf-8", "replace")), delimiter="\t"):
            word = re.sub("[^A-Z0-9]", "", row["text"].upper())
            confidence = float(row["conf"])
            if word and confidence >= 0:
                words.append((word, confidence))
        if not words:
            continue
        plate = "".join(word for word, _ in words)
        score = round(sum(len(word) * conf for word, conf in words) / len(plate), 1)
        item = candidates.setdefault(plate, {"text": plate, "confidence": score, "variants": []})
        item["confidence"] = max(item["confidence"], score)
        item["variants"].append({"preprocessing": label, "psm": psm, "confidence": score,
                                 "tokens": [{"text": word, "confidence": conf} for word, conf in words]})
    version = subprocess.run([binary, "--version"], capture_output=True, timeout=10, check=True)
    return (sorted(candidates.values(), key=lambda row: -row["confidence"]),
            version.stdout.decode("utf-8", "replace").splitlines()[0])


def model_dir():
    return Path(os.environ.get("FORENSIC_MODELS", Path(__file__).resolve().parents[1] / "models"))


def models():
    return sorted(path.name for path in model_dir().glob("*.onnx") if path.is_file())


def ai_restore(image, model):
    if not isinstance(model, str) or model not in models():
        raise ValueError("Select an installed ONNX restoration model.")
    data = (model_dir() / model).read_bytes()
    h, w = image.shape[:2]
    if h * w > 1_500_000:
        raise ValueError("Select an ROI below 1.5 megapixels for AI inference.")
    pad_y, pad_x = (-h) % 8, (-w) % 8
    padded = cv.copyMakeBorder(image, 0, pad_y, 0, pad_x, cv.BORDER_REFLECT_101)
    try:
        net = cv.dnn.readNetFromONNX(np.frombuffer(data, np.uint8))
        net.setInput(cv.dnn.blobFromImage(padded, 1 / 255, swapRB=True))
        output = net.forward()
    except cv.error as error:
        raise ValueError("Model inference failed. Use an OpenCV-compatible RGB NCHW restoration model.") from error
    if output.shape != (1, 3, h + pad_y, w + pad_x) or not np.isfinite(output).all():
        raise ValueError("Model must return a finite RGB tensor with the same shape as its input.")
    rgb = np.rint(np.clip(output[0, :, :h, :w], 0, 1).transpose(1, 2, 0) * 255).astype(np.uint8)
    return cv.cvtColor(rgb, cv.COLOR_RGB2BGR), {
        "model": model, "model_sha256": hashlib.sha256(data).hexdigest(),
        "preprocessing": "RGB float32 NCHW [0,1], reflect padding to multiples of 8",
        "note": "AI-assisted investigative candidate. Inference may introduce unsupported detail.",
    }
