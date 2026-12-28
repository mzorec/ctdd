#!/usr/bin/env python3
"""Tests for check-breaks.py — one-line breaks applied, run and put back.

Run:  python3 -m unittest scripts.test_check_breaks   (or via pytest)

Each test builds a real git repository under the system temp folder: a small
production file, a plan naming tests, and a tiny Python "runner" that prints
pytest-style lines. The script writes real files and runs real processes, and
those are exactly what can go wrong. Nothing is mocked except in FaultTests:
branches only a failing disk, a race or an unexpected error reaches are
reached there by loading the script afresh and replacing one of its functions
with a wrapper that fails the way the branch expects.
"""

import base64
import contextlib
import importlib.util
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPT = str(HERE / "check-breaks.py")
PY = sys.executable.replace("\\", "/")
Q = f'"{PY}"'
SHELL_PIN = "shell: cmd" if os.name == "nt" else "shell: sh"


def _load():
    spec = importlib.util.spec_from_file_location("check_breaks", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CB = _load()

FEE = '''\
SLOW = False
TOUCH = False
READONLY = False
LOCKED = False
WAIT = False
RATE_NOTE = "one percent"


def fee(amount):
    if amount <= 0:
        raise ValueError("amount must be positive")
    if amount >= 1000:
        return amount // 100
    return 5


def refund(amount):
    return -amount
'''

RUNNER = r'''import os, sys, time
with open(".runs", "a") as fh:
    fh.write("run\n")
with open(os.path.join("src", "fee.py"), "rb") as fh:
    raw = fh.read()
with open(".seen", "wb") as fh:
    fh.write(raw)
ns = {}
try:
    exec(compile(raw.decode("utf-8-sig"), "src/fee.py", "exec"), ns)
except SyntaxError as exc:
    print("Traceback: SyntaxError in src/fee.py:", exc)
    sys.exit(2)
if ns.get("SLOW"):
    with open(".pid", "w") as fh:
        fh.write(str(os.getpid()))
    time.sleep(60)
if ns.get("TOUCH"):
    with open(os.path.join("src", "fee.py"), "ab") as fh:
        fh.write(b"# touched by another writer\n")
if ns.get("READONLY"):
    os.chmod(os.path.join("src", "fee.py"), 0o444)
if ns.get("LOCKED"):
    # Read-only now, writable again a moment after this runner has exited:
    # a file another program holds for a moment. Longer than the up-to-a-
    # second wait before a restore's first write, shorter than its retries.
    # Started outside the repository, so it never keeps the folder in use.
    import subprocess, tempfile
    target = os.path.abspath(os.path.join("src", "fee.py"))
    os.chmod(target, 0o444)
    subprocess.Popen([sys.executable, "-c",
                      "import os, sys, time; time.sleep(1.2); os.chmod(sys.argv[1], 0o644)",
                      target], cwd=tempfile.gettempdir(),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
gone = []
if ns.get("WAIT"):
    # A break in progress: say so with this runner's pid, wait to be let go,
    # then read the file again. Anything that put the file back meanwhile
    # shows as a named test failing, so it changes the run's outcome.
    with open(".waiting", "w") as fh:
        fh.write(str(os.getpid()))
    deadline = time.time() + 45
    while not os.path.exists(".release") and time.time() < deadline:
        time.sleep(0.05)
    with open(os.path.join("src", "fee.py"), "rb") as fh:
        if b"WAIT = True" not in fh.read():
            gone.append("test_fee_rejects_zero")
fee, refund = ns["fee"], ns["refund"]


def rejects_zero():
    try:
        fee(0)
    except ValueError:
        return True
    return False


def message():
    try:
        fee(0)
    except ValueError as exc:
        return str(exc)
    return None


TESTS = {
    "test_fee_rejects_zero": rejects_zero,
    "test_fee_is_one_percent_from_1000": lambda: fee(1000) == 10 and fee(2000) == 20,
    "test_small_fee_is_flat": lambda: fee(10) == 5,
    "test_refund_is_negative": lambda: refund(10) == -10,
}
# EXTRA
failed = 0
for name, check in TESTS.items():
    try:
        ok = check() and name not in gone
    except Exception:
        ok = False
    if ok:
        print("tests/test_fee.py::" + name + " PASSED")
    else:
        print("FAILED tests/test_fee.py::" + name + " - assert")
        failed += 1
print(str(len(TESTS) - failed) + " passed, " + str(failed) + " failed")
sys.exit(1 if failed else 0)
'''

# Imports the module the ordinary way, bytecode cache on, so a stale cache
# shows: only the same-second test uses it.
IMPORT_RUNNER = r'''import sys
sys.dont_write_bytecode = False
sys.path.insert(0, "src")
import fee as m


def rejects():
    try:
        m.fee(0)
    except ValueError:
        return True
    return False


checks = {"test_small_fee_is_flat": m.fee(10) == 5,
          "test_fee_is_one_percent_from_1000": m.fee(1000) == 10,
          "test_fee_rejects_zero": rejects()}
bad = [k for k, ok in checks.items() if not ok]
for k in checks:
    print(("FAILED tests/test_fee.py::" + k + " - assert") if k in bad
          else ("tests/test_fee.py::" + k + " PASSED"))
sys.exit(1 if bad else 0)
'''

BUILD = r'''import sys
try:
    compile(open("src/fee.py", encoding="utf-8-sig").read(), "src/fee.py", "exec")
except SyntaxError as exc:
    print("build failed:", exc)
    sys.exit(1)
print("build ok")
'''

PLAN = """\
# A fee rule

### New-behavior tests — must be observed failing
- test_fee_rejects_zero
- test_fee_is_one_percent_from_1000

### Preservation pins — must pass before and after
- test_small_fee_is_flat
"""

ZERO_AW = '    if amount <= 0:\n        raise ValueError("amount must be positive")'
ZERO_BR = '    if amount < 0:\n        raise ValueError("amount must be positive")'


def entry(n, title, as_written, broken, file="src/fee.py", extra="", fence="```"):
    return (f"## {n}. {title}\nfile: {file}\nas written:\n{fence}\n{as_written}\n"
            f"{fence}\nbroken:\n{fence}\n{broken}\n{fence}\n{extra}\n")


def header(build=False, tests=None, shell=SHELL_PIN):
    lines = [f"test: {t}" for t in (tests or [f"{Q} tests/run.py"])]
    if build:
        lines.append(f"build: {Q} tests/build.py")
    if shell:
        lines.append(shell)
    return "\n".join(lines) + "\n\n"


NOTICED_1 = entry(1, "a zero amount is refused", ZERO_AW, ZERO_BR)
QUIET_1 = entry(1, "the refusal names the rule", '"amount must be positive"', '"no"')


def clean_env(**extra):
    env = dict(os.environ)
    for key in ("CLAUDE_PROJECT_DIR", "MSYSTEM", "SHELL", CB.FLOOR_ENV):
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra)
    return env


def rmtree(path):
    def fix(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=fix)
    else:
        shutil.rmtree(path, onerror=fix)


def alive(pid):
    """Never os.kill(pid, 0) on Windows: there it terminates the process, and
    a liveness check that kills would prove the timeout by itself."""
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok) and code.value == 259
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# The contract's verdict lines for a run in progress: the wiring reads them.
BUSY = ("check-breaks: a run of this plan's breaks is in progress; nothing was done. "
        "Wait for it to end.")
IN_PROGRESS = ("check-breaks: a run of this plan's breaks is in progress; its record "
               "is not final until it ends.")
# A break that holds its run in the middle until the test writes `.release`;
# no test notices it, so alone it is quiet.
WAIT_1 = entry(1, "the run does not wait", "WAIT = False", "WAIT = True")


def left_broken(journal):
    return (f"check-breaks: a file is still broken: an interrupted run left {journal}. "
            f"Run `--restore`, then this again.")


def start(repo, *args):
    """A run in the background, as another session would start one."""
    kw = {"start_new_session": True} if os.name != "nt" else {}
    return subprocess.Popen([sys.executable, "-B", SCRIPT, repo.plan, *args],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", env=clean_env(),
                            cwd=tempfile.gettempdir(), **kw)


def _kill(pid, tree=False):
    if os.name == "nt":
        subprocess.run(["taskkill", "/F"] + (["/T"] if tree else []) + ["/PID", str(pid)],
                       capture_output=True)
    else:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def kill_tree(proc, runner_pid=None):
    """Kill a background run and everything it started, with no chance to
    clean up: the run first, then the runner.

    The other way round the run outlives its runner for a moment, which is
    enough to start putting the file back, and a kill in the middle of that
    write leaves the file empty. `taskkill /T` does not kill the run first:
    loaded, it left the file empty or already restored in 3 of 16 tries."""
    _kill(proc.pid)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.communicate(timeout=30)
    if runner_pid:
        # The script starts each command apart from itself (its own session
        # on POSIX), so the runner is killed by its own pid.
        _kill(runner_pid, tree=True)
    else:
        _kill(proc.pid, tree=True)


