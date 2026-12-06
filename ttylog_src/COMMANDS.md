# `acsle` command reference

`acsle` is a read-only tool for browsing the SSH sessions that ttylog records.
It never changes or deletes logs. The only file it writes is the command
blacklist, and only when you ask it to.

```
acsle sessions    list recorded sessions (alias: acsle ls)
acsle show N      commands and output of session N
acsle trace N     terminal replay of session N
acsle grep PAT    search commands across sessions
acsle export      merge sessions into one CSV / JSON file
acsle tui         interactive browser: pick a time range, scroll its commands
acsle blacklist   commands that are never logged or shown
```

Run `acsle <command> -h` to see the options for any command.

## The basic workflow

Sessions are numbered per user: 0, 1, 2, ... Find the number with `sessions`,
then pass it to `show` or `trace`.

```sh
$ acsle sessions
SESSION  USER          HOST  START                LAST ACTIVITY        CMDS  STATUS
0        rithvikr1218  a     2026-09-14 10:02:11  2026-09-14 10:05:40  8     closed
1        rithvikr1218  a     2026-09-14 11:20:03  2026-09-14 11:31:17  9     closed
2        rithvikr1218  a     2026-09-25 09:12:45  2026-09-25 09:14:02  4     open

$ acsle show 1
Session 1 of rithvikr1218@a, started 2026-09-14 11:20:03 (closed)
   1  11:20:05  ~$ ls /
      bin   dev     etc   lib  ...  (+1 lines)
   2  11:20:09  ~$ echo hello world
      hello world
   3  11:20:12  ~$ cd /tmp
   4  11:20:14  /tmp$ pwd
      /tmp
   ...
```

`STATUS` is `closed` once the session has logged out. `open` means the
session is still running, or it ended without the logger writing its final
line (for example, the machine rebooted).

`CMDS` is `-` when the session has no CSV. You can still read it with `acsle trace N`.

## Who and what you can see

- **Default:** your own sessions only. You never need `-u yourname`.
- **`--all` / `-a`:** every user's sessions, if the log files are readable.
- **`-u USER`:** one specific user.
- **`sudo acsle ...`:** root sees every user by default.
- **`--host HOST`:** only needed when the same session number exists for the
  same user on more than one host. This happens only if logs from several
  machines are collected in one directory. Both the short name (`a`) and the
  full name (`a.infra.exp.proj`) work.

`show` and `trace` tell you when a number is ambiguous and which `--user` or
`--host` to add.

## `acsle sessions`

```sh
acsle sessions                     # your sessions
acsle ls                           # same thing
acsle sessions --since 2026-09-01  # only sessions started on or after this date
sudo acsle sessions                # everyone's sessions
acsle sessions -u alice            # one other user's sessions
```

## `acsle show N`

Shows one line per command: time, working directory, command, and the first
line of its output. A `(+k lines)` note means the output has more lines.

```sh
acsle show 3               # summary
acsle show 3 -f            # full output of every command
acsle show 3 -u alice      # alice's session 3
acsle show 3 | less        # page through a long session
```

Only the first 500 characters of each command's output are stored (a limit
in the analyzer). Use `acsle trace` to see everything.

## `acsle trace N`

Replays everything the user saw in the terminal, in a readable form. It hides
the escape codes and timestamps, and puts `[full-screen program output hidden]`
in place of full-screen programs such as `nano`, `vim` and `less`.

```sh
acsle trace 3              # readable replay
acsle trace 3 | less -R    # page through it
acsle trace 3 --raw        # the trace file exactly as recorded, escape codes included
acsle trace 3 | tail -20   # last part of a session
```

Use `trace` when `show` looks wrong or incomplete: it's the source that `show`
is built from.

## `acsle grep PATTERN`

Searches the commands in every session you can see. `PATTERN` is a Python
regular expression, so quote it. Each match prints as
`user:session  time  cwd$ command`.

```sh
acsle grep nmap                    # every command containing "nmap"
acsle grep -i 'ssh |scp '          # ssh or scp, case-insensitive
acsle grep '^sudo'                 # commands that start with sudo
acsle grep -o 'Permission denied'  # also search command OUTPUT
acsle grep -s 3 rm                 # only in session 3
sudo acsle grep -a 'passwd'        # across all users
```

