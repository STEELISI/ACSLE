"""End-to-end tests: fake nodes on disk, a fake ssh that runs the real acsle-export.

Run from xdc/:  python3 -m unittest discover -s tests
"""

import csv
import io
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TTYLOG_SRC = os.path.join(REPO, 'ttylog_src')

TMP = tempfile.mkdtemp(prefix='acsle-test-')
os.environ['ACSLE_CONFIG_DIR'] = os.path.join(TMP, 'config')
os.environ['ACSLE_STATE_DIR'] = os.path.join(TMP, 'state')
os.environ['ACSLE_LOCK_DIR'] = os.path.join(TMP, 'locks')
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from acsle import config, db, sync, transport, triggers  # noqa: E402

FAKE_SSH = r'''#!/bin/sh
# Skips ssh options, takes the host, runs the remote command against $FAKE_NODES/<host>
while [ $# -gt 0 ]; do
    case $1 in -o) shift 2 ;; -*) shift ;; *) break ;; esac
done
host=$1; shift
case $host in *notanode*) echo "Hi! You've authenticated, but there is no shell access." >&2; exit 1 ;; esac
[ -d "$FAKE_NODES/$host" ] || { echo "ssh: Could not resolve hostname $host" >&2; exit 255; }
ACSLE_CONF="$FAKE_NODES/$host/acsle.conf" exec sh -c "$*"
'''

NODE = 'n0.infra.r1.e1.p1'


def trace_text(number, user='alice', session_uuid=None, node_id=None, cmds=(), closed=True):
    lines = ['starting session w tty_sid:{}'.format(number), 'User prompt is {}@n0'.format(user)]
    if session_uuid:
        lines += ['Session UUID is ' + session_uuid, 'Node ID is ' + node_id,
                  'Boot ID is ' + str(uuid.uuid4())]
    lines.append('Home directory is /home/' + user)
    for i, c in enumerate(cmds):
        lines.append('{}@n0:~$ {};{}'.format(user, c, 1700000000 + i))
    if closed:
        lines.append('END tty_sid:{}'.format(number))
    return '\n'.join(lines) + '\n'


def csv_row(i, cmd, output, user='alice'):
    """One row the way analyze_continuous.py writes it"""
    buf = io.StringIO()
    csv.writer(buf, delimiter=',', quotechar='%', quoting=csv.QUOTE_MINIMAL).writerow(
        [i, 'n0', 1700000000 + i, '/home/' + user, cmd, '\n' + output, user + '@n0'])
    return buf.getvalue()


