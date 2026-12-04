"""Append-only SHA-256 audit ledger with independently checkable heads."""
import hashlib
import json

VERSION = "2.0.0"
GENESIS = "0" * 64


def digest(value):
    return hashlib.sha256(value).hexdigest()


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS ledger (
            evidence TEXT NOT NULL REFERENCES cases(id), position INTEGER NOT NULL,
            previous TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(evidence, position)
        );
        CREATE TRIGGER IF NOT EXISTS ledger_update BEFORE UPDATE ON ledger
        BEGIN SELECT RAISE(ABORT, 'Audit entries are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS ledger_delete BEFORE DELETE ON ledger
        BEGIN SELECT RAISE(ABORT, 'Audit entries are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS original_update BEFORE UPDATE ON cases
        BEGIN SELECT RAISE(ABORT, 'Original evidence is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS original_delete BEFORE DELETE ON cases
        BEGIN SELECT RAISE(ABORT, 'Original evidence is immutable'); END;
        CREATE TRIGGER IF NOT EXISTS version_update BEFORE UPDATE ON versions
        BEGIN SELECT RAISE(ABORT, 'Derivatives are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS version_delete BEFORE DELETE ON versions
        BEGIN SELECT RAISE(ABORT, 'Derivatives are immutable'); END;
    """)


def append(db, evidence, payload):
    if hasattr(db, "lock_evidence"):
        db.lock_evidence(evidence)
    head = db.execute("SELECT position,digest FROM ledger WHERE evidence=? ORDER BY position DESC LIMIT 1",
                      (evidence,)).fetchone()
    index, previous = (head["position"] + 1, head["digest"]) if head else (0, GENESIS)
    text = json.dumps({"evidence": evidence, **payload}, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)
    checksum = digest(bytes.fromhex(previous) + text.encode())
    db.execute("INSERT INTO ledger VALUES (?,?,?,?,?)", (evidence, index, previous, checksum, text))


def version_payload(record, original_sha, legacy=False):
    return {"event": "operation", "original_sha256": original_sha, "legacy": legacy, "record": record}


def verify(db, evidence, expected_head=None):
    source = db.execute("SELECT sha256,source FROM cases WHERE id=?", (evidence,)).fetchone()
    if source is None:
        raise KeyError("Evidence not found.")
    errors = []
    if digest(source["source"]) != source["sha256"]:
        errors.append("Original SHA-256 mismatch.")
    previous = GENESIS
    recorded = set()
    entries = db.execute("SELECT * FROM ledger WHERE evidence=? ORDER BY position", (evidence,))
    count = 0
    for index, entry in enumerate(entries):
        count += 1
        calculated = digest(bytes.fromhex(previous) + entry["payload"].encode())
        if entry["position"] != index or entry["previous"] != previous or entry["digest"] != calculated:
            errors.append(f"Broken audit link at position {index}.")
        previous = calculated
        payload = json.loads(entry["payload"])
        if payload.get("evidence") != evidence or payload.get("original_sha256") != source["sha256"]:
            errors.append(f"Evidence identity mismatch at position {index}.")
        if payload["event"] not in ("operation", "export"):
            errors.append(f"Unknown audit event at position {index}.")
            continue
        record = payload["record"]
        row = db.execute("SELECT id,parent,kind,created,meta,image FROM versions WHERE case_id=? AND id=?",
                         (evidence, record["id"])).fetchone()
        if row is None:
            errors.append(f"Missing derivative {record['id']}.")
            continue
        meta = json.loads(row["meta"])
        actual = digest(row["image"]) if row["image"] is not None else None
        if actual != meta.get("sha256"):
            errors.append(f"Derivative SHA-256 mismatch for {row['id']}.")
        video_hash = None
        if "video_sha256" in meta:
            video_row = db.execute("SELECT data FROM video_outputs WHERE version=?", (row["id"],)).fetchone()
            video_hash = digest(video_row[0]) if video_row else None
            if video_hash != meta["video_sha256"]:
                errors.append(f"Video SHA-256 mismatch for {row['id']}.")
        if payload["event"] == "export":
            exported_hash = video_hash if record.get("format") == "webm" else actual
            if exported_hash != record["sha256"]:
                errors.append(f"Export SHA-256 mismatch for {row['id']}.")
            continue
        current = {key: row[key] for key in ("id", "parent", "kind", "created")}
        current.update(meta=meta, has_image=actual is not None)
        if current != record or row["id"] in recorded:
            errors.append(f"Operation record mismatch for {row['id']}.")
        recorded.add(row["id"])
    total = db.execute("SELECT COUNT(*) FROM versions WHERE case_id=?", (evidence,)).fetchone()[0]
    if total != len(recorded):
        errors.append("Operation records are missing from the ledger.")
    if expected_head is not None and expected_head != previous:
        errors.append("Head does not match the independently retained checksum.")
    return {"valid": not errors, "entries": count, "head": previous, "errors": errors}
