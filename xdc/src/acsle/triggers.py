"""Hooks that start syncs: the ssh wrapper in ~/.bashrc and the Jupyter startup hook.

Both are marked blocks that `acsle xdc init` adds and `acsle xdc unhook` removes.
"""

import os
import re
import shlex
import subprocess

from . import sync

BEGIN, END = '# >>> acsle >>>', '# <<< acsle <<<'
BLOCK_RE = re.compile(r'\n?' + re.escape(BEGIN) + r'.*?' + re.escape(END) + r'\n?', re.S)

# ssh(1) options that take a value
SSH_VALUE_OPTS = set('BbcDEeFIiJLlmOoPpQRSWw')


def ssh_destination(args):
    """The destination in an ssh command line, or None"""
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--':
            return args[i + 1] if i + 1 < len(args) else None
        if a.startswith('-') and len(a) > 1:
            for j, c in enumerate(a[1:], 1):
                if c in SSH_VALUE_OPTS:
                    if j == len(a) - 1:
                        i += 1   # the value is the next word
                    break
            i += 1
            continue
        return a
    return None


def ssh_main(args):
    """`acsle ssh ...`: run ssh, then sync that node in the background"""
    try:
        rc = subprocess.call(['ssh'] + args)
    except KeyboardInterrupt:
        rc = 130
    dest = ssh_destination(args)
    if dest:
        try:
            sync.spawn_exit_sync(dest)
        except OSError:
            pass   # never get in the way of the user's shell
    return rc


def _replace_block(path, block):
    try:
        with open(path) as f:
            text = f.read()
    except FileNotFoundError:
        text = ''
    new = BLOCK_RE.sub('\n', text).rstrip('\n')
    if block:
        new = (new + '\n\n' if new else '') + block
    new += '\n'
    if new.strip() == text.strip():
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(new)
    return True


def bashrc_path():
    return os.path.expanduser('~/.bashrc')


def jupyter_config_path():
    d = os.environ.get('JUPYTER_CONFIG_DIR') or os.path.expanduser('~/.jupyter')
    return os.path.join(d, 'jupyter_server_config.py')


def bashrc_block(acsle):
    q = shlex.quote(acsle)
    return '\n'.join([
        BEGIN,
        '# Added by `acsle xdc init`: syncs a node to the XDC when you leave it, and keeps',
        '# the background sync running. Remove with `acsle xdc unhook`.',
        'if [ -x {} ]; then'.format(q),
        '    ssh() {{ {} ssh "$@"; }}'.format(q),
        '    case $- in *i*) {} sync --ensure-loop >/dev/null 2>&1 ;; esac'.format(q),
        'fi',
        END,
    ])


def jupyter_block(acsle):
    return '\n'.join([
        BEGIN,
        '# Added by `acsle xdc init`: starts the background sync with Jupyter.',
        '# Remove with `acsle xdc unhook`.',
        'import subprocess as _acsle_sp',
        'try:',
        '    _acsle_sp.Popen([{!r}, "sync", "--ensure-loop"], stdin=_acsle_sp.DEVNULL,'.format(acsle),
        '                    stdout=_acsle_sp.DEVNULL, stderr=_acsle_sp.DEVNULL, start_new_session=True)',
        'except Exception:',
        '    pass',
        END,
    ])


def install(acsle):
    """Add both hooks. Returns the files changed."""
    changed = []
    if _replace_block(bashrc_path(), bashrc_block(acsle)):
        changed.append(bashrc_path())
    if _replace_block(jupyter_config_path(), jupyter_block(acsle)):
        changed.append(jupyter_config_path())
    return changed


def uninstall():
    changed = []
    for path in (bashrc_path(), jupyter_config_path()):
        if os.path.exists(path) and _replace_block(path, None):
            changed.append(path)
    return changed