def until(condition, seconds=20.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


class Repo:
    """A throwaway repository: src/fee.py, tests/run.py, a plan."""

    def __init__(self, case, fee=FEE, plan=PLAN, runner=RUNNER):
        self.case = case
        self.dir = tempfile.mkdtemp(prefix="ctdd-breaks-")
        case.addCleanup(rmtree, self.dir)
        subprocess.run(["git", "init", "-q", self.dir], check=True,
                       capture_output=True)
        # Backdated, as a file under change usually is: the script waits for
        # the second to turn only after a write in the current second.
        hour_ago = time.time() - 3600
        os.utime(self.write("src/fee.py", fee), (hour_ago, hour_ago))
        self.write("tests/run.py", runner)
        self.write("tests/build.py", BUILD)
        self.write("tests/run_import.py", IMPORT_RUNNER)
        self.plan = self.write("docs/plans/fee.md", plan)
        self.list = os.path.join(self.dir, "docs", "plans", "fee.breaks.txt")
        self.log = os.path.join(self.dir, "docs", "plans", "fee.breaks.log")
        self.journal = os.path.join(self.dir, "docs", "plans", "fee.breaks.journal")

    def path(self, rel):
        return os.path.join(self.dir, *rel.split("/"))

    def write(self, rel, content):
        p = self.path(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        data = content.encode("utf-8") if isinstance(content, str) else content
        # A file the script has just written may be held for a moment by a
        # scanner or an indexer; the test's own write gets the same few
        # seconds the script gives its writes.
        for attempt in range(10):
            try:
                with open(p, "wb") as fh:
                    fh.write(data)
                return p
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.3)

    def read(self, rel):
        with open(self.path(rel), "rb") as fh:
            return fh.read()

    def breaks(self, text):
        with open(self.list, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def record(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(l) for l in fh if l.strip()]

    def lines_for(self, n):
        return [r for r in self.record() if r["n"] == n]

    def runs(self):
        p = self.path(".runs")
        if not os.path.exists(p):
            return 0
        with open(p) as fh:
            return len(fh.read().split())

    def run(self, *args, env=None, plan=None):
        r = subprocess.run([sys.executable, "-B", SCRIPT, plan or self.plan, *args],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=env or clean_env(),
                           cwd=tempfile.gettempdir())
        self.case.assertVerdictLast(r)
        return r


class Case(unittest.TestCase):

    def assertVerdictLast(self, r):
        """Every exit path that prints ends on its verdict: check-plan.py's
        `_says` reads the last `check-breaks:` line, and the first line of a
        run starts with the same name."""
        self.assertIn(r.returncode, (0, 1, 2), r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr, r.stderr)
        lines = [l for l in r.stdout.split("\n") if l.strip()]
        self.assertTrue(lines, "nothing printed")
        named = [l for l in lines if l.lstrip().startswith("check-breaks:")]
        self.assertTrue(named, r.stdout)
        if r.returncode == 1 and "no list of breaks yet" in r.stdout:
            self.assertEqual(len(named), 1, r.stdout)
            return
        self.assertEqual(lines[-1], named[-1],
                         "the last line printed must be the verdict:\n" + r.stdout)

    def verdict(self, r):
        return [l for l in r.stdout.split("\n") if l.strip()][-1]

    def assertForceCosted(self, r, repo, n):
        """A refusal on a file changed while it was broken says what `--force`
        throws away, to ask first, and the way that keeps the other write."""
        want = [f"    Its original bytes are in {repo.journal}; `check-breaks.py {repo.plan} "
                f"--restore --force` writes them back and discards whatever was written "
                f"to the file since. Ask the human before running it.",
                f"    To keep what was written since instead, undo break {n} in the file by "
                f"hand (the list shows the line as written and as broken), then delete "
                f"the journal."]
        out = r.stdout.split("\n")
        self.assertIn(want[0], out, r.stdout)
        self.assertEqual(out[out.index(want[0]) + 1], want[1], r.stdout)
        self.assertFalse([l for l in out if l.endswith("writes them back.")], r.stdout)

    def repo(self, **kw):
        return Repo(self, **kw)


# --------------------------------------------------------------- no list, control
class StartTests(Case):

    def test_no_list_prints_the_instructions_and_touches_nothing(self):
        repo = self.repo()
        before = repo.read("src/fee.py")
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertTrue(r.stdout.startswith("check-breaks: no list of breaks yet. Write "))
        self.assertIn("fee.breaks.txt", r.stdout.split("\n")[0])
        self.assertIn("What to list.", r.stdout)
        self.assertIn("as written:", r.stdout)
        flat = " ".join(r.stdout.split())
        self.assertIn("A run starts no new break after 8 minutes (`--minutes N` changes that) "
                      "and says which are left: give the call ten minutes, or run it in the "
                      "background. While it runs a file in the working tree is broken: until "
                      "it ends, start nothing else that builds or tests this checkout, and write "
                      "no file that the `build:` or `test:` commands read, a new test included.",
                      flat)
        self.assertIn(f"after {CB.DEFAULT_MINUTES:g} minutes", flat,
                      "the instructions name another default than the script's")
        self.assertEqual(repo.read("src/fee.py"), before)
        self.assertEqual(repo.runs(), 0, "nothing may run without a list")
        self.assertFalse(os.path.exists(repo.log))
        self.assertFalse(os.path.exists(repo.journal))
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertTrue(r.stdout.startswith("check-breaks: no list of breaks yet."))
        self.assertEqual(os.listdir(os.path.dirname(repo.plan)), ["fee.md"],
                         "a reader created a file")

    def test_tests_not_green_on_the_code_as_written_break_nothing(self):
        repo = self.repo(fee=FEE.replace("    return 5\n", "    return 6\n"))
        before = repo.read("src/fee.py")
        repo.breaks(header() + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not green on the code as written", self.verdict(r))
        self.assertIn("FAILED tests/test_fee.py::test_small_fee_is_flat", r.stdout)
        self.assertEqual(repo.read("src/fee.py"), before)
        self.assertEqual(repo.read(".seen"), before, "only the control may have run")
        self.assertEqual(repo.runs(), 1)
        self.assertFalse(os.path.exists(repo.journal))
        self.assertEqual(repo.record(), [])

    def test_a_failing_build_on_the_code_as_written_is_not_green_either(self):
        repo = self.repo(fee=FEE + "def broken(:\n")
        repo.breaks(header(build=True) + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not green on the code as written", self.verdict(r))
        self.assertEqual(repo.runs(), 0, "the tests do not run after a failed build")
        self.assertEqual(repo.record(), [])

    def test_the_first_line_names_the_list_the_shell_and_the_root(self):
        """`--verify` runs nothing, so its first line names no shell."""
        repo = self.repo()
        repo.breaks(header() + NOTICED_1)
        for args, how in (((), "; commands run with "), (("--verify",), "; read only, ")):
            first = repo.run(*args).stdout.split("\n")[0]
            self.assertTrue(first.startswith("check-breaks: 1 break in "), first)
            self.assertIn("fee.breaks.txt", first)
            self.assertIn(how, first)
            self.assertIn(os.path.normcase(os.path.realpath(repo.dir)),
                          os.path.normcase(os.path.realpath(first.rsplit(" from ", 1)[1])))
        self.assertNotIn("commands run with", first)

    def test_a_list_naming_no_break_is_not_a_pass(self):
        repo = self.repo()
        repo.breaks(header())
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("0 breaks", self.verdict(r))
        self.assertEqual(repo.runs(), 0)


# --------------------------------------------------------------- noticed, bytes
class NoticedTests(Case):

    def test_a_break_a_plan_test_notices_is_answered_and_the_file_comes_back(self):
        repo = self.repo()
        before = repo.read("src/fee.py")
        repo.breaks(header() + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        rec = repo.record()
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0]["outcome"], "noticed")
        self.assertEqual(rec[0]["by"], ["test_fee_rejects_zero"])
        for key in ("n", "title", "outcome", "by", "seconds", "entry", "at"):
            self.assertIn(key, rec[0])
        self.assertEqual(repo.read(".seen"), before.replace(b"amount <= 0", b"amount < 0"),
                         "the break's run saw the broken file")
        self.assertEqual(repo.read("src/fee.py"), before)
        self.assertFalse(os.path.exists(repo.journal))
        self.assertIn("by: test_fee_rejects_zero", r.stdout)
        self.assertEqual(self.verdict(r),
                         "check-breaks: 1 break: 1 noticed. Every break is answered.")
        self.assertNotIn("What each open break needs", r.stdout)

    def test_a_preservation_pin_counts_as_a_named_test(self):
        repo = self.repo()
        repo.breaks(header() + entry(1, "a small fee is flat", "    return 5", "    return 50"))
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.record()[0]["by"], ["test_small_fee_is_flat"])

    def test_a_currently_prefixed_name_the_plan_gives_still_counts(self):
        """check-redstate keeps `currently_` names out of the red-state set,
        but they are still tests the plan names, and they can notice a break."""
        repo = self.repo(plan=PLAN.replace("- test_fee_rejects_zero",
                                           "- currently_fee_rejects_zero"),
                         runner=RUNNER.replace('"test_fee_rejects_zero"',
                                               '"currently_fee_rejects_zero"'))
        repo.breaks(header() + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.record()[0]["by"], ["currently_fee_rejects_zero"])

    def test_a_list_saved_with_a_bom_reads(self):
        repo = self.repo()
        with open(repo.list, "wb") as fh:
            fh.write(b"\xef\xbb\xbf" + (header() + NOTICED_1).encode("utf-8"))
        self.assertEqual(repo.run().returncode, 0)

    def test_every_named_test_that_failed_is_in_by(self):
        repo = self.repo()
        repo.breaks(header() + entry(1, "only amounts up to zero are refused",
                                     "    if amount <= 0:", "    if amount <= 5000:"))
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(sorted(repo.record()[0]["by"]),
                         ["test_fee_is_one_percent_from_1000", "test_small_fee_is_flat"])

    def _identity(self, original, expect_seen):
        repo = self.repo(fee=original)
        repo.breaks(header() + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.record()[0]["outcome"], "noticed", r.stdout)
        self.assertEqual(repo.read(".seen"), expect_seen)
        self.assertEqual(repo.read("src/fee.py"), original, "not byte for byte")
        return repo

    def test_a_crlf_file_is_matched_in_crlf_and_comes_back_identical(self):
        crlf = FEE.replace("\n", "\r\n").encode("utf-8")
        self._identity(crlf, crlf.replace(b"amount <= 0", b"amount < 0"))

    def test_a_file_with_a_bom_comes_back_identical(self):
        bom = b"\xef\xbb\xbf" + FEE.encode("utf-8")
        self._identity(bom, bom.replace(b"amount <= 0", b"amount < 0"))

    def test_mixed_line_endings_elsewhere_survive(self):
        lines = FEE.split("\n")
        mixed = ("\r\n".join(lines[:4]) + "\r\n" + "\n".join(lines[4:])).encode("utf-8")
        self.assertIn(b"\r\n", mixed)
        self._identity(mixed, mixed.replace(b"amount <= 0", b"amount < 0"))

    def test_a_file_without_a_final_newline_comes_back_identical(self):
        bare = FEE.rstrip("\n").encode("utf-8")
        repo = self.repo(fee=bare)
        repo.breaks(header() + entry(1, "a refund is negative", "    return -amount",
                                     "    return amount"))
        repo.run()
        self.assertEqual(repo.read(".seen"), bare[:-len(b"-amount")] + b"amount")
        self.assertEqual(repo.read("src/fee.py"), bare)

    def test_a_one_line_break_in_a_crlf_file_is_found_once_not_twice(self):
        crlf = FEE.replace("\n", "\r\n").encode("utf-8")
        repo = self.repo(fee=crlf)
        repo.breaks(header() + entry(1, "a small fee is flat", "    return 5", "    return 50"))
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.record()[0]["outcome"], "noticed")
        self.assertEqual(repo.read("src/fee.py"), crlf)

    def test_a_multi_line_replacement_takes_the_line_ending_of_the_match(self):
        crlf = FEE.replace("\n", "\r\n").encode("utf-8")
        repo = self.repo(fee=crlf)
        repo.breaks(header() + entry(1, "a small fee is flat", "    return 5",
                                     "    pass\n    return 50"))
        repo.run()
        self.assertEqual(repo.read(".seen"),
                         crlf.replace(b"    return 5\r\n", b"    pass\r\n    return 50\r\n"))
        self.assertEqual(repo.read("src/fee.py"), crlf)


# --------------------------------------------------------------- quiet and answers
class AnswerTests(Case):

    def test_a_quiet_break_is_open_and_says_what_it_needs(self):
        repo = self.repo()
        repo.breaks(header() + QUIET_1)
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(repo.record()[0]["outcome"], "quiet")
        self.assertIn("What each open break needs:", r.stdout)
        self.assertIn("quiet (1): No test failed.", r.stdout)
        self.assertIn("a test is missing: write it through `ctdd-tests`, in a test file the "
                      "plan already names, add `test added: <its name>` under the break",
                      r.stdout)
        self.assertNotIn("The run failed and no test", r.stdout)
        self.assertEqual(self.verdict(r), "check-breaks: 1 break: 1 open (1 quiet). "
                                          "Not every break is answered.")

    def test_nothing_can_notice_answers_a_quiet_break_without_a_new_run(self):
        repo = self.repo()
        repo.breaks(header() + QUIET_1)
        repo.run()
        runs, lines = repo.runs(), len(repo.record())
        repo.breaks(header() + QUIET_1.rstrip("\n") +
                    "\nnothing can notice: the message is logged nowhere and shown to no one\n")
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.runs(), runs, "an answered break must not run again")
        self.assertEqual(len(repo.record()), lines)
        self.assertIn("1 answered as nothing can notice", self.verdict(r))
        self.assertIn("nothing can notice: the message is logged nowhere", r.stdout)

    def test_a_reason_under_fifteen_characters_does_not_answer(self):
        repo = self.repo()
        repo.breaks(header() + QUIET_1.rstrip("\n") + "\nnothing can notice: unused text\n")
        repo.run()
        repo.breaks(header() + QUIET_1.rstrip("\n") + "\nnothing can notice: too short\n")
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("needs a reason of at least 15", r.stdout)
        repo.breaks(header() + QUIET_1.rstrip("\n") + "\nnothing can notice: fourteen chars\n")
        self.assertEqual(repo.run("--verify").returncode, 1, "14 characters")
        repo.breaks(header() + QUIET_1.rstrip("\n") + "\nnothing can notice: fifteen chars!!\n")
        self.assertEqual(repo.run("--verify").returncode, 0, "15 characters")

    # A limit nothing tests, which the human read at the gate and approved.
    GAPS = PLAN + ("\n## Known gaps\n\n- The wording of the refusal is **not pinned** by a test:"
                   "\n  a copy edit\n  would break it.\n- A second gap.\n\n## Assumptions\n\n"
                   "- The refusal goes to a person.\n")

    def gap(self, words, plan=None):
        """A quiet break answered with `known gap: <words>`: the repository, and
        what a second run printed."""
        repo = self.repo(plan=self.GAPS if plan is None else plan)
        repo.breaks(header() + QUIET_1)
        self.assertEqual(repo.run().returncode, 1)
        repo.breaks(header() + QUIET_1.rstrip("\n") + f"\nknown gap: {words}\n")
        return repo, repo.run("--verify")

    def test_a_gap_the_plan_names_answers_a_quiet_break_without_a_test(self):
        """The human had approved a plan whose known gaps said a limit is not
        tested. The break check then had a test of it written without asking
        them, since a test, a hang and `nothing can notice` were its only
        answers, and the last was not true."""
        words = "the wording of the refusal is not pinned by a test"
        repo, r = self.gap(words)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.verdict(r), "check-breaks: 1 break: 1 left to a known gap. "
                                          "Every break is answered.")
        self.assertIn(f"         known gap: {words}", r.stdout.split("\n"))
        runs, lines = repo.runs(), len(repo.record())
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.runs(), runs, "an answered break must not run again")
        self.assertEqual(len(repo.record()), lines)

    def test_a_gap_is_matched_across_lines_marks_and_letter_case(self):
        for words in ("NOT pinned by a test: a copy edit would break it.",
                      "`not pinned by a test: a copy edit`", '"The wording of the refusal"'):
            with self.subTest(words):
                self.assertEqual(self.gap(words)[1].returncode, 0)

    def test_words_that_are_not_in_the_known_gaps_do_not_answer(self):
        """The quote is what ties the answer to something the human approved: a
        gap the plan does not name, and words from another section, are the
        agent's own say."""
        not_there = ("`known gap:` answers this break only with words copied from the plan's "
                     "`Known gaps`, and these are not in it")
        for words, plan, said in (
                ("the wording of the refusal is untested", None, not_there),
                ("the refusal goes to a person", None, not_there),
                ("the wording of the refusal is not pinned by a test", PLAN,
                 "the plan names no known gap, so `known gap:` answers nothing here"),
                ("none: the caller contract is covered",
                 PLAN + "\n## Known gaps\n\nnone: the caller contract is covered\n",
                 "the plan names no known gap, so `known gap:` answers nothing here"),
                ("none \u2014 the caller contract is covered",
                 PLAN + "\n**Known gaps:** none \u2014 the caller contract is covered\n",
                 "the plan names no known gap, so `known gap:` answers nothing here"),
                # Written after the approval, where the revision does not move.
                ("the wording of the refusal is not pinned by a test",
                 PLAN + "\n## Intended change\n\n| File | Intended change |\n\n## Known gaps\n"
                 "\n- The wording of the refusal is not pinned by a test.\n",
                 "the plan names no known gap, so `known gap:` answers nothing here"),
                ("the wording of the refusal is not pinned by a test",
                 PLAN + "\n```\n## Known gaps\n- The wording of the refusal is not pinned by a "
                 "test.\n```\n",
                 "the plan names no known gap, so `known gap:` answers nothing here"),
                ("a second gap", None,
                 "`known gap:` needs at least 15 characters of the plan's own words; this does "
                 "not answer the break")):
            with self.subTest(words):
                _repo, r = self.gap(words, plan)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("         " + said, r.stdout.split("\n"))
                self.assertEqual(self.verdict(r), "check-breaks: 1 break: 1 open (1 quiet). "
                                                  "Not every break is answered.")

    def test_a_gap_may_open_with_the_word_none(self):
        """`none: <why>` says there is no gap; `None of the tests ...` is one."""
        plan = PLAN + "\n## Known gaps\n\n- None of the tests reads the wording of the refusal.\n"
        self.assertEqual(self.gap("none of the tests reads the wording", plan)[1].returncode, 0)

    def test_what_says_that_there_is_no_gap_is_left_out_of_the_gaps(self):
        """An entry that says `none` is left out, whatever the words for it and
        whatever its reason; an entry beside it, or one that opens with the
        word and goes on to name a gap, is one the human read as a gap."""
        spec = importlib.util.spec_from_file_location(
            "check_plan_gaps", str(HERE / "check-plan.py"))
        plan_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(plan_module)
        for said in ("none", "None.", "- none", "**None** - all covered", "`none`", "_none_",
                     "N/A \u2014 the caller contract is covered", "nothing: all is covered",
                     "none known \u2014 the caller contract is covered",
                     "none identified, all is covered", "No known gaps: all is covered",
                     "(none) \u2014 all is covered", "1. none \u2014 all is covered",
                     "none (the caller contract is covered)", "none \u2014 the caller contract\n"
                     "  is covered by the suite", ""):
            for plan in (f"## Known gaps\n\n{said}\n", f"**Known gaps:** {said}\n"):
                self.assertIsNone(plan_module.known_gaps(plan), plan)
        real = "- The wording is not pinned by a test."
        for opening in ("- none, for the endpoint", "none \u2014 all covered", "None."):
            kept = plan_module.known_gaps(f"## Known gaps\n\n{opening}\n{real}\n"
                                          if opening.startswith("-") else
                                          f"## Known gaps\n\n{opening}\n\n{real}\n")
            self.assertIn(real, kept)
            self.assertNotIn(opening, kept)
        # A paragraph of its own is an entry too, with no bullet to mark it.
        self.assertIn("The wording is not", plan_module.known_gaps(
            "## Known gaps\n\nNone.\n\nThe wording is not pinned by a test.\n") or "")
        for gap in ("None, except that the wording is not pinned by a test.",
                    "none \u2014 apart from this: the wording is not pinned",
                    "None, but the wording is not pinned by a test.",
                    "- `None` (the default of the status) is not covered by a test.",
                    "- None-default statuses are untested.", "Nothing reads the wording."):
            self.assertIn(gap, plan_module.known_gaps(f"## Known gaps\n\n{gap}\n") or "", gap)

    def test_a_plan_nobody_can_read_names_no_gap(self):
        e = CB.parse_list(header() + QUIET_1.rstrip("\n") + "\nknown gap: a gap long enough\n")[1][0]
        CB.read_gaps([e], os.path.join(tempfile.gettempdir(), "no-such-plan-670.md"))
        self.assertIsNone(e.gap_words)
        self.assertIsNone(e.known_gap())

    def test_a_gap_answers_only_a_break_no_test_noticed(self):
        """A run that failed for a reason nobody read is not a known gap."""
        repo = self.repo(plan=self.GAPS)
        repo.breaks(header() + entry(1, "a refund is negative", "    return -amount",
                                     "    return amount").rstrip("\n")
                    + "\nknown gap: the wording of the refusal is not pinned by a test\n")
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("1 open (1 unclear)", self.verdict(r))

    def test_a_quiet_break_is_sent_to_the_known_gaps_before_a_test_is_written(self):
        said = CB.NEEDS["quiet"]
        gap = ("Where the plan's `Known gaps` already says that this goes untested, the human "
               "approved it: write no test, and add `known gap: <the words, copied from there>` "
               "under the break.")
        self.assertIn(gap, said)
        self.assertLess(said.index(gap), said.index("a test is missing"))

    def test_test_added_stays_open_until_a_run_shows_it_failing(self):
        repo = self.repo()
        repo.breaks(header() + QUIET_1)
        repo.run()
        added = QUIET_1.rstrip("\n") + "\ntest added: test_fee_message_names_the_rule\n"
        repo.breaks(header() + added)
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 1, "naming a test is not a run that shows it fail")
        repo.write("tests/run.py", RUNNER.replace(
            "# EXTRA", 'TESTS["test_fee_message_names_the_rule"] = '
                       'lambda: message() == "amount must be positive"'))
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        last = repo.lines_for(1)[-1]
        self.assertEqual(last["outcome"], "noticed")
        self.assertIn("test_fee_message_names_the_rule", last["by"])
        self.assertIn("seen failing under the break", r.stdout)

    def test_noticed_by_another_test_after_a_quiet_run_does_not_answer_test_added(self):
        repo = self.repo()
        repo.breaks(header() + QUIET_1)
        repo.run()
        repo.write("tests/run.py", RUNNER.replace(
            '"test_small_fee_is_flat": lambda: fee(10) == 5,',
            '"test_small_fee_is_flat": lambda: fee(10) == 5 and '
            'message() == "amount must be positive",'))
        repo.breaks(header() + QUIET_1.rstrip("\n") +
                    "\ntest added: test_fee_message_names_the_rule\n")
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(repo.lines_for(1)[-1]["by"], ["test_small_fee_is_flat"])
        self.assertIn("added test not seen failing", self.verdict(r))

    def test_test_added_on_a_break_that_was_never_quiet_does_not_block(self):
        repo = self.repo()
        repo.breaks(header() + NOTICED_1.rstrip("\n") + "\ntest added: test_never_written\n")
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_an_added_test_the_limit_cut_off_is_told_to_end_by_itself(self):
        """A test added for a wait with no limit waited past the command's own
        limit. The run was stopped before the test could fail, and the report
        said only that it had not been seen failing."""
        repo = self.repo()
        slow = entry(1, "the slow path is off", "SLOW = False", "SLOW = True")
        repo.breaks(header() + slow.rstrip("\n") + "\ntest added: test_it_ends\n")
        e = CB.parse_list(header() + slow)[1][0]
        with open(repo.log, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps({"n": 1, "entry": CB.entry_hash(e), "outcome": "quiet"}) + "\n")
        r = repo.run(env=clean_env(**{CB.FLOOR_ENV: "1"}))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("added test not seen failing", self.verdict(r))
        lines = r.stdout.split("\n")
        at = lines.index("         test added: test_it_ends has not been seen failing under this "
                         "break")
        self.assertRegex(lines[at - 1], r"^         `.*` was stopped after \d+s; a hang counts as "
                                        r"noticed, not as a test that failed$")
        self.assertEqual("         the run was stopped, so its output does not count: something "
                         "waits past that limit under this break. Where it is the test, give what "
                         "it waits for a shorter limit of its own", lines[at + 1])
        # Not said where the run ended and the test was simply not among those that failed.
        repo.write("tests/run.py", "import sys\nprint('FAILED tests/t.py::test_small_fee_is_flat "
                                   "- assert')\nsys.exit('SLOW = True' in "
                                   "open('src/fee.py').read())\n")
        r = repo.run()
        self.assertIn("added test not seen failing", self.verdict(r))
        self.assertNotIn("the run was stopped, so", r.stdout)

    def test_an_answer_line_does_not_change_the_entry_hash(self):
        e1 = CB.parse_list(header() + NOTICED_1)[1][0]
        e2 = CB.parse_list(header() + NOTICED_1.rstrip("\n") +
                           "\nnoticed by: some_test\ntest added: t\n"
                           "known gap: the words of a gap\n"
                           "nothing can notice: a long enough reason\n")[1][0]
        self.assertEqual(CB.entry_hash(e1), CB.entry_hash(e2))
        e3 = CB.parse_list(header() + NOTICED_1.replace("amount < 0", "amount < 1"))[1][0]
        self.assertNotEqual(CB.entry_hash(e1), CB.entry_hash(e3))


