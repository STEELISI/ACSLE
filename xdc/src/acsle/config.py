"""Settings and local state for one XDC user.

Settings live in ~/.config/acsle/xdc.conf (plain KEY=VALUE, like /etc/acsle/acsle.conf
on the nodes). /home is SPHERE's permanent storage, so they survive XDC rebuilds.
Locks go in /tmp: they must be on the container's own disk, not the network mount.
"""

import os
import socket

CONFIG_DIR = os.path.expanduser(os.environ.get('ACSLE_CONFIG_DIR', '~/.config/acsle'))
CONFIG_PATH = os.path.join(CONFIG_DIR, 'xdc.conf')
NODES_PATH = os.path.join(CONFIG_DIR, 'nodes')
STATE_DIR = os.path.expanduser(os.environ.get('ACSLE_STATE_DIR', '~/.local/state/acsle'))
LOCK_DIR = os.environ.get('ACSLE_LOCK_DIR', '/tmp/acsle-{}'.format(os.getuid()))

DEFAULTS = {
    'DATA_DIR': '',          # /project/<proj>/acsle, set by `acsle xdc init`
    'SYNC_INTERVAL': '300',  # seconds between background syncs
    'SSH_COMMAND': 'ssh',    # program used to reach nodes
    'SSH_TIMEOUT': '10',     # ConnectTimeout, seconds
    'REALIZATION': '',       # rid.eid.pid; worked out from node names when empty
}

COMMENTS = {
    'DATA_DIR': 'Archive and database, normally /project/<project>/acsle',
    'SYNC_INTERVAL': 'Seconds between background syncs',
    'SSH_COMMAND': 'Program used to reach the nodes',
    'SSH_TIMEOUT': 'Seconds to wait for a node to answer',
    'REALIZATION': 'rid.eid.pid; when empty it comes from the node names (n0.infra.<rid>.<eid>.<pid>)',
}


class Config(dict):
    @property
    def data_dir(self):
        return self['DATA_DIR']

    @property
    def archive_dir(self):
        return os.path.join(self['DATA_DIR'], 'archive')

    @property
    def db_path(self):
        return os.path.join(self['DATA_DIR'], 'acsle.db')

    @property
    def writer_path(self):
        return os.path.join(self['DATA_DIR'], 'WRITER')

    @property
    def interval(self):
        return max(30, int(self['SYNC_INTERVAL']))

    @property
    def ssh_timeout(self):
        return int(self['SSH_TIMEOUT'])


def load():
    conf = Config(DEFAULTS)
    try:
        with open(CONFIG_PATH) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                conf[key.strip()] = value.strip().strip('"\'')
    except FileNotFoundError:
        pass
    if os.environ.get('ACSLE_DATA_DIR'):
        conf['DATA_DIR'] = os.environ['ACSLE_DATA_DIR']
    return conf


def save(conf):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    lines = ['# acsle on the XDC. Written by `acsle xdc init`; safe to edit.', '']
    for key in DEFAULTS:
        lines.append('# ' + COMMENTS[key])
        lines.append('{}={}'.format(key, conf.get(key, DEFAULTS[key])))
        lines.append('')
    tmp = CONFIG_PATH + '.tmp'
    with open(tmp, 'w') as f:
        f.write('\n'.join(lines))
    os.replace(tmp, CONFIG_PATH)


def load_nodes():
    """Nodes the background sync visits, in the order they were added"""
    try:
        with open(NODES_PATH) as f:
            return [n for n in (line.strip() for line in f) if n and not n.startswith('#')]
    except FileNotFoundError:
        return []


def save_nodes(nodes):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    seen = []
    for n in nodes:
        if n not in seen:
            seen.append(n)
    tmp = NODES_PATH + '.tmp'
    with open(tmp, 'w') as f:
        f.write(''.join(n + '\n' for n in seen))
    os.replace(tmp, NODES_PATH)


def xdc_name():
    return socket.gethostname()
