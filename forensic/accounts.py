"""Invitation-based accounts and per-account evidence storage."""
from contextlib import closing, contextmanager
from functools import lru_cache
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
import uuid

from .store import Store


JOIN_LIMIT = threading.BoundedSemaphore(1)
SESSION_SECONDS = 8 * 60 * 60
DUMMY_SALT = b"forenx-invalid-user"


def password_hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 15, r=8, p=1, maxmem=64 * 1024 ** 2)


class Accounts:
    def __init__(self, folder, invite, database_url=None):
        self.folder = folder
        self.invite = invite.encode()
        self.database_url = database_url
        if not database_url:
            folder.mkdir(parents=True, exist_ok=True)
        with self.connect(initialize=True) as db:
            binary = "BYTEA" if database_url else "BLOB"
            schema = """
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, salt BINARY_TYPE NOT NULL, password BINARY_TYPE NOT NULL,
                    failures INTEGER NOT NULL DEFAULT 0, limited_until BIGINT NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token BINARY_TYPE PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                    expires BIGINT NOT NULL
                );
            """
            if not database_url:
                db.execute("PRAGMA journal_mode=WAL")
            db.executescript(schema.replace("BINARY_TYPE", binary))

    @contextmanager
    def connect(self, initialize=False):
        if self.database_url:
            from . import postgres

            with postgres.connect(self.database_url, "forenx_auth", initialize) as db:
                yield db
            return
        with closing(sqlite3.connect(self.folder / "accounts.sqlite3", timeout=20)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def authenticate(self, values, signup=False):
        email, password = values.get("email"), values.get("password")
        if not isinstance(email, str) or not isinstance(password, str):
            raise ValueError("Enter an email and password.")
        email = email.strip().lower()
        if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+", email):
            raise ValueError("Enter a valid email address.")
        if not 12 <= len(password) <= 128:
            raise ValueError("Your app password must contain 12 to 128 characters.")
        if signup:
            invite = values.get("invite")
            if not isinstance(invite, str) or not hmac.compare_digest(invite.encode(), self.invite):
                raise PermissionError("The invitation code is invalid.")
        if not JOIN_LIMIT.acquire(False):
            raise BlockingIOError("Another sign-in is in progress. Try again shortly.")
        try:
            return self.start_session(email, password, signup)
        finally:
            JOIN_LIMIT.release()

    def start_session(self, email, password, signup):
        now = int(time.time())
        with self.connect() as db:
            user = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if signup:
                identifier = uuid.uuid4().hex
                salt = secrets.token_bytes(16)
                encoded = password_hash(password, salt)
                inserted = db.execute("""INSERT INTO users(id,email,salt,password) VALUES (?,?,?,?)
                                         ON CONFLICT (email) DO NOTHING""", (identifier, email, salt, encoded))
                if not inserted.rowcount:
                    raise ValueError("An account with that email already exists. Sign in instead.")
            else:
                if user and user["limited_until"] > now:
                    raise PermissionError("Sign-in temporarily locked. Try again in five minutes.")
                encoded = password_hash(password, user["salt"] if user else DUMMY_SALT)
                if not user or not hmac.compare_digest(encoded, user["password"]):
                    if user:
                        failures = (0 if user["limited_until"] else user["failures"]) + 1
                        db.execute("UPDATE users SET failures=?,limited_until=? WHERE id=?",
                                   (failures, now + 300 if failures >= 6 else 0, user["id"]))
                        db.commit()
                    raise PermissionError("Email or password is incorrect.")
                identifier = user["id"]
                db.execute("UPDATE users SET failures=0,limited_until=0 WHERE id=?", (identifier,))
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            db.execute("INSERT INTO sessions VALUES (?,?,?)",
                       (hashlib.sha256(token.encode()).digest(), identifier, now + SESSION_SECONDS))
        return token

    def user(self, token):
        if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            return None
        with self.connect() as db:
            return db.execute("""SELECT u.id,u.email FROM sessions s JOIN users u ON u.id=s.user_id
                                 WHERE s.token=? AND s.expires>?""",
                              (hashlib.sha256(token.encode()).digest(), int(time.time()))).fetchone()

    def signout(self, token):
        if token:
            with self.connect() as db:
                db.execute("DELETE FROM sessions WHERE token=?", (hashlib.sha256(token.encode()).digest(),))

    def store(self, user):
        # The directory key comes from a stored UUID, never from the request email or URL.
        return self.user_store(user["id"])

    @lru_cache(maxsize=128)
    def user_store(self, identifier):
        if self.database_url:
            from .postgres import PostgresStore

            return PostgresStore(self.database_url, identifier)
        return Store(self.folder / "users" / identifier / "evidence.sqlite3")
