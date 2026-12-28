#!/usr/bin/env python3
"""Tests for ctdd-continue.py, the Stop hook that sends an agent back to work
when it ends a turn inside an approved change with nothing owed to the human.

Run:  python3 -m unittest hooks.test_ctdd_continue
Stdlib only. Each case builds a throwaway project with a plan folder, leaves
beside the plan what a change has at one point, writes a synthetic transcript
(the record shapes are the harness's; every name in them is made up), runs the
hook as the harness does, with the payload on stdin, and reads back the block
or the silence.

Why the hook exists: the workflow stops for the human at a closed list of
moments, and nothing held an agent to that list. The payload below is the one
a real session handed a stop hook on 2026-11-25, and a block there did
continue the turn.

Why half of these tests exist: 0.61.0 blocked after any turn that had done
work, and an independent review the day it shipped showed it sending an agent
back to the plan after the human had said to stop. The shapes of what a human
gives a session, a queued message, a refusal, an answer to a question tool,
were counted in real transcripts before the hook was rewritten around them.
"""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOOK = str(HERE / "ctdd-continue.py")
NL = chr(10)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The project, the plan fixtures and the transcript records are the ones the
# resume hook's tests use, so the two hooks cannot drift apart on what a
# session looks like.
R = _load("resume_tests_for_continue", HERE / "test_ctdd_resume.py")
F = R.F
SKIP = F.NEXT_PLAN.replace("red pause: pause", "red pause: skip")
PHASED = F.NEXT_PLAN.replace("red pause: pause", "red pause: phased")
MARK = "CTDD: this change stops only at"
REPORT = "The pins are written."


def human(text="go on", origin="human"):
    """A message the human typed. The harness marks whose a user record is."""
    record = R.said(text)
    if origin:
        record["origin"] = {"kind": origin}
    return record


def agent(text):
    return R.said([{"type": "text", "text": text}], role="assistant")


def ran(command="python3 check-plan.py docs/plans/orders.md --next"):
    """A turn's worth of work that also names the plan: one shell command."""
    return R.tool_call(command=command)


def feedback(text):
    """What the harness writes into the transcript when a stop hook blocks."""
    record = R.said("Stop hook feedback:" + NL + text)
    record["isMeta"] = True
    return record


def queued(text, origin="human", mode="prompt", meta=False):
    """A message that arrived while the agent was working. The harness records
    it as an attachment, and writes no user record for it."""
    record = {"type": "attachment", "attachment": {
        "type": "queued_command", "commandMode": mode, "prompt": text,
        "origin": {"kind": origin}, "delivery_id": "d1", "source_uuid": "s1"}}
    if meta:
        record["attachment"]["isMeta"] = True
    return record


def result(text, error=False, also=None):
    """A tool's result, which arrives as a user record."""
    content = [{"type": "tool_result", "tool_use_id": "toolu_02", "content": text,
                "is_error": error}]
    if also:
        content.append({"type": "text", "text": also})
    return {"type": "user", "message": {"role": "user", "content": content}}


REFUSAL = ("The user doesn't want to proceed with this tool use. The tool use was rejected "
           "(eg. if it was a file edit, the new_string was NOT written to the file). STOP what "
           "you are doing and wait for the user to tell you how to proceed.")


def answered(*pairs):
    """The human's answer to a question tool, as the harness hands it back."""
    said = " ".join(f'"{q}"="{a}"' for q, a in pairs)
    return result("Your questions have been answered: " + said
                  + ". You can now continue with the user's answers in mind.")


class Case(unittest.TestCase):

    def setUp(self):
        self.p = R.Project(self)

    def stop(self, transcript, project=None, **overrides):
        """Run the hook as the harness does: the payload on stdin, and the
        process started somewhere that is not the project."""
        project = project or self.p
        payload = {"session_id": "0f1e", "transcript_path": transcript,
                   "cwd": str(project.root), "hook_event_name": "Stop",
                   "stop_hook_active": False, "permission_mode": "default",
                   "last_assistant_message": REPORT,
                   "background_tasks": [], "session_crons": [],
                   "effort": {"level": "medium"}, "prompt_id": "0a1b"}
        payload.update(overrides)
        for key in [k for k, v in payload.items() if v is None]:
            del payload[key]
        return subprocess.run([sys.executable, HOOK], input=json.dumps(payload),
                              cwd=project.elsewhere, env=R.clean_env(), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=60)

    def pushed(self, result_):
        self.assertEqual(0, result_.returncode, result_.stderr)
        self.assertTrue(result_.stdout.strip(), "expected the agent to be sent back to work, "
                                                "got silence")
        out = json.loads(result_.stdout)
        self.assertEqual(["decision", "reason"], sorted(out))
        self.assertEqual("block", out["decision"])
        return out["reason"]

    def assert_silent(self, result_):
        self.assertEqual("", result_.stdout.strip(), "expected the stop to stand")
        self.assertEqual("", result_.stderr.strip())
        self.assertEqual(0, result_.returncode)

    def working(self, upto="pins", text=F.NEXT_PLAN, said=REPORT):
        """A session that invoked ctdd-change, was told to go on, ran something
        that names the plan, and is now ending its turn."""
        self.p.plan("orders", upto, text)
        return self.p.transcript(R.skill_call(), human(), ran(), agent(said))

    def session(self, *records):
        """The same session with the turn's records given: the plan stands
        where the hook would block, so what the records hold decides."""
        if not getattr(self, "_planned", False):
            self.p.plan("orders", "pins")
            self._planned = True
        return self.p.transcript(R.skill_call(), *records)


