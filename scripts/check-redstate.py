#!/usr/bin/env python3
"""check-redstate.py — verify new tests were *observed failing* before implementation.

Usage:
    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-redstate.py" run.log --test Name1 --test Name2
    dotnet test 2>&1 | python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-redstate.py" - --test Name1
    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-redstate.py" run.log --tests-from docs/plans/<plan>.md

Why this exists: "run the new tests and watch them fail first" is the cheapest
guard against a vacuously-passing test — a test that has never failed is
unvalidated as a detector. In practice that instruction is *prompted*, and
prompted discipline drifts: an agent under time pressure writes the
implementation first and the check silently doesn't happen. This converts the
promise into an artifact — a captured run in which the named tests are
demonstrably red — that a reviewer (or CI) can verify without trusting anyone's
recollection.

What it does: for each named test, scan the log for a line mentioning that name
and decide whether that line reports a failure. A name that appears only on a
passing line, or does not appear at all, fails the check. With --tests-from,
a test whose plan bullet carries `path:` is read only from lines qualified by
that file's class or module (`Ns.PublicDocTests.Name`, `tests/test_x.py::name`);
a name that ran only under another qualifier is reported as not the planned
test. Runners that print bare names (jest, Go, TAP) cannot be scoped, and the
run says so. Failing tests are listed with the runner's first message, so the
reason can be read without parsing the log by hand.

Honest ceiling: this is a text scan over a runner's output, not an
understanding of the runner. It recognises the common markers of the major
runners (dotnet/xunit `Failed X`, pytest `FAILED …::X`, jest `✕ X`, generic
`FAIL`/`ERROR`), and it can be fooled by a log that prints a test name inside
unrelated failing output. It proves *a* failing run mentioning the test, not
that the failure was for the right reason — reading the assertion message is
still the reviewer's job. It is a floor, not a substitute for judgement.

Runner coverage: it is not tied to one framework — it recognises `Failed`/
`FAILURE` (dotnet, xunit, MSTest, NUnit, JUnit/Surefire), `FAILED` (pytest),
`--- FAIL:` (Go), `✕`/`✗` (jest, vitest, mocha) and `not ok` (TAP). The real
limit is structural rather than per-framework: the test name and the failure
marker must appear on the **same line**. Runners that print the name on one
line and the failure on the next (RSpec's `1) description` / `Failure/Error:`)
will read as not-found — in that case pass the evidence explicitly or say at
review that capture wasn't possible, rather than letting a silent miss look
like a pass.

--expect-pass inverts the check for **pin / characterization** tests, whose
evidence runs the other way: they assert behavior that already exists, so the
proof is a captured run in which they are GREEN against the old implementation
(then still green after the change). Capture that to
docs/plans/<name>.pinstate.log, the counterpart of the .redstate.log.

Exit 0 = every named test was observed failing (or, with --expect-pass, passing).
Exit 1 = at least one named test was not observed failing (passing, or absent).
Exit 2 = usage or input error.
"""

import re
import sys

# Logs are UTF-8 (jest/vitest/mocha emit ✕, TAP emits ✗) but Windows consoles
# default to cp1252: reading a piped log in the locale encoding turns the
# failure marker into mojibake, so a genuinely failing test reads as "passed
# before implementation" — and printing this module's own docstring crashes.
# Both symptoms, one cause.
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


# Most CI runners emit colour by default, and an SGR escape terminates in `m` —
# an alphanumeric — so `\x1b[31mFAILED\x1b[0m` disqualified its own marker. The
# mention survived as a verdict-less line and routed to *passing*: a red test was
# reported as having "passed before implementation", with the remediation text
# accusing a correct test of asserting nothing. Strip escapes before any matching.
_ANSI_RX = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-Z\\-_]")


def _strip_ansi(text):
    return _ANSI_RX.sub("", text)


def _decode(raw):
    """Decode captured log/plan bytes, tolerating the encodings shells emit.

    PowerShell 5.1 `>` writes UTF-16; a locale console can leave stray cp1252
    bytes in an otherwise-UTF-8 stream. Sniff a BOM, else UTF-8 with
    replacement. The skill mandates capturing the run to a *file*, so this path
    must fail closed with a verdict, never crash on a raw UnicodeDecodeError: a
    mojibake line that reads as "not found" is a verdict; a traceback is not.
    """
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return _strip_ansi(raw.decode("utf-8-sig", errors="replace"))
    return _strip_ansi(raw.decode("utf-8", errors="replace"))


def _read_text(src):
    """Read a log or plan file as text, tolerant of shell-produced encodings."""
    with open(src, "rb") as fh:
        return _decode(fh.read())

# Markers that indicate the line reports a failure, not a pass.
FAIL_MARKERS = (
    "failed", "failure", "fail:", "[fail]", "fail ", "✕", "✗", "×",
    "error", "assert", "expected:", "did not", "not ok",
)

