"""Load archive files into acsle.db.

archive/<realization>/<node>/<node-id>/ttylog/ttylog.<host>.<user>.<N>.trace
                                      /analyze_cont/analyze.<user>.<N>.csv

A session is re-read whenever its trace or CSV changed since the last ingest,
and its commands are replaced as a whole, so a row that was half-written last
time is corrected. Sessions are small, so this stays cheap.
"""

import glob
import os
import time

from . import blacklist, tracefile
from .transport import NO_NODE_ID


def _unchanged(conn, rel, st):
    row = conn.execute('SELECT size, mtime FROM ingest_state WHERE path = ?', (rel,)).fetchone()
    return row is not None and row['size'] == st.st_size and row['mtime'] == st.st_mtime


def _mark(conn, rel, st):
    conn.execute('INSERT OR REPLACE INTO ingest_state (path, size, mtime) VALUES (?, ?, ?)',
                 (rel, st.st_size, st.st_mtime))


def ingest_node_dir(conn, data_dir, base):
    """Ingest one archive/<realization>/<node>/<node-id> directory. Returns sessions updated."""
    rel_base = os.path.relpath(base, os.path.join(data_dir, 'archive'))
    parts = rel_base.split(os.sep)
    if len(parts) != 3:
        return 0
    realization, node, dir_node_id = parts
    # Patterns changed since the last ingest: re-read every session so the new
    # ones apply to what was loaded before (and removed ones bring rows back)
    hidden = blacklist.for_node_dir(data_dir, base)
    bl_key = 'blacklist:' + rel_base
    row = conn.execute('SELECT value FROM meta WHERE key = ?', (bl_key,)).fetchone()
    refilter = (row['value'] if row else blacklist.Blacklist([]).signature) != hidden.signature
    updated = 0
    for trace in sorted(glob.glob(os.path.join(base, 'ttylog', 'ttylog.*.trace'))):
        parsed = tracefile.parse_trace_name(os.path.basename(trace))
        if not parsed:
            continue
        hostname, user, number = parsed
        csv_path = os.path.join(base, 'analyze_cont', tracefile.csv_name(user, number))
        has_csv = os.path.exists(csv_path)
        rel_trace = os.path.relpath(trace, data_dir)
        rel_csv = os.path.relpath(csv_path, data_dir) if has_csv else None
        st_trace = os.stat(trace)
        st_csv = os.stat(csv_path) if has_csv else None
        known = conn.execute('SELECT 1 FROM sessions WHERE trace_path = ?', (rel_trace,)).fetchone()
        if not refilter and known and _unchanged(conn, rel_trace, st_trace) and (
                not has_csv or _unchanged(conn, rel_csv, st_csv)):
            continue

        info = tracefile.read_trace_info(trace)
        rows = tracefile.read_csv_rows(csv_path) if has_csv else []
        rows = [r for r in rows if not hidden(r['command'])]
        node_id = info['node_id'] or (None if dir_node_id == NO_NODE_ID else dir_node_id)
        stamps = [t for t in (tracefile.to_epoch(r['timestamp']) for r in rows) if t]
        start = info['start_ts'] or (stamps[0] if stamps else None)
        ends = [t for t in [info['last_ts']] + stamps[-1:] if t]
        last = max(ends) if ends else None
        uid, legacy = info['session_uuid'], 0
        if not uid:
            uid, legacy = tracefile.legacy_session_uuid(
                realization, node, node_id, user, number, info['start_ts']), 1

        with conn:
            # A trace whose derived ID changed (its first timestamp arrived) replaces its old row
            conn.execute('DELETE FROM sessions WHERE trace_path = ? AND uuid <> ?', (rel_trace, uid))
            conn.execute('''
                INSERT INTO sessions (uuid, realization, node, hostname, node_id, boot_id, user,
                    number, home, start_ts, last_ts, closed, n_commands, legacy_id, trace_path,
                    csv_path, ingested_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (uuid) DO UPDATE SET
                    realization = excluded.realization, node = excluded.node,
                    hostname = excluded.hostname, node_id = excluded.node_id,
                    boot_id = excluded.boot_id, user = excluded.user, number = excluded.number,
                    home = excluded.home, start_ts = excluded.start_ts, last_ts = excluded.last_ts,
                    closed = excluded.closed, n_commands = excluded.n_commands,
                    legacy_id = excluded.legacy_id, trace_path = excluded.trace_path,
                    csv_path = excluded.csv_path, ingested_at = excluded.ingested_at
            ''', (uid, realization, node, hostname, node_id, info['boot_id'], user, number,
                  info['home'], start, last, int(info['closed']), len(rows), legacy, rel_trace,
                  rel_csv, int(time.time())))
            conn.execute('DELETE FROM commands WHERE session_uuid = ?', (uid,))
            conn.executemany(
                'INSERT INTO commands (session_uuid, seq, ts, cwd, command, output, prompt) '
                'VALUES (?, ?, ?, ?, ?, ?, ?)',
                [(uid, i, tracefile.to_epoch(r['timestamp']), r['cwd'], r['command'], r['output'],
                  r['prompt']) for i, r in enumerate(rows, 1)])
            _mark(conn, rel_trace, st_trace)
            if has_csv:
                _mark(conn, rel_csv, st_csv)
        updated += 1
    with conn:
        conn.execute('INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)', (bl_key, hidden.signature))
    return updated


def ingest_all(conn, data_dir):
    """Ingest every node directory in the archive. Returns sessions updated."""
    total = 0
    for base in sorted(glob.glob(os.path.join(data_dir, 'archive', '*', '*', '*'))):
        if os.path.isdir(base):
            total += ingest_node_dir(conn, data_dir, base)
    return total
