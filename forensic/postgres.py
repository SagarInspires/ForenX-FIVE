"""PostgreSQL connections for hosted accounts and evidence."""
from contextlib import contextmanager

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from . import cases
from .store import Store


class Row(dict):
    """Preserve named and positional access used by the SQLite store."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


def rows(cursor):
    make_dict = dict_row(cursor)
    return lambda values: Row(make_dict(values))


class Connection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, params=()):
        if statement == "BEGIN":
            statement = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
        if statement == "BEGIN IMMEDIATE":
            # The per-evidence append lock is acquired before reading the ledger head.
            return None
        return self.connection.execute(statement.replace("?", "%s"), params)

    def executescript(self, statements):
        self.connection.execute(statements, prepare=False)

    def lock_evidence(self, identifier):
        self.execute("SELECT id FROM cases WHERE id=? FOR NO KEY UPDATE", (identifier,))

    def commit(self):
        self.connection.commit()


@contextmanager
def connect(dsn, schema, initialize=False):
    with psycopg.connect(dsn, row_factory=rows, connect_timeout=12) as connection:
        namespace = sql.Identifier(schema)
        if initialize:
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (schema,))
            connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(namespace))
        # Put the application schema first so unqualified CREATE statements land there.
        connection.execute(sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(namespace))
        yield Connection(connection)


class PostgresStore(Store):
    def __init__(self, dsn, identifier):
        self.dsn = dsn
        self.schema = "forenx_evidence_" + identifier
        with connect(dsn, self.schema, initialize=True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cases (
                    id TEXT PRIMARY KEY, name TEXT, media TEXT, sha256 TEXT,
                    created TEXT, source BYTEA, info TEXT
                );
                CREATE TABLE IF NOT EXISTS versions (
                    id TEXT PRIMARY KEY, case_id TEXT REFERENCES cases(id),
                    parent TEXT REFERENCES versions(id), kind TEXT,
                    created TEXT, meta TEXT, image BYTEA,
                    rowid BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE
                );
                CREATE INDEX IF NOT EXISTS versions_by_case ON versions(case_id, rowid);
                CREATE INDEX IF NOT EXISTS versions_by_parent ON versions(parent);
                CREATE TABLE IF NOT EXISTS video_outputs (
                    version TEXT PRIMARY KEY REFERENCES versions(id), data BYTEA NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ledger (
                    evidence TEXT NOT NULL REFERENCES cases(id), position INTEGER NOT NULL,
                    previous TEXT NOT NULL, digest TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(evidence, position)
                );
                CREATE OR REPLACE FUNCTION reject_evidence_change() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN
                    RAISE EXCEPTION 'Originals, derivatives and evidence audit entries are immutable';
                END; $$;
            """)
            for table in ("cases", "versions", "ledger", "video_outputs"):
                db.executescript(f"""
                    CREATE OR REPLACE TRIGGER append_only
                    BEFORE UPDATE OR DELETE ON {table}
                    FOR EACH ROW EXECUTE FUNCTION reject_evidence_change();
                """)
            cases.install(db)

    def connect(self):
        return connect(self.dsn, self.schema)