The exit code is 1 when nothing matches, so it works in scripts:
`acsle grep nmap > /dev/null && echo "nmap was used"`.

## `acsle export`

Merges sessions into one file with a single header row. Unlike the raw
`analyze.*.csv` files, the export uses standard `"` quoting, so it opens
directly in Excel, pandas, etc.

```sh
acsle export > mine.csv                          # all your sessions as CSV
acsle export -o mine.csv                         # same, written with -o
acsle export -s 3 --format json                  # session 3 as a JSON array
sudo acsle export --format jsonl -o all.jsonl    # everyone, one JSON object per line
acsle export -u alice --format csv -o alice.csv  # one user
```

Columns: `user, host, session, id, node, timestamp, time, cwd, command, output, prompt`.
`timestamp` is Unix epoch; `time` is the same value as local date/time.

> Note: `-o` means **output file** for `export`, but **search output too** for
> `grep`.

## `acsle tui`

A full-screen browser that runs in the terminal. Set a From and To date,
then scroll through every command run in that range, across all the
sessions you can see, oldest first. The output of the selected command
shows in the bottom pane.

```sh
acsle tui                                     # everything, cursor on the newest command
acsle tui --from 2026-09-14 --to 2026-09-20   # one week (the To day is included in full)
acsle tui --from '2026-09-14 10:00' --to '2026-09-14 12:30'
acsle tui --from -2d                          # the last two days
sudo acsle tui -a --from today                # every user, today
acsle tui -s 3                                # start on session 3 (change it with s)
```

The dates, the session filter and the text filter all apply together. For
example, From `2026-09-14`, session `3-5` and filter `dig` shows the `dig`
commands from sessions 3 to 5 run on or after September 14. In the session
prompt, Tab lists your sessions with their start time and command count,
and completes the last one you are typing, so `3, ` then Tab offers the next.

| Key | Action |
|---|---|
| `f` / `t` | Edit the From / To date |
| `d` `w` `m` `a` | Today / last 7 days / last 30 days / all time |
| `s` | Show only some sessions: `3`, `3, 5`, `3-7`, `alice:3` (Tab completes; empty = all) |
| `S` | Show only the session of the selected command; press again for all sessions |
| `/` | Filter commands by text (case-insensitive, empty clears it) |
| Up/Down, `j`/`k` | Move one command |
| PgUp/PgDn, Space/`b` | Move one page |
| Home/End, `g`/`G` | First / last command |
| Enter | Full output of the selected command |
| `o` | Show or hide the output pane |
| `x` | Blacklist screen: see, add (`a`) and remove (`d`) blacklisted commands |
| `r` | Reload sessions from disk (for a session that is still running) |
| `?` / `q` | Help / quit |

Dates can be `YYYY-MM-DD`, `YYYY-MM-DD HH:MM[:SS]`, `today`, `yesterday`,
`now`, or an offset such as `-30m`, `-6h`, `-2d`, `-1w`. An empty date
means no limit. As the To value, a plain date includes that whole day and
`HH:MM` includes that whole minute.

You don't have to type a full date. The From/To prompt lists the days that
have recorded commands, with how many each has, and Tab completes them:

| In the From/To prompt | Does |
|---|---|
| Type `2026-09` | Narrows the list to September |
| Tab | Fills in the date if only one matches, or the part all matches share; press again to cycle through them |
| Shift-Tab | Cycles backwards |
| Space after a date, then Tab | Completes the times of commands on that day |
| `t`, `y`, `n` then Tab | `today`, `yesterday`, `now` |
| Typing straight away | Replaces the old value (shown underlined); press an arrow or Backspace first to edit it instead |
| Enter / Esc | Apply / cancel |

The text size comes from your terminal, not from `acsle`: zoom in with
Ctrl+Shift+`=` (most Linux terminals; Ctrl+`-` / Ctrl+`0` to shrink or reset),
Cmd+`=` on macOS, or Ctrl+scroll wheel. Columns shrink to fit; if COMMAND
gets too narrow, Enter shows the full command and output.