# --------------------------------------------------------------- answered, then the code moved
class RecheckTests(Case):

    def test_an_answered_break_whose_code_changed_is_open_again(self):
        repo = self.repo()
        repo.breaks(header() + NOTICED_1)
        self.assertEqual(repo.run().returncode, 0)
        repo.write("src/fee.py", FEE.replace("amount <= 0", "amount < 1"))
        runs = repo.runs()
        for args in (("--verify",), (), ("--verify",)):
            r = repo.run(*args)
            self.assertEqual(r.returncode, 1, (args, r.stdout))
            self.assertEqual(self.verdict(r), "check-breaks: 1 break: 1 open (1 invalid). "
                                              "Not every break is answered. " + CB.MOVED)
            self.assertIn("1. invalid", r.stdout)
            self.assertIn("`as written` is found 0 times in `src/fee.py`", r.stdout)
            self.assertIn("the code changed since this break was answered", r.stdout, args)
            self.assertNotIn("by: test_fee_rejects_zero", r.stdout)
            self.assertIn("invalid (1): Correct the entry", r.stdout)
        self.assertEqual([x["outcome"] for x in repo.record()], ["noticed", "invalid"],
                         "the default run chooses it, as it would any open break")
        self.assertEqual(repo.runs(), runs, "an entry that cannot apply runs nothing")

    def test_the_verdict_says_so_only_when_every_open_break_had_an_answer(self):
        """`check-plan.py --next` reads that sentence: for a change already
        handed over it means that the code moved on, not that the check is
        unfinished. One break never answered, or one the list got wrong, and
        the check is unfinished."""
        self.assertEqual("The code changed since each open one was answered.", CB.MOVED)
        refund = entry(2, "small fees are flat", "return 5", "return 6")
        repo = self.repo()
        repo.breaks(header() + NOTICED_1 + refund)
        self.assertEqual(repo.run().returncode, 0)
        moved = FEE.replace("amount <= 0", "amount < 1")
        repo.write("src/fee.py", moved)
        r = repo.run("--verify")
        self.assertEqual(self.verdict(r), "check-breaks: 2 breaks: 1 noticed, 1 open (1 invalid). "
                                          "Not every break is answered. " + CB.MOVED)
        for extra in (entry(3, "never run", "RATE_NOTE", "RATE_NOTE_2"),
                      entry(3, "never there", "no such text", "nothing")):
            repo.breaks(header() + NOTICED_1 + refund + extra)
            self.assertNotIn(CB.MOVED, repo.run("--verify").stdout)

    def test_a_gap_that_answered_reads_as_answered_when_the_code_moves(self):
        repo = self.repo(plan=AnswerTests.GAPS)
        repo.breaks(header() + QUIET_1.rstrip("\n")
                    + "\nknown gap: the wording of the refusal is not pinned by a test\n")
        self.assertEqual(repo.run().returncode, 0)
        repo.write("src/fee.py", FEE.replace('"amount must be positive"', '"above zero, please"'))
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertTrue(self.verdict(r).endswith(CB.MOVED), r.stdout)

    def test_no_answer_is_shown_under_it_and_a_fault_in_the_entry_is_not_the_code(self):
        repo = self.repo()
        answered = (QUIET_1.rstrip("\n")
                    + "\nnothing can notice: the message is logged nowhere and shown to no one\n")
        repo.breaks(header() + answered)
        self.assertEqual(repo.run().returncode, 0)
        repo.write("src/fee.py", FEE.replace('"amount must be positive"',
                                             '"amount must be above zero"'))
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("the code changed since this break was answered", r.stdout)
        self.assertNotIn("nothing can notice: the message is logged nowhere", r.stdout)
        repo.write("src/fee.py", FEE)
        self.assertEqual(repo.run("--verify").returncode, 0, "the code is back, so is the answer")
        repo.breaks(header() + answered.replace("file: src/fee.py\n",
                                                "file: src/fee.py\nfile: tests/run.py\n"))
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("the entry has two `file:` lines", r.stdout)
        self.assertNotIn("the code changed since this break was answered", r.stdout,
                         "the entry is at fault, not the code")


