"""`acsle` on the XDC.

  acsle xdc init --project P   set up the data directory, database and hooks
  acsle ssh NODE               ssh, then sync NODE when you leave
  acsle sync                   sync every known node now (--final before dematerialize)
  acsle status                 last sync per node, background sync, database size
  acsle nodes                  the nodes the background sync visits
  acsle sessions/show/grep     read the database
"""

import argparse
import datetime
import getpass
import os
import shutil
import signal
import sys
import time

from . import __version__, config, db, sync, triggers


def fmt_time(epoch, with_date=True):
    if epoch is None:
        return '-'
    t = datetime.datetime.fromtimestamp(int(epoch))
    return t.strftime('%Y-%m-%d %H:%M:%S' if with_date else '%H:%M:%S')


def ago(epoch):
    if not epoch:
        return 'never'
    s = int(time.time() - epoch)
    for unit, n in (('d', 86400), ('h', 3600), ('m', 60)):
        if s >= n:
            return '{}{} ago'.format(s // n, unit)
    return '{}s ago'.format(s)


def print_table(header, rows):
    widths = [max(len(str(r[i])) for r in [header] + rows) for i in range(len(header))]
    for r in [header] + rows:
        print('  '.join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip())


def acsle_path():
    """Absolute path of this command, for the hooks"""
    # Keep pipx's ~/.local/bin link rather than resolving it: it survives reinstalls
    return os.path.abspath(shutil.which('acsle') or sys.argv[0])


# ---- setup ------------------------------------------------------------------

def cmd_init(args):
    conf = config.load()
    if args.project:
        conf['DATA_DIR'] = os.path.join('/project', args.project, 'acsle')
    if args.data_dir:
        conf['DATA_DIR'] = os.path.abspath(args.data_dir)
    if not conf['DATA_DIR']:
        sys.exit('acsle: give --project <project> (uses /project/<project>/acsle) or --data-dir DIR')
    if args.realization is not None:
        conf['REALIZATION'] = args.realization
    if args.project and not os.path.isdir(os.path.join('/project', args.project)):
        try:
            have = sorted(d for d in os.listdir('/project') if os.path.isdir(os.path.join('/project', d)))
        except OSError:
            have = []
        sys.exit('acsle: /project/{} does not exist. --project takes the SPHERE project (the "pid" '
                 'in rid.eid.pid), not the experiment.{}'.format(
                     args.project, ' Projects here: ' + ', '.join(have) if have else ''))
    try:
        os.makedirs(conf.archive_dir, exist_ok=True)
    except OSError as e:
        sys.exit('acsle: cannot create {}: {}. Use a directory you can write to, '
                 'e.g. --data-dir /project/<project>/{}/acsle or --data-dir ~/acsle-data'.format(
                     conf.archive_dir, e.strerror, getpass.getuser()))

    me = sync.writer_identity()
    try:
        with open(conf.writer_path) as f:
            owner = f.readline().strip()
    except FileNotFoundError:
        owner = None
    if owner and owner != me and not args.take_over:
        sys.exit('acsle: {} is written by "{}". Only one XDC user writes to a database; '
                 'rerun with --take-over to make "{}" the writer.'.format(conf.data_dir, owner, me))
    with open(conf.writer_path, 'w') as f:
        f.write(me + '\n# The one XDC user allowed to write acsle.db. Change with '
                     '`acsle xdc init --take-over`.\n')

    with sync.lock('sync', 120):
        conn = db.open_rw(conf.db_path)
        db.init(conn)
        fts = db.has_fts(conn)
        conn.close()
    config.save(conf)
    print('data directory  {}'.format(conf.data_dir))
    print('database        {}{}'.format(conf.db_path, '' if fts else '  (no FTS5: search scans)'))
    print('settings        {}'.format(config.CONFIG_PATH))
    if not args.no_hooks:
        for path in triggers.install(acsle_path()):
            print('hook added      {}'.format(path))
        if sync.ensure_loop():
            print('background sync started (every {}s)'.format(conf.interval))
    if not config.load_nodes():
        print('\nNo nodes yet. They are added the first time you ssh to one from this XDC '
              '(open a new shell first), or with `acsle nodes add n0 n1 ...`.')
    return 0


def cmd_unhook(args):
    for path in triggers.uninstall():
        print('hook removed  {}'.format(path))
    return 0


def cmd_rebuild(args):
    n = sync.rebuild(config.load())
    print('rebuilt from the archive: {} sessions (old database kept as acsle.db.bak)'.format(n))
    return 0


# ---- sync -------------------------------------------------------------------

def cmd_sync(args):
    if args.loop:
        return sync.run_loop()
    if args.ensure_loop:
        sync.ensure_loop()
        return 0
    if args.delay:
        time.sleep(args.delay)
    conf = config.load()
    known = config.load_nodes()
    targets = args.host or known
    if not targets:
        print('No nodes to sync. ssh to a node from this XDC, or run `acsle nodes add n0 n1 ...`.')
        return 0
    reason = args.reason or ('final' if args.final else 'manual')
    # Leaving a host that isn't a known node: it may not be a node at all, so stay quiet
    unknown_exit = reason == 'exit' and any(t not in known for t in targets)
    wait = None if args.final else 300
    try:
        results = sync.sync_nodes(conf, targets, reason, wait, record_failures=not unknown_exit)
    except sync.Busy:
        sys.exit('acsle: another sync is still running; try again shortly')
    except sync.SetupError as e:
        if args.quiet:
            return 1
        sys.exit('acsle: {}'.format(e))
    added = [r['target'] for r in results if r['ok'] and r['target'] not in known]
    if added:
        config.save_nodes(known + added)
    failed = [r for r in results if not r['ok']]
    if not args.quiet:
        for r in results:
            if r['ok']:
                print('{:<20} {} files, {} bytes, {} sessions updated'.format(
                    r['target'], r['files'], r['bytes'], r['sessions']))
            else:
                print('{:<20} FAILED: {}'.format(r['target'], r['error']))
        for t in added:
            print('{} added to the nodes list'.format(t))
        if args.final and failed:
            print('\nSome nodes did not sync. Their logs are lost when the materialization goes '
                  'away; fix and rerun `acsle sync --final` before dematerializing. Nodes that '
                  'no longer exist can be dropped with `acsle nodes remove NAME`.')
    return 1 if failed and not unknown_exit else 0


def cmd_nodes(args):
    nodes = config.load_nodes()
    if args.action == 'add':
        config.save_nodes(nodes + args.names)
    elif args.action == 'remove':
        config.save_nodes([n for n in nodes if n not in args.names])
    elif args.action == 'clear':
        config.save_nodes([])
    for n in config.load_nodes():
        print(n)
    return 0


def cmd_status(args):
    conf = config.load()
    print('data directory   {}'.format(conf.data_dir or '(not set: run `acsle xdc init`)'))
    if conf.data_dir:
        try:
            with open(conf.writer_path) as f:
                owner = f.readline().strip()
        except FileNotFoundError:
            owner = '(none)'
        mine = owner == sync.writer_identity()
        print('writer           {}{}'.format(owner, ' (this XDC)' if mine else ' (NOT this XDC: read only here)'))
    running = sync.is_held('loop')
    print('background sync  {}'.format('running, every {}s'.format(conf.interval) if running else
                                       'not running (start with `acsle sync --ensure-loop`)'))
    status = sync.load_status().get('nodes', {})
    nodes = config.load_nodes()
    if nodes:
        print()
        table = []
        for n in nodes:
            s = status.get(n, {})
            table.append([n, ago(s.get('last_ok')), s.get('reason') or '-',
                          ('error: ' + s['error']) if s.get('error') else 'ok' if s else '-'])
        print_table(['NODE', 'LAST SYNC', 'BY', 'RESULT'], table)
    if conf.data_dir and os.path.exists(conf.db_path):
        conn = db.open_ro(conf.db_path)
        n_s = conn.execute('SELECT count(*) FROM sessions').fetchone()[0]
        n_c = conn.execute('SELECT count(*) FROM commands').fetchone()[0]
        print('\ndatabase         {} sessions, {} commands, {:.1f} MB'.format(
            n_s, n_c, os.path.getsize(conf.db_path) / 1e6))
    return 0


# ---- reading the database ---------------------------------------------------

def open_db():
    conf = config.load()
    if not conf.data_dir:
        sys.exit('acsle: no data directory set; run `acsle xdc init --project <project>`')
    try:
        return db.open_ro(conf.db_path)
    except FileNotFoundError:
        sys.exit('acsle: {} does not exist yet; run `acsle sync`'.format(conf.db_path))


def session_filters(args):
    where, params = [], []
    if getattr(args, 'user', None):
        where.append('s.user = ?')
        params.append(args.user)
    if getattr(args, 'node', None):
        where.append('s.node = ?')
        params.append(args.node)
    if getattr(args, 'realization', None):
        where.append('s.realization = ?')
        params.append(args.realization)
    if getattr(args, 'since', None):
        where.append('s.start_ts >= ?')
        params.append(int(datetime.datetime.strptime(args.since, '%Y-%m-%d').timestamp()))
    return where, params


def cmd_sessions(args):
    conn = open_db()
    where, params = session_filters(args)
    sql = 'SELECT * FROM sessions s' + (' WHERE ' + ' AND '.join(where) if where else '') + \
          ' ORDER BY s.start_ts'
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        print('No sessions found.')
        return 0
    print_table(['ID', 'USER', 'NODE', 'N', 'REALIZATION', 'START', 'LAST ACTIVITY', 'CMDS', 'STATUS'],
                [[r['uuid'][:8], r['user'], r['node'], r['number'], r['realization'],
                  fmt_time(r['start_ts']), fmt_time(r['last_ts']), r['n_commands'],
                  'closed' if r['closed'] else 'open'] for r in rows])
    return 0


def short_path(home, path):
    if home and path and (path == home or path.startswith(home + '/')):
        return '~' + path[len(home):]
    return path


def cmd_show(args):
    conn = open_db()
    rows = conn.execute('SELECT * FROM sessions WHERE uuid LIKE ?',
                        (args.id.lower() + '%',)).fetchall()
    if not rows:
        sys.exit('acsle: no session with ID {} (see `acsle sessions`)'.format(args.id))
    if len(rows) > 1:
        sys.exit('acsle: ID {} matches {} sessions; give more characters'.format(args.id, len(rows)))
    s = rows[0]
    print('Session {}: {}@{} #{} in {}, started {} ({})'.format(
        s['uuid'], s['user'], s['node'], s['number'], s['realization'],
        fmt_time(s['start_ts']), 'closed' if s['closed'] else 'open'))
    for c in conn.execute('SELECT * FROM commands WHERE session_uuid = ? ORDER BY seq', (s['uuid'],)):
        print('{:>4}  {}  {}$ {}'.format(c['seq'], fmt_time(c['ts'], with_date=False),
                                         short_path(s['home'], c['cwd']), c['command']))
        out = (c['output'] or '').splitlines()
        if args.full:
            for line in out:
                print('      ' + line)
        elif out:
            more = '  (+{} lines)'.format(len(out) - 1) if len(out) > 1 else ''
            print('      ' + out[0][:100] + more)
    return 0


def cmd_grep(args):
    conn = open_db()
    where, params = session_filters(args)
    pattern = ('(?i)' if args.ignore_case else '') + args.pattern
    match = 'regexp(?, c.command)' + (' OR regexp(?, c.output)' if args.output else '')
    params = [pattern] * (2 if args.output else 1) + params
    sql = ('SELECT s.uuid, s.user, s.node, s.home, c.ts, c.cwd, c.command FROM commands c '
           'JOIN sessions s ON s.uuid = c.session_uuid WHERE (' + match + ')' +
           ''.join(' AND ' + w for w in where) + ' ORDER BY c.ts')
    found = False
    for r in conn.execute(sql, params):
        found = True
        print('{} {}@{}  {}  {}$ {}'.format(r['uuid'][:8], r['user'], r['node'], fmt_time(r['ts']),
                                           short_path(r['home'], r['cwd']), r['command']))
    return 0 if found else 1


# ---- main -------------------------------------------------------------------

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    if argv and argv[0] == 'ssh':
        # Everything after `ssh` belongs to ssh, options included
        return triggers.ssh_main(argv[1:])

    parser = argparse.ArgumentParser(prog='acsle', description='ACSLE on the XDC: collect and read '
                                     'session logs from experiment nodes.')
    parser.add_argument('-V', '--version', action='version', version='acsle ' + __version__)
    sub = parser.add_subparsers(dest='command', metavar='COMMAND')
    sub.required = True

    p = sub.add_parser('xdc', help='set up this XDC')
    xsub = p.add_subparsers(dest='xdc_command', metavar='ACTION')
    xsub.required = True
    q = xsub.add_parser('init', help='create the data directory and database, add the sync hooks')
    q.add_argument('--project', help='SPHERE project; data goes in /project/<project>/acsle')
    q.add_argument('--data-dir', help='use this data directory instead')
    q.add_argument('--realization', help='rid.eid.pid, if node names do not include it')
    q.add_argument('--take-over', action='store_true', help='make this XDC user the database writer')
    q.add_argument('--no-hooks', action='store_true', help='do not touch ~/.bashrc or the Jupyter config')
    q.set_defaults(func=cmd_init)
    q = xsub.add_parser('unhook', help='remove the ssh wrapper and the Jupyter startup hook')
    q.set_defaults(func=cmd_unhook)
    q = xsub.add_parser('rebuild', help='recreate acsle.db from the archive')
    q.set_defaults(func=cmd_rebuild)

    sub.add_parser('ssh', help='ssh to a node, then sync it when you leave (takes ssh arguments)')

    p = sub.add_parser('sync', help='copy new logs from the nodes into the database')
    p.add_argument('--host', action='append', metavar='NODE', help='only this node (repeatable)')
    p.add_argument('--final', action='store_true',
                   help='wait for any running sync and report every failure; run before dematerializing')
    p.add_argument('--loop', action='store_true', help='keep syncing every SYNC_INTERVAL seconds')
    p.add_argument('--ensure-loop', action='store_true', help='start the background sync unless it is running')
    p.add_argument('--reason', choices=['exit', 'timer', 'manual', 'final'], help=argparse.SUPPRESS)
    p.add_argument('--delay', type=float, default=0, help=argparse.SUPPRESS)
    p.add_argument('-q', '--quiet', action='store_true')
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser('status', help='last sync per node, background sync, database size')
    p.set_defaults(func=cmd_status)

    p = sub.add_parser('nodes', help='list, add or remove the nodes that get synced')
    p.add_argument('action', nargs='?', choices=['add', 'remove', 'clear'])
    p.add_argument('names', nargs='*')
    p.set_defaults(func=cmd_nodes)

    def add_filters(p):
        p.add_argument('-u', '--user', help='only this user')
        p.add_argument('--node', help='only this node, e.g. n0')
        p.add_argument('--realization', help='only this rid.eid.pid')

    p = sub.add_parser('sessions', aliases=['ls'], help='list sessions in the database')
    add_filters(p)
    p.add_argument('--since', metavar='YYYY-MM-DD')
    p.set_defaults(func=cmd_sessions)

    p = sub.add_parser('show', help='commands and output of one session')
    p.add_argument('id', help='session ID or its first characters (see `acsle sessions`)')
    p.add_argument('-f', '--full', action='store_true', help='print the full output of every command')
    p.set_defaults(func=cmd_show)

    p = sub.add_parser('grep', help='search commands across sessions')
    p.add_argument('pattern', help='regular expression')
    add_filters(p)
    p.add_argument('-i', '--ignore-case', action='store_true')
    p.add_argument('-o', '--output', action='store_true', help='also search command output')
    p.set_defaults(func=cmd_grep)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except sync.SetupError as e:
        sys.exit('acsle: {}'.format(e))
    except PermissionError as e:
        sys.exit('acsle: {}: permission denied'.format(e.filename))


if __name__ == '__main__':
    sys.exit(main())
