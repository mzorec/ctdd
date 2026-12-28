#!/usr/bin/env python3
"""check-breaks.py — break the lines a change wrote, one at a time, and see
whether a test notices.

Usage:
    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-breaks.py" docs/plans/<plan>.md
        run every break that has no current answer
    ... <plan> --only N        run break N again (repeatable)
    ... <plan> --again         run every break again
    ... <plan> --verify        read only: print the verdict from the list, the record and
                               the files as they are; put nothing back, write nothing
    ... <plan> --restore       put back a file an interrupted run left broken, run nothing else
    ... <plan> --restore --force
                               write the journal's original bytes back whatever the file holds
    ... <plan> --minutes N     start no new break after N minutes of this invocation (default 8)

Why this exists: once a change's tests are green they agree with the code as
written, but nothing has shown that they would notice if a line of it were
wrong. In a hand trial on two finished changes whose plans already named
boundary and error-path tests, 37 deliberate one-line breaks were tried and 5
went unnoticed. Each was a real missing test, and one was the failure path of a
flow step the plan itself named. This makes that trial mechanical.

What it does: the agent writes `<name>.breaks.txt` beside the plan, a list of
one-line breaks. The agent decides what to break; this script decides nothing.
For each break with no answer yet it writes the broken text into the working
tree, runs the list's `build:` and `test:` commands, puts the file back byte for
byte, and records whether a test the plan names failed. A break no test
notices is a behaviour nothing protects.

One run at a time: every mode but `--verify` holds the plan's run lock, and an
invocation that finds it held does nothing and says so. The system lets go of
the lock when the process ends, however it ends. `--verify` reads only: it puts
nothing back, writes nothing and creates no file, so a checker may call it at
any moment, while a run is in progress included. It runs no command, so it
needs no shell. A journal it finds is judged as `--restore` would judge it: the
file still broken, changed since, or a journal that cannot be used.

Files beside the plan (`<name>` is the plan path without `.md`):
    <name>.breaks.txt      the list, written by the agent, read here
    <name>.breaks.log      the record, written only here: one JSON object per
                           line, appended; the latest line for a break wins.
                           It also carries the run lock: one byte far past its
                           end, held while a run lasts
    <name>.breaks.journal  exists only while a file is broken: the file's path
                           from the repository root, its original bytes and the
                           hashes of both contents

Exit 0 = every break is answered.
Exit 1 = something is still open; also no list yet, the tests are not green on
         the code as written, a run in progress, or under `--verify` a file
         an interrupted run left broken, or changed since.
Exit 2 = usage, unreadable input, no repository root, a safety stop, or under
         `--verify` a journal that cannot be used.

Honest ceiling: whether a test failed is read from the runner's output with
check-redstate.py's text scan, so the limits written there apply here. A break
a test notices may have failed it for an unrelated reason; reading the failure
is still the agent's job. Only one file is ever broken at a time, and only by
the exact text the list gives. On Windows the timeout stops the process tree
with `taskkill /T`, which cannot reach a process whose parent already exited.

Plain Python 3, stdlib only.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_MINUTES = 8.0
TIMEOUT_FLOOR = 60.0        # seconds; a break's run of a command stops after
TIMEOUT_FACTOR = 3.0        # max(floor, factor * that command's control seconds)
# Hidden, for this script's own tests: a smaller floor, so a timeout can be
# shown in seconds instead of a minute. Not documented for users on purpose.
FLOOR_ENV = "CTDD_BREAKS_TIMEOUT_FLOOR"
CONTROL_TAIL = 40
KEPT_TAIL = 60
BUILD_TAIL_SHOWN = 20
MIN_REASON = 15
# A break number is a count of breaks. One longer than this is a malformed
# heading: newer Pythons refuse to read an int of some thousands of digits,
# and where they draw that line can be set, so the length is checked first.
MAX_DIGITS = 9
WRITE_TRIES = 10            # a file held by another program, an indexer or a
WRITE_PAUSE = 0.3           # scanner, gets about three seconds to come free
SHORT_HASH = 12

ANSWERED_KINDS = ("noticed", "timed out", "nothing can notice", "known gap")
OPEN_KINDS = ("quiet", "added test not seen failing", "unclear", "does not build",
              "invalid", "not tried", "not run")

NEEDS = {
    "quiet": (
        "No test failed. Where the plan's `Known gaps` already says that this goes "
        "untested, the human approved it: write no test, and add `known gap: <the "
        "words, copied from there>` under the break. Otherwise ask what someone "
        "outside the code would see differ: a "
        "response, a stored row, a message sent, a line a person reads. If "
        "something would differ, a test is missing: write it through "
        "`ctdd-tests`, in a test file the plan already names, add "
        "`test added: <its name>` under the break, and run "
        "`--only <n>`; the test has to fail under the break. If you cannot tell "
        "which behaviour is the right one, that is a finding for the human and "
        "not a test to write: stop and say so (step 8.6). If nothing outside the "
        "code could differ, add `nothing can notice: <why>` under the break."),
    "added test not seen failing": (
        "The break went unnoticed before, and the test named in `test added:` is "
        "not among the tests that failed under it since. Run `--only <n>` once "
        "the test exists; it has to fail under the break."),
    "unclear": (
        "The run failed and no test this plan names is reported failed. Read the "
        "output above. If the break does not build, change it so that it builds. "
        "If a test the plan does not name failed, add `noticed by: <its name>` "
        "under the break and run `--only <n>`. A `build:` line in the list tells "
        "a break that does not build from a test that failed."),
    "does not build": (
        "Change the break so that the code still builds, then run `--only <n>`."),
    "invalid": "Correct the entry; the line above says what is wrong.",
    "not tried": (
        "Run this again: it carries on with the breaks that have no answer."),
    "not run": (
        "Run this without `--verify`: it runs every break that has no answer, "
        "and an entry whose text changed has none."),
}

# How the verdict ends when every open break had an answer once and its line of
# code reads differently now. check-plan.py's `--next` reads the sentence: a
# change already handed over is not opened again by it.
MOVED = "The code changed since each open one was answered."

ALL_QUIET = ("No break was noticed. Check that the `test:` commands run the tests "
             "this plan names: a filter that matches nothing also exits 0.")

INSTRUCTIONS = """\
check-breaks: no list of breaks yet. Write {path}, then run this again.

What this checks. The tests are green, so they agree with the code as you wrote it. They have not shown
that they would notice if a line of it were wrong. Break each line of logic this change wrote, one at a
time, and see whether a test fails. A break no test notices is a behaviour nothing protects.

What to list. One break for each line of logic the change wrote or altered: a condition, a comparison,
a value passed on, a branch taken, a line that writes, sends or records something. For each, pick the
plainest wrong version: negate the condition, remove the line, or put back what the code said before the
change. One break per line is enough. Leave out lines with no logic: declarations, imports, formatting.

The file:

    test: <the command that runs this plan's tests>
    test: <a second command for a slower suite, if there is one>
    build: <optional: the build command; it tells a break that does not build from a test that failed>

    ## 1. <the rule this break violates, in plain words>
    file: <path from the repository root>
    as written:
    ```
    <the exact text now in the file>
    ```
    broken:
    ```
    <what replaces it; leave the block empty to remove the text>
    ```