class Node:
    def __init__(self, root, name):
        self.dir = os.path.join(root, name)
        self.trace_dir = os.path.join(self.dir, 'ttylog')
        self.csv_dir = os.path.join(self.dir, 'analyze_cont')
        self.reimage()

    def reimage(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        os.makedirs(self.trace_dir)
        os.makedirs(self.csv_dir)
        self.blacklist = os.path.join(self.dir, 'blacklist.conf')
        with open(os.path.join(self.dir, 'acsle.conf'), 'w') as f:
            f.write('TRACE_DIR={}\nCSV_DIR={}\nBLACKLIST_FILE={}\n'.format(
                self.trace_dir, self.csv_dir, self.blacklist))
        self.node_id = str(uuid.uuid4())
        with open(os.path.join(self.trace_dir, 'node-id'), 'w') as f:
            f.write(self.node_id + '\n')

    def write(self, name, text, mode='w'):
        d = self.trace_dir if name.endswith('.trace') else self.csv_dir
        with open(os.path.join(d, name), mode) as f:
            f.write(text)


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(dir=TMP)
        self.nodes_root = os.path.join(self.root, 'nodes')
        os.environ['FAKE_NODES'] = self.nodes_root
        os.environ['PATH'] = TTYLOG_SRC + os.pathsep + os.environ['PATH']
        ssh = os.path.join(self.root, 'fake-ssh')
        with open(ssh, 'w') as f:
            f.write(FAKE_SSH)
        os.chmod(ssh, 0o755)
        self.conf = config.Config(config.DEFAULTS)
        self.conf['DATA_DIR'] = os.path.join(self.root, 'data')
        self.conf['SSH_COMMAND'] = ssh
        os.makedirs(self.conf.archive_dir)
        with open(self.conf.writer_path, 'w') as f:
            f.write(sync.writer_identity() + '\n')
        self.node = Node(self.nodes_root, NODE)

    def sync(self, targets=(NODE,), **kw):
        return sync.sync_nodes(self.conf, list(targets), 'manual', wait=5, **kw)

    def q(self, sql, *params):
        conn = sqlite3.connect(self.conf.db_path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def test_first_sync_loads_sessions_and_commands(self):
        sid = str(uuid.uuid4())
        self.node.write('ttylog.n0.alice.0.trace', trace_text(0, session_uuid=sid,
                        node_id=self.node.node_id, cmds=['ls', 'pwd']))
        self.node.write('analyze.alice.0.csv', 'id,node,timestamp,cwd,command,output,prompt\n' +
                        csv_row(0, 'ls', 'a\nb') + csv_row(1, 'pwd', '/home/alice'))
        [r] = self.sync()
        self.assertTrue(r['ok'], r['error'])
        self.assertEqual(r['sessions'], 1)
        [s] = self.q('SELECT uuid, realization, node, user, number, closed, n_commands, legacy_id, '
                     'node_id, start_ts FROM sessions')
        self.assertEqual(s, (sid, 'r1.e1.p1', 'n0', 'alice', 0, 1, 2, 0, self.node.node_id,
                             1700000000))
        cmds = self.q('SELECT seq, command, output FROM commands ORDER BY seq')
        self.assertEqual(cmds, [(1, 'ls', 'a\nb'), (2, 'pwd', '/home/alice')])
        # archive layout: archive/<realization>/<node>/<node-id>/...
        self.assertTrue(os.path.exists(os.path.join(
            self.conf.archive_dir, 'r1.e1.p1', 'n0', self.node.node_id, 'ttylog',
            'ttylog.n0.alice.0.trace')))

    def test_growing_session_copies_only_new_bytes(self):
        sid = str(uuid.uuid4())
        self.node.write('ttylog.n0.alice.0.trace', trace_text(0, session_uuid=sid,
                        node_id=self.node.node_id, cmds=['ls'], closed=False))
        self.node.write('analyze.alice.0.csv', csv_row(0, 'ls', 'x'))
        self.sync()
        self.assertEqual(self.q('SELECT closed, n_commands FROM sessions'), [(0, 1)])
        more_trace = 'alice@n0:~$ whoami;1700000009\nEND tty_sid:0\n'
        more_csv = csv_row(1, 'whoami', 'alice')
        self.node.write('ttylog.n0.alice.0.trace', more_trace, 'a')
        self.node.write('analyze.alice.0.csv', more_csv, 'a')
        [r] = self.sync()
        self.assertEqual(r['bytes'], len(more_trace) + len(more_csv))
        self.assertEqual(self.q('SELECT closed, n_commands FROM sessions'), [(1, 2)])
        [r] = self.sync()
        self.assertEqual((r['files'], r['sessions']), (0, 0))

    def test_half_written_row_is_left_out_until_complete(self):
        sid = str(uuid.uuid4())
        self.node.write('ttylog.n0.alice.0.trace', trace_text(0, session_uuid=sid,
                        node_id=self.node.node_id, cmds=['ls'], closed=False))
        full = csv_row(0, 'ls', 'x') + csv_row(1, 'cat f', 'line1\nline2')
        cut = full.index('line2')   # inside the quoted, multi-line output
        self.node.write('analyze.alice.0.csv', full[:cut])
        self.sync()
        self.assertEqual(self.q('SELECT command FROM commands'), [('ls',)])
        self.node.write('analyze.alice.0.csv', full[cut:-4], 'a')   # ends mid-row, outside quotes
        self.sync()
        self.assertEqual(self.q('SELECT command FROM commands'), [('ls',)])
        self.node.write('analyze.alice.0.csv', full[-4:], 'a')
        self.sync()
        self.assertEqual(self.q('SELECT command, output FROM commands ORDER BY seq'),
                         [('ls', 'x'), ('cat f', 'line1\nline2')])

    def test_reimage_keeps_both_sessions_numbered_zero(self):
        a, b = str(uuid.uuid4()), str(uuid.uuid4())
        self.node.write('ttylog.n0.alice.0.trace', trace_text(0, session_uuid=a,
                        node_id=self.node.node_id, cmds=['ls']))
        self.sync()
        old_id = self.node.node_id
        self.node.reimage()
        self.node.write('ttylog.n0.alice.0.trace', trace_text(0, session_uuid=b,
                        node_id=self.node.node_id, cmds=['pwd']))
        self.sync()
        rows = self.q('SELECT uuid, number, node_id FROM sessions ORDER BY node_id = ?', old_id)
        self.assertEqual(sorted(rows), sorted([(b, 0, self.node.node_id), (a, 0, old_id)]))
        node_dirs = os.listdir(os.path.join(self.conf.archive_dir, 'r1.e1.p1', 'n0'))
        self.assertEqual(sorted(node_dirs), sorted([old_id, self.node.node_id]))

    def test_legacy_trace_without_uuid_gets_a_stable_id(self):
        self.node.write('ttylog.n0.bob.3.trace', trace_text(3, user='bob', cmds=['id']))
        self.sync()
        [(uid, legacy)] = self.q('SELECT uuid, legacy_id FROM sessions')
        self.assertEqual(legacy, 1)
        self.node.write('ttylog.n0.bob.3.trace', 'more\n', 'a')
        self.sync()
        self.assertEqual(self.q('SELECT uuid FROM sessions'), [(uid,)])

    def test_host_that_is_not_a_node_leaves_no_trace_when_asked(self):
        os.makedirs(os.path.join(self.nodes_root, 'github.notanode'))
        [r] = self.sync(['github.notanode'], record_failures=False)
        self.assertFalse(r['ok'])
        self.assertEqual(self.q('SELECT count(*) FROM syncs'), [(0,)])
        [r] = self.sync(['nosuchhost'])
        self.assertIn('Could not resolve', r['error'])
        self.assertEqual(self.q('SELECT count(*) FROM syncs WHERE ok = 0'), [(1,)])

    def test_node_without_acsle_export_is_reported(self):
        conf = config.Config(self.conf)
        conf['SSH_COMMAND'] = self.conf['SSH_COMMAND']
        os.environ['PATH'] = os.pathsep.join(p for p in os.environ['PATH'].split(os.pathsep)
                                             if p != TTYLOG_SRC)
        with self.assertRaises(transport.NotACSLENode):
            transport.list_remote(conf, NODE)

    def test_other_writer_is_refused(self):
        with open(self.conf.writer_path, 'w') as f:
            f.write('other-xdc someone\n')
        with self.assertRaises(sync.SetupError):
            self.sync()

    def test_rebuild_matches_incremental(self):
        for n in range(3):
            self.node.write('ttylog.n0.alice.{}.trace'.format(n), trace_text(
                n, session_uuid=str(uuid.uuid4()), node_id=self.node.node_id, cmds=['ls']))
            self.node.write('analyze.alice.{}.csv'.format(n), csv_row(0, 'ls', 'x'))
        self.sync()
        before = self.q('SELECT uuid, n_commands FROM sessions ORDER BY uuid')
        self.assertEqual(sync.rebuild(self.conf), 3)
        self.assertEqual(self.q('SELECT uuid, n_commands FROM sessions ORDER BY uuid'), before)

    def test_search_finds_commands(self):
        self.node.write('ttylog.n0.alice.0.trace', trace_text(
            0, session_uuid=str(uuid.uuid4()), node_id=self.node.node_id, cmds=['nmap -sV x']))
        self.node.write('analyze.alice.0.csv', csv_row(0, 'nmap -sV 10.0.0.1', 'open ports'))
        self.sync()
        conn = db.open_ro(self.conf.db_path)
        self.assertTrue(db.has_fts(conn))
        hits = conn.execute("SELECT c.command FROM commands_fts f JOIN commands c ON c.id = f.rowid "
                            "WHERE commands_fts MATCH 'nmap'").fetchall()
        self.assertEqual([h[0] for h in hits], ['nmap -sV 10.0.0.1'])
        hits = conn.execute("SELECT command FROM commands WHERE regexp('-s[A-Z]', command)").fetchall()
        self.assertEqual(len(hits), 1)


    def test_blacklisted_commands_stay_out_of_the_database(self):
        sid = str(uuid.uuid4())
        self.node.write('ttylog.n0.alice.0.trace', trace_text(0, session_uuid=sid,
                        node_id=self.node.node_id, cmds=['ls', 'proptool -x', 'git push']))
        self.node.write('analyze.alice.0.csv', csv_row(0, 'ls', 'a') +
                        csv_row(1, 'sudo /opt/bin/proptool -x', 'secret') + csv_row(2, 'git push', 'ok'))
        with open(self.node.blacklist, 'w') as f:
            f.write('# comment\n\n  proptool  \n')
        self.sync()
        cmds = lambda: [c for (c,) in self.q('SELECT command FROM commands ORDER BY seq')]
        self.assertEqual(cmds(), ['ls', 'git push'])
        self.assertEqual(self.q('SELECT n_commands FROM sessions'), [(2,)])
        # A new pattern on the node re-filters sessions that were loaded before
        with open(self.node.blacklist, 'a') as f:
            f.write('git push\n')
        self.sync()
        self.assertEqual(cmds(), ['ls'])
        # Removing every pattern brings the rows back
        os.remove(self.node.blacklist)
        self.sync()
        self.assertEqual(cmds(), ['ls', 'sudo /opt/bin/proptool -x', 'git push'])
        # The data directory's blacklist applies to every node
        with open(os.path.join(self.conf.data_dir, 'blacklist.conf'), 'w') as f:
            f.write('re:^ls$\n')
        self.sync()
        self.assertEqual(cmds(), ['sudo /opt/bin/proptool -x', 'git push'])


class ExportTest(unittest.TestCase):
    def test_rejects_names_outside_the_log_dirs(self):
        node = Node(tempfile.mkdtemp(dir=TMP), 'n1')
        node.write('ttylog.n1.a.0.trace', 'hello\n')
        env = dict(os.environ, ACSLE_CONF=os.path.join(node.dir, 'acsle.conf'))
        out = subprocess.run(
            ['sh', os.path.join(TTYLOG_SRC, 'acsle-export'), 'fetch'],
            input=b'trace ../acsle.conf 0 100\ntrace ttylog.n1.a.0.trace 1 3\ncsv node-id 0 5\n',
            capture_output=True, env=env)
        self.assertEqual(out.stdout, b'0\n3\nell0\n')

    def test_list_reports_node_id_and_sizes(self):
        node = Node(tempfile.mkdtemp(dir=TMP), 'n1')
        node.write('ttylog.n1.a.0.trace', 'hello\n')
        env = dict(os.environ, ACSLE_CONF=os.path.join(node.dir, 'acsle.conf'))
        out = subprocess.run(['sh', os.path.join(TTYLOG_SRC, 'acsle-export'), 'list'],
                             capture_output=True, env=env).stdout.decode()
        self.assertEqual(out, 'node\t{}\ntrace\t6\tttylog.n1.a.0.trace\n'.format(node.node_id))
        with open(node.blacklist, 'w') as f:
            f.write('# hidden\n  proptool \n\nre:token=\\S+\tx\n')
        out = subprocess.run(['sh', os.path.join(TTYLOG_SRC, 'acsle-export'), 'list'],
                             capture_output=True, env=env).stdout.decode()
        self.assertTrue(out.endswith('pattern\tproptool\npattern\tre:token=\\S+\tx\n'), out)


class TriggerTest(unittest.TestCase):
    def test_ssh_destination(self):
        cases = {
            ('n0',): 'n0',
            ('-p', '22', 'alice@n0', 'ls'): 'alice@n0',
            ('-tt', 'n0'): 'n0',
            ('-L8080:localhost:80', 'n0'): 'n0',
            ('-vL', '8080:x:80', 'n1'): 'n1',
            ('-o', 'StrictHostKeyChecking=no', 'n2'): 'n2',
            ('--', 'n3'): 'n3',
            ('-V',): None,
        }
        for args, want in cases.items():
            self.assertEqual(triggers.ssh_destination(list(args)), want, args)

    def test_hooks_install_once_and_uninstall_cleanly(self):
        home = tempfile.mkdtemp(dir=TMP)
        old = dict(os.environ)
        os.environ['HOME'] = home
        os.environ['JUPYTER_CONFIG_DIR'] = os.path.join(home, '.jupyter')
        try:
            with open(os.path.join(home, '.bashrc'), 'w') as f:
                f.write('alias ll="ls -l"\n')
            self.assertEqual(len(triggers.install('/opt/acsle bin/acsle')), 2)
            self.assertEqual(triggers.install('/opt/acsle bin/acsle'), [])
            with open(os.path.join(home, '.bashrc')) as f:
                text = f.read()
            self.assertEqual(text.count(triggers.BEGIN), 1)
            self.assertIn("ssh() { '/opt/acsle bin/acsle' ssh \"$@\"; }", text)
            if shutil.which('bash'):
                r = subprocess.run(['bash', '-n', os.path.join(home, '.bashrc')])
                self.assertEqual(r.returncode, 0)
            compile(open(triggers.jupyter_config_path()).read(), 'jupyter', 'exec')
            self.assertEqual(len(triggers.uninstall()), 2)
            with open(os.path.join(home, '.bashrc')) as f:
                self.assertEqual(f.read(), 'alias ll="ls -l"\n')
        finally:
            os.environ.clear()
            os.environ.update(old)


class NodeLabelTest(unittest.TestCase):
    def test_realization_is_rid_eid_pid_without_dns_suffix(self):
        conf = config.Config(config.DEFAULTS)
        for target, want in [('a.infra.testtui.testtui.discernubuntu.test', ('a', 'testtui.testtui.discernubuntu')),
                             ('alice@n0.infra.r.e.p', ('n0', 'r.e.p')),
                             ('ssh://n1.infra.r.e.p.test:22', ('n1', 'r.e.p'))]:
            self.assertEqual(transport.node_label(target, conf), want)
        conf['REALIZATION'] = 'x.y.z'
        self.assertEqual(transport.node_label('n0.infra.r.e.p.test', conf), ('n0', 'x.y.z'))


class LockTest(unittest.TestCase):
    def test_second_holder_is_refused(self):
        with sync.lock('t', 0):
            self.assertTrue(sync.is_held('t'))
            with self.assertRaises(sync.Busy):
                with sync.lock('t', 0):
                    pass
        self.assertFalse(sync.is_held('t'))


if __name__ == '__main__':
    unittest.main()
