"""Open acsle.db.

The database sits on /project, which is network storage. SQLite's locking is
unreliable there and WAL mode needs shared memory that network filesystems
don't provide, so: rollback journal (journal_mode=DELETE), one writer (`acsle
sync`, serialised by a local lock), and read-only connections for everything else.
"""

import os
import re
import sqlite3

SCHEMA_VERSION = '1'
_SCHEMA = os.path.join(os.path.dirname(__file__), 'schema.sql')

_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS commands_fts
    USING fts5(command, output, content='commands', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS commands_fts_ins AFTER INSERT ON commands BEGIN
    INSERT INTO commands_fts (rowid, command, output) VALUES (new.id, new.command, new.output);
END;
CREATE TRIGGER IF NOT EXISTS commands_fts_del AFTER DELETE ON commands BEGIN
    INSERT INTO commands_fts (commands_fts, rowid, command, output)
        VALUES ('delete', old.id, old.command, old.output);
END;
CREATE TRIGGER IF NOT EXISTS commands_fts_upd AFTER UPDATE ON commands BEGIN
    INSERT INTO commands_fts (commands_fts, rowid, command, output)
        VALUES ('delete', old.id, old.command, old.output);
    INSERT INTO commands_fts (rowid, command, output) VALUES (new.id, new.command, new.output);
END;
"""


def _regexp(pattern, value):
    return value is not None and re.search(pattern, value) is not None


def open_rw(path):
    conn = sqlite3.connect(path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=DELETE')
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=60000')
    return conn


def open_ro(path):
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    conn = sqlite3.connect('file:{}?mode=ro'.format(path), uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=30000')
    conn.create_function('regexp', 2, _regexp, deterministic=True)
    return conn


def has_fts(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'commands_fts'").fetchone() is not None


def init(conn):
    """Create the tables if they're missing. Safe to run on every sync."""
    with open(_SCHEMA) as f:
        conn.executescript(f.read())
    try:
        conn.executescript(_FTS)
    except sqlite3.OperationalError:
        pass  # SQLite built without FTS5: search falls back to scanning
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
                 (SCHEMA_VERSION,))
    conn.commit()