`as written` must occur exactly once in the file: take in enough of the line to make it so. Each break is
applied to the working tree, the commands run, and the file is put back before the next.

A run starts no new break after 8 minutes (`--minutes N` changes that) and says which are left: give the
call ten minutes, or run it in the background. While it runs a file in the working tree is broken: until it
ends, start nothing else that builds or tests this checkout, and write no file that the `build:` or `test:`
commands read, a new test included."""


class UsageError(Exception):
    pass


class ListError(Exception):
    pass


class ShellError(Exception):
    pass


class Invalid(Exception):
    pass


class SafetyStop(Exception):
    def __init__(self, verdict, lines=()):
        super().__init__(verdict)
        self.verdict = verdict
        self.lines = list(lines)


# ------------------------------------------------------------ the sibling
def _load_redstate():
    """check-redstate.py, loaded by path as check-plan.py loads it: the log
    reading lives there once, and a second copy here would drift from it."""
    path = Path(__file__).resolve().parent / "check-redstate.py"
    spec = importlib.util.spec_from_file_location("check_redstate", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_REDSTATE = []


def redstate():
    if not _REDSTATE:
        _REDSTATE.append(_load_redstate())
    return _REDSTATE[0]


# ------------------------------------------------------------ the root
GIT_SECONDS = 30            # what check-plan.py gives its own calls to git


class NoAnswer(Exception):
    """git did not answer in time, so the checkout that holds the plan is
    not known."""


def _git_toplevel(where):
    try:
        r = subprocess.run(["git", "-C", where, "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", stdin=subprocess.DEVNULL,
                           timeout=GIT_SECONDS)
    except subprocess.TimeoutExpired:
        # Not "in no work tree": falling back to CLAUDE_PROJECT_DIR from here
        # could break files in a checkout the change is not in. Two hooks
        # reach this call through `--verify`, so it may not wait for ever.
        raise NoAnswer() from None
    except (OSError, ValueError):
        return None
    out = r.stdout.strip()
    return out if r.returncode == 0 and out else None


def repo_root(plan_file, env=None):
    """The checkout whose files are broken: the git work tree holding the plan,
    and `CLAUDE_PROJECT_DIR` only when the plan is in no work tree.

    This is the reverse of check-plan.py's `project_root`, on purpose. In a
    session that entered a git worktree part-way through, that variable still
    names the main checkout. Reading it first would write broken code into a
    checkout the change is not in, and possibly one another session is using.
    """
    env = os.environ if env is None else env
    top = _git_toplevel(os.path.dirname(os.path.abspath(plan_file)))
    if top:
        return os.path.abspath(top)
    fallback = env.get("CLAUDE_PROJECT_DIR")
    if fallback and os.path.isdir(fallback):
        return os.path.abspath(fallback)
    return None


def _inside(root, target):
    base = os.path.normcase(os.path.realpath(root))
    path = os.path.normcase(os.path.realpath(target))
    try:
        return os.path.commonpath([base, path]) == base
    except ValueError:           # another drive
        return False


def _in_root(root, rel):
    """The file `rel` names, taken from the repository root, or Invalid saying
    why it is not a file in it. A list's `file:` and a journal's both pass
    here: neither may name a file outside this checkout."""
    if os.path.isabs(rel) or rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
        raise Invalid(f"`{rel}` is an absolute path; give it from the repository root")
    target = os.path.normpath(os.path.join(root, rel))
    if not _inside(root, target):
        raise Invalid(f"`{rel}` leaves the repository root")
    if os.path.isdir(target):
        raise Invalid(f"`{rel}` is a directory, not a file")
    if not os.path.isfile(target):
        raise Invalid(f"`{rel}` does not exist")
    return target


# ------------------------------------------------------------ the list
class Entry:
    def __init__(self, n, title, line):
        self.n, self.title, self.line = n, title, line
        self.file = None
        self.as_written = None
        self.broken = None
        self.added = []
        self.noticed_by = []
        self.nothing = None
        self.gap = None          # `known gap:` as written in the list
        self.gap_words = None    # the plan's own `Known gaps`, set by read_gaps
        self.problems = []

    def reason(self):
        """The `nothing can notice:` reason when it is long enough to count."""
        text = (self.nothing or "").strip()
        return text if len(text) >= MIN_REASON else None

    def gap_refused(self):
        """Why `known gap:` does not answer the break: None when it does, or
        when the entry gives none. The words have to stand in the plan's
        `Known gaps`: that is what ties the answer to something the human
        approved, and the plan's revision moves when anyone edits them."""
        if self.gap is None:
            return None
        said = _plain(self.gap)
        if len(said) < MIN_REASON:
            return (f"`known gap:` needs at least {MIN_REASON} characters of the plan's own "
                    f"words; this does not answer the break")
        if self.gap_words is None:
            return "the plan names no known gap, so `known gap:` answers nothing here"
        if said not in self.gap_words:
            return ("`known gap:` answers this break only with words copied from the plan's "
                    "`Known gaps`, and these are not in it")
        return None

    def known_gap(self):
        """The `known gap:` words when they answer the break."""
        return self.gap if self.gap is not None and self.gap_refused() is None else None


_HEADER_RX = re.compile(r"^(test|build|shell)[ \t]*:[ \t]*(.*?)[ \t]*$", re.I)
_ENTRY_RX = re.compile(r"^##[ \t]+(\d+)\.[ \t]+(\S.*?)[ \t]*$")
_FENCE_RX = re.compile(r"^ {0,3}(`{3,})[ \t]*([^`\s]*)[ \t]*$")
_FIELD_RX = re.compile(r"^[ \t]*(file|as written|broken|test added|noticed by"
                       r"|nothing can notice|known gap)[ \t]*:[ \t]*(.*?)[ \t]*$", re.I)


def _unquote(value):
    return value.strip().strip("`").strip()


def _plain(text):
    """Words as they compare with the plan's: no markdown marks, one space
    between words, no quotes or full stop around them, any letter case."""
    words = " ".join(re.sub(r"[*_`]", "", text).split())
    return words.strip("\"'\u201c\u201d\u2018\u2019. ").casefold()


