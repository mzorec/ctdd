#!/usr/bin/env python3
"""CTDD continue (Stop hook, opt-in).

A change made with ctdd stops for the human at a closed list of moments: the
gate, the red pause and the checkpoints of a phased plan, an amendment, a
question or a finding, and the hold-out. Anywhere else, an agent that ends its
turn has stopped for nothing, and the human finds out only when they next
look. Measured over six weeks of real changes, most of the time a change took
was spent waiting on the human, and some dozens of those waits were stops no
rule had asked for.

So when a turn ends, this hook asks `check-plan.py` where the change stands,
from the files beside its plan, and sends the agent back to work when nothing
is owed to the human. It blocks a stop only when every one of these holds:

- the last thing the human gave the session was a go-ahead: an approval, a
  release, a "continue". Anything else leaves the stop alone: a side task, a
  question, "stop there", a message typed while the agent was working that
  says so, a tool call they refused, an interruption;
- the agent then edited or ran something;
- its last message asks nothing and names no finding;
- `ctdd-change` ran in this session, and its plan is approved at its current
  revision;
- the files say the next step is the agent's own.

It also lets the stop stand when the harness says a stop hook already
continued this turn, or the transcript shows this hook did since the human
last spoke; in plan mode; at a subagent's stop; while a background task or a
scheduled wake-up is pending, which is waiting and not stopping; and when
anything at all fails. It reads and never writes. It never approves anything
and never answers a question.

Under a phased plan it is silent from the release of the pause to the saved
verification, because the files cannot tell a finished phase from the middle
of one. It is silent as well about a change amended after its packet was
saved, unless its plan skips the red pause: the release on record is the
finished change's.

0.61.0 blocked after any turn that had done work. An independent review the
day it shipped showed what that meant: told "commit and stop there for
today", the agent committed, stopped, and was sent back to the plan. The
human's last word decides now, and a go-ahead is the only word that lets the
hook speak.

It ships opt-in, as the `Stop` entry of `hooks/hooks.json.example`: whatever
`hooks/hooks.json` registers runs in every session that has the plugin on.
"""

import importlib.util
import json
import os
import re
import sys
from pathlib import Path

MARK = "CTDD: this change stops only at"
MESSAGE = (MARK + " the gate, a phase checkpoint, an amendment, a question or a finding, "
           "or the hold-out. The plan is approved at its current revision and none of "
           "those applies here. {next} Carry on without waiting. If you do need the human, "
           "ask it as a Decision prompt and stop again.")
# A turn that called none of these edited nothing and ran nothing.
WORK = ("Edit", "Write", "MultiEdit", "NotebookEdit", "Bash", "PowerShell")

# A go-ahead is short, opens with a word of assent or of release, and carries
# no word that holds the agent back or sends it elsewhere. "ok" is one. "ok,
# but first fix the typo", "yes, then stop" and "go on?" are not.
GO_AHEAD_WORDS = 12
_GO = re.compile(r"^\W*(?:yes|y|yep|yeah|ok|okay|k|go|go on|go ahead|continue|proceed|approved?|"
                 r"do it|sure|fine|agreed?|lgtm|next|carry on|keep going|implement|phases?|all|"
                 r"both)\b", re.I)
_HOLD = re.compile(r"\b(?:stop|wait|pause|hold|halt|cancel|abort|later|enough|don'?t|do not|"
                   r"not yet|not now|only|but|except|instead|first)\b|\?", re.I)
# What the human did that is theirs and is never a go-ahead: refusing a tool
# call, or dismissing a question.
NOT_A_GO_AHEAD = "[the human refused]"
_REFUSED = "The user doesn't want to"
_ANSWERED = ("Your questions have been answered", "The user answered", "User has answered")
_ANSWER = re.compile(r'"[^"\n]*"="([^"\n]*)"')
# What the harness writes into the session as a user record of its own.
_HARNESS = ("<task-notification", "<system-reminder", "<local-command", "Caveat:",
            "This session is being continued", "Stop hook feedback", "<agent-message",
            "<cross-session", "<side-sessions-event", "<ci-monitor-event",
            "<user-prompt-submit-hook")