# --------------------------------------------------------------- unclear, build
class UnclearTests(Case):

    REFUND = entry(1, "a refund is negative", "    return -amount", "    return amount")

    def test_a_failure_no_named_test_explains_is_unclear_with_its_tail(self):
        repo = self.repo()
        repo.breaks(header() + self.REFUND)
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        last = repo.record()[0]
        self.assertEqual(last["outcome"], "unclear")
        self.assertTrue(any("test_refund_is_negative" in l for l in last["tail"]))
        self.assertIn("| FAILED tests/test_fee.py::test_refund_is_negative", r.stdout)
        self.assertIn("unclear (1): The run failed and no test this plan names", r.stdout)

    def test_noticed_by_resolves_an_unclear_break(self):
        repo = self.repo()
        repo.breaks(header() + self.REFUND)
        repo.run()
        repo.breaks(header() + self.REFUND.rstrip("\n") +
                    "\nnoticed by: test_refund_is_negative\n")
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.lines_for(1)[-1]["by"], ["test_refund_is_negative"])

    def test_with_a_passing_build_the_same_failure_is_noticed(self):
        repo = self.repo()
        repo.breaks(header(build=True) + self.REFUND)
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        last = repo.record()[0]
        self.assertEqual(last["outcome"], "noticed")
        self.assertTrue(any("test_refund_is_negative" in l for l in last["by"]), last)
        self.assertFalse(any("passed" in l for l in last["by"]),
                         "a summary line is not a failure line")

    def test_a_break_that_does_not_build_runs_no_test(self):
        repo = self.repo()
        repo.breaks(header(build=True) + entry(1, "a small fee is flat", "    return 5",
                                               "    return 5 +"))
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(repo.record()[0]["outcome"], "does not build")
        self.assertEqual(repo.runs(), 1, "only the control may have run the tests")
        self.assertIn("does not build (1): Change the break", r.stdout)
        self.assertIn("| build failed:", r.stdout)

    def test_without_a_build_line_a_syntax_error_is_unclear(self):
        repo = self.repo()
        repo.breaks(header() + entry(1, "a small fee is flat", "    return 5",
                                     "    return 5 +"))
        repo.run()
        self.assertEqual(repo.record()[0]["outcome"], "unclear")

    def test_three_quiet_breaks_ask_whether_the_tests_ran_at_all(self):
        repo = self.repo()
        repo.breaks(header() + entry(1, "one", '"amount must', '"amount should')
                    + entry(2, "two", 'be positive"', 'be big"')
                    + entry(3, "three", '"one percent"', '"two percent"'))
        r = repo.run()
        self.assertIn("No break was noticed. Check that the `test:` commands", r.stdout)
        repo.breaks(header() + entry(1, "one", '"amount must', '"amount should')
                    + entry(2, "two", 'be positive"', 'be big"'))
        r = repo.run("--again")
        self.assertNotIn("No break was noticed", r.stdout, "two is not three")


# --------------------------------------------------------------- invalid entries
class InvalidTests(Case):

    def test_every_invalid_entry_is_reported_and_never_applied(self):
        repo = self.repo()
        before = repo.read("src/fee.py")
        absolute = repo.path("src/fee.py").replace("\\", "/")
        cases = [
            entry(1, "zero", "    if amount <= 1:", "x"),
            entry(2, "twice", "(amount):", "(amount, x):"),
            entry(3, "same", "    return 5", "    return 5"),
            entry(4, "missing file", "x", "y", file="src/nope.py"),
            entry(5, "escapes", "x", "y", file="../outside.py"),
            entry(6, "absolute", "    return 5", "    return 6", file=absolute),
            entry(7, "directory", "x", "y", file="src"),
            "## 8. no broken block\nfile: src/fee.py\nas written:\n```\n    return 5\n```\n\n",
            "## 9. inline text\nfile: src/fee.py\nas written:\n```\n    return 5\n```\n"
            "broken: return 6\n\n",
            entry(10, "empty", "", "x"),
            "## 11. no file\nas written:\n```\n    return 5\n```\nbroken:\n```\nx\n```\n\n",
            "## 12. no as-written block\nfile: src/fee.py\nbroken:\n```\nx\n```\n\n",
        ]
        repo.breaks(header() + "".join(cases))
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(repo.read("src/fee.py"), before)
        self.assertEqual(repo.runs(), 0, "no valid break, so not even the control runs")
        self.assertFalse(os.path.exists(repo.journal))
        out = r.stdout
        for needle in ("found 0 times", "found 2 times", "are the same text",
                       "`src/nope.py` does not exist", "leaves the repository root",
                       "is an absolute path", "`src` is a directory",
                       "has no `broken` block", "`broken:` is not followed by a fenced block",
                       "the `as written` block is empty", "has no `file:` line",
                       "has no `as written` block"):
            self.assertIn(needle, out)
        self.assertEqual({r["outcome"] for r in repo.record()}, {"invalid"})
        self.assertEqual(len(repo.record()), len(cases))
        self.assertIn(f"{len(cases)} open ({len(cases)} invalid)", self.verdict(r))

    def test_an_invalid_entry_beside_a_valid_one_does_not_stop_it(self):
        repo = self.repo()
        repo.breaks(header() + entry(1, "zero", "nowhere", "x") + entry(2, "z", ZERO_AW, ZERO_BR))
        r = repo.run()
        self.assertEqual([x["outcome"] for x in repo.record()], ["invalid", "noticed"])
        self.assertEqual(r.returncode, 1)

    def test_overlapping_occurrences_count_twice(self):
        repo = self.repo(fee=FEE + "\nSEP = '==='\n")
        repo.breaks(header() + entry(1, "overlap", "==", "!="))
        r = repo.run("--verify")
        self.assertIn("found 2 times", r.stdout)

    def _list_error(self, text, needle):
        repo = self.repo()
        repo.breaks(text)
        r = repo.run()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("cannot be read", self.verdict(r))
        self.assertIn(needle, self.verdict(r))
        self.assertEqual(repo.runs(), 0)
        return r

    def test_duplicate_numbers_are_a_list_error(self):
        self._list_error(header() + NOTICED_1 + NOTICED_1.replace("## 1.", "## 1."),
                         "break 1 is numbered twice")

    def test_an_unknown_header_line_is_named(self):
        self._list_error("test: x\nrunner: pytest\n\n" + NOTICED_1, "`runner: pytest`")

    def test_a_list_without_a_test_line_is_an_error(self):
        self._list_error(SHELL_PIN + "\n\n" + NOTICED_1, "no `test:` line")

    def test_an_unclosed_fence_is_an_error_not_an_end_of_file(self):
        self._list_error(header() + "## 1. t\nfile: src/fee.py\nas written:\n```\nx\n",
                         "never closed")

    def test_a_heading_that_is_not_numbered_is_an_error(self):
        self._list_error(header() + "## Notes\n", "is not `## <number>. <title>`")

    def test_a_second_build_line_is_an_error(self):
        self._list_error(header(build=True) + f"build: {Q} tests/build.py\n\n" + NOTICED_1,
                         "a second `build:` line")

    def test_break_zero_is_an_error(self):
        self._list_error(header() + NOTICED_1.replace("## 1.", "## 0."), "positive")

    def test_a_break_number_thousands_of_digits_long_is_a_list_error(self):
        """Newer Pythons refuse to read an int that long. It is a malformed
        heading, said as one, and never a traceback."""
        digits = "9" * 5000
        repo = self.repo()
        repo.breaks(header() + NOTICED_1.replace("## 1.", f"## {digits}."))
        for args in ((), ("--verify",)):
            r = repo.run(*args)
            self.assertEqual(r.returncode, 2, (args, r.stdout))
            self.assertIn("cannot be read: line 4: `## 999", self.verdict(r))
            self.assertIn("has a break number of 5000 digits", self.verdict(r))
            self.assertLess(len(self.verdict(r)), 400, "the number was not cut down")
        self.assertEqual(repo.runs(), 0)
        self.assertFalse(os.path.exists(repo.journal))

    def test_a_break_number_of_nine_digits_reads_and_of_ten_does_not(self):
        nine = CB.parse_list(header() + NOTICED_1.replace("## 1.", "## 123456789."))[1]
        self.assertEqual([e.n for e in nine], [123456789])
        with self.assertRaises(CB.ListError) as ctx:
            CB.parse_list(header() + NOTICED_1.replace("## 1.", "## 1234567890."))
        self.assertIn("10 digits", str(ctx.exception))

    def test_two_blocks_or_two_files_in_one_entry_are_invalid(self):
        repo = self.repo()
        repo.breaks(header()
                    + NOTICED_1.rstrip("\n") + "\nas written:\n```\n    return 5\n```\n\n"
                    + entry(2, "two files", "    return 5", "    return 50").replace(
                        "file: src/fee.py\n", "file: src/fee.py\nfile: tests/run.py\n"))
        r = repo.run()
        self.assertIn("the entry has two `as written` blocks", r.stdout)
        self.assertIn("the entry has two `file:` lines", r.stdout)
        self.assertEqual(repo.runs(), 0)

    def test_a_fenced_block_no_label_claims_is_prose(self):
        text = (header() + NOTICED_1.rstrip("\n")
                + "\nA note:\n```\n## 2. not a break\nfile: tests/run.py\n```\n")
        entries = CB.parse_list(text)[1]
        self.assertEqual([e.n for e in entries], [1])
        self.assertEqual(entries[0].file, "src/fee.py")
        self.assertEqual(entries[0].problems, [])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root writes read-only files")
    def test_a_file_that_cannot_be_written_is_invalid_and_left_alone(self):
        repo = self.repo()
        repo.breaks(header() + NOTICED_1)
        os.chmod(repo.path("src/fee.py"), stat.S_IREAD)
        self.addCleanup(os.chmod, repo.path("src/fee.py"), stat.S_IWRITE | stat.S_IREAD)
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("the break could not be applied", r.stdout)
        self.assertEqual(repo.record()[0]["outcome"], "invalid")
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        self.assertFalse(os.path.exists(repo.journal))


# --------------------------------------------------------------- fences
class FenceTests(Case):

    def test_a_longer_fence_carries_three_backticks_verbatim(self):
        doc = FEE + '\nHELP = """\n```\nfee(1000)\n```\n"""\n'
        repo = self.repo(fee=doc)
        aw = "```\nfee(1000)\n```"
        repo.breaks(header() + entry(1, "the example", aw, "fee(2000)", fence="````"))
        parsed = CB.parse_list(header() + entry(1, "t", aw, "x", fence="````"))[1][0]
        self.assertEqual(parsed.as_written, aw)
        self.assertEqual(parsed.broken, "x")
        repo.run()
        self.assertEqual(repo.read(".seen"), doc.replace(aw, "fee(2000)").encode("utf-8"))
        self.assertEqual(repo.read("src/fee.py"), doc.encode("utf-8"))

    def test_an_empty_broken_block_removes_the_text(self):
        repo = self.repo()
        aw = "    if amount >= 1000:\n        return amount // 100\n"
        text = (header() + "## 1. large amounts pay a percentage\nfile: src/fee.py\n"
                "as written:\n```\n" + aw + "```\nbroken:\n```\n```\n")
        self.assertEqual(CB.parse_list(text)[1][0].broken, "")
        repo.breaks(text)
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.read(".seen"), FEE.replace(aw.rstrip("\n"), "").encode("utf-8"))
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))

    def test_a_crlf_list_is_read_as_lf_text(self):
        parsed = CB.parse_list((header() + NOTICED_1).replace("\n", "\r\n"))[1][0]
        self.assertEqual(parsed.as_written, ZERO_AW)
        self.assertEqual(parsed.broken, ZERO_BR)


