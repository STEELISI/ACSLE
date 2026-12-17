# acsle on the XDC

Collects the sessions that `acsle-ttylog` records on SPHERE experiment nodes
into one SQLite database on the XDC. Nodes come and go with each
materialization. The XDC's `/project` storage stays, so the logs are kept there.

```
nodes (acsle-ttylog)                    XDC (this package)
/var/log/ttylog/*.trace   ── ssh ──►   /project/<proj>/acsle/archive/<rid.eid.pid>/<node>/<node-id>/
/var/log/analyze_cont/*.csv            /project/<proj>/acsle/acsle.db
                                       ▲ acsle sync: when you leave a node, every 5 min, by hand
```

## Install

There are two parts: `acsle-ttylog` on every node, which records sessions, and
this package on the XDC, which collects them.

### 1. On each node

The nodes need the version of `acsle-ttylog` that includes `acsle-export`. From
the XDC's Jupyter terminal, `ssh n0`, then:

```sh
git clone https://github.com/STEELISI/ACSLE.git     # or: cd ACSLE && git pull
sudo ACSLE/ttylog_src/install.sh --no-sshd          # SPHERE: leave sshd alone
acsle-export version                                # acsle-export 1
exit
```

Rerunning `install.sh` over an older install is safe: logs and
`/etc/acsle/*.conf` are kept, and sessions recorded before the upgrade are
still collected. A reimage wipes the node, so install again after one, or bake
the install into a custom image.

### 2. On the XDC

This needs no sudo. Everything goes in your home directory and `/project`, and
both survive XDC rebuilds.

```sh
pipx install 'git+https://github.com/STEELISI/ACSLE.git#subdirectory=xdc'
pipx ensurepath && exec bash      # only if `acsle` is not found
acsle --version

ls -ld /project/*                 # your SPHERE project(s)
acsle xdc init --project <project>
exec bash                         # load the ssh wrapper that init added
type ssh                          # should say: ssh is a function
```

`--project` takes the SPHERE **project**: the `pid` in `rid.eid.pid`, and the
folder name under `/project`. It does not take the experiment. If you can't
write there, use `--data-dir` with a directory you own.

pipx may print `WARNING: Skipping setuptools as it is not installed`. That comes
from pipx itself and is harmless.

`acsle xdc init`:

- creates `/project/<project>/acsle/` with `archive/`, `acsle.db` and a `WRITER` file
- saves settings in `~/.config/acsle/xdc.conf`
- adds an `ssh` wrapper to `~/.bashrc`, so leaving a node syncs it
- adds a startup hook to `~/.jupyter/jupyter_server_config.py` that starts the background sync
- starts the background sync now

Run it again at any time: it only fixes what is missing. To update the package,
rerun the `pipx install` line with `--force`, then
`pkill -f 'acsle sync --loop'; acsle sync --ensure-loop`.

### 3. Check it

```sh
ssh n0
acsle-record           # with --no-sshd installs, only this shell is recorded
ls; whoami
exit                   # leaves acsle-record
exit                   # leaves n0: the XDC syncs it a couple of seconds later

acsle status           # n0   1s ago   exit   ok
acsle sessions         # REALIZATION should be rid.eid.pid, not "unknown"
```

The first sync of a node adds it to the nodes list, so the background sync
visits it from then on. A node that was never synced through the wrapper can
be added with `acsle sync --host n0`.

## Use

```sh
ssh n0                 # as usual; when you exit, n0 is synced in the background
acsle sync             # sync every known node now
acsle sync --final     # before `mrg dematerialize` or `mrg relinquish`: waits, reports failures
acsle status           # last sync per node, background sync, database size
acsle nodes            # nodes the background sync visits (add, remove, clear)

acsle sessions         # every session in the database
acsle show 4fa38619    # one session, by its ID or the first characters of it
acsle grep -o nmap     # search commands (and with -o, their output)
```

The database can be opened from a notebook. Always open it read-only, because
`acsle sync` is its only writer:

```python
import sqlite3, pandas as pd
conn = sqlite3.connect('file:/project/<project>/acsle/acsle.db?mode=ro', uri=True)
pd.read_sql('SELECT * FROM sessions', conn)
```

## Browse it in a web browser

