"""Investigation records and evidence membership."""
import uuid


def install(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS investigations (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, investigator TEXT NOT NULL,
            description TEXT NOT NULL, created TEXT NOT NULL, accessed TEXT NOT NULL,
            archived INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS membership (
            evidence_id TEXT PRIMARY KEY REFERENCES cases(id),
            investigation_id TEXT NOT NULL REFERENCES investigations(id)
        );
        CREATE INDEX IF NOT EXISTS membership_investigation ON membership(investigation_id);
    """)


def create(db, values, timestamp):
    fields = []
    for field, limit in (("name", 150), ("investigator", 120), ("description", 4000)):
        value = values.get(field, "")
        if not isinstance(value, str) or len(value) > limit or (field == "name" and not value.strip()):
            raise ValueError(f"Enter a valid case {field}.")
        fields.append(value.strip())
    identifier = uuid.uuid4().hex
    db.execute("INSERT INTO investigations VALUES (?,?,?,?,?,?,0)", (identifier, *fields, timestamp, timestamp))
    return {"id": identifier}


def list_records(db):
    return [dict(row) for row in db.execute("""
        SELECT i.*, (SELECT COUNT(*) FROM membership m WHERE m.investigation_id=i.id) AS evidence_count,
               (SELECT MAX(v.created) FROM membership m JOIN versions v ON v.case_id=m.evidence_id
                WHERE m.investigation_id=i.id AND v.kind!='source') AS last_activity
        FROM investigations i ORDER BY i.archived, i.accessed DESC
    """)]


def archive(db, identifier, archived, timestamp):
    if type(archived) is not bool:
        raise ValueError("Specify the case archive state.")
    if not db.execute("UPDATE investigations SET archived=?,accessed=? WHERE id=?",
                      (archived, timestamp, identifier)).rowcount:
        raise KeyError("Investigation not found.")
    return {"id": identifier, "archived": archived}


def attach(db, investigation, evidence, timestamp):
    row = db.execute("SELECT archived FROM investigations WHERE id=?", (investigation,)).fetchone()
    if row is None:
        raise KeyError("Investigation not found.")
    if row["archived"]:
        raise ValueError("Restore the investigation before importing evidence.")
    db.execute("INSERT INTO membership VALUES (?,?)", (evidence, investigation))
    db.execute("UPDATE investigations SET accessed=? WHERE id=?", (timestamp, investigation))