def _decode_list(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.decode("utf-8")


def _fence(lines, j):
    """(the text between the fences, the index after the closing one) for a
    fence opening at line j. A fence never closed would swallow every entry
    after it without a word, so it is an error, not an end of file."""
    ticks = len(_FENCE_RX.match(lines[j]).group(1))
    close = re.compile(r"^ {0,3}`{%d,}[ \t]*$" % ticks)
    body = []
    for k in range(j + 1, len(lines)):
        if close.match(lines[k]):
            return "\n".join(body), k + 1
        body.append(lines[k])
    raise ListError(f"line {j + 1}: a fence opened here is never closed")


def parse_list(text):
    """(header, entries). header maps `test`, `build` and `shell` to lists of
    (value, line number). Raises ListError for a list that cannot be read as
    a whole; a fault in one entry is kept on the entry as a problem."""
    # Split on LF only and drop one CR: str.splitlines() also splits on form
    # feeds and other separators that code inside a fence may carry verbatim.
    lines = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]
    header = {"test": [], "build": [], "shell": []}
    entries, seen = [], {}
    cur = None
    i = 0
    while i < len(lines):
        line = lines[i]
        if re.match(r"^##([ \t]|$)", line):
            m = _ENTRY_RX.match(line)
            if not m:
                raise ListError(f"line {i + 1}: `{line.strip()[:80]}` starts an entry "
                                f"but is not `## <number>. <title>`")
            if len(m.group(1)) > MAX_DIGITS:
                raise ListError(f"line {i + 1}: `{line.strip()[:80]}` has a break number "
                                f"of {len(m.group(1))} digits; number the breaks 1, 2, 3 "
                                f"and so on")
            n = int(m.group(1))
            if n < 1:
                raise ListError(f"line {i + 1}: break numbers are positive; {n} is not")
            if n in seen:
                raise ListError(f"line {i + 1}: break {n} is numbered twice "
                                f"(first at line {seen[n]})")
            seen[n] = i + 1
            cur = Entry(n, m.group(2), i + 1)
            entries.append(cur)
            i += 1
            continue
        if cur is None:
            s = line.strip()
            if s:
                m = _HEADER_RX.match(s)
                if not m or not m.group(2):
                    raise ListError(f"line {i + 1}: `{s[:80]}` is not a header line; "
                                    f"before the first `## ` only `test:`, `build:` "
                                    f"and `shell:` lines are read, each with a value")
                header[m.group(1).lower()].append((m.group(2), i + 1))
            i += 1
            continue
        if _FENCE_RX.match(line):
            # A fenced block no label claims is prose; skipping it whole keeps
            # a `## ` or `file:` line inside it from being read as structure.
            _body, i = _fence(lines, i)
            continue
        m = _FIELD_RX.match(line)
        if not m:
            i += 1          # prose inside an entry is the agent's own note
            continue
        key, value = m.group(1).lower(), m.group(2)
        if key in ("as written", "broken"):
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if value or j >= len(lines) or not _FENCE_RX.match(lines[j]):
                cur.problems.append(f"`{key}:` is not followed by a fenced block")
                i += 1
                continue
            body, i = _fence(lines, j)
            attr = "as_written" if key == "as written" else "broken"
            if getattr(cur, attr) is not None:
                cur.problems.append(f"the entry has two `{key}` blocks")
            else:
                setattr(cur, attr, body)
            continue
        if key == "file":
            if cur.file is not None:
                cur.problems.append("the entry has two `file:` lines")
            else:
                cur.file = _unquote(value).replace("\\", "/")
        elif key == "test added":
            if _unquote(value):
                cur.added.append(_unquote(value))
        elif key == "noticed by":
            if _unquote(value):
                cur.noticed_by.append(_unquote(value))
        elif key == "known gap":
            cur.gap = value
        else:
            cur.nothing = value
        i += 1
    if not header["test"]:
        raise ListError("the list has no `test:` line: name the command that runs "
                        "this plan's tests, before the first `## `")
    for key in ("build", "shell"):
        if len(header[key]) > 1:
            raise ListError(f"line {header[key][1][1]}: a second `{key}:` line; "
                            f"the list takes one")
    return header, entries