# --------------------------------------------------------------- time
class TimeTests(Case):

    def test_a_break_that_hangs_is_timed_out_and_its_process_is_gone(self):
        repo = self.repo()
        repo.breaks(header() + entry(1, "the slow path is off", "SLOW = False", "SLOW = True"))
        start = time.monotonic()
        r = repo.run(env=clean_env(**{CB.FLOOR_ENV: "1"}))
        self.assertLess(time.monotonic() - start, 30, "the runner sleeps 60s if not stopped")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.record()[0]["outcome"], "timed out")
        self.assertIn("1 timed out", self.verdict(r))
        self.assertIn("a hang counts as noticed", r.stdout)
        with open(repo.path(".pid")) as fh:
            pid = int(fh.read())
        for _ in range(50):
            if not alive(pid):
                break
            time.sleep(0.1)
        self.assertFalse(alive(pid), "the runner outlived its timeout")
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))

    def test_minutes_stop_new_breaks_and_the_next_run_carries_on(self):
        repo = self.repo()
        repo.breaks(header() + NOTICED_1
                    + entry(2, "a small fee is flat", "    return 5", "    return 50")
                    + entry(3, "a refund is negative", "    return -amount",
                            "    return amount", extra="noticed by: test_refund_is_negative"))
        r = repo.run("--minutes", "0")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual([x["n"] for x in repo.record()], [1])
        self.assertIn("2 not tried", self.verdict(r))
        self.assertIn("not tried (2, 3): Run this again", r.stdout)
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual([x["n"] for x in repo.record()], [1, 2, 3],
                         "break 1 was answered and must not run again")

    def test_an_invalid_entry_is_recorded_whatever_the_clock(self):
        repo = self.repo()
        repo.breaks(header() + NOTICED_1 + entry(2, "small", "    return 5", "    return 50")
                    + entry(3, "nowhere", "not in the file", "x"))
        r = repo.run("--minutes", "0")
        self.assertEqual([(x["n"], x["outcome"]) for x in repo.record()],
                         [(1, "noticed"), (3, "invalid")])
        self.assertIn("not tried (2)", r.stdout)

    def test_a_same_size_break_cannot_leave_stale_bytecode_behind(self):
        repo = self.repo()
        repo.breaks(header(tests=[f"{Q} tests/run_import.py"])
                    + entry(1, "large amounts pay a percentage",
                            "    if amount >= 1000:", "    if amount <= 1000:"))
        r = repo.run()
        self.assertEqual(repo.record()[0]["outcome"], "noticed", r.stdout)
        after = subprocess.run([sys.executable, "tests/run_import.py"], cwd=repo.dir,
                               capture_output=True, text=True, env=clean_env())
        self.assertEqual(after.returncode, 0,
                         "the restored source ran as the broken bytecode:\n" + after.stdout)

    def test_breaks_of_one_size_each_run_their_own_code(self):
        """Each break adds one byte. Within one second, a break would be read
        from the bytecode of the one before it: same mtime second, same size."""
        repo = self.repo()
        repo.breaks(header(tests=[f"{Q} tests/run_import.py"])
                    + entry(1, "a small fee is flat", "    return 5", "    return 55")
                    + entry(2, "large amounts pay a percentage",
                            "    if amount >= 1000:", "    if amount >= 10000:")
                    + entry(3, "a zero amount is refused",
                            "    if amount <= 0:", "    if amount <= -1:"))
        r = repo.run()
        self.assertEqual([x["by"] for x in repo.record()],
                         [["test_small_fee_is_flat"], ["test_fee_is_one_percent_from_1000"],
                          ["test_fee_rejects_zero"]],
                         "a break ran the bytecode of the one before it:\n" + r.stdout)


# --------------------------------------------------------------- selection
class SelectionTests(Case):

    def setUp(self):
        self.r = self.repo()
        self.r.breaks(header() + NOTICED_1
                      + entry(2, "a small fee is flat", "    return 5", "    return 50"))

    def test_verify_runs_nothing(self):
        r = self.r.run("--verify")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.r.runs(), 0)
        self.assertFalse(os.path.exists(self.r.log), "a reader created the record")
        self.assertIn("2 open (2 not run)", self.verdict(r))
        self.r.run()
        runs, lines = self.r.runs(), len(self.r.record())
        r = self.r.run("--verify")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual((self.r.runs(), len(self.r.record())), (runs, lines))

    def test_only_runs_the_named_break_again(self):
        self.r.run()
        self.r.run("--only", "2")
        self.assertEqual([x["n"] for x in self.r.record()], [1, 2, 2])

    def test_again_runs_every_break_again(self):
        self.r.run()
        self.r.run("--again")
        self.assertEqual([x["n"] for x in self.r.record()], [1, 2, 1, 2])

    def test_a_run_with_nothing_open_runs_nothing(self):
        self.r.run()
        runs = self.r.runs()
        self.assertEqual(self.r.run().returncode, 0)
        self.assertEqual(self.r.runs(), runs, "no control run when no break is open")

    def test_usage_errors(self):
        for args in (["--only", "9"], ["--verify", "--again"], ["--only", "x"],
                     ["--force"], ["--minutes", "-1"], ["--bogus"]):
            r = self.r.run(*args)
            self.assertEqual(r.returncode, 2, (args, r.stdout))
            self.assertIn("usage error", self.verdict(r))
        self.assertEqual(self.r.runs(), 0)


