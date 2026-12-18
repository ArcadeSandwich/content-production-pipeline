-- Artist Content Workspace: P0 data model (SQLite for the local prototype).
-- Entity names follow the spec's engineering handoff so a later move to Postgres is direct.

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    pw_hash TEXT NOT NULL,
    created TEXT NOT NULL
);

-- One private workspace per artist. Everything below belongs to exactly one workspace.
CREATE TABLE IF NOT EXISTS workspaces (
    id INTEGER PRIMARY KEY,
    artist_name TEXT NOT NULL,
    created TEXT NOT NULL
);

-- role: manager | editor | client.  can_approve must be granted explicitly (managers too).
CREATE TABLE IF NOT EXISTS memberships (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    role TEXT NOT NULL CHECK (role IN ('manager','editor','client')),
    can_approve INTEGER NOT NULL DEFAULT 0,
    revoked INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL,
    UNIQUE (workspace_id, user_id)
);

CREATE TABLE IF NOT EXISTS invites (
    token TEXT PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    role TEXT NOT NULL,
    can_approve INTEGER NOT NULL DEFAULT 0,
    email TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES users(id),
    used INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    title TEXT NOT NULL,
    owner_id INTEGER REFERENCES users(id),
    starts TEXT, ends TEXT,
    brief TEXT NOT NULL DEFAULT '',
    verified_facts TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL
);

-- An asset is a library item; its files are immutable asset_versions.
-- clearance: unreviewed | cleared | do_not_use
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    title TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '',
    campaign_id INTEGER REFERENCES campaigns(id),
    credit TEXT NOT NULL DEFAULT '',
    clearance TEXT NOT NULL DEFAULT 'unreviewed',
    embargo_until TEXT,          -- UTC ISO; must not go live before this
    usage_notes TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS asset_versions (
    id INTEGER PRIMARY KEY,
    asset_id INTEGER NOT NULL REFERENCES assets(id),
    number INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    filename TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    width INTEGER, height INTEGER, duration REAL,
    has_thumb INTEGER NOT NULL DEFAULT 0,
    uploaded_by INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL,
    UNIQUE (asset_id, number)
);

-- A post is the planning record for ONE channel. Its editable content lives in draft_* columns;
-- what the client reviews is always an immutable post_versions row.
-- editorial_status: draft | in_review | changes_requested | approved
-- delivery_status:  not_scheduled | handoff_scheduled | awaiting_confirmation | published | failed
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    campaign_id INTEGER REFERENCES campaigns(id),
    title TEXT NOT NULL,
    owner_id INTEGER REFERENCES users(id),
    channel TEXT NOT NULL,
    draft_account TEXT NOT NULL DEFAULT '',
    draft_caption TEXT NOT NULL DEFAULT '',
    draft_media TEXT NOT NULL DEFAULT '[]',      -- JSON list of asset_version ids, in order
    draft_cover INTEGER REFERENCES asset_versions(id),
    draft_publish_notes TEXT NOT NULL DEFAULT '',
    draft_release_window TEXT,                   -- UTC ISO; client-approved if set
    internal_notes TEXT NOT NULL DEFAULT '',
    work_deadline TEXT, review_deadline TEXT, planned_publish TEXT,   -- UTC ISO
    editorial_status TEXT NOT NULL DEFAULT 'draft',
    delivery_status TEXT NOT NULL DEFAULT 'not_scheduled',
    handoff_version_id INTEGER,                  -- version the handoff was scheduled for
    handoff_held INTEGER NOT NULL DEFAULT 0,     -- 1 = held for manager review
    live_url TEXT, published_at TEXT,
    created TEXT NOT NULL, updated TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS post_versions (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    number INTEGER NOT NULL,
    content TEXT NOT NULL,       -- JSON snapshot: caption, media, cover, account, channel, notes, window
    sent INTEGER NOT NULL DEFAULT 0,   -- 1 = shared with the client for review
    created_by INTEGER NOT NULL REFERENCES users(id),
    created TEXT NOT NULL,
    UNIQUE (post_id, number)
);

-- visibility: internal | client
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY,
    post_id INTEGER NOT NULL REFERENCES posts(id),
    version_id INTEGER REFERENCES post_versions(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    visibility TEXT NOT NULL CHECK (visibility IN ('internal','client')),
    body TEXT NOT NULL,
    created TEXT NOT NULL
);

-- decision: approved | changes_requested
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY,
    version_id INTEGER NOT NULL REFERENCES post_versions(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    decision TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    post_id INTEGER REFERENCES posts(id),
    campaign_id INTEGER REFERENCES campaigns(id),
    title TEXT NOT NULL,
    assignee_id INTEGER REFERENCES users(id),
    due TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL
);

-- In-app notifications. dedupe_key stops one event from notifying twice.
-- Email sending is not connected in the prototype (it needs a mail service account).
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    link TEXT NOT NULL,
    dedupe_key TEXT NOT NULL UNIQUE,
    read INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    user_id INTEGER REFERENCES users(id),
    kind TEXT NOT NULL,
    post_id INTEGER, version_id INTEGER,
    detail TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL
);
