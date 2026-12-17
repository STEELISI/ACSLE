-- acsle.db: built from the raw archive and rebuilt from it at any time.
-- Paths are relative to the data directory.

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- One row per recorded session. uuid comes from the trace header
-- ("Session UUID is ..."), or is derived for traces written before that line existed.
CREATE TABLE IF NOT EXISTS sessions (
    uuid        TEXT PRIMARY KEY,
    realization TEXT NOT NULL,      -- rid.eid.pid the node belonged to
    node        TEXT NOT NULL,      -- node name as the XDC reaches it, e.g. n0
    hostname    TEXT,               -- the node's own hostname, from the trace file name
    node_id     TEXT,               -- changes when the node's disk is reimaged
    boot_id     TEXT,
    user        TEXT NOT NULL,
    number      INTEGER NOT NULL,   -- per-user session number on the node; repeats after a reimage
    home        TEXT,
    start_ts    INTEGER,
    last_ts     INTEGER,
    closed      INTEGER NOT NULL DEFAULT 0,
    n_commands  INTEGER NOT NULL DEFAULT 0,
    legacy_id   INTEGER NOT NULL DEFAULT 0,  -- 1 when uuid was derived, not recorded
    trace_path  TEXT NOT NULL UNIQUE,
    csv_path    TEXT,
    ingested_at INTEGER
);
CREATE INDEX IF NOT EXISTS sessions_by_user ON sessions (user, start_ts);
CREATE INDEX IF NOT EXISTS sessions_by_node ON sessions (realization, node, start_ts);

-- One row per command, from the session's CSV
CREATE TABLE IF NOT EXISTS commands (
    id           INTEGER PRIMARY KEY,
    session_uuid TEXT NOT NULL REFERENCES sessions (uuid) ON DELETE CASCADE,
    seq          INTEGER NOT NULL,  -- 1-based position in the session
    ts           INTEGER,
    cwd          TEXT,
    command      TEXT,
    output       TEXT,
    prompt       TEXT,
    UNIQUE (session_uuid, seq)
);
CREATE INDEX IF NOT EXISTS commands_by_ts ON commands (ts);

-- Size and mtime of each archive file when it was last ingested; unchanged files are skipped
CREATE TABLE IF NOT EXISTS ingest_state (
    path  TEXT PRIMARY KEY,
    size  INTEGER NOT NULL,
    mtime REAL NOT NULL
);

-- One row per node per sync attempt
CREATE TABLE IF NOT EXISTS syncs (
    id       INTEGER PRIMARY KEY,
    node     TEXT NOT NULL,
    reason   TEXT,                  -- exit, timer, manual or final
    started  INTEGER NOT NULL,
    finished INTEGER,
    ok       INTEGER NOT NULL DEFAULT 0,
    files    INTEGER NOT NULL DEFAULT 0,
    bytes    INTEGER NOT NULL DEFAULT 0,
    message  TEXT
);