# Markers that positively indicate a *pass*, checked first so that a summary
# line like "Failed: 0, Passed: 12" does not count as evidence of failure.
# `--- PASS:` is Go's only per-test success line and `ok N - name` is TAP's;
# neither was here, while FAIL_MARKERS carried `fail:` and `not ok`. So both
# runners could report red state and neither could ever verify a pin — the
# lane every change needs. `ok ` self-disqualified too: the character after
# it is the TAP test number, and a digit joins.
PASS_MARKERS = ("passed", "✓", "√", "success", "pass:", "[pass]", "ok")

# A marker glued to anything that can appear inside a test name, a path or a
# module is not a verdict. The first cut disqualified only alphanumerics and `_`,
# so `tests/error/x.py::t PASSED` still voted `error` — a fully green run
# certified as red state, and the pin lane read a FAILED line as a captured
# baseline because `tests/success/…` supplied the pass. Path separators, dots and
# hyphens all join words; a verdict stands alone.
_JOINERS = "_-./\\:"


def _joined(ch):
    return ch.isalnum() or ch in _JOINERS


def _marker_positions(low, markers):
    """Where each marker occurs *as a verdict word*, not inside an identifier.

    Substring matching is why a fully green pytest run certified as red state:
    stripping the matched test name still left `tests/test_error_paths.py` on the
    line, `error` sat at index 12 and `passed` at 30, and first-marker-wins read
    the line as a failure. A surrounding word character now disqualifies a hit,
    so `error_paths`, `test_failure_modes` and `success_is_logged` stop voting.
    """
    out = []
    for m in markers:
        for hit in re.finditer(re.escape(m), low):
            i, j = hit.start(), hit.end()
            before = low[i - 1] if i else " "
            after = low[j] if j < len(low) else " "
            if _joined(before) or _joined(after):
                continue
            out.append(i)
    return out


# Summary/aggregate lines: never evidence about an individual test.
SUMMARY_RX = re.compile(
    r"(failed:\s*\d|passed:\s*\d|total tests|test run|\d+\s+passed|\d+\s+failed)",
    re.I,
)


# A test that never ran is not a test that failed. pytest reports a fixture
# collapse as `ERROR tests/x.py::t - KeyError`, and `error` is a FAIL_MARKER, so
# two tests that only ERRORed in setup certified as "red state verified" with no
# assertion ever executed. execution.md has a state for exactly this — **wrong
# red**, "the failure comes from setup, environment, a typo, or an unrelated
# defect" — and the checker could not tell it from intended red.
SETUP_ERROR_RX = re.compile(
    r"^\s*(?:ERROR|E\s)|"                       # pytest collection/fixture error
    r"\berror (?:setting up|in fixture|during setup)\b|"
    r"\bfixture\b.*\b(?:error|not found|failed)\b",
    re.IGNORECASE)


def looks_like_setup_error(line):
    """True when the line reports a failure *before* the test body ran."""
    return bool(SETUP_ERROR_RX.search(line))


def looks_like_failure(line):
    """True if this line reports the named test failing."""
    low = line.lower()
    if SUMMARY_RX.search(low):
        return False
    fail_at = _marker_positions(low, FAIL_MARKERS)
    if not fail_at:
        return False
    pass_at = _marker_positions(low, PASS_MARKERS)
    if pass_at:
        # Both present: prefer the pass reading unless the failure marker leads.
        return min(fail_at) < min(pass_at)
    return True

def _match_span(line, name):
    """Return (start, end) where `name` appears as a whole identifier, else None.

    A bare `name in line` let `--test Foo` be satisfied by `FooBar`, certifying a
    test that never ran. Runner output surrounds a test name with `::`, `.`, `(`,
    whitespace and similar, so the boundary is "not a word character and not one
    of the characters a test name may itself contain".
    """
    for m in re.finditer(re.escape(name), line):
        before = line[m.start() - 1] if m.start() else " "
        after = line[m.end()] if m.end() < len(line) else " "
        # A dot BEFORE the name is a namespace separator, not part of the
        # identifier: `dotnet test --logger detailed` prints every test as
        # Namespace.Class.Method, so rejecting a leading dot rejected the most
        # common real-world log format outright. A dot AFTER still rejects,
        # because a match followed by `.` is a prefix of a longer qualified name.
        if not (before.isalnum() or before == "_") and \
           not (after.isalnum() or after in "_."):
            return m.start(), m.end()
    return None


def _verdict_text(line, name):
    """The runner's own text, with the matched test name removed.

    Marker words inside an identifier are not verdicts: `error_handling_is_logged`
    contains "error" and `success_is_logged` contains "success", and scanning the
    whole line let either certify itself with no verdict present anywhere.
    """
    span = _match_span(line, name)
    return line if span is None else line[:span[0]] + " " + line[span[1]:]