def read_gaps(entries, plan):
    """Give each entry with a `known gap:` line the plan's own `Known gaps`.
    The plan is read by check-plan.py, which knows where a section ends, and
    only when an entry asks: loading that script takes a moment."""
    asked = [e for e in entries if e.gap is not None]
    if not asked:
        return
    path = Path(__file__).resolve().parent / "check-plan.py"
    spec = importlib.util.spec_from_file_location("check_plan_for_breaks", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    held = mod.known_gaps(mod.strip_fences(mod._slurp(plan) or ""))
    for e in asked:
        e.gap_words = None if held is None else _plain(held)


def entry_hash(e):
    """Covers the path and both blocks only: an answer line added under a
    break never changes it, and an edit to what is broken always does."""
    parts = [e.file or "",
             e.as_written if e.as_written is not None else "\x00missing",
             e.broken if e.broken is not None else "\x00missing"]
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()[:SHORT_HASH]


# ------------------------------------------------------------ one break
class Located:
    def __init__(self, rel, target, original, broken):
        self.rel, self.target = rel, target
        self.original, self.broken = original, broken


def _positions(data, needle):
    """Every start of `needle`, overlapping ones included: `==` sits twice in
    `===`, and bytes.count would call that once."""
    out, i = [], data.find(needle)
    while i != -1:
        out.append(i)
        i = data.find(needle, i + 1)
    return out


def _eol_after(data, k):
    idx = data.find(b"\n", k)
    if idx == -1:
        return b""
    return b"\r\n" if idx > 0 and data[idx - 1:idx] == b"\r" else b"\n"


def locate(e, root):
    """The file's bytes now and with the break applied, or Invalid saying why
    the entry cannot be applied. Reads; never writes."""
    if e.problems:
        raise Invalid("; ".join(e.problems))
    if not e.file:
        raise Invalid("the entry has no `file:` line")
    if e.as_written is None:
        raise Invalid("the entry has no `as written` block")
    if e.broken is None:
        raise Invalid("the entry has no `broken` block")
    if e.as_written == "":
        raise Invalid("the `as written` block is empty")
    if e.as_written == e.broken:
        raise Invalid("`as written` and `broken` are the same text")
    rel = e.file
    target = _in_root(root, rel)
    try:
        data = _read(target)
    except OSError as exc:
        raise Invalid(f"`{rel}` cannot be read: {exc}")
    aw, br = e.as_written.encode("utf-8"), e.broken.encode("utf-8")
    forms = [(aw, br)]
    # The CRLF form only when it differs: for a one-line text the two forms
    # are the same bytes, and counting both would find every match twice.
    if b"\r\n" in data and b"\n" in aw:
        forms.append((aw.replace(b"\n", b"\r\n"), br.replace(b"\n", b"\r\n")))
    hits = [(p, a, b) for a, b in forms for p in _positions(data, a)]
    if len(hits) != 1:
        more = "; take in more of the line" if len(hits) > 1 else ""
        raise Invalid(f"`as written` is found {len(hits)} time"
                      f"{'' if len(hits) == 1 else 's'} in `{rel}`; it must be "
                      f"found exactly once{more}")
    p, a, b = hits[0]
    if b"\n" not in a and b"\n" in b and _eol_after(data, p + len(a)) == b"\r\n":
        b = b.replace(b"\n", b"\r\n")
    return Located(rel, target, data, data[:p] + b + data[p + len(a):])


# ------------------------------------------------------------ files
def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _settle(path):
    """Wait, when it matters, until a write lands in a later second than the
    one before it.

    A bytecode or build cache keyed on whole-second mtime and size, Python's
    own among them, reads a file as unchanged when both match what it last
    compiled. A break written, run and put back inside one second would leave
    the broken bytecode serving the restored source; and two breaks of the
    same size on one file, a second apart at most, would run the first one's
    code under the second's name, the restore between them notwithstanding.
    Comparing sizes against the file as it is now misses that second case, so
    every write here waits for the second to turn. It costs up to a second,
    and only when writes come less than a second apart.
    """
    try:
        st = os.stat(path)
    except OSError:
        return
    give_up = time.time() + 2.5
    while int(st.st_mtime) >= int(time.time()) and time.time() < give_up:
        time.sleep(0.05)


def _put(path, data):
    _settle(path)
    with open(path, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _write_back(path, original, digest):
    """None when the original is back and reads back as itself, else why not.
    A locked file gets a few brief retries before the run stops."""
    why = "not attempted"
    for attempt in range(WRITE_TRIES):
        if attempt:
            time.sleep(WRITE_PAUSE)
        try:
            _put(path, original)
            if _sha(_read(path)) == digest:
                return None
            why = "the file did not read back as the original"
        except OSError as exc:
            why = str(exc)
    return why


def write_journal(journal, loc, n):
    """Written whole and flushed before the file is touched: a journal is
    either all there or not there. It names the file by its path from the
    repository root only, never by an absolute path."""
    obj = {"n": n, "file": loc.rel,
           "original": base64.b64encode(loc.original).decode("ascii"),
           "original_sha256": _sha(loc.original),
           "broken_sha256": _sha(loc.broken),
           "at": _now()}
    tmp = journal + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, journal)


def _refuse_if_journal(journal):
    if os.path.exists(journal):
        raise SafetyStop(f"a journal already exists at {journal}; no break is "
                         f"applied while one does. Run `--restore` first.")


def apply_break(journal, loc, n):
    """Journal first, then the broken bytes. A run interrupted after this
    leaves exactly what the next invocation restores from."""
    _refuse_if_journal(journal)
    write_journal(journal, loc, n)
    _put(loc.target, loc.broken)


def _cut_off(now, original):
    """True when the file holds only the start of its original bytes, or
    nothing at all. A write here empties the file and then fills it, so a run
    killed between the two leaves exactly that. It is not rare: a tree kill
    ends the test runner before the script that waits for it, and the script
    is then killed while it puts the file back. A file someone else edited is
    not a bare beginning of what it held, unless they cut its end off, and
    the original going back over that is the lesser harm."""
    return now is not None and len(now) < len(original) and original.startswith(now)


class Judged:
    """A journal and the file it names, as judge_journal read them."""

    def __init__(self, state, why="", tail="", rel=None, n="?", path=None,
                 original=None, o_hash=None, now=None):
        self.state, self.why, self.tail = state, why, tail
        self.rel, self.n, self.path = rel, n, path
        self.original, self.o_hash, self.now = original, o_hash, now


def judge_journal(journal, root):
    """What a journal and the file it names hold, read and never written.
    The state is one of
        none        no journal
        unreadable  the journal cannot be read, does not hold the bytes its
                    own hash names, or names no file in this repository, a
                    file that is gone included; `why` says which
        cut off     the file holds only the start of its original bytes
        broken      the file holds the broken bytes
        original    the file already holds its original bytes
        changed     the file holds something else, or cannot be read

    restore_from_journal acts on this and `--verify` reports it, so the two
    cannot disagree about a journal. Every run restores from a journal without
    being asked, and a journal is a file in the repository, so the file it
    names is taken from this invocation's root and must be a file in it, as a
    list's `file:` must.
    """
    try:
        # Read whole and closed before it is parsed: on Windows a reader that
        # holds the journal open stops a run from removing it.
        with open(journal, "rb") as fh:
            raw = fh.read()
        j = json.loads(raw.decode("utf-8"))
        rel, n = j["file"], j.get("n", "?")
        original = base64.b64decode(j["original"])
        o_hash, b_hash = j["original_sha256"], j["broken_sha256"]
        if not isinstance(rel, str) or not rel:
            raise TypeError("its `file` is not a path")
    except FileNotFoundError:
        return Judged("none")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return Judged("unreadable", f"cannot be read ({exc})",
                      "; nothing was written. Look at the file it names by hand.")
    if _sha(original) != o_hash:
        return Judged("unreadable", "does not hold the bytes its own hash names",
                      "; nothing was written.")
    try:
        path = _in_root(root, rel)
    except (Invalid, ValueError) as exc:
        return Judged("unreadable", f"names no file in this repository: {exc}",
                      ". Nothing was written; look at the journal by hand.")
    try:
        now = _read(path)
    except OSError:
        now = None
    # Cut off is tested first: an empty file is both when the break removed
    # the whole text, and the restore calls it cut off.
    if _cut_off(now, original):
        state = "cut off"
    elif now is not None and _sha(now) == b_hash:
        state = "broken"
    elif now is not None and _sha(now) == o_hash:
        state = "original"
    else:
        state = "changed"
    return Judged(state, rel=rel, n=n, path=path, original=original, o_hash=o_hash,
                  now=now)


def restore_from_journal(journal, plan, root, force=False):
    """(state, lines). state is one of
        none        no journal
        restored    the broken file was put back, and the journal removed; so
                    was a file cut off part-way through a write
        unchanged   the file already held the original; the journal removed
        conflict    the file holds something else; nothing written, journal kept
        failed      the original could not be written back; journal kept
        unreadable  the journal cannot be read, or names no file in this
                    repository; nothing written, journal kept

    judge_journal decides what the journal and the file hold; this acts on it.
    """
    j = judge_journal(journal, root)
    if j.state == "none":
        return "none", []
    if j.state == "unreadable":
        return "unreadable", [f"  the journal {journal} {j.why}{j.tail}"]
    rel, n, cut = j.rel, j.n, j.state == "cut off"
    if force or j.state in ("cut off", "broken"):
        why = _write_back(j.path, j.original, j.o_hash)
        if why:
            still = ("It holds only the start of its text." if cut
                     else "The broken text is still in it.")
            return "failed", [
                f"  `{rel}` could not be put back after break {n}: {why}.",
                f"    {still} The journal {journal} is "
                f"kept; run `--restore` once the file can be written."]
        os.remove(journal)
        how = ("written back from the journal" if force else
               "put back after a write that was cut off part-way" if cut else "put back")
        return "restored", [f"  `{rel}`, left broken by break {n}, was {how}; "
                            f"it holds its original bytes again."]
    if j.state == "original":
        os.remove(journal)
        return "unchanged", [f"  `{rel}` already held its original bytes; the "
                             f"journal from break {n} was removed."]
    return "conflict", [
        f"  `{rel}` changed while break {n} was in it, so it was not overwritten.",
        "    Something else wrote to it during the run. The broken text may still "
        "be in the file.",
        f"    Its original bytes are in {journal}; `check-breaks.py {plan} --restore "
        f"--force` writes them back and discards whatever was written to the file "
        f"since. Ask the human before running it.",
        f"    To keep what was written since instead, undo break {n} in the file by "
        f"hand (the list shows the line as written and as broken), then delete the "
        f"journal."]


def _one_line(text):
    """The text with each line break in it made a space: a caller reads only
    the last line, and a path or a message may carry a break."""
    return " ".join(text.splitlines())


def journal_verdict(j, journal):
    """(exit code, the verdict line) `--verify` ends on for a journal that
    judge_journal judged as `j`, or None when there is no journal."""
    if j.state == "none":
        return None
    if j.state == "unreadable":
        return 2, _one_line(f"check-breaks: a journal cannot be used: {journal} {j.why}. "
                            f"A file may still hold a broken line; nothing was written.")
    if j.state == "changed":
        held = ("cannot be read" if j.now is None
                else "holds neither the broken text nor its original")
        return 1, _one_line(f"check-breaks: a file left broken was changed since: "
                            f"`{j.rel}`, left broken by break {j.n}, {held}, so nothing "
                            f"has put it back. Its original bytes are in {journal}.")
    return 1, _one_line(f"check-breaks: a file is still broken: an interrupted run left "
                        f"{journal}. Run `--restore`, then this again.")


# ------------------------------------------------------------ the record
def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_record(path):
    """(lines, unreadable count). A line cut short by an interrupted write is
    skipped and counted, never guessed at."""
    try:
        raw = _read(path)
    except FileNotFoundError:
        return [], 0
    out, bad = [], 0
    for line in raw.decode("utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get("n"), int):
            bad += 1
            continue
        out.append(obj)
    return out, bad


def append_record(path, obj):
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


# ------------------------------------------------------------ one run at a time
LOCK_AT = 1 << 30           # a byte far past the end of any record


class Busy(Exception):
    pass


def hold(log_path):
    """A handle holding this plan's run lock, or Busy when another invocation
    holds it.

    The lock is one byte of the record, far past its end: no reader or writer
    of the record meets it, and no further file sits beside the plan. The
    system lets go of it when the process ends, however it ends. So a lock
    never outlives its run, and a journal found with no lock held is one an
    interrupted run left behind, not a break being run right now.
    """
    fh = open(log_path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(LOCK_AT)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise Busy()
    return fh


def running(log_path):
    """True when another invocation holds the run lock. Reads; creates
    nothing: with no record there is no run."""
    try:
        fh = open(log_path, "rb")
    except OSError:
        return False
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(LOCK_AT)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            fh.seek(LOCK_AT)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        fh.close()


def status(e, digest, record):
    """(answered, kind, latest record line, the line that answers it or None).

    Answered needs the latest line for the break to carry the entry's current
    hash, and one of:
      a. no `test added:`, and the outcome is `noticed` or `timed out`;
      b. `test added: X`, the outcome is `noticed`, and X is in its `by`;
      c. `test added: X`, the outcome is `noticed` or `timed out`, and no
         earlier line with this hash was `quiet`: the break was never
         unnoticed, so the added test is not what answers it;
      d. the outcome is `quiet` and the entry gives a `nothing can notice:`
         reason of at least 15 characters. That needs no new run;
      e. the outcome is `quiet` and the entry gives a `known gap:` whose words,
         at least 15 characters of them, stand in the plan's `Known gaps`: the
         human approved that this goes untested. That needs no new run either.
    """
    idx = None
    for i, r in enumerate(record):
        if r.get("n") == e.n:
            idx = i
    if idx is None:
        return False, "not run", None, None
    latest = record[idx]
    if latest.get("entry") != digest:
        return False, "not run", latest, None
    outcome = latest.get("outcome")
    by = latest.get("by") or []
    if outcome == "quiet":
        if e.reason():
            return True, "nothing can notice", latest, f"nothing can notice: {e.reason()}"
        if e.known_gap():
            return True, "known gap", latest, f"known gap: {e.known_gap()}"
        return False, "quiet", latest, None
    if outcome in ("noticed", "timed out"):
        if not e.added:
            return True, outcome, latest, None
        seen = [x for x in e.added if x in by]
        if outcome == "noticed" and seen:
            return True, outcome, latest, f"test added: {seen[0]}, seen failing under the break"
        was_quiet = any(r.get("entry") == digest and r.get("outcome") == "quiet"
                        for r in record[:idx])
        if not was_quiet:
            return True, outcome, latest, None
        return False, "added test not seen failing", latest, None
    if outcome in ("unclear", "does not build", "invalid"):
        return False, outcome, latest, None
    return False, "not run", latest, None


def standing(e, digest, record, root):
    """status(), with the entry checked against the file as it is now:
    (answered, kind, latest record line, the line that answers it or None,
    why it cannot apply now or None, whether the code changed under an answer).

    An answered break is checked as an open one is: an answer given against
    code that has since changed no longer shows anything, so once `as written`
    no longer applies the break is open again, `invalid`. A recorded `invalid`
    stands even when this check passes: a write that failed is not something
    reading the file can see. Used for the table, the verdict and the default
    choice of what to run alike, so the three cannot disagree.
    """
    answered, kind, latest, answer = status(e, digest, record)
    try:
        locate(e, root)
    except Invalid as exc:
        # Answered before, judged without the `invalid` lines runs recorded
        # for it since; never said of an entry that is itself at fault.
        before = [r for r in record
                  if not (r.get("n") == e.n and r.get("outcome") == "invalid")]
        changed = not e.problems and status(e, digest, before)[0]
        return False, "invalid", latest, None, str(exc), changed
    return answered, kind, latest, answer, None, False


# ------------------------------------------------------------ commands
class Shell:
    def __init__(self, kind, path, label):
        self.kind, self.path, self.label = kind, path, label

    def popen_args(self, command):
        if self.kind in ("bash", "sh"):
            return [self.path, "-c", command], False
        if self.kind in ("pwsh", "powershell"):
            return [self.path, "-NoProfile", "-NonInteractive", "-Command", command], False
        return command, True


_KINDS = ("bash", "sh", "pwsh", "powershell", "cmd")


def _kind(spec):
    base = spec.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    if base.endswith(".exe"):
        base = base[:-4]
    return base if base in _KINDS else None


def _env_get(env, key):
    for k, v in env.items():
        if k.lower() == key.lower():
            return v
    return None


def wsl_launcher(path, env):
    """True for a `bash` that is Windows' WSL launcher: one under the system
    directory, or the store alias under a `WindowsApps` folder. Either runs
    the command inside a Linux machine, against another checkout."""
    sysroot = _env_get(env, "SystemRoot") or _env_get(env, "windir")
    seen = {os.path.abspath(path)}
    try:
        seen.add(os.path.realpath(path))
    except (OSError, ValueError):
        pass
    for p in seen:
        if sysroot and _inside(sysroot, p):
            return True
        if "windowsapps" in [part.lower() for part in p.replace("\\", "/").split("/")]:
            return True
    return False


def _find(spec, env, root=None):
    """A name is looked up on PATH; a relative path is taken from the
    repository root, where every command runs, not from wherever this
    script was started."""
    path_var = _env_get(env, "PATH")
    if "/" in spec or "\\" in spec:
        base = spec if os.path.isabs(spec) or not root else os.path.join(root, spec)
        for cand in (base, base + ".exe"):
            if os.path.isfile(cand):
                return os.path.abspath(cand)
        return None
    return shutil.which(spec, path=path_var)


def resolve_shell(spec, env, root=None):
    """The shell every command runs through: the list's `shell:`, else bash
    when the environment is a POSIX-like one on any platform (MSYSTEM or SHELL
    set, a bash on PATH), else the platform default."""
    refuse = ("`{}` is the WSL launcher: it would run the commands inside a Linux "
              "machine, on another checkout. Name the bash to use with `shell:` "
              "(Git's, for example), or `shell: cmd`.")
    if spec:
        kind = _kind(spec)
        if kind is None:
            raise ShellError(f"`shell: {spec}` is not a shell this check runs: use "
                             f"bash, sh, pwsh, powershell or cmd, by name or path")
        if kind == "cmd":
            if os.name != "nt":
                raise ShellError("`shell: cmd` runs only on Windows")
            return Shell("cmd", None, _env_get(env, "COMSPEC") or "cmd.exe")
        found = _find(spec, env, root)
        if not found:
            raise ShellError(f"the shell `{spec}` named by `shell:` was not found")
        if kind == "bash" and wsl_launcher(found, env):
            raise ShellError(refuse.format(found))
        return Shell(kind, found, f"{kind} ({found})")
    if _env_get(env, "MSYSTEM") or _env_get(env, "SHELL"):
        found = shutil.which("bash", path=_env_get(env, "PATH"))
        if found:
            if wsl_launcher(found, env):
                raise ShellError(refuse.format(found))
            return Shell("bash", found, f"bash ({found})")
    if os.name == "nt":
        return Shell("cmd", None, _env_get(env, "COMSPEC") or "cmd.exe")
    return Shell("default", None, "/bin/sh")


def _kill_tree(proc):
    """Stop the process tree this command started, and only that one."""
    if os.name == "nt":
        sysroot = os.environ.get("SystemRoot", "")
        exe = os.path.join(sysroot, "System32", "taskkill.exe")
        if not os.path.isfile(exe):
            exe = "taskkill"
        try:
            subprocess.run([exe, "/F", "/T", "/PID", str(proc.pid)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        except OSError:
            pass
    else:
        # The command was started in its own session, so its process group
        # is its own pid and holds nothing of ours.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def _drain(proc):
    try:
        out, _ = proc.communicate(timeout=10)
        return out or b""
    except subprocess.TimeoutExpired:
        # A survivor still holds the pipe; what was read is all there is.
        with contextlib.suppress(OSError):
            proc.stdout.close()
        return b""


def run_command(shell, command, root, timeout=None):
    """(exit code, or None when stopped at the timeout; output; seconds)."""
    args, use_shell = shell.popen_args(command)
    kw = {"cwd": root, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
          "stderr": subprocess.STDOUT, "shell": use_shell}
    if os.name != "nt":
        kw["start_new_session"] = True
    start = time.monotonic()
    try:
        proc = subprocess.Popen(args, **kw)
    except OSError as exc:
        return 127, f"could not start the command: {exc}", time.monotonic() - start
    try:
        out, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        out, code = _drain(proc), None
    except BaseException:
        _kill_tree(proc)
        _drain(proc)
        raise
    return code, redstate()._decode(out or b""), time.monotonic() - start


def _tail(text, count):
    return text.rstrip("\n").split("\n")[-count:] if text.strip() else []


def _floor():
    try:
        value = float(os.environ.get(FLOOR_ENV) or TIMEOUT_FLOOR)
    except ValueError:
        value = TIMEOUT_FLOOR
    return value if value > 0 else TIMEOUT_FLOOR


class Run:
    """What one invocation carries from the control run to every break."""

    def __init__(self, root, shell, tests, build, names, journal, plan):
        self.root, self.shell, self.tests, self.build = root, shell, tests, build
        self.names, self.journal, self.plan = names, journal, plan
        self.control = {}

    def limit(self, key):
        return max(_floor(), TIMEOUT_FACTOR * self.control.get(key, 0.0))


def control_run(run):
    """None when `build:` and every `test:` exit 0 on the untouched tree, else
    the lines saying which did not."""
    steps = ([("build", run.build)] if run.build else []) + \
        [(("test", i), cmd) for i, cmd in enumerate(run.tests)]
    for key, cmd in steps:
        code, out, secs = run_command(run.shell, cmd, run.root)
        run.control[key] = secs
        if code != 0:
            lines = [f"  `{cmd}` exited {code} on the code as written. Its last "
                     f"{CONTROL_TAIL} lines:"]
            lines += ["    " + l for l in _tail(out, CONTROL_TAIL)]
            return lines, cmd, code
    return None


def _run_commands(run, e):
    """The outcome of one applied break, before the file is put back."""
    rs = redstate()
    known = list(dict.fromkeys(run.names + e.added + e.noticed_by))
    built = False
    if run.build:
        limit = run.limit("build")
        code, out, _s = run_command(run.shell, run.build, run.root, limit)
        if code is None:
            return {"outcome": "timed out", "by": [],
                    "reason": f"`build:` was stopped after {limit:.0f}s"}
        if code != 0:
            return {"outcome": "does not build", "by": [],
                    "reason": f"`build:` exited {code}", "tail": _tail(out, KEPT_TAIL)}
        built = True
    for i, cmd in enumerate(run.tests):
        limit = run.limit(("test", i))
        code, out, _s = run_command(run.shell, cmd, run.root, limit)
        if code is None:
            return {"outcome": "timed out", "by": [],
                    "reason": f"`{cmd}` was stopped after {limit:.0f}s"}
        if code == 0:
            continue
        by = [n for n in known if rs.observed_failing(out, n)[1]]
        if by:
            return {"outcome": "noticed", "by": by}
        if built:
            # The code built, so a test failed; its name just cannot be read.
            lines = [" ".join(l.split())[:150] for l in out.split("\n")
                     if l.strip() and rs.looks_like_failure(l)][:3]
            return {"outcome": "noticed",
                    "by": lines or ["no test name could be read from the output"]}
        return {"outcome": "unclear", "by": [], "tail": _tail(out, KEPT_TAIL),
                "reason": f"`{cmd}` exited {code}"}
    return {"outcome": "quiet", "by": []}


def try_break(run, e):
    """Apply one break, run the commands, put the file back, and return the
    outcome. Raises SafetyStop when the file cannot be put back."""
    try:
        loc = locate(e, run.root)
    except Invalid as exc:
        return {"outcome": "invalid", "by": [], "reason": str(exc), "seconds": 0.0}
    # Checked before the `try`: a journal that is not ours must never reach
    # the restore in its `finally`.
    _refuse_if_journal(run.journal)
    start = time.monotonic()
    write_failed = False
    state, lines = None, []
    try:
        try:
            apply_break(run.journal, loc, e.n)
        except OSError as exc:
            write_failed = True
            result = {"outcome": "invalid", "by": [],
                      "reason": f"the break could not be applied: {exc}"}
        else:
            result = _run_commands(run, e)
    finally:
        if os.path.exists(run.journal):
            state, lines = restore_from_journal(run.journal, run.plan, run.root)
            if state == "conflict" and write_failed:
                # Our own write of the broken bytes stopped part-way, so ours
                # was the last write: the original goes back whatever the
                # file now holds.
                state, lines = restore_from_journal(run.journal, run.plan, run.root,
                                                    force=True)
            if state not in ("restored", "unchanged"):
                for line in lines:     # printed now: an exception may be on its way out
                    print(line)
    if state not in (None, "restored", "unchanged"):
        raise SafetyStop(f"stopped at break {e.n}: `{loc.rel}` was not put back "
                         f"({state}). Nothing more was run.")
    result["seconds"] = round(time.monotonic() - start, 1)
    return result


# ------------------------------------------------------------ the report
def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def report(entries, record, root, not_tried, ran):
    """(exit code, lines): one line per break, what each open kind needs, and
    the verdict line last."""
    lines, kinds, open_by_kind, still = [], [], {}, 0
    for e in entries:
        digest = entry_hash(e)
        reason, changed = None, False
        if e.n in not_tried:
            answered, kind, latest, answer = status(e, digest, record)
            answered, kind = False, "not tried"
        else:
            # Every entry is checked against the file as it is now, so a list
            # that cannot apply says so before any run, and an answer the
            # code has moved away from no longer counts.
            answered, kind, latest, answer, reason, changed = standing(
                e, digest, record, root)
        kinds.append((answered, kind))
        if not answered:
            open_by_kind.setdefault(kind, []).append(e.n)
            still += not changed
        current = latest if latest is not None and latest.get("entry") == digest else None
        shown = kind
        if current is not None and kind not in ("not tried", "invalid", "not run"):
            shown = current.get("outcome", kind)
        secs = current.get("seconds") if current is not None and kind != "not tried" else None
        secs_text = f"{secs:.1f}s" if isinstance(secs, (int, float)) else "-"
        lines.append(f"  {e.n:>3}. {shown:<16} {secs_text:>7}  {e.title}")
        if kind == "not run" and latest is not None and latest.get("entry") != digest:
            lines.append("         the entry changed since its last run")
        if current is not None and shown == "noticed" and current.get("by"):
            lines.append("         by: " + ", ".join(current["by"]))
        if shown == "timed out" and current is not None and current.get("reason"):
            lines.append(f"         {current['reason']}; a hang counts as noticed, "
                         f"not as a test that failed")
        if kind == "invalid":
            lines.append(f"         {reason or (current or {}).get('reason', '')}")
            if changed:
                lines.append("         the code changed since this break was answered")
        if answer:
            lines.append(f"         {answer}")
        if kind == "added test not seen failing":
            lines.append(f"         test added: {', '.join(e.added)} has not been seen "
                         f"failing under this break")
            if shown == "timed out":
                lines.append("         the run was stopped, so its output does not count: "
                             "something waits past that limit under this break. Where it is the "
                             "test, give what it waits for a shorter limit of its own")
        if e.nothing is not None and not e.reason() and not answered:
            lines.append(f"         `nothing can notice:` needs a reason of at least "
                         f"{MIN_REASON} characters; this one does not answer the break")
        if e.gap_refused() and not answered:
            lines.append(f"         {e.gap_refused()}")
        if current is not None and kind in ("unclear", "does not build"):
            tail = current.get("tail") or []
            if kind == "does not build":
                tail = tail[-BUILD_TAIL_SHOWN:]
            if current.get("reason"):
                lines.append(f"         {current['reason']}; its last {len(tail)} lines:")
            lines += ["         | " + t for t in tail]
    if open_by_kind:
        lines.append("")
        lines.append("What each open break needs:")
        for kind in OPEN_KINDS:
            if kind in open_by_kind:
                nums = ", ".join(str(n) for n in open_by_kind[kind])
                lines.append(f"  {kind} ({nums}): {NEEDS[kind]}")
    ran_outcomes = [o for o in ran.values() if o != "invalid"]
    if len(ran_outcomes) >= 3 and all(o == "quiet" for o in ran_outcomes):
        lines.append("")
        lines.append(ALL_QUIET)
    total = len(entries)
    noticed = sum(1 for a, k in kinds if a and k == "noticed")
    timed = sum(1 for a, k in kinds if a and k == "timed out")
    nothing = sum(1 for a, k in kinds if a and k == "nothing can notice")
    gaps = sum(1 for a, k in kinds if a and k == "known gap")
    opened = sum(1 for a, _k in kinds if not a)
    parts = []
    if noticed:
        parts.append(f"{noticed} noticed")
    if timed:
        parts.append(f"{timed} timed out")
    if nothing:
        parts.append(f"{nothing} answered as nothing can notice")
    if gaps:
        parts.append(f"{gaps} left to a known gap")
    if opened:
        detail = ", ".join(f"{len(open_by_kind[k])} {k}" for k in OPEN_KINDS
                           if k in open_by_kind)
        parts.append(f"{opened} open ({detail})")
    end = "Not every break is answered." if opened else "Every break is answered."
    if opened and not still:
        end += " " + MOVED
    lines.append(f"check-breaks: {_plural(total, 'break')}: {', '.join(parts)}. {end}")
    return (1 if opened else 0), lines


# ------------------------------------------------------------ the command line
class Options:
    def __init__(self):
        self.plan = None
        self.only = []
        self.again = self.verify = self.restore = self.force = self.help = False
        self.minutes = DEFAULT_MINUTES


def parse_args(args):
    o = Options()
    rest = list(args)
    while rest:
        a = rest.pop(0)
        if a in ("-h", "--help"):
            o.help = True
        elif a == "--only":
            if not rest or not re.fullmatch(r"\d+", rest[0]) or int(rest[0]) < 1:
                raise UsageError("--only takes a break number")
            o.only.append(int(rest.pop(0)))
        elif a == "--minutes":
            try:
                o.minutes = float(rest.pop(0)) if rest else -1.0
            except ValueError:
                o.minutes = -1.0
            if not o.minutes >= 0:
                raise UsageError("--minutes takes a number of minutes, 0 or more")
        elif a in ("--again", "--verify", "--restore", "--force"):
            setattr(o, a[2:], True)
        elif a.startswith("-"):
            raise UsageError(f"unknown option {a}")
        elif o.plan is None:
            o.plan = a
        else:
            raise UsageError(f"one plan path only; {a} is a second")
    if o.help:
        return o
    if o.plan is None:
        raise UsageError("give the plan path")
    picked = [name for name, on in (("--only", bool(o.only)), ("--again", o.again),
                                    ("--verify", o.verify), ("--restore", o.restore))
              if on]
    if len(picked) > 1:
        raise UsageError(f"{' and '.join(picked)} do not go together")
    if o.force and not o.restore:
        raise UsageError("--force goes only with --restore")
    return o


USAGE = ("usage: check-breaks.py <plan-path> [--only N]... | [--again] | [--verify] "
         "| [--restore [--force]] [--minutes N]")


def main(argv=None):
    """`argv` stands in for the command line when another checker runs this one
    in its own process, as check-plan.py runs check-redstate.py."""
    started = time.monotonic()
    try:
        o = parse_args(sys.argv[1:] if argv is None else argv)
    except UsageError as exc:
        print(USAGE)
        print(f"check-breaks: usage error: {exc}.")
        return 2
    if o.help:
        print(__doc__.strip())
        return 0
    plan = o.plan
    if not os.path.isfile(plan):
        print(f"check-breaks: cannot read the plan {plan}.")
        return 2
    try:
        root = repo_root(plan)
    except NoAnswer:
        print(f"check-breaks: git did not answer in {GIT_SECONDS} seconds, so the "
              f"checkout that holds {plan} is not known. Nothing was done.")
        return 2
    if root is None:
        print(f"check-breaks: no repository root for {plan}: it is in no git work "
              f"tree and CLAUDE_PROJECT_DIR names no folder. No file is broken "
              f"without one.")
        return 2
    base = os.path.splitext(plan)[0]
    list_path, log_path, journal = (base + ".breaks.txt", base + ".breaks.log",
                                    base + ".breaks.journal")

    if o.verify:
        # A reader: it puts nothing back and writes nothing, so a checker or a
        # hook may call it at any moment, while a run is in progress included.
        if running(log_path):
            print("check-breaks: a run of this plan's breaks is in progress; its "
                  "record is not final until it ends.")
            return 1
        # The journal is judged by the code the restore decides with, so what
        # this says and what `--restore` then does cannot disagree.
        found = journal_verdict(judge_journal(journal, root), journal)
        if found:
            code, line = found
            print(line)
            return code
        return _go(o, plan, root, list_path, log_path, journal, started)
    if o.restore and not os.path.exists(journal):
        print(f"check-breaks: no journal beside {plan}: no file is left broken.")
        return 0
    if not o.restore and not any(os.path.exists(p)
                                 for p in (list_path, log_path, journal)):
        print(INSTRUCTIONS.format(path=list_path))
        return 1
    try:
        lock = hold(log_path)
    except Busy:
        print("check-breaks: a run of this plan's breaks is in progress; nothing "
              "was done. Wait for it to end.")
        return 1
    except OSError as exc:
        print(f"check-breaks: cannot open the record {log_path}: {exc}.")
        return 2
    try:
        return _go(o, plan, root, list_path, log_path, journal, started)
    finally:
        lock.close()


def _go(o, plan, root, list_path, log_path, journal, started):
    """Everything after the lock: under `--verify` no lock is held, nothing is
    put back or written, and no shell is looked for."""
    if o.restore:
        state, lines = restore_from_journal(journal, plan, root, force=o.force)
        for line in lines:
            print(line)
        if state == "none":
            print(f"check-breaks: no journal beside {plan}: no file is left broken.")
            return 0
        if state in ("restored", "unchanged"):
            print("check-breaks: restored; no file is left broken.")
            return 0
        print(f"check-breaks: not restored ({state}); the journal {journal} is kept.")
        return 2

    notes = []
    state, lines = ("none", []) if o.verify else restore_from_journal(journal, plan, root)
    if state in ("restored", "unchanged"):
        notes = ["check-breaks: a journal from an interrupted run was found first:"] + lines
    elif state != "none":
        for line in lines:
            print(line)
        print(f"check-breaks: stopped before any break: a file left broken by an "
              f"earlier run could not be put back ({state}). Nothing was run.")
        return 2

    try:
        raw = _read(list_path)
    except FileNotFoundError:
        for line in notes:
            print(line)
        print(INSTRUCTIONS.format(path=list_path))
        return 1
    except OSError as exc:
        print(f"check-breaks: cannot read {list_path}: {exc}.")
        return 2
    shell = None
    try:
        header, entries = parse_list(_decode_list(raw))
        read_gaps(entries, plan)
        if not o.verify:
            # `--verify` runs no command, so it looks for no shell: a hook's
            # environment may differ from the agent's, and a finished check
            # must not read as unfinished there.
            shell_spec = header["shell"][0][0] if header["shell"] else None
            shell = resolve_shell(shell_spec, os.environ, root)
    except (ListError, UnicodeDecodeError) as exc:
        for line in notes:
            print(line)
        print(f"check-breaks: {list_path} cannot be read: {exc}.")
        return 2
    except ShellError as exc:
        for line in notes:
            print(line)
        print(f"check-breaks: no shell to run the commands with: {exc}.")
        return 2

    how = "read only, nothing run," if shell is None else f"commands run with {shell.label}"
    print(f"check-breaks: {_plural(len(entries), 'break')} in {list_path}; {how} "
          f"from {root}")
    for line in notes:
        print(line)
    if not entries:
        print(f"check-breaks: 0 breaks: {list_path} lists none, so nothing has been "
              f"shown. List one break for each line of logic the change wrote.")
        return 1
    known_n = {e.n for e in entries}
    missing = [n for n in o.only if n not in known_n]
    if missing:
        print(f"check-breaks: usage error: --only {', '.join(map(str, missing))}: "
              f"no such break in {list_path}.")
        return 2
    try:
        record, bad = read_record(log_path)
        rs = redstate()
        new, skipped, _u = rs.names_from_plan(plan, want_pins=False)
        pins, _s, _u2 = rs.names_from_plan(plan, want_pins=True)
    except OSError as exc:
        print(f"check-breaks: cannot read the plan or the record: {exc}.")
        return 2
    if bad:
        print(f"  {_plural(bad, 'unreadable line')} in {log_path} skipped")

    if o.verify:
        chosen = []
    elif o.only:
        chosen = [e for e in entries if e.n in o.only]
    elif o.again:
        chosen = list(entries)
    else:
        chosen = [e for e in entries
                  if not standing(e, entry_hash(e), record, root)[0]]

    run = Run(root, shell, [c for c, _l in header["test"]],
              header["build"][0][0] if header["build"] else None,
              list(dict.fromkeys(new + skipped + pins)), journal, plan)
    not_tried, ran = set(), {}
    if chosen:
        valid = set()
        for e in chosen:
            try:
                locate(e, root)
                valid.add(e.n)
            except Invalid:
                pass
        deadline = started + o.minutes * 60
        begun = False
        try:
            if valid:
                failed = control_run(run)
                if failed:
                    lines, cmd, code = failed
                    for line in lines:
                        print(line)
                    print(f"check-breaks: the tests are not green on the code as "
                          f"written (`{cmd}` exited {code}); no break was applied. "
                          f"Make the commands pass, then run this again.")
                    return 1
            for e in chosen:
                if e.n in valid and begun and time.monotonic() >= deadline:
                    # The first break of an invocation always starts, so that
                    # every invocation moves the list forward. An invalid
                    # entry costs no time and is recorded whatever the clock.
                    not_tried.add(e.n)
                    continue
                result = try_break(run, e)
                if result["outcome"] != "invalid":
                    begun = True
                line = {"n": e.n, "title": e.title, "file": e.file,
                        "entry": entry_hash(e), "outcome": result["outcome"],
                        "by": result.get("by", []), "seconds": result["seconds"],
                        "at": _now()}
                for key in ("reason", "tail"):
                    if result.get(key):
                        line[key] = result[key]
                append_record(log_path, line)
                record.append(line)
                ran[e.n] = result["outcome"]
        except SafetyStop as stop:
            for line in stop.lines:
                print(line)
            print(f"check-breaks: {stop.verdict}")
            return 2
        except KeyboardInterrupt:
            left = os.path.exists(journal)
            print(f"check-breaks: interrupted; "
                  + (f"a file may still be broken: run `--restore`."
                     if left else "the file was put back. Run this again to carry on."))
            return 2 if left else 1

    code, lines = report(entries, record, root, not_tried, ran)
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass
    sys.exit(main())