`tui` takes the same `-u`, `-a`, `--host` and `-s` filters as the other
commands. It uses Python's built-in `curses` module and needs an
interactive terminal, so it can't be piped.

## `acsle blacklist`

Some commands shouldn't be logged, for example ones that would reveal
proprietary tooling. List them in `/etc/acsle/blacklist.conf` (the
`BLACKLIST_FILE` setting in `acsle.conf`), one pattern per line:

| Pattern | Matches |
|---|---|
| `proptool` | The word `proptool` anywhere in the command: `proptool -x`, `sudo proptool`, `ls \| /opt/bin/proptool` |
| `git push` | The words `git push` next to each other, but not `git pull` |
| `prop*` | Wildcards within one word: `propgen`, `prop-ctl` |
| `/opt/vendor/run` | A word containing `/` must be that exact path |
| `re:token=\S+` | A Python regular expression, searched anywhere in the command |

Words match whole words only, so `proptool` doesn't match `proptool.conf`.
Use `prop*` or `re:` for that.

```sh
acsle blacklist                                # list the patterns
sudo acsle blacklist add proptool 'git push'   # add one or more
sudo acsle blacklist rm 'git push'             # remove
```

You can also edit the file by hand, or press `x` in `sudo acsle tui` to see
the patterns, how many commands each one hides, and add or remove them.
Anyone can view the list; changing it needs root.

What a pattern does:

- **Sessions being recorded:** a matching command and its output are never
  written to the CSV. Changes apply to running sessions straight away.
- **Older sessions:** `show`, `grep`, `export`, `sessions` (the `CMDS` count)
  and `tui` hide matching commands. If you remove a pattern, those commands
  come back, but only if their session was recorded before the pattern was
  added.
- **Traces:** `acsle trace` replaces a matching command and its output with
  `[blacklisted command hidden]`, and hides any other line that matches.
  The `.trace` file itself is a byte-for-byte terminal recording and still
  contains everything, so **`acsle trace --raw` and reading the file
  directly show blacklisted commands.**

## Recipes

```sh
# What did a student do today?
sudo acsle sessions -u alice --since $(date +%F)
sudo acsle show 12 -u alice -f

# Which users ran a given tool?
sudo acsle grep -a 'nmap' | cut -d: -f1 | sort -u

# Count commands per user, in Python
sudo acsle export --format csv -o all.csv
python3 -c "import pandas as pd; print(pd.read_csv('all.csv').groupby('user').size())"

# Watch a live session's CSV fill in
watch -n 2 'acsle show 4 | tail -15'
```

## Common mistakes

| You typed | Problem | Instead |
|---|---|---|
| `acsle show` | The session number is required | `acsle sessions`, then `acsle show N` |
| `acsle show session 0` | `session` in the help text is a placeholder, not a word to type | `acsle show 0` |
| `acsle show -u me --host a 0` | Works, but both flags are the defaults | `acsle show 0` |
| `acsle show --h a 0` | `--h` could mean `--help` or `--host` | `--host a` (or `--ho a`) |
| `acsle grep a|b` | The shell treats `|` as a pipe | Quote it: `acsle grep 'a|b'` |
| `No sessions found.` | You're only seeing your own sessions | `--all`, `-u USER`, or `sudo` |
| `permission denied (try sudo)` | The log file isn't readable by you | `sudo acsle ...` |

## Where the data comes from

| File | Used by |
|---|---|
| `/var/log/ttylog/ttylog.<host>.<user>.<N>.trace` | `sessions`, `trace` |
| `/var/log/analyze_cont/analyze.<user>.<N>.csv` | `show`, `grep`, `export` |

Both directories are set in `/etc/acsle/acsle.conf` (`TRACE_DIR`, `CSV_DIR`),
along with `BLACKLIST_FILE`.
To browse logs copied off a machine, point `acsle` at another config:

```sh
cat > /tmp/copy.conf <<EOF
TRACE_DIR=/path/to/copied/ttylog
CSV_DIR=/path/to/copied/analyze_cont
EOF
ACSLE_CONF=/tmp/copy.conf acsle sessions --all
```
