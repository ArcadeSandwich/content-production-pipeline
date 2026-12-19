"""SQLite database: schema and connection helpers."""
import sqlite3
from flask import g, current_app

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    pw_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('manager','editor','artist')),
    client_id INTEGER REFERENCES clients(id),   -- set for artists only
    active INTEGER NOT NULL DEFAULT 1,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    token TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    client_id INTEGER REFERENCES clients(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    used_by INTEGER REFERENCES users(id),
    created TEXT NOT NULL
);
-- An asset is one video in the library; its files are versions (0 = RAW).
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    title TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '',
    orientation TEXT NOT NULL CHECK (orientation IN ('horizontal','vertical')),
    archived INTEGER NOT NULL DEFAULT 0,
    -- Rights: may this video be posted? Publishing is blocked unless 'ok' and not_before has passed.
    rights TEXT NOT NULL DEFAULT 'unchecked' CHECK (rights IN ('unchecked','ok','dont')),
    not_before TEXT,                            -- YYYY-MM-DD (Oslo), or NULL
    rights_note TEXT NOT NULL DEFAULT '',
    created_by INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL
);
-- Files are stored by content hash and never overwritten.
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY,
    asset_id INTEGER NOT NULL REFERENCES assets(id),
    number INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    filename TEXT NOT NULL,
    size INTEGER NOT NULL,
    width INTEGER, height INTEGER, duration REAL,
    note TEXT NOT NULL DEFAULT '',
    uploaded_by INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL,
    UNIQUE (asset_id, number)
);
-- A campaign groups the posts for one release (single, tour, launch).
CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    name TEXT NOT NULL,
    brief TEXT NOT NULL DEFAULT '',
    starts TEXT, ends TEXT,                     -- YYYY-MM-DD or NULL
    created_by INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL
);
-- status: draft | in_review | changes_requested | approved | published
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    title TEXT NOT NULL,
    caption TEXT NOT NULL DEFAULT '',
    version_id INTEGER REFERENCES versions(id),
    platforms TEXT NOT NULL DEFAULT '{}',      -- JSON: {platform: {option: value}}
    publish_at TEXT,                            -- UTC ISO time, or NULL = unscheduled
    status TEXT NOT NULL DEFAULT 'draft',
    campaign_id INTEGER REFERENCES campaigns(id),
    created_by INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
-- A review is an exact snapshot of a post, sent to the artist.
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    snapshot TEXT NOT NULL,                     -- JSON copy of the post at send time
    outdated INTEGER NOT NULL DEFAULT 0,
    sent_by INTEGER NOT NULL REFERENCES users(id),
    sent TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
    review_id INTEGER NOT NULL REFERENCES reviews(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    decision TEXT NOT NULL CHECK (decision IN ('approved','changes_requested')),
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    review_id INTEGER REFERENCES reviews(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    body TEXT NOT NULL,
    internal INTEGER NOT NULL DEFAULT 0,        -- 1 = hidden from artists
    created TEXT NOT NULL
);
-- Revision marks: a point on one version's timeline with a note.
CREATE TABLE IF NOT EXISTS marks (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES versions(id),
    t REAL NOT NULL,                            -- seconds from the start
    note TEXT NOT NULL DEFAULT '',
    user_id INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);
-- In-app notifications (the bell).
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    text TEXT NOT NULL,
    link TEXT NOT NULL,
    read INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL
);
-- Activity log: who did what, written as a sentence.
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    client_id INTEGER REFERENCES clients(id),
    text TEXT NOT NULL,
    link TEXT,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS publish_log (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    review_id INTEGER NOT NULL REFERENCES reviews(id),
    platform TEXT NOT NULL,
    result TEXT NOT NULL,
    created TEXT NOT NULL
);
-- Posting to YouTube (posting.py). One row per post, so a post can't go out twice.
-- status: sending | stopped (safe to try again) | unsure (may be on YouTube) | done
CREATE TABLE IF NOT EXISTS youtube_posts (
    post_id INTEGER PRIMARY KEY REFERENCES posts(id),
    status TEXT NOT NULL,
    details TEXT NOT NULL,                      -- JSON: the file and everything YouTube gets
    sent INTEGER NOT NULL DEFAULT 0,            -- bytes YouTube has
    address BLOB,                               -- YouTube's address for this upload, locked
    address_details TEXT,                       -- the details that address was asked for with
    finishing INTEGER NOT NULL DEFAULT 0,       -- 1 = the last piece was sent, so there may be a video
    video_id TEXT,
    message TEXT NOT NULL DEFAULT '',
    user_id INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    publish_at TEXT,                            -- when YouTube makes it public, or NULL = posted right away
    privacy TEXT,                               -- what YouTube says it is now
    later INTEGER NOT NULL DEFAULT 0,           -- 1 = stopped, but the website tries again by itself
    watch INTEGER NOT NULL DEFAULT 0,           -- 1 = waiting for YouTube to make it public
    checked TEXT                                -- when we last asked YouTube about that
);
"""

# Columns that databases from before version 3.2 don't have yet.
NEWER = {"youtube_posts": {"publish_at": "TEXT", "privacy": "TEXT", "later": "INTEGER NOT NULL DEFAULT 0",
                           "watch": "INTEGER NOT NULL DEFAULT 0", "checked": "TEXT"}}


def get_db():
    if "db" not in g:
        path = current_app.config["DATABASE"]
        if current_app.config["PROFILES"]:
            from . import profiles
            path = profiles.folder() / "app.db"
        g.db = sqlite3.connect(path)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(path):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for table, columns in NEWER.items():
        there = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in there:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    con.commit()
    con.close()
