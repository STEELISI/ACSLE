"""Read the files ttylog writes on a node: the trace header and the per-command CSV.

Formats come from ttylog_src/start_ttylog.sh (trace header) and
ttylog_src/analyze_continuous.py (CSV). Keep them in step with those files.
"""

import csv
import io
import os
import re
import uuid

# Column order written by write_to_csv() in analyze_continuous.py
CSV_FIELDS = ['id', 'node', 'timestamp', 'cwd', 'command', 'output', 'prompt']

TRACE_NAME_RE = re.compile(r'^ttylog\.(?P<host>.+)\.(?P<user>[^.]+)\.(?P<number>\d+)\.trace$')

_UUID = r'([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})'
_HEADER = {
    'number': re.compile(r'^starting session w tty_sid:(\d+)\s*$', re.M),
    'prompt': re.compile(r'^User prompt is (\S+)', re.M),
    'session_uuid': re.compile(r'^Session UUID is ' + _UUID, re.M),
    'node_id': re.compile(r'^Node ID is ' + _UUID, re.M),
    'boot_id': re.compile(r'^Boot ID is ' + _UUID, re.M),
    'home': re.compile(r'^Home directory is (\S+)', re.M),
}
# The header is the first few lines; don't match the same text in later output
HEADER_BYTES = 2048
EPOCH_RE = re.compile(r';(\d{9,10})(?=\r?\n|$)')

# For sessions recorded before nodes wrote a session UUID
LEGACY_NAMESPACE = uuid.UUID('6f1d2a52-58c7-4c3e-9d0a-2f0f4c1b9e11')


def parse_trace_name(name):
    """ttylog.<host>.<user>.<N>.trace -> (host, user, N), or None"""
    m = TRACE_NAME_RE.match(name)
    if not m:
        return None
    return m.group('host'), m.group('user'), int(m.group('number'))


def csv_name(user, number):
    return 'analyze.{}.{}.csv'.format(user, number)


def read_trace_info(path):
    """Header fields, first and last timestamps, and whether the session ended"""
    with open(path, 'r', errors='replace', newline='') as f:
        head = f.read(65536)
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - 4096))
        tail = f.read()
    info = {}
    header = head[:HEADER_BYTES]
    for key, pattern in _HEADER.items():
        m = pattern.search(header)
        info[key] = m.group(1) if m else None
    for key in ('session_uuid', 'node_id', 'boot_id'):
        if info[key]:
            info[key] = info[key].lower()
    if info['number'] is not None:
        info['number'] = int(info['number'])
    m = EPOCH_RE.search(head)
    info['start_ts'] = int(m.group(1)) if m else None
    stamps = EPOCH_RE.findall(tail)
    info['last_ts'] = int(stamps[-1]) if stamps else info['start_ts']
    number = info['number']
    info['closed'] = number is not None and 'END tty_sid:{}'.format(number) in tail
    return info


def legacy_session_uuid(realization, host, node_id, user, number, start_ts):
    """A stable ID for a trace without a "Session UUID" line"""
    key = '|'.join(str(x) for x in (realization, host, node_id or '', user, number, start_ts or ''))
    return str(uuid.uuid5(LEGACY_NAMESPACE, key))


def read_csv_rows(path):
    """Rows of a per-command CSV. A row still being written is left out."""
    with open(path, 'r', newline='', errors='replace') as f:
        data = f.read()
    # A row is still being written if the file stops mid-line, or inside a
    # quoted field. Every '%' toggles quoting (an escaped '%' is doubled, so it
    # toggles twice), and unquoted fields never contain one, so an odd count
    # means the file ends inside quotes.
    partial = bool(data) and (not data.endswith('\n') or data.count('%') % 2 == 1)
    rows = []
    try:
        for rec in csv.reader(io.StringIO(data), delimiter=',', quotechar='%'):
            if rec == CSV_FIELDS:
                continue
            rec = (rec + [''] * len(CSV_FIELDS))[:len(CSV_FIELDS)]
            row = dict(zip(CSV_FIELDS, rec))
            # analyze_continuous.py starts every output with a newline
            if row['output'].startswith('\n'):
                row['output'] = row['output'][1:]
            rows.append(row)
    except csv.Error:
        partial = False   # the reader stopped before returning the broken row
    if partial and rows:
        rows.pop()
    return rows


def to_epoch(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
