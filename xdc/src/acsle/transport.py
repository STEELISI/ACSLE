"""Copy new log bytes from a node into the archive, over SSH.

The node side is `acsle-export` (ttylog_src/acsle-export). Traces and CSVs only
ever grow, so each sync asks for the bytes past what the archive already has.
Every file in the archive stays an exact prefix of the node's file.
"""

import os
import re
import shlex
import socket
import subprocess
import threading
import time

from . import blacklist

LIST_TIMEOUT = 60
SAFE_NAME = re.compile(r'^(ttylog\.[A-Za-z0-9_.@+-]+\.trace|analyze\.[A-Za-z0-9_.@+-]+\.csv)$')
NODE_ID_RE = re.compile(r'^[0-9a-fA-F-]{36}$')
KIND_DIRS = {'trace': 'ttylog', 'csv': 'analyze_cont'}
NO_NODE_ID = 'no-node-id'


class NodeError(Exception):
    pass


class NotACSLENode(NodeError):
    """The host answered but has no acsle-export (not a node, or an older acsle-ttylog)"""


def node_label(target, conf):
    """'alice@n0.infra.r.e.p.test' -> ('n0', 'r.e.p'). Names resolve on the XDC's infranet.

    Whatever follows rid.eid.pid (SPHERE adds a DNS suffix such as ".test") is dropped.
    """
    host = target.split('://', 1)[-1].rsplit('@', 1)[-1].split(':', 1)[0]
    fqdn = host if '.infra.' in host else socket.getfqdn(host)
    if '.infra.' in fqdn:
        node, rest = fqdn.split('.infra.', 1)
        realization = '.'.join(rest.split('.')[:3])
    else:
        node, realization = host, ''
    return node, conf['REALIZATION'] or realization or 'unknown'


def _ssh_argv(conf, target, remote):
    return shlex.split(conf['SSH_COMMAND']) + [
        '-o', 'BatchMode=yes', '-o', 'ConnectTimeout={}'.format(conf.ssh_timeout),
        target, remote]


def _raise_for(target, proc_rc, stderr):
    err = (stderr or b'').decode(errors='replace').strip()
    if proc_rc == 127 or 'acsle-export: not found' in err or 'acsle-export: command not found' in err:
        raise NotACSLENode('{}: acsle-export not found (not an ACSLE node, or acsle-ttylog is older '
                           'than 0.2)'.format(target))
    last = err.splitlines()[-1] if err else 'exit status {}'.format(proc_rc)
    raise NodeError('{}: {}'.format(target, last))


def list_remote(conf, target):
    """(node_id or '', [(kind, size, name), ...], [blacklist pattern, ...]) for the node"""
    try:
        proc = subprocess.run(_ssh_argv(conf, target, 'acsle-export list'),
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=LIST_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise NodeError('{}: no answer after {}s'.format(target, LIST_TIMEOUT))
    if proc.returncode != 0:
        _raise_for(target, proc.returncode, proc.stderr)
    node_id, files, patterns = '', [], []
    for line in proc.stdout.decode(errors='replace').splitlines():
        if line.startswith('pattern\t'):
            patterns.append(line[len('pattern\t'):].strip())
            continue
        parts = line.split('\t')
        if parts[0] == 'node' and len(parts) == 2:
            node_id = parts[1].strip().lower() if NODE_ID_RE.match(parts[1].strip()) else ''
        elif len(parts) == 3 and parts[0] in KIND_DIRS and parts[1].isdigit() and SAFE_NAME.match(parts[2]):
            files.append((parts[0], int(parts[1]), parts[2]))
    return node_id, files, [p for p in patterns if p]


def fetch(conf, target, requests, on_data):
    """Ask for (kind, name, offset, length) ranges; on_data(request, bytes) per range, in order"""
    if not requests:
        return
    proc = subprocess.Popen(_ssh_argv(conf, target, 'acsle-export fetch'),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    body = ''.join('{} {} {} {}\n'.format(*r) for r in requests).encode()

    def feed():
        try:
            proc.stdin.write(body)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    stderr = []
    writer = threading.Thread(target=feed, daemon=True)
    reader = threading.Thread(target=lambda: stderr.append(proc.stderr.read()), daemon=True)
    writer.start()
    reader.start()
    try:
        for req in requests:
            header = proc.stdout.readline()
            if not header.strip().isdigit():
                break
            n = int(header)
            data = proc.stdout.read(n) if n else b''
            if len(data) != n:
                break
            on_data(req, data)
        else:
            proc.stdout.close()
            proc.wait()
            return
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        reader.join(5)
    _raise_for(target, proc.returncode or 1, stderr[0] if stderr else b'')


def node_dir(conf, realization, node, node_id):
    return os.path.join(conf.archive_dir, realization, node, node_id or NO_NODE_ID)


def pull(conf, target):
    """Bring the archive copy of one node up to date. Returns a summary dict."""
    node, realization = node_label(target, conf)
    node_id, files, patterns = list_remote(conf, target)
    base = node_dir(conf, realization, node, node_id)
    if files or patterns:
        os.makedirs(base, exist_ok=True)
        blacklist.save_patterns(os.path.join(base, blacklist.FILE_NAME), patterns)
    requests = []
    for kind, size, name in files:
        path = os.path.join(base, KIND_DIRS[kind], name)
        have = os.path.getsize(path) if os.path.exists(path) else 0
        if size > have:
            requests.append((kind, name, have, size - have))
        elif size < have:
            # Shouldn't happen (logs only grow, and a reimage gives a new node
            # ID), but never overwrite archived data: keep the old copy aside
            os.replace(path, '{}.replaced-{}'.format(path, int(time.time())))
            requests.append((kind, name, 0, size))
    stats = {'node': node, 'realization': realization, 'node_id': node_id, 'dir': base,
             'files': 0, 'bytes': 0}

    def write(req, data):
        kind, name, offset, _ = req
        d = os.path.join(base, KIND_DIRS[kind])
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name)
        with open(path, 'ab') as f:
            if f.tell() != offset:
                raise NodeError('{}: archive copy of {} changed during sync'.format(target, name))
            f.write(data)
        stats['files'] += 1
        stats['bytes'] += len(data)

    fetch(conf, target, requests, write)
    return stats
