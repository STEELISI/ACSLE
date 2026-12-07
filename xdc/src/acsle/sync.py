"""Run syncs: one at a time, from one XDC, whatever started them.

Three things start a sync: leaving a node (`acsle ssh`), the background loop
(every SYNC_INTERVAL seconds), and the user (`acsle sync`, `acsle sync --final`).
They all take the same lock, so acsle.db has a single writer. The lock is in
/tmp on the XDC's own disk; the WRITER file in the data directory stops a
second XDC (or a second user) from writing to the same database.
"""

import contextlib
import errno
import fcntl
import getpass
import json
import os
import subprocess
import sys
import time

from . import config, db, ingest, transport


class Busy(Exception):
    pass


class SetupError(Exception):
    pass


@contextlib.contextmanager
def lock(name, wait):
    """wait: 0 = fail at once if held, None = wait forever, else seconds"""
    os.makedirs(config.LOCK_DIR, mode=0o700, exist_ok=True)
    f = open(os.path.join(config.LOCK_DIR, name + '.lock'), 'a+')
    deadline = None if wait is None else time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EACCES):
                    raise
                if deadline is not None and time.monotonic() >= deadline:
                    raise Busy(name)
                time.sleep(0.5)
        yield
    finally:
        f.close()


def is_held(name):
    try:
        with lock(name, 0):
            return False
    except Busy:
        return True


def writer_identity():
    return '{} {}'.format(config.xdc_name(), getpass.getuser())


def check_writer(conf):
    if not conf.data_dir:
        raise SetupError('no data directory set; run `acsle xdc init --project <project>` first')
    try:
        with open(conf.writer_path) as f:
            owner = f.readline().strip()
    except FileNotFoundError:
        raise SetupError('{} is missing; run `acsle xdc init` first'.format(conf.writer_path))
    if owner != writer_identity():
        raise SetupError(
            '{} is written by "{}", and this is "{}". Only one XDC user writes to a database. '
            'To make this one the writer, run `acsle xdc init --take-over`.'.format(
                conf.data_dir, owner, writer_identity()))


def _save_status(results):
    os.makedirs(config.STATE_DIR, exist_ok=True)
    path = os.path.join(config.STATE_DIR, 'status.json')
    try:
        with open(path) as f:
            status = json.load(f)
    except (FileNotFoundError, ValueError):
        status = {}
    nodes = status.setdefault('nodes', {})
    for r in results:
        entry = nodes.setdefault(r['target'], {})
        entry['last_try'] = r['finished']
        entry['reason'] = r['reason']
        entry['error'] = r['error']
        if r['ok']:
            entry['last_ok'] = r['finished']
    status['last_run'] = int(time.time())
    with open(path + '.tmp', 'w') as f:
        json.dump(status, f, indent=2)
    os.replace(path + '.tmp', path)


def load_status():
    try:
        with open(os.path.join(config.STATE_DIR, 'status.json')) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def sync_one(conf, conn, target, reason, record_failure=True):
    started = int(time.time())
    result = {'target': target, 'reason': reason, 'ok': False, 'not_node': False, 'files': 0,
              'bytes': 0, 'sessions': 0, 'error': None}
    try:
        stats = transport.pull(conf, target)
        result.update(files=stats['files'], bytes=stats['bytes'])
        if os.path.isdir(stats['dir']):
            result['sessions'] = ingest.ingest_node_dir(conn, conf.data_dir, stats['dir'])
        result['ok'] = True
    except transport.NotACSLENode as e:
        result.update(not_node=True, error=str(e))
    except (transport.NodeError, OSError) as e:
        result['error'] = str(e)
    result['finished'] = int(time.time())
    if not (result['ok'] or record_failure):
        return result
    with conn:
        conn.execute('INSERT INTO syncs (node, reason, started, finished, ok, files, bytes, message) '
                     'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                     (target, reason, started, result['finished'], int(result['ok']),
                      result['files'], result['bytes'], result['error']))
    return result


def sync_nodes(conf, targets, reason, wait, record_failures=True):
    """Sync each target in turn under the sync lock. Raises Busy or SetupError.

    record_failures=False keeps failed attempts out of the database and status:
    used after `ssh somehost` to a host that may not be a node at all.
    """
    with lock('sync', wait):
        check_writer(conf)
        conn = db.open_rw(conf.db_path)
        try:
            db.init(conn)
            results = [sync_one(conf, conn, t, reason, record_failures) for t in targets]
        finally:
            conn.close()
    _save_status([r for r in results if r['ok'] or record_failures])
    return results


def rebuild(conf):
    """Recreate acsle.db from the archive; the old file is kept as acsle.db.bak"""
    with lock('sync', None):
        check_writer(conf)
        if os.path.exists(conf.db_path):
            os.replace(conf.db_path, conf.db_path + '.bak')
        conn = db.open_rw(conf.db_path)
        try:
            db.init(conn)
            return ingest.ingest_all(conn, conf.data_dir)
        finally:
            conn.close()


def log(msg):
    print('{} {}'.format(time.strftime('%Y-%m-%d %H:%M:%S'), msg), flush=True)


def run_loop():
    """The background sync. Exits at once if another loop already runs for this user."""
    try:
        with lock('loop', 0):
            os.makedirs(config.STATE_DIR, exist_ok=True)
            with open(os.path.join(config.STATE_DIR, 'loop.pid'), 'w') as f:
                f.write(str(os.getpid()))
            log('background sync started (pid {})'.format(os.getpid()))
            while True:
                conf = config.load()   # pick up edits without a restart
                nodes = config.load_nodes()
                if nodes and conf.data_dir:
                    try:
                        for r in sync_nodes(conf, nodes, 'timer', wait=0):
                            if not r['ok'] or r['files']:
                                log('{}: {}'.format(r['target'], r['error'] or '{} files, {} bytes'.format(
                                    r['files'], r['bytes'])))
                    except Busy:
                        pass   # another sync is running; try again next round
                    except SetupError as e:
                        log(str(e))
                    except Exception as e:   # keep the loop alive whatever happens
                        log('sync failed: {!r}'.format(e))
                time.sleep(conf.interval)
    except Busy:
        return 0


def _spawn(args):
    os.makedirs(config.STATE_DIR, exist_ok=True)
    logpath = os.path.join(config.STATE_DIR, 'sync.log')
    if os.path.exists(logpath) and os.path.getsize(logpath) > 1 << 20:
        os.replace(logpath, logpath + '.1')
    with open(logpath, 'a') as out:
        subprocess.Popen([sys.executable, '-m', 'acsle'] + args, stdin=subprocess.DEVNULL,
                         stdout=out, stderr=out, start_new_session=True, close_fds=True)


def ensure_loop():
    """Start the background sync unless it's running. True if this call started it."""
    if is_held('loop'):
        return False
    _spawn(['sync', '--loop'])
    return True


def spawn_exit_sync(target):
    """After leaving a node: sync it in the background, a moment after logout finishes"""
    _spawn(['sync', '--reason', 'exit', '--delay', '2', '--quiet', '--host', target])