# How far up from the end of the agent's last message a question still counts
# as what the message ends on. A printed Decision prompt puts under its
# question up to four options, a line of detail for each, its recommendation
# and a line saying free text is accepted.
CLOSING_LINES = 20
# The run states the workflow stops on, in any case and however the agent
# joins or counts them, the break point it has no state for, and its token for
# a claim nothing verified, in the workflow's own capitals: "has not run yet"
# is an ordinary sentence of a progress report, and `NOT RUN` is a finding.
_FINDING = re.compile(r"\b(?i:compile[ -]red|wrong[ -]red|premature[ -]green|pin fail\w*|"
                      r"broken pins?|weakened[ -]green|outside the (?:approved )?plan)\b"
                      r"|\bNOT RUN\b")
_DECISION = re.compile(r"(?mi)^[ \t>*_#-]*decision\b")
# What a message quotes and does not say: a fenced block, closed or left open,
# and a code span. A question mark in there is a nullable type or a query
# string, and reports of work in a typed language end on those all the time.
_FENCE = re.compile(r"(?ms)^[ \t]*```.*?^[ \t]*```[ \t]*$|^[ \t]*```.*\Z")
_SPAN = re.compile(r"`[^`\n]*`")
# Bytes read from the end of the transcript to find the turn that is ending,
# doubled until the human's last input is in them, and no further than this.
_TAIL = 1 << 20
_TAIL_MAX = 1 << 26