[Datasette](https://datasette.io) gives a web view of the database: tables you
can filter and sort, full-text search on `commands`, SQL queries, and CSV or
JSON export. It only reads the database.

**On the XDC:**

```sh
pipx install datasette
datasette /project/<project>/acsle/acsle.db --port 8002
```

Datasette listens only on the XDC's localhost. A shared XDC may already be
using a port; if Datasette says `address already in use`, pick another one.

**On your laptop**, reach it through an SSH tunnel. JupyterHub can't show it,
because the XDC image doesn't include `jupyter-server-proxy`.

1. Install the `mrg` CLI. Take the build for your OS from the
   [releases page](https://gitlab.com/mergetb/portal/cli/-/releases/permalink/latest).
   For Linux x86_64:

   ```sh
   curl -fLO https://gitlab.com/mergetb/portal/cli/-/releases/v1.5.5/downloads/mrg_1.5.5_linux_amd64.tar.gz
   curl -fLO https://gitlab.com/mergetb/portal/cli/-/releases/v1.5.5/downloads/checksums.txt
   grep linux_amd64.tar.gz checksums.txt | sha256sum -c
   tar -xzf mrg_1.5.5_linux_amd64.tar.gz mrg && install -Dm755 mrg ~/.local/bin/mrg
   ```

   `.deb`, `.rpm` and macOS builds are on the same page. On Windows, use WSL.

2. Log in. If you sign in to the portal with institutional SSO (CILogon),
   first set a CLI password: in the portal, open the user menu (top right),
   click **Update Identity Profile**, and set a password. Your web login keeps
   working.

   ```sh
   mrg config set server grpc.sphere-testbed.net
   mrg login <sphere-username>     # also creates ~/.ssh/merge_key
   mrg list xdc                    # name, e.g. csvserver.discernubuntu
   ```

3. Add the jump host and your XDC to `~/.ssh/config`. The XDC's SSH name is
   `<xdc>-<project>` with a dash, not the dot form that `mrg` shows. XDCs can
   only be reached through the jump host, not directly.

   ```
   Host mergejump
     HostName jump.sphere-testbed.net
     Port 2022
     User <sphere-username>
     IdentityFile ~/.ssh/merge_key
     ServerAliveInterval 30

   Host sphere-xdc
     HostName <xdc>-<project>
     ProxyJump mergejump
     User <sphere-username>
     IdentityFile ~/.ssh/merge_key
     ServerAliveInterval 30
   ```

4. Open the tunnel and browse to **http://localhost:8002**:

   ```sh
   ssh -N -L 8002:localhost:8002 sphere-xdc     # stays in the foreground; Ctrl+C closes it
   ssh -f -N -L 8002:localhost:8002 sphere-xdc  # or in the background
   pkill -f 'L 8002:localhost:8002'             # ...and close it later
   ```

   With `-N` the terminal shows no prompt while the tunnel is open. That's
   expected. `ssh sphere-xdc` also gives you a shell on the XDC from your laptop.

## How it works

**When sync runs.** Three things start a sync, and they all take one lock in
`/tmp`, so only one runs at a time:

| Trigger | Syncs | Notes |
|---|---|---|
| Leaving a node (`ssh n0` returns) | that node | Only for logins from this XDC's shell. Hosts that aren't nodes are ignored and leave no record. A node is added to the nodes list the first time it syncs. |
| Every `SYNC_INTERVAL` seconds (300) | every node in the list | Started by the Jupyter hook, and by any new interactive shell if it isn't running. Picks up open sessions and logins made from elsewhere. Log: `~/.local/state/acsle/sync.log`. |
| `acsle sync`, `acsle sync --final` | the list, or `--host` | `--final` waits for a running sync and exits non-zero if any node failed. |

**What is copied.** On the node, `acsle-export` lists the log files and sends
byte ranges of them. Logs only grow, so each sync asks only for bytes past what
the archive already has, and each archive file is an exact copy of the start of
the node's file. With `ForceCommand` installs, `start_ttylog.sh` runs
`acsle-export` without recording it as a session. It can only read the two log
directories.

**Session identity.** Session numbers start again at 0 when a node is
reimaged. So each session has a UUID that `start_ttylog.sh` writes into the trace
header. Each node disk has a `node-id`, and a reimage makes a new one, so
archives from before and after a reimage go in different directories. Traces
recorded before 0.2 have no UUID, so they get a stable ID made from their
realization, node, user, number and first timestamp.

**One writer.** `/project` is network storage, so the database uses a rollback
journal instead of WAL, and only one XDC user writes to it. That user is named
in `WRITER`. On any other XDC or user, `acsle sync` refuses to run, while
reading still works. Use `acsle xdc init --take-over` to move the writer.

**Blacklist.** Commands matching a node's `/etc/acsle/blacklist.conf` are left
out of `acsle.db`, including ones recorded before the pattern was added. The
patterns come with each sync, and a change re-filters that node's sessions.
Put a `blacklist.conf` in the data directory to hide commands from every node.
As on the nodes, the raw traces in `archive/` still contain them.

**The archive is the record.** `acsle.db` is built from `archive/`. After a
schema or parser change, run `acsle xdc rebuild` to recreate it. The old file
is kept as `acsle.db.bak`.

## Settings

`~/.config/acsle/xdc.conf`:

| Key | Default | |
|---|---|---|
| `DATA_DIR` | set by `init` | archive and database |
| `SYNC_INTERVAL` | `300` | seconds between background syncs (at least 30) |
| `SSH_COMMAND` | `ssh` | program used to reach the nodes |
| `SSH_TIMEOUT` | `10` | seconds to wait for a node |
| `REALIZATION` | empty | `rid.eid.pid`; worked out from `n0.infra.<rid>.<eid>.<pid>[.suffix]` names when empty |

## Remove

```sh
acsle xdc unhook        # takes the ssh wrapper and Jupyter hook out
pkill -f 'acsle sync --loop'
pipx uninstall acsle    # the data in /project/<project>/acsle stays
```

## Development

```sh
cd xdc
python3 -m unittest discover -s tests
```

The tests run the real `ttylog_src/acsle-export` through a fake `ssh` against
node directories on disk.