class PushTests(Case):
    """The stretches where nothing is owed to the human, so the stop is blocked."""

    def test_between_the_approval_and_the_failing_tests_it_sends_the_agent_on(self):
        reason = self.pushed(self.stop(self.working("pins")))
        self.assertEqual(
            "CTDD: this change stops only at the gate, a phase checkpoint, an amendment, a "
            "question or a finding, or the hold-out. The plan is approved at its current "
            "revision and none of those applies here. Next: 7.9–7.11: write the new-behavior "
            "tests through `ctdd-tests`, run them before implementing, save the run to "
            "orders.redstate.log and verify it with check-redstate. Carry on without waiting. "
            "If you do need the human, ask it as a Decision prompt and stop again.", reason)

    def test_right_after_the_approval_it_sends_the_agent_to_the_pins(self):
        reason = self.pushed(self.stop(self.working("approval")))
        self.assertIn(" Next: 7.5–7.7: write the preservation pins", reason)

    def test_during_implementation_of_a_plan_that_skips_the_pause(self):
        reason = self.pushed(self.stop(self.working("red", SKIP)))
        self.assertIn(" Next: 8: implement what the plan approves, then 8.3:", reason)

    def test_during_implementation_after_a_single_pause_was_released(self):
        reason = self.pushed(self.stop(self.working("release")))
        self.assertIn(" Next: 8: implement what the human released, then 8.3:", reason)

    def test_a_change_amended_after_its_packet_waits_at_the_pause_again(self):
        """The release on record was the finished change's. With the
        amendment's new test written and failing, the agent stopped for the
        pause, and the hook would have sent it on to build."""
        for pause, blocks in (("pause", False), ("phased", False), ("skip", True)):
            said = "red pause: " + pause
            for left in (self.p.root / "docs/plans").glob("orders*"):
                left.unlink()
            old = self.p.plan("orders", "packet", F.NEXT_PLAN.replace("red pause: pause", said))
            self.p.put("orders.packet.md", f"Approved plan: docs/plans/orders.md@{old}" + NL)
            t = self.p.transcript(R.skill_call(), human(), ran(), agent(REPORT))
            self.assert_silent(self.stop(t))
            self.p.put("orders.md", F.NextStepTests.AMENDED.replace("red pause: pause", said))
            gate = subprocess.run([sys.executable, R.CHECK_PLAN, "docs/plans/orders.md", "--gate"],
                                  cwd=str(self.p.root), env=R.clean_env(), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=60)
            self.assertEqual(gate.returncode, 0, gate.stdout)
            new = re.search(r"plan revision ([0-9a-f]{12})", gate.stdout).group(1)
            tok = re.search(r"Gate token: ([0-9a-f]{8})", gate.stdout).group(1)
            with open(self.p.root / "docs/plans/orders.approval.log", "a", encoding="utf-8",
                      newline=NL) as fh:
                fh.write(f'Approved by: "approve" (typed at the gate); plan: '
                         f'docs/plans/orders.md@{new}; gate-token: {tok}' + NL)
            if blocks:
                self.assertIn(f"orders.packet.md names revision {old} and not {new}",
                              self.pushed(self.stop(t)))
            else:
                self.assert_silent(self.stop(t))

    def test_between_the_saved_verification_and_the_packet(self):
        reason = self.pushed(self.stop(self.working("verify")))
        self.assertIn(" Next: 8.3: re-run the preservation pins", reason)
        reason = self.pushed(self.stop(self.working("pins-after")))
        self.assertIn(" Next: 9: the review packet (9.3", reason)
        self.assertIn("9.1 owes no stop", reason)

    def test_a_holdout_declined_at_the_gate_owes_no_stop_at_step_nine(self):
        """Until 0.61.0 a declined hold-out stopped at 9.1 for a hand check."""
        declined = F.NEXT_HOLDOUT.replace("- result: pending", "- result: declined by human")
        reason = self.pushed(self.stop(self.working("pins-after", declined)))
        self.assertIn(" Next: 9: the review packet (9.3", reason)

    def test_the_block_names_the_plan_the_session_named_last(self):
        self.p.plan("orders", "packet")
        self.p.plan("refunds", "pins")
        t = self.p.transcript(R.skill_call(), human(),
                              ran("python3 check-plan.py docs/plans/orders.md"),
                              ran("python3 check-plan.py docs/plans/refunds.md"),
                              agent(REPORT))
        self.assertIn("refunds.redstate.log", self.pushed(self.stop(t)))

    def test_every_kind_of_edit_and_command_counts_as_work(self):
        """One tool each. A turn that only read, searched or loaded a skill
        edited nothing and ran nothing."""
        self.p.plan("orders", "pins")
        named = ran()       # names the plan, in an earlier turn that asked a question
        for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Bash", "PowerShell"):
            t = self.p.transcript(R.skill_call(), human("which plan is this"), named,
                                  agent("The orders plan."), human(),
                                  R.tool_call(tool, file_path="src/a.cs"), agent(REPORT))
            self.pushed(self.stop(t))
        for tool in ("Read", "Grep", "Glob", "Skill", "TodoWrite"):
            t = self.p.transcript(R.skill_call(), human("which plan is this"), named,
                                  agent("The orders plan."), human(),
                                  R.tool_call(tool, file_path="src/a.cs"), agent(REPORT))
            self.assert_silent(self.stop(t))

    def test_a_spec_named_after_the_plan_does_not_take_its_place(self):
        """The resume hook's plan list is this hook's too. A spec named last was
        read as the plan: its lint fails, so the agent was sent to fix a spec.
        Named last, a file of no plan now leaves the stop standing, as 0.66.1
        did, whatever its name: the first build of 0.66.2 sent the agent back
        to the plan here."""
        self.p.plan("orders", "pins")
        self.p.put("orders.spec.md", R.SPEC)
        t = self.p.transcript(R.skill_call(), human(), ran(),
                              R.tool_call("Read", file_path="docs/plans/orders.spec.md"),
                              agent(REPORT))
        self.assert_silent(self.stop(t))

    def test_new_work_written_in_the_plan_folder_is_not_sent_back(self):
        """Found by the cold read of 0.66.2. The human gave other work with a
        word the hook takes for a go-ahead, and the agent wrote its file in the
        plan folder: a spec, or a trivial declaration. 0.66.1 let the stop
        stand, since it took that file for the plan; read past it to the plan
        in flight, the hook would send the agent back to a change the human
        had left."""
        self.p.plan("orders", "pins")
        for said, name, text in (
                ("ok, now write the refunds spec", "refunds-design.md", R.SPEC),
                ("ok, now write the refunds spec", "refunds-design.md",
                 "Follows docs/plans/orders.md." + R.NL + R.SPEC),
                ("ok, now draft orders.v2", "orders.v2.md", R.SPEC),
                ("ok, fix the log typo", "log-typo.md",
                 "Risk: trivial \u2014 one word in a log message, no behavior changes." + R.NL)):
            self.p.put(name, text)
            t = self.p.transcript(R.skill_call(), human(), ran(), human(said),
                                  R.tool_call("Write", file_path="docs/plans/" + name,
                                              content=text),
                                  agent(REPORT))
            self.assert_silent(self.stop(t))
            together = [{"type": "assistant", "message": {"id": "msg_66", "role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_6" + str(i), "name": tool, "input": inputs}]}}
                for i, (tool, inputs) in enumerate((
                    ("Write", {"file_path": "docs/plans/" + name, "content": text}),
                    ("Read", {"file_path": "docs/plans/orders.md"})))]
            t = self.p.transcript(R.skill_call(), human(), ran(), human(said), *together,
                                  agent(REPORT))
            self.assert_silent(self.stop(t))