def looks_like_pass(line):
    """True if this line reports the named test passing."""
    low = line.lower()
    if SUMMARY_RX.search(low):
        return False
    pass_at = _marker_positions(low, PASS_MARKERS)
    if not pass_at:
        return False
    fail_at = _marker_positions(low, FAIL_MARKERS)
    if fail_at:
        return min(pass_at) < min(fail_at)
    return True

def _verdicts(log, name):
    """Every verdict the log carries for this name, in order.

    A name can appear in more than one test project — the 2026-07-27 change
    had two preservation pins sharing a name across the V1 and V2 handler test
    files. The previous implementation returned on the *first* line matching the
    direction it wanted, so a name that failed in one project and passed in the
    other was verified either way depending on which lane asked. That is the
    eleventh defect of this shape: verify the subset you can read, report success.
    """
    out = []
    for line in log.splitlines():
        if _match_span(line, name) is not None:
            text = _verdict_text(line, name)
            if looks_like_pass(text):
                out.append(True)
            elif looks_like_setup_error(line):
                # A test that never ran is not a test that failed: this is
                # execution.md's **wrong red**, not intended red.
                out.append("setup")
            elif looks_like_failure(text):
                out.append(False)
            else:
                out.append(None)
    return out


def _marked(log, name):
    """Only the occurrences that actually carry a verdict.

    A .NET failure block mentions the name twice: `Failed <FQN> [4 ms]`, then a
    stack-trace line `at <FQN>() in ...` with no marker at all. The first cut of
    the duplicate-name fix required *every* occurrence to agree and counted the
    unmarked stack line as disagreement, so ordinary red state stopped verifying
    (2026-07-30 session, two RED STATE NOT VERIFIED before a workaround). An
    unmarked mention is not a dissenting verdict; it is not a verdict.
    """
    return [x for x in _verdicts(log, name) if x is not None]


def observed_passing(log, name):
    """(seen, passed) — the mirror of observed_failing, for pin evidence.

    Every *verdict* must pass. A mixed result is not a pin baseline.
    """
    seen = bool(_verdicts(log, name))
    v = _marked(log, name)
    if not v:
        return seen, False
    return True, all(x is True for x in v)


def observed_failing(log, name):
    """(seen, failed) — mentioned at all, and did every verdict say failed?"""
    seen = bool(_verdicts(log, name))
    v = _marked(log, name)
    if not v:
        return seen, False
    return True, all(x is False for x in v)


def ambiguous_names(log, names):
    """Names whose occurrences disagree — reported so a mixed run cannot pass silently."""
    out = []
    for n in names:
        v = _marked(log, n)
        if len(v) > 1 and len(set(v)) > 1:
            out.append((n, len(v)))
    return out


# Headings that introduce tests whose evidence runs the OTHER way: a pin /
# characterization test asserts behavior that already exists, so it must be
# observed *passing*, not failing. Default extraction skips these sections (a
# pin in the red-state set is a false finding); --expect-pass reads only them.
PIN_HEADING_RX = re.compile(
    r"(preservation\s+pins?|pin\s+tests?|characterization\s+tests?"
    r"|must\s+pass\s+before\s+and\s+after)", re.I)
# Headings that return extraction to new-behavior tests. The `proposed…tests`
# arm is deliberately loose so it also matches the plan format's own
# "Proposed new/changed tests" parent heading, not just "Proposed tests".
NEW_HEADING_RX = re.compile(
    r"(new[-\s]behaviou?r\s+tests?|proposed\b[\w/&,\s-]*\btests?"
    r"|must\s+be\s+(observed\s+)?(red|failing))", re.I)
# Strips the markdown that can precede a section label: heading hashes, bullet
# markers, bold, inline code.
LABEL_LEAD_RX = re.compile(r"^\s*(?:#{1,6}\s+|[-*]\s+)?[`*_]*")
# A bullet (candidate test-name line) vs a section label.
BULLET_RX = re.compile(r"^\s*[-*]\s")
# One test name per bullet: a single identifier token, PascalCase or snake_case.
# The old form required an underscore, which silently dropped PascalCase names
# (e.g. dotnet ReportsTotalCount) — extraction then verified a subset while the
# verdict still read as a whole-plan pass. Scoping to the test section (below)
# is what makes the looser token safe.
# The terminator alternation once included a bare `-`, so a hyphenated name
# captured only its first stem — `capture-fails-when-zero` became `capture` —
# and `_match_span` then accepted that stem against *every* hyphenated name
# in the log, because `-` is a boundary. Two distinct tests collapsed to one
# and a single failing run certified both. A separator needs surrounding
# space; a hyphen inside a word does not.
NAME_RX = re.compile(r"\s*[-*]\s+[`*_]{0,3}([A-Za-z][\w.\-]*?[A-Za-z0-9])[`*_]{0,3}(?:\s*(?:—|–|:|\()|\s+-\s|\s*$)")
# Emphasis and separators are not optional in real plans: `- **Name** — why`,
# `- _Name_ — why` and `- Name: why` were each dropped silently, taking four of
# five names in one measured example.


