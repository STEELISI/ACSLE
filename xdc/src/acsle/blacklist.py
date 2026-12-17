"""Command blacklist, as on the nodes (ttylog_src/blacklist.conf has the syntax).

Each node's patterns come with every sync (`acsle-export list`) and are saved
as blacklist.conf in that node's archive directory. An optional blacklist.conf
in the data directory adds patterns for every node. Matching commands are left
out of acsle.db. The raw traces in the archive still contain them, as they do
on the node.
"""

import fnmatch
import hashlib
import os
import re

FILE_NAME = 'blacklist.conf'

# Keep blacklist_matcher() in sync with ttylog_src/analyze_continuous.py and ttylog_src/acsle
BLACKLIST_TOKEN_RE = re.compile(r"[^\s|;&()`<>]+")


def blacklist_matcher(pattern):
    """Return a function telling whether a command line matches one blacklist pattern.

    re:REGEX searches the whole command. Anything else is a run of words that
    must appear, in order, as whole words of the command; shell wildcards work
    within a word, and a word without a / also matches a path ending in it.
    """
    if pattern.startswith('re:'):
        rx = re.compile(pattern[3:])
        return lambda cmd: rx.search(cmd) is not None
    want = pattern.split()
    if not want:
        raise ValueError('empty pattern')

    def word_ok(p, tok):
        return fnmatch.fnmatchcase(tok, p) or ('/' not in p and fnmatch.fnmatchcase(tok.rsplit('/', 1)[-1], p))

    def match(cmd):
        toks = [t.strip('\'"') for t in BLACKLIST_TOKEN_RE.findall(cmd)]
        n = len(want)
        return any(all(word_ok(p, t) for p, t in zip(want, toks[i:i + n]))
                   for i in range(len(toks) - n + 1))
    return match


def read_patterns(path):
    try:
        with open(path, errors='replace') as f:
            lines = [line.strip() for line in f]
    except OSError:
        return []
    return [line for line in lines if line and not line.startswith('#')]


def save_patterns(path, patterns):
    """Write a node's patterns next to its archive. True if they changed."""
    text = ''.join(p + '\n' for p in patterns)
    try:
        with open(path) as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    with open(path + '.tmp', 'w') as f:
        f.write(text)
    os.replace(path + '.tmp', path)
    return True


class Blacklist:
    def __init__(self, patterns):
        self.patterns = list(patterns)
        self.matchers = []
        for p in self.patterns:
            try:
                self.matchers.append(blacklist_matcher(p))
            except (re.error, ValueError):
                pass   # a bad pattern is skipped, as on the node

    def __call__(self, cmd):
        return any(m(cmd or '') for m in self.matchers)

    @property
    def signature(self):
        return hashlib.sha1('\n'.join(self.patterns).encode()).hexdigest()


def for_node_dir(data_dir, node_dir):
    """The node's own patterns plus the data directory's"""
    return Blacklist(read_patterns(os.path.join(node_dir, FILE_NAME)) +
                     read_patterns(os.path.join(data_dir, FILE_NAME)))