class UnreadableFileTests(Case):
    def test_a_file_in_the_plan_folder_that_cannot_be_read_leaves_the_stop(self):
        """Found by the third cold read of 0.66.2. A folder named like a `.md`
        file fell out of both of the resume hook's lists, so naming it last,
        after the human gave other work, sent the agent back to the plan."""
        self.p.plan("orders", "pins")
        (self.p.root / self.p.plan_dir / "refunds-design.md").mkdir()
        t = self.p.transcript(R.skill_call(), human(), ran(), human("ok, now write the refunds spec"),
                              R.tool_call(command="ls docs/plans/refunds-design.md"),
                              agent(REPORT))
        self.assert_silent(self.stop(t))


class GoAheadTests(Case):
    """The human's last word decides. A go-ahead is the only one that lets the
    hook speak, and every case here was either measured or found by review."""

    def test_an_approval_a_release_and_a_continue_are_go_aheads(self):
        for said in ("approve", "Approved.", "ok", "yes", "go on", "continue", "proceed",
                     "implement phase 1 and 2", "all phases", "phase 2", "keep going",
                     "approve with the note limit at 200", "Yes, go ahead"):
            t = self.session(human(said), ran(), agent(REPORT))
            self.pushed(self.stop(t))

    def test_told_to_stop_it_stops(self):
        """From the review of 0.61.0: told `commit and stop there for today`,
        the agent committed, said it was stopping as asked, and was sent back
        to the plan."""
        for said in ("commit and stop there for today", "ok, stop there", "yes but wait for me",
                     "go on to the validator then pause", "ok, but first fix the typo",
                     "continue later", "don't continue yet", "approve only the first phase"):
            t = self.session(human(said), ran("git commit -m orders"),
                             agent("Committed. Stopping as you asked."))
            self.assert_silent(self.stop(t, last_assistant_message="Committed. Stopping as "
                                                                   "you asked."))

    def test_a_side_task_is_not_the_change(self):
        """From the same review: `leave the orders change and fix the README
        typo`, one edit, and the hook sent the agent back to the orders plan."""
        t = self.session(human(), ran(), agent(REPORT),
                         human("leave the orders change and fix the README typo"),
                         R.tool_call("Edit", file_path="README.md", old_string="teh",
                                     new_string="the"), agent("Fixed the typo."))
        self.assert_silent(self.stop(t, last_assistant_message="Fixed the typo."))

    def test_a_question_from_the_human_is_not_a_go_ahead(self):
        t = self.session(human(), ran(), agent(REPORT), human("ok to squash these two tests?"),
                         ran("git log --oneline"), agent("Yes, they assert the same thing."))
        self.assert_silent(self.stop(t, last_assistant_message="Yes, they assert the same "
                                                               "thing."))

    def test_a_long_message_that_opens_with_ok_is_an_instruction(self):
        said = ("ok and rename the handler to SetOrderStateHandler everywhere it is used in "
                "the application and the test projects")
        t = self.session(human(said), ran(), agent("Renamed."))
        self.assert_silent(self.stop(t, last_assistant_message="Renamed."))

    def test_a_message_typed_while_the_agent_worked_is_the_humans_last_word(self):
        """The harness records it as a queued command and writes no user
        record: 39 of 42 found in real transcripts had none. 0.61.0 looked for
        user records only, so `stop there`, typed mid-turn, was never seen."""
        t = self.session(human(), ran(), queued("stop there"), ran(), agent("Stopped."))
        self.assert_silent(self.stop(t, last_assistant_message="Stopped."))
        t = self.session(human("what is left"), ran(), queued("ok go on"), ran(), agent(REPORT))
        self.pushed(self.stop(t))

    def test_a_queued_message_that_is_not_the_humans_is_not_their_word(self):
        """Task notifications and other sessions' messages are queued the same
        way, with another origin or another mode."""
        for other in (queued("stop there", origin="peer"),
                      queued("<task-notification>done</task-notification>",
                             origin="task-notification", mode="task-notification"),
                      queued("stop there", origin="human", mode="task-notification"),
                      queued("stop there and update the task list", meta=True)):
            t = self.session(human(), ran(), other, ran(), agent(REPORT))
            self.pushed(self.stop(t))

    def test_a_refused_tool_call_is_the_human_saying_no(self):
        """From the review: an edit refused with `leave that file alone and
        wait` counted as work, and the agent was told to carry on."""
        t = self.session(human(), ran(), R.tool_call("Edit", file_path="src/a.cs"),
                         result(REFUSAL, error=True), agent("I will leave that file alone."))
        self.assert_silent(self.stop(t, last_assistant_message="I will leave that file alone."))
        told = ("The user doesn't want to proceed with this tool use. The tool use was "
                "rejected. To tell you how to proceed, the user said: leave that file alone")
        t = self.session(human(), ran(), R.tool_call("Edit", file_path="src/a.cs"),
                         result(told, error=True), ran(), agent("Left alone."))
        self.assert_silent(self.stop(t, last_assistant_message="Left alone."))

    def test_an_interruption_is_the_human_stepping_in(self):
        t = self.session(human(), ran(), human("[Request interrupted by user]", origin=None),
                         agent("Stopped where you interrupted."))
        self.assert_silent(self.stop(t, last_assistant_message="Stopped where you "
                                                               "interrupted."))

    def test_an_answer_to_a_question_tool_is_read_as_what_it_says(self):
        """Stops are offered as selectable options, so an approval is as often
        a selection as a typed word. The harness hands it back as a tool
        result naming the question and the answer."""
        go = answered(("Approve this plan?", "Approve"))
        t = self.session(human("add the order-state endpoint"), ran(), go, ran(), agent(REPORT))
        self.pushed(self.stop(t))
        other = answered(("Where do the pins go?", "In the integration project"))
        t = self.session(human(), ran(), other, ran(), agent(REPORT))
        self.assert_silent(self.stop(t))
        both = answered(("Approve this plan?", "Approve"), ("Hold-out?", "Decline, but wait"))
        t = self.session(human(), ran(), both, ran(), agent(REPORT))
        self.assert_silent(self.stop(t))

    def test_a_dismissed_question_is_not_an_answer(self):
        t = self.session(human(), ran(), result(REFUSAL, error=True), ran(), agent(REPORT))
        self.assert_silent(self.stop(t))

    def test_what_the_harness_writes_is_not_the_humans_word(self):
        """Each of these arrives as a user record. None opens a turn of the
        human's, so the go-ahead before it still stands and the work after it
        still counts."""
        compacted = R.said("Summary of the session so far: the orders change was planned.")
        compacted["isCompactSummary"] = True
        # A skill's text arrives this way when the agent loads one, which the
        # workflow has it do at step 7. Taking it for the human's word would
        # silence the hook for the rest of every turn that wrote a test.
        skill = R.said("Base directory for this skill: C:/plugins/ctdd/skills/ctdd-tests"
                       + NL + NL + "# ctdd-tests" + NL + "Write tests as the spec.")
        skill["isMeta"] = True
        for written in (human("<task-notification>build done</task-notification>",
                              origin="task-notification"),
                        human("stop there", origin="peer"),
                        compacted, skill,
                        R.said("This session is being continued from a previous conversation."),
                        human("<system-reminder>The task list is stale.</system-reminder>",
                              origin=None),
                        human("<local-command-stdout>ok</local-command-stdout>", origin=None),
                        feedback("another hook's note")):
            t = self.session(human(), written, ran(), agent(REPORT))
            self.pushed(self.stop(t))

    def test_a_notification_after_a_push_does_not_earn_a_second_one(self):
        """From the review: pushed once, then a task's notification, a command
        and a plain report gave a second block, because the notification was
        taken for the human opening a new turn."""
        notice = human("<task-notification>build done</task-notification>",
                       origin="task-notification")
        t = self.session(human(), ran(), agent(REPORT),
                         feedback(MARK + " the gate. Next: 7.9. Carry on."),
                         ran(), agent("Still on it."), notice, ran(), agent("The build is in."))
        self.assert_silent(self.stop(t, last_assistant_message="The build is in."))

    def test_a_message_with_no_origin_is_read_as_typed(self):
        """A session run from the command line hands its message over with no
        origin, and so do older transcripts."""
        t = self.session(human("go on", origin=None), ran(), agent(REPORT))
        self.pushed(self.stop(t))