def _section_label(line):
    """The line's content with leading markdown stripped, or None if it is prose.

    A label is what the line *starts with*, never merely what it contains.
    Scanning for the phrase anywhere was a fail-silent defect: a prose line
    mentioning characterization tests flipped the parser into skip mode and
    every following bullet was dropped from the extraction, while the verdict
    still reported success for the smaller set it had managed to read.
    """
    stripped = LABEL_LEAD_RX.sub("", line).strip()
    return stripped or None


def _is_heading(line, label):
    r"""True if the line introduces a section, not a test name.

    A section header is a known new/pin heading (which may be written as a
    bullet, e.g. `- \`New-behavior tests …\``), a markdown `#` heading, or any
    non-bullet, non-blank line (the plan's plain labels: "Existing behavior:",
    "Contract changes:"). Everything else is a candidate name bullet.
    """
    if PIN_HEADING_RX.match(label) or NEW_HEADING_RX.match(label):
        return True
    if line.lstrip().startswith("#"):
        return True
    if BULLET_RX.match(line):
        return False
    # A non-bullet line ends the section only if it is *label-shaped*: short, no
    # sentence punctuation, typically ending in a colon. Treating every prose
    # line as a boundary meant one explanatory sentence inside a test list
    # silently truncated it, and the checker then verified the shorter list and
    # reported success.
    # An indented line continues the bullet above it, whatever its length or
    # punctuation: a wrapped `- name — path: …; case: …` closed the section and
    # the checker verified the shorter list. Indentation is the markdown rule.
    if line[:1].isspace():
        return False
    text = (label or "").strip()
    if not text:
        return False
    # A label is a line that does not read as a sentence. The length ceiling made
    # `plan-format.md`'s own 76-character conditional label fail to close the
    # section, so copying the skeleton verbatim extracted the `n/a` coverage rows
    # as test names and sent the agent hunting for a test that never existed.
    return not text.rstrip().endswith((".", "!", "?"))


_PATH_SUB_RX = re.compile(r"^\s+[-*]\s+[`*_]*path[`*_]*\s*:\s*`([^`\n]+)`", re.I)


def _ident_rx(word):
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])")


