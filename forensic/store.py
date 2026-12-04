"""Persistent case data and image-processing orchestration."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import uuid

import cv2 as cv
import numpy as np
from PIL import ExifTags, Image

from . import audit, cases, examination, frequency, geometry, illumination, lab, selection, spatial, video
from . import integrations as tools
from . import processing as p


MAX_PIXELS = 12_000_000
MAX_BYTES = 100 * 1024 * 1024
VIDEO_SUFFIXES = {".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v", ".mpg", ".mpeg"}
IMAGE_FORMATS = {"PNG", "JPEG", "TIFF", "BMP", "WEBP"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def decode(data):
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in IMAGE_FORMATS:
                raise ValueError("Use a PNG, JPEG, TIFF, BMP or WebP image.")
            if image.width * image.height > MAX_PIXELS or min(image.size) < 8:
                raise ValueError("Images must be at least 8 pixels per side and at most 12 megapixels.")
            return cv.cvtColor(np.array(image.convert("RGB")), cv.COLOR_RGB2BGR)
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError("The image could not be decoded.") from error


def png(image):
    return cv.imencode(".png", image, [cv.IMWRITE_PNG_COMPRESSION, 3])[1].tobytes()


def video_capture(data, suffix, inspect):
    with tempfile.TemporaryDirectory(prefix="forensic-") as folder:
        path = Path(folder) / ("source" + suffix)
        path.write_bytes(data)
        capture = cv.VideoCapture(str(path))
        try:
            if not capture.isOpened():
                raise ValueError("Unable to open the video. Try an MP4 or AVI with a supported codec.")
            return inspect(capture)
        finally:
            capture.release()


class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS cases (
                    id TEXT PRIMARY KEY, name TEXT, media TEXT, sha256 TEXT,
                    created TEXT, source BLOB, info TEXT
                );
                CREATE TABLE IF NOT EXISTS versions (
                    id TEXT PRIMARY KEY, case_id TEXT REFERENCES cases(id),
                    parent TEXT REFERENCES versions(id), kind TEXT,
                    created TEXT, meta TEXT, image BLOB
                );
            """)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS video_outputs (
                    version TEXT PRIMARY KEY REFERENCES versions(id), data BLOB NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS video_update BEFORE UPDATE ON video_outputs
                BEGIN SELECT RAISE(ABORT, 'Video derivatives are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS video_delete BEFORE DELETE ON video_outputs
                BEGIN SELECT RAISE(ABORT, 'Video derivatives are immutable'); END;
            """)
            cases.install(db)
            audit.install(db)
            db.execute("BEGIN IMMEDIATE")
            legacy = db.execute("""
                SELECT v.id,v.parent,v.kind,v.created,v.meta,v.image IS NOT NULL AS has_image,
                       v.case_id,c.sha256
                FROM versions v JOIN cases c ON c.id=v.case_id
                WHERE NOT EXISTS (SELECT 1 FROM ledger l WHERE l.evidence=v.case_id)
                ORDER BY v.rowid
            """).fetchall()
            for row in legacy:
                record = dict(row)
                evidence = record.pop("case_id")
                original = record.pop("sha256")
                record["meta"] = json.loads(record["meta"])
                record["has_image"] = bool(record["has_image"])
                audit.append(db, evidence, audit.version_payload(record, original, legacy=True))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.row_factory = sqlite3.Row
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def coordinate_map(db, version):
        cumulative = np.eye(3)
        while version:
            row = db.execute("SELECT parent,kind,meta FROM versions WHERE id=?", (version,)).fetchone()
            if row is None:
                return None
            meta = json.loads(row["meta"])
            if "source_to_view" in meta:
                mapped = meta["source_to_view"]
                return cumulative @ np.asarray(mapped) if mapped is not None else None
            if row["kind"] in ("source", "frames"):
                return cumulative
            if row["kind"] in ("fft", "phase"):
                return None
            cumulative = cumulative @ np.asarray(meta.get("input_to_output", np.eye(3)))
            version = row["parent"]
        return cumulative

    def add(self, db, case, parent, kind, meta, image=None):
        identifier = uuid.uuid4().hex
        timestamp = now()
        source = db.execute("""
            SELECT c.sha256,m.investigation_id,i.investigator
            FROM cases c LEFT JOIN membership m ON m.evidence_id=c.id
            LEFT JOIN investigations i ON i.id=m.investigation_id WHERE c.id=?
        """, (case,)).fetchone()
        parent_row = db.execute("SELECT meta FROM versions WHERE id=?", (parent,)).fetchone() if parent else None
        meta = meta | {"evidence_id": case, "case_id": source["investigation_id"],
                       "original_sha256": source["sha256"], "software_version": audit.VERSION,
                       "algorithm": p.TOOLS.get(kind, (kind,))[0], "algorithm_version": "1",
                       "operator": meta.get("operator") or source["investigator"] or "local-operator",
                       "input_sha256": json.loads(parent_row["meta"]).get("sha256") if parent_row else source["sha256"]}
        input_map = self.coordinate_map(db, meta.get("complex_source") or parent)
        if meta.get("roi") is not None:
            meta["source_roi"] = selection.source_paths(meta["roi"], input_map)
        if image is not None:
            if kind in ("fft", "phase", "comparison_export") or input_map is None:
                mapped = None
            elif kind in ("source", "frames"):
                mapped = np.eye(3)
            elif kind == "stabilize":
                mapped = np.asarray(meta["diagnostics"]["input_to_output"][0])
            else:
                mapped = np.asarray(meta.get("input_to_output", np.eye(3))) @ input_map
            meta["source_to_view"] = mapped.tolist() if mapped is not None else None
            meta = meta | {"sha256": sha(image), "output": f"/api/cases/{case}/image/{identifier}"}
        record = {"id": identifier, "parent": parent, "kind": kind, "created": timestamp,
                  "meta": meta, "has_image": image is not None}
        db.execute("INSERT INTO versions(id,case_id,parent,kind,created,meta,image) VALUES (?,?,?,?,?,?,?)",
                   (identifier, case, parent, kind, timestamp, json.dumps(meta, allow_nan=False), image))
        audit.append(db, case, audit.version_payload(record, source["sha256"]))
        return record

    def investigations(self):
        with self.connect() as db:
            return cases.list_records(db)

    def create_case(self, values):
        with self.connect() as db:
            return cases.create(db, values, now())

    def archive_case(self, identifier, archived):
        with self.connect() as db:
            return cases.archive(db, identifier, archived, now())

    def touch_case(self, identifier):
        with self.connect() as db:
            if not db.execute("UPDATE investigations SET accessed=? WHERE id=?", (now(), identifier)).rowcount:
                raise KeyError("Investigation not found.")
        return {"id": identifier}

    def verify(self, evidence, head=None):
        with self.connect() as db:
            db.execute("BEGIN")
            return audit.verify(db, evidence, head)

    def video_output(self, evidence, version, download=False):
        with self.connect() as db:
            row = db.execute("""SELECT o.data,v.meta,c.sha256 FROM video_outputs o
                                JOIN versions v ON v.id=o.version JOIN cases c ON c.id=v.case_id
                                WHERE c.id=? AND v.id=?""", (evidence, version)).fetchone()
            if row is None:
                raise KeyError("Video derivative not found.")
            if download:
                checksum = sha(row["data"])
                if checksum != json.loads(row["meta"]).get("video_sha256"):
                    raise ValueError("Video integrity check failed.")
                db.execute("BEGIN IMMEDIATE")
                audit.append(db, evidence, {"event": "export", "original_sha256": row["sha256"],
                                            "record": {"id": version, "sha256": checksum,
                                                       "format": "webm", "created": now()}})
            return row["data"]

    def export(self, evidence, version):
        data, name = self.blob(evidence, version)
        checksum = sha(data)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            original = db.execute("SELECT sha256 FROM cases WHERE id=?", (evidence,)).fetchone()[0]
            meta = json.loads(db.execute("SELECT meta FROM versions WHERE id=?", (version,)).fetchone()[0])
            if checksum != meta.get("sha256"):
                raise ValueError("Derivative integrity check failed; export cancelled.")
            audit.append(db, evidence, {"event": "export", "original_sha256": original,
                                       "record": {"id": version, "sha256": checksum, "created": now()}})
        return data, name, checksum

    def upload(self, name, data, investigation=None, modified=None, operator=None):
        name = Path(name.replace(chr(92), "/")).name[:200]
        suffix = Path(name).suffix.lower()
        identifier = uuid.uuid4().hex
        if suffix in VIDEO_SUFFIXES:
            def inspect(capture):
                ok, frame = capture.read()
                if not ok:
                    raise ValueError("No decodable frames were found.")
                h, w = frame.shape[:2]
                if min(h, w) < 8 or h * w > MAX_PIXELS:
                    raise ValueError("Frame size is outside the supported range.")
                fps = capture.get(cv.CAP_PROP_FPS)
                return {"width": w, "height": h, "fps": fps if np.isfinite(fps) and fps > 0 else None,
                        "frames": max(0, int(capture.get(cv.CAP_PROP_FRAME_COUNT)))}, frame

            info, image = video_capture(data, suffix, inspect)
            media = "video"
        else:
            image = decode(data)
            h, w = image.shape[:2]
            with Image.open(io.BytesIO(data)) as original:
                exif = original.getexif()
                tags = {ExifTags.TAGS.get(key, str(key)): str(value)[:512]
                        for key, value in exif.items() if not isinstance(value, bytes)}
                try:
                    tags.update({ExifTags.TAGS.get(key, str(key)): str(value)[:512]
                                 for key, value in exif.get_ifd(34665).items() if not isinstance(value, bytes)})
                except (ValueError, OSError, TypeError):
                    pass
                info = {"width": w, "height": h, "format": original.format, "exif": tags,
                        "camera_make": tags.get("Make"), "camera_model": tags.get("Model"),
                        "capture_timestamp": tags.get("DateTimeOriginal") or tags.get("DateTime")}
            media = "image"

        info.update(size_bytes=len(data), modified_epoch_ms=modified)
        if media == "video":
            info.update(format=suffix[1:].upper(),
                        duration_seconds=info["frames"] / info["fps"] if info["fps"] and info["frames"] else None)
        with self.connect() as db:
            db.execute("INSERT INTO cases VALUES (?,?,?,?,?,?,?)",
                       (identifier, name, media, sha(data), now(), data, json.dumps(info)))
            if investigation:
                cases.attach(db, investigation, identifier, now())
            meta = {"operator": operator, "source_sha256": sha(data), "source_view": "First decoded image; RGB8; stored pixel orientation"}
            if media == "video":
                meta["frame"] = 0
            root = self.add(db, identifier, None, "source", meta, png(image))
        return {"id": identifier, "version": root}

    def list_cases(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute(
                """SELECT c.id,c.name,c.media,c.sha256,c.created,m.investigation_id
                    FROM cases c LEFT JOIN membership m ON m.evidence_id=c.id ORDER BY c.created DESC""")]

    def get(self, identifier):
        with self.connect() as db:
            db.execute("BEGIN")
            case = db.execute("SELECT id,name,media,sha256,created,info FROM cases WHERE id=?",
                              (identifier,)).fetchone()
            if case is None:
                raise KeyError("Case not found.")
            rows = db.execute("SELECT id,parent,kind,created,meta,image IS NOT NULL AS has_image "
                              "FROM versions WHERE case_id=? ORDER BY rowid", (identifier,))
            versions = [dict(row) | {"meta": json.loads(row["meta"])} for row in rows]
            membership = db.execute("SELECT investigation_id FROM membership WHERE evidence_id=?", (identifier,)).fetchone()
            ledger = [dict(row) for row in db.execute("SELECT position,previous,digest,payload FROM ledger WHERE evidence=? ORDER BY position", (identifier,))]
        return dict(case) | {"info": json.loads(case["info"]), "versions": versions,
                             "investigation_id": membership[0] if membership else None, "ledger": ledger}

    def blob(self, case, version=None):
        with self.connect() as db:
            if version is None:
                row = db.execute("SELECT source AS data,name FROM cases WHERE id=?", (case,)).fetchone()
            else:
                row = db.execute("SELECT image AS data,id||'.png' AS name FROM versions "
                                 "WHERE case_id=? AND id=?", (case, version)).fetchone()
        if not row or row["data"] is None:
            raise KeyError("Image or source not found.")
        return row["data"], row["name"]

    def process(self, case, request, preview=False, operator=None):
        parent = request.get("parent")
        if not isinstance(parent, str):
            raise ValueError("Select an input image.")
        tool = request.get("tool")
        if not isinstance(tool, str):
            raise ValueError("Select an operation.")
        if preview and (tool not in p.TOOLS or tool in ("histogram", "jpeg_blocks", "copy_move", "ai")):
            raise ValueError("Preview is unavailable for this operation.")
        with self.connect() as db:
            row = db.execute("SELECT image,meta FROM versions WHERE case_id=? AND id=?",
                             (case, parent)).fetchone()
        if row is None or row["image"] is None:
            raise KeyError("Input image not found.")
        image = decode(row["image"])
        roi = request.get("roi")
        (x, y, w, h), mask = selection.resolve(roi, image.shape)
        if mask is not None and tool in ("frames", "fusion", "stabilize", "analysis", "ocr", "plate_candidates",
                                         "crop", "fft", "phase", "inverse_fft", "resize", "perspective"):
            raise ValueError("Use a rectangular ROI for this operation.")
        crop = image[y:y + h, x:x + w]
        meta = {"roi": roi, "operator": operator, "engine": {"opencv": cv.__version__, "numpy": np.__version__}}
        raw = request.get("params", {})
        if not isinstance(raw, dict):
            raise ValueError("Parameters must be an object.")
        output = None
        video_data = None
        comparison = None
        if tool not in ("frames", "fusion", "stabilize") and json.loads(row["meta"]).get("ai_assisted"):
            meta["ai_assisted"] = True

        if tool == "analysis":
            meta["diagnostics"] = p.analyze(crop)
            meta["diagnostics"]["defocus_candidate"] = lab.apparent_defocus(crop)
        elif tool == "plate_candidates":
            if roi is None:
                raise ValueError("Draw a plate or object ROI first.")
            diagnostics, alternatives = lab.candidates(crop)
            encoded_candidates = []
            for kind, settings, kernel, quality, restored in alternatives:
                view = image.copy()
                view[y:y + h, x:x + w] = restored
                props = meta | {"params": settings, "psf": kernel, "reblur_metrics": quality}
                encoded_candidates.append((kind, props, png(view)))
            with self.connect() as db:
                identifiers = [self.add(db, case, parent, kind, props, data)["id"]
                               for kind, props, data in encoded_candidates]
                return self.add(db, case, parent, tool, meta | {
                    "diagnostics": diagnostics, "candidate_ids": identifiers,
                    "note": "Compare the candidate views with the source. Reblur agreement measures model consistency."
                })
        elif tool == "comparison_export":
            before_id = raw.get("before")
            if not isinstance(before_id, str):
                raise ValueError("Select a valid comparison input.")
            data = self.blob(case, before_id)[0]
            output = examination.comparison(decode(data), image)
            meta.update(before=before_id, before_sha256=sha(data),
                        note="Labeled side-by-side presentation derivative.")
        elif tool == "presentation_export":
            with self.connect() as db:
                rows = db.execute("SELECT id,meta FROM versions WHERE parent=? AND kind='annotation' ORDER BY rowid", (parent,)).fetchall()
            if not rows:
                raise ValueError("Save an annotation for this view first.")
            output = examination.render_annotations(image, [json.loads(item["meta"])["annotation"] for item in rows])
            meta.update(annotation_records=[item["id"] for item in rows],
                        note="Presentation derivative with burned-in annotation overlays.")
        elif tool == "measurement":
            kind = raw.get("kind")
            count = {"line": (2, 2), "angle": (3, 3), "area": (3, 64)}.get(kind) if isinstance(kind, str) else None
            if not count:
                raise ValueError("Choose a measurement type.")
            path = p.points(raw.get("points"), image.shape, *count)
            reference = raw.get("reference")
            calibrated = p.points(reference, image.shape, 2, 2) if reference is not None else None
            meta.update(measurement=examination.measure(path, kind, calibrated, raw.get("distance"), raw.get("unit", "px")),
                        points=path.tolist(), measurement_kind=kind)
        elif tool == "annotation":
            kind = raw.get("kind")
            count = 1 if kind in ("text", "number") else 2
            path = p.points(raw.get("points"), image.shape, count, count)
            meta["annotation"] = examination.annotation(kind, path, raw.get("text", ""))
        elif tool == "ocr":
            meta["candidates"], meta["ocr_engine"] = tools.ocr(crop)
            meta["note"] = "OCR scores are engine scores. Compare candidates with the evidence."
        elif tool == "review":
            candidate = raw.get("text")
            note = raw.get("note", "")
            status = raw.get("status")
            ocr_id = raw.get("ocr_id")
            if (not isinstance(candidate, str) or len(candidate) > 40 or
                    not isinstance(note, str) or len(note) > 4000 or
                    status not in ("accepted", "rejected", "inconclusive") or
                    (status == "accepted" and not candidate.strip())):
                raise ValueError("Enter a valid review decision and transcription.")
            if ocr_id is not None:
                with self.connect() as db:
                    row = db.execute("SELECT id FROM versions WHERE case_id=? AND parent=? AND kind='ocr' AND id=?",
                                     (case, parent, ocr_id)).fetchone()
                if row is None:
                    raise ValueError("The OCR record must belong to the selected image.")
            meta.update(text=candidate.strip(), note=note.strip(), status=status, ocr_id=ocr_id)
        elif tool == "stabilize":
            case_data = self.get(case)
            if case_data["media"] != "video":
                raise ValueError("Select video evidence first.")
            if roi is not None and (image.shape[1], image.shape[0]) != (case_data["info"]["width"], case_data["info"]["height"]):
                raise ValueError("Use a source-sized view when setting a tracking ROI.")
            opts = {key: raw.get(key, default) for key, default in
                    {"start": 0, "end": 29, "smooth": 8, "crop": 0.08, "mode": "global", "model": "affine"}.items()}
            for key, low, high in (("start", 0, 1_000_000), ("end", 0, 1_000_000), ("smooth", 1, 30)):
                if type(opts[key]) is not int or not low <= opts[key] <= high:
                    raise ValueError(f"{key} must be a whole number between {low} and {high}.")
            if type(opts["crop"]) not in (int, float) or not 0 <= opts["crop"] <= 0.35:
                raise ValueError("Crop fraction must be between 0 and 0.35.")
            if opts["mode"] not in ("global", "local"):
                raise ValueError("Choose global or local stabilization.")
            anchors = raw.get("anchors") or []
            opts["anchors"] = p.points(anchors, image.shape, 1, 32).tolist() if anchors else []
            source_data, name = self.blob(case)
            output, video_data, diagnostics = video_capture(source_data, Path(name).suffix.lower(),
                lambda capture: video.stabilize(capture, opts, roi, opts["anchors"]))
            meta.update(params=opts, diagnostics=diagnostics, video_sha256=sha(video_data),
                        frame=opts["start"], source_sha256=case_data["sha256"])
        elif tool in ("frames", "fusion"):
            case_data = self.get(case)
            if case_data["media"] != "video":
                raise ValueError("Import a video before extracting or fusing frames.")
            indices = raw.get("indices")
            if (not isinstance(indices, list) or not (1 if tool == "frames" else 2) <= len(indices) <= 8
                    or any(type(i) is not int or not 0 <= i <= 1_000_000 for i in indices)
                    or len(set(indices)) != len(indices)):
                raise ValueError("Enter distinct zero-based frame indices. Fusion requires 2 to 8 frames.")
            if tool == "frames" and len(indices) != 1:
                raise ValueError("Enter one frame index for extraction.")
            source, name = self.blob(case)
            def extract(capture):
                frames = []
                for index in indices:
                    if index and not capture.set(cv.CAP_PROP_POS_FRAMES, index):
                        raise ValueError(f"Could not seek to frame {index}.")
                    if not index and capture.get(cv.CAP_PROP_POS_FRAMES) != 0:
                        capture.set(cv.CAP_PROP_POS_FRAMES, 0)
                    ok, frame = capture.read()
                    expected = (case_data["info"]["height"], case_data["info"]["width"])
                    if not ok or frame.shape[:2] != expected or abs(capture.get(cv.CAP_PROP_POS_FRAMES) - index - 1) > 0.5:
                        raise ValueError(f"Frame {index} is unavailable or the decoder did not confirm its index.")
                    frames.append(frame)
                return frames

            frames = video_capture(source, Path(name).suffix.lower(), extract)
            meta.update(indices=indices, frame_sha256=[sha(png(frame)) for frame in frames],
                        source_sha256=case_data["sha256"])
            if tool == "frames":
                output = frames[0]
                meta.update(frame=indices[0], roi=None)
            else:
                if roi is not None and frames[0].shape != image.shape:
                    raise ValueError("Select a full-size video view to use a fusion ROI.")
                method = raw.get("method", "median")
                if method not in ("mean", "median"):
                    raise ValueError("Choose average or median frame integration.")
                settings = raw.get("frame_motion", [])
                if not isinstance(settings, list) or len(settings) > len(indices):
                    raise ValueError("Enter one motion setting per selected frame.")
                by_index = {}
                for entry in settings:
                    if (not isinstance(entry, list) or len(entry) != 3 or type(entry[0]) is not int
                            or entry[0] not in indices or entry[0] in by_index):
                        raise ValueError("Motion settings must refer to distinct selected frames.")
                    index, length, angle = entry
                    by_index[index] = p.parameters("motion", {"length": length, "angle": angle})
                comparison = png(frames[0])
                fx, fy, fw, fh = p.region(roi, frames[0].shape)
                for offset, index in enumerate(indices):
                    if index in by_index:
                        opts = by_index[index]
                        kernel = p.deblur_kernel("motion", opts)
                        restored = p.restore(frames[offset][fy:fy + fh, fx:fx + fw], kernel, opts)
                        frames[offset][fy:fy + fh, fx:fx + fw] = restored
                output, alignment = p.fuse(frames[0], frames[1:], roi, method)
                meta.update(method=method, frame_motion=by_index)
                meta.update(frame=indices[0], alignment=[dict(item, frame=index)
                            for item, index in zip(alignment, indices[1:])])
        else:
            opts = p.parameters(tool, raw)
            meta["params"] = opts
            if tool == "spatial_motion":
                output, opts["patches"] = p.spatial_restore(image, raw.get("patches"), opts)
                meta["roi"] = None
            elif tool in p.DEBLUR:
                path = None
                if tool == "trajectory":
                    path = p.points(raw.get("points"), image.shape, 2, 64)
                    if np.linalg.norm(path - path[0], axis=1).max() < 1:
                        raise ValueError("Trace at least one pixel of movement.")
                    opts["points"] = path.tolist()
                psf = p.deblur_kernel(tool, opts, path)
                meta["psf"] = psf.tolist()
                restored = p.restore(crop, psf, opts)
                reblurred = cv.filter2D(restored, -1, cv.flip(psf, -1), borderType=cv.BORDER_REFLECT_101)
                residual = reblurred.astype(np.float32) - crop
                if mask is not None:
                    residual = residual[mask]
                meta["reblur_mse"] = float(np.mean(residual ** 2))
            elif tool in spatial.TOOLS:
                restored = spatial.apply(tool, crop, opts)
            elif tool in frequency.TOOLS:
                if tool == "inverse_fft":
                    with self.connect() as db:
                        spectrum = db.execute("SELECT parent,kind,meta FROM versions WHERE id=?", (parent,)).fetchone()
                    if spectrum["kind"] not in ("fft", "phase"):
                        raise ValueError("Select a recorded FFT spectrum before applying inverse FFT.")
                    complex_source = decode(self.blob(case, spectrum["parent"])[0])
                    spectrum_roi = json.loads(spectrum["meta"]).get("roi")
                    sx, sy, sw, sh = p.region(spectrum_roi, complex_source.shape)
                    output = complex_source.copy()
                    output[sy:sy + sh, sx:sx + sw] = frequency.apply(tool, complex_source[sy:sy + sh, sx:sx + sw], opts)
                    meta.update(roi=spectrum_roi, complex_source=spectrum["parent"])
                elif tool in ("fft", "phase"):
                    output = frequency.apply(tool, crop, opts)
                    meta["note"] = "Frequency visualization with zero frequency at its center."
                else:
                    restored = frequency.apply(tool, crop, opts)
            elif tool in geometry.TOOLS:
                if roi is not None:
                    raise ValueError("Clear the ROI before transforming the complete view.")
                output, meta["input_to_output"] = geometry.apply(tool, image, opts)
            elif tool == "retinex":
                restored = p.retinex(crop, opts)
            elif tool in illumination.TOOLS:
                restored = illumination.apply(tool, crop, opts)
            elif tool in examination.TOOLS:
                restored, meta["diagnostics"] = examination.examine(tool, crop, opts, (x, y))
                meta["note"] = "Examination aid. Interpret residuals and repeated features in context."
                if restored is None:
                    with self.connect() as db:
                        return self.add(db, case, parent, tool, meta)
            elif tool in ("rain", "rain_mask", "rain_inpaint"):
                restored, meta["diagnostics"] = p.derain(crop, opts, tool)
            elif tool in ("glare", "glare_mask"):
                restored, meta["diagnostics"] = p.glare(crop, opts, tool == "glare_mask")
            elif tool == "denoise":
                restored = cv.fastNlMeansDenoisingColored(crop, None, opts["strength"], opts["strength"], 7, 21)
            elif tool == "contrast":
                luminance_space = cv.cvtColor(crop, cv.COLOR_BGR2LAB)
                luminance_space[:, :, 0] = cv.createCLAHE(opts["clip"], (8, 8)).apply(luminance_space[:, :, 0])
                restored = cv.cvtColor(luminance_space, cv.COLOR_LAB2BGR)
            elif tool == "levels":
                if opts["black"] >= opts["white"]:
                    raise ValueError("The white point must exceed the black point.")
                levels = np.clip((np.arange(256) - opts["black"]) / (opts["white"] - opts["black"]), 0, 1)
                restored = cv.LUT(crop, np.rint(255 * levels ** (1 / opts["gamma"])).astype(np.uint8))
            elif tool == "unsharp":
                smooth = cv.GaussianBlur(crop, (0, 0), opts["sigma"])
                restored = cv.addWeighted(crop, 1 + opts["amount"], smooth, -opts["amount"], 0)
            elif tool == "crop":
                if roi is None:
                    raise ValueError("Draw an ROI to crop.")
                output = crop.copy()
                meta["input_to_output"] = [[1, 0, -x], [0, 1, -y], [0, 0, 1]]
            elif tool == "resize":
                height, width = image.shape[:2]
                dimensions = (round(width * opts["factor"]), round(height * opts["factor"]))
                if min(dimensions) < 8 or dimensions[0] * dimensions[1] > MAX_PIXELS:
                    raise ValueError("Choose an output size within the supported pixel limits.")
                output = cv.resize(image, dimensions, interpolation=cv.INTER_AREA if opts["factor"] < 1 else cv.INTER_CUBIC)
                sx, sy = dimensions[0] / width, dimensions[1] / height
                meta["input_to_output"] = [[sx, 0, (sx - 1) / 2], [0, sy, (sy - 1) / 2], [0, 0, 1]]
                meta["roi"] = None
            elif tool == "perspective":
                path = p.points(raw.get("points"), image.shape, 4, 4)
                output, meta["input_to_output"] = p.rectify(image, path)
                opts["points"] = path.tolist()
                meta["roi"] = None
            elif tool == "ai":
                restored, meta["diagnostics"] = tools.ai_restore(crop, raw.get("model"))
                opts["model"] = raw["model"]
                meta["ai_assisted"] = True
            if output is None:
                output = image.copy()
                target = output[y:y + h, x:x + w]
                if mask is None:
                    target[:] = restored
                else:
                    target[mask] = restored[mask]

        encoded = None if output is None else png(output)
        if preview:
            if encoded is None:
                raise ValueError("This operation has no image preview.")
            return encoded
        with self.connect() as db:
            if comparison is not None:
                root = db.execute("SELECT id FROM versions WHERE case_id=? AND kind='source'", (case,)).fetchone()["id"]
                if meta["frame"] == 0:
                    meta["comparison"] = root
                else:
                    reference = self.add(db, case, root, "frames",
                                         {"frame": meta["frame"], "source_sha256": meta["source_sha256"]},
                                         comparison)
                    meta["comparison"] = reference["id"]
                parent = meta["comparison"]
            if video_data is not None:
                parent = db.execute("SELECT id FROM versions WHERE case_id=? AND kind='source'", (case,)).fetchone()[0]
            record = self.add(db, case, parent, tool, meta, encoded)
            if video_data is not None:
                db.execute("INSERT INTO video_outputs VALUES (?,?)", (record["id"], video_data))
            return record