class SilenceTests(Case):
    """Every other case where the stop stands. Each starts from a state the
    hook would otherwise block, so the one condition under test decides."""

    def test_it_pushes_once_and_never_twice(self):
        t = self.working()
        self.pushed(self.stop(t))
        self.assert_silent(self.stop(t, stop_hook_active=True))

    def test_its_own_feedback_since_the_humans_word_counts_as_the_push(self):
        """The harness's flag is one witness and the transcript is another: a
        stop this hook already blocked is in the turn as its feedback."""
        t = self.session(human(), ran(), agent(REPORT),
                         feedback(MARK + " the gate. Next: 7.9. Carry on."),
                         ran(), agent("Still on it."))
        self.assert_silent(self.stop(t))
        earlier = self.session(human(), ran(), agent("Done."),
                               feedback(MARK + " the gate. Next: 7.9. Carry on."),
                               human("keep going"), ran(), agent(REPORT))
        self.pushed(self.stop(earlier))

    def test_plan_mode_is_left_alone(self):
        t = self.working()
        self.assert_silent(self.stop(t, permission_mode="plan"))
        self.pushed(self.stop(t, permission_mode="acceptEdits"))

    def test_a_pending_background_task_or_wakeup_is_waiting_not_stopping(self):
        t = self.working()
        self.assert_silent(self.stop(t, background_tasks=[{"id": "b1", "type": "shell"}]))
        self.assert_silent(self.stop(t, session_crons=[{"id": "c1"}]))

    def test_a_subagents_stop_is_not_the_changes(self):
        self.assert_silent(self.stop(self.working(), hook_event_name="SubagentStop"))

    def test_a_question_in_the_closing_lines_stands(self):
        t = self.working()
        self.assert_silent(self.stop(t, last_assistant_message=(
            "The repository has two test projects." + NL + NL
            + "Which one should the pins go in?" + NL
            + "1. Shop.Tests (recommended: the handler's tests are there)" + NL
            + "2. Shop.IntegrationTests" + NL + "Free text is fine too.")))

    def test_a_long_decision_prompt_stands(self):
        """From the review: a question, three options with a line of detail
        each, a recommendation and a free-text line were more than the eight
        closing lines 0.61.0 looked at, and the prompt was blocked."""
        prompt = ["Phase 1 is in.", "", "How far should I continue?"]
        for n, label in enumerate(("Phase 2 only", "Phases 2 and 3", "Correct phase 1 first",
                                   "Stop here"), 1):
            prompt += [f"{n}. {label}.", "   It builds on what is there and stops at its "
                                         "checkpoint.", "   Nothing else changes."]
        prompt += ["Recommended: none, this one is yours.", "Free text is fine too."]
        self.assert_silent(self.stop(self.working(), last_assistant_message=NL.join(prompt)))

    def test_a_question_far_above_the_closing_lines_does_not(self):
        """A report that opened by quoting the human's question is not asking."""
        report = ["You asked: why two test projects?"] + [f"- step {n} done" for n in range(24)]
        self.pushed(self.stop(self.working(), last_assistant_message=NL.join(report)))

    def test_a_question_mark_in_quoted_code_is_not_a_question(self):
        """A report of work in a typed language ends on nullable types and
        query strings all the time. What a message quotes, in a fenced block,
        a code span or a table row, is not what it says."""
        t = self.working()
        fence = "`" * 3
        for said in (
                "Phase 1 is in. The handler now takes `string? note` and passes it on.",
                "The repository method changed:" + NL + fence + "csharp" + NL
                + "public Task<OrderStateChange> SetStateAsync(int number, string? note)" + NL
                + fence + NL + "The build passes.",
                # No code span here: only being a table row keeps this mark out.
                "Both tests are green." + NL + NL + "| File | Intended change |" + NL
                + "| --- | --- |" + NL + "| Handler.cs | Maps a missing outcome (null?) to 404. |",
                "The diff so far, cut where it gets long:" + NL + fence + "diff" + NL
                + "+    string? note = null;"):
            self.pushed(self.stop(t, last_assistant_message=said))
        self.assert_silent(self.stop(t, last_assistant_message=(
            "The repository method changed:" + NL + fence + "csharp" + NL
            + "public Task SetStateAsync(int number, string? note)" + NL + fence + NL
            + "Should the note be trimmed here or in the handler?")))

    def test_a_printed_decision_prompt_stands_without_a_question_mark(self):
        t = self.working()
        self.assert_silent(self.stop(t, last_assistant_message=(
            "The pins are written." + NL + "**Decision** — where the regression test goes:"
            + NL + "- beside the handler tests" + NL + "- in the integration project")))

    def test_a_named_finding_stands(self):
        """Each state the workflow stops on, as an agent writes it: joined by
        a hyphen, counted, conjugated."""
        t = self.working()
        for said in ("The new test passed before any code was written: premature green.",
                     "That is a premature-green run.",
                     "The stubs do not build: compile red.",
                     "It is compile-red until the port has the member.",
                     "The run is wrong red: it fails on a missing fixture.",
                     "A wrong-red run, on a missing fixture.",
                     "The assertion was loosened to pass: weakened-green.",
                     "currently_accepts_note_of_500 is a broken pin.",
                     "Two broken pins after the change.",
                     "State: pin fail.",
                     "One pin failed against the unchanged code.",
                     "Green was reached by loosening an assertion: weakened green.",
                     "A target file changed outside the approved plan.",
                     "Verification: NOT RUN — the build agent is offline."):
            self.assert_silent(self.stop(t, last_assistant_message=said))

    def test_not_run_is_the_workflows_token_and_not_the_phrase(self):
        """A progress report says what has not run yet in ordinary words. The
        finding is the token the workflow writes, in its capitals."""
        t = self.working()
        self.pushed(self.stop(t, last_assistant_message=(
            "The pins are written. The whole suite has not run yet: it waits for the last "
            "phase.")))
        self.assert_silent(self.stop(t, last_assistant_message=(
            "The pins are written. Contract validator: NOT RUN — no validator is "
            "configured.")))

    def test_with_no_last_message_in_the_payload_the_transcript_is_asked(self):
        self.pushed(self.stop(self.working(), last_assistant_message=None))
        asking = self.working(said="Which test project should the pins go in?")
        self.assert_silent(self.stop(asking, last_assistant_message=None))

    def test_a_turn_that_edited_nothing_and_ran_nothing_stands(self):
        """Told to go on, the agent read a file and reported. Nothing was
        edited or run, so there is no work to send it back to: whatever it
        said is a finished turn."""
        named = ran()
        only_read = self.session(human("which plan is this"), named, agent("The orders plan."),
                                 human(), R.tool_call("Read", file_path="tests/a_tests.cs"),
                                 agent("It covers a note of exactly 500 characters."))
        self.assert_silent(self.stop(only_read))
        edited = self.session(human("which plan is this"), named, agent("The orders plan."),
                              human(), R.tool_call("Edit", file_path="tests/a_tests.cs",
                                                   old_string="a", new_string="b"),
                              agent("It covers a note of exactly 500 characters."))
        self.pushed(self.stop(edited))

    def test_work_before_the_humans_word_is_not_this_turns(self):
        t = self.session(human(), ran(), agent(REPORT), human("go on"),
                         agent("On it in a moment."))
        self.assert_silent(self.stop(t, last_assistant_message="On it in a moment."))

    def test_a_tool_result_is_not_the_humans_message(self):
        """A tool's result arrives as a user record, and the harness can attach
        a note of its own to it as text. Taking that for the human's word would
        hide the go-ahead before it. The first version of this test had no
        text beside the result, and passed with the condition deleted."""
        note = "<system-reminder>The task list has not been updated recently.</system-reminder>"
        t = self.session(human(), ran(), result("ok", also="Done, and one more thing."),
                         result("ok", also=note), agent(REPORT))
        self.pushed(self.stop(t))

    def test_a_subagents_records_are_not_the_turns(self):
        """Older transcripts hold a subagent's records beside the session's own,
        marked as a side chain. Its prompt is not the human's word, and what
        it ran is not what the agent ran."""
        prompt = human("Find where notes are validated.")
        prompt["isSidechain"] = True
        self.pushed(self.stop(self.session(human(), ran(), prompt, agent(REPORT))))
        named = ran()
        search = R.tool_call(command="grep -rn note src/")
        search["isSidechain"] = True
        t = self.session(human("which plan is this"), named, agent("The orders plan."),
                         human(), search, agent("In the command validator."))
        self.assert_silent(self.stop(t))

    def test_a_session_that_never_ran_ctdd_change_stands(self):
        self.p.plan("orders", "pins")
        t = self.p.transcript(human(), ran(), agent(REPORT))
        self.assert_silent(self.stop(t))
        t = self.p.transcript(R.skill_call("ctdd:ctdd-tests"), human(), ran(), agent(REPORT))
        self.assert_silent(self.stop(t))

    def test_with_no_plan_to_find_it_stands(self):
        self.p.plan("orders", "pins")
        t = self.p.transcript(R.skill_call(), human(), ran("dotnet build"), agent("It builds."))
        self.assert_silent(self.stop(t))
        empty = R.Project(self)
        t = empty.transcript(R.skill_call(), human(), ran(), agent("It builds."))
        self.assert_silent(self.stop(t, project=empty))

    def test_at_the_gate_it_stands(self):
        self.assert_silent(self.stop(self.working(None)))
        t = self.working("red")
        self.p.put("orders.md", F.with_amendment(
            F.NEXT_PLAN.replace("500 pass", "500 and fewer pass"),
            "- A1. Old: 500 pass. New: 500 and fewer pass."))
        self.assert_silent(self.stop(t))
        t = self.working("red")
        self.p.put("orders.md", F.NEXT_PLAN.replace(
            "BLOCKING — I will not guess: none — answered before approval" + NL, ""))
        self.assert_silent(self.stop(t))

    def test_at_the_red_pause_it_stands(self):
        self.assert_silent(self.stop(self.working("red")))
        self.assert_silent(self.stop(self.working("intended")))

    def test_at_a_finding_the_files_show_it_stands(self):
        """A pin that fails against the unchanged code, a new test that already
        passes, a pin the change broke. The agent may report any of them in
        words no pattern knows, so the files decide: 0.61.0 read all three as
        the agent's own next step."""
        plain = "One of the saved runs does not look right."
        t = self.working("pins")
        self.p.put("orders.pinstate.log", F.PIN_RED)
        self.assert_silent(self.stop(t, last_assistant_message=plain))
        t = self.working("red")
        self.p.put("orders.redstate.log", F.NEW_GREEN)
        self.assert_silent(self.stop(t, last_assistant_message=plain))
        t = self.working("verify")
        self.p.put("orders.pinstate-after.log", F.PIN_RED)
        self.assert_silent(self.stop(t, last_assistant_message=plain))

    def test_during_a_phased_implementation_it_stands(self):
        """The files cannot tell a finished phase from the middle of one, so a
        checkpoint and a needless stop look the same, and the hook is silent."""
        t = self.working("release", PHASED)
        self.assert_silent(self.stop(t))
        with open(self.p.root / "docs" / "plans" / "orders.approval.log", "a",
                  encoding="utf-8", newline=NL) as fh:
            fh.write('Phase 3 released by: "all of them"' + NL)
        self.assert_silent(self.stop(t))
        self.pushed(self.stop(self.working("verify", PHASED)))

    def test_at_a_holdout_that_still_waits_it_stands(self):
        self.assert_silent(self.stop(self.working("pins-after", F.NEXT_HOLDOUT)))
        failed = F.NEXT_HOLDOUT.replace("- result: pending", "- result: failed — 33.33 is off")
        self.assert_silent(self.stop(self.working("pins-after", failed),
                                     last_assistant_message="The sealed run is back."))

    def test_at_the_handover_it_stands(self):
        self.assert_silent(self.stop(self.working("packet")))

    def test_anything_that_fails_is_silence(self):
        self.p.plan("orders", "pins")
        self.assert_silent(self.stop(str(self.p.root / "no-such-transcript.jsonl")))
        self.assert_silent(self.stop(self.working(), cwd=str(self.p.root / "no-such-folder")))
        for raw in ("not json", "[1, 2]", ""):
            r = subprocess.run([sys.executable, HOOK], input=raw, cwd=self.p.elsewhere,
                               env=R.clean_env(), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
            self.assert_silent(r)

    def test_it_writes_nothing(self):
        t = self.working()
        folder = self.p.root / "docs" / "plans"
        before = {f.name: f.read_bytes() for f in folder.iterdir()}
        self.pushed(self.stop(t))
        self.assertEqual(before, {f.name: f.read_bytes() for f in folder.iterdir()})


RISKY = F.NEXT_PLAN.replace("Risk: normal ·", "Risk: high-risk ·")


class BreakCheckTests(Case):
    """0.65.0: a plan marked `high-risk` owes the break check between its green
    tests and 8.3, and the files say `none` there, as they do for the rest of
    step 8. The hook itself did not change. These show what it does with the
    two stops the check brings: a break whose right answer the plan does not
    give, which check-breaks sends to 8.6, and a wait for a run in progress."""

    def setUp(self):
        super().setUp()
        try:
            made = subprocess.run(["git", "init", "-q", str(self.p.root)], capture_output=True,
                                  timeout=30).returncode == 0
        except (OSError, subprocess.SubprocessError):
            made = False
        if not made:
            self.skipTest("git is not available: check-breaks reads only a work tree")

    def test_an_owed_break_check_is_the_agents_own_step(self):
        reason = self.pushed(self.stop(self.working("release", RISKY)))
        self.assertIn(" Next: 8: implement what the human released, then the break check, then "
                      "8.3: run the verification and save it to orders.verify.log. The break "
                      "check: once the tests are green, run python3 ", reason)
        self.assertIn('/check-breaks.py" "docs/plans/orders.md" and do what it prints.', reason)

    def test_a_finding_from_it_stands_the_way_an_8_6_finding_does(self):
        """8.6 states the finding and offers the candidate fixes as a Decision
        prompt, and the hook stands on that prompt or on a question, as it
        does for any 8.6 finding during step 8. The files cannot tell an open
        break from a finding, so a finding said as a plain report is sent back
        once, told to ask it as a Decision prompt, and the next stop stands."""
        decide = ("Break 3 went unnoticed, and the plan does not say which answer is right."
                  + NL + "**Decision** — what a note of exactly 500 characters gets:"
                  + NL + "- accepted, as the code does now" + NL + "- refused, as step 2 reads")
        self.assert_silent(self.stop(self.working("release", RISKY, said=decide),
                                     last_assistant_message=decide))
        asking = "Break 3 went unnoticed. Should a note of exactly 500 characters be refused?"
        self.assert_silent(self.stop(self.working("release", RISKY, said=asking),
                                     last_assistant_message=asking))
        plain = "Break 3 went unnoticed, and the plan does not say which answer is right."
        reason = self.pushed(self.stop(self.working("release", RISKY, said=plain),
                                       last_assistant_message=plain))
        self.assertIn("If you do need the human, ask it as a Decision prompt and stop again.",
                      reason)
        again = self.p.transcript(R.skill_call(), human(), ran(), agent(plain), feedback(reason),
                                  ran(), agent(plain))
        self.assert_silent(self.stop(again, last_assistant_message=plain))

    def test_waiting_for_a_running_break_check_is_never_a_loop(self):
        """A run holds its lock for as long as it runs; this holds it the way
        check-breaks does. Run in the background, the wait is the harness's
        pending task and the stop stands. With nothing pending, the agent is
        sent back once with the line that says to wait, and its next stop
        stands: one push per word of the human's, never two."""
        self.p.plan("orders", "release", RISKY)
        breaks = R._load("check_breaks_for_the_hook_tests",
                         HERE.parent / "scripts" / "check-breaks.py")
        lock = breaks.hold(str(self.p.root / "docs" / "plans" / "orders.breaks.log"))
        self.addCleanup(lock.close)
        waiting = "The break check is running."
        t = self.p.transcript(R.skill_call(), human(), ran(), agent(waiting))
        self.assert_silent(self.stop(t, last_assistant_message=waiting,
                                     background_tasks=[{"id": "b1", "type": "shell"}]))
        reason = self.pushed(self.stop(t, last_assistant_message=waiting))
        # The hook appends "Carry on without waiting."; the line it follows
        # says what to do meanwhile, so the two no longer disagree.
        self.assertIn(" Next: 8: the break check is still running; python3 ", reason)
        self.assertIn('/check-breaks.py" "docs/plans/orders.md" --verify says when it has ended. '
                      "Run --next again then. Until it has, start nothing that builds or tests "
                      "this checkout, and write no file that its `build:` or `test:` commands "
                      "read. Carry on without waiting.", reason)
        self.assertNotIn("Wait for it", reason)
        again = self.p.transcript(R.skill_call(), human(), ran(), agent(waiting), feedback(reason),
                                  ran(), agent(waiting))
        self.assert_silent(self.stop(again, last_assistant_message=waiting))
        self.assert_silent(self.stop(t, last_assistant_message=waiting, stop_hook_active=True))

    def test_a_finished_change_is_not_reopened_when_its_lines_move_on(self):
        """The breaks were answered and the packet saved; then the code they
        broke was not in the checkout any more, as from another branch. The
        change read as one whose break check has not finished, with the stop
        `none`, which sends an agent back to work it has handed over."""
        rev = self.p.plan("orders", "packet", RISKY)
        breaks = R._load("check_breaks_answered_once",
                         HERE.parent / "scripts" / "check-breaks.py")
        listed = ("test: run\n\n## 1. the limit\nfile: src/rule.txt\nas written:\n```\n"
                  "limit = 500\n```\nbroken:\n```\nlimit = 501\n```\n")
        self.p.put("orders.breaks.txt", listed)
        self.p.put("orders.breaks.log", json.dumps(
            {"n": 1, "entry": breaks.entry_hash(breaks.parse_list(listed)[1][0]),
             "outcome": "noticed", "by": ["a"]}) + "\n")
        t = self.p.transcript(R.skill_call(), human(), ran(), agent("Done."))
        # Until a packet names the revision, the check is unfinished as before.
        reason = self.pushed(self.stop(t, last_assistant_message="Done."))
        self.assertIn("the break check this plan owes has not finished", reason)
        self.p.put("orders.packet.md", f"Approved plan: docs/plans/orders.md@{rev}\n")
        self.assert_silent(self.stop(t, last_assistant_message="Done."))

    # A journal as the real check-breaks writes one, for break 1 of
    # `src/rule.txt`: its shape is that script's own.
    ORIGINAL, BROKEN = b"limit = 500\n", b"limit = 501\n"
    CHANGED = b"limit = 501\n# a line someone else wrote meanwhile\n"

    def journal(self, project, held):
        """Leave the journal of break 1 beside `orders.md`, and the file
        holding `held`, as a run that ended there would."""
        breaks = R._load("check_breaks_writes_the_journal",
                         HERE.parent / "scripts" / "check-breaks.py")
        (project.root / "src").mkdir(exist_ok=True)
        (project.root / "src" / "rule.txt").write_bytes(held)
        breaks.write_journal(
            str(project.root / "docs" / "plans" / "orders.breaks.journal"),
            types.SimpleNamespace(rel="src/rule.txt", original=self.ORIGINAL,
                                  broken=self.BROKEN), 1)

    def test_a_file_left_broken_on_a_plan_that_does_not_owe_it_is_put_back(self):
        t = self.working("release")
        self.journal(self.p, self.BROKEN)
        reason = self.pushed(self.stop(t))
        self.assertIn('/check-breaks.py" "docs/plans/orders.md" --restore. Carry on without '
                      "waiting.", reason)
        self.assertEqual(self.BROKEN, (self.p.root / "src" / "rule.txt").read_bytes())

    def test_a_broken_file_changed_since_stands_for_the_human(self):
        """Whether to write the original back over the change or keep it is
        the human's to say, owed check or not, so the stop stands. Both
        scripts are the real ones. The same journal with the file still
        broken sends the agent back, so the silence is the verdict the hook
        read and not a script that did not load."""
        for text in (RISKY, F.NEXT_PLAN):
            with self.subTest(owes=text is RISKY):
                p = self.p if text is RISKY else R.Project(self)
                subprocess.run(["git", "init", "-q", str(p.root)], capture_output=True,
                               timeout=30)
                p.plan("orders", "release", text)
                t = p.transcript(R.skill_call(), human(), ran(), agent(REPORT))
                self.journal(p, self.CHANGED)
                self.assert_silent(self.stop(t, project=p))
                self.assertEqual(self.CHANGED, (p.root / "src" / "rule.txt").read_bytes())
                self.journal(p, self.BROKEN)
                reason = self.pushed(self.stop(t, project=p))
                self.assertIn('/check-breaks.py" "docs/plans/orders.md" --restore', reason)
                self.assertEqual(self.BROKEN, (p.root / "src" / "rule.txt").read_bytes())

    def test_a_journal_that_cannot_be_used_stands_for_the_human(self):
        """A journal no run wrote: nothing can put a file back from it, so
        the stop stands, where a made-up journal once read as a file still
        broken and sent the agent to `--restore`."""
        t = self.working("release")
        (self.p.root / "docs" / "plans" / "orders.breaks.journal").write_text(
            "{}" + NL, encoding="utf-8")
        self.assert_silent(self.stop(t))

    def test_under_a_phased_plan_an_owed_break_check_still_stands(self):
        self.assert_silent(self.stop(self.working(
            "release", RISKY.replace("red pause: pause", "red pause: phased"))))


class BreakCheckOutsideAWorkTreeTests(Case):
    """check-breaks refuses outside a work tree. The hook runs check-plan in its
    own process, so a refusal there must stay a note: the hook still exits 0
    and says what it would say anywhere else."""

    def test_a_refusal_from_check_breaks_does_not_reach_the_hooks_exit(self):
        try:
            inside = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"],
                                    capture_output=True, cwd=str(self.p.root), timeout=30)
        except (OSError, subprocess.SubprocessError):
            inside = None
        if inside is not None and inside.returncode == 0:
            self.skipTest("the temporary folder lies inside a git work tree")
        reason = self.pushed(self.stop(self.working("release", RISKY)))
        self.assertIn(" Next: 8: implement what the human released, then the break check, then "
                      "8.3:", reason)
        self.p.plan("orders", "verify", RISKY)
        t = self.p.transcript(R.skill_call(), human(), ran(), agent(REPORT))
        reason = self.pushed(self.stop(t))
        self.assertIn(" Next: 8: the break check this plan owes has not finished (", reason)


