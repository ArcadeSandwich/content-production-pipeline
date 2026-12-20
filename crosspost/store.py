"""The database. One file per mode, in that mode's own folder. No accounts of any kind."""
import json
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS draft (
    id INTEGER PRIMARY KEY CHECK (id = 1), token TEXT NOT NULL,
    clip_sha TEXT, clip_name TEXT, clip_size INTEGER,
    title TEXT NOT NULL DEFAULT '', caption TEXT NOT NULL DEFAULT '', when_at TEXT, later INTEGER NOT NULL DEFAULT 0,
    platforms TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL, caption TEXT NOT NULL, clip_sha TEXT NOT NULL, clip_name TEXT NOT NULL,
    clip_size INTEGER NOT NULL, when_at TEXT, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sends (
    post_id INTEGER NOT NULL REFERENCES posts (id), platform TEXT NOT NULL,
    state TEXT NOT NULL, percent INTEGER NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '', options TEXT NOT NULL DEFAULT '{}',
    sent INTEGER NOT NULL DEFAULT 0, attempt INTEGER NOT NULL DEFAULT 0, address TEXT, extra TEXT NOT NULL DEFAULT '{}', updated TEXT NOT NULL,
    PRIMARY KEY (post_id, platform));
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.media = self.folder / "media"
        self.pieces = self.folder / "pieces"
        con = self.connect()
        try:
            with con:
                con.executescript(SCHEMA)
                if "later" not in [r["name"] for r in con.execute("PRAGMA table_info(draft)")]:
                    con.execute("ALTER TABLE draft ADD COLUMN later INTEGER NOT NULL DEFAULT 0")
                if "attempt" not in [r["name"] for r in con.execute("PRAGMA table_info(sends)")]:
                    con.execute("ALTER TABLE sends ADD COLUMN attempt INTEGER NOT NULL DEFAULT 0")
                if "extra" not in [r["name"] for r in con.execute("PRAGMA table_info(sends)")]:
                    con.execute("ALTER TABLE sends ADD COLUMN extra TEXT NOT NULL DEFAULT '{}'")
                con.execute("INSERT OR IGNORE INTO draft (id, token) VALUES (1, ?)", (secrets.token_hex(8),))
                floor = self.numbers_used()   # post numbers are never used again, also after deleting
                if floor:
                    row = con.execute("SELECT seq FROM sqlite_sequence WHERE name = 'posts'").fetchone()
                    if row is None:
                        con.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('posts', ?)", (floor,))
                    elif row["seq"] < floor:
                        con.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'posts'", (floor,))
        finally:
            con.close()

    @property
    def _numbers_file(self):
        return self.folder.parent / "post-numbers.json"

    def numbers_used(self):
        """The highest post number ever given in this data folder (kept outside the folders that get deleted)."""
        try:
            return int(json.loads(self._numbers_file.read_text())["highest"])
        except (OSError, ValueError, KeyError, TypeError):
            return 0

    def remember_numbers(self):
        """Call before deleting: writes down the highest post number so that it is never used again."""
        rows = self.query("SELECT MAX(id) AS m FROM posts")
        seq = self.query("SELECT seq FROM sqlite_sequence WHERE name = 'posts'")
        highest = max(self.numbers_used(), rows[0]["m"] or 0, seq[0]["seq"] if seq else 0)
        tmp = self._numbers_file.with_suffix(f".{secrets.token_hex(3)}.tmp")
        tmp.write_text(json.dumps({"highest": highest}))
        tmp.replace(self._numbers_file)

    def connect(self):
        con = sqlite3.connect(self.folder / "app.db", timeout=30, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        return con

    def query(self, sql, args=()):
        con = self.connect()
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def execute(self, sql, args=()):
        """Runs one statement; returns the number of rows it changed."""
        con = self.connect()
        try:
            return con.execute(sql, args).rowcount
        finally:
            con.close()

    # ----- settings -----
    def setting(self, key, default=None):
        rows = self.query("SELECT value FROM settings WHERE key = ?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def set_setting(self, key, value):
        self.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                     (key, json.dumps(value)))

    # ----- sends -----
    def send(self, post_id, platform):
        rows = self.query("SELECT * FROM sends WHERE post_id = ? AND platform = ?", (post_id, platform))
        return rows[0] if rows else None

    def update_send(self, post_id, platform, **values):
        keys = ", ".join(f"{k} = ?" for k in values)
        return self.execute(f"UPDATE sends SET {keys}, updated = ? WHERE post_id = ? AND platform = ?",
                            (*values.values(), now(), post_id, platform))