def _sibling(name, module):
    """A script beside this one, loaded as a module."""
    spec = importlib.util.spec_from_file_location(
        module, Path(__file__).resolve().parent / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def go_ahead(text):
    """True when what the human said releases the agent to carry on, and says
    nothing else."""
    text = (text or "").strip()
    if not text or len(text.split()) > GO_AHEAD_WORDS:
        return False
    return bool(_GO.match(text)) and not _HOLD.search(text)


def asks(said):
    """True when the agent's last message asks the human something, or names
    one of the states the workflow stops on."""
    said = said or ""
    prose = [_SPAN.sub("", line) for line in _FENCE.sub("", said).splitlines()
             if not line.lstrip().startswith("|")]      # a table row is quoted too
    lines = [line for line in prose if line.strip()]
    closing = "\n".join(lines[-CLOSING_LINES:])
    if "?" in closing:
        return True
    if _DECISION.search(closing):
        return True
    return bool(_FINDING.search(said))


def _records(path, size):
    """(the records in the transcript's last `size` bytes, oldest first;
    whether that reached the start of the file)."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        start = max(0, fh.tell() - size)
        fh.seek(start)
        lines = fh.read().split(b"\n")
    records = []
    for raw in lines:
        if not raw.strip():
            continue
        try:
            record = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            continue    # the first line of a window is cut somewhere in its middle
        if isinstance(record, dict):
            records.append(record)
    return records, start == 0


def _texts(content):
    """The text a message carries, whether it is a string or a list of blocks."""
    if isinstance(content, str):
        return [content]
    return [c.get("text") or "" for c in content or []
            if isinstance(c, dict) and c.get("type") == "text"]


def _origin(holder):
    """Who a record says it came from, when it says: `human`, `peer`,
    `task-notification`."""
    origin = holder.get("origin")
    return origin.get("kind") if isinstance(origin, dict) else None


def human_input(record):
    """What the human gave the session in this record, as text, or None when
    the record is not theirs.

    Theirs: a message they typed; one they typed while the agent was working,
    which the harness records as a queued command and not as a user record;
    their answer to a question tool; a tool call they refused; an
    interruption. Not theirs, though it arrives as a user record: a tool's
    result, a task's notification, another session's message, a compaction
    summary, a hook's feedback, a subagent's prompt."""
    if record.get("isSidechain"):
        return None
    if record.get("type") == "attachment":
        queued = record.get("attachment")
        if not isinstance(queued, dict) or queued.get("type") != "queued_command":
            return None
        if queued.get("isMeta") or queued.get("commandMode", "prompt") != "prompt":
            return None
        if _origin(queued) not in (None, "human"):
            return None
        return str(queued.get("prompt") or "").strip() or None
    if record.get("type") != "user" or record.get("isMeta") or record.get("isCompactSummary"):
        return None
    if _origin(record) not in (None, "human"):
        return None
    content = (record.get("message") or {}).get("content")
    results = [c for c in content if isinstance(c, dict) and c.get("type") == "tool_result"] \
        if isinstance(content, list) else []
    for result in results:
        text = " ".join(_texts(result.get("content"))).lstrip()
        if text.startswith(_REFUSED):
            return NOT_A_GO_AHEAD
        if text.startswith(_ANSWERED):
            return " ".join(_ANSWER.findall(text)) or NOT_A_GO_AHEAD
    if results:
        return None     # an ordinary tool result, with or without a note attached
    text = " ".join(_texts(content)).strip()
    if not text or text.startswith(_HARNESS):
        return None
    return text


def this_turn(path):
    """(released, worked, pushed, said) for the turn that is ending: whether
    the last thing the human gave was a go-ahead, whether the agent edited or
    ran anything since, whether this hook already sent it back to work since,
    and the last thing it said. With no human input in reach, nothing is
    released."""
    size = _TAIL
    while True:
        records, whole = _records(path, size)
        given = [(n, text) for n, text in ((n, human_input(r)) for n, r in enumerate(records))
                 if text is not None]
        if given or whole or size >= _TAIL_MAX:
            break
        size *= 2
    if not given:
        return False, False, False, ""
    at, text = given[-1]
    worked = pushed = False
    said = ""
    for record in records[at + 1:]:
        if record.get("isSidechain"):
            continue
        content = (record.get("message") or {}).get("content")
        if record.get("type") == "user":
            pushed = pushed or any(MARK in line for line in _texts(content))
        elif record.get("type") == "assistant":
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and block.get("name") in WORK:
                    worked = True
                elif block.get("type") == "text" and (block.get("text") or "").strip():
                    said = block["text"]
    return go_ahead(text), worked, pushed, said


def decide(payload):
    """The message that sends the agent back to work, or None to let the stop
    stand. The checks run from the cheapest to the dearest."""
    if payload.get("hook_event_name", "Stop") != "Stop":
        return None     # a subagent's stop is not the change's
    if payload.get("stop_hook_active"):
        return None     # one push per stop, never two
    if payload.get("permission_mode") == "plan":
        return None
    if payload.get("background_tasks") or payload.get("session_crons"):
        return None     # waiting on its own work, or on a wake-up it scheduled
    said = payload.get("last_assistant_message")
    if isinstance(said, str) and said.strip() and asks(said):
        return None
    released, worked, pushed, last_text = this_turn(payload["transcript_path"])
    if not released:
        return None     # the human's last word was not a go-ahead
    if pushed:
        return None
    if not (isinstance(said, str) and said.strip()) and asks(last_text):
        return None     # a harness that hands over no last message
    if not worked:
        return None     # nothing was edited or run since the go-ahead
    cwd = payload.get("cwd") or os.getcwd()
    os.chdir(cwd)       # the plan's path, and the files beside it, are read from here
    resume = _sibling("ctdd-resume.py", "ctdd_resume_for_continue")
    check_plan = resume._check_plan()
    plan_dir = check_plan.plan_dir(cwd)
    others = []
    stems = resume.plan_stems(os.path.join(cwd, plan_dir), check_plan, others)
    if not stems:
        return None     # no plan to find, so the whole transcript is not read at all
    ran, stem = resume.read_transcript(payload["transcript_path"], plan_dir, stems, others)
    if not ran or stem is None:
        return None
    found = check_plan.next_step(f"{plan_dir}/{stem}.md")
    if found.get("stop") != "none":
        return None     # waiting at one of its stops, or `--next` could not read it
    return MESSAGE.format(next=check_plan.next_lines(found)[1])


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
        message = decide(payload) if isinstance(payload, dict) else None
    except Exception:
        return 0
    if message:
        print(json.dumps({"decision": "block", "reason": message}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