class TurnTests(unittest.TestCase):
    """The turn is found from the end of the transcript, which runs to a
    hundred megabytes: these read it in this process with the tail shortened."""

    def setUp(self):
        self.hook = _load("ctdd_continue_under_test", HOOK)
        self.p = R.Project(self)

    def test_a_long_turn_is_read_back_to_the_humans_word(self):
        filler = [R.tool_call("Read", file_path=f"src/file{n}.cs") for n in range(400)]
        t = self.p.transcript(R.skill_call(), human(), ran(), *filler, agent("Done."))
        self.hook._TAIL = 2000
        self.assertEqual((True, True, False, "Done."), self.hook.this_turn(t))

    def test_with_the_humans_word_out_of_reach_nothing_is_released(self):
        """A turn longer than the limit is a long autonomous one. The hook does
        not guess what the human last said: it leaves the stop alone."""
        early = [ran()] + [R.tool_call("Read", file_path=f"src/file{n}.cs") for n in range(400)]
        t = self.p.transcript(R.skill_call(), human(), *early, agent("Done."))
        self.hook._TAIL = self.hook._TAIL_MAX = 2000
        self.assertEqual((False, False, False, ""), self.hook.this_turn(t))

    def test_a_go_ahead_is_short_assents_and_holds_nothing_back(self):
        for said in ("ok", "Yes.", "go ahead", "approve", "implement phase 1 and 2", "all of them"):
            self.assertTrue(self.hook.go_ahead(said), said)
        for said in ("", "thanks", "stop", "ok stop", "yes?", "1", "Domain, approve",
                     "no", "not yet", "ok " + "and then this " * 6):
            self.assertFalse(self.hook.go_ahead(said), said)


