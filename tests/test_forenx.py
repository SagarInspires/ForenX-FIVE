import hashlib
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

import cv2 as cv
import numpy as np
from PIL import Image

from app import Handler
from forensic import lab, processing, selection
from forensic.store import Store, decode, png


def fixture():
    rng = np.random.default_rng(2427)
    image = rng.integers(20, 110, (128, 192, 3), np.uint8)
    cv.rectangle(image, (28, 35), (165, 85), (210, 220, 230), -1)
    cv.putText(image, "AB123", (35, 71), cv.FONT_HERSHEY_SIMPLEX, 0.95, (20, 20, 20), 2, cv.LINE_AA)
    return image


class ProcessingTests(unittest.TestCase):
    def test_region_and_mask(self):
        with self.assertRaises(ValueError):
            processing.region([0, 0, 9, 9], (8, 8))
        shape = (25, 31, 3)
        polygon = {"polygons": [[[4, 4], [19, 4], [4, 19]]]}
        bounds, mask = selection.resolve(polygon, shape)
        self.assertEqual(bounds, (4, 4, 16, 16))
        self.assertTrue(mask[3, 3])
        self.assertFalse(mask[-1, -1])
        _, inverse = selection.resolve(polygon | {"invert": True}, shape)
        self.assertEqual(int(mask.sum() + inverse.sum()), 25 * 31)

    def test_psf_centering_and_quality(self):
        clean = cv.GaussianBlur(fixture(), (3, 3), 0.7)
        for model, settings, path in [
            ("motion", {"length": 11, "angle": 23.5}, None),
            ("trajectory", {}, np.array([[0, 0], [5, 4], [12, 2]])),
            ("optical", {"radius": 3.5}, None),
            ("optical", {"radius": 3.5, "model": "gaussian"}, None),
        ]:
            options = processing.parameters(model, settings | {"iterations": 3, "noise": 0.008})
            psf = processing.deblur_kernel(model, options, path)
            self.assertEqual(psf.shape[0] % 2, 1)
            self.assertAlmostEqual(float(psf.sum()), 1, places=6)
            yy, xx = np.indices(psf.shape)
            for axis in (xx, yy):
                self.assertAlmostEqual(float(np.sum(axis * psf)), len(psf) // 2, places=4)
            observed = cv.filter2D(clean, -1, cv.flip(psf, -1), borderType=cv.BORDER_REFLECT_101)
            for boundary in ("reflect", "taper"):
                restored = processing.restore(observed, psf, options | {"boundary": boundary})
                baseline = lab.metrics(clean, observed)
                improved = lab.metrics(clean, restored)
                self.assertGreater(improved["psnr_db"], baseline["psnr_db"], (model, boundary))
                self.assertGreater(improved["ssim"], baseline["ssim"], (model, boundary))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "evidence.sqlite3")
        self.image = fixture()
        self.original = png(self.image)
        self.case = self.store.create_case({"name": "Road incident", "investigator": "Examiner"})
        result = self.store.upload("camera.png", self.original, self.case["id"], 1234)
        self.evidence = result["id"]
        self.root = result["version"]["id"]

    def operation(self, tool, params=None, roi=None, parent=None):
        return self.store.process(self.evidence, {"tool": tool, "params": params or {}, "roi": roi,
                                                  "parent": parent or self.root})

    def test_case_and_audit(self):
        self.assertEqual(self.store.investigations()[0]["evidence_count"], 1)
        record = self.operation("gaussian", roi=[20, 20, 70, 40])
        result, name, digest = self.store.export(self.evidence, record["id"])
        self.assertTrue(name.endswith(".png"))
        self.assertEqual(digest, hashlib.sha256(result).hexdigest())
        self.assertEqual(record["meta"]["case_id"], self.case["id"])
        self.assertEqual(record["meta"]["operator"], "Examiner")
        self.assertEqual("PNG", self.store.get(self.evidence)["info"]["format"])
        self.assertEqual(self.store.blob(self.evidence)[0], self.original)
        verified = self.store.verify(self.evidence)
        self.assertTrue(verified["valid"], verified)
        self.assertEqual(verified["entries"], 3)
        self.assertFalse(self.store.verify(self.evidence, "0" * 64)["valid"])
        with self.assertRaises(sqlite3.DatabaseError), self.store.connect() as db:
            db.execute("UPDATE cases SET source=X'00' WHERE id=?", (self.evidence,))
        self.store.archive_case(self.case["id"], True)
        with self.assertRaises(ValueError):
            self.store.upload("new.png", self.original, self.case["id"])

    def test_fft_preview_and_polygon(self):
        record = self.operation("fft", roi=[14, 20, 90, 60])
        inverse = self.operation("inverse_fft", parent=record["id"])
        np.testing.assert_array_equal(decode(self.store.blob(self.evidence, inverse["id"])[0]), self.image)
        polygon = {"polygons": [[[25, 24], [135, 32], [50, 96]]]}
        transformed = self.operation("brightness", {"offset": 50}, polygon)
        data = decode(self.store.blob(self.evidence, transformed["id"])[0])
        np.testing.assert_array_equal(data[0], self.image[0])
        self.assertTrue(np.any(data[40, 55] != self.image[40, 55]))
        before = self.store.verify(self.evidence)
        preview = self.store.process(self.evidence, {"tool": "mean", "parent": self.root}, preview=True)
        self.assertEqual(decode(preview).shape, self.image.shape)
        self.assertEqual(self.store.verify(self.evidence), before)

    def test_plate_and_registration(self):
        plate = self.operation("plate_candidates", roi=[26, 32, 143, 60])
        self.assertGreaterEqual(len(plate["meta"]["candidate_ids"]), 3)
        for candidate in plate["meta"]["candidate_ids"]:
            self.assertEqual(decode(self.store.blob(self.evidence, candidate)[0]).shape, self.image.shape)
        cropped = self.operation("crop", roi=[20, 30, 100, 60])
        sharpened = self.operation("unsharp", roi=[3, 5, 20, 16], parent=cropped["id"])
        self.assertEqual(sharpened["meta"]["source_roi"][0][0], [23.0, 35.0])
        self.assertTrue(self.store.verify(self.evidence)["valid"])

    def test_classical_catalogue(self):
        options = {
            "trajectory": {"points": [[0, 0], [4, 3], [9, 1]]},
            "spatial_motion": {"patches": [
                {"roi": [8, 8, 70, 50], "points": [[3, 2], [8, 6], [13, 2]]}
            ]},
            "perspective": {"points": [[12, 12], [172, 14], [172, 110], [10, 108]]},
        }
        for tool in sorted(processing.TOOLS.keys() - {"ai", "inverse_fft"}):
            with self.subTest(tool=tool):
                roi = [8, 8, 70, 50] if tool == "crop" else None
                record = self.operation(tool, options.get(tool), roi)
                self.assertEqual(record["kind"], tool)
        self.assertTrue(self.store.verify(self.evidence)["valid"])

    def test_measurement_and_annotation(self):
        measurement = self.operation("measurement", {"kind": "line", "points": [[0, 0], [30, 40]],
                                     "reference": [[0, 0], [10, 0]], "distance": 2, "unit": "cm"})
        self.assertEqual(measurement["meta"]["measurement"]["value"], 10)
        overlay = self.operation("annotation", {"kind": "arrow", "points": [[5, 5], [60, 60]], "text": "Plate"})
        self.assertFalse(overlay["has_image"])
        baked = self.operation("presentation_export")
        self.assertEqual(baked["meta"]["annotation_records"], [overlay["id"]])
        self.assertNotEqual(self.store.blob(self.evidence, baked["id"])[0], self.original)

    def test_stabilization_and_frame_alignment(self):
        path = Path(self.temp.name) / "sequence.avi"
        h, w = self.image.shape[:2]
        writer = cv.VideoWriter(str(path), cv.VideoWriter_fourcc(*"MJPG"), 15, (w, h))
        if not writer.isOpened():
            self.skipTest("MJPEG encoder unavailable.")
        for index in range(12):
            dx, dy = [0, 3, -2][index % 3], [0, -2, 2][index % 3]
            writer.write(cv.warpAffine(self.image, np.float32([[1, 0, dx], [0, 1, dy]]), (w, h)))
        writer.release()
        imported = self.store.upload(path.name, path.read_bytes())
        evidence, root = imported["id"], imported["version"]["id"]
        fusion = self.store.process(evidence, {"tool": "fusion", "parent": root, "params": {"indices": [0, 1, 2]}})
        self.assertTrue(all(item["accepted"] for item in fusion["meta"]["alignment"]))
        try:
            video = self.store.process(evidence, {"tool": "stabilize", "parent": root, "roi": [16, 16, 160, 96],
                                                 "params": {"mode": "local", "start": 0, "end": 11, "crop": 0}})
        except ValueError as error:
            if "encoder is unavailable" in str(error):
                self.skipTest(str(error))
            raise
        data = self.store.video_output(evidence, video["id"], download=True)
        self.assertEqual(hashlib.sha256(data).hexdigest(), video["meta"]["video_sha256"])
        self.assertTrue(self.store.verify(evidence)["valid"])
        translations = video["meta"]["diagnostics"]["input_to_output"]
        self.assertAlmostEqual(translations[1][0][2], -3, delta=0.8)
        path = Path(self.temp.name) / "result.webm"
        path.write_bytes(data)
        reader = cv.VideoCapture(str(path))
        self.assertTrue(reader.isOpened())
        self.assertEqual(round(reader.get(cv.CAP_PROP_FRAME_COUNT)), 12)
        reader.release()

    def test_http_case_and_preview(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.store = self.store
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                connection.request("GET", "/api/investigations")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())[0]["name"], "Road incident")
                body = json.dumps({"tool": "low_pass", "parent": self.root})
                connection.request("POST", f"/api/cases/{self.evidence}/preview", body, {"X-Workbench": "1"})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type"), "image/png")
                self.assertEqual(decode(response.read()).shape, self.image.shape)
            finally:
                connection.close()
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