# --------------------------------------------------------------- restore
class RestoreTests(Case):

    def _interrupted(self, repo, text):
        """A journal and a broken file, made the way a run makes them."""
        repo.breaks(text)
        e = CB.parse_list(text)[1][0]
        loc = CB.locate(e, repo.dir)
        CB.apply_break(repo.journal, loc, e.n)
        self.assertNotEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        self.assertTrue(os.path.exists(repo.journal))

    def test_the_next_run_restores_an_interrupted_break_first(self):
        repo = self.repo()
        self._interrupted(repo, header() + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("a journal from an interrupted run was found first", r.stdout)
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        self.assertFalse(os.path.exists(repo.journal))
        self.assertEqual(repo.record()[0]["outcome"], "noticed",
                         "the control ran on the restored file")

    def test_restore_alone_puts_the_file_back_and_runs_nothing(self):
        repo = self.repo()
        self._interrupted(repo, header() + NOTICED_1)
        r = repo.run("--restore")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        self.assertFalse(os.path.exists(repo.journal))
        self.assertEqual(repo.runs(), 0)
        r = repo.run("--restore")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no journal", self.verdict(r))

    def _snapshot(self, repo):
        """Every file beside the plan, and the broken file, byte for byte."""
        folder = os.path.dirname(repo.plan)
        out = {"src/fee.py": repo.read("src/fee.py")}
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), "rb") as fh:
                out[name] = fh.read()
        return out

    def test_verify_with_a_journal_left_behind_changes_nothing(self):
        """--verify reads only: it says a file is still broken and leaves the
        journal, the file and the record as they were, and makes no record
        where there was none."""
        for with_record in (False, True):
            with self.subTest(record=with_record):
                repo = self.repo()
                if with_record:
                    repo.breaks(header() + NOTICED_1)
                    repo.run()
                self._interrupted(repo, header() + NOTICED_1)
                before, runs = self._snapshot(repo), repo.runs()
                r = repo.run("--verify")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertEqual(self.verdict(r), left_broken(repo.journal))
                self.assertEqual(self._snapshot(repo), before)
                self.assertEqual(os.path.exists(repo.log), with_record)
                self.assertEqual(repo.runs(), runs)

    def test_a_journal_whose_file_already_holds_the_original_is_removed(self):
        repo = self.repo()
        self._interrupted(repo, header() + NOTICED_1)
        repo.write("src/fee.py", FEE)
        r = repo.run("--restore")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertFalse(os.path.exists(repo.journal))

    def test_a_file_cut_off_part_way_through_a_write_is_put_back(self):
        """A run killed while it writes leaves the file empty or short, which
        matches neither hash in the journal. A tree kill does this: it ends
        the test runner first, and the script is killed as it restores."""
        original = FEE.encode("utf-8")
        for label, held in (("empty", b""), ("short", original[:len(original) // 2])):
            for how in ("--restore", None):
                with self.subTest(file=label, by=how or "the next run"):
                    repo = self.repo()
                    self._interrupted(repo, header() + NOTICED_1)
                    repo.write("src/fee.py", held)
                    r = repo.run(*([how] if how else []))
                    self.assertEqual(r.returncode, 0, r.stdout)
                    self.assertIn("cut off part-way", r.stdout)
                    self.assertEqual(repo.read("src/fee.py"), original)
                    self.assertFalse(os.path.exists(repo.journal))

    def test_a_file_that_is_no_bare_beginning_of_the_original_is_still_not_overwritten(self):
        original = FEE.encode("utf-8")
        for label, held in (("a beginning and something else", original[:20] + b"# theirs\n"),
                            ("the original and more", original + b"# theirs\n")):
            with self.subTest(file=label):
                self.assertFalse(original.startswith(held))
                repo = self.repo()
                self._interrupted(repo, header() + NOTICED_1)
                repo.write("src/fee.py", held)
                r = repo.run("--restore")
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertEqual(repo.read("src/fee.py"), held)
                self.assertTrue(os.path.exists(repo.journal))

    def test_a_file_that_holds_the_whole_original_is_not_taken_for_cut_off(self):
        """It is left as it is and not written again: only a file shorter than
        its original was cut off."""
        repo = self.repo()
        self._interrupted(repo, header() + NOTICED_1)
        path = repo.write("src/fee.py", FEE)
        stamp = os.stat(path).st_mtime_ns
        r = repo.run("--restore")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("already held its original bytes", r.stdout)
        self.assertNotIn("cut off part-way", r.stdout)
        self.assertEqual(os.stat(path).st_mtime_ns, stamp, "the file was written again")
        self.assertFalse(os.path.exists(repo.journal))

    def test_a_file_changed_while_broken_is_not_overwritten(self):
        repo = self.repo()
        repo.breaks(header() + entry(1, "nothing touches the file", "TOUCH = False",
                                     "TOUCH = True") + NOTICED_1.replace("## 1.", "## 2."))
        r = repo.run()
        self.assertEqual(r.returncode, 2, r.stdout)
        now = repo.read("src/fee.py")
        self.assertIn(b"TOUCH = True", now, "the other writer's file was overwritten")
        self.assertIn(b"# touched by another writer", now)
        self.assertTrue(os.path.exists(repo.journal), "the journal is the only original left")
        self.assertEqual(repo.record(), [], "a run whose file changed under it records nothing")
        self.assertForceCosted(r, repo, 1)
        self.assertIn("stopped at break 1", self.verdict(r))
        self.assertEqual(repo.runs(), 2, "control plus break 1; break 2 never ran")
        r = repo.run()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("stopped before any break", self.verdict(r))
        self.assertForceCosted(r, repo, 1)
        r = repo.run("--restore")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertForceCosted(r, repo, 1)
        self.assertTrue(os.path.exists(repo.journal))
        r = repo.run("--restore", "--force")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        self.assertFalse(os.path.exists(repo.journal))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root writes read-only files")
    def test_a_file_that_cannot_be_written_back_stops_the_run_and_keeps_the_journal(self):
        repo = self.repo()
        repo.breaks(header() + entry(1, "the file stays writable", "READONLY = False",
                                     "READONLY = True") + NOTICED_1.replace("## 1.", "## 2."))
        r = repo.run()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn(b"READONLY = True", repo.read("src/fee.py"))
        self.assertTrue(os.path.exists(repo.journal))
        self.assertIn("could not be put back", r.stdout)
        os.chmod(repo.path("src/fee.py"), stat.S_IWRITE | stat.S_IREAD)
        r = repo.run("--restore")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root writes read-only files")
    def test_a_file_held_for_a_moment_is_put_back_on_a_retry(self):
        repo = self.repo()
        repo.breaks(header() + entry(1, "the file is free", "LOCKED = False", "LOCKED = True"))
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(repo.record()[0]["outcome"], "quiet")
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        self.assertFalse(os.path.exists(repo.journal))

    def test_a_journal_that_cannot_be_written_means_no_break(self):
        """The journal is written before the file is touched. Were it the
        other way round, a journal that cannot be written would leave the
        broken text in the file with nothing to put it back from."""
        repo = self.repo()
        repo.breaks(header() + NOTICED_1)
        os.makedirs(repo.journal + ".tmp")
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        self.assertEqual(repo.record()[0]["outcome"], "invalid")
        self.assertIn("could not be applied", r.stdout)

    def test_no_break_is_applied_while_a_journal_exists(self):
        repo = self.repo()
        e = CB.parse_list(header() + NOTICED_1)[1][0]
        loc = CB.locate(e, repo.dir)
        CB.apply_break(repo.journal, loc, 1)
        with open(repo.journal, "rb") as fh:
            journal = fh.read()
        broken = repo.read("src/fee.py")
        other = CB.parse_list(header() + entry(2, "a small fee is flat", "    return 5",
                                               "    return 50"))[1][0]
        with self.assertRaises(CB.SafetyStop):
            CB.apply_break(repo.journal, CB.locate(other, repo.dir), 2)
        self.assertEqual(repo.read("src/fee.py"), broken)
        with open(repo.journal, "rb") as fh:
            self.assertEqual(fh.read(), journal, "the first journal was replaced")
        self.assertEqual(json.loads(journal)["original"],
                         base64.b64encode(FEE.encode("utf-8")).decode("ascii"))

    def test_a_break_never_restores_from_a_journal_that_is_not_its_own(self):
        """A journal that appears between the start of a run and a break (say,
        another invocation's) names another file. The break must refuse before
        its restore can act on it."""
        repo = self.repo()
        build = repo.read("tests/build.py")
        foreign = {"n": 9, "file": "tests/build.py",
                   "original": base64.b64encode(b"OTHER").decode("ascii"),
                   "original_sha256": CB._sha(b"OTHER"), "broken_sha256": CB._sha(build)}
        with open(repo.journal, "w", encoding="utf-8") as fh:
            json.dump(foreign, fh)
        e = CB.parse_list(header() + NOTICED_1)[1][0]
        shell = CB.resolve_shell(SHELL_PIN.split(": ", 1)[1], os.environ)
        run = CB.Run(repo.dir, shell, [f"{Q} tests/run.py"], None, [], repo.journal,
                     repo.plan)
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(CB.SafetyStop):
                CB.try_break(run, e)
        self.assertEqual(repo.read("tests/build.py"), build)
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        with open(repo.journal, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), foreign)

    def test_a_journal_that_fails_its_own_hash_is_not_trusted(self):
        repo = self.repo()
        self._interrupted(repo, header() + NOTICED_1)
        broken = repo.read("src/fee.py")
        with open(repo.journal, encoding="utf-8") as fh:
            j = json.load(fh)
        j["original"] = base64.b64encode(b"tampered").decode("ascii")
        with open(repo.journal, "w", encoding="utf-8") as fh:
            json.dump(j, fh)
        r = repo.run("--restore")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertEqual(repo.read("src/fee.py"), broken)
        self.assertTrue(os.path.exists(repo.journal))


# --------------------------------------------------------------- one run at a time
class LockTests(Case):

    def _in_progress(self, repo, text):
        """A run started in the background and held in the middle of break 1:
        (the run, its runner's pid)."""
        repo.breaks(text)
        proc = start(repo)
        self.addCleanup(self._finish, repo, proc)
        waiting, pid = repo.path(".waiting"), []

        def ready():
            # Read until the pid is all there: the runner may be mid-write,
            # and a scanner may hold a new file for a moment.
            try:
                with open(waiting) as fh:
                    pid.append(int(fh.read()))
                return True
            except (OSError, ValueError):
                return proc.poll() is not None
        if not until(ready, 60):
            self.fail("break 1 never started")
        if not pid:
            self.fail("the run ended before break 1 was in progress:\n" + proc.stdout.read())
        return proc, pid[0]

    def _finish(self, repo, proc):
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                repo.write(".release", "")
            try:
                proc.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                kill_tree(proc)

    def _ended(self, proc):
        out, err = proc.communicate(timeout=120)
        r = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
        self.assertVerdictLast(r)
        return r

    def test_while_a_break_is_in_progress_nothing_else_acts_on_it(self):
        text = header() + WAIT_1 + NOTICED_1.replace("## 1.", "## 2.")
        repo = self.repo()
        proc, _runner = self._in_progress(repo, text)
        broken = repo.read("src/fee.py")
        self.assertIn(b"WAIT = True", broken)
        with open(repo.journal, "rb") as fh:
            journal = fh.read()
        record = repo.read("docs/plans/fee.breaks.log")
        for args, verdict in (((), BUSY), (("--restore",), BUSY), (("--verify",), IN_PROGRESS)):
            r = repo.run(*args)
            self.assertEqual((r.returncode, self.verdict(r)), (1, verdict), r.stdout)
            self.assertEqual(repo.read("src/fee.py"), broken, f"{args} put the file back")
            with open(repo.journal, "rb") as fh:
                self.assertEqual(fh.read(), journal, f"{args} touched the journal")
            self.assertEqual(repo.read("docs/plans/fee.breaks.log"), record)
        self.assertEqual(repo.runs(), 2, "the control and break 1 only: nothing else ran")
        repo.write(".release", "")
        first = self._ended(proc)
        self.assertFalse(CB.running(repo.log), "the lock outlived its run")
        twin = self.repo()
        twin.write(".release", "")
        twin.breaks(text)
        alone = twin.run()
        self.assertEqual((first.returncode, self.verdict(first)),
                         (alone.returncode, self.verdict(alone)), first.stdout)

        def outcomes(rep):
            return [(x["n"], x["outcome"], x["by"]) for x in rep.record()]
        self.assertEqual(outcomes(repo), outcomes(twin))
        self.assertEqual(outcomes(repo), [(1, "quiet", []),
                                          (2, "noticed", ["test_fee_rejects_zero"])])
        self.assertEqual(repo.runs(), twin.runs())
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        self.assertFalse(os.path.exists(repo.journal))

    def test_a_killed_run_frees_the_lock_and_the_next_run_restores_first(self):
        repo = self.repo()
        proc, runner = self._in_progress(repo, header() + WAIT_1)
        broken = repo.read("src/fee.py")
        kill_tree(proc, runner)
        self.assertTrue(until(lambda: not alive(runner)), "the runner outlived the kill")
        self.assertTrue(until(lambda: not CB.running(repo.log)), "a killed run kept the lock")
        self.assertEqual(repo.read("src/fee.py"), broken)
        r = repo.run("--verify")
        self.assertEqual((r.returncode, self.verdict(r)), (1, left_broken(repo.journal)))
        repo.write(".release", "")
        r = repo.run()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("a journal from an interrupted run was found first", r.stdout)
        self.assertEqual([(x["n"], x["outcome"]) for x in repo.record()], [(1, "quiet")],
                         "break 1 ran again on the restored file")
        self.assertEqual(repo.read("src/fee.py"), FEE.encode("utf-8"))
        self.assertFalse(os.path.exists(repo.journal))

    def test_while_the_lock_is_held_each_mode_says_so_and_a_reader_still_reads(self):
        repo = self.repo()
        repo.breaks(header() + NOTICED_1)
        repo.run()
        record, runs = repo.read("docs/plans/fee.breaks.log"), repo.runs()
        lock = CB.hold(repo.log)
        self.addCleanup(lock.close)
        self.assertTrue(CB.running(repo.log))
        with self.assertRaises(CB.Busy):
            CB.hold(repo.log)
        for args, verdict in (((), BUSY), (("--again",), BUSY), (("--verify",), IN_PROGRESS)):
            r = repo.run(*args)
            self.assertEqual((r.returncode, self.verdict(r)), (1, verdict), r.stdout)
        self.assertEqual(repo.runs(), runs)
        self.assertEqual(repo.read("docs/plans/fee.breaks.log"), record)
        lines, bad = CB.read_record(repo.log)
        self.assertEqual(([x["outcome"] for x in lines], bad), (["noticed"], 0))
        git = ["git", "-c", "core.autocrlf=false", "-C", repo.dir]
        rel = "docs/plans/fee.breaks.log"
        added = subprocess.run(git + ["add", "--", rel], capture_output=True, text=True)
        self.assertEqual(added.returncode, 0, added.stderr)
        staged = subprocess.run(git + ["show", ":" + rel], capture_output=True)
        self.assertEqual(staged.stdout, record, "the staged record differs from the file")
        lock.close()
        self.assertFalse(CB.running(repo.log))
        self.assertEqual(repo.run("--verify").returncode, 0)


# --------------------------------------------------------------- the journal
class JournalTests(Case):
    """A journal is a file in the repository, and every run restores from one
    without being asked: what it names must be a file inside the checkout."""

    def _left(self, repo):
        """A journal and a broken file, as an interrupted run leaves them."""
        text = header() + NOTICED_1
        repo.breaks(text)
        e = CB.parse_list(text)[1][0]
        CB.apply_break(repo.journal, CB.locate(e, repo.dir), e.n)
        with open(repo.journal, encoding="utf-8") as fh:
            return json.load(fh)

    def _refused(self, repo, j, rel, *args):
        with open(repo.journal, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(dict(j, file=rel), fh)
        with open(repo.journal, "rb") as fh:
            journal = fh.read()
        r = repo.run("--restore", *args)
        self.assertEqual(r.returncode, 2, (rel, args, r.stdout))
        self.assertEqual(self.verdict(r), f"check-breaks: not restored (unreadable); the "
                                          f"journal {repo.journal} is kept.")
        with open(repo.journal, "rb") as fh:
            self.assertEqual(fh.read(), journal, "the journal changed")
        return r

    def test_the_journal_names_its_file_from_the_root_only(self):
        j = self._left(self.repo())
        self.assertEqual(sorted(j), ["at", "broken_sha256", "file", "n", "original",
                                     "original_sha256"])
        self.assertEqual(j["file"], "src/fee.py")

    def test_a_moved_checkout_restores_its_own_file_and_no_other(self):
        repo = self.repo()
        self._left(repo)
        broken = repo.read("src/fee.py")
        moved = tempfile.mkdtemp(prefix="ctdd-breaks-moved-")
        self.addCleanup(rmtree, moved)
        copy = os.path.join(moved, "checkout")
        shutil.copytree(repo.dir, copy)
        r = repo.run("--restore", plan=os.path.join(copy, "docs", "plans", "fee.md"))
        self.assertEqual(r.returncode, 0, r.stdout)
        with open(os.path.join(copy, "src", "fee.py"), "rb") as fh:
            self.assertEqual(fh.read(), FEE.encode("utf-8"))
        self.assertFalse(os.path.exists(os.path.join(copy, "docs", "plans",
                                                     "fee.breaks.journal")))
        self.assertEqual(repo.read("src/fee.py"), broken,
                         "the checkout the journal was written in was restored instead")
        self.assertTrue(os.path.exists(repo.journal))

    def test_a_journal_naming_a_file_outside_the_root_writes_nothing(self):
        repo = self.repo()
        j = self._left(repo)
        broken = repo.read("src/fee.py")
        outside = tempfile.mkdtemp(prefix="ctdd-breaks-outside-")
        self.addCleanup(rmtree, outside)
        target = os.path.join(outside, "fee.py")
        with open(target, "wb") as fh:
            fh.write(broken)    # hashes as the broken text: only the root check stops it
        for rel in (target.replace("\\", "/"),
                    os.path.relpath(target, repo.dir).replace("\\", "/"),
                    repo.path("src/fee.py").replace("\\", "/")):
            for args in ((), ("--force",)):
                r = self._refused(repo, j, rel, *args)
                self.assertIn("names no file in this repository", r.stdout)
                with open(target, "rb") as fh:
                    self.assertEqual(fh.read(), broken,
                                     f"{rel} {args}: a file outside the repository was written")
                self.assertEqual(repo.read("src/fee.py"), broken, f"{rel} {args}")
        r = repo.run()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("stopped before any break", self.verdict(r))
        self.assertIn("(unreadable)", self.verdict(r))
        self.assertEqual(repo.runs(), 0)

    def test_a_journal_naming_a_missing_file_creates_nothing(self):
        repo = self.repo()
        j = self._left(repo)
        broken = repo.read("src/fee.py")
        for rel in ("src/gone.py", "src", 5, ""):
            self._refused(repo, j, rel, "--force")
            self.assertFalse(os.path.exists(repo.path("src/gone.py")), f"{rel!r} made a file")
            self.assertEqual(repo.read("src/fee.py"), broken, repr(rel))


# --------------------------------------------------------------- a journal, read
# The openings of the three verdicts `--verify` ends on when it finds a
# journal; the plan checker matches on them.
STILL = "check-breaks: a file is still broken: "
CHANGED = "check-breaks: a file left broken was changed since: "
UNUSABLE = "check-breaks: a journal cannot be used: "
UNUSABLE_END = " A file may still hold a broken line; nothing was written."
# Each state a journal left behind can be found in: what `--verify` opens
# with, its exit code, and how `--restore` then ends.
STATES = (("broken", STILL, 1, "restored;"),
          ("cut off", STILL, 1, "restored;"),
          ("original", STILL, 1, "restored;"),
          ("changed", CHANGED, 1, "not restored (conflict);"),
          ("gone", UNUSABLE, 2, "not restored (unreadable);"),
          ("unreadable", UNUSABLE, 2, "not restored (unreadable);"),
          ("not its own hash", UNUSABLE, 2, "not restored (unreadable);"),
          ("outside", UNUSABLE, 2, "not restored (unreadable);"))


class VerifyJournalTests(Case):
    """`--verify` judges a journal left behind with the code `--restore`
    decides with, reads only, and ends on one line: the file still broken,
    changed since, or a journal that cannot be used."""

    def _left(self, repo, state):
        """A record, then a journal and a broken file as an interrupted run
        leaves them, then the file or the journal as `state` names: the files
        outside the repository the state involves."""
        text = header() + NOTICED_1
        repo.breaks(text)
        e = CB.parse_list(text)[1][0]
        CB.append_record(repo.log, {"n": 1, "title": e.title, "file": e.file,
                                    "entry": CB.entry_hash(e), "outcome": "noticed",
                                    "by": ["test_fee_rejects_zero"], "seconds": 0.1,
                                    "at": "2026-01-01T00:00:00Z"})
        CB.apply_break(repo.journal, CB.locate(e, repo.dir), e.n)
        with open(repo.journal, "rb") as fh:
            raw = fh.read()
        j = json.loads(raw)
        if state == "cut off":
            repo.write("src/fee.py", ORIGINAL[:len(ORIGINAL) // 2])
        elif state == "original":
            repo.write("src/fee.py", ORIGINAL)
        elif state == "changed":
            repo.write("src/fee.py", repo.read("src/fee.py") + b"# theirs\n")
        elif state == "gone":
            os.remove(repo.path("src/fee.py"))
        elif state == "unreadable":
            self._journal(repo, raw[:len(raw) // 2])
        elif state == "not its own hash":
            self._journal(repo, dict(j, original=base64.b64encode(b"other").decode("ascii")))
        elif state == "outside":
            outside = tempfile.mkdtemp(prefix="ctdd-breaks-outside-")
            self.addCleanup(rmtree, outside)
            target = os.path.join(outside, "fee.py")
            with open(target, "wb") as fh:
                fh.write(repo.read("src/fee.py"))    # the broken text, hash and all
            self._journal(repo, dict(j, file=target.replace("\\", "/")))
            return [target]
        return []

    def _journal(self, repo, content):
        data = content if isinstance(content, bytes) else json.dumps(content).encode("utf-8")
        with open(repo.journal, "wb") as fh:
            fh.write(data)

    def _tree(self, repo, extra=()):
        """Every file of the repository but git's own, and each extra file,
        byte for byte."""
        out = {}
        for top, dirs, files in os.walk(repo.dir):
            dirs[:] = [d for d in dirs if d != ".git"]
            for name in files:
                path = os.path.join(top, name)
                with open(path, "rb") as fh:
                    out[os.path.relpath(path, repo.dir)] = fh.read()
        for path in extra:
            with open(path, "rb") as fh:
                out[path] = fh.read()
        return out

    def _expected(self, repo, state):
        """(the whole verdict, or None; its start; its end)."""
        j = repo.journal
        if state in ("broken", "cut off", "original"):
            return left_broken(j), STILL, ""
        if state == "changed":
            return (f"{CHANGED}`src/fee.py`, left broken by break 1, holds neither the "
                    f"broken text nor its original, so nothing has put it back. Its "
                    f"original bytes are in {j}."), CHANGED, ""
        if state == "gone":
            return (f"{UNUSABLE}{j} names no file in this repository: `src/fee.py` does "
                    f"not exist.{UNUSABLE_END}"), UNUSABLE, ""
        if state == "not its own hash":
            return (f"{UNUSABLE}{j} does not hold the bytes its own hash "
                    f"names.{UNUSABLE_END}"), UNUSABLE, ""
        if state == "unreadable":
            return None, f"{UNUSABLE}{j} cannot be read (", f").{UNUSABLE_END}"
        return None, f"{UNUSABLE}{j} names no file in this repository: `", (
            f"is an absolute path; give it from the repository root.{UNUSABLE_END}")

    def test_verify_names_each_state_on_one_line_and_changes_nothing(self):
        for state, opening, code, _restore in STATES:
            with self.subTest(state=state):
                repo = self.repo()
                extra = self._left(repo, state)
                before = self._tree(repo, extra)
                r = repo.run("--verify")
                self.assertEqual(r.returncode, code, r.stdout)
                whole, start, end = self._expected(repo, state)
                self.assertTrue(start.startswith(opening))
                said = self.verdict(r)
                if whole is not None:
                    self.assertEqual(said, whole)
                self.assertTrue(said.startswith(start), said)
                self.assertTrue(said.endswith(end), said)
                self.assertEqual([l for l in r.stdout.split("\n") if l.strip()], [said],
                                 "the verdict is the only line, and one line")
                self.assertEqual(self._tree(repo, extra), before,
                                 "--verify wrote, removed or created a file")
                self.assertEqual(repo.runs(), 0)

    def test_what_verify_names_is_what_restore_then_does(self):
        """Still broken: the restore puts the file back. Changed since: it
        refuses as a conflict. Cannot be used: it refuses as unreadable. In
        both refusals nothing is written."""
        for state, opening, code, restore in STATES:
            with self.subTest(state=state):
                repo = self.repo()
                extra = self._left(repo, state)
                v = repo.run("--verify")
                self.assertEqual((v.returncode, self.verdict(v).startswith(opening)),
                                 (code, True), v.stdout)
                before = self._tree(repo, extra)
                r = repo.run("--restore")
                self.assertTrue(self.verdict(r).startswith("check-breaks: " + restore),
                                (state, r.stdout))
                if opening == STILL:
                    self.assertEqual(r.returncode, 0, r.stdout)
                    self.assertEqual(repo.read("src/fee.py"), ORIGINAL)
                    self.assertFalse(os.path.exists(repo.journal))
                else:
                    self.assertEqual(r.returncode, 2, r.stdout)
                    self.assertEqual(self._tree(repo, extra), before,
                                     "a refused restore wrote something")
                if opening == CHANGED:
                    self.assertForceCosted(r, repo, 1)

    def test_a_line_break_in_the_journal_never_splits_the_verdict(self):
        repo = self.repo()
        self._left(repo, "broken")
        with open(repo.journal, encoding="utf-8") as fh:
            j = json.load(fh)
        self._journal(repo, dict(j, file="src/fee\n.py"))
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 2, r.stdout)
        lines = [l for l in r.stdout.split("\n") if l.strip()]
        self.assertEqual(len(lines), 1, r.stdout)
        self.assertTrue(lines[0].startswith(UNUSABLE), lines[0])
        self.assertIn("`src/fee .py` does not exist", lines[0])


# --------------------------------------------------------------- root
class RootTests(Case):

    def test_the_plans_own_work_tree_wins_over_claude_project_dir(self):
        a, b = self.repo(), self.repo()
        b_path = b.path("src/fee.py")
        b_before, b_mtime = b.read("src/fee.py"), os.stat(b_path).st_mtime_ns
        a.breaks(header() + NOTICED_1)
        r = a.run(env=clean_env(CLAUDE_PROJECT_DIR=b.dir))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(a.record()[0]["outcome"], "noticed")
        self.assertEqual(b.read("src/fee.py"), b_before)
        self.assertEqual(os.stat(b_path).st_mtime_ns, b_mtime, "the other checkout was written")
        self.assertEqual(b.runs(), 0)

    def test_claude_project_dir_serves_only_a_plan_outside_any_work_tree(self):
        plain = tempfile.mkdtemp(prefix="ctdd-breaks-plain-")
        self.addCleanup(rmtree, plain)
        probe = subprocess.run(["git", "-C", plain, "rev-parse", "--show-toplevel"],
                               capture_output=True)
        if probe.returncode == 0:
            self.skipTest("the system temp folder is inside a git work tree")
        b = self.repo()
        plan = os.path.join(plain, "fee.md")
        with open(plan, "w", encoding="utf-8") as fh:
            fh.write(PLAN)
        with open(os.path.join(plain, "fee.breaks.txt"), "w", encoding="utf-8") as fh:
            fh.write(header() + NOTICED_1)
        r = b.run(plan=plan, env=clean_env(CLAUDE_PROJECT_DIR=b.dir))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(b.read(".seen"),
                         FEE.replace("amount <= 0", "amount < 0").encode("utf-8"))
        r = b.run(plan=plan)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("no repository root", self.verdict(r))

    def test_the_call_to_git_is_given_a_time_limit(self):
        seen, real = {}, subprocess.run

        def spy(cmd, *args, **kwargs):
            if list(cmd[:1]) == ["git"]:
                seen.update(kwargs)
            return real(cmd, *args, **kwargs)

        a = self.repo()
        with mock.patch.object(CB.subprocess, "run", spy):
            self.assertEqual(os.path.normcase(os.path.realpath(CB.repo_root(a.plan))),
                             os.path.normcase(os.path.realpath(a.dir)))
        self.assertEqual(seen.get("timeout"), CB.GIT_SECONDS)

    def test_a_git_that_does_not_answer_stops_the_run_and_takes_no_other_checkout(self):
        """Not the same as a plan in no work tree: CLAUDE_PROJECT_DIR may name
        a checkout the change is not in."""
        a, b = self.repo(), self.repo()
        a.breaks(header() + NOTICED_1)
        b.breaks(header() + NOTICED_1)
        before, real = (a.read("src/fee.py"), b.read("src/fee.py")), subprocess.run

        def silent(cmd, *args, **kwargs):
            if list(cmd[:1]) == ["git"]:
                raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
            return real(cmd, *args, **kwargs)

        for argv in ([a.plan], [a.plan, "--verify"], [a.plan, "--restore"]):
            with self.subTest(argv=argv[1:]):
                out = io.StringIO()
                with mock.patch.object(CB.subprocess, "run", silent), \
                        environment(clean_env(CLAUDE_PROJECT_DIR=b.dir)), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = CB.main(argv)
                self.assertEqual(code, 2, out.getvalue())
                self.assertEqual(out.getvalue().strip().split("\n")[-1],
                                 f"check-breaks: git did not answer in {CB.GIT_SECONDS} seconds, "
                                 f"so the checkout that holds {a.plan} is not known. Nothing "
                                 f"was done.")
                self.assertEqual((a.read("src/fee.py"), b.read("src/fee.py")), before)
                self.assertEqual((a.runs(), b.runs()), (0, 0))
                self.assertFalse(os.path.exists(a.log))
                self.assertFalse(os.path.exists(a.journal))


# --------------------------------------------------------------- the record
class RecordTests(Case):

    def test_the_latest_line_wins_and_an_edited_entry_reopens(self):
        repo = self.repo()
        repo.breaks(header() + NOTICED_1)
        repo.run()
        line = dict(repo.record()[0], outcome="quiet", by=[])
        with open(repo.log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("1 open (1 quiet)", self.verdict(r))
        with open(repo.log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(line, outcome="noticed", by=["x"])) + "\n")
        self.assertEqual(repo.run("--verify").returncode, 0)
        repo.breaks(header() + NOTICED_1.replace("amount < 0", "amount < -1"))
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("the entry changed since its last run", r.stdout)
        self.assertIn("1 open (1 not run)", self.verdict(r))

    def test_an_unreadable_record_line_is_skipped_and_said(self):
        repo = self.repo()
        repo.breaks(header() + NOTICED_1)
        repo.run()
        with open(repo.log, "a", encoding="utf-8") as fh:
            fh.write('{"n": 1, "outc\n')
        r = repo.run("--verify")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("1 unreadable line", r.stdout)


# --------------------------------------------------------------- shells
class ShellTests(Case):

    def _fake(self, *parts):
        d = tempfile.mkdtemp(prefix="ctdd-breaks-shell-")
        self.addCleanup(rmtree, d)
        folder = os.path.join(d, *parts)
        os.makedirs(folder)
        for name in ("bash", "bash.exe"):
            p = os.path.join(folder, name)
            with open(p, "w") as fh:
                fh.write("")
            os.chmod(p, 0o755)
        return d, folder

    def test_a_bash_in_the_system_directory_is_refused(self):
        root, folder = self._fake("Windows", "System32")
        env = {"SystemRoot": os.path.join(root, "Windows"), "PATH": ""}
        with self.assertRaises(CB.ShellError) as ctx:
            CB.resolve_shell(os.path.join(folder, "bash.exe"), env)
        self.assertIn("WSL", str(ctx.exception))
        with self.assertRaises(CB.ShellError):
            CB.resolve_shell(None, dict(env, SHELL="/bin/bash", PATH=folder))

    def test_the_store_alias_is_refused_too(self):
        _root, folder = self._fake("Local", "Microsoft", "WindowsApps")
        with self.assertRaises(CB.ShellError):
            CB.resolve_shell(os.path.join(folder, "bash.exe"), {"PATH": ""})

    def test_another_bash_is_taken(self):
        _root, folder = self._fake("tools", "git", "bin")
        shell = CB.resolve_shell(os.path.join(folder, "bash.exe"),
                                 {"SystemRoot": os.path.join(_root, "Windows"), "PATH": ""})
        self.assertEqual(shell.kind, "bash")
        self.assertEqual(shell.popen_args("x")[0][1:], ["-c", "x"])

    def test_a_relative_shell_path_is_taken_from_the_root(self):
        root, folder = self._fake("tools")
        rel = os.path.relpath(os.path.join(folder, "bash.exe"), root).replace("\\", "/")
        shell = CB.resolve_shell(rel, {"PATH": ""}, root)
        self.assertEqual(os.path.normcase(shell.path),
                         os.path.normcase(os.path.join(folder, "bash.exe")))

    def test_the_default_is_bash_only_in_a_posix_like_environment(self):
        _root, folder = self._fake("tools", "bin")
        env = {"PATH": folder}
        self.assertNotEqual(CB.resolve_shell(None, env).kind, "bash")
        self.assertEqual(CB.resolve_shell(None, dict(env, MSYSTEM="MINGW64")).kind, "bash")
        self.assertEqual(CB.resolve_shell(None, dict(env, SHELL="/bin/bash")).kind, "bash")

    def test_an_unknown_or_missing_shell_is_exit_2(self):
        repo = self.repo()
        repo.breaks(header(shell="shell: fish") + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("no shell", self.verdict(r))
        repo.breaks(header(shell="shell: ./no/such/bash") + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("was not found", self.verdict(r))
        self.assertEqual(repo.runs(), 0)
        r = repo.run("--verify")    # runs nothing, so it looks for no shell
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("1 open (1 not run)", self.verdict(r))

    def test_verify_needs_no_shell_after_a_finished_check(self):
        """A hook's environment can differ from the agent's. `--verify` runs
        no command, so a shell that cannot be found there must not make a
        finished check read as unfinished; a run there still refuses."""
        repo = self.repo()
        repo.breaks(header(shell=None) + NOTICED_1)
        self.assertEqual(repo.run().returncode, 0)
        _root, folder = self._fake("Local", "Microsoft", "WindowsApps")
        here = clean_env()
        there = clean_env(MSYSTEM="MINGW64", PATH=folder + os.pathsep + here.get("PATH", ""))
        with self.assertRaises(CB.ShellError):
            CB.resolve_shell(None, there, repo.dir)
        label = CB.resolve_shell(None, here, repo.dir).label
        good, bad = repo.run("--verify"), repo.run("--verify", env=there)
        self.assertEqual((bad.returncode, bad.stdout), (0, good.stdout))
        self.assertTrue(self.verdict(bad).endswith("Every break is answered."), bad.stdout)
        for out in (good.stdout, bad.stdout):
            self.assertNotIn("commands run with", out)
            self.assertNotIn(label, out)
            self.assertNotIn(folder, out)
        runs = repo.runs()
        r = repo.run(env=there)
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("no shell to run the commands with", self.verdict(r))
        self.assertEqual(repo.runs(), runs)

    @unittest.skipUnless(os.name == "nt" and os.path.isfile(
        os.path.join(os.environ.get("SystemRoot", "C:/Windows"), "System32", "bash.exe")),
        "no WSL launcher on this machine")
    def test_the_real_wsl_launcher_is_refused_end_to_end(self):
        repo = self.repo()
        launcher = os.path.join(os.environ["SystemRoot"], "System32", "bash.exe")
        repo.breaks(header(shell="shell: " + launcher.replace("\\", "/")) + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("WSL launcher", self.verdict(r))
        self.assertEqual(repo.runs(), 0)

    def _real_bash(self):
        found = shutil.which("bash")
        if os.name == "nt":
            git = shutil.which("git")
            if git:
                for cand in (Path(git).resolve().parents[1] / "bin" / "bash.exe",
                             Path(git).resolve().parents[1] / "usr" / "bin" / "bash.exe"):
                    if cand.is_file():
                        found = str(cand)
                        break
        if not found or CB.wsl_launcher(found, os.environ):
            self.skipTest("no usable bash")
        return found.replace("\\", "/")

    def test_a_break_runs_through_bash(self):
        repo = self.repo()
        repo.breaks(header(shell="shell: " + self._real_bash()) + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("commands run with bash (", r.stdout.split("\n")[0])

    def test_a_break_runs_through_pwsh(self):
        pwsh = shutil.which("pwsh")
        if not pwsh:
            self.skipTest("no pwsh")
        repo = self.repo()
        repo.breaks(header(tests=[f'& "{PY}" tests/run.py'], shell="shell: pwsh") + NOTICED_1)
        r = repo.run()
        self.assertEqual(r.returncode, 0, r.stdout)


# --------------------------------------------------------------- in process
@contextlib.contextmanager
def environment(env):
    saved = dict(os.environ)
    for key in list(os.environ):
        if key not in env:
            del os.environ[key]
    os.environ.update(env)
    try:
        yield
    finally:
        for key in list(os.environ):
            if key not in saved:
                del os.environ[key]
        os.environ.update(saved)


class InProcessTests(Case):

    def _main(self, argv):
        out = io.StringIO()
        with environment(clean_env()), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            code = CB.main(argv)
        return code, out.getvalue()

    def test_main_returns_what_the_command_line_exits_with(self):
        one, two = self.repo(), self.repo()
        for repo in (one, two):
            repo.breaks(header() + NOTICED_1 + entry(2, "q", '"amount must', '"amount may'))
        code, out = self._main([one.plan])
        self.assertFalse(CB.running(one.log), "main() returned with the lock still held")
        r = two.run()
        self.assertEqual(code, r.returncode)
        self.assertEqual(code, 1)
        self.assertEqual(out.strip().split("\n")[-1], self.verdict(r))
        self.assertEqual(self._main([one.plan, "--verify"])[0],
                         two.run("--verify").returncode)
        self.assertEqual(self._main(["--bogus"])[0], 2)
        fresh = self.repo()
        self.assertEqual(self._main([fresh.plan])[0], fresh.run().returncode)


# --------------------------------------------------------------- faults
TWO = NOTICED_1 + entry(2, "a small fee is flat", "    return 5", "    return 50")
ORIGINAL = FEE.encode("utf-8")
BROKEN_1 = FEE.replace("amount <= 0", "amount < 0").encode("utf-8")


class FaultTests(Case):
    """Branches nothing real reaches on demand. Each test loads the script
    afresh, so nothing it replaces outlives it, and replaces one function
    with a wrapper that fails the way the branch expects."""

    def _main(self, mod, argv):
        out = io.StringIO()
        with environment(clean_env()), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            code = mod.main(argv)
        return code, out.getvalue()

    def _short_writes(self, mod, of, times):
        """`_put` writes the first half of `of` instead of all of it, `times`
        times: the write succeeds and the file reads back wrong."""
        real, seen = mod._put, []

        def put(path, data):
            if data == of and len(seen) < times:
                seen.append(path)
                real(path, data[:len(data) // 2])
                return
            real(path, data)
        mod._put = put
        return seen

    def test_a_restore_that_reads_back_wrong_is_tried_again(self):
        repo = self.repo()
        repo.breaks(header() + TWO)
        mod = _load()
        short = self._short_writes(mod, ORIGINAL, 1)
        code, out = self._main(mod, [repo.plan])
        self.assertEqual(len(short), 1, out)
        self.assertEqual(code, 0, out)
        self.assertEqual(repo.read("src/fee.py"), ORIGINAL)
        self.assertFalse(os.path.exists(repo.journal))
        self.assertEqual([(x["n"], x["outcome"]) for x in repo.record()],
                         [(1, "noticed"), (2, "noticed")])

    def test_a_restore_that_never_reads_back_right_stops_the_run(self):
        repo = self.repo()
        repo.breaks(header() + TWO)
        mod = _load()
        mod.WRITE_PAUSE = 0                 # the count of tries stays the script's own
        mod._settle = lambda path: None
        short = self._short_writes(mod, ORIGINAL, 10 ** 6)
        code, out = self._main(mod, [repo.plan])
        self.assertEqual(code, 2, out)
        self.assertEqual(len(short), mod.WRITE_TRIES, out)
        self.assertIn("`src/fee.py` could not be put back after break 1: the file did not "
                      "read back as the original.", out)
        self.assertEqual(out.strip().split("\n")[-1],
                         "check-breaks: stopped at break 1: `src/fee.py` was not put back "
                         "(failed). Nothing more was run.")
        with open(repo.journal, encoding="utf-8") as fh:
            self.assertEqual(base64.b64decode(json.load(fh)["original"]), ORIGINAL)
        self.assertEqual(repo.record(), [], "a break whose file was not put back is not recorded")
        self.assertEqual(repo.runs(), 2, "the control and break 1; break 2 never ran")
        r = repo.run("--restore", "--force")    # the file holds neither text
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(repo.read("src/fee.py"), ORIGINAL)

    def test_a_break_whose_write_stops_part_way_has_the_original_forced_back(self):
        repo = self.repo()
        repo.breaks(header() + TWO)
        mod = _load()
        real, cut = mod._put, []

        def put(path, data):
            if data == BROKEN_1 and not cut:
                cut.append(path)
                real(path, data[:len(data) // 2])      # neither text is in the file now
                raise OSError("the write stopped part-way")
            real(path, data)
        mod._put = put
        code, out = self._main(mod, [repo.plan])
        self.assertEqual(len(cut), 1, out)
        self.assertEqual(code, 1, out)
        self.assertEqual(repo.read("src/fee.py"), ORIGINAL)
        self.assertFalse(os.path.exists(repo.journal))
        rec = repo.record()
        self.assertEqual([(x["n"], x["outcome"]) for x in rec], [(1, "invalid"), (2, "noticed")])
        self.assertIn("the break could not be applied: the write stopped part-way",
                      rec[0]["reason"])

    def test_main_lets_go_of_the_lock_when_it_ends_in_an_error(self):
        """Another checker runs main() in its own process and may keep an
        error it raised; the error's traceback keeps main's frame, and with it
        the lock's handle, alive. The lock must be let go all the same."""
        repo = self.repo()
        repo.breaks(header() + NOTICED_1)
        mod = _load()

        def go(*_args):
            raise RuntimeError("an error after the lock was taken")
        mod._go = go
        kept = None
        with environment(clean_env()), contextlib.redirect_stdout(io.StringIO()):
            try:
                mod.main([repo.plan])
            except RuntimeError as exc:
                kept = exc
        self.assertIsNotNone(kept)
        self.assertIsNotNone(kept.__traceback__)
        self.assertFalse(CB.running(repo.log), "an error in main() kept the lock")

    def test_a_file_that_cannot_be_read_is_changed_since_to_verify_and_restore_alike(self):
        """A file the journal names that is there but cannot be read holds
        neither text as far as anything can tell: `--verify` says so, and
        `--restore` refuses it as a conflict."""
        repo = self.repo()
        text = header() + NOTICED_1
        repo.breaks(text)
        e = CB.parse_list(text)[1][0]
        CB.apply_break(repo.journal, CB.locate(e, repo.dir), e.n)
        mod = _load()
        real = mod._read

        def read(path):
            if os.path.basename(path) == "fee.py":
                raise PermissionError("held by another program")
            return real(path)
        mod._read = read
        code, out = self._main(mod, [repo.plan, "--verify"])
        self.assertEqual(code, 1, out)
        self.assertEqual(out.strip().split("\n"),
                         [f"{CHANGED}`src/fee.py`, left broken by break 1, cannot be read, "
                          f"so nothing has put it back. Its original bytes are in "
                          f"{repo.journal}."])
        code, out = self._main(mod, [repo.plan, "--restore"])
        self.assertEqual(code, 2, out)
        self.assertIn("check-breaks: not restored (conflict);", out)
        self.assertEqual(repo.read("src/fee.py"), BROKEN_1)
        self.assertTrue(os.path.exists(repo.journal))

    def test_verify_puts_nothing_back_even_when_a_break_begins_after_its_check(self):
        """--verify holds no lock, so a run may start a break between its look
        for a journal and its reading of the list. It must leave that break
        alone: the race is made here by starting the break just before the
        rest of --verify runs."""
        repo = self.repo()
        text = header() + NOTICED_1
        repo.breaks(text)
        mod = _load()
        real, seen = mod._go, {}

        def go(*args):
            e = mod.parse_list(text)[1][0]
            mod.apply_break(repo.journal, mod.locate(e, repo.dir), e.n)
            with open(repo.journal, "rb") as fh:
                seen["journal"] = fh.read()
            return real(*args)
        mod._go = go
        code, out = self._main(mod, [repo.plan, "--verify"])
        self.assertEqual(code, 1, out)
        self.assertIn("journal", seen, out)
        self.assertEqual(repo.read("src/fee.py"), BROKEN_1, "--verify put the file back")
        with open(repo.journal, "rb") as fh:
            self.assertEqual(fh.read(), seen["journal"])
        self.assertFalse(os.path.exists(repo.log), "a reader created the record")


if __name__ == "__main__":
    unittest.main(verbosity=2)