class RegistrationTests(unittest.TestCase):
    """The hook is opt-in: it is in the example files and not in the
    `hooks/hooks.json` every session with the plugin on loads."""

    def example(self, name):
        text = (HERE / name).read_text(encoding="utf-8")
        body = NL.join(l for l in text.split(NL) if not l.lstrip().startswith("#"))
        return json.loads(body)

    def test_it_is_not_registered_for_every_session(self):
        config = json.loads((HERE / "hooks.json").read_text(encoding="utf-8"))
        self.assertNotIn("Stop", config["hooks"])
        self.assertNotIn("ctdd-continue", json.dumps(config))

    def test_both_example_files_offer_it_on_stop(self):
        for name in ("hooks.json.example", "hooks.windows.json.example"):
            entries = self.example(name)["hooks"].get("Stop")
            self.assertIsNotNone(entries, f"{name} has no Stop entry")
            self.assertEqual(1, len(entries), name)
            hook = entries[0]["hooks"][0]
            self.assertEqual("command", hook["type"], name)
            self.assertIn('"${CLAUDE_PLUGIN_ROOT}/hooks/ctdd-continue.py"', hook["command"], name)
            self.assertNotIn("matcher", entries[0], f"{name}: a Stop hook takes no matcher")

    def test_the_example_command_reaches_the_script(self):
        """Claude Code runs a hook's command in a shell, so it is run here the
        same way, with this interpreter standing in for the launcher."""
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("no bash to run the hook's command through")
        command = self.example("hooks.json.example")["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertTrue(command.startswith("python3 "), command)
        command = ('"' + Path(sys.executable).as_posix() + '" ' + command[len("python3 "):]) \
            .replace("${CLAUDE_PLUGIN_ROOT}", HERE.parent.as_posix())
        p = R.Project(self)
        p.plan("orders", "pins")
        t = p.transcript(R.skill_call(), human(), ran(), agent(REPORT))
        payload = {"transcript_path": t, "cwd": str(p.root), "hook_event_name": "Stop",
                   "stop_hook_active": False, "permission_mode": "default",
                   "last_assistant_message": REPORT}
        r = subprocess.run([bash, "-c", command], input=json.dumps(payload),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, env=R.clean_env())
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual("block", json.loads(r.stdout)["decision"])


if __name__ == "__main__":
    unittest.main()