def _stem(path):
    """`tests/Api.Tests/PublicDocTests.cs` -> `PublicDocTests`; the class or
    module a runner prints in front of the test name."""
    base = (path or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return base.split(".", 1)[0]


def _qualifier(line, name):
    """The token qualifying the name on this line (`Ns.Class.` in
    `Failed Ns.Class.Name`), or None when the runner printed the bare name."""
    span = _match_span(line, name)
    before = line[:span[0]] if span else ""
    m = re.search(r"(\S*\S)[.:/#\\]+$", before)
    return m.group(0).rstrip(".:/#\\") if m else None


def _carries_verdict(line, name):
    return _verdicts(line, name) not in ([], [None])


def scope_log(log, name, path):
    """(log for this name, state, the other qualifiers it ran under).

    `state` is `scoped` when some verdict line carries the planned file's
    class or module - only those lines are read; `outside` when every verdict
    line is qualified by something else - the name ran, but not as the
    planned test; `unscoped` when the runner prints bare names (jest, Go,
    TAP), where no scoping is possible and the bare match stands.
    """
    stem = _stem(path)
    inside, outside, bare = [], [], []
    for line in log.splitlines():
        span = _match_span(line, name)
        if span is None:
            continue
        if stem and _ident_rx(stem).search(line[:span[0]]):
            inside.append(line)
        elif _qualifier(line, name):
            outside.append(line)
        else:
            bare.append(line)
    out_q = sorted({_qualifier(l, name) for l in outside
                    if _carries_verdict(l, name)})
    if any(_carries_verdict(l, name) for l in inside):
        return "\n".join(inside), "scoped", out_q
    if out_q and not any(_carries_verdict(l, name) for l in bare):
        return "", "outside", out_q
    if not (inside or outside or bare):
        return log, "absent", []
    return log, "unscoped", []


def _one_line(text, cap=150):
    s = " ".join(text.split())
    return s if len(s) <= cap else s[:cap - 1] + "…"


def failure_reason(log, name, path=None):
    """The runner's own message for this test's failure, as one bounded line,
    or None. Report-only: the verdict cannot tell a planned reason from a
    wrong one, and one session wrote an ad-hoc parser three times to read
    these. A dotnet `Error Message:` block, pytest `E ` lines, or the text
    after ` - ` on the failing line itself."""
    lines = log.splitlines()
    stem = _stem(path) if path else None
    picks = []
    for i, line in enumerate(lines):
        span = _match_span(line, name)
        if span is None or not looks_like_failure(_verdict_text(line, name)):
            continue
        scoped = bool(stem) and bool(_ident_rx(stem).search(line[:span[0]]))
        picks.append((not scoped, i))
    # A runner can report one failure twice - xUnit's own `[xUnit.net …]
    # Name [FAIL]` block and the console logger's `Failed Name` with its
    # `Error Message:` - so take the first candidate that yields a message.
    for _unscoped, i in sorted(picks):
        why = _message_after(lines, i, name)
        if why:
            return _one_line(why)
    return None


_PREFIX_RX = re.compile(r"^\s*\[[^\]]*\]\s?")


def _message_after(lines, i, name):
    line = lines[i]
    tail = line[_match_span(line, name)[1]:]
    same = re.search(r"\s[-–—]\s+(\S.*)$", tail)
    if same:
        return same.group(1)
    # xUnit's diagnostic block puts the message straight under the name, every
    # line carrying the same `[xUnit.net hh:mm:ss]` prefix; the console
    # logger opens it with `Error Message:`.
    prefixed = bool(_PREFIX_RX.match(line))
    msg, collecting = [], prefixed
    for nxt in lines[i + 1:i + 16]:
        if prefixed and not _PREFIX_RX.match(nxt):
            break
        s = _PREFIX_RX.sub("", nxt).strip() if prefixed else nxt.strip()
        if re.match(r"(?i)^(stack trace|standard output|standard error)\s*:", s) \
                or re.match(r"(?i)^(passed|failed|skipped)\s", s) \
                or re.search(r"\[(?:FAIL|PASS|SKIP)\]\s*$", s):
            break
        head = re.match(r"(?i)^error message\s*:\s*(.*)$", s)
        if head:
            collecting = True
            if head.group(1):
                msg.append(head.group(1))
            continue
        if collecting and s:
            msg.append(s)
        elif not collecting and re.match(r"^E\s+\S", nxt):
            msg.append(nxt[1:].strip())
        if len(msg) >= 6:
            break
    return " ".join(msg)


_INVARIANTS_RX = re.compile(r"(?im)^\s*[-*]\s+[`*_]*invariants[`*_]*\s*:\s*(.*)$")


def invariant_suite(plan_path):
    """The command a plan names on its `- invariants:` line, or None when it
    names none (`none — <reason>`) or has no such line."""
    m = _INVARIANTS_RX.search(_read_text(plan_path))
    if not m or re.match(r"[`*_\s]*none\b", m.group(1), re.I):
        return None
    tick = re.search(r"`([^`\n]+)`", m.group(1))
    return (tick.group(1) if tick else m.group(1)).strip() or None


_RED_SUB_RX = re.compile(r"^\s+[-*]\s+[`*_]*red[`*_]*\s*:\s*(.*)$", re.I)
_CONSTRAINED_RX = re.compile(r"constrained\s+by\b", re.I)


def names_from_plan(path, want_pins=False, paths=None, constrained=None):
    """Pull test names out of *only* the relevant test section of a plan.

    Names are collected only while inside the wanted section — the new-behavior
    test section by default, the preservation-pin section under --expect-pass.
    Bullets in any other section (notably the "Existing behavior" citations the
    plan format mandates) are ignored: extracting those produced false "passed
    before implementation" / "not found" verdicts on fully compliant plans.

    Pin/characterization tests are kept out of the default (red-state) set two
    ways, because their evidence is green-then-still-green: bullets under a
    preservation-pin heading, and any `currently_`-prefixed name. Under
    --expect-pass those same `currently_` names are exactly what we want, so the
    prefix filter applies only outside pin mode.
    """
    text = _read_text(path)
    want = "pin" if want_pins else "new"
    found, skipped, unparsed, section = [], [], [], "other"
    last = None
    for line in text.splitlines():
        label = _section_label(line)
        if label is not None and _is_heading(line, label):
            if PIN_HEADING_RX.match(label):
                section = "pin"
            elif NEW_HEADING_RX.match(label):
                section = "new"
            else:
                section = "other"
            last = None
            continue
        if section != want:
            continue
        # An indented continuation is prose under a bullet, not another test.
        # `  - note: the boundary is exclusive.` was extracted as the test `note`,
        # and check-redstate then reported it "not found in the log" at 7.11 —
        # after approval and after the tests were written, with no diagnostic
        # naming the cause. Its `path:` is read, though: the name alone matched
        # a same-named test in another class.
        if line[:1].isspace() and line.lstrip()[:1] in "-*":
            pm = _PATH_SUB_RX.match(line)
            if pm and last and paths is not None:
                paths.setdefault(last, pm.group(1).strip())
            # `red: … constrained by <slice>` declares that an honest stub
            # already lets this test pass. A stub returns a default and is
            # never shaped to make a test fail, so the plan records the test
            # instead; one real plan specified a 132-line stub enum only to
            # keep one test red.
            rm = _RED_SUB_RX.match(line)
            if rm and last and constrained is not None \
                    and _CONSTRAINED_RX.search(rm.group(1)):
                constrained.add(last)
            continue
        m = NAME_RX.match(line)
        # The marker is recognised in every rendering an author writes:
        # `currently_x`, `Currently_X` and `CurrentlyReturnsX`. Extraction learned
        # PascalCase at finding #29 and this *classification* filter did not, so a
        # PascalCase observation read as a new-behaviour test — the same
        # fix-one-call-site shape as finding #36.
        if not m:
            # A bullet in a test section that yields no name is a plan defect, not
            # an absence: a fully-qualified `Ns.T::name`, a prose sentence, or a
            # generic like `Capture_Fails<Decimal>` all produced found=[] with
            # nothing reported, so the section read as empty and the tier, the
            # evidence lanes and the packet all agreed there were no tests.
            # Only a *bullet* that yields no name is a defect. Explanatory prose
            # between bullets is legitimate and must not be reported.
            body = line.strip().lstrip("-* ").strip()
            # A bullet that reads as a sentence — spaces before any separator, or
            # ending in terminal punctuation — is explanatory prose, which plans
            # legitimately put in a list. What must not vanish silently is a bullet
            # that *looks like a name and is not one*: a fully-qualified path, a
            # generic parameter, an unbalanced backtick.
            sentence = body.rstrip().endswith((".", "!", "?")) or (
                " " in body.split("—")[0].split(" - ")[0].strip())
            if BULLET_RX.match(line) and body and not sentence:
                unparsed.append(line.strip()[:70])
            if line.strip():
                last = None
            continue
        last = None
        if want_pins or not re.match(r"currently", m.group(1), re.I):
            found.append(m.group(1))
            last = m.group(1)
        else:
            # A `currently_`-prefixed name under the new-behaviour heading is
            # dropped here, and nothing told the author the prefix controls
            # extraction. Four planned tests silently became three, and the
            # red-state verdict then certified "all 3 observed failing" while a
            # named test had no evidence at all. Report it instead of losing it.
            skipped.append(m.group(1))
    return list(dict.fromkeys(found)), skipped, unparsed


def main(argv=None):
    """`argv` stands in for the command line when another checker runs this
    one in its own process, as `check-plan.py --next` does."""
    reclassified = False
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("check-redstate: missing log argument. Pass a log path or '-' for stdin.",
              file=sys.stderr)
        print("Use --help for usage.", file=sys.stderr)
        return 2
    if args[0] in ("-h", "--help"):
        print(__doc__.strip())
        return 0

    expect_pass = "--expect-pass" in args
    args = [a for a in args if a != "--expect-pass"]

    log_src = args[0]
    names, rest = [], args[1:]
    paths = {}
    constrained = set()
    suite = None
    while rest:
        flag = rest.pop(0)
        if flag == "--test" and rest:
            names.append(rest.pop(0))
        elif flag == "--tests-from" and rest:
            try:
                _plan = rest.pop(0)
                _found, _skipped, _unparsed = names_from_plan(
                    _plan, want_pins=expect_pass, paths=paths,
                    constrained=constrained)
                # Read in both lanes; only the verified-red branch prints it,
                # and the pin lane returns before that.
                suite = invariant_suite(_plan) or suite
                if _unparsed:
                    print(f"check-redstate: {len(_unparsed)} bullet(s) in the "
                          f"evidence section yielded no test name and were "
                          f"dropped: " + "; ".join(_unparsed[:4]))
                    print("    A fully-qualified name, a prose sentence or a "
                          "generic parameter is not a test name here. The section "
                          "would otherwise read as empty, and the tier, the "
                          "evidence lanes and the packet would all agree.")
                    return 2
                if _skipped:
                    # Not an error: the `currently_` prefix marks a characterization
                    # observation, which must *not* be demanded to fail (findings #29
                    # and #36). The defect was silence — the verdict said "all 3
                    # observed failing" over a plan naming four, and nothing said one
                    # had been reclassified. Report the reclassification, then verify
                    # the rest.
                    # Exit non-zero. Step 7.12 says "stop on any state other than
                    # intended red" and step 8's Enter demands intended red for
                    # *every* new-behaviour test the plan names — both key on this
                    # exit code. Reporting the reclassification while exiting 0 let
                    # an agent proceed with a named test never observed in either
                    # direction: the verdict said "all 3 observed failing" over a
                    # plan naming four.
                    reclassified = True
                    print(f"check-redstate: treated {len(_skipped)} `currently_`-"
                          f"prefixed name(s) as characterization observations, not "
                          f"new-behaviour tests: {', '.join(_skipped)}. They are not "
                          f"in the red-state set below. If any was meant as new "
                          f"behaviour, rename it; if it pins existing behaviour, move "
                          f"it under `Preservation pins`.")
                if expect_pass and not _found:
                    print(f"check-redstate: no preservation-pin names found in "
                          f"{_plan}. Write the `Preservation pins — must pass before "
                          f"and after` heading with one test name per bullet. When "
                          f"there are genuinely no pins, declare it on the heading "
                          f"line (`...: none — <reason>`) and do not run this lane "
                          f"at all: a plan that names no pin has nothing to verify, "
                          f"and this result is not a pass.")
                    return 2
                if not expect_pass and not _found:
                    print(f"check-redstate: {_plan} contributed no test names — "
                          f"the plan cross-check is not operating, so a test swapped "
                          f"between plan and implementation would pass unnoticed. "
                          f"Check the new-behavior heading and that names are bullets.")
                    return 2
                names.extend(_found)
            except OSError as exc:
                print(f"check-redstate: cannot read plan: {exc}")
                return 2
        else:
            print(f"check-redstate: unknown or incomplete argument: {flag}")
            return 2

    if not names:
        print("check-redstate: no test names given (--test NAME or --tests-from PLAN). "
              "Nothing to verify — this is a usage error, not a pass.")
        return 2

    try:
        log = sys.stdin.read() if log_src == "-" else _read_text(log_src)
    except OSError as exc:
        print(f"check-redstate: cannot read {log_src}: {exc}")
        return 2

    # A name with a planned `path:` is read from the lines carrying that file's
    # class or module. Bare-name matching verified a real pin on another
    # class's run, covering another document, at a path that did not exist.
    logs, outside, also, unscoped = {}, {}, {}, []
    for name in names:
        if name not in paths:
            logs[name] = log
            continue
        scoped, state, quals = scope_log(log, name, paths[name])
        logs[name] = scoped
        if state == "outside":
            outside[name] = quals
        elif state == "scoped" and quals:
            also[name] = quals
        elif state == "unscoped":
            unscoped.append(name)
    checked = [n for n in names if n not in outside]
    if unscoped:
        print(f"check-redstate: could not scope {len(unscoped)} name(s) to their "
              f"planned file — the log prints them with no class or module, so "
              f"the bare name was matched: {', '.join(unscoped)}")
    for name, quals in also.items():
        print(f"check-redstate: {name} also runs outside its planned file "
              f"(as {', '.join(quals)}); only `{paths[name]}`'s verdict was read.")

    def _outside_report():
        print(f"  ran only outside its planned file ({len(outside)}):")
        for name, quals in outside.items():
            print(f"    {name} — planned in `{paths[name]}`, ran as "
                  f"{', '.join(quals)}")
        print("    That is a same-named test in another class or module, not "
              "the planned one. Correct the plan's path or name, or run the "
              "planned test.")

    def _reasons(failed):
        if not failed:
            return
        print("check-redstate: why each failed — the runner's first message; the "
              "verdict cannot tell a planned reason from a wrong one:")
        for name in failed:
            why = failure_reason(log, name, paths.get(name))
            print(f"  {name} — {why or 'no message in the log'}")

    if expect_pass:
        # Pin / characterization evidence: the named tests assert behavior that
        # ALREADY exists, so the proof is green-against-the-old-implementation.
        amb = [(n, c) for n in checked for _n, c in ambiguous_names(logs[n], [n])]
        ok, red, unclear, missing = [], [], [], []
        for name in checked:
            seen, passed = observed_passing(logs[name], name)
            if passed:
                ok.append(name)
            elif not seen:
                missing.append(name)
            elif observed_failing(logs[name], name)[1]:
                red.append(name)
            else:
                unclear.append(name)
        if not red and not missing and not unclear and not amb and not outside:
            print(f"check-redstate: pins seen passing: {', '.join(ok)}")
            print(f"check-redstate: all {len(ok)} pin test(s) observed PASSING against the "
                  f"current implementation — preservation baseline captured. Re-run the same "
                  f"tests after the change; they must still pass.")
            return 2 if reclassified else 0
        _reasons(red)
        print("check-redstate: PIN BASELINE NOT VERIFIED.")
        if outside:
            _outside_report()
        if amb:
            print(f"  occurrences disagree ({len(amb)}): " +
                  ", ".join(f"{n} ({c} occurrences)" for n, c in amb))
            print("    The name runs in more than one test project and the results "
                  "differ. Rename so each pin identifies one test, or verify each "
                  "project's log separately — a mixed run is not a baseline.")
        if red:
            print(f"  failed against the current implementation ({len(red)}): {', '.join(red)}")
            print("    Read why each failed, above. A failure of the setup or the environment, "
                  "such as a database at another version or a host that did not start, is fixed "
                  "there and the pins run again: the pin may be right. Any other failure, on a "
                  "run made after the change, in a pin that passed before it, means that the "
                  "change broke something: stop and report it, and leave the pin as it is. "
                  "Before the change it means that the pin says something the code never did: "
                  "correct it in the plan first, or you will 'preserve' behavior that was never "
                  "there.")
        if unclear:
            print(f"  mentioned without a pass/fail marker ({len(unclear)}): {', '.join(unclear)}")
            print("    The name appears in the log but no line reports a verdict for it — "
                  "this is an unreadable run, not a failing pin. Check the runner's output "
                  "format rather than the test.")
        if missing:
            print(f"  not found in the log ({len(missing)}): {', '.join(missing)}")
            print("    An unrun pin proves nothing about preservation.")
            if not any(re.search(r"(?i)\b(pass|ok|✓)", l) for l in log.splitlines()
                       if not SUMMARY_RX.search(l.lower())):
                print("    The log has no per-test result lines at all, only a summary. "
                      "Re-run with per-test output (dotnet: --logger "
                      "\"console;verbosity=detailed\"; pytest: -v; go: -v) — a summary "
                      "names no test, so nothing can be verified from it.")
        return 1

    failing, passing, absent, setup = [], [], [], []
    held, broke = [], []
    for name in checked:
        if name in constrained:
            # Declared to pass on the honest stub: it must have run and
            # passed. Failing is not good enough either - the plan says
            # otherwise, and a failure nobody predicted is a wrong red.
            seen, passed = observed_passing(logs[name], name)
            (held if passed else broke if seen else absent).append(name)
            continue
        seen, failed = observed_failing(logs[name], name)
        if failed:
            failing.append(name)
        elif any(x == "setup" for x in _marked(logs[name], name)):
            # execution.md's **wrong red**: the failure came from setup, so the
            # assertion never ran. Reporting it as "passed before implementation"
            # sent the agent to look for behaviour that already exists.
            setup.append(name)
        elif seen:
            passing.append(name)
        else:
            absent.append(name)

    if setup:
        print("check-redstate: RED STATE NOT VERIFIED.")
        print(f"  errored before the test body ran ({len(setup)}): "
              f"{', '.join(setup)}")
        print("    This is `wrong red`: the failure comes from setup, a fixture, "
              "the environment, or an unrelated defect, so no assertion executed. "
              "Fix the harness and re-run; a test that never ran is not a test "
              "that failed.")
        return 1

    if not passing and not absent and not outside and not broke:
        if failing:
            print(f"check-redstate: new tests seen failing: {', '.join(failing)}")
        _reasons(failing)
        if held:
            print(f"check-redstate: {len(held)} test(s) the plan declares constrained by "
                  f"a later slice passed on the stubs, as declared, and have not been "
                  f"seen red: {', '.join(held)}")
        if reclassified:
            # Printing "red state verified" and exiting 2 put a verdict the packet
            # copies verbatim (worked-change.md:108) on a run the same command
            # refuses to certify — a conformant packet recording verified red state
            # from an uncertified run. Say the uncertified thing.
            print(f"check-redstate: {len(failing)} of the plan's new test(s) "
                  f"observed failing, but a `currently_`-prefixed name was "
                  f"reclassified out of the set — RED STATE NOT VERIFIED for every "
                  f"test the plan names.")
            return 2
        if suite:
            # The stubs are the first code of the change that can break a
            # standing rule, and this run is the one every plan makes on them.
            # Said here because a sentence in the skill is thousands of tokens
            # back by now: one layering violation written with the stubs was
            # found at the last phase's verification.
            print(f"check-redstate: the plan names an invariant suite — run "
                  f"`{suite}` now, on the stubs, before the step 7.12 pause. A "
                  f"failure is a finding for the human, with the candidate fixes, "
                  f"before any edit to the plan.")
        print(f"check-redstate: all {len(failing)} new test(s) observed failing — "
              f"red state verified. (That they failed for the *right* reason is "
              f"still the reviewer's read.)")
        return 0

    _reasons(failing)
    print("check-redstate: RED STATE NOT VERIFIED.")
    if outside:
        _outside_report()
    if broke:
        print(f"  declared constrained by a later slice, but not observed passing "
              f"({len(broke)}): {', '.join(broke)}")
        print("    The plan's `red:` line says an honest stub already lets it pass. "
              "It did not: correct the line to the failure the plan expects, or find "
              "why it fails.")
    amb = [(n, c) for n in checked for _n, c in ambiguous_names(logs[n], [n])]
    if amb:
        print(f"  occurrences disagree: " + ", ".join(
            f"{n} ({c} occurrences)" for n, c in amb))
        print("    The same name runs in more than one test project with differing "
              "results. Red state is not verified by whichever copy failed first.")
    if passing:
        print(f"  passed before implementation ({len(passing)}): {', '.join(passing)}")
        print("    A new test that passes before the implementation exists is a finding: "
              "either the behavior already existed and the plan missed it, or the test "
              "asserts nothing.")
    if absent:
        print(f"  not found in the log ({len(absent)}): {', '.join(absent)}")
        print("    Either the test was never run, or the name differs from the plan. "
              "An unrun test is not a detector.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
