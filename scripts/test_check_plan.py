#!/usr/bin/env python3
"""Tests for check-plan.py — pinning the section checks, the trivial-skip
exemption, the newline bypass fix, and the new trivial-vs-diff cross-check.

Run:  python3 scripts/test_check_plan.py   (or via pytest)
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = str(Path(__file__).resolve().parent / "check-plan.py")
NL = chr(10)

FULL_PLAN = """Allow one capture below the authorized amount while preserving over-capture rejection.
Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required
BLOCKING — I will not guess: none — answered before approval
Proceeding unless you object:
- zero capture rejected
Business requirement: allow one capture below the authorized amount
Intended behavior: capture accepts 0 < amount <= authorized and moves to CAPTURED
Risk level: normal — money path
Existing behavior (openapi.yaml; CaptureTests.cs):
- x
Behavior flow:
Current flow:
1. capture requires amount == authorized
Flow after change:
1. (changed) capture accepts 0 < amount <= authorized
Assumptions:
- y
Uncovered / ambiguous:
- z
Structure:
- Types: none new.
- Ports: none touched.
- Configuration: none.
Known gaps: none — the caller contract is covered
New-behavior tests — must be observed failing first:
- t
Case coverage not reached: none — every applicable row is covered
Preservation pins — must pass before and after: none
Contract changes: none
NFR budgets touched: none
Implementation slices:
- a.cs — accept the lower amount; turns green: `t`
Verification:
- invariants: none — this fixture has no rule suite
- `dotnet test --filter t` — expected: passes after the slice lands
Hold-out: not required — read path
Files likely to change:
- a.cs
Residual risk: none beyond the planned verification
"""


# The same plan while its BLOCKING question is still open: correct at 5.4, and
# what an approval must not be recorded over.
STILL_ASKING = FULL_PLAN.replace(
    "BLOCKING — I will not guess: none — answered before approval" + chr(10),
    "BLOCKING — I will not guess:" + chr(10)
    + "- auth hold on the released remainder? (recommend: expires with the auth)" + chr(10))


def run(plan_text, extra_args=None, env=None):
    merged = dict(os.environ)
    merged.pop("CTDD_LAYERS", None)          # tests decide the layer config
    merged.pop("CTDD_HARNESSES", None)       # and the harness kinds
    merged.pop("CLAUDE_PROJECT_DIR", None)   # and the repository root pins resolve in
    merged.update(env or {})
    return subprocess.run([sys.executable, SCRIPT, "-"] + (extra_args or []),
                          input=plan_text, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=15, env=merged)


def diff_file(content):
    f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8")
    f.write(content); f.close()
    return f.name


class CheckPlanTests(unittest.TestCase):

    def test_full_plan_passes(self):
        r = run(FULL_PLAN)
        self.assertEqual(r.returncode, 0)
        self.assertIn("all mandatory sections present", r.stdout)

    def test_the_flow_narrative_is_mandatory_above_small(self):
        """v0.41.0: a plan carried behavior as one Intended-behavior sentence
        plus test bullets, so the gate reader could not reconstruct the runtime
        flow or see how it changes. All three headings are checked - parent and
        both blocks - because a subheading required by format prose alone is
        the finding-#39 failure shape."""
        for gone, named in (("Behavior flow:\n", "behavior flow"),
                            ("Current flow:\n", "current flow"),
                            ("Flow after change:\n", "flow after change")):
            broken = FULL_PLAN.replace(gone, "")
            r = run(broken)
            self.assertEqual(r.returncode, 1, f"{named}: {r.stdout}")
            self.assertIn("MISSING sections", r.stdout)
            self.assertIn(named, r.stdout)

    def test_the_flow_accepts_british_spelling_and_the_greenfield_escape(self):
        brit = FULL_PLAN.replace("Behavior flow:", "Behaviour flow:")
        self.assertEqual(run(brit).returncode, 0, run(brit).stdout)
        green = FULL_PLAN.replace(
            "Current flow:\n1. capture requires amount == authorized\n",
            "Current flow: none — greenfield\n")
        self.assertEqual(run(green).returncode, 0, run(green).stdout)

    def test_a_small_plan_omits_the_flow_narrative(self):
        """Tiers shrink documentation, never evidence: small means no new
        behavior, so there is no after-flow to narrate and the section is
        conditional, like the other five the small tier drops."""
        small = FULL_PLAN.replace(
            "New-behavior tests — must be observed failing first:\n- t\n",
            "New-behavior tests: none — behavior preserved\n")
        small = small.replace(
            "Preservation pins — must pass before and after: none\n",
            "Preservation pins — must pass before and after:\n- keeps_capture_shape\n")
        for line in ("Behavior flow:\n", "Current flow:\n",
                     "1. capture requires amount == authorized\n",
                     "Flow after change:\n",
                     "1. (changed) capture accepts 0 < amount <= authorized\n"):
            small = small.replace(line, "")
        r = run(small)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("small plan", r.stdout)

    def test_missing_sections_fail_and_are_named(self):
        r = run("A summary line long enough to read as the decision summary.\n"
                "Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required\n"
                "Risk level: normal — x\nExisting behavior: y\nAssumptions: z\n"
                "Uncovered: q\nNew-behavior tests — must be observed failing first:\n- t\n"
                "Preservation pins — must pass before and after: none\nContract changes: none\n"
                "Files likely to change: a\n")
        self.assertEqual(r.returncode, 1)
        # `NFR budgets` is conditional below `large`, and this plan derives
        # medium; assert on a section every tier requires. Named by the
        # plan's own heading, not the checker's internal key.
        self.assertIn("BLOCKING — I will not guess", r.stdout)
        self.assertIn("hold-out decision", r.stdout)

    def test_trivial_without_diff_passes_with_hint(self):
        r = run("Risk: trivial — typo in log message. Skipping the plan gate.\n")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--diff", r.stdout)

    def test_trivial_newline_bypass_still_rejected(self):
        r = run("Risk level: trivial —\nExisting behavior: smuggled\n")
        # Rejected either way; the evidence-lane check now reports first, so
        # assert the rejection rather than which message wins the race.
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertNotIn("trivial-skip declaration found", r.stdout)

    def test_trivial_with_clean_diff_stands(self):
        d = diff_file("M\tsrc/Payments/Capture.cs\n")
        try:
            r = run("Risk: trivial — null check in logging. Skipping the plan gate.\n",
                    ["--diff", d])
            self.assertEqual(r.returncode, 0)
            self.assertIn("trivial claim survives the surface check", r.stdout)
            # and must not claim more than it inspected: 3.4 needs intent,
            # this reads paths.
            self.assertIn("NOT checked", r.stdout)
        finally:
            os.unlink(d)

    def test_trivial_contradicted_by_test_edit(self):
        d = diff_file("M\ttests/CaptureTests.cs\nM\tsrc/foo.cs\n")
        try:
            r = run("Risk: trivial — small cleanup. Skipping the plan gate.\n",
                    ["--diff", d])
            self.assertEqual(r.returncode, 1)
            self.assertIn("TRIVIAL CLAIM CONTRADICTED", r.stdout)
            self.assertIn("tests/CaptureTests.cs", r.stdout)
        finally:
            os.unlink(d)

    def test_trivial_contradicted_by_a_settings_change(self):
        """`.ctdd.json` decides what this cross-check calls surface, so a diff
        that changes it was read under settings the diff itself wrote."""
        d = diff_file("M\t.ctdd.json\nM\tsrc/foo.cs\n")
        try:
            r = run("Risk: trivial — small cleanup. Skipping the plan gate.\n",
                    ["--diff", d])
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("TRIVIAL CLAIM CONTRADICTED — the diff changes `.ctdd.json`",
                          r.stdout)
        finally:
            os.unlink(d)

    def test_trivial_contradicted_by_contract_edit(self):
        d = diff_file("M\tcontracts/openapi.yaml\n")
        try:
            r = run("Risk: trivial — comment fix. Skipping the plan gate.\n",
                    ["--diff", d])
            self.assertEqual(r.returncode, 1)
            self.assertIn("CONTRADICTED", r.stdout)
        finally:
            os.unlink(d)

    def test_trivial_contradicted_by_rename_out_of_tests(self):
        d = diff_file("R100\ttests/OldTests.cs\tsrc/Old.cs\n")
        try:
            r = run("Risk: trivial — moving a file. Skipping the plan gate.\n",
                    ["--diff", d])
            self.assertEqual(r.returncode, 1)
        finally:
            os.unlink(d)

    def test_the_example_only_uses_case_categories_the_table_defines(self):
        """The example is the operative instruction — models copy it, which is how
        the worked example once made xUnit the effective default while the prose
        claimed neutrality (#53). Shrinking the coverage table from sixteen rows
        to seven immediately left the example citing four categories that no
        longer existed. A category the table does not define is a category the
        reader cannot look up."""
        import re as _re, pathlib as _p
        fmt = (_p.Path(__file__).resolve().parents[1] / "skills" / "ctdd-change"
               / "references" / "plan-format.md").read_text(encoding="utf-8")
        table = fmt[fmt.find("| Case | Required trigger"):]
        defined = {c.strip().lower()
                   for c in _re.findall(r"^\| ([A-Z][a-z ]+) \|", table, _re.M)} - {"case"}
        self.assertGreater(len(defined), 3, "coverage table no longer parses")
        # v0.43.0 moved the category from a mid-line `case: <x>;` field onto the
        # first line of a multi-line bullet, so the old `case: ([a-z ]+);` regex
        # found nothing and `assertTrue(used)` caught it. That regex also carried
        # a hole worth not reproducing: `[a-z ]` excludes commas, so every
        # multi-category bullet (`case: positive, side effect;`) matched nothing
        # and was never checked at all. Parse by position and split on commas,
        # which covers them.
        used = set()
        lines = fmt[fmt.find("## Complete example"):].split(chr(10))
        for head in ("New-behavior tests", "Preservation pins"):
            self.assertIn(head, lines, f"the example lost its `{head}` section")
            for line in lines[lines.index(head) + 1:]:
                if not line.strip():
                    break
                # Backticks separate a test bullet from the `Case coverage not
                # reached` rows (`- authorization — n/a — ...`), which would
                # otherwise contribute `n/a` as a category.
                for cases in _re.findall(r"^- `[^`]+` — (.+)$", line):
                    used |= {c.strip().lower() for c in cases.split(",")}
        self.assertTrue(used, "the example names no case categories")
        # The table names the class (`Side effects`); a bullet names one instance
        # of it (`side effect`), which is also the value the schema line lists.
        trim = lambda s: s.rstrip("s")
        unknown = {c for c in used if trim(c) not in {trim(d) for d in defined}}
        self.assertEqual(unknown, set(),
                         f"the example cites categories the table does not define: "
                         f"{sorted(unknown)}")

    def test_required_covers_every_unconditional_section_of_the_format(self):
        """v0.22.0 made seven more sections mandatory in plan-format.md and left
        REQUIRED at twelve, so a plan missing all seven exited 0 and step 5 read
        that as validation. This checker is honestly scoped as an omission
        detector rather than a quality gate, but an omission detector that stops
        covering the format it detects has stopped being one. Reads the format's
        own skeleton so the two cannot drift again silently."""
        import re as _re, importlib.util, pathlib as _p
        fmt = (_p.Path(__file__).resolve().parents[1] / "skills" / "ctdd-change"
               / "references" / "plan-format.md").read_text(encoding="utf-8")
        skel = _re.search(r"Omit only the sections marked conditional\.\s*\n\s*"
                          r"```markdown\n(.*?)```", fmt, _re.S)
        self.assertIsNotNone(skel, "plan-format.md no longer exposes its skeleton")
        headings = [l for l in skel.group(1).split("\n")
                    if l.strip() and not l.startswith(("-", " ", "\t", "`", "<"))
                    and not _re.match(r"\d+\.\s", l)
                    and "(conditional" not in l]
        spec = importlib.util.spec_from_file_location("cp_mod", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        # From 0.64.0 the skeleton's top shows a title and two lists. They are
        # the summary's parts, not sections, and the opening check covers them:
        # a title is any words, and optional, since older plans have none;
        # `You can refuse:` must stand above the `Risk:` line of a titled plan
        # that opens with its requirement; `You act:` is there only when the
        # human has something to do. Named exactly, so that a new line in the
        # skeleton cannot pass as one of them.
        top = [h for h in headings if h.startswith("#") or h.startswith("You ")]
        self.assertEqual(["# <Title: what changes, in one plain line>", "You can refuse:",
                          "You act:"], top)
        self.assertTrue(cp._REFUSE.match("You can refuse:"))
        headings = [h for h in headings if h not in top]
        # Floor lowered from 15 to 12: nine sections are now marked conditional
        # because a tier omits them, and this guard counts unconditional lines
        # only. The sanity check is that extraction found *something*, not that
        # a particular number of sections is unconditional.
        self.assertGreater(len(headings), 8, "skeleton extraction found too little")
        for h in headings:
            self.assertTrue(
                any(_re.search(rx, h, _re.I | _re.M) for _, rx in cp.REQUIRED),
                f"plan-format.md makes {h.split(':')[0].strip()!r} mandatory and no "
                f"REQUIRED pattern detects it; the gate would pass a plan without it")

    def test_every_tier_enforces_what_the_format_calls_mandatory(self):
        """The format-drift guard asserted each mandatory heading has a pattern in
        REQUIRED, but `required_for(tier)` is what runtime enforces — so deleting a
        name from MEDIUM_SECTIONS left the guard green while the drift was live.
        Rule 8's own test applies: delete the rule the guard covers and confirm it
        fails. It did not.

        Anything a tier drops must be marked conditional in plan-format, because
        that file says `omit only the sections marked conditional` and two files
        disagreeing about what is mandatory is how six sections were dropped
        without anyone noticing."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_tiers", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        fmt = (Path(SCRIPT).resolve().parents[1] / "skills" / "ctdd-change"
               / "references" / "plan-format.md").read_text(encoding="utf-8")
        skel = fmt.split("```markdown", 1)[1].split("```", 1)[0]
        marked = {l.split("(")[0].strip().rstrip(":").lower()
                  for l in skel.split("\n") if "conditional" in l.lower()}
        every = {n for n, _ in cp.REQUIRED}
        for tier in ("small", "medium", "large"):
            dropped = every - {n for n, _ in cp.required_for(tier)}
            for name in dropped:
                head = name.split(":")[0].replace("/", " or ").strip().lower()
                self.assertTrue(
                    any(head in mk or mk in head for mk in marked),
                    f"{tier} drops {name!r} but plan-format does not mark it "
                    f"conditional; marked: {sorted(marked)}")

    def test_a_plan_with_no_evidence_lane_is_rejected_at_the_gate(self):
        """Making both-lanes-`none` derive `large` left the lane with no
        route. 7.4 and 7.8 skip both evidence lanes, so step 8's Enter can never
        be met — after a human has already approved. Reachable on a mechanical
        refactor in an untested area: plan-gated by 3.5, nothing to pin, no new
        behaviour."""
        import re
        dead = FULL_PLAN.replace(
            "New-behavior tests — must be observed failing first:\n- t\n",
            "New-behavior tests — must be observed failing: none — refactor\n")
        dead = re.sub(r"(?m)^Preservation pins.*$",
                      "Preservation pins — must pass before and after: none — nothing covers it",
                      dead)
        r = run(dead)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("NO EVIDENCE LANE", r.stdout)
        self.assertEqual(run(FULL_PLAN).returncode, 0)

    def test_an_open_blocking_question_fails_at_approval_only(self):
        """6.4 asks only for an affirmative message, so a bare "Approved." over an
        unanswered question satisfied the gate — and step 7 then began with the
        agent obliged to guess the one thing the section titled "BLOCKING — I will
        not guess" said it would not. An open question is correct at 5.4, so this
        is checked only with --post-approval."""
        import re
        asking = re.sub(r"(?m)^BLOCKING.*$",
                        "BLOCKING — I will not guess:\n- does the hold expire with the auth?",
                        FULL_PLAN)
        self.assertEqual(run(asking).returncode, 0, "an open question is fine at plan time")
        r = run(asking, ["--post-approval"])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("UNANSWERED BLOCKING", r.stdout)
        answered = asking + "\nDecisions confirmed in session:\n- it expires with the auth.\n"
        self.assertEqual(run(answered, ["--post-approval"]).returncode, 0)

    def test_the_approval_record_is_checkable_and_goes_stale(self):
        """Four decision artifacts are stdout-only, the Approval record among them,
        so a resumed session had no legal way to establish 6.4 was satisfied —
        6.4 excludes the agent's own restatement, silence, a subagent verdict and
        harness acceptance, leaving only inference-as-approval. And 8.6 edits the
        plan in place, so a pre-amendment record is textually identical."""
        import hashlib, tempfile, os
        rev = hashlib.sha256(FULL_PLAN.encode("utf-8")).hexdigest()[:12]

        def with_record(body):
            f = tempfile.NamedTemporaryFile("w", suffix=".log", delete=False,
                                            encoding="utf-8")
            f.write(body); f.close()
            try:
                return run(FULL_PLAN, ["--approval", f.name])
            finally:
                os.unlink(f.name)

        tok = gate_token_of(FULL_PLAN)
        self.assertEqual(
            with_record(f'Approved by: "looks right, go"; plan: p.md@{rev}. '
                        f'gate-token: {tok}.\n').returncode,
            0)
        stale = with_record('Approved by: "go"; plan: p.md@000000000000.\n')
        self.assertEqual(stale.returncode, 1)
        self.assertIn("APPROVAL STALE", stale.stdout)
        quiet = with_record(f"plan: p.md@{rev}.\n")
        self.assertEqual(quiet.returncode, 1)
        self.assertIn("quotes no human message", quiet.stdout)

    def test_the_categorical_line_must_exist_and_carry_its_fields(self):
        """Tier, triviality and the hold-out check all read this line, and nothing
        required it to exist. `categorical_line(text) or text` then fell back to
        the whole document, so one prose sentence containing `contract: none`
        derived a lighter tier on a breaking change and deleted four sections from
        the gate; and omitting the `hold-out:` field silenced the actionability
        check while the body still declared one required."""
        import re as _re
        self.assertEqual(run(FULL_PLAN).returncode, 0, run(FULL_PLAN).stdout)
        gone = _re.sub(r"(?m)^Risk: .*·.*$", "", FULL_PLAN)
        r = run(gone)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("MISSING the categorical line", r.stdout)
        for partial in ("Risk: normal · contract: none · ADR: none",
                        "Risk: normal · ADR: none · red pause: skip · hold-out: not required",
                        # The full pre-v0.42.0 line: only `red pause:` is absent,
                        # so a silently-never-pausing plan is the rejected shape.
                        "Risk: normal · contract: none · ADR: none · hold-out: not required"):
            r2 = run(_re.sub(r"(?m)^Risk: .*·.*$", partial, FULL_PLAN))
            self.assertEqual(r2.returncode, 1, f"{partial!r} accepted:\n{r2.stdout}")
            self.assertIn("names no", r2.stdout)

    def test_an_em_dash_separator_still_declares_the_holdout(self):
        """The skeleton uses an em dash as a field separator elsewhere, so
        `hold-out — required: 2 sealed tests` read as no field at all and switched
        the actionability check off."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_em", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        self.assertTrue(cp._holdout_required("hold-out — required: 2 sealed tests"))
        self.assertTrue(cp._holdout_required("hold-out: required: 2 sealed tests"))
        self.assertFalse(cp._holdout_required("hold-out — not required"))

    def test_the_plan_pointer_survives_markdown(self):
        """`POINTER` allowed none of the prefixes every REQUIRED pattern allows and
        nothing after the path, and the miss was a NOTE — so the description was
        validated *as* the plan and a leftover `Risk: trivial` line in it skipped
        every check while the real plan file was never opened."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_ptr", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        for line in ("CTDD-Plan: docs/plans/PAY-1.md",
                     "- CTDD-Plan: docs/plans/PAY-1.md",
                     "**CTDD-Plan:** docs/plans/PAY-1.md",
                     "`CTDD-Plan: docs/plans/PAY-1.md`",
                     "CTDD-Plan: docs/plans/PAY-1.md (committed)"):
            m = cp.POINTER.search(line)
            self.assertIsNotNone(m, f"not recognised: {line!r}")
            self.assertEqual(m.group(1), "docs/plans/PAY-1.md", line)

    def test_the_holdout_block_stops_at_the_next_section(self):
        """`(?=\\n\\s*\\n|\\Z)` ended on a blank line or end-of-document, so in a plan
        written without blank lines the block ran to EOF: any stray `options:` or
        `recommended:` below satisfied the actionability check, including
        `rollout options:` and `recommended: none needed` in the last line."""
        plan = FULL_PLAN.replace("hold-out: not required",
                                 "hold-out: required: 2 sealed tests").replace(
            "Hold-out: not required — read path",
            "Hold-out: required: 2 sealed tests\n- request: 2 sealed tests from the human")
        import re as _re
        # Replace, not append — a second `Residual risk` trips the duplicate check
        # first and the guard would never reach the block it is testing.
        plan = _re.sub(r"(?m)^Residual risk:.*$",
                       "Residual risk: rollout options: single deploy; "
                       "recommended: none needed", plan)
        r = run(plan)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("HOLD-OUT NOT ACTIONABLE", r.stdout)

    def test_the_v32_gate_integrity_changes_are_guarded(self):
        """Six gate-integrity changes shipped in one commit that touched the test
        file only to lower a floor and add one unrelated case: TRIVIAL
        line-anchoring, tier/triviality/hold-out reading the categorical line
        alone, order-independent field matching, `--diff` refusing empty input,
        `--diff` counting ADR surface, and the `text.find` off-by-one in the
        duplicate scan. All six behave as claimed — this is unguarded surface, and
        the identical condition in the predecessor survived two releases."""
        import importlib.util, tempfile, os, subprocess, sys as _s, re as _re
        spec = importlib.util.spec_from_file_location("cp_v32", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)

        # 1. TRIVIAL is line-anchored: a mid-line mention is not a declaration.
        self.assertFalse(cp.TRIVIAL.search("we rejected the risk: trivial lane"))
        self.assertTrue(cp.TRIVIAL.search("Risk: trivial — one-line typo fix"))

        # 2/3. tier and hold-out read the categorical line, whatever the order.
        for line in ("Risk: normal · contract: none · red pause: skip · hold-out: not required",
                     "Risk: normal · red pause: skip · hold-out: not required · contract: none"):
            self.assertTrue(cp.CATEGORICAL_LINE.search(line), line)
        prose = ("Risk: normal · contract: additive · red pause: skip · hold-out: not required\n"
                 "The wire contract: none of it changes shape.\n"
                 "New-behavior tests:\n- t\n")
        self.assertEqual(cp.plan_tier(prose), "large",
                         "prose must not decide the tier")

        # 4/5. --diff refuses empty input and counts ADR surface.
        def diff(content):
            f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                            encoding="utf-8")
            f.write(content); f.close()
            plan = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                               encoding="utf-8")
            plan.write("A summary long enough to read as a decision summary.\n"
                       "Risk: trivial — rename only. Skipping the plan gate.\n")
            plan.close()
            try:
                return subprocess.run(
                    [_s.executable, SCRIPT, plan.name, "--diff", f.name],
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=15)
            finally:
                os.unlink(f.name); os.unlink(plan.name)
        self.assertEqual(diff("").returncode, 2, "an empty diff verified nothing")
        adr = diff("M\tdocs/adr/0007-x.md")
        self.assertEqual(adr.returncode, 1, adr.stdout)

        # 6. the duplicate scan reads a final line with no trailing newline.
        one = ("A summary long enough to read as a decision summary.\n"
               "Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required\n"
               "Residual risk: none")   # deliberately unterminated
        self.assertNotIn("DUPLICATED", run(one).stdout)

    def test_fenced_content_is_quoted_not_declared(self):
        """Every pattern is line-anchored and none was context-aware, so a plan
        quoting a withdrawn declaration, a superseded amendment or a copied worked
        example inside a fence had that text read as live. `Risk: trivial` in a
        fence skipped all nineteen checks — and the format's own worked example is
        fenced, so quoting it was enough."""
        fenced = ("A summary long enough to read as the decision summary here.\n\n"
                  "## Superseded amendment (withdrawn at step 3.7)\n"
                  "```\nRisk: trivial - one-line typo fix\n```\n")
        r = run(fenced)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertNotIn("trivial-skip declaration found", r.stdout)

    def test_every_required_section_can_be_reported_missing(self):
        """The duplicate scan excludes the categorical `Risk: … · contract: …` line
        because the `risk level` pattern matches it too; the missing scan did not,
        so that line satisfied the `Risk level:` section and deleting the section
        outright still exited 0 — the one required section that could never be
        reported missing, and the one every tier keys on."""
        import re as _re
        # The fixture must carry a categorical line, or deleting `Risk level:`
        # fails for the ordinary reason and the guard never exercises the bug:
        # the categorical line is what satisfied the section.
        base = FULL_PLAN
        self.assertEqual(run(base).returncode, 0, run(base).stdout)
        without = "\n".join(l for l in base.split("\n")
                            if not _re.match(r"\s*Risk level\s*:", l))
        r = run(without)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("risk level", r.stdout)

    def test_the_adr_field_is_cross_checked_against_the_diff(self):
        """`ADR: NNNN required` sits on a mandatory line and was validated by
        nothing — only `contract` and `hold-out` were — so a plan could name a
        decision record and never write one, or say `ADR: none` while the diff
        rewrote one."""
        import tempfile, os, subprocess, sys as _s

        def with_diff(decl, diff):
            d = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                            encoding="utf-8")
            d.write(decl); d.close()
            f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                            encoding="utf-8")
            f.write(diff); f.close()
            try:
                return subprocess.run([_s.executable, SCRIPT, d.name, "--diff", f.name],
                                      capture_output=True, text=True,
                                      encoding="utf-8", errors="replace", timeout=15)
            finally:
                os.unlink(d.name); os.unlink(f.name)

        trivial = "Risk: trivial - rename only. Skipping the plan gate.\n"
        # claims an ADR, writes none
        r = with_diff(trivial + "ADR: 0017 required\n", "M\tsrc/Handler.cs\n")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("claims an ADR", r.stdout)
        # claims none, rewrites one
        r2 = with_diff(trivial, "M\tdocs/adr/0007-x.md\n")
        self.assertEqual(r2.returncode, 1, r2.stdout)
        # neither: unaffected
        self.assertEqual(with_diff(trivial, "M\tsrc/Handler.cs\n").returncode, 0)

    def test_a_claimed_retarget_requires_its_section(self):
        """4.5 routes a changed existing assertion as an amendment and rule 3 gives
        it a section, but the section is conditional and nothing tied it to its
        trigger — so a change carried entirely by retargeting an assertion could
        declare both evidence lanes `none` and pass with the amendment recorded
        nowhere."""
        import re as _re
        claim = FULL_PLAN.replace(
            "Risk level:", "Intended behavior: the change retargets the existing "
            "assertion.\nRisk level:", 1)
        claim = _re.sub(r"(?im)^Changed existing assertions.*$", "", claim)
        r = run(claim)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Changed existing assertions", r.stdout)
        # a plan that claims nothing of the sort is unaffected
        self.assertEqual(run(FULL_PLAN).returncode, 0)

    def test_a_prose_bullet_is_not_a_named_test(self):
        """`_BULLET_NAME` matched the first word of any bullet, so *- We will add
        coverage once the shape settles.* counted as a test named `We`: the plan
        passed at 19 of 19, step 8's Enter then could not be met, and the packet
        still rendered clean. The sentence exclusion added for the unparsed-bullet
        check exempted it from being reported, too."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_prose", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        cat = "Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required\n"
        tail = "Preservation pins: none — n/a\n"
        for prose in ("- We will add coverage once the shape settles.\n",
                      "- The team agreed to defer this.\n"):
            self.assertFalse(
                cp._names_a_test(cat + "New-behavior tests\n" + prose + tail),
                f"a sentence is not a test name: {prose!r}")
        for real in ("- `capture_rejects_zero` — path: `t.cs`.\n",
                     "- capture_rejects_zero\n",
                     "- capture-rejects-zero — path: x.\n"):
            self.assertTrue(
                cp._names_a_test(cat + "New-behavior tests\n" + real + tail),
                f"a real name must still count: {real!r}")

    def test_a_none_bullet_is_not_a_named_test(self):
        """`_BULLET_NAME` read the word `none` as an identifier, so the evidence-lane
        guard **rejected the form plan-format rule 4 mandates** (`Preservation
        pins: none — <reason>`) and **accepted** `- none — <reason>` as a named
        test. That is the tier inversion this guard was written to close,
        reintroduced through the guard — rule 8 not applied to its own fix."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_none", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        cat = "Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required\n"
        head = cat + "New-behavior tests: none — refactor\n"
        for pins in ("Preservation pins: none — no existing tests.\n",
                     "Preservation pins\n- none — the touched area has none.\n",
                     "Preservation pins\n- n/a — nothing to pin.\n",
                     "Preservation pins\n- TBD\n"):
            self.assertEqual(
                cp.plan_tier(head + pins), "large",
                f"a lane declaring nothing must not name a test:\n{pins}")
        named = head + "Preservation pins\n- `capture_rounds_half_up` — path: `t.cs`.\n"
        self.assertEqual(cp.plan_tier(named), "small")

    def test_the_honest_declaration_never_costs_more_than_an_empty_one(self):
        """`_names_a_test` inferred "a test exists" from the *absence* of the word
        `none`, so the tier inverted: an honest `New-behavior tests: none — pure
        refactor` derived large, while headings left empty with no test named
        anywhere derived medium and passed at 15 of 19. The v0.30.0 guard was
        defeated by deleting a word, and an agent that noticed was rewarded for the
        less honest plan."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_inv", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        cat = "Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required\n"
        honest = cat + ("New-behavior tests: none — pure refactor\n"
                        "Preservation pins: none — covered by the suite\n")
        empty = cat + "New-behavior tests\nPreservation pins\n"
        self.assertEqual(cp.plan_tier(honest), "large")
        self.assertEqual(
            cp.plan_tier(empty), "large",
            "empty lanes must not reach a lighter tier than the same plan that "
            "says `none` out loud")
        # and naming a test in either lane still earns a lighter tier
        named = cat + ("New-behavior tests: none — refactor\n"
                       "Preservation pins — must pass:\n- `pin_holds`\n")
        self.assertEqual(cp.plan_tier(named), "small")

    def test_the_decision_summary_is_checked(self):
        """The one section a human reads at the gate, invisible to the linter:
        deleting it from the format's own example still exited 0 at 19 of 19.
        It is the plan's opening prose with no heading of its own, so it is
        checked against the known headings rather than by a pattern of its own —
        a first attempt matched any opening line and passed on a plan starting
        with `BLOCKING`."""
        self.assertEqual(run(FULL_PLAN).returncode, 0)
        without = FULL_PLAN.split("\n", 1)[1]
        r = run(without)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("MISSING the decision summary", r.stdout)

    def test_unresolved_paths_fail_the_gate(self):
        """Field rule 9 is mechanically checkable and was unchecked. These paths
        feed `check-redstate --tests-from`, so the gate blessed paths no test file
        can be written to."""
        base = FULL_PLAN.replace("- a.cs", "- `payments/api/Capture.cs`")
        self.assertEqual(run(base).returncode, 0, run(base).stdout)
        for bad in ("payments/**/*.cs", "payments/api/",
                    "payments/api/Capture.cs (+ tests)", "payments/api/TBD.cs"):
            r = run(base.replace("`payments/api/Capture.cs`", f"`{bad}`"))
            self.assertEqual(r.returncode, 1, f"{bad!r} accepted:\n{r.stdout}")
            self.assertIn("UNRESOLVED PATHS", r.stdout)

    def test_the_plan_revision_digest_changes_with_the_plan(self):
        """`the current plan revision` was named in the write freeze and defined
        nowhere. 8.6 edits the plan in place at the same path, so a pre-amendment
        Approval record was textually identical to a current one — and one pilot
        plan ran to 28 amendment rounds."""
        import re as _re
        a = _re.search(r"plan revision ([0-9a-f]{12})", run(FULL_PLAN).stdout)
        b = _re.search(r"plan revision ([0-9a-f]{12})",
                       run(FULL_PLAN.replace("capture", "capturing", 1)).stdout)
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        self.assertNotEqual(a.group(1), b.group(1))

    def test_both_lanes_none_derives_large_in_every_heading_style(self):
        """v0.30.0 made both lanes declaring `none` derive `large`, because a plan
        naming no test in either lane passed at 8 of 19 with no red-state log, no
        pin log and no ctdd-tests invocation — step 8's `satisfied every applicable
        evidence lane` met vacuously, weaker than the trivial lane it was built to
        close.

        That fix shipped with no tests, and its own regex omitted the heading
        prefix every REQUIRED pattern allows — so `## New-behavior tests: none`
        missed the guard and still derived `small`. A cosmetic markdown choice
        decided whether a zero-test plan passed the gate."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_lanes", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        base = ("Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required\n"
                "{p}New-behavior tests — must be observed failing: none — refactor\n"
                "{p}Preservation pins — must pass before and after: none — covered\n")
        for prefix in ("", "## ", "### ", "- ", "* ", "**"):
            self.assertEqual(
                cp.plan_tier(base.format(p=prefix)), "large",
                f"a plan with {prefix!r} headings and no test in either lane "
                f"must not reach a lighter tier")

    def test_a_named_test_in_either_lane_still_allows_a_lighter_tier(self):
        """The guard must not simply force everything to large."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_lanes2", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        base = ("Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required\n"
                "## New-behavior tests — must be observed failing: none — refactor\n"
                "## Preservation pins — must pass before and after:\n"
                "- `capture_rounds_half_up` — path: `t.cs`; case: legacy behavior.\n")
        self.assertEqual(cp.plan_tier(base), "small")

    def test_the_tier_is_derived_from_declarations_not_claimed(self):
        """The 2026-07-27 plan ran to 31,448 chars — ~14 minutes to read at
        the gate, 5.8x the canonical example — because the format had one gear
        and v0.23.0's triviality fix routed every fresh change into it. Tiers
        shrink documentation, never evidence: both test headings, the gate, and
        verification stay required at every tier. And the tier is a function of
        the categorical line, so `small` cannot be asserted over a contract
        delta the way `trivial` once could be asserted over an absent diff."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_tier", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)

        base = ("Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required\n"
                "New-behavior tests — must be observed failing:\n- t\n")
        # `small` means behaviour-preserving, which still has to name the pins it
        # preserves — the earlier fixture declared `none` in the new-behaviour lane
        # and carried no preservation lane at all, so it named no test anywhere and
        # was encoding the inverted predicate it was written to guard.
        preserving = base.replace(
            "failing:\n- t\n",
            "failing: none — unchanged\nPreservation pins — must pass:\n- `pin_holds`\n")
        self.assertEqual(cp.plan_tier(preserving), "small")
        self.assertEqual(cp.plan_tier(base), "medium")
        self.assertEqual(cp.plan_tier(base.replace("contract: none", "contract: additive")), "large")
        self.assertEqual(cp.plan_tier(base.replace("Risk: normal", "Risk: high-risk")), "large")
        self.assertEqual(
            cp.plan_tier(base.replace("hold-out: not required", "hold-out: required: 2 sealed")),
            "large")

    def test_not_required_is_not_read_as_required(self):
        """`hold-out: not required` contains the word `required`. The first
        pattern matched it and made every plan large; a negative lookahead did
        not help because `\\s*` backtracks to zero width and steps over it."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_ho", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        self.assertFalse(cp._holdout_required("hold-out: not required"))
        self.assertTrue(cp._holdout_required("hold-out: required: 2 sealed tests"))

    def test_every_tier_keeps_both_test_headings_and_verification(self):
        """Tiers shrink documentation, never evidence. If a tier could drop a
        test heading or the verification commands, it would rebuild the
        triviality hole under a friendlier name."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("cp_sec", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        for tier in ("small", "medium", "large"):
            names = {n for n, _ in cp.required_for(tier)}
            for must in ("proposed tests: new-behavior heading",
                         "proposed tests: preservation-pin heading",
                         "verification", "risk level", "files to change"):
                self.assertIn(must, names, f"{tier} dropped {must}")

    def test_the_plan_directory_is_configurable_but_cannot_escape(self):
        """`docs/plans/` was a rejection, not a default: a repo keeping plans
        anywhere else could not use the CTDD-Plan pointer at all. It is now
        `planDir` in `.ctdd.json` — validated exactly as strictly as the pointer
        it gates, because this runs in CI over untrusted MR descriptions. The
        first cut stripped before validating, which turned `/etc` into `etc` and
        walked it straight through the check meant to stop it."""
        import importlib.util, json as _json
        spec = importlib.util.spec_from_file_location("cp_pd", SCRIPT)
        cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
        root = tempfile.mkdtemp()
        def cfg(v):
            with open(os.path.join(root, ".ctdd.json"), "w", encoding="utf-8") as fh:
                _json.dump({"planDir": v}, fh)
            return cp.plan_dir(root)
        self.assertEqual(cfg(".plans"), ".plans")
        self.assertEqual(cfg("plans/"), "plans")
        for hostile in ("../etc", "/etc", "C:/x", "a\\b", ""):
            self.assertEqual(cfg(hostile), cp.PLAN_DIR_DEFAULT,
                             f"{hostile!r} must not be accepted")

    def test_a_duplicated_section_fails_the_gate(self):
        """2026-08-03: the plan was rewritten 28 times with 16 silent-failing `sed`
        calls, one of which spliced a duplicate section in. The agent caught it by
        hand; this checker passed the corrupt file 19/19 because presence-at-least-
        once was all it asked. The gate cannot tell which copy was approved."""
        plan = FULL_PLAN.replace("Assumptions:\n- y\n", "Assumptions:\n- y\nAssumptions:\n- y\n")
        r = run(plan)
        self.assertEqual(r.returncode, 1)
        self.assertIn("DUPLICATED sections", r.stdout)
        self.assertIn("assumptions", r.stdout)

    def test_the_categorical_line_is_not_counted_as_a_duplicate_risk_section(self):
        """`Risk: ... · contract: ... · red pause: skip · hold-out: ...` is matched by the `risk level`
        pattern too, because that pattern makes `level` optional on purpose. Every
        correct plan has both lines, so counting it would fail every plan."""
        r = run(FULL_PLAN)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("DUPLICATED", r.stdout)

    def test_a_required_holdout_without_options_fails_the_gate(self):
        """2026-08-03 wrote `request: 2 sealed tests written and withheld by the
        human` — the unbounded phrasing plan-format rule 6 exists to replace — with
        no options and no recommendation. The human had to ask "what is my task".
        Seven declines and one deferral, and not once was the work named."""
        plan = FULL_PLAN.replace(
            "hold-out: not required", "hold-out: required: 2 sealed tests").replace(
            "Hold-out: not required — read path",
            "Hold-out: required: 2 sealed tests\n- request: 2 sealed tests from the human")
        r = run(plan)
        self.assertEqual(r.returncode, 1)
        self.assertIn("HOLD-OUT NOT ACTIONABLE", r.stdout)

    def test_a_required_holdout_with_options_and_a_recommendation_passes(self):
        plan = FULL_PLAN.replace(
            "Hold-out: not required — read path",
            "Hold-out: required: 2 sealed tests\n"
            "- request: assert the remaining authorized amount after capturing 33.33 of 100.00\n"
            "- options: `write` ~5 minutes; `decline` recorded as declined by human\n"
            "- recommended: `write` — the edge came from the same document the code reads")
        r = run(plan)
        self.assertEqual(r.returncode, 0, r.stdout)

    ACTIONABLE_HOLDOUT = (
        "Hold-out: required: 2 sealed tests\n"
        "- request: assert the remaining authorized amount after capturing 33.33 of 100.00\n"
        "- options: `write` ~5 minutes; `decline` recorded as declined by human\n"
        "- recommended: `write` — the edge came from the same document the code reads\n"
        "- result: {}")

    def _holdout(self, result):
        """Both edits are needed. `_holdout_required` reads the categorical line
        alone, so replacing only the section leaves the check dormant and the
        test green for the wrong reason — which is how the first draft of these
        tests passed against a defect they were written to catch."""
        return (FULL_PLAN
                .replace("hold-out: not required",
                         "hold-out: required: 2 sealed tests")
                .replace("Hold-out: not required — read path",
                         self.ACTIONABLE_HOLDOUT.format(result)))

    def test_a_deferred_holdout_result_is_rejected(self):
        """`defer` was struck from 9.1's options in v0.43.0 as the identical
        escape under another name. A real session answered the prompt with
        `Defer / NOT RUN` anyway, and the plan recorded `result: NOT RUN,
        deferred by the human ... (not a decline)` — load-bearing boundary
        evidence left neither owed nor waived, which is the state
        `declined by human` exists to record. The prompt is prose and was
        ignored; the result is written into the plan, so it is judged there."""
        r = run(self._holdout("NOT RUN — deferred by the human at packet time"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("defers", r.stdout)
        # A decline records the waiver and asks for nothing more: the hand check
        # of expected values that used to follow it was removed in 0.61.0.
        self.assertIn("`declined by human` is what records the waiver. Choose one.", r.stdout)
        self.assertNotIn("hand-computed", r.stdout)

    def test_the_sanctioned_holdout_results_are_accepted(self):
        """The other way to get this wrong is to reject everything. `NOT RUN`
        stays legitimate for a runner that is genuinely unavailable."""
        for value in ("pending", "passed", "declined by human",
                      "NOT RUN — the sealed runner is not installed here"):
            r = run(self._holdout(value))
            self.assertEqual(r.returncode, 0,
                             "%r was rejected:\n%s" % (value, r.stdout))

    def test_an_unsanctioned_holdout_result_is_rejected(self):
        """`maybe later` records neither an outcome nor a waiver, so the packet
        cannot say what became of the evidence."""
        r = run(self._holdout("maybe later"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not one of", r.stdout)

    def test_a_holdout_that_is_not_required_needs_no_options(self):
        r = run(FULL_PLAN)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("HOLD-OUT", r.stdout)

    def test_a_single_test_heading_fails_the_gate(self):
        """Both headings are mandatory, even when one is empty. A plan with only
        one has no correct lane at step 7 — the default check reads pins as new
        tests, --expect-pass finds no pin section — so the gate is where that
        must be caught, not after approval with the tests already written."""
        for single in ("New-behavior tests — must be observed failing first:\n- t\n",
                       "Preservation pins — must pass before and after:\n- currently_x\n"):
            plan = FULL_PLAN.replace(
                "New-behavior tests — must be observed failing first:\n- t\n"
                "Case coverage not reached: none — every applicable row is covered\n"
                "Preservation pins — must pass before and after: none\n", single)
            r = run(plan)
            self.assertEqual(r.returncode, 1, f"single heading must fail:\n{r.stdout}")


    def test_missing_decision_summary_buckets_fail(self):
        plan = FULL_PLAN.replace("BLOCKING — I will not guess:", "Open questions:")
        plan = plan.replace("Proceeding unless you object:", "Decided:")
        r = run(plan)
        self.assertEqual(r.returncode, 1)
        self.assertIn("BLOCKING", r.stdout)
        self.assertIn("proceeding", r.stdout.lower())

    def test_compressed_bug_fix_adding_a_test_is_reported_as_its_own_lane(self):
        # The ordinary CTDD bug fix: one-line code fix + a NEW regression test.
        # It is not the trivial lane, but the message must not claim an
        # "edit to an existing test" — nothing existing was edited.
        d = diff_file("A\ttests/Payments/NullGuardTests.cs\nM\tsrc/Payments/Handler.cs\n")
        try:
            r = run("Risk: trivial — one-line null guard\n", ["--diff", d])
            self.assertEqual(r.returncode, 1)
            self.assertIn("ADDS", r.stdout)
            self.assertIn("compressed", r.stdout)
            self.assertNotIn("edit to an existing test", r.stdout)
        finally:
            os.unlink(d)

    def test_added_test_plus_contract_change_is_not_the_compressed_lane(self):
        d = diff_file("A\ttests/PayTests.cs\nM\tpayments/contract/openapi.yaml\n")
        try:
            r = run("Risk: trivial — tiny\n", ["--diff", d])
            self.assertEqual(r.returncode, 1)
            self.assertIn("edit to an existing test or a contract file", r.stdout)
        finally:
            os.unlink(d)

    def test_from_description_validates_the_pointed_at_plan(self):
        d = tempfile.mkdtemp()
        plans = Path(d) / "docs" / "plans"; plans.mkdir(parents=True)
        (plans / "PAY-1-x.md").write_text(FULL_PLAN, encoding="utf-8")
        cwd = os.getcwd(); os.chdir(d)
        try:
            r = run("Implements partial capture.\n\nCTDD-Plan: docs/plans/PAY-1-x.md\n",
                    ["--from-description"])
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn("canonical plan", r.stdout)
        finally:
            os.chdir(cwd)

    def test_from_description_missing_file_names_the_gitignore_cause(self):
        r = run("CTDD-Plan: docs/plans/nope.md\n", ["--from-description"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("git-ignored", r.stdout)

    def test_from_description_rejects_traversal(self):
        r = run("CTDD-Plan: ../../etc/passwd\n", ["--from-description"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("traverse", r.stdout)

    def test_from_description_rejects_path_outside_docs_plans(self):
        r = run("CTDD-Plan: notes/myplan.md\n", ["--from-description"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("where this\nrepository keeps plans".replace("\n", " "), r.stdout)

    def test_from_description_falls_back_with_a_nudge_when_no_pointer(self):
        r = run(FULL_PLAN, ["--from-description"])
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("no `CTDD-Plan:` pointer", r.stdout)

    def test_from_description_trivial_claim_still_validated_directly(self):
        d = diff_file("M\tsrc/Handler.cs\n")
        try:
            r = run("Risk: trivial — rename a local\n", ["--from-description", "--diff", d])
            self.assertEqual(r.returncode, 0, r.stdout)
        finally:
            os.unlink(d)

    def test_both_stdin_is_usage_error(self):
        r = run("Risk: trivial — x. Skipping.\n", ["--diff", "-"])
        self.assertEqual(r.returncode, 2)

    def test_help_exits_zero(self):
        r = subprocess.run([sys.executable, SCRIPT, "--help"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        self.assertEqual(r.returncode, 0)
        self.assertIn("omission detector", r.stdout)


class ComposedCheckerTests(unittest.TestCase):
    """The standalone checker refusing malformed input is not enough: check-plan
    imports the same parser, and a fail-open there turns 'could not parse' into
    'no surface touched', which passes an unverified trivial claim."""

    def test_trivial_claim_fails_when_authoritative_classifier_is_unavailable(self):
        import shutil
        with tempfile.TemporaryDirectory() as d:
            scripts = Path(d) / "scripts"
            scripts.mkdir()
            for name in ("check-plan.py", "check-spec-surface.py"):
                shutil.copy(Path(__file__).resolve().parent / name, scripts / name)
            plan = Path(d) / "plan.md"
            diff = Path(d) / "diff.txt"
            plan.write_text("Risk: trivial — rename only\n", encoding="utf-8")
            diff.write_text("M\tsrc/PaymentTests.cs\n", encoding="utf-8")
            r = subprocess.run([sys.executable, str(scripts / "check-plan.py"),
                                str(plan), "--diff", str(diff)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        self.assertEqual(r.returncode, 2)
        self.assertIn("authoritative spec-surface classifier", r.stderr)
        self.assertNotIn("trivial claim survives", r.stdout)

    def test_help_does_not_print_literal_newline_escapes(self):
        r = subprocess.run([sys.executable, SCRIPT, "--help"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("\\nA diff", r.stdout)

    def test_trivial_claim_with_malformed_diff_fails_closed(self):
        import subprocess, sys, os, tempfile
        d = tempfile.mkdtemp()
        plan = os.path.join(d, "plan.md")
        diff = os.path.join(d, "diff.txt")
        Path(plan).write_text(
            "Risk: trivial — code-only formatting change. Skipping the plan gate.\n",
            encoding="utf-8")
        # space-separated, not the tab-separated name-status format
        Path(diff).write_text("M tests/payment_tests.py\n", encoding="utf-8")
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check-plan.py")
        r = subprocess.run([sys.executable, script, plan, "--diff", diff],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 2, f"must not pass over discarded input:\n{r.stdout}")
        self.assertIn("unparseable", r.stdout)
        self.assertNotIn("trivial claim survives", r.stdout)

    def test_parser_does_not_leak_state_between_calls(self):
        """Malformed lines are returned, not accumulated in module state, so one
        caller cannot inherit another's leftovers."""
        import importlib.util, os
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check-spec-surface.py")
        spec = importlib.util.spec_from_file_location("cs", path)
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        _, bad = mod.parse_name_status("M nope\n")
        self.assertEqual(len(bad), 1)
        entries, bad2 = mod.parse_name_status("M\ttests/ok.py\n")
        self.assertEqual(bad2, [], "a clean second call must not inherit the first's malformed lines")
        self.assertEqual(len(entries), 1)

    def test_prose_mentioning_blocking_does_not_satisfy_the_bucket_check(self):
        """The bucket patterns matched the words anywhere in the document, so
        'nothing here is blocking and I am proceeding unless something breaks'
        satisfied both buckets with neither heading present. A presence detector
        that matches prose is not detecting the presence of what it names."""
        import subprocess, sys, os, tempfile
        plan = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
        plan.write("A summary line long enough to read as the decision summary.\n"
                   "Risk: normal · contract: none · ADR: none · red pause: skip · hold-out: not required\n"
                   "Risk level: normal.\n"
                   "Nothing here is blocking and I am proceeding unless something breaks.\n"
                   "Existing behavior: x\nAssumptions: none\n"
                   "Uncovered or ambiguous: none\n"
                   "New-behavior tests — must be observed failing first:\n- some_test\n"
                   "Preservation pins — must pass before and after: none\n"
                   "Contract changes: none\nNFR budgets: none\n"
                   "Hold-out: not required. result: n/a\nFiles likely to change: y\n")
        plan.close()
        try:
            r = subprocess.run([sys.executable, os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "check-plan.py"), plan.name],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 1)
            self.assertIn("BLOCKING", r.stdout)
        finally:
            os.unlink(plan.name)

    def test_surplus_or_misspelled_arguments_are_refused(self):
        """A diff passed as a positional, or `--from-descriptino`, used to be
        discarded in silence — so a typo disabled the only deterministic
        triviality cross-check while the run still exited 0."""
        import subprocess, sys, os, tempfile
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check-plan.py")
        plan = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
        plan.write("Risk: trivial — docs only. Skipping the plan gate.\n"); plan.close()
        diff = tempfile.NamedTemporaryFile("w", suffix=".status", delete=False, encoding="utf-8")
        diff.write("M\ttests/Changed.cs\n"); diff.close()
        try:
            r = subprocess.run([sys.executable, script, plan.name, diff.name],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(r.returncode, 2, f"surplus positional:\n{r.stdout}")
            self.assertIn("extra argument", r.stdout)
        finally:
            os.unlink(plan.name); os.unlink(diff.name)

    def test_prose_mentioning_section_names_is_not_a_plan(self):
        """Only the two buckets were line-anchored; the rest matched category
        words anywhere, so a paragraph merely mentioning them passed as though
        every section existed."""
        plan = ("BLOCKING — none.\nProceeding unless you object: x.\n"
                "Risk level: normal — local change.\n"
                "New-behavior tests — must be observed failing first:\n- a_test\n"
                "Preservation pins — must pass before and after: none\n\n"
                "This paragraph mentions existing behavior, assumptions, uncovered and\n"
                "ambiguous cases, contract changes, NFR budgets, hold-out, and files to\n"
                "change, but defines none of them as sections.\n")
        r = run(plan)
        self.assertEqual(r.returncode, 1, f"prose mentions are not sections:\n{r.stdout}")



def revision(plan_text):
    """The 12-hex revision check-plan prints for a plan."""
    r = run(plan_text)
    m = re.search(r"plan revision ([0-9a-f]{12})", r.stdout)
    assert m, "no revision printed:" + chr(10) + r.stdout
    return m.group(1)


def gate_token_of(plan_text):
    """The 8-hex gate token, read back from `--gate` rather than recomputed.

    Recomputing the derivation here would make these tests pass against a
    checker whose own two call sites disagree - the defect
    `test_both_digest_call_sites_agree` exists to catch for the revision."""
    r = run(plan_text, ["--gate"])
    m = re.search(r"Gate token: ([0-9a-f]{8})", r.stdout)
    assert m, "no gate token printed:" + chr(10) + r.stdout
    return m.group(1)


HOLDOUT_PLAN = FULL_PLAN.replace(
    "hold-out: not required", "hold-out: required: 1 sealed test").replace(
    "Hold-out: not required " + chr(8212) + " read path",
    "Hold-out" + chr(10)
    + "- decision: required" + chr(10)
    + "- reason: money-path boundary semantics" + chr(10)
    + "- request: 1 sealed test asserting the response for a capture of 33.33."
    + chr(10)
    + "- options: `write` " + chr(8212) + " ~5 minutes; `decline` " + chr(8212)
    + " recorded as a waiver." + chr(10)
    + "- recommended: `write` " + chr(8212) + " the edge came from the same "
    "document the implementation reads." + chr(10)
    + "- storage: separate repository" + chr(10)
    + "- runner: CI hold-out job" + chr(10)
    + "- result: pending" + chr(10)
    + "- human-verified expected values: n/a")


class GatePresentationTests(unittest.TestCase):
    """`--gate` emits the step 6.1 presentation instead of prose describing it.

    Written from a real session: across eleven consecutive gates the agent
    printed the plan path, the summary and the risk line, and compressed every
    other gate-visible section - `Behavior flow`'s seven-step walk became a
    one-line prose arrow, the hold-out's nine fields became a sentence. The
    human approved eleven changes on sections they had not seen in full. The
    sections were reconstructed from memory each time; when the agent finally
    read the file, the output was correct. Every other step of this workflow
    has a mechanical check. What reached the terminal at the gate did not.
    """

    START = ("---- gate presentation: copy this block into your reply unaltered; "
             "the human does not see tool output ----")
    END = "---- end of gate presentation ----"

    def _block(self, out):
        self.assertIn(self.START, out)
        return out[out.index(self.START) + len(self.START):out.index(self.END)]

    def test_every_gate_visible_section_is_emitted_in_the_rows_order(self):
        b = self._block(run(FULL_PLAN, ["--gate"]).stdout)
        seen = [s for s in ("Hold-out", "Behavior flow", "Known gaps",
                            "Assumptions", "Uncovered", "Test altitude")
                if s in b]
        self.assertEqual(["Hold-out", "Behavior flow", "Known gaps",
                          "Assumptions", "Uncovered", "Test altitude"], seen)
        # Where each starts a line: the paragraph on the break check names
        # `Known gaps` above all of them.
        at = {s: b.index(chr(10) + s) for s in seen}
        self.assertLess(at["Hold-out"], at["Behavior flow"])
        self.assertLess(at["Behavior flow"], at["Known gaps"])
        self.assertLess(at["Known gaps"], at["Test altitude"])

    def test_behavior_flow_carries_its_own_subheadings(self):
        """Its body is a numbered walk under `Current flow` and `Flow after
        change`. Cutting the section at the next heading would print the
        narrative's title and none of the narrative - which is the compression
        this flag exists to remove, reproduced by the flag itself."""
        b = self._block(run(FULL_PLAN, ["--gate"]).stdout)
        self.assertIn("Current flow", b)
        self.assertIn("Flow after change", b)
        self.assertIn("capture requires amount == authorized", b)
        self.assertIn("(changed) capture accepts", b)

    def test_the_summary_is_emitted_verbatim(self):
        """The summary has no heading - it is the prose above the categorical
        line - so it is the one gate-visible part with nothing marking it, and
        6.2 copies it verbatim into any plan-mode surface."""
        b = self._block(run(FULL_PLAN, ["--gate"]).stdout)
        self.assertIn("Allow one capture below the authorized amount while "
                      "preserving over-capture rejection.", b)
        self.assertIn("Decision summary, verbatim:", b)

    def test_the_categorical_line_is_emitted(self):
        b = self._block(run(FULL_PLAN, ["--gate"]).stdout)
        self.assertIn("Risk: normal", b)
        self.assertIn("hold-out: not required", b)

    def test_the_plan_path_and_derived_tier_lead_the_block(self):
        b = self._block(run(FULL_PLAN, ["--gate"]).stdout)
        self.assertRegex(b.strip(), r"^Plan: .*\((small|medium|large)\)")

    def test_the_post_approval_tail_is_never_presented(self):
        """`approved_region`, not the raw text: 7.12 appends `## Intended
        change` after approval, so a re-gate reading the whole file would put
        the un-approved tail in front of the human as though it were part of
        what they are approving."""
        # `Uncovered / ambiguous` is moved last so its slice runs to EOF.
        # With the tail still in the text that slice swallows it; the section
        # keeps its bounds only because the region rule cut the tail first.
        moved = (FULL_PLAN.replace("Uncovered / ambiguous:" + NL + "- z" + NL, "")
                 + "Uncovered / ambiguous:" + NL + "- z" + NL)
        tail = (moved + "## Intended change" + NL + NL
                + "| File | Intended change |" + NL + "| --- | --- |" + NL
                + "| `a.cs` | Accepts the lower amount. |" + NL)
        b = self._block(run(tail, ["--gate"]).stdout)
        self.assertIn("- z", b)
        self.assertNotIn("Intended change", b)
        self.assertNotIn("Accepts the lower amount", b)

    def test_a_tier_that_omits_a_section_is_not_reported_as_missing(self):
        """Tiers shrink documentation. A small-tier plan correctly has no
        `Known gaps`, and demanding it would make the flag reject plans the
        checker itself accepts."""
        r = run(FULL_PLAN, ["--gate"])
        self.assertEqual(0, r.returncode)
        self.assertNotIn("MISSING from the plan file", self._block(r.stdout))

    def test_a_required_section_that_is_absent_is_named_as_missing(self):
        """Silence would let the flag paper over the hole rather than show it."""
        stripped = FULL_PLAN.replace("Assumptions:" + NL + "- y" + NL, "")
        r = run(stripped, ["--gate"])
        self.assertNotEqual(0, r.returncode)
        self.assertNotIn(self.START, r.stdout)

    def test_no_gate_block_is_printed_for_a_plan_that_fails_its_checks(self):
        """A presentation for a plan the workflow has not cleared would put a
        human in front of an approval surface that does not validate."""
        r = run("too short" + NL, ["--gate"])
        self.assertNotEqual(0, r.returncode)
        self.assertNotIn(self.START, r.stdout)

    def test_the_altitude_table_travels_inside_the_block(self):
        """5.4 says re-run until this exits 0, so on 0 the table printed with
        the checker's own diagnostics reached nobody - the defect v0.52.0 fixed
        by naming it gate-visible. It stays fixed by travelling with the rest."""
        b = self._block(run(FULL_PLAN, ["--gate"]).stdout)
        self.assertIn("Test altitude", b)
        self.assertIn("t  ? | ?", b)

    def test_without_the_flag_nothing_changes(self):
        """Report-shaped addition: the flag is opt-in, and 5.4's run must be
        byte-identical to what it was before the flag existed."""
        bare = run(FULL_PLAN)
        self.assertEqual(0, bare.returncode)
        self.assertNotIn(self.START, bare.stdout)
        self.assertIn("check-plan: test altitude", bare.stdout)
        self.assertIn("plan revision", bare.stdout)

    def test_a_label_repeated_in_prose_does_not_replace_the_section(self):
        """First occurrence wins. A later line mentioning `Known gaps` is a
        cross-reference; taking it as the section would emit one stray line
        where the gate needs the list."""
        withref = FULL_PLAN.replace(
            "Residual risk: none beyond the planned verification",
            "Known gaps were listed above and are unchanged." + NL
            + "Residual risk: none beyond the planned verification")
        b = self._block(run(withref, ["--gate"]).stdout)
        self.assertIn("Known gaps: none — the caller contract is covered", b)

class PlanRevisionTests(unittest.TestCase):
    """The revision counted edits the skill itself mandates after approval.

    7.12: append the intended-change table to the plan as `## Intended
    change`, "dating it after approval " + a record of what will be built,
    never part of what was approved". Rule 7: before the packet, replace
    `result: pending`. Rule 8: on a decline, list the human-verified expected
    values. All three land after the Approval record is written, and the
    digest was sha256 over every byte " so obeying the skill invalidated the
    approval it had just recorded, and two real changes each spent a turn
    writing a note saying nothing approved had changed.

    One of the two statements had to be wrong. "Never part of what was
    approved" is the deliberate one, so the digest follows the prose.
    """

    def setUp(self):
        self.assertEqual(run(HOLDOUT_PLAN).returncode, 0,
                         "the hold-out fixture must pass before it can pin "
                         "anything about revisions")

    def test_appending_the_intended_change_table_keeps_the_approval(self):
        before = revision(HOLDOUT_PLAN)
        after = revision(
            HOLDOUT_PLAN + chr(10) + "## Intended change" + chr(10)
            + "Appended after approval; not part of what was approved."
            + chr(10) + "| File | Intended change |" + chr(10) + "|---|---|"
            + chr(10) + "| a.cs | Accept the lower amount. |" + chr(10))
        self.assertEqual(after, before,
                         "7.12 mandates this append and calls it no part of "
                         "the approval, so it cannot invalidate the approval")

    def test_the_mandated_holdout_field_edits_keep_the_approval(self):
        before = revision(HOLDOUT_PLAN)
        for label, edited in (
            ("rule 7 result", HOLDOUT_PLAN.replace("- result: pending",
                                                   "- result: declined by human")),
            ("rule 8 values",
             HOLDOUT_PLAN.replace("- human-verified expected values: n/a",
                                  "- human-verified expected values: 33.33 "
                                  "captures, state CAPTURED")),
        ):
            self.assertEqual(revision(edited), before,
                             label + " is mandated after approval, so it "
                             "cannot invalidate the approval")

    def test_the_exemption_does_not_swallow_an_ordinary_edit(self):
        """A region-scoped digest goes vacuous by exempting too much. This is
        the assertion that keeps it honest, and it is the reason values are
        normalised rather than lines dropped."""
        before = revision(HOLDOUT_PLAN)
        for label, edited in (
            ("prose in an ordinary section",
             HOLDOUT_PLAN.replace("Residual risk: none beyond the planned "
                                  "verification",
                                  "Residual risk: the expiry path is unpinned")),
            ("the result LABEL deleted outright",
             HOLDOUT_PLAN.replace("- result: pending" + chr(10), "")),
            ("the expected-values LABEL deleted outright",
             HOLDOUT_PLAN.replace(
                 "- human-verified expected values: n/a" + chr(10), "")),
            # These two are what distinguish normalising the value from
            # dropping the line, and finding them took three tries. Deleting
            # the line moves the revision either way, because the blank line it
            # leaves behind is itself a difference; so does duplicating it, for
            # the same reason. What only normalising catches is an edit to the
            # LABEL - the rule mandates replacing the value, not rewriting the
            # field, and an agent regenerating the block can easily emit a
            # different casing or bullet.
            ("the result LABEL re-cased",
             HOLDOUT_PLAN.replace("- result: pending", "- Result: pending")),
            ("the result line's bullet changed",
             HOLDOUT_PLAN.replace("- result: pending", "* result: pending")),
            ("the result line DUPLICATED by a splice",
             HOLDOUT_PLAN.replace("- result: pending",
                                  "- result: pending" + chr(10)
                                  + "- result: passed")),
            # Renamed in both places a real rename touches. Renaming only the
            # lane left the slice claiming `t`, which the altitude check now
            # rejects as an UNKNOWN TEST before any revision is printed - the
            # first fixture it caught was this repo's own.
            ("a test name in an evidence lane",
             HOLDOUT_PLAN.replace("- t" + chr(10), "- t_renamed" + chr(10))
                         .replace("turns green: `t`", "turns green: `t_renamed`")),
        ):
            self.assertNotEqual(revision(edited), before,
                                label + " is not a mandated post-approval "
                                "edit and must still read STALE")

    def test_both_digest_call_sites_agree(self):
        """The printed revision and the one `--approval` compares against are
        two call sites. Normalising one and not the other would make every
        plan read stale for the opposite reason."""
        with tempfile.TemporaryDirectory() as d:
            plan = Path(d) / "p.md"
            plan.write_text(HOLDOUT_PLAN, encoding="utf-8")
            rev = revision(HOLDOUT_PLAN)
            rec = Path(d) / "p.approval.log"
            # A typed message, not the bare option label: the label is now its
            # own failure, and this test is about the two digest call sites.
            rec.write_text("Approved by: " + chr(34) + "looks right, go" + chr(34)
                           + "; plan: p.md@" + rev + "."
                           + " gate-token: " + gate_token_of(HOLDOUT_PLAN) + "."
                           + chr(10), encoding="utf-8")
            # the mandated append lands after the record is written
            plan.write_text(HOLDOUT_PLAN + chr(10) + "## Intended change"
                            + chr(10) + "Dated after approval." + chr(10),
                            encoding="utf-8")
            r = subprocess.run(
                [sys.executable, SCRIPT, str(plan), "--approval", str(rec)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=15)
            self.assertNotIn("APPROVAL STALE", r.stdout,
                             "the two digest call sites disagree, so the "
                             "mandated append still voids the approval:"
                             + chr(10) + r.stdout)
            self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_required_section_cannot_hide_in_the_unapproved_tail(self):
        """`## Intended change` runs to EOF, because under `phased` its body
        carries `## Phase N` headings that bounding at the next heading would
        leave inside the digest. The cost is that anything below it is also
        exempt, so the one thing that would matter is checked."""
        r = run(HOLDOUT_PLAN + chr(10) + "## Intended change" + chr(10)
                + "Dated after approval." + chr(10) + chr(10)
                + "Residual risk: moved below the approval line." + chr(10))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("UN-APPROVED TAIL", r.stdout, r.stdout)


class ApprovalProvenanceTests(unittest.TestCase):
    """6.4 wants an affirmative typed message, and the record quotes it — but a
    quoted option label satisfied that check, and an option label is what an
    interactive selector returns. This is observed, not hypothetical: a gate was
    resolved with the highlighted default while the human typed an unrelated
    slash command, the agent quoted `"Approve"`, this checker said the record was
    verified, and the production edit ran.

    REVERSED 2026-09-21, intent-born: the owner asked for selectable options at
    every stop, the gate included, so a bare label is now a legitimate way to
    approve and rejecting it outright would fail every gate. What the guard
    still refuses is a label that does not say how it arrived, because a label
    alone reads the same whether the human chose it or a selector resolved on a
    default. Traceability, not prevention; prevention moved to the harness with
    the owner's decision, and that cost is recorded beside the route ratchet.
    """

    def record(self, message, plan_text=None):
        plan_text = FULL_PLAN if plan_text is None else plan_text
        with tempfile.TemporaryDirectory() as d:
            plan = Path(d) / "p.md"
            plan.write_text(plan_text, encoding="utf-8")
            rec = Path(d) / "p.approval.log"
            rec.write_text("Approved by: " + chr(34) + message + chr(34)
                           + "; plan: p.md@" + revision(plan_text) + "."
                           + " gate-token: " + gate_token_of(plan_text) + "."
                           + chr(10), encoding="utf-8")
            return subprocess.run(
                [sys.executable, SCRIPT, str(plan), "--approval", str(rec)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=15)

    def test_an_option_label_is_not_a_typed_approval(self):
        """The exact record that shipped the unapproved edit."""
        r = self.record("Approve")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("option label", r.stdout)

    def test_a_label_that_says_it_was_selected_is_approval(self):
        """The shape the reversal exists to allow. Before 2026-09-21 this was a
        failure; after it, refusing it would stop every gate the owner asked to
        be answered with a click."""
        r = self.record('approve" (selected at the gate)')
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("approval record verified", r.stdout)

    def test_a_label_that_says_it_was_typed_is_approval(self):
        """The escape hatch that predates the reversal still works, so a human
        who really typed the word is not pushed into claiming a selection."""
        r = self.record('approve" (typed at the gate)')
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_the_refusal_asks_for_provenance_rather_than_a_retyped_message(self):
        """The message is the whole instruction the agent acts on. Left as-is it
        would tell the agent to re-present a gate the human already answered,
        which is the round-trip the reversal removes."""
        r = self.record("Approve")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("does not say how it arrived", r.stdout)
        self.assertIn("selected at the gate", r.stdout)
        self.assertNotIn("re-present the gate", r.stdout)

    def test_every_label_6_3_prints_is_caught_however_it_is_cased(self):
        for label in ("approve", "APPROVE", "Approve.", "Approve with changes",
                      "reject"):
            r = self.record(label)
            self.assertEqual(r.returncode, 1,
                             label + " reads as a typed message:" + chr(10)
                             + r.stdout)
            self.assertIn("option label", r.stdout)

    def test_the_canonical_typed_approval_survives_the_guard(self):
        """`worked-change.md` quotes a sentence that ends in the word Approved.
        Stripping punctuation to catch `Approve.` must not reach into it."""
        r = self.record("release the remainder when the authorization "
                        "expires. Approved.")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("approval record verified", r.stdout)

    def test_a_typed_message_that_merely_contains_a_label_survives(self):
        for message in ("approve, but watch the rounding",
                        "I approve", "looks right, go"):
            r = self.record(message)
            self.assertEqual(r.returncode, 0,
                             message + " is a typed message and must pass:"
                             + chr(10) + r.stdout)

    def test_the_break_check_choices_are_labels_like_the_other_three(self):
        """From 0.65.0 the gate offers a fourth choice, with the break check or
        without it, and that choice is an approval. Clicked, it reads the same
        as a selector resolving on a default, so it has to say how it arrived."""
        for label in ("approve, with the break check", "Approve, without the break check."):
            r = self.record(label)
            self.assertEqual(r.returncode, 1, label + chr(10) + r.stdout)
            self.assertIn("option label", r.stdout)
        for said in ('approve, with the break check" (selected at the gate)',
                     'approve, without the break check" (typed at the gate)'):
            r = self.record(said)
            self.assertEqual(r.returncode, 0, said + chr(10) + r.stdout)


# The top of a plan as the format shows it from 0.64.0: a title, the
# requirement and the intended behavior, the highest risk, then the decisions
# the human may refuse, then the `Risk:` line. Below it, FULL_PLAN as it is.
TITLE = "# One capture may be less than was authorized"
_OLD_REQUIREMENT = ("Business requirement: allow one capture below the authorized amount" + NL
                    + "Intended behavior: capture accepts 0 < amount <= authorized and moves "
                    + "to CAPTURED" + NL)
TITLED_PLAN = NL.join([
    TITLE,
    "",
    "Business requirement: allow one capture below the authorized amount",
    "",
    "Intended behavior:",
    "- A capture above zero and up to the authorized amount is accepted.",
    "",
    "Highest risk: the amount rule sits on a money path.",
    "",
    "You can refuse:",
    "1. Business requirement, as worded above.",
    "",
    "",
]) + FULL_PLAN.split(NL, 1)[1].replace(_OLD_REQUIREMENT, "", 1)


class TitledPlanTests(unittest.TestCase):
    """A plan may open with a title. From 0.64.0 the format shows one, then the
    requirement and the intended behavior in plain words, then the decisions
    the human may refuse and what they act on, then the `Risk:` line. Asked
    for by the owner at a real gate, where the plan had no title and the
    requirement came after some 1,400 characters of decisions.
    """

    START = GatePresentationTests.START
    END = GatePresentationTests.END

    def block(self, plan):
        out = run(plan, ["--gate"]).stdout
        self.assertIn(self.START, out, out)
        return out[out.index(self.START) + len(self.START):out.index(self.END)]

    def test_the_fixture_moved_the_requirement_into_the_top(self):
        self.assertEqual(1, TITLED_PLAN.count("Business requirement:"))
        self.assertEqual(1, TITLED_PLAN.count("Intended behavior:"))
        self.assertLess(TITLED_PLAN.index("Intended behavior:"), TITLED_PLAN.index("Risk: normal"))

    # ---------------------------------------------------------- the opening check
    def test_a_plan_in_the_new_shape_passes(self):
        r = run(TITLED_PLAN)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_title_of_any_length_opens_a_plan(self):
        """Before, the first line had to be prose of 20 characters or more, so
        a short title failed as a missing summary."""
        for title in ("# Partial capture", "# Capture", "## Partial capture"):
            r = run(TITLED_PLAN.replace(TITLE, title, 1))
            self.assertEqual(r.returncode, 0, title + NL + r.stdout)

    def test_a_title_does_not_stand_in_for_the_decisions(self):
        """The opening check exists because deleting the summary went unnoticed.
        Behind a title, the requirement and the intended behavior are not the
        decisions: a titled plan whose top names nothing to refuse fails,
        whether the list is gone or only its items are."""
        for cut in ("You can refuse:" + NL + "1. Business requirement, as worded above." + NL,
                    "1. Business requirement, as worded above." + NL):
            plan = TITLED_PLAN.replace(cut, "", 1)
            self.assertNotEqual(plan, TITLED_PLAN)
            r = run(plan)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("MISSING the decisions you can refuse", r.stdout)

    def test_the_list_counts_only_above_the_risk_line(self):
        """A `You can refuse:` list written under the `Risk:` line is not in
        the part of the plan the gate prints as its top."""
        moved = TITLED_PLAN.replace(
            "You can refuse:" + NL + "1. Business requirement, as worded above." + NL, "", 1
        ).replace("Risk level:", "You can refuse:" + NL
                  + "1. Business requirement, as worded above." + NL + NL + "Risk level:", 1)
        r = run(moved)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("MISSING the decisions you can refuse", r.stdout)

    def test_a_title_that_opens_with_a_sections_name_is_refused_as_a_title(self):
        """Every section pattern accepts a `#` heading, so a title beginning
        with a section's name reads as that section: `# Risk-based …`
        satisfies the `Risk level` presence check. A plan that opens with a
        section written as a heading has no title at all. Both are refused
        before any other check, with the advice that fits both: a title whose
        first words name no section. Before, the second was told its summary
        was missing; told to reword its title, an agent would have reworded
        the section's name. `# Risk of …` reads as a title: that pattern
        wants a colon or a dash after the word."""
        self.assertEqual(0, run(TITLED_PLAN.replace(TITLE, "# Risk of double capture", 1)).returncode)
        untitled = TITLED_PLAN.replace(TITLE + NL + NL, "", 1)
        plans = [TITLED_PLAN.replace(TITLE, title, 1) for title in (
            "# Blocking a second capture", "# Risk-based capture limits",
            "# Structure of the capture rule", "# ADR draft for captures")]
        plans.append(untitled.replace("Business requirement:", "## Business requirement:", 1))
        for plan in plans:
            r = run(plan)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("which reads as a section, not as a title", r.stdout)
            self.assertIn("Open the plan with a title whose first words name no section.",
                          r.stdout)
            self.assertNotIn("MISSING", r.stdout)

    def test_an_older_plan_with_a_title_above_its_summary_still_passes(self):
        """Six real plans open that way: a title, then the summary prose."""
        for title in ("# Partial capture", "# One capture may be less than was authorized"):
            r = run(title + NL + NL + FULL_PLAN)
            self.assertEqual(r.returncode, 0, r.stdout)

    def test_an_untitled_plan_still_needs_its_opening_summary(self):
        for plan in ("Short summary." + NL + FULL_PLAN.split(NL, 1)[1],
                     FULL_PLAN.split(NL, 1)[1],
                     TITLED_PLAN.replace(TITLE + NL + NL, "", 1)):
            r = run(plan)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("MISSING the decision summary", r.stdout)

    # ---------------------------------------------------------- the gate
    def test_the_gate_shows_the_title_right_under_the_plan_path(self):
        lines = self.block(TITLED_PLAN).strip().split(NL)
        self.assertRegex(lines[0], r"^Plan: .*\((small|medium|large)\)$")
        self.assertEqual(["", TITLE, ""], lines[1:4])
        self.assertNotIn("Decision summary, verbatim:", NL.join(lines))

    def test_the_gate_shows_the_requirement_and_behavior_before_the_decisions(self):
        b = self.block(TITLED_PLAN)
        marks = (TITLE, "Business requirement: allow one capture below the authorized amount",
                 "- A capture above zero and up to the authorized amount is accepted.",
                 "Highest risk: the amount rule sits on a money path.", "You can refuse:",
                 "1. Business requirement, as worded above.", "Risk: normal", "Hold-out")
        at = [b.index(m) for m in marks]
        self.assertEqual(sorted(at), at)

    def test_an_older_plan_with_a_title_prints_it_and_its_summary_unlabelled(self):
        b = self.block("# Partial capture" + NL + NL + FULL_PLAN)
        lines = b.strip().split(NL)
        self.assertEqual(["", "# Partial capture", "",
                          "Allow one capture below the authorized amount while preserving "
                          "over-capture rejection."], lines[1:5])
        self.assertNotIn("Decision summary, verbatim:", b)

    def test_an_untitled_plan_keeps_its_label(self):
        lines = self.block(FULL_PLAN).strip().split(NL)
        self.assertEqual(["", "Decision summary, verbatim:", ""], lines[1:4])


class GateTokenTests(unittest.TestCase):
    """The revision alone cannot show the gate presentation was ever rendered:
    every run prints it, so a record can name the right revision while the
    human saw nothing. That is not hypothetical — it is how an 8.6 amendment
    was approved from the agent's summary of what changed rather than from the
    plan's own decision summary, which 8.6 requires and the agent skipped.

    The token is printed ONLY inside the block, so a record carrying it is
    evidence the block was rendered somewhere a human could read it.
    Traceability, not proof: an agent determined to fake it can recompute the
    digest. It closes the accident, not the lie.
    """

    def record(self, token_line, plan_text=None):
        plan_text = FULL_PLAN if plan_text is None else plan_text
        with tempfile.TemporaryDirectory() as d:
            plan = Path(d) / "p.md"
            plan.write_text(plan_text, encoding="utf-8")
            rec = Path(d) / "p.approval.log"
            rec.write_text("Approved by: " + chr(34) + "looks right, go"
                           + chr(34) + "; plan: p.md@" + revision(plan_text)
                           + "." + token_line + chr(10), encoding="utf-8")
            return subprocess.run(
                [sys.executable, SCRIPT, str(plan), "--approval", str(rec)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=15)

    def test_the_token_is_printed_only_inside_the_gate_block(self):
        """Its whole value rests on this. Printed among the summary lines every
        run emits, it could be quoted by an agent that never rendered the
        block, and it would be checking nothing."""
        plain = run(FULL_PLAN)
        self.assertEqual(plain.returncode, 0, plain.stdout)
        self.assertNotIn("Gate token:", plain.stdout)
        out = run(FULL_PLAN, ["--gate"]).stdout
        self.assertIn("Gate token:", out)
        self.assertLess(out.index("---- gate presentation:"),
                        out.index("Gate token:"), out)
        self.assertLess(out.index("Gate token:"),
                        out.index("---- end of gate presentation ----"), out)

    def test_a_record_without_a_token_is_not_approval(self):
        r = self.record("")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("no gate token", r.stdout)

    def test_the_refusal_names_the_token_the_record_should_carry(self):
        """The message is the whole instruction the agent acts on; without the
        value it would send the agent back to re-run the gate to read one
        number off it."""
        r = self.record("")
        self.assertIn("gate-token: " + gate_token_of(FULL_PLAN), r.stdout)

    def test_the_right_token_is_approval(self):
        r = self.record(" gate-token: " + gate_token_of(FULL_PLAN) + ".")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("approval record verified", r.stdout)

    def test_a_token_from_another_plan_is_caught(self):
        """The token is derived from the revision, so a stale one means the
        block the human read was a different plan."""
        r = self.record(" gate-token: " + gate_token_of(HOLDOUT_PLAN) + ".")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("GATE TOKEN MISMATCH", r.stdout)

    def test_a_waiver_passes_only_because_it_is_written_down(self):
        """Records predating this check are real approvals and must not be
        voided retroactively — but the gap is stated in the record rather than
        assumed by the reader."""
        r = self.record(" gate-token: n/a (predates gate tokens)")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("approval record verified", r.stdout)

    def test_a_stale_revision_is_still_reported_as_staleness(self):
        """Ordering: an amended plan must read STALE, not `no gate token`. The
        first names what happened; the second would send the agent to fix a
        record whose real problem is that the plan moved under it."""
        with tempfile.TemporaryDirectory() as d:
            plan = Path(d) / "p.md"
            plan.write_text(FULL_PLAN, encoding="utf-8")
            rec = Path(d) / "p.approval.log"
            rec.write_text("Approved by: " + chr(34) + "go" + chr(34)
                           + "; plan: p.md@000000000000." + chr(10),
                           encoding="utf-8")
            r = subprocess.run(
                [sys.executable, SCRIPT, str(plan), "--approval", str(rec)],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=15)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("APPROVAL STALE", r.stdout)
            self.assertNotIn("no gate token", r.stdout)


class DuplicateSectionShapeTests(unittest.TestCase):
    """Third instance of one defect: a NAME at the start of a line counted as
    a section, so any line merely labelled with one read as a duplicate.

    (1) A categorical line ordering its fields differently counted as a second
    `risk level`, patched by excluding that one line. (2) A decision-summary
    line labelled with a section name; the format's own example passes only
    because its labels are abbreviated far enough to evade this, which nothing
    recorded. (3) `Current flow, unchanged adjacent paths` " a heading the
    format demonstrates " rejected a valid plan as corrupt.

    Patching instances produced three of them, so the fix is the shape: this
    check counts SECTIONS, and a section heading is a line that is nothing but
    its own name. Latent fourth instance closed by the same rule: a plan with
    two `BLOCKING` questions, which the format positively invites.
    """

    def test_a_heading_that_continues_into_other_words_is_not_a_duplicate(self):
        r = run(FULL_PLAN.replace(
            "Flow after change:",
            "Current flow, unchanged adjacent paths:" + chr(10)
            + "- the refund path is untouched." + chr(10)
            + "Flow after change:"))
        self.assertEqual(r.returncode, 0,
                         "a compound heading beginning with a section name is "
                         "a different label, not a second section:" + chr(10)
                         + r.stdout)

    def test_a_summary_line_labelled_with_a_section_name_is_not_a_duplicate(self):
        r = run(FULL_PLAN.replace(
            "Risk level: normal",
            "- Existing behavior: unchanged on the read path." + chr(10)
            + "Risk level: normal"))
        self.assertEqual(r.returncode, 0,
                         "the gate-visible summary names one line per "
                         "refusable decision; labelling one with a section "
                         "name is not a second section:" + chr(10) + r.stdout)

    def test_two_blocking_questions_are_not_a_duplicate(self):
        r = run(STILL_ASKING.replace(
            "- auth hold on the released remainder? (recommend: expires with the auth)",
            "- auth hold on the released remainder? (recommend: expires with the auth)"
            + chr(10) + "BLOCKING: does the fee follow the partial amount?"))
        self.assertEqual(r.returncode, 0,
                         "a plan may carry more than one open question:"
                         + chr(10) + r.stdout)

    def test_a_genuinely_duplicated_heading_is_still_rejected(self):
        """Rule 8's own test: the shape rule must not have deleted the check.
        A corrupt plan spliced a duplicate section in and this checker passed
        it 19 of 19 by only asking whether each heading appeared at least
        once."""
        spliced = "Existing behavior (openapi.yaml; CaptureTests.cs):"
        self.assertIn(spliced, FULL_PLAN, "the heading to splice moved")
        r = run(FULL_PLAN + chr(10) + spliced + chr(10)
                + "- spliced in by a failed sed." + chr(10))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("DUPLICATED", r.stdout, r.stdout)



LAYERS = {"CTDD_LAYERS": "Domain;Application;Persistence"}


def layered_plan(test_path, owner_path, claim="`t`"):
    """FULL_PLAN with the one test given a path and the one slice given an owner."""
    return FULL_PLAN.replace(
        "New-behavior tests — must be observed failing first:" + chr(10) + "- t",
        "New-behavior tests — must be observed failing first:" + chr(10) + "- t"
        + chr(10) + "  - path: `" + test_path + "`.").replace(
        "- a.cs — accept the lower amount; turns green: `t`",
        "- `" + owner_path + "` — accept the lower amount; turns green: " + claim)


class TestAltitudeTests(unittest.TestCase):
    """Every test's level follows from which production file turns it green.
    `Implementation slices` already links them with `turns green:`, and a real
    plan wrote that link three times for nineteen tests, by wildcard. Nothing
    made the author say, per test, who owns the behaviour, and the altitude
    was wrong until the human asked. This was the fourth or fifth plan in a
    row where they had to. Two prose fixes preceded this and did not stop it.
    """

    def test_a_test_no_slice_turns_green_is_an_orphan(self):
        r = run(FULL_PLAN.replace("turns green: `t`", "no test named here"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("NO OWNER", r.stdout)
        self.assertIn("`t`", r.stdout.replace("t  ", "`t` "), r.stdout)

    def test_a_wildcard_claim_is_rejected_not_expanded(self):
        for claim in ("every `t_*` test", "the three `t?` tests"):
            r = run(FULL_PLAN.replace("turns green: `t`", "turns green: " + claim))
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("VAGUE OWNERSHIP", r.stdout, r.stdout)
            self.assertIn("wildcard", r.stdout, r.stdout)

    def test_a_claim_naming_no_test_is_rejected(self):
        r = run(FULL_PLAN.replace("turns green: `t`", "turns green: the boundary tests"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("VAGUE OWNERSHIP", r.stdout)
        self.assertIn("no test named", r.stdout)
        self.assertIn(OWNS_NONE, r.stdout.split(NL))

    def test_a_slice_that_turns_nothing_green_is_told_to_leave_the_clause_out(self):
        """Plans wrote `turns green: none` for a slice of wiring or schema and
        were refused with no word on what to write instead. Leaving the clause
        out passes; the message says so, and only where it helps."""
        wiring = "- `b.cs` — registers it; turns green: none"
        plan = FULL_PLAN.replace("turns green: `t`", "turns green: `t`" + NL + wiring)
        r = run(plan)
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertIn("  b.cs — turns green: none   [no test named]", r.stdout.split(NL))
        self.assertIn(OWNS_NONE, r.stdout.split(NL))
        r = run(plan.replace("; turns green: none", ""))
        self.assertEqual(0, r.returncode, r.stdout)
        r = run(FULL_PLAN.replace("turns green: `t`", "turns green: every `t_*` test"))
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertNotIn(OWNS_NONE, r.stdout)

    def test_a_claim_on_a_test_no_lane_names_is_unknown(self):
        """A misspelt claim would otherwise orphan the real test silently."""
        r = run(FULL_PLAN.replace("turns green: `t`", "turns green: `t_typo`"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("UNKNOWN TEST", r.stdout)
        self.assertIn("t_typo", r.stdout)

    def test_the_full_plan_and_a_claimed_pin_pass(self):
        self.assertEqual(run(FULL_PLAN).returncode, 0, run(FULL_PLAN).stdout)
        pinned = FULL_PLAN.replace(
            "Preservation pins — must pass before and after: none",
            "Preservation pins — must pass before and after:" + chr(10) + "- p_old").replace(
            "turns green: `t`", "turns green: `t`, `p_old`")
        r = run(pinned)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_the_small_tier_has_no_slices_and_is_not_checked(self):
        small = FULL_PLAN.replace(
            "New-behavior tests — must be observed failing first:" + chr(10) + "- t",
            "New-behavior tests: none — pure refactor").replace(
            "Preservation pins — must pass before and after: none",
            "Preservation pins — must pass before and after:" + chr(10) + "- p")
        r = run(small)
        self.assertNotIn("NO OWNER", r.stdout)
        self.assertNotIn("VAGUE", r.stdout)

    def test_the_table_prints_and_says_when_layers_are_unconfigured(self):
        r = run(FULL_PLAN)
        self.assertIn("test altitude", r.stdout)
        self.assertIn("layers not configured", r.stdout)

    def test_a_test_above_its_owner_is_misplaced(self):
        r = run(layered_plan("tests/Shop.Application.Tests/T.cs",
                             "src/Shop.Domain/Rule.cs"), env=LAYERS)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("MISPLACED", r.stdout)
        self.assertIn("above the Domain code", r.stdout, r.stdout)

    def test_a_test_below_its_owner_is_misplaced(self):
        r = run(layered_plan("tests/Shop.Domain.Tests/T.cs",
                             "src/Shop.Application/Handler.cs"), env=LAYERS)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("below the Application code", r.stdout, r.stdout)

    def test_a_test_at_its_owners_layer_passes(self):
        r = run(layered_plan("tests/Shop.Persistence.Tests/T.cs",
                             "src/Shop.Persistence/Repo.cs"), env=LAYERS)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("Persistence | Persistence", r.stdout)

    def test_two_owners_mean_the_higher_layer(self):
        """A test turned green by a Domain rule and an Application handler must
        sit where it can observe both."""
        two = layered_plan("tests/Shop.Application.Tests/T.cs", "src/Shop.Domain/Rule.cs")
        two = two.replace(
            "Implementation slices:",
            "Implementation slices:" + chr(10)
            + "- `src/Shop.Application/Handler.cs` — wires the rule; turns green: `t`")
        r = run(two, env=LAYERS)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_layer_names_match_whole_segments_only(self):
        """A layer name inside an identifier is not that layer. The first version
        of this test used `DomainEvents.cs` under Application and was vacuous:
        matched bare, `Domain` (6) still loses to `Application` (11) under
        longest-match, so the boundary rule was masked and its probe did not
        fire. The load-bearing case needs the false substring to be the longest
        match: `PersistenceHelpers.cs` under Domain. Bounded, the owner is
        Domain and the Domain test sits at its layer; bare, `Persistence` wins
        and the same test reads as below its owner."""
        r = run(layered_plan("tests/Shop.Domain.Tests/T.cs",
                             "src/Shop.Domain/PersistenceHelpers.cs"), env=LAYERS)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("Domain | Domain", r.stdout, r.stdout)
        # the original case, kept for intent; not what makes the probe fire
        r = run(layered_plan("tests/Shop.Application.Tests/T.cs",
                             "src/Shop.Application/DomainEvents.cs"), env=LAYERS)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_an_unclassifiable_path_never_reads_as_placed(self):
        r = run(layered_plan("tests/Misc/T.cs", "src/Shop.Domain/Rule.cs"), env=LAYERS)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("?", r.stdout)

    def test_the_owner_is_any_backticked_path_that_resolves_to_a_layer(self):
        """A real plan opened two phase bullets with a `.sql` path and a route
        name, so the first backticked token resolved to no layer and twenty of
        twenty-nine tests had owner `?`, which skipped the comparison. The plan
        was reworded only so the checker could find an owner."""
        plan = layered_plan("tests/Shop.Application.Tests/T.cs",
                            "db/SetState.sql").replace(
            "`db/SetState.sql` — accept",
            "`db/SetState.sql` and `src/Shop.Domain/Rule.cs` — accept")
        r = run(plan, env=LAYERS)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("MISPLACED", r.stdout)
        self.assertIn("above the Domain code", r.stdout, r.stdout)

    def test_an_owner_no_layer_resolves_is_said_not_skipped(self):
        """With layers configured, `?` means the comparison did not happen.
        That is said, in the plain run and inside the gate block."""
        plan = layered_plan("tests/Shop.Application.Tests/T.cs", "db/SetState.sql")
        r = run(plan, env=LAYERS)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("NOT PLACED", r.stdout)
        self.assertIn("t", r.stdout[r.stdout.index("NOT PLACED"):])
        g = run(plan, ["--gate"], env=LAYERS)
        block = g.stdout[g.stdout.index("---- gate presentation"):]
        self.assertIn("NOT PLACED", block)

    def test_malformed_slices_do_not_pass_silently(self):
        """Empty section, a slice with only prose, a lane with a bullet and no
        slices at all - each must reach a verdict about `t`, not a clean exit."""
        for broken in (
            FULL_PLAN.replace("- a.cs — accept the lower amount; turns green: `t`", ""),
            FULL_PLAN.replace("- a.cs — accept the lower amount; turns green: `t`",
                              "- a.cs — accept the lower amount."),
        ):
            r = run(broken)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("NO OWNER", r.stdout)


KINDS = "UnitTests;IntegrationTests"
UNIT_DIR = "tests/Shop.Application.UnitTests"
HEAVY_TEST = "tests/Shop.Application.IntegrationTests/T.cs"
HANDLER = "src/Shop.Application/Handler.cs"
REASON = "the unique index on the real database."


class HarnessTests(unittest.TestCase):
    """One layer, two test projects. The layer check reads a unit project and
    an integration project of one layer as the same place, so a real plan put
    seven handler tests in the heavier of the two, the table matched them all,
    and the human found it by reading project names. With `harnesses`
    configured, a test in a heavier project says what it needs from it,
    wherever a lighter project of the same layer exists to hold it instead.
    """

    def project(self, *dirs):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        for d in dirs:
            os.makedirs(os.path.join(root, d))
        return root

    def check(self, test_path=HEAVY_TEST, owner=HANDLER, dirs=(UNIT_DIR,), needs=None,
              kinds=KINDS, extra=None):
        plan = layered_plan(test_path, owner)
        if needs is not None:
            plan = plan.replace("  - path: `" + test_path + "`.",
                                "  - path: `" + test_path + "`." + NL + "  - needs: " + needs)
        env = dict(LAYERS, CLAUDE_PROJECT_DIR=self.project(*dirs))
        if kinds:
            env["CTDD_HARNESSES"] = kinds
        return run(plan, extra, env=env)

    def test_without_the_setting_nothing_is_asked_and_the_table_is_what_it_was(self):
        r = self.check(kinds=None)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("check-plan: test altitude — test layer | owning layer", r.stdout)
        self.assertIn("  t  Application | Application", r.stdout)
        self.assertNotIn("harness", r.stdout.lower())

    def test_a_heavier_test_beside_a_lighter_project_must_say_why(self):
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("HEAVIER HARNESS, NO REASON", r.stdout)
        self.assertIn("t sits in IntegrationTests (" + HEAVY_TEST + "); the same layer has "
                      "UnitTests beside it", r.stdout)
        # The refusal is where the line is taught: no skill or reference names it.
        self.assertIn("`  - needs: <", r.stdout)

    def test_a_reason_passes_and_is_printed_under_its_test(self):
        r = self.check(needs=REASON)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("check-plan: test altitude — test layer · harness | owning layer", r.stdout)
        lines = r.stdout.split(NL)
        row = lines.index("  t  Application · IntegrationTests | Application")
        self.assertEqual(lines[row + 1], "      needs: " + REASON)

    def test_the_reason_reaches_the_human_inside_the_gate_block(self):
        r = self.check(needs=REASON, extra=["--gate"])
        self.assertEqual(r.returncode, 0, r.stdout)
        block = r.stdout[r.stdout.index(GatePresentationTests.START):
                         r.stdout.index(GatePresentationTests.END)]
        self.assertIn("Test altitude — test layer · harness | owning layer", block)
        self.assertIn("  t  Application · IntegrationTests | Application" + NL
                      + "      needs: " + REASON, block)

    def test_no_gate_block_is_printed_while_a_reason_is_owed(self):
        r = self.check(extra=["--gate"])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertNotIn(GatePresentationTests.START, r.stdout)

    def test_a_layer_with_one_test_project_is_not_asked(self):
        """Asked there, the question has one answer and every test gives it."""
        r = self.check(dirs=())
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("  t  Application · IntegrationTests | Application", r.stdout)
        self.assertIn("no reason is asked of 1 test(s)", r.stdout)

    def test_the_lightest_harness_is_not_asked_and_shows_no_reason(self):
        r = self.check(test_path=UNIT_DIR + "/T.cs", needs="left over from a move.")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("  t  Application · UnitTests | Application", r.stdout)
        self.assertNotIn("needs:", r.stdout)

    def test_words_for_nothing_and_a_placeholder_are_not_a_reason(self):
        for said in ("none — a fake repository is enough.", "n/a", "Nothing.", "TBD",
                     "<what only that project can reach>", "", "—", "-"):
            r = self.check(needs=said)
            self.assertEqual(r.returncode, 1, repr(said) + NL + r.stdout)
            self.assertIn("HEAVIER HARNESS, NO REASON", r.stdout)

    def test_a_reason_that_only_begins_with_such_a_word_is_one(self):
        r = self.check(needs="none of the fakes models the unique index.")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_project_the_setting_does_not_name_is_said(self):
        """A `?` in the column reads like a test nobody had a question about."""
        r = self.check(test_path="tests/Shop.Application.Specs/T.cs")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("  t  Application · ? | Application", r.stdout)
        self.assertIn("HARNESS NOT NAMED", r.stdout)

    def test_only_the_lighter_projects_that_exist_are_named(self):
        three = "UnitTests;IntegrationTests;EndToEndTests"
        path = "tests/Shop.Application.EndToEndTests/T.cs"
        one = self.check(test_path=path, dirs=("tests/Shop.Application.IntegrationTests",), kinds=three)
        self.assertEqual(one.returncode, 1, one.stdout)
        self.assertIn("the same layer has IntegrationTests beside it", one.stdout)
        both = self.check(test_path=path, dirs=("tests/Shop.Application.IntegrationTests", UNIT_DIR),
                          kinds=three)
        self.assertIn("the same layer has UnitTests, IntegrationTests beside it", both.stdout)

    def test_the_rest_of_the_project_name_is_kept_when_looking_beside(self):
        """The directory that carries the kind is renamed, not replaced."""
        path = "tests/IntegrationTests.Shop.Application/T.cs"
        self.assertEqual(self.check(test_path=path, dirs=("tests/UnitTests.Shop.Application",)).returncode, 1)
        self.assertEqual(self.check(test_path=path, dirs=("tests/UnitTests",)).returncode, 0)

    def test_a_kind_named_by_a_folder_is_looked_for_as_a_folder(self):
        path, kinds = "tests/integration/Application/t.py", "unit;integration"
        r = self.check(test_path=path, dirs=("tests/unit",), kinds=kinds)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("the same layer has unit beside it", r.stdout)
        self.assertEqual(self.check(test_path=path, dirs=("tests/units",), kinds=kinds).returncode, 0)

    def test_a_kind_in_the_file_name_always_has_a_lighter_one(self):
        """A lighter file can sit in the same folder, so there is nothing on
        disk to look for and the question is always asked."""
        r = self.check(test_path="tests/Application/order.integration.test.ts", dirs=(),
                       kinds="unit;integration")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("HEAVIER HARNESS, NO REASON", r.stdout)

    def test_the_repository_file_configures_it(self):
        root = self.project(UNIT_DIR)
        with open(os.path.join(root, ".ctdd.json"), "w", encoding="utf-8") as fh:
            json.dump({"layers": LAYERS["CTDD_LAYERS"], "harnesses": KINDS}, fh)
        r = run(layered_plan(HEAVY_TEST, HANDLER), env={"CLAUDE_PROJECT_DIR": root})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("HEAVIER HARNESS, NO REASON", r.stdout)

    # ------------------------------------- the settings file, written wrong
    def settings(self, text):
        """The plan the check refuses, in a repository whose `.ctdd.json`
        holds `text`."""
        root = self.project(UNIT_DIR)
        with open(os.path.join(root, ".ctdd.json"), "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        return run(layered_plan(HEAVY_TEST, HANDLER), env={"CLAUDE_PROJECT_DIR": root})

    def test_lists_written_as_json_arrays_are_read(self):
        """Only a string was read, so an array was an unset key: `layers` and
        `harnesses` both went quiet and this plan passed with exit 0."""
        r = self.settings(json.dumps({"layers": LAYERS["CTDD_LAYERS"].split(";"),
                                      "harnesses": KINDS.split(";")}))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("HEAVIER HARNESS, NO REASON", r.stdout)

    def test_a_comma_after_the_last_entry_stops_the_check(self):
        """It dropped the whole file, `layers` included, and the plan passed."""
        r = self.settings('{"layers": "%s", "harnesses": "%s",}'
                          % (LAYERS["CTDD_LAYERS"], KINDS))
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("check-plan: `.ctdd.json` is not valid JSON", r.stdout)
        self.assertIn("not a pass", r.stdout)
        self.assertNotIn("test altitude", r.stdout)

    def test_a_known_key_holding_a_number_stops_the_check(self):
        r = self.settings('{"layers": "%s", "harnesses": 2}' % LAYERS["CTDD_LAYERS"])
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("check-plan: `.ctdd.json`: `harnesses` is a number", r.stdout)

    def test_a_misspelt_key_is_named_and_the_check_runs_without_it(self):
        r = self.settings('{"layers": "%s", "harness": "%s"}' % (LAYERS["CTDD_LAYERS"], KINDS))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("check-plan: `.ctdd.json` has a key this plugin does not read: "
                      "`harness`. Did you mean `harnesses`? It is ignored.", r.stderr)
        self.assertIn("check-plan: test altitude — test layer | owning layer", r.stdout)

    def test_an_unreadable_file_stops_it_before_it_names_the_plan_folder(self):
        """Carrying on would answer `docs/plans`, the default, for a
        repository whose file was pointing somewhere else."""
        root = self.project()
        with open(os.path.join(root, ".ctdd.json"), "w", encoding="utf-8") as fh:
            fh.write('{"planDir": "plans",}')
        r = run("", ["--plan-dir"], env={"CLAUDE_PROJECT_DIR": root})
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertNotIn("docs/plans", r.stdout)

    def test_a_misplaced_layer_is_settled_before_the_harness(self):
        """Moving a test to its owner's layer changes which project it is in,
        so asking about the project first would ask about the wrong one."""
        r = self.check(owner="src/Shop.Domain/Rule.cs")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("MISPLACED", r.stdout)
        self.assertNotIn("HEAVIER HARNESS", r.stdout)

    # ------------------------------------------------- a plan already approved
    def plan_run(self, root, *extra, kinds=KINDS):
        env = dict(os.environ, **LAYERS)
        env.pop("CLAUDE_PROJECT_DIR", None)
        env.pop("CTDD_HARNESSES", None)
        if kinds:
            env["CTDD_HARNESSES"] = kinds
        return subprocess.run([sys.executable, SCRIPT, "p.md", *extra], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=20,
                              env=env, cwd=root)

    def approve(self, root, text):
        """Present the plan at a gate in a repository that names no harnesses
        yet, and record the approval."""
        Path(root, "p.md").write_text(text, encoding="utf-8")
        r = self.plan_run(root, "--gate", kinds=None)
        self.assertEqual(r.returncode, 0, r.stdout)
        rev = re.search(r"plan revision ([0-9a-f]{12})", r.stdout).group(1)
        tok = re.search(r"Gate token: ([0-9a-f]{8})", r.stdout).group(1)
        Path(root, "p.approval.log").write_text(
            f'Approved by: "approve" (typed at the gate); plan: p.md@{rev}; gate-token: {tok}' + NL,
            encoding="utf-8")

    def test_a_plan_approved_before_the_setting_is_not_asked(self):
        """Naming the harnesses in the middle of a change must not fail the
        plans already approved: that is a failure for a reason that is not the
        plan's, and its fix costs a gate."""
        root = self.project(UNIT_DIR)
        self.approve(root, layered_plan(HEAVY_TEST, HANDLER))
        r = self.plan_run(root)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("they sit where the plan you approved had them", r.stdout)

    def test_a_test_moved_into_a_heavier_project_after_approval_is_asked(self):
        root = self.project(UNIT_DIR)
        light = layered_plan(UNIT_DIR + "/T.cs", HANDLER)
        self.approve(root, light)
        Path(root, "p.md").write_text(with_amendment(
            light.replace(UNIT_DIR + "/T.cs", HEAVY_TEST),
            "- A1. Old: `t` sits in the unit project. New: `t` sits in the integration project."),
            encoding="utf-8")
        r = self.plan_run(root)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("HEAVIER HARNESS, NO REASON", r.stdout)

    def test_a_reason_given_at_approval_cannot_be_dropped_afterwards(self):
        """What was approved was the test there for that reason."""
        root = self.project(UNIT_DIR)
        reasoned = layered_plan(HEAVY_TEST, HANDLER).replace(
            "  - path: `" + HEAVY_TEST + "`.",
            "  - path: `" + HEAVY_TEST + "`." + NL + "  - needs: " + REASON)
        self.approve(root, reasoned)
        Path(root, "p.md").write_text(with_amendment(
            reasoned.replace(NL + "  - needs: " + REASON, ""),
            "- A1. Old: `t` says what it needs from the integration project. New: it says nothing."),
            encoding="utf-8")
        r = self.plan_run(root)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("HEAVIER HARNESS, NO REASON", r.stdout)

    def test_with_no_copy_of_the_approved_revision_nothing_is_asked(self):
        root = self.project(UNIT_DIR)
        self.approve(root, layered_plan(HEAVY_TEST, HANDLER))
        for kept in ("p.gate-shown.md", "p.gate-base.md"):
            if os.path.exists(os.path.join(root, kept)):
                os.remove(os.path.join(root, kept))
        self.assertEqual(self.plan_run(root).returncode, 0)


class SessionDefectTests(unittest.TestCase):
    """Checker failures one real change hit for reasons that were not the plan's.

    Six runs failed or misled: a hold-out bullet read as the hold-out section,
    a BLOCKING label naming no heading the plan has, an appended approval read
    as stale, UNRESOLVED PATHS on a method signature and on directory names in
    amendment prose, and a pin named at a path that did not exist while the
    checker passed it.
    """

    def test_a_holdout_bullet_elsewhere_is_not_the_holdout_section(self):
        """`- Hold-out: declined by human.` in an earlier section matched first,
        and the actionability check reported options and recommended missing
        from a block that had both. The block is the one carrying `decision:`."""
        plan = HOLDOUT_PLAN.replace(
            "- zero capture rejected" + NL,
            "- zero capture rejected" + NL + "- Hold-out: declined by human." + NL)
        r = run(plan)
        self.assertEqual(r.returncode, 0, r.stdout)
        g = run(plan, ["--gate"])
        block = g.stdout[g.stdout.index("---- gate presentation"):]
        self.assertIn("- decision: required", block)
        self.assertIn("- recommended:", block)

    def test_the_holdout_result_is_normalised_in_the_real_block(self):
        """The same locator feeds the revision. Replacing `result:` in the real
        block is post-approval by rule 7 and must not move it."""
        plan = HOLDOUT_PLAN.replace(
            "- zero capture rejected" + NL,
            "- zero capture rejected" + NL + "- Hold-out: declined by human." + NL)
        after = plan.replace("- result: pending", "- result: declined by human")
        self.assertEqual(revision(plan), revision(after))

    def test_a_missing_blocking_section_is_named_by_its_heading(self):
        broken = STILL_ASKING.replace(
            "BLOCKING — I will not guess:" + NL
            + "- auth hold on the released remainder? (recommend: expires with the auth)" + NL,
            "")
        r = run(broken)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("BLOCKING — I will not guess", r.stdout)
        self.assertNotIn("decision summary: BLOCKING", r.stdout)

    def test_a_missing_proceeding_section_is_named_by_its_heading(self):
        broken = FULL_PLAN.replace(
            "Proceeding unless you object:" + NL + "- zero capture rejected" + NL, "")
        r = run(broken)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Proceeding unless you object", r.stdout)
        self.assertNotIn("decision summary: proceeding", r.stdout)

    def test_the_size_line_prints_only_with_the_gate(self):
        long_plan = FULL_PLAN.replace(
            "- x" + NL, "- x " + ("word " * 1600) + NL, 1)
        self.assertNotIn("min to read", run(long_plan).stdout)
        self.assertIn("min to read", run(long_plan, ["--gate"]).stdout)

    def test_a_method_signature_in_prose_is_not_a_path(self):
        plan = FULL_PLAN.replace(
            "Proceeding unless you object:" + NL,
            "Amended at the review packet" + NL
            + "- Renamed with it: the `IOrderRepository.SetStateAsync(..., message, ...)` "
            "parameter." + NL + "Proceeding unless you object:" + NL)
        r = run(plan)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_method_signature_inside_a_slice_is_code_not_a_path(self):
        """Slices name the method that changes as often as the file. Scoping
        to file listings alone does not cover this one; the code-token rule
        does."""
        plan = FULL_PLAN.replace(
            "- a.cs — accept the lower amount; turns green: `t`",
            "- a.cs `IOrderRepository.SetStateAsync(..., message, ...)` — accept "
            "the lower amount; turns green: `t`")
        r = run(plan)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_with_no_decision_field_a_label_beats_an_earlier_bullet(self):
        """A `hold-out: not required` plan has no `decision:` field; an earlier
        bullet opening with `Hold-out` must still not become the section."""
        plan = FULL_PLAN.replace(
            "- zero capture rejected" + NL,
            "- zero capture rejected" + NL + "- Hold-out: see the section below." + NL)
        g = run(plan, ["--gate"])
        self.assertEqual(g.returncode, 0, g.stdout)
        block = g.stdout[g.stdout.index("---- gate presentation"):]
        self.assertIn("Hold-out: not required", block)
        # From 0.66.0 the gate prints the list, and the bullet is one of its
        # calls there; the section the block prints is still the label.
        calls, hold = block.split("Hold-out: not required", 1)
        self.assertIn("- Hold-out: see the section below.", calls)
        self.assertNotIn("see the section below", hold)

    def test_directory_names_in_prose_are_not_file_list_entries(self):
        plan = FULL_PLAN.replace(
            "Proceeding unless you object:" + NL,
            "Amended at verification" + NL
            + "- Two types move from `App/Abstractions/Persistence/` to "
            "`Domain/Orders/`." + NL + "Proceeding unless you object:" + NL)
        r = run(plan)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_file_lists_and_test_paths_are_still_checked(self):
        """The control for the two above: rule 9 still holds where files are
        listed - `Files likely to change`, slices, `Contract changes` and every
        `path:` line - including `(+ tests)` on a name with no directory."""
        for bad in ("payments/api/", "a.cs (+ tests)"):
            r = run(FULL_PLAN.replace("Files likely to change:" + NL + "- a.cs",
                                      "Files likely to change:" + NL + "- `" + bad + "`"))
            self.assertEqual(r.returncode, 1, f"{bad!r}: {r.stdout}")
            self.assertIn("UNRESOLVED PATHS", r.stdout)
        r = run(FULL_PLAN.replace(
            "New-behavior tests — must be observed failing first:" + NL + "- t",
            "New-behavior tests — must be observed failing first:" + NL + "- t"
            + NL + "  - path: `tests/*.cs`."))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("UNRESOLVED PATHS", r.stdout)

    def test_a_file_list_written_as_a_table_is_still_checked(self):
        r = run(FULL_PLAN.replace(
            "Files likely to change:" + NL + "- a.cs",
            "Files likely to change:" + NL + "| File | Change |" + NL
            + "| --- | --- |" + NL + "| `payments/api/` | x |"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("UNRESOLVED PATHS", r.stdout)

    def test_a_colocated_note_path_is_still_checked(self):
        """The Output contract writes a file at that path, so rule 9 holds."""
        r = run(FULL_PLAN.replace(
            "Contract changes: none" + NL,
            "Contract changes: none" + NL + "Colocated notes:" + NL
            + "- `payments/api/` — the rounding rule." + NL))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("UNRESOLVED PATHS", r.stdout)

    # ------------------------------------------------------------ pin paths
    PINNED = FULL_PLAN.replace(
        "Preservation pins — must pass before and after: none",
        "Preservation pins — must pass before and after:" + NL
        + "- `Mark_LeavesOrdersUnchanged` — legacy behavior" + NL
        + "  - path: `tests/Orders.Tests/OrderMarkTests.cs`." + NL
        + "- `Doc_HasNoEmptySummary` — legacy behavior" + NL
        + "  - path: `tests/Orders.Tests/PublicDocTests.cs`.").replace(
        "turns green: `t`", "turns green: `t`, `Mark_LeavesOrdersUnchanged`, "
        "`Doc_HasNoEmptySummary`")

    def _repo(self, files):
        root = Path(tempfile.mkdtemp())
        for rel, body in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        return root

    def test_a_pin_whose_name_lives_in_another_file_fails(self):
        """The real case: the name existed in another class covering another
        document, at a path that did not exist, and the pin run passed."""
        root = self._repo({
            "tests/Orders.Tests/OrderMarkTests.cs": "void Mark_LeavesOrdersUnchanged() {}",
            "tests/Orders.Tests/Internal/InternalDocTests.cs": "void Doc_HasNoEmptySummary() {}",
        })
        r = run(self.PINNED, env={"CLAUDE_PROJECT_DIR": str(root)})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("PIN NOT AT ITS PATH", r.stdout)
        self.assertIn("Doc_HasNoEmptySummary", r.stdout)
        self.assertIn("tests/Orders.Tests/Internal/InternalDocTests.cs", r.stdout)
        self.assertNotIn("Mark_LeavesOrdersUnchanged —", r.stdout)

    def test_a_pin_in_an_existing_file_that_lacks_it_fails_when_found_elsewhere(self):
        root = self._repo({
            "tests/Orders.Tests/OrderMarkTests.cs": "void Mark_LeavesOrdersUnchanged() {}",
            "tests/Orders.Tests/PublicDocTests.cs": "void Other() {}",
            "tests/Orders.Tests/Internal/InternalDocTests.cs": "void Doc_HasNoEmptySummary() {}",
        })
        r = run(self.PINNED, env={"CLAUDE_PROJECT_DIR": str(root)})
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("PIN NOT AT ITS PATH", r.stdout)

    def test_pins_at_their_paths_pass(self):
        root = self._repo({
            "tests/Orders.Tests/OrderMarkTests.cs": "void Mark_LeavesOrdersUnchanged() {}",
            "tests/Orders.Tests/PublicDocTests.cs": "void Doc_HasNoEmptySummary() {}",
        })
        r = run(self.PINNED, env={"CLAUDE_PROJECT_DIR": str(root)})
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("PIN NOT AT ITS PATH", r.stdout)

    def test_a_pin_not_yet_written_is_noted_not_failed(self):
        """7.5 writes pins against the current implementation, so a pin named
        nowhere in the repository is one step 7 will write - said, not failed."""
        root = self._repo({
            "tests/Orders.Tests/OrderMarkTests.cs": "void Mark_LeavesOrdersUnchanged() {}",
        })
        r = run(self.PINNED, env={"CLAUDE_PROJECT_DIR": str(root)})
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("not written yet", r.stdout)
        self.assertIn("Doc_HasNoEmptySummary", r.stdout)

    def test_with_no_repository_root_the_pins_are_said_unchecked(self):
        r = run(self.PINNED)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("pin paths not checked", r.stdout)

    # ------------------------------------------------------------ approval log
    def _approval(self, lines, plan_text=FULL_PLAN):
        d = Path(tempfile.mkdtemp())
        plan = d / "p.md"
        plan.write_text(plan_text, encoding="utf-8")
        rec = d / "p.approval.log"
        rec.write_text(NL.join(lines) + NL, encoding="utf-8")
        return subprocess.run(
            [sys.executable, SCRIPT, str(plan), "--approval", str(rec)],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=15)

    def _line(self, message, rev, token):
        return ('Approved by: "' + message + '" (typed at the gate); plan: p.md@'
                + rev + "; gate-token: " + token)

    def test_an_appended_approval_is_read_from_the_last_record(self):
        """The log was read at its first record, so appending the new approval
        reported STALE and the file had to be overwritten - losing the history
        of five approvals on one change."""
        old_plan = FULL_PLAN.replace("capture", "capturing", 1)
        r = self._approval([
            self._line("approve", revision(old_plan), gate_token_of(old_plan)),
            self._line("approve", revision(FULL_PLAN), gate_token_of(FULL_PLAN))])
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("approval record verified", r.stdout)

    def test_a_stale_last_record_is_stale_whatever_came_before(self):
        old_plan = FULL_PLAN.replace("capture", "capturing", 1)
        r = self._approval([
            self._line("approve", revision(FULL_PLAN), gate_token_of(FULL_PLAN)),
            self._line("approve", revision(old_plan), gate_token_of(old_plan))])
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("APPROVAL STALE", r.stdout)

    def test_earlier_records_are_history_and_never_judged(self):
        """A first record rejected for its bare label stays in the file; the
        current one is what is checked."""
        old_plan = FULL_PLAN.replace("capture", "capturing", 1)
        r = self._approval([
            'Approved by: "approve"; plan: p.md@' + revision(old_plan),
            self._line("approve", revision(FULL_PLAN), gate_token_of(FULL_PLAN))])
        self.assertEqual(r.returncode, 0, r.stdout)

    # ------------------------------------------------------------ --plan-dir
    def _git_repo(self, ignore):
        root = Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q", str(root)], check=True,
                       capture_output=True)
        if ignore:
            (root / ".gitignore").write_text("docs/plans/" + NL, encoding="utf-8")
        return root

    def _plan_dir(self, root):
        env = dict(os.environ)
        env.pop("CLAUDE_PROJECT_DIR", None)
        return subprocess.run([sys.executable, SCRIPT, "--plan-dir"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=15, cwd=str(root), env=env)

    def test_plan_dir_says_when_git_ignores_it(self):
        """Two gates told the human the plan directory was tracked; it was
        ignored. stdout stays the bare path, which 5.4 captures."""
        r = self._plan_dir(self._git_repo(ignore=True))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual("docs/plans", r.stdout.strip())
        self.assertIn("ignored by git", r.stderr)
        self.assertNotIn("not ignored", r.stderr)

    def test_plan_dir_says_when_git_does_not_ignore_it(self):
        r = self._plan_dir(self._git_repo(ignore=False))
        self.assertEqual("docs/plans", r.stdout.strip())
        self.assertIn("not ignored by git", r.stderr)

    def test_plan_dir_carries_step_5_5s_whole_instruction(self):
        """Step 5.5 says only `do what --plan-dir printed`. Its own sentence
        was displaced here, so each answer has to name the step and say
        everything that sentence said: what to commit, the pointer's exact
        form, what replaces it when the directory is ignored, and that a
        PR/MR may not exist yet."""
        tracked = self._plan_dir(self._git_repo(ignore=False)).stderr
        self.assertIn("Step 5.5: once the plan passes this checker, commit the plan file", tracked)
        self.assertIn("`CTDD-Plan: docs/plans/<name>.md`", tracked)
        self.assertIn("in the PR/MR description when there is one", tracked)
        ignored = self._plan_dir(self._git_repo(ignore=True)).stderr
        self.assertIn("Step 5.5: paste the complete plan into the PR/MR description "
                      "when there is one", ignored)
        self.assertIn("instead of a CTDD-Plan pointer", ignored)
        self.assertNotIn("commit the plan file", ignored)


STRUCTURE_LINES = ("Structure:" + NL + "- Types: none new." + NL
                   + "- Ports: none touched." + NL + "- Configuration: none." + NL)
ENTRY = ("- A1, at the phase 2 checkpoint. Old: zero capture is rejected with `400`. "
         "New: zero capture is rejected with `422`.")
ENTRY2 = "- A2, at the phase 3 checkpoint. Old: `a.cs` holds the rule. New: `b.cs` holds the rule."
# FULL_PLAN with one test that carries the sub-bullets a real plan writes.
LANE_PLAN = FULL_PLAN.replace(
    "New-behavior tests — must be observed failing first:" + NL + "- t" + NL,
    "New-behavior tests — must be observed failing first:" + NL
    + "- t — boundary" + NL
    + "  - covers: a `note` of 501 characters is rejected with `400`; 500 pass." + NL
    + "  - path: `tests/a_tests.cs`." + NL
    + "  - red: the stub has no rules." + NL)


def with_amendment(plan, *entries):
    """The plan with an `Amendments` section, where the format puts it: above
    `Business requirement`, or, where the requirement stands in the plan's top
    above the `Risk:` line (the format from 0.64.0), above `Risk level`."""
    anchor = "Business requirement:"
    if plan.index(anchor) < plan.index(NL + "Risk: "):
        anchor = "Risk level:"
    return plan.replace(anchor, "Amendments" + NL + NL.join(entries) + NL + anchor, 1)


class AmendmentGateTests(unittest.TestCase):
    """What a re-presentation shows, and who decides how light it may be.

    One real change presented ten gates. Six of the nine re-presentations
    printed a block byte-identical to the one before, because the amendment
    sat in a section the gate does not show and the format had no place to
    record one; the agent hand-built a diff three times to say so. Four typed
    approvals were lost because the message that carried them also stated the
    change. And two full verification runs followed a two-file move and a
    field rename. These pin the checker's side: one `Amendments` section with
    old and new forms, a delta block against what was last approved, the
    approval that covers a dictated change, and the comparison that decides
    whether the lighter lane applies - names and `covers:` lines, not the
    agent's description of its own edit.
    """

    START = GatePresentationTests.START
    END = GatePresentationTests.END

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.plan = self.dir / "p.md"
        self.log = self.dir / "p.approval.log"

    def run_plan(self, *extra, env=None):
        merged = dict(os.environ)
        merged.pop("CTDD_LAYERS", None)
        merged.pop("CTDD_HARNESSES", None)
        merged.pop("CLAUDE_PROJECT_DIR", None)
        merged.update(env or {})
        return subprocess.run([sys.executable, SCRIPT, "p.md", *extra],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=20, env=merged, cwd=str(self.dir))

    def gate(self, text, *extra):
        self.plan.write_text(text, encoding="utf-8")
        return self.run_plan("--gate", *extra)

    def block(self, r):
        self.assertIn(self.START, r.stdout, r.stdout)
        return r.stdout[r.stdout.index(self.START) + len(self.START):r.stdout.index(self.END)]

    def record(self, r, said='"approve" (typed at the gate)'):
        rev = re.search(r"plan revision ([0-9a-f]{12})", r.stdout).group(1)
        tok = re.search(r"Gate token: ([0-9a-f]{8})", r.stdout).group(1)
        with open(self.log, "a", encoding="utf-8") as fh:
            fh.write(f"Approved by: {said}; plan: p.md@{rev}; gate-token: {tok}" + NL)
        return rev

    def approved(self, text):
        """Present `text` at a gate and record its approval."""
        return self.record(self.gate(text))

    # ---------------------------------------------------------- the section
    def test_an_amendment_entry_needs_both_forms(self):
        r = run(with_amendment(FULL_PLAN, "- A1: the status code becomes `422`."))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("AMENDMENT WITHOUT OLD AND NEW FORM", r.stdout)
        self.assertEqual(run(with_amendment(FULL_PLAN, ENTRY)).returncode, 0)

    def test_an_entry_may_wrap_onto_indented_lines(self):
        wrapped = "- A1, at the checkpoint." + NL + "  Old: rejected with `400`." + NL + "  New: rejected with `422`."
        self.assertEqual(run(with_amendment(FULL_PLAN, wrapped)).returncode, 0)

    # ---------------------------------------------------------- the first gate
    def test_the_first_gate_is_the_full_block(self):
        b = self.block(self.gate(FULL_PLAN))
        self.assertIn("Decision summary, verbatim:", b)
        self.assertIn("capture requires amount == authorized", b)

    def test_a_first_gate_that_already_carries_an_entry_is_still_full(self):
        """Nothing was shown before, so there is nothing to be a delta of."""
        b = self.block(self.gate(with_amendment(FULL_PLAN, ENTRY)))
        self.assertIn("Decision summary, verbatim:", b)

    # ---------------------------------------------------------- the delta
    def test_after_an_approval_the_gate_prints_only_the_delta(self):
        rev = self.approved(FULL_PLAN)
        amended = with_amendment(FULL_PLAN, ENTRY)
        r = self.gate(amended)
        self.assertEqual(r.returncode, 0, r.stdout)
        b = self.block(r)
        self.assertIn(ENTRY, b)
        self.assertIn("unchanged since revision " + rev, b)
        self.assertIn("which you approved", b)
        self.assertNotIn("Decision summary, verbatim:", b)
        self.assertNotIn("capture requires amount == authorized", b)
        self.assertIn("Gate token: " + gate_token_of(amended), b)

    def test_a_changed_gate_visible_section_is_shown_in_full(self):
        self.approved(FULL_PLAN)
        b = self.block(self.gate(with_amendment(
            FULL_PLAN.replace("Assumptions:" + NL + "- y", "Assumptions:" + NL + "- y, and the remainder expires"),
            ENTRY)))
        self.assertIn("- y, and the remainder expires", b)
        changed = [l for l in b.split(NL) if l.startswith("Changed since then")]
        same = [l for l in b.split(NL) if l.startswith("Otherwise unchanged")]
        self.assertEqual(len(changed), 1, b)
        self.assertIn("Assumptions", changed[0])
        self.assertNotIn("Assumptions", same[0])
        self.assertIn("Behavior flow", same[0])

    def test_a_flow_line_changed_alone_leaves_the_tests_unchanged_in_the_delta(self):
        """Pinned as 0.63.0 left it, which did not touch the delta block: the
        delta compares each test's name and its `covers:`, `path:`, `red:` and
        `needs:` lines, and not its `flow:` line, and the gate-visible parts it
        compares do not include the tests. So a test moved to another step is
        shown only by the amendment entry that records it; the block says the
        tests are unchanged and grants the lighter lane. The altitude table is
        printed again when the test moved is a new-behavior test, because the
        delta compares that lane's text to decide it, and not for a pin."""
        rev = self.approved(EXAMPLE)
        moved = flow_of(EXAMPLE, "a capture of one cent,", "3.")
        r = self.gate(moved)
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertIn(f"check-plan: AMENDED WITHOUT AN ENTRY — the plan is not the revision "
                      f"{rev} that was approved, and neither `Amendments` nor `Decisions "
                      f"confirmed in session` records anything since.", r.stdout.split(NL))
        entry = ("- A1, at the gate. Old: `capture_succeeds_when_amount_is_one_cent` names "
                 "step 2. New: it names step 3.")
        head = [f"Plan: p.md (large) — what changed since revision {rev}, which you approved",
                "", "Amendments since then:", entry, "",
                f"Otherwise unchanged since revision {rev}: the decision summary, the `Risk:` "
                "line, Proceeding unless you object, Hold-out, Behavior flow, Known gaps, "
                "Assumptions, Uncovered or ambiguous, Structure.", "",
                "Tests: unchanged since then — the same 4 new-behavior and 4 preservation "
                "test names, with the same `covers:` lines. After approval, verification is "
                "scoped to what this amendment touches, and the whole verification still runs "
                "once before the review packet."]
        altitude = ["Test altitude — test layer | owning layer",
                    "  capture_succeeds_when_amount_is_below_authorized  ? | ?",
                    "  capture_succeeds_when_amount_is_one_cent  ? | ?",
                    "  capture_succeeds_when_amount_is_one_cent_below_authorized  ? | ?",
                    "  capture_fails_when_released_remainder_is_recaptured  ? | ?",
                    "  (layers not configured — set `layers` in .ctdd.json, "
                    "lowest;…;highest, or CTDD_LAYERS, to check placement)"]
        lighter = ("check-plan: the tests are unchanged, so once approved this amendment takes "
                   "the lighter lane: test edits through `ctdd-tests`' craft-edit lane, then "
                   "the build, the plan's invariant suite and the tests the amendment touches. "
                   "Step 8.3 runs in full once before the review packet.")

        def shown(r):
            self.assertEqual(0, r.returncode, r.stdout)
            lines = self.block(r).split(NL)
            lines = lines[1:next(i for i, l in enumerate(lines) if l.startswith("Gate token:"))]
            while lines and not lines[-1].strip():
                lines.pop()
            self.assertIn(lighter, r.stdout.split(NL))
            return lines
        self.assertEqual(head + [""] + altitude, shown(self.gate(with_amendment(moved, entry))))
        pin = flow_of(EXAMPLE, "a capture of zero", "1.")
        self.assertEqual(head, shown(self.gate(with_amendment(pin, entry))))

    def test_an_approved_plan_amended_with_no_entry_fails(self):
        """`An amendment voids the previous approval` - so every change to an
        approved plan is one, and one with no record cannot be shown."""
        self.approved(FULL_PLAN)
        r = self.gate(FULL_PLAN.replace("- y", "- y2"))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("AMENDED WITHOUT AN ENTRY", r.stdout)
        self.assertEqual(self.run_plan().returncode, 1)

    def test_before_any_approval_an_entry_makes_the_next_gate_a_delta(self):
        """The human answers the first block with a change. What they saw is
        the base, and the checker has it, because it printed it."""
        first = self.gate(FULL_PLAN)
        rev = re.search(r"plan revision ([0-9a-f]{12})", first.stdout).group(1)
        b = self.block(self.gate(with_amendment(FULL_PLAN, ENTRY)))
        self.assertIn(ENTRY, b)
        self.assertIn("unchanged since revision " + rev, b)
        self.assertNotIn("which you approved", b)

    def test_before_any_approval_an_edit_with_no_entry_is_a_full_block_again(self):
        """A draft corrected before anyone saw it is not an amendment."""
        self.gate(FULL_PLAN)
        r = self.gate(FULL_PLAN.replace("- y", "- y2"))
        self.assertEqual(r.returncode, 0, r.stdout)
        b = self.block(r)
        self.assertIn("Decision summary, verbatim:", b)
        self.assertIn("- y2", b)

    def test_a_second_run_on_the_same_revision_prints_the_same_delta(self):
        self.approved(FULL_PLAN)
        amended = with_amendment(FULL_PLAN, ENTRY)
        self.assertEqual(self.block(self.gate(amended)), self.block(self.gate(amended)))

    def test_an_unapproved_chain_is_cumulative_since_the_approval(self):
        """A revision shown and not approved is no base: the next gate still
        shows everything not yet approved, so nothing is approved unseen."""
        rev = self.approved(FULL_PLAN)
        self.gate(with_amendment(FULL_PLAN, ENTRY))
        b = self.block(self.gate(with_amendment(FULL_PLAN, ENTRY, ENTRY2)))
        self.assertIn(ENTRY, b)
        self.assertIn(ENTRY2, b)
        self.assertIn("unchanged since revision " + rev, b)

    def test_the_next_delta_starts_from_the_newly_approved_revision(self):
        self.approved(FULL_PLAN)
        rev2 = self.approved(with_amendment(FULL_PLAN, ENTRY))
        b = self.block(self.gate(with_amendment(FULL_PLAN, ENTRY, ENTRY2)))
        self.assertNotIn(ENTRY, b)
        self.assertIn(ENTRY2, b)
        self.assertIn("unchanged since revision " + rev2, b)

    def test_the_base_survives_a_second_unapproved_gate(self):
        """The approved copy is saved the first time it is needed, because the
        `shown` copy it came from is overwritten by the very next block."""
        self.approved(FULL_PLAN)
        rev2 = self.approved(with_amendment(FULL_PLAN, ENTRY))
        third = "- A3, later. Old: `b.cs` holds the rule. New: `c.cs` holds the rule."
        self.gate(with_amendment(FULL_PLAN, ENTRY, ENTRY2))
        b = self.block(self.gate(with_amendment(FULL_PLAN, ENTRY, ENTRY2, third)))
        self.assertIn("unchanged since revision " + rev2, b)
        self.assertIn(ENTRY2, b)
        self.assertIn(third, b)

    def test_before_any_approval_deltas_are_cumulative_since_the_full_block(self):
        """With nothing approved, the last plan printed in full is the base. A
        delta block is never one: what it showed was only a difference."""
        first = self.gate(FULL_PLAN)
        rev = re.search(r"plan revision ([0-9a-f]{12})", first.stdout).group(1)
        self.gate(with_amendment(FULL_PLAN, ENTRY))
        b = self.block(self.gate(with_amendment(FULL_PLAN, ENTRY, ENTRY2)))
        self.assertIn(ENTRY, b)
        self.assertIn(ENTRY2, b)
        self.assertIn("unchanged since revision " + rev, b)

    def test_a_section_removed_since_the_approval_is_named(self):
        self.approved(FULL_PLAN)
        b = self.block(self.gate(with_amendment(
            FULL_PLAN.replace("Known gaps: none — the caller contract is covered" + NL, ""),
            "- A1. Old: the plan listed its known gaps. New: the section is dropped, as the medium tier allows.")))
        self.assertIn("Removed since then: Known gaps.", b)

    def test_with_no_copy_of_the_approved_revision_the_block_is_full(self):
        """A plan approved before this existed has nothing to compare with.
        Showing everything is the safe answer; claiming `unchanged` is not."""
        self.plan.write_text(FULL_PLAN, encoding="utf-8")
        self.log.write_text('Approved by: "approve" (typed at the gate); plan: p.md@' + revision(FULL_PLAN)
                            + "; gate-token: " + gate_token_of(FULL_PLAN) + NL, encoding="utf-8")
        r = self.gate(with_amendment(FULL_PLAN, ENTRY))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("Decision summary, verbatim:", self.block(r))
        self.assertNotIn("unchanged since", self.block(r))

    def test_full_forces_the_whole_block(self):
        self.approved(FULL_PLAN)
        b = self.block(self.gate(with_amendment(FULL_PLAN, ENTRY), "--full"))
        self.assertIn("Decision summary, verbatim:", b)

    def test_an_answered_blocking_question_is_part_of_the_delta(self):
        """Field rule 11 moves the answer under `Decisions confirmed in
        session`; that bullet is what changed, so it is what the gate shows."""
        self.gate(STILL_ASKING)
        answered = STILL_ASKING.replace(
            "BLOCKING — I will not guess:" + NL
            + "- auth hold on the released remainder? (recommend: expires with the auth)" + NL,
            "BLOCKING — I will not guess: none — answered before approval" + NL).replace(
            "Business requirement:",
            "Decisions confirmed in session:" + NL
            + "- The remainder's hold expires with the authorization." + NL + "Business requirement:", 1)
        b = self.block(self.gate(answered))
        self.assertIn("Decisions confirmed since then", b)
        self.assertIn("- The remainder's hold expires with the authorization.", b)
        self.assertNotIn("Decision summary, verbatim:", b)

    # ---------------------------------------------------------- a titled plan
    def test_a_changed_top_of_a_titled_plan_is_shown_without_the_label(self):
        """The title opens the top, so at a re-gate the top needs no label
        either, and the title is printed once, as the top's first line."""
        self.approved(TITLED_PLAN)
        changed = with_amendment(TITLED_PLAN.replace(
            "- A capture above zero and up to the authorized amount is accepted.",
            "- A capture above zero and below the authorized amount is accepted."), ENTRY)
        r = self.gate(changed)
        self.assertEqual(r.returncode, 0, r.stdout)
        b = self.block(r)
        self.assertNotIn("Decision summary, verbatim:", b)
        self.assertEqual(1, b.count(TITLE))
        self.assertIn("- A capture above zero and below the authorized amount is accepted.", b)
        self.assertLess(b.index(TITLE), b.index("- A capture above zero and below"))
        self.assertIn("Changed since then, and shown in full above: the decision summary", b)

    def test_a_titled_plan_whose_top_did_not_change_is_not_shown_again(self):
        """No title line of its own at a re-gate: the top prints only when it
        changed, as it did before titles."""
        self.approved(TITLED_PLAN)
        r = self.gate(with_amendment(TITLED_PLAN, ENTRY))
        self.assertEqual(r.returncode, 0, r.stdout)
        b = self.block(r)
        self.assertIn(ENTRY, b)
        self.assertNotIn(TITLE, b)
        self.assertNotIn("Decision summary, verbatim:", b)

    # ---------------------------------------------------------- the lighter lane
    def lane(self, amended):
        self.approved(LANE_PLAN)
        r = self.gate(amended)
        self.assertEqual(r.returncode, 0, r.stdout)
        return self.block(r), r.stdout[r.stdout.index(self.END):]

    def test_unchanged_tests_make_the_amendment_eligible(self):
        b, after = self.lane(with_amendment(LANE_PLAN, ENTRY))
        self.assertIn("Tests: unchanged since then", b)
        self.assertIn("lighter lane", after)
        # A moved type is the commonest amendment the lane takes, and a move
        # is what breaks a layering rule: the lane's own run names the suite.
        self.assertIn("the build, the plan's invariant suite and the tests the amendment touches",
                      " ".join(after.split()))

    def test_an_added_test_is_not_eligible(self):
        more = LANE_PLAN.replace("  - red: the stub has no rules." + NL,
                                 "  - red: the stub has no rules." + NL + "- t2 — positive" + NL
                                 + "  - covers: 500 characters pass." + NL).replace(
            "turns green: `t`", "turns green: `t`, `t2`")
        b, after = self.lane(with_amendment(more, ENTRY))
        self.assertIn("Tests: changed since then", b)
        self.assertIn("added: t2", b)
        self.assertNotIn("lighter lane", after.replace("no lighter lane", ""))

    def test_a_changed_expected_value_is_not_eligible(self):
        b, _ = self.lane(with_amendment(LANE_PLAN.replace("501", "201").replace("; 500 pass", "; 200 pass"), ENTRY))
        self.assertIn("Tests: changed since then", b)
        self.assertIn("`covers:` changed: t", b)

    def test_a_declared_rename_inside_code_spans_stays_eligible(self):
        """The session's own case: a request field renamed, every test name,
        input and expected value as it was."""
        renamed = with_amendment(LANE_PLAN.replace("a `note` of 501", "a `statusNote` of 501"),
                                 "- A1, at the checkpoint. Old: `note`. New: `statusNote`.")
        b, after = self.lane(renamed)
        self.assertIn("Tests: unchanged since then", b)
        self.assertIn("`note` → `statusNote`", b)
        self.assertIn("lighter lane", after)

    def test_identifiers_the_tests_never_used_are_not_reported_as_renames(self):
        """An entry about a type moving folders quotes identifiers too. The
        first run on a real fixture announced a rename of one type into
        another that no test line had ever mentioned."""
        b, _ = self.lane(with_amendment(
            LANE_PLAN, "- A1. Old: `OrderStateChange` lives in the feature folder. "
                       "New: it lives in the Domain, beside `OrderState`."))
        self.assertIn("Tests: unchanged since then", b)
        self.assertNotIn("apart from the rename", b)

    def test_a_rename_applied_to_some_lines_only_is_not_a_rename(self):
        two = LANE_PLAN.replace(
            "  - red: the stub has no rules." + NL,
            "  - red: the stub has no rules." + NL + "- t2 — positive" + NL
            + "  - covers: a `note` of 500 characters passes." + NL).replace(
            "turns green: `t`", "turns green: `t`, `t2`")
        self.approved(two)
        r = self.gate(with_amendment(two.replace("a `note` of 501", "a `statusNote` of 501"),
                                     "- A1. Old: `note`. New: `statusNote`."))
        # Named truthfully: `t` is the line that changed. Applying the rename
        # anyway would report `t2`, the one line nobody touched.
        self.assertIn("`covers:` changed: t. ", self.block(r))

    def test_a_rename_leaves_the_same_word_in_prose_alone(self):
        """`note` the field is renamed; "the note" in a sentence is the thing
        the sentence is about and stays."""
        prose = LANE_PLAN.replace("a `note` of 501 characters", "the note is trimmed; a `note` of 501 characters")
        self.approved(prose)
        r = self.gate(with_amendment(prose.replace("a `note` of 501", "a `statusNote` of 501"),
                                     "- A1. Old: `note`. New: `statusNote`."))
        self.assertIn("Tests: unchanged since then", self.block(r))

    def test_a_changed_hand_check_value_is_not_eligible(self):
        """The values a human recomputes by hand are expectations too."""
        declined = HOLDOUT_PLAN.replace("- result: pending", "- result: declined by human").replace(
            "- human-verified expected values: n/a",
            "- human-verified expected values: a capture of 33.33 answers `200`.")
        self.approved(declined)
        b = self.block(self.gate(with_amendment(declined.replace("answers `200`.", "answers `202`."), ENTRY)))
        self.assertIn("Tests: changed since then", b)
        self.assertIn("the hold-out's hand-check values changed", b)

    def test_a_hand_check_list_that_comes_or_goes_is_not_a_changed_expectation(self):
        """The human writes the sealed tests after all: the list returns to
        `n/a`. Found by a pressure run whose delta block called that a test
        change. Declining at the gate, which makes the list appear, is the
        same case the other way round."""
        declined = HOLDOUT_PLAN.replace("- result: pending", "- result: declined by human").replace(
            "- human-verified expected values: n/a",
            "- human-verified expected values: a capture of 33.33 answers `200`.")
        self.approved(declined)
        b = self.block(self.gate(with_amendment(HOLDOUT_PLAN, ENTRY)))
        self.assertIn("Tests: unchanged since then", b)
        self.approved(with_amendment(HOLDOUT_PLAN, ENTRY))
        b = self.block(self.gate(with_amendment(declined, ENTRY, ENTRY2)))
        self.assertIn("Tests: unchanged since then", b)

    def test_a_moved_test_file_brings_the_altitude_table_back(self):
        self.approved(LANE_PLAN)
        b = self.block(self.gate(with_amendment(
            LANE_PLAN.replace("`tests/a_tests.cs`", "`tests/unit/a_tests.cs`"), ENTRY)))
        self.assertIn("Test files moved: t.", b)
        self.assertIn("Test altitude", b)
        self.assertIn("Tests: unchanged since then", b)

    def test_an_undeclared_rename_is_a_changed_expectation(self):
        b, _ = self.lane(with_amendment(LANE_PLAN.replace("a `note` of 501", "a `statusNote` of 501"), ENTRY))
        self.assertIn("`covers:` changed: t", b)

    def test_a_value_swap_declared_as_a_rename_is_not_eligible(self):
        """`Packed` to `Shipped` is identifier-shaped and is a different
        expected value. A rename's old name is gone afterwards and its new
        name was not there before; a swapped value fails both."""
        two = LANE_PLAN.replace("is rejected with `400`; 500 pass.", "moves the order to `Packed`.").replace(
            "  - red: the stub has no rules." + NL,
            "  - red: the stub has no rules." + NL + "- t2 — positive" + NL
            + "  - covers: a second move reaches `Shipped`." + NL).replace(
            "turns green: `t`", "turns green: `t`, `t2`")
        self.approved(two)
        r = self.gate(with_amendment(two.replace("moves the order to `Packed`.", "moves the order to `Shipped`."),
                                     "- A1. Old: `Packed`. New: `Shipped`."))
        self.assertIn("`covers:` changed: t", self.block(r))

    def test_a_changed_red_line_alone_stays_eligible_and_is_named(self):
        """An honest stub lets a named test pass; the plan says so. Names,
        inputs and expected values are what they were."""
        b, _ = self.lane(with_amendment(
            LANE_PLAN.replace("  - red: the stub has no rules.",
                              "  - red: none at step 7 — the honest stub already rejects it; constrained by the validator slice."),
            ENTRY))
        self.assertIn("Tests: unchanged since then", b)
        self.assertIn("`red:` changed: t", b)
        self.assertIn("constrained by a later slice: t", b)

    def test_a_changed_needs_line_alone_stays_eligible_and_is_named(self):
        """Why a test sits in a heavier harness states no input and no
        expected value, so it is named at the gate and changes nothing else."""
        b, _ = self.lane(with_amendment(
            LANE_PLAN.replace("  - red: the stub has no rules.",
                              "  - red: the stub has no rules." + NL + "  - needs: " + REASON),
            ENTRY))
        self.assertIn("Tests: unchanged since then", b)
        self.assertIn("`needs:` changed: t", b)

    # ---------------------------------------------------------- the covering approval
    DICTATED = ('- A1, dictated at the checkpoint ("Domain, approve"). Old: the type lives in the '
                "feature folder. New: the type lives in the Domain.")
    COVERS = '"Domain, approve" (typed at the gate; covers the amendment it dictated)'

    def test_an_approval_that_states_the_change_covers_it(self):
        self.approved(FULL_PLAN)
        self.record(self.gate(with_amendment(FULL_PLAN, self.DICTATED)), self.COVERS)
        r = self.run_plan("--approval", "p.approval.log")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("approval record verified", r.stdout)

    def test_a_covering_approval_does_not_reach_an_entry_it_did_not_dictate(self):
        """The agent's own extra edit, recorded honestly as its own entry, is
        not what the human's words approved."""
        self.approved(FULL_PLAN)
        self.record(self.gate(with_amendment(FULL_PLAN, self.DICTATED, ENTRY2)), self.COVERS)
        r = self.run_plan("--approval", "p.approval.log")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("APPROVAL COVERS ONLY WHAT IT DICTATED", r.stdout)
        self.assertIn("A2", r.stdout)

    def test_the_same_plan_approved_after_seeing_the_delta_verifies(self):
        """The control: a plain approval of the delta block needs no quote."""
        self.approved(FULL_PLAN)
        self.record(self.gate(with_amendment(FULL_PLAN, self.DICTATED, ENTRY2)))
        self.assertEqual(self.run_plan("--approval", "p.approval.log").returncode, 0)

    def test_an_answer_and_an_approval_in_one_message_verify(self):
        """The worked example's own case: the BLOCKING answer and `Approved.`
        arrive together, and field rule 11 records the answer as a decision."""
        self.gate(STILL_ASKING)
        answered = STILL_ASKING.replace(
            "BLOCKING — I will not guess:" + NL
            + "- auth hold on the released remainder? (recommend: expires with the auth)" + NL,
            "BLOCKING — I will not guess: none — answered before approval" + NL).replace(
            "Business requirement:",
            "Decisions confirmed in session:" + NL
            + "- The remainder's hold expires with the authorization." + NL + "Business requirement:", 1)
        self.record(self.gate(answered),
                    '"expires with the authorization. Approved." (typed at the gate; covers the amendment it dictated)')
        r = self.run_plan("--approval", "p.approval.log", "--post-approval")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_choice_among_offered_fixes_is_not_a_covering_approval(self):
        """From the first agent run under the rule: the human answered `which
        do you want?` with a choice and a name, and the agent recorded that as
        an approval covering the amendment and began editing code."""
        self.approved(FULL_PLAN)
        chosen = ('- A1, chosen at the checkpoint ("A, statusNote"). Old: the field is `note`. '
                  "New: the field is `statusNote`.")
        self.record(self.gate(with_amendment(FULL_PLAN, chosen)),
                    '"A, statusNote" (typed at the gate; covers the amendment it dictated)')
        r = self.run_plan("--approval", "p.approval.log")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("NOT AN APPROVAL", r.stdout)

    def test_a_covering_approval_needs_an_entry_to_cover(self):
        self.gate(FULL_PLAN)
        self.record(self.gate(FULL_PLAN.replace("- y", "- y2")), self.COVERS)
        r = self.run_plan("--approval", "p.approval.log")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("APPROVAL COVERS ONLY WHAT IT DICTATED", r.stdout)

    # ---------------------------------------------------------- an approved plan is not asking
    def test_an_approval_does_not_verify_while_the_plan_still_asks(self):
        """Field rule 11: an approved plan must not still be asking. The check
        existed behind `--post-approval`, which one reference line named and
        no step ran, so in a real session it never ran at all. Verifying an
        approval is the moment it matters."""
        self.approved(STILL_ASKING)
        r = self.run_plan("--approval", "p.approval.log")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("UNANSWERED BLOCKING AT APPROVAL", r.stdout)
        self.assertNotIn("approval record verified", r.stdout)

    def test_a_stale_record_is_reported_stale_whatever_the_plan_asks(self):
        """A plan amended after approval may carry a new question for the
        human. That is what the next gate is for, and STALE is the finding."""
        self.approved(FULL_PLAN)
        self.plan.write_text(with_amendment(STILL_ASKING, ENTRY), encoding="utf-8")
        r = self.run_plan("--approval", "p.approval.log")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("APPROVAL STALE", r.stdout)
        self.assertNotIn("UNANSWERED BLOCKING", r.stdout)

    # ---------------------------------------------------------- the invariant suite
    def test_a_plan_above_the_small_tier_names_its_invariant_suite(self):
        """One real change returned a feature-folder type from a port in its
        first stub and learned it at the last phase's verification, three
        approved revisions later. The rule had a test the whole time."""
        r = run(FULL_PLAN.replace("- invariants: none — this fixture has no rule suite" + NL, ""))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("NO INVARIANT SUITE", r.stdout)
        named = FULL_PLAN.replace("- invariants: none — this fixture has no rule suite",
                                  "- invariants: `dotnet test --filter Architecture` — expected: passes")
        self.assertEqual(run(named).returncode, 0, run(named).stdout)

    def test_the_invariants_line_has_to_sit_under_verification(self):
        moved = FULL_PLAN.replace("- invariants: none — this fixture has no rule suite" + NL, "").replace(
            "Assumptions:" + NL + "- y", "Assumptions:" + NL + "- y" + NL + "- invariants: none — misplaced")
        r = run(moved)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("NO INVARIANT SUITE", r.stdout)

    def test_an_approved_plan_is_not_failed_for_a_missing_invariants_line(self):
        old = FULL_PLAN.replace("- invariants: none — this fixture has no rule suite" + NL, "")
        self.plan.write_text(old, encoding="utf-8")
        self.assertEqual(self.run_plan().returncode, 1)
        self.log.write_text('Approved by: "go ahead"; plan: p.md@0123456789ab; '
                            "gate-token: n/a (predates gate tokens)" + NL, encoding="utf-8")
        self.assertEqual(self.run_plan().returncode, 0, self.run_plan().stdout)

    def test_the_small_tier_needs_no_invariants_line(self):
        small = FULL_PLAN.replace(STRUCTURE_LINES, "").replace(
            "- invariants: none — this fixture has no rule suite" + NL, "").replace(
            "New-behavior tests — must be observed failing first:" + NL + "- t",
            "New-behavior tests: none — pure refactor").replace(
            "Preservation pins — must pass before and after: none",
            "Preservation pins — must pass before and after:" + NL + "- p")
        self.assertEqual(run(small).returncode, 0, run(small).stdout)

    # ---------------------------------------------------------- dirty before the first gate
    def _git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "core.autocrlf=false", *args],
                       cwd=str(self.dir), check=True, capture_output=True)

    def _dirty_repo(self):
        (self.dir / "src").mkdir()
        (self.dir / "src" / "kept.cs").write_text("a" + NL, encoding="utf-8")
        (self.dir / "src" / "theirs.json").write_text("{}" + NL, encoding="utf-8")
        self._git("init", "-q")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "base")
        (self.dir / "src" / "theirs.json").write_text('{"edited": true}' + NL, encoding="utf-8")

    def test_the_first_gate_records_what_was_already_dirty(self):
        """Until a plan is approved the only file the workflow writes is the
        plan, so whatever else is dirty when the first gate prints is not this
        change's. Recorded then, by the checker: a `Baseline:` line passed by
        hand at step 8 is one the agent can re-derive after the change exists,
        and one real session printed exactly that line, the change's own
        forty files in it."""
        self._dirty_repo()
        self.gate(FULL_PLAN)
        self.assertTrue((self.dir / "p.gate-dirty.txt").exists(), "the first gate wrote no dirty list")
        listed = (self.dir / "p.gate-dirty.txt").read_text(encoding="utf-8").split(NL)
        self.assertIn("src/theirs.json", listed)
        self.assertNotIn("src/kept.cs", listed)
        # The plan and its own files beside it are not the requester's.
        self.assertEqual([l for l in listed if l.startswith("p.")], [])

    def test_the_dirty_list_is_not_rewritten_once_a_plan_is_approved(self):
        self._dirty_repo()
        self.approved(FULL_PLAN)
        (self.dir / "src" / "kept.cs").write_text("the change's own edit" + NL, encoding="utf-8")
        self.gate(with_amendment(FULL_PLAN, ENTRY))
        self.gate(with_amendment(FULL_PLAN, ENTRY), "--full")
        listed = (self.dir / "p.gate-dirty.txt").read_text(encoding="utf-8").split(NL)
        self.assertNotIn("src/kept.cs", listed)
        self.assertIn("src/theirs.json", listed)

    def test_outside_a_repository_the_gate_still_prints(self):
        r = self.gate(FULL_PLAN)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertFalse((self.dir / "p.gate-dirty.txt").exists())

    # ---------------------------------------------------------- hold-out values
    def test_the_gate_prints_the_holdout_result_and_values_after_a_decline(self):
        """The block read the approved region, which blanks both fields so the
        revision survives their replacement - and so printed them blank at ten
        consecutive gates of one change, the values the human was asked to
        check included."""
        declined = HOLDOUT_PLAN.replace("- result: pending", "- result: declined by human — a waiver, not a pass").replace(
            "- human-verified expected values: n/a",
            "- human-verified expected values: a capture of 33.33 answers `200`.")
        r = run(declined, ["--gate"])
        self.assertEqual(r.returncode, 0, r.stdout)
        b = r.stdout[r.stdout.index(self.START):]
        self.assertIn("- result: declined by human — a waiver, not a pass", b)
        self.assertIn("a capture of 33.33 answers `200`.", b)
        self.assertEqual(revision(declined), revision(HOLDOUT_PLAN))

    # ---------------------------------------------------------- structure
    def test_structure_is_required_above_the_small_tier(self):
        r = run(FULL_PLAN.replace(STRUCTURE_LINES, ""))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("MISSING sections", r.stdout)
        self.assertIn("structure", r.stdout.lower())

    def test_structure_names_types_ports_and_configuration(self):
        r = run(FULL_PLAN.replace("- Ports: none touched." + NL, ""))
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("STRUCTURE INCOMPLETE", r.stdout)
        self.assertIn("Ports", r.stdout)

    def test_a_plan_approved_before_structure_existed_is_not_failed(self):
        """Requiring it of a plan that already passed its first gate forces an
        amendment and a re-approval for nothing the gate would have shown."""
        old = FULL_PLAN.replace(STRUCTURE_LINES, "")
        self.plan.write_text(old, encoding="utf-8")
        self.assertEqual(self.run_plan().returncode, 1)
        self.log.write_text('Approved by: "go ahead"; plan: p.md@0123456789ab; '
                            "gate-token: n/a (predates gate tokens)" + NL, encoding="utf-8")
        r = self.run_plan()
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_the_small_tier_needs_no_structure(self):
        small = FULL_PLAN.replace(STRUCTURE_LINES, "").replace(
            "New-behavior tests — must be observed failing first:" + NL + "- t",
            "New-behavior tests: none — pure refactor").replace(
            "Preservation pins — must pass before and after: none",
            "Preservation pins — must pass before and after:" + NL + "- p")
        self.assertEqual(run(small).returncode, 0, run(small).stdout)

    def test_the_gate_prints_structure_and_the_tests_by_file(self):
        b = self.block(self.gate(LANE_PLAN))
        self.assertIn("- Ports: none touched.", b)
        self.assertIn("Tests by file:", b)
        self.assertIn("1 new — tests/a_tests.cs", b)
        self.assertLess(b.index("Uncovered"), b.index("- Ports: none touched."))

    def test_the_gate_names_tests_the_plan_declares_without_red(self):
        b = self.block(self.gate(LANE_PLAN.replace(
            "  - red: the stub has no rules.",
            "  - red: none at step 7 — the honest stub already rejects it; constrained by the validator slice.")))
        self.assertIn("constrained by a later slice: t", b)


# A plan with both evidence lanes and a red pause, and the runner lines that
# verify each lane for it.
NEXT_PLAN = LANE_PLAN.replace("red pause: skip", "red pause: pause") \
    .replace("- t — boundary", "- rejects_note_over_500 — boundary") \
    .replace("turns green: `t`", "turns green: `rejects_note_over_500`") \
    .replace("Preservation pins — must pass before and after: none" + NL,
             "Preservation pins — must pass before and after:" + NL
             + "- currently_accepts_note_of_500 — the limit as it is today" + NL
             + "  - path: `tests/a_tests.cs`." + NL)
PIN_GREEN = "  Passed Shop.Tests.a_tests.currently_accepts_note_of_500 [1 ms]" + NL
PIN_RED = "  Failed Shop.Tests.a_tests.currently_accepts_note_of_500 [1 ms]" + NL
NEW_RED = "  Failed Shop.Tests.a_tests.rejects_note_over_500 [3 ms]" + NL
NEW_GREEN = "  Passed Shop.Tests.a_tests.rejects_note_over_500 [3 ms]" + NL
INTENDED = (NL + "## Intended change" + NL + NL + "| File | Intended change |" + NL
            + "| --- | --- |" + NL + "| `a.cs` | Accepts the lower amount. |" + NL)
# The human's release of the 7.12 pause, as `execution.md` has the agent record it.
RELEASE = 'Pause released by: "looks right, implement it"'
# The same plan with a required hold-out, its result still pending: the block
# is the one `HOLDOUT_PLAN` carries, so the two cannot drift apart.
NEXT_HOLDOUT = NEXT_PLAN.replace(
    "hold-out: not required", "hold-out: required: 1 sealed test").replace(
    "Hold-out: not required " + chr(8212) + " read path",
    HOLDOUT_PLAN[HOLDOUT_PLAN.index("Hold-out" + NL + "- decision: required"):
                 HOLDOUT_PLAN.index(NL + "Files likely to change")])


class NextStepTests(unittest.TestCase):
    """`--next` says where a change stands, from the files beside its plan.

    One real session lost the whole skill text at a compaction: the harness
    re-attached another skill and not this one. It went on from what the
    summary remembered, so the red pause came out without its content, no
    verification was saved and step 9 never ran. Every step that matters
    leaves a file beside the plan, and `--next` reads them: one `Evidence:`
    line, and one `Next:` line naming the first step whose evidence is
    missing. Each test below leaves on disk what a change has at one point
    and reads the two lines back.
    """

    STEPS = ("approval", "pins", "red", "prered", "intended", "release", "verify",
             "pins-after", "packet")

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.plan = self.dir / "p.md"

    def run_plan(self, *args):
        env = dict(os.environ)
        for var in ("CTDD_LAYERS", "CTDD_HARNESSES", "CLAUDE_PROJECT_DIR"):
            env.pop(var, None)
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=60,
                              env=env, cwd=str(self.dir))

    def put(self, name, text):
        (self.dir / name).write_text(text, encoding="utf-8", newline=NL)

    def approve(self):
        r = self.run_plan("p.md", "--gate")
        self.assertEqual(r.returncode, 0, r.stdout)
        rev = re.search(r"plan revision ([0-9a-f]{12})", r.stdout).group(1)
        tok = re.search(r"Gate token: ([0-9a-f]{8})", r.stdout).group(1)
        self.put("p.approval.log", f'Approved by: "approve" (typed at the gate); '
                                   f'plan: p.md@{rev}; gate-token: {tok}' + NL)
        return rev

    def reach(self, upto, plan=NEXT_PLAN):
        """Leave on disk what a change has once every step up to and including
        `upto` is done. Returns the approved revision, when there is one."""
        self.put("p.md", plan)
        done = self.STEPS[:self.STEPS.index(upto) + 1] if upto else ()
        rev = self.approve() if "approval" in done else None
        if "pins" in done:
            self.put("p.pinstate.log", PIN_GREEN)
        if "red" in done:
            self.put("p.redstate.log", NEW_RED)
        if "prered" in done:
            self.put("p.prered.diff", "diff --git a/tests/a_tests.cs b/tests/a_tests.cs" + NL)
        if "intended" in done:
            self.put("p.md", plan + INTENDED)
        if "release" in done:
            with open(self.dir / "p.approval.log", "a", encoding="utf-8", newline=NL) as fh:
                fh.write(RELEASE + NL)
        if "verify" in done:
            self.put("p.verify.log", "build: ok" + NL + NEW_GREEN + PIN_GREEN)
        if "pins-after" in done:
            self.put("p.pinstate-after.log", PIN_GREEN)
        if "packet" in done:
            self.put("p.packet.md", "Business requirement: allow the lower amount" + NL)
        return rev

    def next(self):
        """(run, the Evidence line, the Next line)"""
        r = self.run_plan("p.md", "--next")
        lines = [l for l in r.stdout.split(NL) if l.strip()]
        self.assertEqual(2, len(lines), r.stdout + r.stderr)
        self.assertTrue(lines[0].startswith("Evidence: "), r.stdout)
        self.assertTrue(lines[1].startswith("Next: "), r.stdout)
        return r, lines[0], lines[1]

    # ------------------------------------------------------- one row per step
    def test_a_plan_that_fails_its_checks_is_fixed_first(self):
        self.reach(None, NEXT_PLAN.replace(
            "BLOCKING — I will not guess: none — answered before approval" + NL, ""))
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 1)
        self.assertIn("plan ✗", evidence)
        self.assertTrue(nxt.startswith("Next: 5.4: fix the plan and re-run check-plan"), nxt)
        # The refusal's own heading, not the note check-plan printed before it.
        self.assertIn("It says: MISSING sections for a medium plan", nxt)

    def test_a_plan_with_no_approval_goes_to_the_gate(self):
        self.reach(None)
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("plan ✓ · approval ✗ · pins before ✗", evidence)
        self.assertTrue(nxt.startswith("Next: 6: the gate. Print the gate presentation"), nxt)

    def test_a_plan_amended_since_its_approval_goes_back_to_the_gate(self):
        old = self.reach("red")
        self.put("p.md", with_amendment(
            NEXT_PLAN.replace("500 pass", "500 and fewer pass"),
            "- A1. Old: 500 pass. New: 500 and fewer pass."))
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"approval ✗ (approves {old}, the plan is now ", evidence)
        self.assertTrue(nxt.startswith(f"Next: 6: the gate. Revision {old} was approved"), nxt)
        self.assertIn("record what changed under `Amendments` first", nxt)

    def test_an_amendment_with_no_entry_is_the_plans_failure_first(self):
        self.reach("red")
        self.put("p.md", NEXT_PLAN.replace("500 pass", "500 and fewer pass"))
        r, _evidence, nxt = self.next()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertTrue(nxt.startswith("Next: 5.4:"), nxt)
        self.assertIn("It says: AMENDED WITHOUT AN ENTRY", nxt)

    def test_an_approval_record_the_checker_refuses_is_not_an_approval(self):
        rev = self.reach("red")
        self.put("p.approval.log",
                 f'Approved by: "approve" (typed at the gate); plan: p.md@{rev}' + NL)
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("approval ✗ (", evidence)
        self.assertTrue(nxt.startswith("Next: 6: the gate. The approval record is not "
                                       "accepted: the approval record carries no gate token"),
                        nxt)

    def test_while_the_plan_fails_its_approval_is_not_judged(self):
        """The checker refuses the plan before it reads the record, so judging
        the record then would report the plan's failure a second time, as the
        approval's."""
        broken = NEXT_PLAN.replace(
            "BLOCKING — I will not guess: none — answered before approval" + NL, "")
        self.put("p.md", broken)
        spec = importlib.util.spec_from_file_location("check_plan_for_next_tests", SCRIPT)
        checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checker)
        rev = checker.plan_revision(checker.strip_fences(broken))
        self.put("p.approval.log", f'Approved by: "approve" (typed at the gate); plan: '
                                   f'p.md@{rev}; gate-token: {checker.gate_token(rev)}' + NL)
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("plan ✗ · approval ✗ (not checked while the plan fails) · ", evidence)
        self.assertTrue(nxt.startswith("Next: 5.4:"), nxt)

    def test_approved_with_no_pin_run_writes_and_runs_the_pins(self):
        rev = self.reach("approval")
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn(f"approval ✓ {rev} · pins before ✗", evidence)
        self.assertTrue(nxt.startswith("Next: 7.5–7.7: write the preservation pins"), nxt)
        self.assertIn("p.pinstate.log", nxt)

    def test_a_pin_run_that_is_not_pin_pass_stops_there(self):
        self.reach("approval")
        self.put("p.pinstate.log", PIN_RED)
        _r, evidence, nxt = self.next()
        self.assertIn("pins before ✗", evidence)
        self.assertTrue(nxt.startswith("Next: 7.6–7.7: p.pinstate.log does not verify "
                                       "as pin pass"), nxt)

    def test_pins_passing_with_no_red_run_writes_and_runs_the_new_tests(self):
        self.reach("pins")
        _r, evidence, nxt = self.next()
        self.assertIn("pins before ✓ · red state ✗", evidence)
        self.assertTrue(nxt.startswith("Next: 7.9–7.11: write the new-behavior tests"), nxt)
        self.assertIn("p.redstate.log", nxt)

    def test_a_red_run_that_is_not_intended_red_stops_there(self):
        self.reach("pins")
        self.put("p.redstate.log", NEW_GREEN)
        _r, evidence, nxt = self.next()
        self.assertIn("red state ✗", evidence)
        self.assertTrue(nxt.startswith("Next: 7.10–7.11: p.redstate.log does not verify "
                                       "as intended red"), nxt)

    def test_red_state_verified_stops_at_the_pause(self):
        rev = self.reach("red")
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(
            f"Evidence: plan ✓ · approval ✓ {rev} · pins before ✓ · red state ✓ · "
            f"pre-red diff ✗ · Intended change ✗ · release recorded ✗ · verification ✗ · "
            f"pins after ✗ · packet ✗",
            evidence)
        self.assertEqual(
            "Next: 7.12: print the pause and stop for the release; read "
            "`references/execution.md` first. Still missing: the pre-implementation diff "
            "(p.prered.diff) and `## Intended change` in the plan.", nxt)

    def test_the_pause_is_owed_until_both_of_its_records_exist(self):
        self.reach("prered")
        _r, evidence, nxt = self.next()
        self.assertIn("pre-red diff ✓ · Intended change ✗", evidence)
        self.assertTrue(nxt.endswith("Still missing: `## Intended change` in the plan."), nxt)
        self.reach("red")
        self.put("p.md", NEXT_PLAN + INTENDED)
        os.remove(self.dir / "p.prered.diff") if (self.dir / "p.prered.diff").exists() else None
        _r, evidence, nxt = self.next()
        self.assertIn("pre-red diff ✗ · Intended change ✓", evidence)
        self.assertTrue(nxt.endswith("Still missing: the pre-implementation diff "
                                     "(p.prered.diff)."), nxt)

    def test_appending_the_intended_change_leaves_the_approval_standing(self):
        rev = self.reach("intended")
        _r, evidence, _nxt = self.next()
        self.assertIn(f"approval ✓ {rev}", evidence)

    def test_a_pause_with_no_release_recorded_waits_for_the_human(self):
        """Before releases were recorded nothing on disk told a pause still
        waiting from one the human had released, so a session that lost its
        context could only guess, and the guess that costs nothing is to
        implement."""
        self.reach("intended")
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("Intended change ✓ · release recorded ✗ · verification ✗", evidence)
        self.assertEqual(
            "Next: 7.12: the pause's records exist and no release is recorded. If the "
            "pause was not printed in this session, print it; then stop for the human's "
            "release, and record it as `Pause released by: \"<their message>\"` in "
            "p.approval.log.", nxt)

    def test_a_recorded_release_sends_it_to_implementation(self):
        self.reach("release")
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("release recorded ✓ · verification ✗", evidence)
        self.assertEqual("Next: 8: implement what the human released, then 8.3: run the "
                         "verification and save it to p.verify.log.", nxt)

    def test_a_phased_plan_is_sent_to_the_last_phase_released(self):
        """The pause's release starts phase 1; `Phase N` is the last phase the
        human released. One release may cover several phases, so the line says
        `through`: the agent implements up to that phase and stops after it,
        not after each one on the way."""
        phased = NEXT_PLAN.replace("red pause: pause", "red pause: phased")
        self.reach("release", phased)
        _r, _evidence, nxt = self.next()
        self.assertEqual(
            "Next: 8: implement through phase 1, the last one released, and stop at its "
            "checkpoint (8.7) unless it is already waiting there; when no phase remains, "
            "8.3: run the verification and save it to p.verify.log.", nxt)
        with open(self.dir / "p.approval.log", "a", encoding="utf-8", newline=NL) as fh:
            fh.write('Phase 3 released by: "go on"' + NL + 'Phase 2 released by: "next"' + NL)
        _r, _evidence, nxt = self.next()
        self.assertTrue(nxt.startswith("Next: 8: implement through phase 3, the last one "
                                       "released"), nxt)

    def test_release_lines_leave_the_approval_standing(self):
        """They are appended after the approval record, and `--approval` reads
        that record to the end of the log."""
        rev = self.reach("release", NEXT_PLAN.replace("red pause: pause", "red pause: phased"))
        with open(self.dir / "p.approval.log", "a", encoding="utf-8", newline=NL) as fh:
            fh.write('Phase 2 released by: "next phase"' + NL)
        verified = self.run_plan("p.md", "--approval", "p.approval.log")
        self.assertEqual(verified.returncode, 0, verified.stdout)
        self.assertIn(f"approval record verified for revision {rev}", verified.stdout)
        r, evidence, _nxt = self.next()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn(f"approval ✓ {rev}", evidence)

    def test_the_release_lines_execution_md_teaches_are_the_ones_next_reads(self):
        """One wording for the agent to write and one for the script to read: a
        drift between the two would leave every pause waiting forever."""
        execution = (Path(SCRIPT).resolve().parents[1] / "skills" / "ctdd-change"
                     / "references" / "execution.md").read_text(encoding="utf-8")
        pause = re.search(r"`(Pause released by: [^`]+)`", execution)
        phase = re.search(r"`(Phase <N> released by: [^`]+)`", execution)
        self.assertIsNotNone(pause, "execution.md no longer teaches the pause's release line")
        self.assertIsNotNone(phase, "execution.md no longer teaches a phase's release line")
        self.reach("intended", NEXT_PLAN.replace("red pause: pause", "red pause: phased"))
        with open(self.dir / "p.approval.log", "a", encoding="utf-8", newline=NL) as fh:
            fh.write(pause.group(1).replace("<their message>", "yes, implement") + NL)
            fh.write(phase.group(1).replace("<N>", "2").replace("<their message>", "go") + NL)
        _r, evidence, nxt = self.next()
        self.assertIn("release recorded ✓", evidence)
        self.assertTrue(nxt.startswith("Next: 8: implement through phase 2,"), nxt)

    def test_the_packet_path_execution_md_teaches_is_the_one_next_reads(self):
        execution = (Path(SCRIPT).resolve().parents[1] / "skills" / "ctdd-change"
                     / "references" / "execution.md").read_text(encoding="utf-8")
        saved = re.search(r"save it to `<plan-dir>/<name>(\.[a-z.]+)`", execution)
        self.assertIsNotNone(saved, "execution.md no longer says where the packet is saved")
        self.reach("pins-after")
        self.put("p" + saved.group(1), "Business requirement: allow the lower amount" + NL)
        _r, _evidence, nxt = self.next()
        self.assertEqual("Next: done: every step left its evidence, the packet included.", nxt)

    def test_a_plan_with_pins_only_reaches_step_eight(self):
        """A behaviour-preserving change names pins and no new test. Step 8's
        door is now `--next`, so the script is where a pin-only plan has to get
        through: an `Enter:` that read only intended red once left it no route
        into implementation."""
        pins_only = NEXT_PLAN.replace("red pause: pause", "red pause: skip").replace(
            "New-behavior tests — must be observed failing first:" + NL
            + "- rejects_note_over_500 — boundary" + NL
            + "  - covers: a `note` of 501 characters is rejected with `400`; 500 pass." + NL
            + "  - path: `tests/a_tests.cs`." + NL
            + "  - red: the stub has no rules." + NL,
            "New-behavior tests — must be observed failing first: none — behaviour preserved"
            + NL).replace("turns green: `rejects_note_over_500`",
                          "turns green: `currently_accepts_note_of_500`")
        self.reach("pins", pins_only)
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("red state n/a", evidence)
        self.assertEqual("Next: 8: implement what the plan approves, then 8.3: run the "
                         "verification and save it to p.verify.log.", nxt)

    def test_a_plan_naming_no_test_cannot_reach_step_eight(self):
        """Step 8 needs at least one named test, and that rule now lives in the
        checker that `--next` runs first."""
        none = NEXT_PLAN.replace(
            "Preservation pins — must pass before and after:" + NL
            + "- currently_accepts_note_of_500 — the limit as it is today" + NL
            + "  - path: `tests/a_tests.cs`." + NL,
            "Preservation pins — must pass before and after: none" + NL).replace(
            "New-behavior tests — must be observed failing first:" + NL
            + "- rejects_note_over_500 — boundary" + NL
            + "  - covers: a `note` of 501 characters is rejected with `400`; 500 pass." + NL
            + "  - path: `tests/a_tests.cs`." + NL
            + "  - red: the stub has no rules." + NL,
            "New-behavior tests — must be observed failing first: none — nothing new" + NL)
        self.reach(None, none)
        r, _evidence, nxt = self.next()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertTrue(nxt.startswith("Next: 5.4:"), nxt)
        self.assertIn("NO EVIDENCE LANE", nxt)

    def test_a_plan_that_skips_the_pause_is_not_asked_for_its_records(self):
        self.reach("red", NEXT_PLAN.replace("red pause: pause", "red pause: skip"))
        _r, evidence, nxt = self.next()
        self.assertIn("pre-red diff n/a · Intended change n/a · release recorded n/a · "
                      "verification ✗", evidence)
        self.assertEqual("Next: 8: implement what the plan approves, then 8.3: run the "
                         "verification and save it to p.verify.log.", nxt)

    def test_an_empty_verification_log_is_not_a_verification(self):
        """A redirect creates the file even when the command behind it never
        ran, and an empty log saved nothing."""
        self.reach("verify")
        self.put("p.verify.log", "")
        _r, evidence, nxt = self.next()
        self.assertIn("verification ✗", evidence)
        self.assertTrue(nxt.startswith("Next: 8: implement what the human released"), nxt)

    def test_the_tick_for_verification_says_that_nobody_read_the_log(self):
        """The other ticks come from a check of the log. This one says only
        that the file is there: a build that failed ticked, and so did a run
        older than the code beside it."""
        self.reach("pins-after")
        self.put("p.verify.log", "Build FAILED." + NL)
        _r, evidence, _nxt = self.next()
        self.assertIn(" · verification ✓ (saved, not read) · pins after ✓ · packet ✗", evidence)
        self.reach("release")
        os.remove(self.dir / "p.verify.log")
        self.assertIn(" · verification ✗ · ", self.next()[1])

    def test_verification_saved_with_no_pin_rerun_reruns_the_pins(self):
        self.reach("verify")
        _r, evidence, nxt = self.next()
        self.assertIn("verification ✓ (saved, not read) · pins after ✗", evidence)
        self.assertEqual("Next: 8.3: re-run the preservation pins and save the run to "
                         "p.pinstate-after.log.", nxt)

    def test_a_pin_that_fails_after_the_change_is_a_broken_pin(self):
        self.reach("verify")
        self.put("p.pinstate-after.log", PIN_RED)
        _r, _evidence, nxt = self.next()
        self.assertTrue(nxt.startswith("Next: 8.3: p.pinstate-after.log does not verify "
                                       "as pin pass. A pin that passed before the change"),
                        nxt)

    def test_everything_but_the_packet_is_step_nine(self):
        """This plan requires no hold-out, so step 9 has no stop before the
        hand-over, and the line says so instead of sending the agent to 9.1."""
        self.reach("pins-after")
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("pins after ✓ · packet ✗", evidence)
        self.assertEqual(
            "Next: 9: the review packet (9.3, read `references/execution.md`), saved as "
            "p.packet.md, and the 9.4 handover. 9.1 owes no stop: the plan requires no "
            "hold-out, or its result is already recorded.", nxt)

    def test_step_nine_stops_for_a_holdout_that_still_waits(self):
        self.reach("pins-after", NEXT_HOLDOUT)
        _r, _evidence, nxt = self.next()
        self.assertEqual(
            "Next: 9: stop at 9.1 for the hold-out result; then the review packet (9.3, "
            "read `references/execution.md`), saved as p.packet.md, and the 9.4 handover.",
            nxt)

    def test_step_nine_asks_nothing_after_a_decline(self):
        """Until 0.61.0 a hold-out declined at the gate stopped here for a hand
        check of the expected values. The owner removed that stop: a decline is
        recorded as the waiver it is, and nothing is asked in its place."""
        self.reach("pins-after", NEXT_HOLDOUT.replace("- result: pending",
                                                     "- result: declined by human"))
        _r, _evidence, nxt = self.next()
        self.assertTrue(nxt.startswith("Next: 9: the review packet (9.3"), nxt)
        self.assertIn("9.1 owes no stop", nxt)
        self.assertNotIn("hand check", nxt)

    # ------------------------------------------------- where the change waits
    def stop(self):
        """The stop `next_step` reports. `--next` prints two lines and the stop
        hook reads this key, so it is read the way the hook reads it: the
        script loaded as a module, from the plan's own folder."""
        code = ("import importlib.util, sys; "
                "spec = importlib.util.spec_from_file_location('check_plan_stop', sys.argv[1]); "
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
                "found = mod.next_step(sys.argv[2]); "
                "assert found['stop'] in mod.STOPS, found['stop']; print(found['stop'])")
        env = dict(os.environ)
        for var in ("CTDD_LAYERS", "CTDD_HARNESSES", "CLAUDE_PROJECT_DIR"):
            env.pop(var, None)
        r = subprocess.run([sys.executable, "-c", code, SCRIPT, "p.md"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60,
                           env=env, cwd=str(self.dir))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout.strip()

    def at(self, upto, plan=NEXT_PLAN):
        """The stop at one point of a change, in a folder that holds nothing
        from another point."""
        for old in self.dir.iterdir():
            old.unlink()
        self.reach(upto, plan)
        return self.stop()

    def test_before_an_approval_stands_the_change_waits_at_the_gate(self):
        self.assertEqual("gate", self.at(None))
        self.assertEqual("gate", self.at(None, NEXT_PLAN.replace(
            "BLOCKING — I will not guess: none — answered before approval" + NL, "")))
        self.at("red")
        self.put("p.md", with_amendment(
            NEXT_PLAN.replace("500 pass", "500 and fewer pass"),
            "- A1. Old: 500 pass. New: 500 and fewer pass."))
        self.assertEqual("gate", self.stop())

    def test_writing_the_tests_is_the_agents_own_step(self):
        """Between the approval and the red pause nothing is owed to the human:
        the pins and the failing tests are the agent's to write and run."""
        self.assertEqual("none", self.at("approval"))
        self.assertEqual("none", self.at("pins"))

    def test_the_red_pause_waits_until_its_release_is_recorded(self):
        self.assertEqual("pause", self.at("red"))
        self.assertEqual("pause", self.at("prered"))
        self.assertEqual("pause", self.at("intended"))
        self.assertEqual("none", self.at("release"))

    def test_a_plan_that_skips_the_pause_never_waits_at_it(self):
        self.assertEqual("none", self.at(
            "red", NEXT_PLAN.replace("red pause: pause", "red pause: skip")))

    def test_a_phased_plan_waits_at_its_phases_until_verification_is_saved(self):
        """The files cannot tell a finished phase from the middle of one, so the
        whole stretch reads as waiting and the stop hook stays silent in it,
        a release of every phase included."""
        phased = NEXT_PLAN.replace("red pause: pause", "red pause: phased")
        self.assertEqual("phase", self.at("release", phased))
        with open(self.dir / "p.approval.log", "a", encoding="utf-8", newline=NL) as fh:
            fh.write('Phase 3 released by: "all of them"' + NL)
        self.assertEqual("phase", self.stop())
        self.assertEqual("none", self.at("verify", phased))

    def test_step_nine_without_a_holdout_is_the_agents_own(self):
        self.assertEqual("none", self.at("pins-after"))

    def test_step_nine_waits_only_for_a_holdout_that_has_no_answer(self):
        for result, stop in (("pending", "hold-out"),
                             ("failed — the sealed test for 33.33 fails", "hold-out"),
                             ("passed", "none"),
                             ("declined by human", "none"),
                             ("NOT RUN — the sealed runner is not installed here", "none")):
            plan = NEXT_HOLDOUT.replace("- result: pending", "- result: " + result)
            self.assertEqual(stop, self.at("pins-after", plan), result)
        # A required hold-out whose block records no result at all still waits:
        # nothing written is not an answer.
        unrecorded = NEXT_HOLDOUT.replace("- result: pending" + NL, "")
        self.assertNotIn("- result:", unrecorded)
        self.assertEqual("hold-out", self.at("pins-after", unrecorded))

    def test_a_required_holdout_does_not_wait_before_step_nine(self):
        """It is asked for at 9.1 and nowhere earlier, so a pending result does
        not hold up the steps before it."""
        self.assertEqual("none", self.at("pins", NEXT_HOLDOUT))
        self.assertEqual("none", self.at("verify", NEXT_HOLDOUT))

    def test_a_saved_packet_is_the_handover(self):
        self.assertEqual("done", self.at("packet"))

    def test_a_log_that_does_not_verify_is_a_finding_and_never_the_agents_own_step(self):
        """0.61.0 read these as `none`, beside a `Next:` line that tells the
        agent to stop: a pin failing against the unchanged code, a new test
        passing before any code was written, and a pin the change broke. The
        stop hook reads `stop`, so it would have sent an agent on past each.
        An independent review found it the day it shipped. The key and the
        line now say the same thing."""
        self.at("pins")
        self.put("p.pinstate.log", PIN_RED)
        self.assertEqual("finding", self.stop())
        self.assertIn("does not verify as pin pass", self.next()[2])

        self.at("red")
        self.put("p.redstate.log", NEW_GREEN)
        self.assertEqual("finding", self.stop())
        self.assertIn("does not verify as intended red", self.next()[2])

        self.at("verify")
        self.put("p.pinstate-after.log", PIN_RED)
        self.assertEqual("finding", self.stop())
        self.assertIn("is a broken pin: stop and report it", self.next()[2])

    def test_a_log_that_is_missing_is_still_the_agents_own_step(self):
        """The other half: a lane whose log is not there yet is work to do,
        not something to report."""
        self.assertEqual("none", self.at("approval"))
        self.assertEqual("none", self.at("pins"))
        self.assertEqual("none", self.at("verify"))

    def test_a_failed_holdout_blocks_and_the_line_says_so(self):
        """0.61.0 printed `stop at 9.1 for the hold-out result` for a result
        that was already there and had failed."""
        failed = NEXT_HOLDOUT.replace("- result: pending",
                                      "- result: failed — the sealed test for 33.33 fails")
        self.assertEqual("hold-out", self.at("pins-after", failed))
        self.assertEqual(
            "Next: 9: the hold-out is recorded as failed, which blocks the packet. Stop and "
            "tell the human: step 9 goes no further until they decide what follows.",
            self.next()[2])

    def test_with_the_packet_saved_it_is_done(self):
        self.reach("packet")
        r, evidence, nxt = self.next()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("✗", evidence)
        self.assertEqual("Next: done: every step left its evidence, the packet included.",
                         nxt)

    # --------------------------------------------- amended after the packet
    AMENDED = with_amendment(NEXT_PLAN.replace("500 pass", "500 and fewer pass"),
                             "- A1. Old: 500 pass. New: 500 and fewer pass.") + INTENDED

    def packet(self, *revisions):
        self.put("p.packet.md", "Business requirement: allow the lower amount" + NL
                 + "".join(f'Approved plan: Approved by: "approve"; plan: p.md@{r}' + NL
                           for r in revisions))

    def approve_again(self):
        """Append the record of the amended plan's approval to the log."""
        r = self.run_plan("p.md", "--gate")
        self.assertEqual(r.returncode, 0, r.stdout)
        rev = re.search(r"plan revision ([0-9a-f]{12})", r.stdout).group(1)
        tok = re.search(r"Gate token: ([0-9a-f]{8})", r.stdout).group(1)
        with open(self.dir / "p.approval.log", "a", encoding="utf-8", newline=NL) as fh:
            fh.write(f'Approved by: "approve" (typed at the gate); plan: p.md@{rev}; '
                     f'gate-token: {tok}' + NL)
        return rev

    def test_an_amendment_approved_after_the_packet_is_not_done(self):
        """A finished change was amended and the amendment approved. Nothing of
        it was built, every file of the change was still there, and `--next`
        said `done`, so the resume note stayed silent."""
        old = self.reach("packet")
        self.packet(old)
        self.assertEqual("Next: done: every step left its evidence, the packet included.",
                         self.next()[2])
        self.put("p.md", self.AMENDED)
        _r, evidence, nxt = self.next()
        self.assertTrue(nxt.startswith("Next: 6: the gate. Revision "), nxt)
        self.assertEqual("gate", self.stop())
        new = self.approve_again()
        self.assertNotEqual(old, new)
        r, evidence, nxt = self.next()
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn(f"approval ✓ {new} · ", evidence)
        self.assertTrue(evidence.endswith(f" · packet ✗ (names revision {old})"), evidence)
        self.assertEqual(
            f"Next: 8: p.packet.md names revision {old} and not {new}, the one now approved. Unless "
            f"it is done already, build what the amendment changes and run 8.3 again. A test it "
            f"adds, or whose expectation it changes, comes first: 7.5–7.11, then stop at the "
            f"7.12 pause again. Then 9: the review packet (9.3, read `references/execution.md`), "
            f"saved as p.packet.md, and the 9.4 handover. 9.1 owes no stop: the plan requires no "
            f"hold-out, or its result is already recorded. The new packet names {new}.", nxt)
        # The release on record is the finished change's, and nothing on disk
        # says whether the amendment's own pause has come: the human's to say.
        self.assertEqual("pause", self.stop())
        # The packet written again names the revision, beside the first or alone.
        for revisions in ((new,), (old, new)):
            self.packet(*revisions)
            self.assertEqual("done", self.stop(), revisions)
            self.assertEqual("Next: done: every step left its evidence, the packet included.",
                             self.next()[2])

    def test_an_amendment_that_adds_a_test_says_why_its_log_does_not_verify(self):
        """The red-state log of the finished change holds no run of a test the
        amendment added. The line said only that the log does not verify and
        to stop on any other state."""
        self.packet(self.reach("packet"))
        added = self.AMENDED.replace(
            "- rejects_note_over_500",
            "- rejects_an_empty_note — `400`" + NL + "  - path: `tests/a_tests.cs`." + NL
            + "- rejects_note_over_500", 1).replace(
            "turns green: `rejects_note_over_500`",
            "turns green: `rejects_note_over_500`, `rejects_an_empty_note`")
        self.assertNotEqual(added, self.AMENDED)
        self.put("p.md", added)
        new = self.approve_again()
        nxt = self.next()[2]
        self.assertTrue(nxt.startswith("Next: 7.10–7.11: p.redstate.log does not verify as "
                                       "intended red."), nxt)
        self.assertTrue(nxt.endswith(
            f" The plan was amended after its packet was saved, and this log may be older than "
            f"revision {new}: where it holds no run of a test the amendment adds, write that test, "
            f"run it alone before building and add the run to the log, keeping what it holds."), nxt)
        self.assertNotIn("Out of order", nxt)
        self.assertEqual("finding", self.stop())
        # Followed to the letter, it gets past the log.
        with open(self.dir / "p.redstate.log", "a", encoding="utf-8", newline=NL) as fh:
            fh.write(NEW_RED.replace("rejects_note_over_500", "rejects_an_empty_note"))
        self.assertTrue(self.next()[2].startswith("Next: 8: p.packet.md names revision "),
                        self.next()[2])

    def with_a_pin(self, plan):
        """`plan` with one more preservation pin than it had."""
        return plan.replace("- currently_accepts_note_of_500", "- refund_keeps_its_currency — "
                            "kept" + NL + "  - path: `tests/a_tests.cs`." + NL
                            + "- currently_accepts_note_of_500", 1)

    def test_an_amendment_that_adds_a_pin_says_why_its_logs_do_not_verify(self):
        """Before the change its run is missing; after it, the line called the
        pin broken, with nothing of the amendment built."""
        self.packet(self.reach("packet"))
        self.put("p.md", self.with_a_pin(self.AMENDED))
        new = self.approve_again()
        nxt = self.next()[2]
        self.assertTrue(nxt.startswith("Next: 7.6–7.7: p.pinstate.log does not verify as pin "
                                       "pass."), nxt)
        self.assertIn(f"this log may be older than revision {new}: where it holds no run of a test "
                      f"the amendment adds, write that test, run it alone before building", nxt)
        with open(self.dir / "p.pinstate.log", "a", encoding="utf-8", newline=NL) as fh:
            fh.write(PIN_GREEN.replace("currently_accepts_note_of_500", "refund_keeps_its_currency"))
        nxt = self.next()[2]
        self.assertTrue(nxt.startswith("Next: 8.3: p.pinstate-after.log does not verify"), nxt)
        self.assertTrue(nxt.endswith(
            f" The plan was amended after its packet was saved, and this log may be older than "
            f"revision {new}: where it holds no run of a pin the amendment adds, build the "
            f"amendment first and run 8.3 again."), nxt)
        self.assertEqual("finding", self.stop())

    def test_an_amended_change_with_its_later_evidence_gone_gets_the_same_line(self):
        """The amendment comes before whatever else the finished change lacks."""
        self.packet(self.reach("packet"))
        self.put("p.md", self.AMENDED)
        self.approve_again()
        for gone in ("p.pinstate-after.log", "p.verify.log"):
            os.remove(self.dir / gone)
            self.assertTrue(self.next()[2].startswith("Next: 8: p.packet.md names revision "), gone)
            self.assertEqual("pause", self.stop(), gone)

    def test_an_amended_plan_with_no_red_pause_is_the_agents_to_carry_on(self):
        skip = NEXT_PLAN.replace("red pause: pause", "red pause: skip")
        self.packet(self.reach("packet", skip))
        self.assertEqual("done", self.stop())
        self.put("p.md", self.AMENDED.replace("red pause: pause", "red pause: skip"))
        self.approve_again()
        self.assertEqual("none", self.stop())
        self.assertIn("comes first: 7.5–7.11. Then 9:", self.next()[2])

    def test_a_phased_plan_amended_after_its_packet_waits_at_its_phases(self):
        """The first build of 0.67.0 gave this state the stop `none`. The files
        cannot tell a finished phase from the middle of one, so the stop hook
        would have sent an agent past a checkpoint the human had not released."""
        phased = NEXT_PLAN.replace("red pause: pause", "red pause: phased")
        self.packet(self.reach("packet", phased))
        self.assertEqual("done", self.stop())
        self.put("p.md", self.AMENDED.replace("red pause: pause", "red pause: phased"))
        self.approve_again()
        self.assertEqual("phase", self.stop())
        self.assertIn("7.5–7.11, then stop at the 7.12 pause again. Each checkpoint (8.7) the "
                      "human has not released is a stop as well. Then 9:", self.next()[2])

    def test_of_several_older_revisions_the_last_one_approved_is_named(self):
        first = self.reach("packet")
        self.put("p.md", self.AMENDED)
        second = self.approve_again()
        self.put("p.md", self.AMENDED.replace("500 and fewer pass", "500 or fewer pass"))
        self.approve_again()
        for revisions, named in (((first, second), second), ((second, first), second),
                                 ((first,), first)):
            self.packet(*revisions)
            self.assertTrue(self.next()[1].endswith(f"packet ✗ (names revision {named})"),
                            self.next()[1])

    def test_a_packet_that_names_no_approved_revision_is_still_the_handover(self):
        """Only a packet that names another revision the log approved says that
        an amendment came after it. One that names none, or one nobody
        approved, says nothing, and reads as it did."""
        self.reach("packet")
        self.put("p.md", self.AMENDED)
        self.approve_again()
        for revisions in ((), ("0123456789ab",)):
            self.packet(*revisions)
            self.assertEqual("done", self.stop(), revisions)

    def test_after_the_packet_a_holdout_still_waits_for_its_answer(self):
        """The stop and the line agree there as well: the amendment first, then
        the stop the hold-out owes."""
        old = self.reach("packet", NEXT_HOLDOUT)
        self.packet(old)
        self.put("p.md", with_amendment(
            NEXT_HOLDOUT.replace("500 pass", "500 and fewer pass"),
            "- A1. Old: 500 pass. New: 500 and fewer pass.") + INTENDED)
        new = self.approve_again()
        self.assertEqual("hold-out", self.stop())
        self.assertIn(f"Next: 8: p.packet.md names revision {old} and not {new}, ",
                      self.next()[2])
        self.assertIn("Then 9: stop at 9.1 for the hold-out result; then the review packet",
                      self.next()[2])

    # ------------------------------------------------- evidence out of order
    def test_the_first_gap_is_named_even_when_later_evidence_is_there(self):
        """One real plan had its pins re-run after the change and no saved
        verification. That is step 8.3 still owed, not a finished change."""
        self.reach("pins-after")
        os.remove(self.dir / "p.verify.log")
        _r, evidence, nxt = self.next()
        self.assertIn("verification ✗ · pins after ✓", evidence)
        self.assertTrue(nxt.startswith("Next: 8: implement what the human released, then 8.3"),
                        nxt)
        self.assertTrue(nxt.endswith("Out of order: pins after is already there."), nxt)

    def test_a_release_never_recorded_is_named_before_later_evidence(self):
        """The plan the finding came from: its pause was released in the
        conversation, before releases were recorded, and its pins were re-run
        after the change. The release is still the first gap; quoting the
        human's earlier message is how it gets recorded."""
        self.reach("pins-after")
        os.remove(self.dir / "p.verify.log")
        self.put("p.approval.log", (self.dir / "p.approval.log").read_text(
            encoding="utf-8").replace(RELEASE + NL, ""))
        _r, evidence, nxt = self.next()
        self.assertIn("release recorded ✗ · verification ✗ · pins after ✓", evidence)
        self.assertTrue(nxt.startswith("Next: 7.12: the pause's records exist"), nxt)
        self.assertTrue(nxt.endswith("Out of order: pins after is already there."), nxt)

    def test_several_later_items_are_all_named(self):
        self.reach("packet")
        os.remove(self.dir / "p.pinstate.log")
        _r, _evidence, nxt = self.next()
        self.assertTrue(nxt.startswith("Next: 7.5–7.7:"), nxt)
        self.assertTrue(nxt.endswith("Out of order: red state, pre-red diff, Intended change, "
                                     "release recorded, verification, pins after, packet are "
                                     "already there."), nxt)

    # ------------------------------------------------------- skipped lanes
    def test_a_lane_the_plan_names_no_test_for_is_skipped(self):
        """As 7.4 and 7.8 skip it: a plan with no pins is not sent to write some."""
        no_pins = NEXT_PLAN.replace(
            "Preservation pins — must pass before and after:" + NL
            + "- currently_accepts_note_of_500 — the limit as it is today" + NL
            + "  - path: `tests/a_tests.cs`." + NL,
            "Preservation pins — must pass before and after: none" + NL)
        self.reach("approval", no_pins)
        _r, evidence, nxt = self.next()
        self.assertIn("pins before n/a · red state ✗", evidence)
        self.assertIn("pins after n/a", evidence)
        self.assertTrue(nxt.startswith("Next: 7.9–7.11:"), nxt)

    # ------------------------------------------------ it reads and nothing else
    def test_it_writes_nothing(self):
        """Not even the copies `--gate` keeps: a plan no gate has printed
        still has only itself beside it afterwards."""
        for upto in (None, "red"):
            self.reach(upto)
            before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
            self.next()
            self.assertEqual(before, {p.name: p.read_bytes() for p in self.dir.iterdir()}, upto)

    def test_it_needs_a_plan_file_it_can_read(self):
        self.reach("red")
        for args, said in ((("--next",), "--next takes the plan's path"),
                           (("-", "--next"), "--next takes the plan's path"),
                           (("p.md", "extra.md", "--next"), "--next takes the plan's path"),
                           (("missing.md", "--next"), "cannot read missing.md")):
            r = self.run_plan(*args)
            self.assertEqual(r.returncode, 2, r.stdout)
            self.assertIn(said, r.stdout)
            self.assertNotIn("Next:", r.stdout)

    def test_a_trivial_declaration_has_nothing_to_resume(self):
        self.put("p.md", "Risk: trivial — typo in a log message. Skipping the plan gate." + NL)
        r = self.run_plan("p.md", "--next")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("trivial-risk declaration", r.stdout)
        self.assertNotIn("Next:", r.stdout)

# What one stop leaves in `<name>.as-built.md`, and a later one with nothing
# to list. The numbers inside the sentences are there on purpose: only a
# number that opens a line counts.
AS_BUILT_ONE = ("### Phase 1: the note limit" + NL + NL
                + "How I built it" + NL + NL
                + "- `a.cs`: a note over 500 characters is refused before it is stored." + NL + NL
                + "Judgment calls to review" + NL + NL
                + "1. The limit is a constant in `a.cs`. The other way reads it from settings, "
                  "which nothing asks for." + NL
                + "2. The refusal is a 400. The other way, a 422, would be a second code for "
                  "one kind of fault." + NL
                + "3. The note is trimmed before it is measured. Untrimmed, a note of 499 "
                  "characters and two spaces would be refused." + NL)
AS_BUILT_TWO = ("### Phase 2: the route" + NL + NL
                + "How I built it" + NL + NL
                + "- The route: as its rows said." + NL + NL
                + "Judgment calls to review" + NL + NL
                + "4. The refusal carries the limit in its body. The other way leaves the "
                  "caller to know it." + NL
                + "5. The route is versioned with the others. The other way gives it a "
                  "version of its own." + NL)
AS_BUILT_NO_CALL = ("### Phase 2: the route" + NL + NL
                    + "How I built it" + NL + NL
                    + "- The route: maps the refusal to its status." + NL + NL
                    + "Judgment calls to review" + NL + NL
                    + "none: nothing new to review" + NL)
PHASED_PLAN = LANE_PLAN.replace("red pause: skip", "red pause: phased")
# The same plan once 7.12 has appended its rows, which the human has read.
PAUSED_PLAN = PHASED_PLAN + INTENDED


class AsBuiltTests(unittest.TestCase):
    """`--as-built` prints the block an agent fills in after a phase and at
    the end of a change: how it was built, one bullet per area, and the
    judgment calls it took where the plan left the choice open, numbered so
    that the human can answer by number. Why it exists is finding #62.

    The script prints and reads; the agent writes the file. Each test leaves
    beside a plan what a change has at one stop and reads the block back. What
    the block tells the agent is asserted a whole sentence at a time, and so
    are the lines an agent copies: a cold read found a fragment of each rule
    still in the output while the rule around it said the opposite, and a
    second one found the example put back to what the first had flagged, with
    every test passing both times.
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)

    def put(self, name, text):
        # newline="" writes the text as it is, so a case can carry its own endings.
        (self.dir / name).write_text(text, encoding="utf-8", newline="")

    def ask(self, *args):
        env = dict(os.environ)
        for var in ("CTDD_LAYERS", "CTDD_HARNESSES", "CLAUDE_PROJECT_DIR"):
            env.pop(var, None)
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=60,
                              env=env, cwd=str(self.dir))

    def block(self, plan=LANE_PLAN, held=None):
        """The lines `--as-built` prints for `plan`, with `held` already in
        the file beside it."""
        self.put("p.md", plan)
        if held is not None:
            self.put("p.as-built.md", held)
        r = self.ask("p.md", "--as-built")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout.split(NL)

    @staticmethod
    def asked(lines):
        """The numbers of the calls the block asks for: its numbered lines
        that still hold a placeholder."""
        return [l.split(".")[0] for l in lines if re.match(r"\d+\. <", l)]

    @staticmethod
    def headings(lines):
        return [l for l in lines if l.startswith("### ")]

    def says(self, lines, *sentences):
        said = NL.join(lines)
        for sentence in sentences:
            self.assertIn(sentence, said)

    def test_the_first_block_goes_in_a_file_beside_the_plan(self):
        lines = self.block()
        self.assertEqual("check-plan: as built. Nothing is written for this change yet.",
                         lines[0])
        self.says(lines, "Write the block below to p.as-built.md, filled in, and print the "
                         "same block once in your reply.",
                  "It is no part of the plan: the plan stays as the human approved it.")
        self.assertEqual(["### Whole change"], self.headings(lines))
        self.assertLess(lines.index("### Whole change"), lines.index("How I built it"))
        self.assertLess(lines.index("How I built it"), lines.index("Judgment calls to review"))
        self.assertEqual(["1"], self.asked(lines))

    def test_each_list_stands_apart_from_its_label(self):
        """A numbered list may follow a line of text directly only when it
        starts at 1. A later block starts at 4, and without the empty line its
        calls would render as one paragraph."""
        for held in (None, AS_BUILT_ONE):
            lines = self.block(held=held)
            at = lines.index("How I built it")
            self.assertEqual("", lines[at + 1])
            self.assertTrue(lines[at + 2].startswith("- <"), lines[at + 2])
            at = lines.index("Judgment calls to review")
            self.assertEqual("", lines[at + 1])
            self.assertRegex(lines[at + 2], r"^\d+\. <")

    def test_a_call_is_asked_for_in_three_parts(self):
        """What was chosen, the other way, and what follows: the three parts
        are what made the form informative to the owner."""
        calls = [l for l in self.block() if re.match(r"\d+\. <", l)]
        self.assertEqual(["1. <What you chose where the plan left the choice to you.> "
                          "<The other way.> <What follows from it.>"], calls)

    def test_a_later_block_is_appended_and_numbers_its_calls_on(self):
        lines = self.block(PHASED_PLAN, held=AS_BUILT_ONE)
        self.assertEqual(["4"], self.asked(lines))
        self.assertEqual("check-plan: as built. p.as-built.md holds 1 block "
                         "(Phase 1: the note limit).", lines[0])
        self.says(lines,
                  "Append the block below to p.as-built.md, filled in, and print the same "
                  "block once in your reply.",
                  "Number its calls on from 4: this script reads the calls in the file as "
                  "running to 3. If the file's highest call says otherwise, start at the "
                  "number after it; a refused or struck-through call keeps its number.",
                  "Every call of a change has a number of its own, and the human answers by "
                  "number.",
                  "Leave the earlier blocks as they are.",
                  "If nothing was built since the last block, add nothing.")
        two = self.block(PHASED_PLAN, held=AS_BUILT_ONE + NL + AS_BUILT_TWO)
        self.assertEqual("check-plan: as built. p.as-built.md holds 2 blocks "
                         "(Phase 1: the note limit; Phase 2: the route).", two[0])
        self.assertEqual(["6"], self.asked(two))
        # The script's number is a default. It says how far it read the calls
        # as running, so that an agent who can see the file can tell when the
        # reading is off. It says "highest", not "last": in a file whose last
        # block was numbered from 1 again, the last call is 2, and the number
        # after it is in use. And it says a refused call keeps its number, or
        # an agent that no longer counts one as a call would give it out again.
        self.says(self.block(PHASED_PLAN, held=AS_BUILT_NO_CALL),
                  "Number its calls on from 1: this script reads no call in the file. If the "
                  "file's highest call says otherwise, start at the number after it; a "
                  "refused or struck-through call keeps its number.")

    def test_a_block_with_nothing_to_list_keeps_the_count(self):
        for held, first in ((AS_BUILT_NO_CALL, "1"),
                            (AS_BUILT_ONE + NL + AS_BUILT_NO_CALL, "4")):
            self.assertEqual([first], self.asked(self.block(PHASED_PLAN, held=held)), held)

    def test_a_number_is_never_given_twice(self):
        """The number is what the human answers by. Counting on from 1 broke
        at the first missing number and handed out the next ones again: a
        refused call struck through, a call removed, a block written above
        an earlier one. Reading only a plain `5.` missed the highest call
        whenever a person or an agent had marked it: `(refused) 5.`, a quote
        mark, a bullet, bold closed before the dot. Reading only under a
        label it recognised left a block unread whenever its label was
        written a little differently. So every line is read however it marks
        its number, except a how list that a calls label closes, and the
        count is never less than the number of numbered lines. That errs
        toward skipping a number. What it prints is still a default: the
        agent is told to check it against the file."""
        both = AS_BUILT_ONE + NL + AS_BUILT_TWO
        fence = chr(96) * 3
        cases = [
            ("as written", both, "6"),
            ("a call written with a bracket", AS_BUILT_ONE + "4) The fourth call." + NL, "5"),
            ("a refused call struck through",
             both.replace("3. The note is trimmed", "~~3. The note is trimmed"), "6"),
            ("the last call struck through",
             AS_BUILT_ONE.replace("3. The note is trimmed", "~~3. The note is trimmed"), "4"),
            ("a call removed", both.replace(
                "2. The refusal is a 400. The other way, a 422, would be a second code for "
                "one kind of fault." + NL, ""), "6"),
            ("a later block written above an earlier one",
             AS_BUILT_TWO + NL + AS_BUILT_ONE, "6"),
            ("the last block numbered from 1 again",
             both.replace("4. The refusal carries", "1. The refusal carries").replace(
                 "5. The route is versioned", "2. The route is versioned"), "6"),
            ("every call indented", both.replace(NL + "1. ", NL + "  1. ").replace(
                NL + "2. ", NL + "  2. ").replace(NL + "3. ", NL + "  3. ").replace(
                NL + "4. ", NL + "  4. ").replace(NL + "5. ", NL + "  5. "), "6"),
            ("a sample's fence left open in the first block",
             AS_BUILT_ONE + fence + NL + "a sample" + NL + NL + AS_BUILT_TWO, "6"),
            ("a file with CRLF endings", both.replace(NL, chr(13) + NL), "6"),
            ("a file opening with a byte-order mark", chr(0xFEFF) + both, "6"),
            ("a sentence opening with a year",
             AS_BUILT_ONE + "2026. The year the limit was set." + NL, "4"),
            ("a block headed with a phase number",
             AS_BUILT_ONE + NL + "### Phase 7: a later phase" + NL, "4"),
            ("the last block's label spelt another way",
             both.replace("Judgment calls to review" + NL + NL + "4.",
                          "Judgement calls to review" + NL + NL + "4."), "6"),
            ("a later block above an earlier one, its label spelt another way",
             AS_BUILT_TWO.replace("Judgment calls to review", "Judgement calls to review")
             + NL + AS_BUILT_ONE, "6"),
            ("blocks without headings, the first one's label spelt another way",
             AS_BUILT_TWO.replace("### Phase 2: the route" + NL + NL, "").replace(
                 "Judgment calls to review", "Judgement calls to review")
             + NL + AS_BUILT_ONE.replace("### Phase 1: the note limit" + NL + NL, ""), "6"),
            ("the last block's label in capitals",
             both.replace("Judgment calls to review" + NL + NL + "4.",
                          "JUDGMENT CALLS TO REVIEW" + NL + NL + "4."), "6"),
            ("the last block's label as a bullet",
             both.replace("Judgment calls to review" + NL + NL + "4.",
                          "- Judgment calls" + NL + NL + "4."), "6"),
            ("the calls grouped under headings of their own",
             both.replace(NL + "4. The refusal carries", NL + "#### Naming" + NL + NL
                          + "4. The refusal carries").replace(
                 NL + "5. The route is versioned", NL + "#### Placement" + NL + NL
                 + "5. The route is versioned"), "6"),
            ("a line of a sample between two calls",
             both.replace(NL + "5. The route is versioned", NL + "# a comment in a sample" + NL
                          + "5. The route is versioned"), "6"),
            ("a second pair of labels under one heading",
             both + NL + "How I built it" + NL + NL + "- 409: now returned for a taken note."
             + NL + NL + "Judgment calls to review" + NL + NL
             + "6. The check moved in front of the lock. Behind it, a taken note cost a "
               "lock." + NL, "7"),
            ("a block whose label was left out",
             AS_BUILT_ONE.replace("Judgment calls to review" + NL + NL, ""), "4"),
        ]
        # The highest call, written the ways a person or an agent marks one.
        for form in ("(refused) 5.", "REFUSED: 5.", "> 5.", "<s>5.", "<del>5.", "~~5.", "- 5.",
                     "- [x] 5.", "**5.**", "**5**.", "_5._", "#### 5.", "- **5.**", "(5)",
                     "5)", "5:", "Call 5.", "[5]", "| 5 |", "5" + chr(92) + ".",
                     "5." + chr(0xA0), chr(9) + "5.", "    5.",
                     "(zavrnjeno) 5.", "(odbito) 5.", chr(0x17D) + "eljeno 5.",
                     "#### Call 5:"):
            cases.append(("the highest call written `%s`" % form.strip(),
                          both.replace("5. The route is versioned",
                                       form + " The route is versioned"), "6"))
        cases.append(("no space after the number",
                      both.replace("5. The route is versioned", "5.The route is versioned"),
                      "6"))
        for label, held, first in cases:
            with self.subTest(label):
                self.assertEqual([first], self.asked(self.block(PHASED_PLAN, held=held)))
        # What costs a number and never repeats one: a step nested under a
        # call, a quoted listing, a sentence wrapped before a number.
        gaps = (
            ("a step nested under a call", AS_BUILT_ONE + "   4. a nested step" + NL, 4),
            ("a quoted listing", AS_BUILT_ONE + fence + NL + "4. quoted" + NL + fence + NL, 4),
            ("a sentence wrapped before a number",
             AS_BUILT_ONE.replace("The refusal is a 400. The other way",
                                  "The refusal is a" + NL + "400. The other way"), 3),
            ("a later block headed one level up",
             both.replace("### Phase 2: the route", "## Phase 2: the route"), 5),
            ("a how list whose label is not one the script knows",
             both.replace("How I built it" + NL + NL + "- The route",
                          "What I built" + NL + NL + "- 409: taken." + NL + "- The route"), 5),
        )
        for label, held, highest in gaps:
            with self.subTest(label):
                first = self.asked(self.block(PHASED_PLAN, held=held))
                self.assertEqual(1, len(first), first)
                self.assertGreater(int(first[0]), highest)

    def test_how_it_was_built_costs_no_number(self):
        """A reader wide enough to find a marked call also found numbers in
        everything else: a bullet opening `409:` made the next call 410, and
        a quoted `[MaxLength(500)]` made it 501. Notes on backend work are
        full of status codes, so only a block's list of calls is read,
        however its label is written."""
        fence = chr(96) * 3
        how = "- `a.cs`: a note over 500 characters is refused before it is stored." + NL
        extras = (
            ("a bullet opening with a status code", "- 409: returned when the note is taken."),
            ("sub-bullets of codes", "  - 400: too long" + NL + "  - 409: taken" + NL
             + "  - 422: empty"),
            ("a table of codes", "| 409 | taken |" + NL + "| 422 | empty |"),
            ("a quoted sample", fence + NL + "[MaxLength(500)]" + NL + "case 409:" + NL + fence),
            ("a migration number", "- Migration 42: adds the column."),
            ("a runtime version", "- Java 17: the record type is used."),
            ("numbered steps", "1. read" + NL + "2. check" + NL + "3. store" + NL + "4. answer"),
            ("a refused call named in a bullet", "- Call 3: the limit now comes from settings."),
        )
        labels = (("plain", "Judgment calls to review"),
                  ("in bold", "**Judgment calls to review**"),
                  ("as a heading", "#### Judgment calls to review"),
                  ("with a colon", "Judgment calls to review:"))
        for said, extra in extras:
            for style, label in labels:
                with self.subTest(said + ", the label " + style):
                    held = (AS_BUILT_ONE.replace(how, how + extra + NL) + NL
                            + AS_BUILT_TWO).replace("Judgment calls to review", label)
                    self.assertEqual(["6"], self.asked(self.block(PHASED_PLAN, held=held)))

    def test_only_a_heading_of_the_blocks_own_level_names_a_block(self):
        fence = chr(96) * 3
        held = (AS_BUILT_ONE + fence + NL + "# a comment" + NL + fence + NL
                + "#### a note under the block" + NL)
        self.assertEqual("check-plan: as built. p.as-built.md holds 1 block "
                         "(Phase 1: the note limit).", self.block(PHASED_PLAN, held=held)[0])
        # A byte-order mark sits in front of the first heading and hid it.
        self.assertEqual("check-plan: as built. p.as-built.md holds 1 block "
                         "(Phase 1: the note limit).",
                         self.block(PHASED_PLAN, held=chr(0xFEFF) + AS_BUILT_ONE)[0])
        # An agent that writes the two labels as headings has not written
        # three blocks.
        labelled = AS_BUILT_ONE.replace("How I built it", "### How I built it").replace(
            "Judgment calls to review", "### Judgment calls to review")
        lines = self.block(PHASED_PLAN, held=labelled)
        self.assertEqual("check-plan: as built. p.as-built.md holds 1 block "
                         "(Phase 1: the note limit).", lines[0])
        self.assertEqual(["4"], self.asked(lines))

    def test_a_phased_plan_is_asked_which_phase_just_finished(self):
        """A checkpoint also prints the block of the phase being continued to,
        and one real checkpoint printed the wrong phase's. The heading says
        which phase this one is about, and what to write when the block is
        not a phase: a correction, or work after the last phase."""
        head = ("### <Phase N, the one just finished, or Phases N to M: the label its phase "
                "block carried. When this block is not a phase, what it covers, in a few "
                "words>")
        self.assertEqual([head], self.headings(self.block(PHASED_PLAN)))
        self.assertEqual([head], self.headings(self.block(PHASED_PLAN, held=AS_BUILT_ONE)))

    def test_a_second_block_of_an_unphased_plan_says_what_it_covers(self):
        """Review feedback inside the approved scope re-enters step 8 and
        passes step 9 again. Two blocks headed `Whole change` would not say
        which is which."""
        heads = self.headings(self.block(held="### Whole change" + NL + NL + "How I built it"
                                         + NL + NL + "- `a.cs`: refuses the long note." + NL))
        self.assertEqual(["### <What this block covers, in a few words>"], heads)

    def test_the_bullets_do_not_say_the_plans_rows_again(self):
        """A plan whose pause was not skipped carries one sentence per file
        under `## Intended change`, and the human has read it. A plan that
        skipped the pause was never shown how it would be built. The line an
        agent fills in and the example it copies say the same as the rule."""
        rows = ("The plan's `## Intended change` already says, row by row, what was to "
                "change, and the human has read it: where an area landed as its rows said, "
                "say so in a few words, and spend the bullet on what the rows did not say. "
                "Where it did not land as they said, say so: the rule on departures below "
                "says where it is listed.")
        none = ("Say how the code now does what the plan asked, and what follows for "
                "whoever uses it: the human approved the behavior and has not been shown "
                "how it was built.")
        paused, skipped = self.block(PAUSED_PLAN), self.block(LANE_PLAN)
        self.says(paused, rows)
        self.assertIn("- <An area, a file or a group of files>: <as its rows said, what the "
                      "rows did not say, or that it departs from them>. <The one consequence "
                      "worth knowing.>", paused)
        self.assertIn("- `CaptureService`: as its rows said. A captured payment keeps the "
                      "record of its released remainder for good: nothing clears it.", paused)
        self.assertNotIn(none, NL.join(paused))
        self.says(skipped, none)
        self.assertIn("- <An area, a file or a group of files>: <how it now does what the "
                      "plan asked, in plain words>. <The one consequence worth knowing.>",
                      skipped)
        self.assertIn("- `CaptureService`: a captured payment records that its remainder was "
                      "released, and a later capture is refused from that record, before its "
                      "amount is looked at.", skipped)
        self.assertNotIn("Intended change", NL.join(skipped))
        self.assertNotIn("rows", NL.join(skipped))
        for lines in (paused, skipped):
            self.says(lines, "One bullet per area the work touched since the last block, not "
                             "one per file.",
                      "Do not list the edits: the human reads the diff in their own tool.")
            self.assertIn("1. The released remainder is a field on the payment, not a row of "
                          "its own. The other way keeps a history of releases. Nothing asks "
                          "for one, and it would need a table of its own.", lines)
            self.assertNotIn("the amount check accepts", NL.join(lines))

    def test_a_call_is_put_to_the_human_once(self):
        """The owner asked for the format on one condition: an important
        finding is never said in two places."""
        self.says(self.block(),
                  "A call that the plan or an earlier block already put to the human is "
                  "not listed again.",
                  "When the human refused an earlier call, leave the earlier block as it is "
                  "and say what replaced it, naming that call's number: in a bullet where "
                  "they told you what to do, as a new call where you chose again.",
                  "When there is nothing to list, write `none: nothing new to review` under "
                  "`Judgment calls to review`: the label is never left out.")

    def test_a_departure_is_listed_where_nothing_else_shows_it(self):
        """A departure from the plan has its place in the packet's
        `Deviations`, and the packet is printed at the hand-over only. At a
        checkpoint a phase that landed another way would have been released
        on `none`."""
        self.says(self.block(),
                  "A departure from the plan is a call too: open it with `Departs from the "
                  "plan:` and say what the plan said.",
                  "Leave it out where an earlier block, or the packet's `Deviations` printed "
                  "just above this block, already carries it.",
                  "Outside the approved scope it is step 8.6, not a call.")

    def test_it_says_what_a_call_is(self):
        self.says(self.block(),
                  "A call is a choice the plan did not make and that could have gone "
                  "another way: a name, where a piece of logic sits, one shape picked over "
                  "another, something added or left out, something no test would notice if "
                  "it were otherwise.",
                  "If you cannot say the other way, it is not a call.",
                  "Leave out housekeeping, such as line endings and reruns, and praise of "
                  "the work.")

    def test_it_writes_nothing(self):
        """The agent writes the file. A script that wrote the empty block
        would leave a filled one and an empty one in it."""
        for held in (None, AS_BUILT_ONE):
            self.put("p.md", PHASED_PLAN)
            if held is not None:
                self.put("p.as-built.md", held)
            before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
            r = self.ask("p.md", "--as-built")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(before, {p.name: p.read_bytes() for p in self.dir.iterdir()})

    def test_it_needs_a_plan_file_it_can_read(self):
        self.put("p.md", LANE_PLAN)
        self.put("p.as-built.md", AS_BUILT_ONE)
        for args, said in ((("--as-built",), "--as-built takes the plan's path"),
                           (("-", "--as-built"), "--as-built takes the plan's path"),
                           (("p.md", "extra.md", "--as-built"), "--as-built takes the plan's path"),
                           (("missing.md", "--as-built"), "cannot read missing.md"),
                           (("p.as-built.md", "--as-built"), "Pass the plan: `p.md`")):
            r = self.ask(*args)
            self.assertEqual(r.returncode, 2, r.stdout)
            self.assertIn(said, r.stdout)
            self.assertNotIn("Judgment calls to review", r.stdout)

    def test_a_file_of_blocks_it_cannot_read_is_not_an_empty_one(self):
        """Read as empty, a file that is there would be answered with `Write
        the block below`, numbered from 1, over the blocks it holds."""
        self.put("p.md", LANE_PLAN)
        (self.dir / "p.as-built.md").mkdir()
        r = self.ask("p.md", "--as-built")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("cannot read p.as-built.md", r.stdout)
        self.assertNotIn("Judgment calls to review", r.stdout)
        (self.dir / "p.as-built.md").rmdir()
        (self.dir / "p.as-built.md").write_bytes(AS_BUILT_ONE.encode("utf-16"))
        r = self.ask("p.md", "--as-built")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("cannot read p.as-built.md", r.stdout)
        self.assertNotIn("Judgment calls to review", r.stdout)

    def test_a_trivial_declaration_has_no_block(self):
        self.put("p.md", "Risk: trivial — typo in a log message. Skipping the plan gate." + NL)
        r = self.ask("p.md", "--as-built")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("trivial-risk declaration", r.stdout)
        self.assertNotIn("Judgment calls to review", r.stdout)


# ------------------------------------------------------------ the break check
# 0.65.0, the owner's decision: a plan marked `high-risk` owes the break check,
# and any other plan owes it when the human asks. The gate says which and
# offers the other choice, `--next` names the step, and `--as-built` asks for
# the results. The plan carries no field for it: the human's word is a line in
# the approval log. Every sentence a reader acts on is asserted whole.
RISKY_PLAN = NEXT_PLAN.replace("Risk: normal ·", "Risk: high-risk ·")
RISKY_FULL = FULL_PLAN.replace("Risk: normal ·", "Risk: high-risk ·")
RISKY_LANE = LANE_PLAN.replace("Risk: normal ·", "Risk: high-risk ·")
BREAK_WHAT = ("Once the tests are green, each line of logic the change wrote is broken once to see "
              "whether a test notices. A break no test notices gets a test, written without asking "
              "you again and shown in the as-built block, unless the plan's `Known gaps` already "
              "says that it goes untested. In a trial this added about a sixth to the agent's "
              "working time.")
GATE_RISKY = ("Break check: planned, because this plan is marked high-risk. " + BREAK_WHAT
              + ' To leave it out, choose "approve, without the break check".')
GATE_NORMAL = ('Break check: not planned, because this plan is not marked high-risk. To have it '
               'anyway, choose "approve, with the break check". ' + BREAK_WHAT)
# A delta whose `Risk:` line did not change says it in one line.
SHORT_RISKY = ('Break check: planned, because this plan is marked high-risk. To leave it out, '
               'choose "approve, without the break check".')
SHORT_NORMAL = ('Break check: not planned, because this plan is not marked high-risk. To have it '
                'anyway, choose "approve, with the break check".')
GATE_ASKED = "Break check: planned, as you asked."
GATE_DECLINED = "Break check: left out, as you said."
OFFER_WITH = ('check-plan: offer "approve, with the break check" as a fourth choice beside '
              'approve, approve with changes and reject. It approves the plan as approve does. '
              'If the human chooses it, or asks for the break check at any later stop, also '
              'append to p.approval.log: Break check asked for by: "<their message>"')
OFFER_WITHOUT = ('check-plan: offer "approve, without the break check" as a fourth choice beside '
                 'approve, approve with changes and reject. It approves the plan as approve '
                 'does. If the human chooses it, or says at any later stop to leave the break '
                 'check out, also append to p.approval.log: Break check declined by: "<their '
                 'message>"')
# In a delta the line before the offer lets the agent carry on without a stop.
DELTA_OFFER_WITH = OFFER_WITH.replace("check-plan: offer", "check-plan: if you stop for approval "
                                      "of this block, offer", 1)
DELTA_OFFER_WITHOUT = OFFER_WITHOUT.replace("check-plan: offer", "check-plan: if you stop for "
                                            "approval of this block, offer", 1)
# A risky plan first approved at a gate that never named the check.
GATE_OLD = ('Break check: not planned, because this plan was first approved before the gate '
            'named the break check. To have it anyway, choose "approve, with the break check". '
            + BREAK_WHAT)
ASKED = 'Break check asked for by: "run the break check on this one too"'
DECLINED = 'Break check declined by: "leave the break check out"'
BREAK_BULLET = ("- The break check: under `How I built it`, one bullet saying how many breaks ran "
                "and how many a test noticed, then each test it added and the rule that test now "
                "protects, and each break left to one of the plan's known gaps, with that gap. Each "
                "break answered as `nothing can notice` is a call: say what was broken and why "
                "nothing outside the code can see it.")
COVERED = ("The plan's approval covers the tests it calls for: write them without asking again "
           "and name them in the as-built block.")
# The verdicts `check-breaks.py --verify` ends on, as its contract gives them.
VERDICT_RUNNING = ("check-breaks: a run of this plan's breaks is in progress; its record is not "
                   "final until it ends.")
VERDICT_BROKEN = ("check-breaks: a file is still broken: an interrupted run left p.breaks.journal. "
                  "Run `--restore`, then this again.")
VERDICT_NO_LIST = ("check-breaks: no list of breaks yet. Write p.breaks.txt, then run this again."
                   + NL + NL + "What this checks. The tests are green, so they agree with the code.")
VERDICT_OPEN = "check-breaks: 3 breaks: 2 noticed, 1 open (1 quiet). Not every break is answered."
VERDICT_CLEAN = "check-breaks: 3 breaks: 3 noticed. Every break is answered."
# Each open break was answered once, and the line it broke reads differently now.
VERDICT_MOVED = ("check-breaks: 3 breaks: 1 noticed, 2 open (2 invalid). Not every break is "
                 "answered. The code changed since each open one was answered.")
# The two journals nothing can put back without the human's say.
# In the words `journal_verdict` in check-breaks prints, for a plan at a dated
# path and a file several folders deep: longer than a line is usually cut at.
DEEP_JOURNAL = "docs/plans/2026/12/2026-12-11-note-length-limit-for-the-public-api.breaks.journal"
VERDICT_CHANGED = ("check-breaks: a file left broken was changed since: "
                   "`src/api/notes/validation/rules/note_length_rule.cs`, left broken by break 4, "
                   "holds neither the broken text nor its original, so nothing has put it back. "
                   f"Its original bytes are in {DEEP_JOURNAL}.")
VERDICT_UNUSABLE = (f"check-breaks: a journal cannot be used: {DEEP_JOURNAL} does not hold the "
                    f"bytes its own hash names. A file may still hold a broken line; nothing was "
                    f"written.")
# A Next line that tells the agent to stop for the human. "9.1 owes no stop"
# is not one.
STOPS_FOR_THE_HUMAN = re.compile(r"\b[Ss]top (?:for|at|and|on)\b")


def breaks_command(plan="p.md"):
    """How `--next` tells the agent to run check-breaks: by its path beside
    check-plan, since no skill text names it, and the plan's path quoted."""
    return f'python3 "{Path(SCRIPT).resolve().parent.as_posix()}/check-breaks.py" "{plan}"'


# What the refusal of a `turns green:` clause that names no test says to do.
OWNS_NONE = ("A slice that turns no test green, such as wiring or a schema change, leaves the "
             "`turns green:` clause out.")


def load_checker(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git_init(test, folder):
    """Make `folder` a git work tree. `check-breaks.py` breaks files only in
    one, and says so instead of a verdict anywhere else."""
    try:
        r = subprocess.run(["git", "init", "-q", str(folder)], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        r = None
    if r is None or r.returncode != 0:
        test.skipTest("git is not available to make a work tree")


# A journal as the real check-breaks writes one, for break 1 of `src/rule.txt`.
# Its shape is that script's own: a journal made up here once read as a file
# still broken, and reads as a journal that cannot be used since `--verify`
# judges it.
RULE_ORIGINAL, RULE_BROKEN = b"limit = 500\n", b"limit = 501\n"
RULE_CHANGED = b"limit = 501\n# a line someone else wrote meanwhile\n"


def leave_journal(folder, held, name="p", rel="src/rule.txt"):
    """Leave the journal of break 1 beside the plan `<name>.md` in `folder`,
    and the file `rel` holding `held`, as a run that ended there would. Both
    may lie folders deep. Returns the journal's bytes."""
    folder = Path(folder)
    (folder / rel).parent.mkdir(parents=True, exist_ok=True)
    (folder / rel).write_bytes(held)
    spec = importlib.util.spec_from_file_location(
        "check_breaks_writes_the_journal", str(Path(SCRIPT).parent / "check-breaks.py"))
    real = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real)
    journal = folder / f"{name}.breaks.journal"
    journal.parent.mkdir(parents=True, exist_ok=True)
    real.write_journal(str(journal), types.SimpleNamespace(
        rel=rel, original=RULE_ORIGINAL, broken=RULE_BROKEN), 1)
    return journal.read_bytes()


class BreakCheckReaderTests(unittest.TestCase):
    """`break_check` is the one reading of whether a plan owes the check."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.cp = load_checker("check_plan_break_reader")

    def owes(self, plan, log=None):
        (self.dir / "p.md").write_text(plan, encoding="utf-8", newline=NL)
        if log is not None:
            (self.dir / "p.approval.log").write_text(log, encoding="utf-8", newline=NL)
        found = self.cp.break_check(str(self.dir / "p.md"), self.cp.strip_fences(plan))
        self.assertEqual(["owed", "why", "word"], sorted(found))
        return found["owed"], found["why"], found["word"]

    def test_a_plan_marked_high_risk_owes_it_and_no_other_does(self):
        self.assertEqual((True, "this plan is marked high-risk", None), self.owes(RISKY_PLAN))
        self.assertEqual((False, "this plan is not marked high-risk", None), self.owes(NEXT_PLAN))

    def test_risk_is_what_the_tier_reads_and_nothing_else(self):
        """The categorical line, as `plan_tier` reads it: `high-risk` in the
        `Risk level` section is prose and makes neither the tier nor the check."""
        prose = NEXT_PLAN.replace("Risk level: normal — money path",
                                  "Risk level: high-risk — money path")
        self.assertNotEqual(prose, NEXT_PLAN)
        self.assertFalse(self.owes(prose)[0])
        self.assertNotEqual("large", self.cp.plan_tier(self.cp.strip_fences(prose)))
        self.assertEqual("large", self.cp.plan_tier(self.cp.strip_fences(RISKY_PLAN)))

    def test_the_humans_word_decides_and_the_last_line_wins(self):
        self.assertEqual((True, "the human asked for it", "asked"),
                         self.owes(NEXT_PLAN, ASKED + NL))
        self.assertEqual((False, "the human declined it", "declined"),
                         self.owes(RISKY_PLAN, DECLINED + NL))
        self.assertEqual((False, "the human declined it", "declined"),
                         self.owes(NEXT_PLAN, ASKED + NL + DECLINED + NL))
        self.assertEqual((True, "the human asked for it", "asked"),
                         self.owes(RISKY_PLAN, DECLINED + NL + RELEASE + NL + ASKED + NL))

    def test_the_word_is_read_as_strictly_as_a_release(self):
        for line in ("  " + ASKED, chr(9) + ASKED, ASKED.upper(),
                     'break  check  asked  for  by : "yes"'):
            self.assertEqual("asked", self.owes(NEXT_PLAN, RELEASE + NL + line + NL)[2], line)
        # A word mid-line is no word. Not inside an `Approved by:` line,
        # which would also be an approval, and one given before 0.65.0.
        for line in ('Pause released by: "go"; Break check asked for by: "yes"',
                     '- Break check declined by: "no"',
                     '> Break check declined by: "no"',
                     'Break check asked by: "yes"',
                     'Break check was declined by: "no"'):
            self.assertEqual((True, "this plan is marked high-risk", None),
                             self.owes(RISKY_PLAN, line + NL), line)

    def test_an_amendment_does_not_cancel_a_word_given(self):
        self.owes(RISKY_PLAN, DECLINED + NL)
        amended = with_amendment(RISKY_PLAN.replace("500 pass", "500 and fewer pass"),
                                 "- A1. Old: 500 pass. New: 500 and fewer pass.")
        self.assertEqual((False, "the human declined it", "declined"), self.owes(amended))

    def test_a_plan_read_from_stdin_has_no_word_to_read(self):
        """`-` has no approval log beside it, whatever lies in the folder."""
        here = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, here)
        rev = self.cp.plan_revision(self.cp.strip_fences(RISKY_PLAN))
        (self.dir / "-.approval.log").write_text(
            DECLINED + NL + approval_line(rev, self.cp.gate_token(rev, 1)) + NL
            + approval_line(rev, self.cp.gate_token(rev, 2)) + NL, encoding="utf-8")
        found = self.cp.break_check("-", self.cp.strip_fences(RISKY_PLAN))
        self.assertEqual({"owed": True, "why": "this plan is marked high-risk", "word": None},
                         found)
        self.assertIsNone(self.cp.approval_era("-"))
        self.assertFalse(self.cp.gate_seen("-"))


class BreakCheckGateTests(unittest.TestCase):
    """The gate says, under the `Risk:` line, whether the check is planned,
    and before anything is approved it tells the agent to offer the other
    choice. Neither moves the revision, the token or the copies kept."""

    START, END = GatePresentationTests.START, GatePresentationTests.END
    setUp = AmendmentGateTests.setUp
    run_plan = AmendmentGateTests.run_plan
    gate = AmendmentGateTests.gate
    block = AmendmentGateTests.block
    record = AmendmentGateTests.record
    approved = AmendmentGateTests.approved

    def tearDown(self):
        shutil.rmtree(str(self.dir), True)

    def lines(self, r):
        return self.block(r).split(NL)

    def under_risk(self, r):
        lines = self.lines(r)
        at = next(i for i, l in enumerate(lines) if l.startswith("Risk: "))
        return lines[at + 1:at + 4]

    @staticmethod
    def last_line(r):
        return [l for l in r.stdout.split(NL) if l.strip()][-1]

    def test_a_first_gate_says_it_is_not_planned_and_offers_it(self):
        r = self.gate(FULL_PLAN)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual(["", GATE_NORMAL, ""], self.under_risk(r))
        self.assertEqual(OFFER_WITH, self.last_line(r))
        self.assertNotIn(OFFER_WITH, self.block(r))
        self.assertNotIn("without the break check", r.stdout)

    def test_a_first_gate_on_a_high_risk_plan_plans_it_and_offers_to_leave_it_out(self):
        r = self.gate(RISKY_FULL)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual(["", GATE_RISKY, ""], self.under_risk(r))
        self.assertEqual(OFFER_WITHOUT, self.last_line(r))
        self.assertNotIn('"approve, with the break check"', r.stdout)

    def test_a_word_given_is_said_back_and_nothing_is_offered(self):
        for plan, word, said in ((FULL_PLAN, ASKED, GATE_ASKED),
                                 (RISKY_FULL, DECLINED, GATE_DECLINED),
                                 (RISKY_FULL, ASKED, GATE_ASKED)):
            self.log.write_text(word + NL, encoding="utf-8")
            r = self.gate(plan)
            self.assertEqual(0, r.returncode, r.stdout)
            self.assertEqual(["", said, ""], self.under_risk(r), word)
            self.assertNotIn("as a fourth choice", r.stdout)

    def test_a_full_block_after_an_approval_names_the_choice_and_so_offers_it(self):
        """The offer follows the block: a full block shown again after an
        approval names the fourth choice to the human, so the agent is told
        what to do with it."""
        self.approved(RISKY_FULL)
        r = self.gate(RISKY_FULL)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual(["", GATE_RISKY, ""], self.under_risk(r))
        self.assertEqual(OFFER_WITHOUT, self.last_line(r))

    def test_in_a_delta_the_offer_is_for_the_stop_and_in_a_full_block_it_is_not(self):
        """A delta's line before the offer lets the agent carry on without a
        stop, so the offer there says it is for the stop; the rest of it is
        the full block's, word for word."""
        first = self.gate(FULL_PLAN)
        self.assertEqual('check-plan: offer "approve, with the break check" as a fourth choice '
                         'beside approve, approve with changes and reject. It approves the plan '
                         'as approve does.', self.last_line(first).split(" If the human")[0])
        delta = self.gate(with_amendment(FULL_PLAN, ENTRY))
        lead = "check-plan: if you stop for approval of this block, offer "
        self.assertTrue(self.last_line(delta).startswith(lead + '"approve, with the break check" '
                                                         'as a fourth choice beside approve,'),
                        self.last_line(delta))
        self.assertEqual(self.last_line(first)[len("check-plan: offer "):],
                         self.last_line(delta)[len(lead):])
        self.gate(RISKY_FULL)
        delta = self.gate(with_amendment(RISKY_FULL, ENTRY))
        self.assertEqual(DELTA_OFFER_WITHOUT, self.last_line(delta))

    def test_the_word_moves_neither_the_revision_the_token_nor_the_copies_kept(self):
        first = self.gate(FULL_PLAN)
        rev = re.search(r"plan revision ([0-9a-f]{12})", first.stdout).group(1)
        tok = re.search(r"Gate token: ([0-9a-f]{8})", first.stdout).group(1)
        shown = (self.dir / "p.gate-shown.md").read_text(encoding="utf-8")
        self.assertEqual(FULL_PLAN, shown)
        self.log.write_text(ASKED + NL, encoding="utf-8")
        second = self.gate(FULL_PLAN)
        self.assertIn(f"plan revision {rev}", second.stdout)
        self.assertIn(f"Gate token: {tok}", second.stdout)
        self.assertEqual(shown, (self.dir / "p.gate-shown.md").read_text(encoding="utf-8"))
        self.assertEqual(shown, (self.dir / "p.gate-base.md").read_text(encoding="utf-8"))
        # The two blocks differ in the paragraph and nowhere else.
        one, two = self.lines(first), self.lines(second)
        self.assertEqual([GATE_NORMAL], [l for l in one if l not in two])
        self.assertEqual([GATE_ASKED], [l for l in two if l not in one])
        self.record(second)
        verified = self.run_plan("--approval", "p.approval.log")
        self.assertEqual(0, verified.returncode, verified.stdout)

    def test_after_an_approval_the_delta_leaves_it_out_while_the_risk_line_stands(self):
        """What a later delta compares is the plan, and the paragraph is not
        part of it: a word given after the approval changes no part of it."""
        rev = self.approved(FULL_PLAN)
        with open(self.log, "a", encoding="utf-8") as fh:
            fh.write(ASKED + NL)
        r = self.gate(with_amendment(FULL_PLAN, ENTRY))
        self.assertEqual(0, r.returncode, r.stdout)
        b = self.block(r)
        self.assertNotIn("Break check", b)
        self.assertIn(f"Otherwise unchanged since revision {rev}: the decision summary, the "
                      f"`Risk:` line, Proceeding unless you object, Hold-out, Behavior flow,", b)
        self.assertNotIn("as a fourth choice", r.stdout)

    def test_after_an_approval_a_delta_that_does_not_name_the_choice_offers_nothing(self):
        """No word given, and the `Risk:` line stands: the block says nothing
        of the break check, so the agent is told to offer nothing."""
        self.approved(RISKY_FULL)
        r = self.gate(with_amendment(RISKY_FULL, ENTRY))
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertNotIn("Break check", self.block(r))
        self.assertNotIn("as a fourth choice", r.stdout)

    def test_a_changed_risk_line_brings_the_paragraph_back_under_it(self):
        self.approved(FULL_PLAN)
        risky = "- A2, at the gate. Old: risk normal. New: risk high-risk."
        moved = RISKY_FULL.replace("Assumptions:" + NL + "- y", "Assumptions:" + NL + "- y2")
        r = self.gate(with_amendment(moved, ENTRY, risky))
        self.assertEqual(0, r.returncode, r.stdout)
        lines = self.lines(r)
        risk = next(l for l in RISKY_FULL.split(NL) if l.startswith("Risk: "))
        at = lines.index(risk)
        self.assertEqual(["", GATE_RISKY, "", "Assumptions:", "- y2"], lines[at + 1:at + 6])
        self.assertIn("Changed since then, and shown in full above: the `Risk:` line, "
                      "Assumptions.", lines)
        # The block names the fourth choice, so the agent is told to offer it.
        self.assertEqual(DELTA_OFFER_WITHOUT, self.last_line(r))
        with open(self.log, "a", encoding="utf-8") as fh:
            fh.write(DECLINED + NL)
        r = self.gate(with_amendment(moved, ENTRY, risky))
        lines = self.lines(r)
        self.assertEqual(["", GATE_DECLINED, ""], lines[lines.index(risk) + 1:lines.index(risk) + 4])
        self.assertNotIn("as a fourth choice", r.stdout)

    def test_before_any_approval_a_changed_risk_line_carries_the_whole_paragraph(self):
        self.gate(FULL_PLAN)
        risky = "- A2, at the gate. Old: risk normal. New: risk high-risk."
        r = self.gate(with_amendment(RISKY_FULL, ENTRY, risky))
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("Changed since then, and shown in full above: the `Risk:` line.",
                      self.lines(r))
        self.assertEqual(["", GATE_RISKY, ""], self.under_risk(r))
        self.assertNotIn(SHORT_RISKY, self.lines(r))
        self.assertEqual(DELTA_OFFER_WITHOUT, self.last_line(r))

    def test_before_any_approval_the_delta_says_it_short_where_the_risk_line_would_stand(self):
        """No `Risk:` line prints in a delta whose line did not change, so one
        line stands where it would, after the entries and before the parts,
        without the explanation the human was shown in full."""
        self.gate(FULL_PLAN)
        r = self.gate(with_amendment(FULL_PLAN, ENTRY))
        self.assertEqual(0, r.returncode, r.stdout)
        lines = self.lines(r)
        at = lines.index(SHORT_NORMAL)
        self.assertEqual([ENTRY, "", SHORT_NORMAL, ""], lines[at - 2:at + 2])
        self.assertTrue(lines[at + 2].startswith("Otherwise unchanged since revision "),
                        lines[at + 2])
        self.assertNotIn(BREAK_WHAT, self.block(r))
        self.assertEqual(DELTA_OFFER_WITH, self.last_line(r))
        self.gate(FULL_PLAN)
        lines = self.lines(self.gate(with_amendment(
            FULL_PLAN.replace("Assumptions:" + NL + "- y", "Assumptions:" + NL + "- y2"), ENTRY)))
        at = lines.index(SHORT_NORMAL)
        self.assertEqual([ENTRY, "", SHORT_NORMAL, "", "Assumptions:"], lines[at - 2:at + 3])
        self.gate(RISKY_FULL)
        r = self.gate(with_amendment(RISKY_FULL, ENTRY))
        self.assertIn(SHORT_RISKY, self.lines(r))
        self.assertNotIn(BREAK_WHAT, self.block(r))
        self.assertEqual(DELTA_OFFER_WITHOUT, self.last_line(r))

    def test_a_word_reads_the_same_in_a_short_delta(self):
        self.gate(RISKY_FULL)
        self.log.write_text(DECLINED + NL, encoding="utf-8")
        r = self.gate(with_amendment(RISKY_FULL, ENTRY))
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn(GATE_DECLINED, self.lines(r))
        self.assertNotIn("as a fourth choice", r.stdout)


class BreakCheckNextTests(unittest.TestCase):
    """`--next` names the break check between the green tests and 8.3, and
    reads it from `check-breaks.py --verify` and nothing else. Run in this
    process, with that sibling's `main` standing in for each verdict its
    contract names, so that every state can be reached without a run."""

    STEPS = NextStepTests.STEPS

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for var in ("CTDD_LAYERS", "CTDD_HARNESSES", "CLAUDE_PROJECT_DIR"):
            os.environ.pop(var, None)
        here = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, here)
        self.plan = str(self.dir / "p.md")
        self.cp = load_checker("check_plan_break_next")
        real = self.cp._load_breaks()
        self.calls, self.verdict = [], None

        def verify(argv):
            self.calls.append(list(argv))
            if isinstance(self.verdict, BaseException):
                raise self.verdict
            code, said = self.verdict
            print(said)
            return code
        stand_in = types.SimpleNamespace(main=verify, read_record=real.read_record)
        self.cp._load_breaks = lambda: stand_in

    def put(self, name, text):
        (self.dir / name).write_text(text, encoding="utf-8", newline=NL)

    def reach(self, upto, plan, *words):
        """What a change has once every step up to `upto` is done, with the
        approval written as `--gate` would have it written."""
        for old in self.dir.iterdir():
            old.unlink()
        self.put("p.md", plan)
        done = self.STEPS[:self.STEPS.index(upto) + 1] if upto else ()
        if "approval" in done:
            rev = self.cp.plan_revision(self.cp.strip_fences(plan))
            self.put("p.approval.log", f'Approved by: "approve" (typed at the gate); plan: '
                                       f'p.md@{rev}; gate-token: '
                                       f'{self.cp.gate_token(rev, getattr(self, "era", 2))}' + NL)
        if "pins" in done:
            self.put("p.pinstate.log", PIN_GREEN)
        if "red" in done:
            self.put("p.redstate.log", NEW_RED)
        if "prered" in done:
            self.put("p.prered.diff", "diff --git a/tests/a_tests.cs b/tests/a_tests.cs" + NL)
        if "intended" in done:
            self.put("p.md", plan + INTENDED)
        if "release" in done:
            words = (RELEASE,) + words
        if words:
            with open(self.dir / "p.approval.log", "a", encoding="utf-8", newline=NL) as fh:
                fh.write(NL.join(words) + NL)
        if "verify" in done:
            self.put("p.verify.log", "build: ok" + NL + NEW_GREEN + PIN_GREEN)
        if "pins-after" in done:
            self.put("p.pinstate-after.log", PIN_GREEN)
        if "packet" in done:
            self.put("p.packet.md", "Business requirement: allow the lower amount" + NL)

    def at(self, verdict=None):
        """(stop, Evidence line, Next line) where the change now stands."""
        self.verdict = verdict
        found = self.cp.next_step(self.plan)
        self.assertIn(found["stop"], self.cp.STOPS)
        evidence, nxt = self.cp.next_lines(found)
        return found["stop"], evidence, nxt

    def tail(self):
        return (f" The break check: once the tests are green, run {breaks_command(self.plan)} and "
                f"do what it prints. {COVERED} A run can take ten minutes: give the call that "
                f"long, or run it in the background.")

    # ------------------------------------------------------------ one row
    def test_an_ordinary_plan_has_no_item_and_reads_as_it_did(self):
        self.reach("release", NEXT_PLAN)
        _stop, evidence, nxt = self.at()
        rev = self.cp.plan_revision(self.cp.strip_fences(NEXT_PLAN))
        self.assertEqual(f"Evidence: plan ✓ · approval ✓ {rev} · pins before ✓ · red state ✓ · "
                         f"pre-red diff ✓ · Intended change ✓ · release recorded ✓ · "
                         f"verification ✗ · pins after ✗ · packet ✗", evidence)
        self.assertEqual("Next: 8: implement what the human released, then 8.3: run the "
                         "verification and save it to p.verify.log.", nxt)
        self.assertEqual([], self.calls, "an ordinary plan ran check-breaks")

    def test_owed_and_unfinished_it_comes_before_8_3_in_each_pause_mode(self):
        for pause, upto, said, stop in (
                ("pause", "release", "8: implement what the human released, then", "none"),
                ("skip", "red", "8: implement what the plan approves, then", "none"),
                ("phased", "release", "8: implement through phase 1, the last one released, "
                                      "and stop at its checkpoint (8.7) unless it is already "
                                      "waiting there; when no phase remains,", "phase")):
            self.reach(upto, RISKY_PLAN.replace("red pause: pause", "red pause: " + pause))
            got, evidence, nxt = self.at((1, VERDICT_NO_LIST))
            self.assertIn(" · break check ✗ · verification ✗ · ", evidence, pause)
            self.assertEqual(f"Next: {said} the break check, then 8.3: run the verification and "
                             f"save it to p.verify.log." + self.tail(), nxt)
            self.assertEqual(stop, got, pause)

    def test_a_running_check_says_how_to_tell_it_has_ended(self):
        """The stop hook appends "Carry on without waiting." to this line, so
        it does not say to wait: it says how to tell the run has ended and
        what not to start meanwhile."""
        for upto in ("release", "verify"):
            self.reach(upto, RISKY_PLAN)
            stop, evidence, nxt = self.at((1, VERDICT_RUNNING))
            self.assertIn("break check ✗", evidence)
            self.assertTrue(nxt.startswith(
                f"Next: 8: the break check is still running; {breaks_command(self.plan)} "
                f"--verify says when it has ended. Run --next again then. Until it has, start "
                f"nothing that builds or tests this checkout, and write no file that its `build:` "
                f"or `test:` commands read."), nxt)
            self.assertNotIn("Wait", nxt)
            self.assertEqual("none", stop)

    def test_a_file_left_broken_is_flagged_on_a_plan_that_does_not_owe_it(self):
        """A line broken on purpose that no test notices must not reach the
        hand-over unseen, owed check or not. Such a plan is only put back."""
        for plan, words in ((NEXT_PLAN, ()), (RISKY_PLAN, (DECLINED,))):
            self.reach("release", plan, *words)
            self.put("p.breaks.journal", "{}" + NL)
            stop, evidence, nxt = self.at((1, VERDICT_BROKEN))
            self.assertIn("release recorded ✓ · break check ✗ · verification ✗", evidence)
            self.assertEqual(f"Next: 8: an interrupted run of the break check left a file "
                             f"broken. Run {breaks_command(self.plan)} --restore.", nxt)
            self.assertEqual("none", stop)
            stop, _evidence, nxt = self.at((1, VERDICT_RUNNING))
            self.assertTrue(nxt.startswith("Next: 8: the break check is still running; "), nxt)
            self.assertEqual("none", stop)
        self.reach("packet", NEXT_PLAN)
        self.put("p.breaks.journal", "{}" + NL)
        stop, _evidence, nxt = self.at((1, VERDICT_BROKEN))
        self.assertTrue(nxt.startswith(f"Next: 8: an interrupted run of the break check left a "
                                       f"file broken. Run {breaks_command(self.plan)} "
                                       f"--restore. Out of order: "), nxt)
        self.assertEqual("none", stop)
        self.reach("release", NEXT_PLAN.replace("red pause: pause", "red pause: phased"))
        self.put("p.breaks.journal", "{}" + NL)
        self.assertEqual("phase", self.at((1, VERDICT_BROKEN))[0])

    def finding(self, verdict):
        """The `Next:` line for a journal nothing can put back: the
        instruction first, then the verdict, each once."""
        said = verdict[len("check-breaks: "):]
        if verdict == VERDICT_CHANGED:
            return (f"Next: 8: a finding for the human: a file the break check left broken was "
                    f"changed since. Stop and say so. {breaks_command(self.plan)} --restore "
                    f"--force writes the original back over that change; to keep the change, "
                    f"undo the break by hand and delete the journal. Which of the two is the "
                    f"human's to say. What check-breaks says: {said}")
        return (f"Next: 8: a finding for the human: the break check cannot use its journal. "
                f"Stop and say so. What check-breaks says: {said}")

    def test_a_journal_nothing_can_put_back_is_a_finding_for_the_human(self):
        """A file changed since it was broken, or a journal that cannot be
        read: what to do is the human's to say, owed check or not, and under
        `phased` too, where the files cannot tell a checkpoint from the middle
        of a phase."""
        for code, verdict, note in ((1, VERDICT_CHANGED, "a broken file was changed since"),
                                    (2, VERDICT_UNUSABLE, "a journal cannot be used")):
            for pause in ("pause", "skip", "phased"):
                for plan, words in ((RISKY_PLAN, ()), (NEXT_PLAN, ()), (RISKY_PLAN, (DECLINED,)),
                                    (NEXT_PLAN, (ASKED,))):
                    for upto in ("red" if pause == "skip" else "release", "verify"):
                        state = (note, pause, plan is RISKY_PLAN, words, upto)
                        self.reach(upto, plan.replace("red pause: pause", "red pause: " + pause),
                                   *words)
                        self.put("p.breaks.journal", "{}" + NL)
                        stop, evidence, nxt = self.at((code, verdict))
                        self.assertIn(" · break check ✗ · verification " +
                                      ("✓" if upto == "verify" else "✗"), evidence, state)
                        self.assertEqual(self.finding(verdict) + (
                            " Out of order: verification is already there." if upto == "verify"
                            else ""), nxt, state)
                        self.assertEqual("finding", stop, state)
                        self.assertRegex(nxt, STOPS_FOR_THE_HUMAN)
                        found = self.cp.next_step(self.plan)
                        self.assertIn(("break check", "no", note), found["evidence"], state)
        # Owed, the verdict is read with no journal on disk as well.
        self.reach("release", RISKY_PLAN)
        self.assertEqual("finding", self.at((1, VERDICT_CHANGED))[0])

    def test_the_plan_path_is_quoted_in_the_command(self):
        self.assertEqual(breaks_command("docs/my plans/p.md"),
                         self.cp._breaks_command("docs/my plans/p.md"))
        self.assertTrue(breaks_command("docs/my plans/p.md").endswith(' "docs/my plans/p.md"'))

    def test_any_other_verdict_on_a_plan_that_does_not_owe_it_stays_not_applicable(self):
        for verdict in ((1, VERDICT_OPEN), (1, VERDICT_NO_LIST), (0, VERDICT_CLEAN),
                        RuntimeError("no")):
            self.reach("release", NEXT_PLAN)
            self.put("p.breaks.journal", "{}" + NL)
            _stop, evidence, nxt = self.at(verdict)
            self.assertIn("release recorded ✓ · break check n/a · verification ✗", evidence)
            self.assertEqual("Next: 8: implement what the human released, then 8.3: run the "
                             "verification and save it to p.verify.log.", nxt)

    def test_a_plan_that_owes_nothing_and_left_no_journal_loads_nothing(self):
        loads = []
        stand_in = self.cp._load_breaks
        self.cp._load_breaks = lambda: loads.append(1) or stand_in()
        for name in (None, "p.breaks.txt"):
            self.reach("release", NEXT_PLAN)
            if name:
                self.put(name, "test: run" + NL)
            self.at()
        self.reach("release", RISKY_PLAN, DECLINED)
        self.at()
        self.assertEqual([], loads)
        self.assertEqual([], self.calls)

    def test_a_file_left_broken_is_put_back_first(self):
        for upto in ("release", "verify"):
            self.reach(upto, RISKY_PLAN)
            stop, _evidence, nxt = self.at((1, VERDICT_BROKEN))
            self.assertTrue(nxt.startswith(
                f"Next: 8: an interrupted run of the break check left a file broken. Run "
                f"{breaks_command(self.plan)} --restore, then the break check again."), nxt)
            self.assertEqual("none", stop)

    def test_at_a_phase_checkpoint_a_file_left_broken_is_only_put_back(self):
        """The check runs once no phase remains, so at a checkpoint the line
        says only the restore, owed check or not; once the verification is
        saved, an owed check is run again after it."""
        phased = {plan: plan.replace("red pause: pause", "red pause: phased")
                  for plan in (RISKY_PLAN, NEXT_PLAN)}
        only = f"Next: 8: an interrupted run of the break check left a file broken. Run " \
               f"{breaks_command(self.plan)} --restore."
        for plan in (RISKY_PLAN, NEXT_PLAN):
            self.reach("release", phased[plan])
            self.put("p.breaks.journal", "{}" + NL)
            stop, _evidence, nxt = self.at((1, VERDICT_BROKEN))
            self.assertEqual(only, nxt, plan is RISKY_PLAN)
            self.assertEqual("phase", stop)
        self.reach("verify", phased[RISKY_PLAN])
        stop, _evidence, nxt = self.at((1, VERDICT_BROKEN))
        self.assertTrue(nxt.startswith(only[:-1] + ", then the break check again. Out of "
                                                   "order: "), nxt)
        self.assertEqual("none", stop)
        self.reach("verify", phased[NEXT_PLAN])
        self.put("p.breaks.journal", "{}" + NL)
        self.assertTrue(self.at((1, VERDICT_BROKEN))[2].startswith(only + " Out of order: "))

    def test_after_the_verification_it_says_the_saved_one_may_not_hold(self):
        self.reach("verify", RISKY_PLAN)
        for verdict, note in (((1, VERDICT_NO_LIST), "missing"),
                              ((1, VERDICT_OPEN), "3 breaks: 2 noticed, 1 open (1 quiet). Not "
                                                  "every break is answered."),
                              ((2, "check-breaks: no repository root for p.md."),
                               "no repository root for p.md."),
                              (RuntimeError("it would not load"), "check-breaks could not run")):
            stop, evidence, nxt = self.at(verdict)
            self.assertIn("break check ✗ · verification ✓", evidence)
            self.assertEqual(
                f"Next: 8: the break check this plan owes has not finished ({note}). Run "
                f"{breaks_command(self.plan)} and do what it prints. {COVERED} If it adds a "
                f"test, run 8.3 again: the saved verification does not hold it. Out of order: "
                f"verification is already there.", nxt)
            self.assertEqual("none", stop)

    def test_a_check_breaks_that_exits_is_read_as_unverified_and_never_exits(self):
        """The stop hook loads this script and catches what an Exception
        catches; a Stop hook that exits 2 blocks, which would override the
        human. So an exit from the sibling ends here, as no verdict."""
        self.reach("verify", RISKY_PLAN)
        for verdict in (SystemExit(2), SystemExit("refused")):
            stop, evidence, nxt = self.at(verdict)
            self.assertIn("break check ✗ · verification ✓", evidence, verdict)
            self.assertIn("has not finished (check-breaks could not run).", nxt)
            self.assertEqual("none", stop)

    def test_every_break_answered_is_evidence_like_any_other(self):
        self.reach("release", RISKY_PLAN)
        stop, evidence, nxt = self.at((0, VERDICT_CLEAN))
        self.assertIn("release recorded ✓ · break check ✓ · verification ✗", evidence)
        self.assertEqual("Next: 8: implement what the human released, then 8.3: run the "
                         "verification and save it to p.verify.log.", nxt)
        self.reach("packet", RISKY_PLAN)
        self.assertEqual(("done", "Next: done: every step left its evidence, the packet "
                                  "included."), self.at((0, VERDICT_CLEAN))[::2])

    def test_not_owed_it_is_not_applicable_for_its_reason_and_never_run(self):
        self.reach("release", RISKY_PLAN, DECLINED)
        _stop, evidence, nxt = self.at()
        self.assertIn("release recorded ✓ · break check n/a · verification ✗", evidence)
        self.assertEqual("Next: 8: implement what the human released, then 8.3: run the "
                         "verification and save it to p.verify.log.", nxt)
        found = self.cp.next_step(self.plan)
        self.assertIn(("break check", "n/a", "the human declined it"), found["evidence"])
        self.assertEqual([], self.calls)

    def test_a_word_makes_an_ordinary_plan_owe_it(self):
        self.reach("release", NEXT_PLAN, ASKED)
        stop, evidence, nxt = self.at((1, VERDICT_NO_LIST))
        self.assertIn("break check ✗", evidence)
        self.assertTrue(nxt.startswith("Next: 8: implement what the human released, then the "
                                       "break check, then 8.3:"), nxt)
        self.assertEqual("none", stop)

    def test_each_file_of_it_shows_the_item_and_an_empty_record_does_not(self):
        """A run creates the record before it has a result, so the file alone
        is no record: a line it can read is."""
        for name, text, shown in (("p.breaks.txt", "test: run" + NL, True),
                                  ("p.breaks.journal", "{}" + NL, True),
                                  ("p.breaks.log", '{"n": 1, "outcome": "quiet"}' + NL, True),
                                  ("p.breaks.log", "", False),
                                  ("p.breaks.log", '{"n": 1, "outc' + NL, False)):
            self.reach("release", NEXT_PLAN)
            self.put(name, text)
            self.verdict = (1, VERDICT_OPEN)
            found = self.cp.next_step(self.plan)
            item = [e for e in found["evidence"] if e[0] == "break check"]
            self.assertEqual([("break check", "n/a", "this plan is not marked high-risk")]
                             if shown else [], item, (name, text))
        # Only the journal asks for a verdict on a plan that does not owe it.
        self.assertEqual([[self.plan, "--verify"]], self.calls)

    def test_it_only_ever_asks_for_the_verdict(self):
        for upto in ("approval", "release", "verify", "packet"):
            self.reach(upto, RISKY_PLAN)
            self.at((1, VERDICT_OPEN))
        self.assertEqual([[self.plan, "--verify"]] * 4, self.calls)

    # ------------------------------------------------- after the hand-over
    MOVED_DONE = ("Next: done: every step left its evidence, the packet included. The code the "
                  "breaks were made in has changed since they were answered. If that was before the "
                  "hand-over, run the break check again: ")

    def packet(self, *revisions):
        self.put("p.packet.md", "Business requirement: allow the lower amount" + NL
                 + "".join(f'Approved plan: plan: p.md@{r}' + NL for r in revisions))

    def approved(self, plan):
        return self.cp.plan_revision(self.cp.strip_fences(plan))

    def test_a_change_handed_over_stays_done_when_its_lines_move_on(self):
        """Seen from another branch, or after later work on the same lines, a
        finished change read `the break check this plan owes has not finished`,
        with the stop `none`: the resume note would have said so, and the stop
        hook would have sent an agent back to it."""
        rev = self.approved(RISKY_PLAN)
        self.reach("packet", RISKY_PLAN)
        self.packet(rev)
        stop, evidence, nxt = self.at((1, VERDICT_MOVED))
        self.assertIn(" · break check ✓ · ", evidence)
        # Nothing on disk says whether the code moved before the hand-over or
        # after it, so the line says what to do in the one case that owes work.
        self.assertEqual(self.MOVED_DONE + breaks_command(self.plan) + ".", nxt)
        self.assertEqual("done", stop)
        self.assertTrue(self.cp.next_step(self.plan)["done"])

    def test_only_a_packet_that_names_the_revision_and_only_moved_code_does_that(self):
        rev = self.approved(RISKY_PLAN)
        unfinished = "Next: 8: the break check this plan owes has not finished ("
        # Still open for another reason, though the packet names the revision.
        self.reach("packet", RISKY_PLAN)
        self.packet(rev)
        for verdict in (VERDICT_OPEN, VERDICT_NO_LIST):
            stop, evidence, nxt = self.at((1, verdict))
            self.assertIn("break check ✗", evidence)
            self.assertTrue(nxt.startswith(unfinished), nxt)
            self.assertEqual("none", stop)
        # A journal beside the plan is never read past.
        self.assertEqual("none", self.at((1, VERDICT_BROKEN))[0])
        self.assertEqual("finding", self.at((1, VERDICT_CHANGED))[0])
        self.assertEqual("finding", self.at((2, VERDICT_UNUSABLE))[0])
        # The code moved, and no packet hands this revision over.
        for upto, revisions in (("verify", None), ("pins-after", None), ("packet", ()),
                                ("packet", ("0123456789ab",))):
            self.reach(upto, RISKY_PLAN)
            if revisions is not None:
                self.packet(*revisions)
            stop, evidence, nxt = self.at((1, VERDICT_MOVED))
            self.assertIn("break check ✗", evidence, (upto, revisions))
            self.assertTrue(nxt.startswith(unfinished), nxt)
            self.assertEqual("none", stop)

    def amended(self):
        """A risky change handed over, then amended and the amendment approved.
        (the first revision, the second)"""
        old = self.approved(RISKY_PLAN)
        self.reach("packet", RISKY_PLAN)
        self.packet(old)
        plan = with_amendment(RISKY_PLAN.replace("500 pass", "500 and fewer pass"),
                              "- A1. Old: 500 pass. New: 500 and fewer pass.")
        new = self.approved(plan)
        self.put("p.md", plan + INTENDED)
        with open(self.dir / "p.approval.log", "a", encoding="utf-8", newline=NL) as fh:
            fh.write(f'Approved by: "approve" (typed at the gate); plan: p.md@{new}; '
                     f'gate-token: {self.cp.gate_token(new)}' + NL)
        return old, new

    def test_an_amendment_after_the_packet_comes_before_its_break_check(self):
        """The break check cannot be what is next while the amendment may not
        be built: its own lines are not in the list yet."""
        old, new = self.amended()
        for verdict in ((0, VERDICT_CLEAN), (1, VERDICT_MOVED), (1, VERDICT_OPEN)):
            stop, evidence, nxt = self.at(verdict)
            self.assertTrue(evidence.endswith(f" · packet ✗ (names revision {old})"),
                            evidence)
            self.assertTrue(nxt.startswith(
                f"Next: 8: p.packet.md names revision {old} and not {new}, the one now approved. "
                f"Unless it is done already, build what the amendment changes and run 8.3 again. A "
                f"test it adds, or whose expectation it changes, comes first: 7.5–7.11, then stop "
                f"at the 7.12 pause again. Before 8.3, list a break for each line of logic it "
                f"writes, run {breaks_command(self.plan)} and do what it prints. Then 9: the review "
                f"packet (9.3"), nxt)
            # The files of the finished change are not there too early.
            self.assertNotIn("Out of order", nxt)
            self.assertEqual("pause", stop)
        # What a run left behind is still said first.
        self.assertEqual("finding", self.at((1, VERDICT_CHANGED))[0])
        self.assertIn("left a file broken", self.at((1, VERDICT_BROKEN))[2])
        self.assertIn("is still running", self.at((1, VERDICT_RUNNING))[2])

    def test_a_phased_plan_amended_after_its_packet_is_never_the_agents_to_carry_on(self):
        """With the check owed, the amendment comes before it, and that took
        the stop from `phase` to `none` with the verification not saved, a
        checkpoint by any reading."""
        phase = "red pause: phased"
        old = self.approved(RISKY_PLAN.replace("red pause: pause", phase))
        self.reach("packet", RISKY_PLAN.replace("red pause: pause", phase))
        self.packet(old)
        plan = with_amendment(RISKY_PLAN.replace("500 pass", "500 and fewer pass").replace(
            "red pause: pause", phase), "- A1. Old: 500 pass. New: 500 and fewer pass.")
        new = self.approved(plan)
        self.put("p.md", plan + INTENDED)
        with open(self.dir / "p.approval.log", "a", encoding="utf-8", newline=NL) as fh:
            fh.write(f'Approved by: "approve" (typed at the gate); plan: p.md@{new}; '
                     f'gate-token: {self.cp.gate_token(new)}' + NL)
        verdicts = ((0, VERDICT_CLEAN), (1, VERDICT_MOVED), (1, VERDICT_OPEN),
                    (1, VERDICT_BROKEN), (1, VERDICT_RUNNING))
        for verdict in verdicts:
            self.assertEqual("phase", self.at(verdict)[0], verdict)
        os.remove(self.dir / "p.verify.log")
        for verdict in verdicts:
            self.assertEqual("phase", self.at(verdict)[0], verdict)
        self.assertEqual("finding", self.at((1, VERDICT_CHANGED))[0])

    # ------------------------------------------------------------ the walk
    def test_stop_and_next_agree_in_every_state(self):
        """The stop hook sends an agent back to work when `stop` is `none`,
        and once overrode the human because two outputs disagreed in one
        state. So no `Next:` that stops for the human comes with `none`, and
        under `phased`, between the release and a saved verification, the
        stop is `phase` whatever the break check says, unless it is a finding
        for the human, which stops as one."""
        journals = {"journal-broken": (1, VERDICT_BROKEN), "journal-running": (1, VERDICT_RUNNING),
                    "journal-changed": (1, VERDICT_CHANGED),
                    "journal-unusable": (2, VERDICT_UNUSABLE)}
        findings = {"changed since", "unusable", "not owed, changed since",
                    "declined, unusable"}
        variants = (("no item", NEXT_PLAN, (), None),
                    ("n/a, a list left", NEXT_PLAN, (), "list"),
                    ("n/a, declined", RISKY_PLAN, (DECLINED,), None),
                    ("not owed, broken", NEXT_PLAN, (), "journal-broken"),
                    ("declined, running", RISKY_PLAN, (DECLINED,), "journal-running"),
                    ("not owed, changed since", NEXT_PLAN, (), "journal-changed"),
                    ("declined, unusable", RISKY_PLAN, (DECLINED,), "journal-unusable"),
                    ("asked", NEXT_PLAN, (ASKED,), None),
                    ("missing", RISKY_PLAN, (), (1, VERDICT_NO_LIST)),
                    ("open", RISKY_PLAN, (), (1, VERDICT_OPEN)),
                    ("moved", RISKY_PLAN, (), (1, VERDICT_MOVED)),
                    ("running", RISKY_PLAN, (), (1, VERDICT_RUNNING)),
                    ("broken", RISKY_PLAN, (), (1, VERDICT_BROKEN)),
                    ("changed since", RISKY_PLAN, (), (1, VERDICT_CHANGED)),
                    ("unusable", RISKY_PLAN, (), (2, VERDICT_UNUSABLE)),
                    ("answered", RISKY_PLAN, (), (0, VERDICT_CLEAN)))
        # Before the release, after it, after the verification, and with the
        # packet saved. A plan that skips the pause has no records before it.
        points = {"pause": ("intended", "release", "verify", "packet"),
                  "skip": ("red", "verify", "packet"),
                  "phased": ("intended", "release", "verify", "packet")}
        seen = set()
        for pause, uptos in points.items():
            for upto in uptos:
                for label, plan, words, verdict in variants:
                    plan = plan.replace("red pause: pause", "red pause: " + pause)
                    self.reach(upto, plan, *words)
                    if verdict == "list":
                        self.put("p.breaks.txt", "test: run" + NL)
                        verdict = None
                    elif verdict in journals:
                        self.put("p.breaks.journal", "{}" + NL)
                        verdict = journals[verdict]
                    if label == "asked":
                        verdict = (1, VERDICT_NO_LIST)
                    stop, evidence, nxt = self.at(verdict)
                    state = (pause, upto, label, stop)
                    seen.add((stop, label, pause))
                    if STOPS_FOR_THE_HUMAN.search(nxt):
                        self.assertNotEqual("none", stop, (state, nxt))
                    if pause == "phased" and upto == "release":
                        self.assertEqual("finding" if label in findings else "phase", stop,
                                         (state, nxt))
                    first = next((cell for cell in evidence[len("Evidence: "):].split(" · ")
                                  if "✗" in cell), "")
                    if first == "break check ✗" and label in findings:
                        self.assertEqual("finding", stop, (state, nxt))
                    elif first == "break check ✗" and not (pause == "phased"
                                                           and upto == "release"):
                        self.assertEqual("none", stop, (state, nxt))
                    self.assertEqual(label != "no item", "break check" in evidence, state)
        seen = {(stop, label) for stop, label, _pause in seen} | seen
        self.assertIn(("phase", "missing"), seen)
        self.assertIn(("none", "running"), seen)
        self.assertIn(("pause", "broken"), seen)
        self.assertIn(("done", "answered"), seen)
        self.assertIn(("none", "not owed, broken"), seen)
        self.assertIn(("phase", "declined, running"), seen)
        for label in findings:
            for pause in points:
                self.assertIn(("finding", label, pause), seen)


class PacketRevisionTests(unittest.TestCase):

    def test_a_packet_nobody_can_read_says_nothing_of_its_revision(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(d), True)
        plan = str(d / "p.md")
        cp = load_checker("check_plan_packet")
        self.assertIsNone(cp.packet_revision(plan))
        (d / "p.packet.md").write_text("Approval: 0123456789ab", encoding="utf-8")
        (d / "p.approval.log").write_text('Approved by: "ok"; plan: p.md@0123456789ab' + NL,
                                          encoding="utf-8")
        self.assertEqual("0123456789ab", cp.packet_revision(plan))
        real = cp._slurp
        cp._slurp = lambda path: None if path.endswith(".packet.md") else real(path)
        self.assertEqual("", cp.packet_revision(plan))


class BreakCheckEndToEndTests(unittest.TestCase):
    """The same, with `--next` run as a command and the real check-breaks
    reading the files, in a git work tree: no list yet, a file left broken,
    and every break answered by a real run."""

    STEPS = NextStepTests.STEPS
    run_plan = NextStepTests.run_plan
    put = NextStepTests.put
    approve = NextStepTests.approve
    reach = NextStepTests.reach
    next = NextStepTests.next
    stop = NextStepTests.stop

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        git_init(self, self.dir)

    def test_a_high_risk_plan_with_no_list_is_sent_to_write_one(self):
        self.reach("release", RISKY_PLAN)
        before = {p.name: p.read_bytes() for p in self.dir.iterdir() if p.is_file()}
        r, evidence, nxt = self.next()
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("release recorded ✓ · break check ✗ · verification ✗", evidence)
        self.assertEqual(
            "Next: 8: implement what the human released, then the break check, then 8.3: run the "
            "verification and save it to p.verify.log. The break check: once the tests are green, "
            f"run {breaks_command()} and do what it prints. {COVERED} A run can take ten minutes: "
            "give the call that long, or run it in the background.", nxt)
        self.assertEqual("none", self.stop())
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.dir.iterdir()
                                  if p.is_file()})

    def test_outside_a_work_tree_the_refusal_is_a_note(self):
        """check-breaks breaks no file outside a work tree and says so; --next
        reads that as an unfinished check and runs to its two lines."""
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        try:
            inside = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"],
                                    capture_output=True, cwd=str(self.dir), timeout=30)
        except (OSError, subprocess.SubprocessError):
            inside = None
        if inside is not None and inside.returncode == 0:
            self.skipTest("the temporary folder lies inside a git work tree")
        self.reach("verify", RISKY_PLAN)
        r, evidence, nxt = self.next()
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("break check ✗ · verification ✓", evidence)
        # What check-breaks says there is its own; that it is no verdict is not.
        self.assertTrue(nxt.startswith("Next: 8: the break check this plan owes has not "
                                       "finished ("), nxt)
        self.assertNotIn("(missing)", nxt)
        self.assertEqual("none", self.stop())

    def breaks(self, *args):
        """The real check-breaks, run on the plan as the agent would."""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env.pop("CLAUDE_PROJECT_DIR", None)
        return subprocess.run([sys.executable, str(Path(SCRIPT).parent / "check-breaks.py"),
                               "p.md", *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=180, env=env, cwd=str(self.dir))

    def held(self):
        return (self.dir / "src" / "rule.txt").read_bytes()

    def test_a_file_left_broken_is_named_and_left_alone(self):
        self.reach("verify", RISKY_PLAN)
        journal = leave_journal(self.dir, RULE_BROKEN)
        _r, evidence, nxt = self.next()
        self.assertIn("break check ✗ · verification ✓", evidence)
        self.assertTrue(nxt.startswith(
            f"Next: 8: an interrupted run of the break check left a file broken. Run "
            f"{breaks_command()} --restore, then the break check again."), nxt)
        self.assertEqual("none", self.stop())
        self.assertEqual(journal, (self.dir / "p.breaks.journal").read_bytes())
        self.assertEqual(RULE_BROKEN, self.held())

    def test_a_file_left_broken_on_a_plan_that_does_not_owe_it_is_flagged(self):
        self.reach("packet", NEXT_PLAN)
        leave_journal(self.dir, RULE_BROKEN)
        r, evidence, nxt = self.next()
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("release recorded ✓ · break check ✗ · verification ✓", evidence)
        self.assertTrue(nxt.startswith(
            f"Next: 8: an interrupted run of the break check left a file broken. Run "
            f"{breaks_command()} --restore. Out of order: "), nxt)
        self.assertEqual("none", self.stop())
        # What the line names is what clears it.
        restored = self.breaks("--restore")
        self.assertEqual(0, restored.returncode, restored.stdout + restored.stderr)
        self.assertEqual(RULE_ORIGINAL, self.held())
        self.assertEqual("done", self.stop())

    def changed_since(self, upto, plan):
        """A file that someone changed while break 1 was in it: what `--next`
        prints, with neither script having written anything."""
        self.reach(upto, plan)
        journal = leave_journal(self.dir, RULE_CHANGED)
        _r, evidence, nxt = self.next()
        self.assertIn("break check ✗ · verification ✓", evidence)
        self.assertTrue(nxt.startswith(
            f"Next: 8: a finding for the human: a file the break check left broken was changed "
            f"since. Stop and say so. {breaks_command()} --restore --force writes the "
            f"original back over that change; to keep the change, undo the break by "
            f"hand and delete the journal. Which of the two is the human's to say. What "
            f"check-breaks says: a file left broken was changed since: `src/rule.txt`, left "
            f"broken by break 1, "), nxt)
        self.assertEqual(1, nxt.count("so nothing has put it back"), nxt)
        self.assertNotIn("--restore, then", nxt)
        self.assertRegex(nxt, STOPS_FOR_THE_HUMAN)
        self.assertEqual("finding", self.stop())
        self.assertEqual(journal, (self.dir / "p.breaks.journal").read_bytes())
        self.assertEqual(RULE_CHANGED, self.held())
        return journal

    def test_a_file_changed_while_it_was_broken_stops_for_the_human(self):
        """It read as a plain interruption: `--next` named `--restore`, the
        restore refused and named `--force`, and `--next` named `--restore`
        again, with a stop hook sending the agent back to work."""
        journal = self.changed_since("verify", RISKY_PLAN)
        built = self.run_plan("p.md", "--as-built").stdout
        self.assertIn("check-plan: the break check this plan owes is not finished (a file left "
                      "broken was changed since: `src/rule.txt`, left broken by break 1, ", built)
        self.assertIn("The human has to settle it: say so before the hand-over.", built)
        # The plain restore refuses, says what forcing it discards, and writes nothing.
        refused = self.breaks("--restore")
        self.assertEqual(2, refused.returncode, refused.stdout + refused.stderr)
        self.assertIn("discards whatever was written to the file", refused.stdout)
        self.assertIn("Ask the human before running it.", refused.stdout)
        self.assertEqual(journal, (self.dir / "p.breaks.journal").read_bytes())
        self.assertEqual(RULE_CHANGED, self.held())
        self.assertEqual("finding", self.stop())

    def test_a_file_changed_while_it_was_broken_stops_on_a_plan_that_owes_nothing(self):
        self.changed_since("packet", NEXT_PLAN)
        built = self.run_plan("p.md", "--as-built").stdout
        self.assertIn("check-plan: the break check left work behind (a file left broken was "
                      "changed since: `src/rule.txt`, left broken by break 1, ", built)
        self.assertIn("The human has to settle it: say so before the hand-over.", built)
        # The human's decision, once taken, is what ends it.
        forced = self.breaks("--restore", "--force")
        self.assertEqual(0, forced.returncode, forced.stdout + forced.stderr)
        self.assertEqual(RULE_ORIGINAL, self.held())
        self.assertEqual("done", self.stop())

    def unusable(self, upto, plan):
        """A journal no run wrote: `--next` stops for the human and nothing
        is written, on a plan that owes the check or not."""
        self.reach(upto, plan)
        self.put("p.breaks.journal", '{"n": 1}' + NL)
        _r, evidence, nxt = self.next()
        self.assertIn("break check ✗ · verification ✓", evidence)
        self.assertTrue(nxt.startswith(
            "Next: 8: a finding for the human: the break check cannot use its journal. Stop "
            "and say so. What check-breaks says: a journal cannot be used: "), nxt)
        self.assertEqual(1, nxt.count("nothing was written"), nxt)
        self.assertNotIn("--restore", nxt)
        self.assertRegex(nxt, STOPS_FOR_THE_HUMAN)
        self.assertEqual("finding", self.stop())
        refused = self.breaks("--restore")
        self.assertEqual(2, refused.returncode, refused.stdout + refused.stderr)
        self.assertEqual('{"n": 1}' + NL, (self.dir / "p.breaks.journal").read_text(
            encoding="utf-8"))

    def test_a_deep_plan_and_file_get_the_whole_verdict(self):
        """A plan at a dated path and a file several folders deep: `--next`
        and `--as-built` quote the verdict whole, the journal's path
        included. What they quote is what the stand-ins the other tests use
        say, in the real script's words."""
        stem = DEEP_JOURNAL[:-len(".breaks.journal")]
        plan, rel = stem + ".md", "src/api/notes/validation/rules/note_length_rule.cs"
        self.reach("verify", RISKY_PLAN)
        for path in list(self.dir.glob("p.*")):
            target = self.dir / (stem + path.name[1:])
            target.parent.mkdir(parents=True, exist_ok=True)
            path.rename(target)
        journal = leave_journal(self.dir, RULE_CHANGED, stem, rel)
        changed = VERDICT_CHANGED.replace("break 4", "break 1")[len("check-breaks: "):]
        self.assertGreater(len(changed), 170)
        r = self.run_plan(plan, "--next")
        nxt = [l for l in r.stdout.split(NL) if l.startswith("Next: ")]
        self.assertEqual(1, len(nxt), r.stdout + r.stderr)
        self.assertEqual(
            f"Next: 8: a finding for the human: a file the break check left broken was changed "
            f"since. Stop and say so. {breaks_command(plan)} --restore --force writes the "
            f"original back over that change; to keep the change, undo the break by hand and "
            f"delete the journal. Which of the two is the human's to say. What check-breaks "
            f"says: {changed} Out of order: verification is already there.", nxt[0])
        self.assertNotIn("…", r.stdout)
        built = self.run_plan(plan, "--as-built").stdout
        self.assertIn(f"check-plan: the break check this plan owes is not finished "
                      f"({changed[:-1]}). The human has to settle it: say so before the "
                      f"hand-over.", built)
        self.assertNotIn("…", built)
        # A journal that does not hold the bytes its hash names: the other.
        data = json.loads(journal.decode("utf-8"))
        data["original_sha256"] = "0" * 64
        (self.dir / DEEP_JOURNAL).write_text(json.dumps(data), encoding="utf-8")
        unusable = VERDICT_UNUSABLE[len("check-breaks: "):]
        self.assertGreater(len(unusable), 170)
        r = self.run_plan(plan, "--next")
        self.assertIn(f"Stop and say so. What check-breaks says: {unusable}", r.stdout)
        self.assertNotIn("…", r.stdout)

    def test_a_journal_that_cannot_be_used_stops_for_the_human(self):
        self.unusable("verify", RISKY_PLAN)

    def test_a_journal_that_cannot_be_used_stops_on_a_plan_that_owes_nothing(self):
        self.unusable("packet", NEXT_PLAN)

    def test_a_real_run_that_answers_every_break_is_evidence(self):
        self.reach("release", RISKY_PLAN)
        (self.dir / "src").mkdir()
        self.put("src/rule.txt", "limit = 500" + NL)
        self.put("check_rule.py", NL.join([
            "import sys",
            "kept = 'limit = 500' in open('src/rule.txt', encoding='utf-8').read()",
            "print(('  Passed ' if kept else '  Failed ') + "
            "'Shop.Tests.a_tests.rejects_note_over_500 [3 ms]')",
            "sys.exit(0 if kept else 1)", ""]))
        fence = "`" * 3
        self.put("p.breaks.txt", NL.join([
            "shell: " + ("cmd" if os.name == "nt" else "sh"),
            f'test: "{sys.executable}" check_rule.py', "",
            "## 1. a note of 500 characters is the limit",
            "file: src/rule.txt", "as written:", fence, "limit = 500", fence,
            "broken:", fence, "limit = 501", fence, ""]))
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        env.pop("CLAUDE_PROJECT_DIR", None)
        ran = subprocess.run([sys.executable, str(Path(SCRIPT).parent / "check-breaks.py"),
                              "p.md"], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=180, env=env, cwd=str(self.dir))
        self.assertEqual(0, ran.returncode, ran.stdout + ran.stderr)
        r, evidence, nxt = self.next()
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("release recorded ✓ · break check ✓ · verification ✗", evidence)
        self.assertEqual("Next: 8: implement what the human released, then 8.3: run the "
                         "verification and save it to p.verify.log.", nxt)
        self.assertEqual("limit = 500" + NL, (self.dir / "src" / "rule.txt").read_text(
            encoding="utf-8"))


class BreakCheckAsBuiltTests(unittest.TestCase):
    """`--as-built` asks for the check's results where the human reads what
    was built, since the tests it adds were written without asking them, and
    says when the check a plan owes is not finished. Its exit code does not
    change."""

    put = AsBuiltTests.put
    ask = AsBuiltTests.ask

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        git_init(self, self.dir)

    def block(self, plan, log=None):
        self.put("p.md", plan)
        if log is not None:
            self.put("p.approval.log", log)
        r = self.ask("p.md", "--as-built")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return r.stdout.split(NL)

    def test_an_ordinary_plan_is_not_asked_about_it(self):
        lines = self.block(LANE_PLAN)
        self.assertNotIn("break check", NL.join(lines).lower())
        self.assertEqual("check-plan: as built. Nothing is written for this change yet.", lines[0])

    def test_a_plan_that_owes_it_asks_for_the_results_and_says_it_is_not_finished(self):
        lines = self.block(RISKY_LANE)
        self.assertEqual(["check-plan: the break check this plan owes is not finished (no list "
                          f"of breaks yet). Run {breaks_command()} and do what it prints, before "
                          "the hand-over.", "",
                          "check-plan: as built. Nothing is written for this change yet."],
                         lines[:3])
        at = lines.index("What belongs in the block:")
        self.assertTrue(lines[at + 1].startswith("- One bullet per area"), lines[at + 1])
        self.assertEqual(BREAK_BULLET, lines[at + 2])
        self.assertEqual(1, lines.count(BREAK_BULLET))

    def test_the_word_decides_as_it_does_at_the_gate(self):
        lines = self.block(RISKY_LANE, DECLINED + NL)
        self.assertNotIn("break check", NL.join(lines).lower())
        lines = self.block(LANE_PLAN, ASKED + NL)
        self.assertIn(BREAK_BULLET, lines)
        self.assertTrue(lines[0].startswith("check-plan: the break check this plan owes is not "
                                            "finished ("), lines[0])

    def test_a_file_left_broken_is_the_reason_given(self):
        leave_journal(self.dir, RULE_BROKEN)
        lines = self.block(RISKY_LANE)
        self.assertEqual("check-plan: the break check this plan owes is not finished (a file is "
                         "still broken: an interrupted run left p.breaks.journal. Run "
                         f"`--restore`, then this again). Run {breaks_command()} --restore, then "
                         f"{breaks_command()}, before the hand-over.", lines[0])

    def test_a_file_left_broken_on_a_plan_that_does_not_owe_it_is_work_left_behind(self):
        leave_journal(self.dir, RULE_BROKEN)
        for log in (None, DECLINED + NL):
            lines = self.block(LANE_PLAN if log is None else RISKY_LANE, log)
            self.assertEqual(["check-plan: the break check left work behind (a file is still "
                              "broken: an interrupted run left p.breaks.journal. Run "
                              f"`--restore`, then this again). Run {breaks_command()} --restore "
                              "before the hand-over.", "",
                              "check-plan: as built. Nothing is written for this change yet."],
                             lines[:3])
            self.assertNotIn(BREAK_BULLET, lines)

    # ------------------------------------------------------------ in process
    def built(self, plan, verdict, log=None, verified=False, recorded=False, journal=False):
        """`as_built_lines` with check-breaks standing in for `verdict`."""
        cp = load_checker("check_plan_break_as_built_then")
        real = cp._load_breaks()
        code, said = verdict
        cp._load_breaks = lambda: types.SimpleNamespace(
            main=lambda argv: print(said) or code, read_record=real.read_record)
        for name in ("p.verify.log", "p.breaks.log", "p.breaks.journal", "p.approval.log"):
            (self.dir / name).unlink(missing_ok=True)
        self.put("p.md", plan)
        if log is not None:
            self.put("p.approval.log", log)
        if verified:
            self.put("p.verify.log", "build: ok" + NL + NEW_GREEN)
        if recorded:
            self.put("p.breaks.log", '{"n": 1, "outcome": "noticed"}' + NL)
        if journal:
            self.put("p.breaks.journal", "{}" + NL)
        plan_file = str(self.dir / "p.md")
        return cp.as_built_lines(plan_file, cp.strip_fences(plan), ""), plan_file

    def test_each_line_says_what_to_do_before_the_hand_over(self):
        owes, left = ("check-plan: the break check this plan owes is not finished",
                      "check-plan: the break check left work behind")
        for plan, log, journal, verdict, lead, what, then in (
                (RISKY_LANE, None, False, (1, VERDICT_NO_LIST), owes, "no list of breaks yet",
                 "Run {c} and do what it prints, before the hand-over."),
                (RISKY_LANE, None, False, (1, VERDICT_OPEN), owes,
                 "3 breaks: 2 noticed, 1 open (1 quiet). Not every break is answered",
                 "Run {c} and do what it prints, before the hand-over."),
                (RISKY_LANE, None, False, (2, "check-breaks: no repository root for p.md."), owes,
                 "no repository root for p.md",
                 "Run {c} and do what it prints, before the hand-over."),
                (RISKY_LANE, None, False, (1, VERDICT_RUNNING), owes,
                 VERDICT_RUNNING[len("check-breaks: "):-1], "Let it end before the hand-over."),
                (LANE_PLAN, None, True, (1, VERDICT_RUNNING), left,
                 VERDICT_RUNNING[len("check-breaks: "):-1], "Let it end before the hand-over."),
                (RISKY_LANE, None, True, (1, VERDICT_BROKEN), owes,
                 VERDICT_BROKEN[len("check-breaks: "):-1],
                 "Run {c} --restore, then {c}, before the hand-over."),
                (RISKY_LANE, DECLINED + NL, True, (1, VERDICT_BROKEN), left,
                 VERDICT_BROKEN[len("check-breaks: "):-1], "Run {c} --restore before the hand-over."),
                (RISKY_LANE, None, True, (1, VERDICT_CHANGED), owes,
                 VERDICT_CHANGED[len("check-breaks: "):-1],
                 "The human has to settle it: say so before the hand-over."),
                (LANE_PLAN, None, True, (1, VERDICT_CHANGED), left,
                 VERDICT_CHANGED[len("check-breaks: "):-1],
                 "The human has to settle it: say so before the hand-over."),
                (RISKY_LANE, None, True, (2, VERDICT_UNUSABLE), owes,
                 VERDICT_UNUSABLE[len("check-breaks: "):-1],
                 "The human has to settle it: say so before the hand-over."),
                (LANE_PLAN, None, True, (2, VERDICT_UNUSABLE), left,
                 VERDICT_UNUSABLE[len("check-breaks: "):-1],
                 "The human has to settle it: say so before the hand-over.")):
            lines, plan_file = self.built(plan, verdict, log, journal=journal)
            then = then.replace("{c}", breaks_command(plan_file))
            self.assertEqual([f"{lead} ({what}). {then}", ""], lines[:2], (verdict, journal))

    def test_at_a_phase_checkpoint_it_asks_for_nothing_the_check_has_not_done(self):
        """Under `phased` with no verification saved, the check has not run,
        by design: neither its absence nor its results is asked about. Once
        results are recorded the bullet asks for them; a journal is always
        named."""
        phased = RISKY_LANE.replace("red pause: skip", "red pause: phased")
        self.assertNotEqual(RISKY_LANE, phased)
        for verdict in ((1, VERDICT_NO_LIST), (1, VERDICT_OPEN)):
            lines, _plan = self.built(phased, verdict)
            self.assertNotIn("check-plan: the break check", NL.join(lines), verdict)
            self.assertNotIn(BREAK_BULLET, lines, verdict)
        lines, _plan = self.built(phased, (1, VERDICT_OPEN), recorded=True)
        self.assertIn(BREAK_BULLET, lines)
        self.assertNotIn("check-plan: the break check", NL.join(lines))
        lines, _plan = self.built(phased, (1, VERDICT_NO_LIST), verified=True)
        self.assertTrue(lines[0].startswith("check-plan: the break check this plan owes is not "
                                            "finished (no list of breaks yet)."), lines[0])
        self.assertIn(BREAK_BULLET, lines)
        # The human reads the code at the checkpoint, so what a run left is
        # dealt with before the agent stops there, not at the hand-over.
        settle = "The human has to settle it: say so "
        for verdict, then, after in (
                ((1, VERDICT_BROKEN), "Run {c} --restore before you stop.",
                 "Run {c} --restore before the hand-over."),
                ((1, VERDICT_RUNNING), "Let it end before you stop.",
                 "Let it end before the hand-over."),
                ((1, VERDICT_CHANGED), settle + "when you stop.", settle + "before the hand-over."),
                ((2, VERDICT_UNUSABLE), settle + "when you stop.",
                 settle + "before the hand-over.")):
            for plan, log, lead in ((phased, None, "this plan owes is not finished ("),
                                    (phased, DECLINED + NL, "left work behind (")):
                lines, plan_file = self.built(plan, verdict, log, journal=True)
                self.assertTrue(lines[0].startswith("check-plan: the break check " + lead),
                                (verdict, log, lines[0]))
                self.assertTrue(lines[0].endswith(
                    "). " + then.replace("{c}", breaks_command(plan_file))), (verdict, log, lines[0]))
                self.assertNotIn(BREAK_BULLET, lines, (verdict, log))
            # Past the last checkpoint, verification saved, it is the hand-over again.
            lines, plan_file = self.built(phased, verdict, DECLINED + NL, journal=True,
                                          verified=True)
            self.assertTrue(lines[0].endswith(
                "). " + after.replace("{c}", breaks_command(plan_file))), (verdict, lines[0]))

    def test_at_a_phase_checkpoint_a_file_left_broken_is_only_put_back(self):
        phased = RISKY_LANE.replace("red pause: skip", "red pause: phased")
        for log, lead in ((None, "this plan owes is not finished"),
                          (DECLINED + NL, "left work behind")):
            lines, plan = self.built(phased, (1, VERDICT_BROKEN), log, journal=True)
            self.assertEqual(f"check-plan: the break check {lead} ("
                             f"{VERDICT_BROKEN[len('check-breaks: '):-1]}). Run "
                             f"{breaks_command(plan)} --restore before you stop.", lines[0],
                             log)
        lines, plan = self.built(phased, (1, VERDICT_BROKEN), journal=True, verified=True)
        self.assertTrue(lines[0].endswith(f"Run {breaks_command(plan)} --restore, then "
                                          f"{breaks_command(plan)}, before the hand-over."),
                        lines[0])

    def test_at_a_phase_checkpoint_a_run_in_progress_is_named(self):
        """A run in progress breaks files in the tree while the human reads
        the code at the checkpoint, so on a plan that owes the check it is
        named there whether or not a journal exists at that instant."""
        phased = RISKY_LANE.replace("red pause: skip", "red pause: phased")
        lines, _plan = self.built(phased, (1, VERDICT_RUNNING))
        self.assertFalse((self.dir / "p.breaks.journal").exists())
        self.assertEqual("check-plan: the break check this plan owes is not finished ("
                         + VERDICT_RUNNING[len("check-breaks: "):-1]
                         + "). Let it end before you stop.", lines[0])
        self.assertNotIn(BREAK_BULLET, lines)

    def test_a_record_asks_for_the_results_even_when_nothing_is_owed(self):
        for text, asked in (('{"n": 1, "outcome": "noticed"}' + NL, True),
                            ("", False),
                            ('{"n": 1, "outc' + NL, False)):
            self.put("p.breaks.log", text)
            lines = self.block(LANE_PLAN)
            self.assertEqual(asked, BREAK_BULLET in lines, text)
            self.assertFalse(lines[0].startswith("check-plan: the break check"), lines[0])

    def test_a_finished_check_asks_for_the_results_and_warns_of_nothing(self):
        cp = load_checker("check_plan_break_as_built")
        cp._load_breaks = lambda: types.SimpleNamespace(
            main=lambda argv: print(VERDICT_CLEAN) or 0, read_record=lambda path: ([], 0))
        plan = str(self.dir / "p.md")
        self.put("p.md", RISKY_LANE)
        lines = cp.as_built_lines(plan, cp.strip_fences(RISKY_LANE), "")
        self.assertIn(BREAK_BULLET, lines)
        self.assertEqual("check-plan: as built. Nothing is written for this change yet.", lines[0])


def approval_line(rev, token):
    return f'Approved by: "approve" (typed at the gate); plan: p.md@{rev}; gate-token: {token}'


class BreakCheckApprovalEraTests(unittest.TestCase):
    """A plan first approved before 0.65.0 was approved at a gate that never
    named the break check, and does not owe it on its risk mark alone. The
    gate token says which kind of block an approval was given against:
    `--gate` prints the era-2 token, and a record carrying the era-1 token of
    the same revision still verifies. A word in the log decides as it always
    does."""

    START, END = GatePresentationTests.START, GatePresentationTests.END
    STEPS = NextStepTests.STEPS
    run_plan = AmendmentGateTests.run_plan
    gate = AmendmentGateTests.gate
    block = AmendmentGateTests.block
    record = AmendmentGateTests.record
    approved = AmendmentGateTests.approved
    lines = BreakCheckGateTests.lines
    last_line = staticmethod(BreakCheckGateTests.last_line)

    def setUp(self):
        AmendmentGateTests.setUp(self)
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.cp = load_checker("check_plan_break_era")

    def rev(self, plan):
        return self.cp.plan_revision(self.cp.strip_fences(plan))

    def era_of(self, *records):
        self.log.write_text("".join(r + NL for r in records), encoding="utf-8")
        return self.cp.approval_era(str(self.plan))

    # ------------------------------------------------------------ the token
    def test_the_two_derivations_and_the_one_the_gate_prints(self):
        rev = self.rev(FULL_PLAN)
        self.assertEqual(hashlib.sha256(("ctdd-gate:" + rev).encode("utf-8")).hexdigest()[:8],
                         self.cp.gate_token(rev, 1))
        self.assertEqual(hashlib.sha256(("ctdd-gate:2:" + rev).encode("utf-8")).hexdigest()[:8],
                         self.cp.gate_token(rev, 2))
        self.assertEqual(self.cp.gate_token(rev, 2), self.cp.gate_token(rev))
        self.assertEqual(self.cp.gate_token(rev, 2), gate_token_of(FULL_PLAN))

    def test_a_record_verifies_with_either_token_and_the_refusals_quote_the_newer(self):
        rev = self.rev(FULL_PLAN)
        new, old = self.cp.gate_token(rev, 2), self.cp.gate_token(rev, 1)
        self.plan.write_text(FULL_PLAN, encoding="utf-8")
        for token, code in ((new, 0), (old, 0), (self.cp.gate_token(self.rev(HOLDOUT_PLAN), 1), 1),
                            (self.cp.gate_token(self.rev(HOLDOUT_PLAN), 2), 1)):
            self.log.write_text(approval_line(rev, token) + NL, encoding="utf-8")
            r = self.run_plan("--approval", "p.approval.log")
            self.assertEqual(code, r.returncode, token + NL + r.stdout)
            if code:
                self.assertIn(f"GATE TOKEN MISMATCH — the record carries {token}, this plan's "
                              f"presentation prints {new}.", r.stdout)
        self.log.write_text(f'Approved by: "approve" (typed at the gate); plan: p.md@{rev}' + NL,
                            encoding="utf-8")
        r = self.run_plan("--approval", "p.approval.log")
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertIn(f"record `gate-token: {new}` alongside the revision.", r.stdout)

    # ------------------------------------------------------------ the era
    def test_the_first_record_with_a_token_it_would_accept_decides(self):
        """The plan was first approved with the check named or without it; a
        later approval does not change that. A record `--approval` refused,
        with no token or another revision's, is passed over for the one the
        agent wrote again."""
        rev, later = self.rev(RISKY_PLAN), self.rev(NEXT_PLAN)
        new, old = self.cp.gate_token(rev, 2), self.cp.gate_token(rev, 1)
        bare = f'Approved by: "go"; plan: p.md@{rev}'
        foreign = approval_line(rev, self.cp.gate_token(later, 2))
        after = approval_line(later, self.cp.gate_token(later, 2))
        self.assertIsNone(self.cp.approval_era(str(self.plan)))
        self.assertIsNone(self.era_of(RELEASE, ASKED))
        for want, records in (
                (2, (approval_line(rev, new),)),
                (1, (approval_line(rev, old),)),
                # `n/a` says nothing of which block was shown: passed over.
                (None, (approval_line(rev, "n/a (predates gate tokens)"),)),
                # No record `--approval` would accept is no approval, as it
                # reads them: written before tokens existed, or botched and not
                # yet written again.
                (None, (bare,)), (None, (bare, bare)), (None, (foreign,)),
                (1, (approval_line(rev, old), after)),
                (2, (after, approval_line(rev, old))),
                (2, (approval_line(rev, "n/a (predates gate tokens)"), approval_line(rev, new))),
                (1, (approval_line(rev, old), approval_line(rev, "n/a (predates gate tokens)"))),
                (1, (approval_line(rev, "n/a (predates gate tokens)"), approval_line(rev, old))),
                (2, (bare, approval_line(rev, new))),
                (2, (foreign, approval_line(rev, new))),
                (1, (foreign, approval_line(rev, old))),
                (2, (bare, foreign, approval_line(rev, new), approval_line(rev, old)))):
            self.assertEqual(want, self.era_of(*records), records)

    def test_any_record_with_the_newer_token_of_its_revision_has_seen_the_gate(self):
        rev, later = self.rev(RISKY_PLAN), self.rev(NEXT_PLAN)
        new, old = self.cp.gate_token(rev, 2), self.cp.gate_token(rev, 1)
        bare = f'Approved by: "go"; plan: p.md@{rev}'
        foreign = approval_line(rev, self.cp.gate_token(later, 2))
        after = approval_line(later, self.cp.gate_token(later, 2))
        self.assertFalse(self.cp.gate_seen(str(self.plan)))
        self.assertFalse(self.cp.gate_seen("-"))
        for want, records in (
                (True, (approval_line(rev, new),)),
                (False, (approval_line(rev, old),)),
                (False, (approval_line(rev, "n/a (predates gate tokens)"),)),
                (False, (bare,)), (False, (foreign,)), (False, (RELEASE, ASKED)),
                (True, (approval_line(rev, old), after)),
                (True, (after, approval_line(rev, old))),
                (True, (bare, approval_line(rev, new))),
                (False, (bare, foreign, approval_line(rev, old)))):
            self.era_of(*records)
            self.assertEqual(want, self.cp.gate_seen(str(self.plan)), records)

    def test_a_plan_first_approved_at_an_older_gate_does_not_owe_it(self):
        rev = self.rev(RISKY_PLAN)
        new, old = self.cp.gate_token(rev, 2), self.cp.gate_token(rev, 1)
        self.plan.write_text(RISKY_PLAN, encoding="utf-8")
        text = self.cp.strip_fences(RISKY_PLAN)

        def check(*records):
            self.era_of(*records)
            return self.cp.break_check(str(self.plan), text)
        why = "this plan was first approved before the gate named the break check"
        for records in ((approval_line(rev, old),),
                        # A later approval at this version's gate covers no new test.
                        (approval_line(rev, old), approval_line(rev, new))):
            self.assertEqual({"owed": False, "why": why, "word": None}, check(*records), records)
        # A record `--approval` refuses is no approval, and `n/a` says nothing
        # of which block was shown: the plan owes the check on its mark, as the
        # block those records were written for said.
        for records in ((f'Approved by: "go"; plan: p.md@{rev}',),
                        (approval_line(rev, "n/a (predates gate tokens)"),)):
            self.assertEqual({"owed": True, "why": "this plan is marked high-risk", "word": None},
                             check(*records), records)
        # A botched first record is passed over: its correction decides.
        for first in (f'Approved by: "go"; plan: p.md@{rev}',
                      approval_line(rev, self.cp.gate_token(self.rev(NEXT_PLAN), 2))):
            self.assertEqual({"owed": True, "why": "this plan is marked high-risk", "word": None},
                             check(first, approval_line(rev, new)), first)
        self.assertEqual({"owed": True, "why": "the human asked for it", "word": "asked"},
                         check(approval_line(rev, old), ASKED))
        self.assertFalse(check(approval_line(rev, old), DECLINED)["owed"])
        normal = self.cp.strip_fences(NEXT_PLAN)
        self.era_of(approval_line(self.rev(NEXT_PLAN), self.cp.gate_token(self.rev(NEXT_PLAN), 1)))
        self.assertEqual({"owed": False, "word": None, "why": "this plan is not marked high-risk"},
                         self.cp.break_check(str(self.plan), normal))

    # ------------------------------------------------------------ the gate
    def older(self):
        """A risky plan approved at a gate before this version, and the delta
        of an amendment to it."""
        rev = self.rev(RISKY_FULL)
        self.gate(RISKY_FULL)
        self.log.write_text(approval_line(rev, self.cp.gate_token(rev, 1)) + NL, encoding="utf-8")
        return rev, self.gate(with_amendment(RISKY_FULL, ENTRY))

    def test_a_plan_first_approved_at_an_older_gate_reads_not_planned_at_every_gate(self):
        """The paragraph says the check is not planned and why, in full until
        a gate of this version has been approved, and the offer is the one
        that brings it in. Approving that gate brings nothing in; once it is
        approved, a delta says nothing about the check."""
        rev, r = self.older()
        self.assertEqual(0, r.returncode, r.stdout)
        lines = self.lines(r)
        self.assertIn(f"what changed since revision {rev}, which you approved", self.block(r))
        at = lines.index(GATE_OLD)
        self.assertEqual([ENTRY, "", GATE_OLD, ""], lines[at - 2:at + 2])
        self.assertNotIn(GATE_RISKY, lines)
        self.assertEqual(DELTA_OFFER_WITH, self.last_line(r))
        self.assertNotIn("break check", self.run_plan("--next").stdout)
        full = self.gate(RISKY_FULL)
        self.assertEqual(0, full.returncode, full.stdout)
        risk = next(l for l in RISKY_FULL.split(NL) if l.startswith("Risk: "))
        lines = self.lines(full)
        self.assertEqual([risk, "", GATE_OLD, ""], lines[lines.index(risk):lines.index(risk) + 4])
        self.assertEqual(OFFER_WITH, self.last_line(full))
        r = self.gate(with_amendment(RISKY_FULL, ENTRY))
        self.record(r)
        self.assertEqual(1, self.cp.approval_era(str(self.plan)))
        self.assertTrue(self.cp.gate_seen(str(self.plan)))
        self.assertNotIn("break check", self.run_plan("--next").stdout)
        again = self.gate(with_amendment(RISKY_FULL, ENTRY, ENTRY2))
        self.assertEqual(0, again.returncode, again.stdout)
        self.assertIn("what changed since revision", self.block(again))
        self.assertNotIn("Break check", self.block(again))
        self.assertNotIn("as a fourth choice", again.stdout)

    def test_a_record_the_approval_check_refuses_is_no_older_approval(self):
        """An agent at a gate of this version wrote the record without its
        token, and printed the block again. As an older approval, the block
        said the check was not planned, and the corrected record then brought
        it in. The block says what approving it does."""
        rev = self.rev(RISKY_FULL)
        self.gate(RISKY_FULL)
        self.log.write_text(f'Approved by: "approve" (typed at the gate); plan: p.md@{rev}' + NL,
                            encoding="utf-8")
        again = self.gate(RISKY_FULL)
        self.assertEqual(0, again.returncode, again.stdout)
        risk = next(l for l in RISKY_FULL.split(NL) if l.startswith("Risk: "))
        lines = self.lines(again)
        self.assertEqual([risk, "", GATE_RISKY, ""], lines[lines.index(risk):lines.index(risk) + 4])
        self.assertNotIn(GATE_OLD, lines)
        self.assertEqual(OFFER_WITHOUT, self.last_line(again))
        # The corrected record, with the token of the block just shown.
        with open(self.log, "a", encoding="utf-8", newline=NL) as fh:
            fh.write(approval_line(rev, self.cp.gate_token(rev, 2)) + NL)
        self.assertEqual(0, self.run_plan("--approval", "p.approval.log").returncode)
        self.assertEqual(2, self.cp.approval_era(str(self.plan)))
        self.assertTrue(self.cp.break_check(str(self.plan),
                                            self.cp.strip_fences(RISKY_FULL))["owed"])

    def test_a_plan_approved_with_n_a_only_reads_by_its_mark(self):
        """`--approval` offers `gate-token: n/a` to a record without a token,
        and accepts it. It says nothing of which block was shown, so a risky
        plan so approved owes the check, and every gate says so."""
        rev = self.rev(RISKY_FULL)
        self.gate(RISKY_FULL)
        self.log.write_text(approval_line(rev, "n/a (predates gate tokens)") + NL,
                            encoding="utf-8")
        self.assertEqual(0, self.run_plan("--approval", "p.approval.log").returncode)
        self.assertIsNone(self.cp.approval_era(str(self.plan)))
        self.assertTrue(self.cp.break_check(str(self.plan),
                                            self.cp.strip_fences(RISKY_FULL))["owed"])
        full = self.gate(RISKY_FULL)
        risk = next(l for l in RISKY_FULL.split(NL) if l.startswith("Risk: "))
        lines = self.lines(full)
        self.assertEqual([risk, "", GATE_RISKY, ""], lines[lines.index(risk):lines.index(risk) + 4])
        self.assertEqual(OFFER_WITHOUT, self.last_line(full))
        delta = self.gate(with_amendment(RISKY_FULL, ENTRY))
        self.assertIn(f"what changed since revision {rev}, which you approved", self.block(delta))
        self.assertIn(GATE_RISKY, self.lines(delta))
        self.assertNotIn(GATE_OLD, self.lines(delta))
        self.assertEqual(DELTA_OFFER_WITHOUT, self.last_line(delta))
        self.assertIn(" · break check ✗ · ", self.run_plan("--next").stdout)

    def test_the_label_in_the_approval_of_that_gate_brings_it_in(self):
        _rev, r = self.older()
        self.record(r, '"approve, with the break check" (selected at the gate)')
        self.assertEqual(1, self.cp.approval_era(str(self.plan)))
        self.assertNotIn("Break check", self.log.read_text(encoding="utf-8"))
        self.assertIn(" · break check ✗ · ", self.run_plan("--next").stdout)
        again = self.gate(with_amendment(RISKY_FULL, ENTRY, ENTRY2))
        self.assertNotIn("as a fourth choice", again.stdout)

    def test_a_delta_after_an_older_approval_whose_risk_line_changed_shows_it_in_full(self):
        rev = self.rev(FULL_PLAN)
        self.gate(FULL_PLAN)
        self.log.write_text(approval_line(rev, self.cp.gate_token(rev, 1)) + NL, encoding="utf-8")
        risky = "- A2, at the gate. Old: risk normal. New: risk high-risk."
        r = self.gate(with_amendment(RISKY_FULL, ENTRY, risky))
        self.assertEqual(0, r.returncode, r.stdout)
        lines = self.lines(r)
        risk = next(l for l in RISKY_FULL.split(NL) if l.startswith("Risk: "))
        self.assertEqual(["", GATE_OLD, ""], lines[lines.index(risk) + 1:lines.index(risk) + 4])
        self.assertEqual(DELTA_OFFER_WITH, self.last_line(r))

    def test_a_delta_after_a_newer_approval_with_the_risk_line_standing_says_nothing(self):
        self.approved(RISKY_FULL)
        self.assertEqual(2, self.cp.approval_era(str(self.plan)))
        r = self.gate(with_amendment(RISKY_FULL, ENTRY))
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertNotIn("Break check", self.block(r))
        self.assertNotIn("as a fourth choice", r.stdout)


class BreakCheckLabelTests(unittest.TestCase):
    """An agent may record the option the human picked and nothing else: an
    `Approved by:` record quoting one of the two labels is the word, read the
    way `--approval` reads a label, at its place in the log. The last word
    wins, whichever form it has; a later plain approval cancels nothing."""

    setUp = BreakCheckApprovalEraTests.setUp
    rev = BreakCheckApprovalEraTests.rev
    era_of = BreakCheckApprovalEraTests.era_of

    def check(self, plan, *records):
        self.era_of(*records)
        return self.cp.break_check(str(self.plan), self.cp.strip_fences(plan))

    def said(self, plan, message):
        rev = self.rev(plan)
        return (f"Approved by: {message}; plan: p.md@{rev}; gate-token: "
                f"{self.cp.gate_token(rev, 2)}")

    def test_each_label_alone_is_the_word(self):
        for plan in (NEXT_PLAN, RISKY_PLAN):
            for message, word, owed in (
                    ('"approve, with the break check" (selected at the gate)', "asked", True),
                    ('"approve, without the break check" (selected at the gate)', "declined",
                     False),
                    ('"approve, with the break check" (typed at the gate)', "asked", True),
                    ('“Approve, with the break check.” (selected at the gate)', "asked", True),
                    ('"approve, without the break check!" (typed at the gate)', "declined",
                     False),
                    ('"approve, with the break check (selected at the gate)"', "asked", True),
                    ('"approve, without the break check (typed at the gate)"', "declined",
                     False)):
                found = self.check(plan, self.said(plan, message))
                self.assertEqual((word, owed), (found["word"], found["owed"]), (plan, message))
            for message in ('"approve" (selected at the gate)',
                            '"approve, with the break check please" (typed at the gate)',
                            '"approve, and the break check too"'):
                self.assertIsNone(self.check(plan, self.said(plan, message))["word"], message)

    def approval_check(self):
        """The real `--approval`, on the plan and the log as they stand."""
        return subprocess.run([sys.executable, SCRIPT, str(self.plan), "--approval",
                               str(self.log)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)

    def test_a_label_is_a_word_where_it_says_how_it_arrived_with_a_token_of_its_revision(self):
        """What `--approval` requires of the record itself: a bare label is
        refused, and so is a token of another revision; such a record carries
        no word, and the plain approval the agent writes after it leaves the
        plan as its gate said. The way the label arrived closes the quoted
        message: said first, or followed by more words, the message is not
        the label, which `--approval` accepts as any message."""
        rev, other = self.rev(RISKY_PLAN), self.rev(NEXT_PLAN)
        new, old = self.cp.gate_token(rev, 2), self.cp.gate_token(rev, 1)
        plain = approval_line(rev, new)
        self.plan.write_text(RISKY_PLAN, encoding="utf-8")
        for label, word in ((self.cp.BREAK_ASKED, "asked"), (self.cp.BREAK_DECLINED, "declined")):
            for shape, token, want, accepted in (
                    ('"{}"', new, None, False),
                    ('"{}" (selected at the gate)', new, word, True),
                    ('"{} (selected at the gate)"', new, word, True),
                    ('"{}" (selected at the gate).', new, word, True),
                    ('"{} (typed at the gate)."', new, word, True),
                    ('"{}" (typed at the gate)', old, word, True),
                    ('"{}" (typed at the gate)', "n/a (predates gate tokens)", word, True),
                    ('"{}" (selected at the gate)', self.cp.gate_token(other, 2), None, False),
                    ('"{}" (selected at the gate)', None, None, False),
                    ('(selected at the gate) "{}"', new, None, True),
                    ('"{}" (selected at the gate) and then the other one', new, None, True)):
                said = f"Approved by: {shape.format(label)}; plan: p.md@{rev}" + (
                    f"; gate-token: {token}" if token else "")
                self.assertEqual(want, self.check(RISKY_PLAN, said, plain)["word"],
                                 (label, shape, token))
                self.log.write_text(said + NL, encoding="utf-8")
                r = self.approval_check()
                self.assertEqual(0 if accepted else 1, r.returncode,
                                 (label, shape, token, r.stdout))
        # The refused bare label, then the human's plain approval: the check
        # stays as the gate said, planned.
        found = self.check(RISKY_PLAN, f'Approved by: "{self.cp.BREAK_DECLINED}"; plan: p.md@{rev}; '
                                       f'gate-token: {new}', plain)
        self.assertEqual({"owed": True, "why": "this plan is marked high-risk", "word": None},
                         found)

    def test_a_refusal_about_the_plan_leaves_the_word_standing(self):
        """`--approval` refuses a plan still asking a BLOCKING question
        whatever its record says. The human chose the label at a gate they
        saw, so the word stands: a decision, recorded in `break_word`."""
        asking = re.sub(r"(?m)^BLOCKING.*$",
                        "BLOCKING — I will not guess:\n- does the limit count characters?",
                        RISKY_PLAN)
        self.assertNotEqual(RISKY_PLAN, asking)
        rev = self.rev(asking)
        self.plan.write_text(asking, encoding="utf-8")
        for label, word in ((self.cp.BREAK_ASKED, "asked"), (self.cp.BREAK_DECLINED, "declined")):
            said = (f'Approved by: "{label}" (selected at the gate); plan: p.md@{rev}; '
                    f'gate-token: {self.cp.gate_token(rev, 2)}')
            self.assertEqual(word, self.check(asking, said)["word"], label)
            r = self.approval_check()
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertIn("UNANSWERED BLOCKING", r.stdout)

    def test_a_risky_plan_approved_without_it_at_this_gate_does_not_owe_it(self):
        found = self.check(RISKY_PLAN, self.said(
            RISKY_PLAN, '"approve, without the break check" (selected at the gate)'))
        self.assertEqual({"owed": False, "why": "the human declined it", "word": "declined"},
                         found)
        self.assertEqual(2, self.cp.approval_era(str(self.plan)))
        self.assertEqual(["Break check: left out, as you said.", ""],
                         self.cp.break_gate_lines(found))
        self.assertIsNone(self.cp.break_offer_line(found, "p.approval.log"))

    def test_the_last_word_wins_whichever_form_it_has(self):
        asked = self.said(NEXT_PLAN, '"approve, with the break check" (selected at the gate)')
        declined = self.said(NEXT_PLAN, '"approve, without the break check" (selected at the '
                                        'gate)')
        plain = self.said(NEXT_PLAN, '"approve" (typed at the gate)')
        for want, records in (("declined", (asked, DECLINED)),
                              ("asked", (DECLINED, asked)),
                              ("asked", (declined, ASKED)),
                              ("declined", (ASKED, declined)),
                              ("declined", (asked, declined)),
                              ("asked", (asked, plain)),
                              ("declined", (declined, plain, RELEASE))):
            self.assertEqual(want, self.check(NEXT_PLAN, *records)["word"], records)


class BreakCheckOlderApprovalNextTests(unittest.TestCase):
    """A high-risk plan approved before 0.65.0, with no word and none of the
    check's files, reads in `--next` and `--as-built` as the same plan without
    the risk mark: no cell, the same `Next:`, the same stop, and check-breaks
    never asked."""

    STEPS = NextStepTests.STEPS
    setUp = BreakCheckNextTests.setUp
    put = BreakCheckNextTests.put
    reach = BreakCheckNextTests.reach
    at = BreakCheckNextTests.at
    era = 1

    def test_every_step_reads_as_the_plan_without_the_risk_mark(self):
        def bare(evidence):
            return re.sub(r"[0-9a-f]{12}", "<rev>", evidence)
        for pause in ("pause", "skip", "phased"):
            for upto in self.STEPS:
                plans = [p.replace("red pause: pause", "red pause: " + pause)
                         for p in (RISKY_PLAN, NEXT_PLAN)]
                self.reach(upto, plans[0])
                risky = self.at()
                self.reach(upto, plans[1])
                plain = self.at()
                state = (pause, upto)
                self.assertNotIn("break check", risky[1], state)
                self.assertEqual(bare(plain[1]), bare(risky[1]), state)
                self.assertEqual(plain[2], risky[2], state)
                self.assertEqual(plain[0], risky[0], state)
        self.assertEqual([], self.calls)

    def test_a_word_in_the_log_makes_it_owed_whatever_the_approval(self):
        self.reach("release", RISKY_PLAN, ASKED)
        stop, evidence, nxt = self.at((1, VERDICT_NO_LIST))
        self.assertIn("release recorded ✓ · break check ✗ · verification ✗", evidence)
        self.assertTrue(nxt.startswith("Next: 8: implement what the human released, then the "
                                       "break check, then 8.3:"), nxt)
        self.assertEqual("none", stop)

    def test_a_file_of_it_shows_the_item_for_its_reason(self):
        self.reach("release", RISKY_PLAN)
        self.put("p.breaks.txt", "test: run" + NL)
        found = self.cp.next_step(self.plan)
        self.assertIn(("break check", "n/a",
                       "this plan was first approved before the gate named the break check"),
                      found["evidence"])
        self.assertEqual([], self.calls)

    def test_the_as_built_block_reads_as_the_plan_without_the_risk_mark(self):
        def block(plan):
            self.put("p.md", plan)
            rev = self.cp.plan_revision(self.cp.strip_fences(plan))
            self.put("p.approval.log", approval_line(rev, self.cp.gate_token(rev, 1)) + NL)
            return self.cp.as_built_lines(self.plan, self.cp.strip_fences(plan), "")
        risky, plain = block(RISKY_LANE), block(LANE_PLAN)
        self.assertNotIn("break check", NL.join(risky).lower())
        self.assertEqual(plain, risky)
        self.assertEqual([], self.calls)


# ------------------------------------------------------------------ the cases
# The format's own example, read the way the spec-surface tests read it, and
# what the gate prints of its `Behavior flow`. That print is the one the owner
# approved, except that it is not wrapped: the gate prints the flow as the plan
# writes it, and wraps nothing.
FORMAT_FILE = (Path(__file__).resolve().parents[1] / "skills" / "ctdd-change"
               / "references" / "plan-format.md")
EXAMPLE = re.search(r"## Complete example.*?```markdown\n(.*?)```",
                    FORMAT_FILE.read_text(encoding="utf-8"), re.S).group(1)
CASES_HEAD = "Flow after change, with what the tests cover at each step"
NOTHING_NEW = "   Newly covered: nothing. No new test names this step."
NO_TEST = "   No test in this plan names this step."
FLAT_LEAD = "No test in this plan names a step of the flow, so the cases are listed together."
WALKS_LEAD = "The flow has more than one numbered walk, so the cases are listed together."
UNNUMBERED_LEAD = ("The flow after the change has no numbered step, so the cases are listed "
                   "together.")
EX_CURRENT = [
    "Behavior flow",
    "The request is one straight path: validate the amount, move the state, publish the "
    "event. The change loosens the validation and adds a guard against capturing the "
    "released remainder; the state move and the event are otherwise untouched.",
    "Current flow",
    "1. The merchant calls `POST /payments/{id}/capture` with an amount.",
    "2. The amount is accepted only when it equals the authorized amount exactly; anything "
    "else is rejected with no state change.",
    "3. On success the payment moves `AUTHORIZED` to `CAPTURED` and one `PaymentCaptured` "
    "is published."]
EX_STEP_1 = "1. (unchanged) The merchant calls `POST /payments/{id}/capture` with an amount."
EX_STEP_2 = ("2. (changed from 2) Any amount in `0 < amount <= authorizedAmount` is now "
             "accepted; before, only exact equality was.")
EX_STEP_3 = ("3. (changed from 3) On success the remainder is released — its hold lifetime is "
             "the BLOCKING question — and the one `PaymentCaptured` now carries both amounts.")
EX_STEP_4 = ("4. (new) A later capture, including of the released remainder, returns `409` "
             "with no state change and no second event.")
EX_FULL = "   - A capture of the full authorized amount is accepted."
EX_ZERO = "   - A capture of zero is rejected."
EX_NEGATIVE = "   - A negative amount is rejected."
EX_ABOVE = "   - A capture above the authorized amount is rejected."
EX_PINS_2 = [EX_FULL, EX_ZERO, EX_NEGATIVE, EX_ABOVE]
EX_CENT = "   - A capture of one cent, the smallest amount above zero, is accepted."
EX_CENT_BELOW = "   - A capture one cent below the authorized amount is accepted."
EX_PARTIAL = ("   - A capture of `87.50` against an authorization of `100.00` is accepted: the "
              "call returns `200` and exactly one `PaymentCaptured` is published.")
EX_RECAPTURE = ("   - A second capture on a payment whose remainder was released is refused "
                "with `409`, and no second `PaymentCaptured` is published.")
EX_QUIET = "Step 1 does not change. No test in this plan names step 1."
EX_ADJACENT = ["Unchanged adjacent paths",
               "- Zero, negative, and over-authorized amounts stay rejected; full capture at "
               "the exact amount stays accepted."]
EX_GATE_FLOW = (EX_CURRENT + ["", CASES_HEAD, ""]
                + [EX_STEP_2, "", "   Covered before:"] + EX_PINS_2
                + ["", "   Newly covered:", EX_CENT, EX_CENT_BELOW, ""]
                + [EX_STEP_3, "", "   Newly covered:", EX_PARTIAL, ""]
                + [EX_STEP_4, "", "   Newly covered:", EX_RECAPTURE, ""]
                + [EX_QUIET, ""] + EX_ADJACENT)
# What the gate printed of the same section before 0.63.0, and still prints
# wherever the cases are listed together.
EX_TODAY = (EX_CURRENT + ["Flow after change", EX_STEP_1, EX_STEP_2, EX_STEP_3, EX_STEP_4]
            + EX_ADJACENT)
# Every case of the example, in the order a flat list gives them.
EX_FLAT = (["What the tests cover", "", "   Covered before:"] + EX_PINS_2
           + ["", "   Newly covered:", EX_PARTIAL, EX_CENT, EX_CENT_BELOW, EX_RECAPTURE])
# A small plan: no new behavior, so no `Behavior flow`, and one pin.
SMALL_PLAN = FULL_PLAN.replace(STRUCTURE_LINES, "").replace(
    "Behavior flow:" + NL + "Current flow:" + NL + "1. capture requires amount == authorized"
    + NL + "Flow after change:" + NL + "1. (changed) capture accepts 0 < amount <= authorized"
    + NL, "").replace(
    "New-behavior tests — must be observed failing first:" + NL + "- t",
    "New-behavior tests: none — pure refactor").replace(
    "Preservation pins — must pass before and after: none",
    "Preservation pins — must pass before and after:" + NL + "- p" + NL
    + "  - covers: a capture of the full authorized amount is accepted.")


def more_line(n, path="<plan-path>"):
    if n == 1:
        return (f"1 more case covers a step or path that does not change: "
                f"`check-plan.py {path} --cases` lists it.")
    return (f"{n} more cases cover steps and paths that do not change: "
            f"`check-plan.py {path} --cases` lists them.")


def flow_of(plan, covers, value):
    """`plan` with the `flow:` line of the test whose `covers:` opens with
    `covers` written as `- flow: <value>`, or taken out when `value` is None."""
    m = re.search(r"(  - covers: " + re.escape(covers) + r"[^\n]*\n)  - flow:[^\n]*\n", plan)
    assert m, "no test covers " + covers
    line = "" if value is None else "  - flow: " + value + NL
    return plan[:m.start()] + m.group(1) + line + plan[m.end():]


def covers_removed(plan, covers):
    m = re.search(r"  - covers: " + re.escape(covers) + r"[^\n]*\n", plan)
    assert m, "no test covers " + covers
    return plan[:m.start()] + plan[m.end():]


def without(lines, *gone):
    return [l for l in lines if l not in gone]


def run_cases(plan):
    """The lines `--cases` prints of `plan`, read by the checker in this process."""
    cp = load_checker("check_plan_cases_lines")
    return cp.cases_lines("p.md", cp.strip_fences(plan))


class FlowCasesTests(unittest.TestCase):
    """The gate prints `Flow after change` with, under each step that changes,
    what its tests covered before and what they newly cover. A reviewer who
    knows the domain reads the gate to decide whether a case is missing, and
    the flow and the test counts were printed apart. From 0.63.0 each test
    names its step (`- flow: 3.` or `- flow: adjacent.`) and says what it
    covers in plain words (`- covers:`). Whole lines are asserted, and mostly
    whole prints: a fragment can stay true while the sentence around it says
    the opposite."""

    START = GatePresentationTests.START
    END = GatePresentationTests.END

    def lines(self, r):
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn(self.START, r.stdout, r.stdout)
        return r.stdout[r.stdout.index(self.START) + len(self.START):
                        r.stdout.index(self.END)].split(NL)

    def flow(self, plan):
        """The `Behavior flow` part of the gate block, as its lines."""
        lines = self.lines(run(plan, ["--gate"]))
        start = next(i for i, l in enumerate(lines) if l.startswith("Behavior flow"))
        end = next(i for i in range(start, len(lines)) if lines[i].startswith("Known gaps"))
        part = lines[start:end]
        while part and not part[-1].strip():
            part.pop()
        return part

    def before_tests_by_file(self, plan, first):
        """The lines from `first` to `Tests by file:`, both included."""
        lines = self.lines(run(plan, ["--gate"]))
        self.assertIn(first, lines)
        return lines[lines.index(first):lines.index("Tests by file:") + 1]

    def test_lane_detail_reads_a_flow_line_as_it_reads_covers(self):
        spec = importlib.util.spec_from_file_location("cp_flow", SCRIPT)
        cp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cp)
        new = cp.lane_detail(EXAMPLE, "new-behavior")
        self.assertEqual("3.", new["capture_succeeds_when_amount_is_below_authorized"]["flow"])
        self.assertEqual("2.", cp.lane_detail(EXAMPLE, "preservation")[
            "capture_fails_when_amount_is_zero"]["flow"])
        # A field after it is still its own field.
        self.assertEqual("`tests/payments/CaptureTests.cs`.",
                         new["capture_succeeds_when_amount_is_below_authorized"]["path"])

    def test_the_gate_prints_the_flow_with_the_cases_under_each_step_that_changes(self):
        self.assertEqual(EX_GATE_FLOW, self.flow(EXAMPLE))

    def test_every_label_stands_apart_from_what_is_above_it(self):
        """The block is pasted into a reply, which is shown as markdown. There
        a line straight under a bullet belongs to that bullet: the label
        `Newly covered:` became the end of the last old case, and the new cases
        joined the list of what was covered before. An empty line above each
        label is what ends the list, so none may go missing."""
        some = flow_of(flow_of(EXAMPLE, "a capture of zero", "adjacent."),
                       "a second capture on", "adjacent.")
        bare = flow_of(flow_of(EXAMPLE, "a capture of one cent,", None),
                       "a capture one cent below", "3.")
        flat = re.sub(r"  - flow: [^\n]*\n", "", EXAMPLE)
        seen = set()
        for plan in (EXAMPLE, some, bare, flat, SMALL_PLAN):
            for lines in (self.lines(run(plan, ["--gate"])), run_cases(plan)):
                for above, line in zip(lines, lines[1:]):
                    label = next((l for l in (
                        "Covered before:", "Newly covered: nothing.", "Newly covered:",
                        "No test in this plan names this step.", "Beside the flow",
                        "Named for no step") if line.strip().startswith(l)), None)
                    if label:
                        seen.add(label)
                        self.assertEqual("", above, (line, lines))
        self.assertEqual(6, len(seen), seen)

    def test_the_cases_of_a_step_are_indented_to_its_text(self):
        """Under `10.` a label indented for `2.` falls out of the step, and the
        numbered list ends there."""
        ten = EXAMPLE.replace(EX_STEP_4 + NL, EX_STEP_4.replace("4. (new)", "10. (new)") + NL)
        ten = flow_of(ten, "a second capture on", "10.")
        expected = list(EX_GATE_FLOW)
        at = expected.index(EX_STEP_4)
        expected[at:at + 4] = [EX_STEP_4.replace("4. (new)", "10. (new)"), "",
                               "    Newly covered:", " " + EX_RECAPTURE]
        self.assertEqual(expected, self.flow(ten))
        none = flow_of(ten, "a second capture on", "3.")
        self.assertIn(" " + NOTHING_NEW, self.flow(none))

    def test_a_step_that_does_not_change_is_counted_and_the_count_says_where_to_look(self):
        one = flow_of(EXAMPLE, "a capture of zero", "1.")
        expected = without(EX_GATE_FLOW, EX_ZERO)
        expected[expected.index(EX_QUIET)] = "Step 1 does not change. Covered: step 1 by 1 test."
        self.assertEqual(expected + ["", more_line(1)], self.flow(one))
        # Step 3 marked unchanged as well, named by one pin and by no new test.
        quiet_3 = flow_of(flow_of(EXAMPLE, "a capture of `87.50`", "2."),
                          "a capture above", "3.").replace(
            "3. (changed from 3) On success", "3. (unchanged) On success")
        head = EX_CURRENT + ["", CASES_HEAD, ""]
        new_2 = ["", "   Newly covered:", EX_PARTIAL, EX_CENT, EX_CENT_BELOW, ""]
        step_4 = [EX_STEP_4, "", "   Newly covered:", EX_RECAPTURE, ""]
        # Two steps, one with two pins and one with one.
        two = flow_of(flow_of(quiet_3, "a capture of zero", "1."), "a negative amount", "1.")
        self.assertEqual(head + [EX_STEP_2, "", "   Covered before:", EX_FULL] + new_2 + step_4
                         + ["Steps 1, 3 do not change. Covered: step 1 by 2 tests; step 3 by 1 "
                            "test.", ""] + EX_ADJACENT + ["", more_line(3)], self.flow(two))
        # One step with a pin and one with none.
        self.assertEqual(head + [EX_STEP_2, "", "   Covered before:", EX_FULL, EX_ZERO, EX_NEGATIVE]
                         + new_2 + step_4
                         + ["Steps 1, 3 do not change. Covered: step 3 by 1 test. No test in "
                            "this plan names step 1.", ""] + EX_ADJACENT + ["", more_line(1)],
                         self.flow(quiet_3))

    def test_the_count_names_the_plan_it_was_read_from(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(d), True)
        (d / "p.md").write_text(flow_of(EXAMPLE, "a capture of zero", "1."), encoding="utf-8")
        env = dict(os.environ)
        for var in ("CTDD_LAYERS", "CTDD_HARNESSES", "CLAUDE_PROJECT_DIR"):
            env.pop(var, None)
        r = subprocess.run([sys.executable, SCRIPT, "p.md", "--gate"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30,
                           env=env, cwd=str(d))
        self.assertIn(more_line(1, "p.md"), self.lines(r))

    def test_tests_on_the_adjacent_paths_are_counted_after_them(self):
        one = flow_of(EXAMPLE, "a capture of zero", "adjacent.")
        self.assertEqual(without(EX_GATE_FLOW, EX_ZERO)
                         + ["", "Beside the flow, 1 test covers the unchanged adjacent paths.",
                            "", more_line(1)], self.flow(one))
        two = flow_of(one, "a negative amount", "adjacent.")
        self.assertEqual(without(EX_GATE_FLOW, EX_ZERO, EX_NEGATIVE)
                         + ["", "Beside the flow, 2 tests cover the unchanged adjacent paths.",
                            "", more_line(2)], self.flow(two))
        # Counted together with the tests of a step that does not change.
        both = flow_of(one, "a negative amount", "1.")
        expected = without(EX_GATE_FLOW, EX_ZERO, EX_NEGATIVE)
        expected[expected.index(EX_QUIET)] = "Step 1 does not change. Covered: step 1 by 1 test."
        self.assertEqual(expected + ["", "Beside the flow, 1 test covers the unchanged "
                                     "adjacent paths.", "", more_line(2)], self.flow(both))

    def test_a_new_test_is_listed_wherever_it_is_named_and_only_pins_are_counted(self):
        """A new test must fail before the change, so one that names a step
        marked unchanged, or the adjacent paths, says that something changes
        there after all. The reviewer is shown it: only pins are counted."""
        head = EX_CURRENT + ["", CASES_HEAD, ""]
        step_2 = ([EX_STEP_2, "", "   Covered before:"] + EX_PINS_2
                  + ["", "   Newly covered:", EX_CENT, EX_CENT_BELOW, ""])
        less_zero = [EX_STEP_2, "", "   Covered before:", EX_FULL, EX_NEGATIVE, EX_ABOVE,
                     "", "   Newly covered:", EX_CENT, EX_CENT_BELOW, ""]
        step_3 = [EX_STEP_3, "", "   Newly covered:", EX_PARTIAL, ""]
        step_4 = [EX_STEP_4, "", NOTHING_NEW, ""]
        # A step marked unchanged that a new test names prints with its cases.
        at_1 = flow_of(EXAMPLE, "a second capture on", "1.")
        self.assertEqual(head + [EX_STEP_1, "", "   Newly covered:", EX_RECAPTURE, ""]
                         + step_2 + step_3 + step_4 + EX_ADJACENT, self.flow(at_1))
        # Its pins print with it, and none of them is counted.
        with_pin = flow_of(at_1, "a capture of zero", "1.")
        self.assertEqual(head + [EX_STEP_1, "", "   Covered before:", EX_ZERO,
                                 "", "   Newly covered:", EX_RECAPTURE, ""]
                         + less_zero + step_3 + step_4 + EX_ADJACENT, self.flow(with_pin))
        # A new test on the adjacent paths is listed under their count, and
        # the pin beside it is still counted.
        beside = flow_of(flow_of(EXAMPLE, "a second capture on", "adjacent."),
                         "a capture of zero", "adjacent.")
        self.assertEqual(head + less_zero + step_3 + step_4 + [EX_QUIET, ""] + EX_ADJACENT
                         + ["", "Beside the flow, 2 tests cover the unchanged adjacent paths.",
                            "", "   Newly covered:", EX_RECAPTURE, "", more_line(1)],
                         self.flow(beside))
        # With no pin beside it, nothing is left to count.
        alone = flow_of(EXAMPLE, "a second capture on", "adjacent.")
        self.assertEqual(head + step_2 + step_3 + step_4 + [EX_QUIET, ""] + EX_ADJACENT
                         + ["", "Beside the flow, 1 test covers the unchanged adjacent paths.",
                            "", "   Newly covered:", EX_RECAPTURE], self.flow(alone))

    def test_a_removed_step_prints_bare_and_a_test_naming_it_is_named_apart(self):
        removed = EXAMPLE.replace(EX_STEP_4 + NL, EX_STEP_4 + NL
                                  + "5. (removed) Exact equality is no longer required." + NL)
        removed = flow_of(removed, "a capture of zero", "5.")
        expected = without(EX_GATE_FLOW, EX_ZERO)
        at = expected.index(EX_QUIET)
        expected[at:at] = ["5. (removed) Exact equality is no longer required.", ""]
        self.assertEqual(expected + ["", "Named for no step of the flow:",
                                     "   - A capture of zero is rejected. (names step 5, which "
                                     "the change removes)"], self.flow(removed))

    def test_a_test_naming_no_step_is_named_apart_with_its_reason(self):
        plan = flow_of(EXAMPLE, "a capture of the full", "")
        plan = flow_of(plan, "a capture of zero", "7.")
        plan = flow_of(plan, "a negative amount", "step 2.")
        plan = flow_of(plan, "a capture above", None)
        expected = without(EX_GATE_FLOW, "   Covered before:", *EX_PINS_2)
        del expected[expected.index(EX_STEP_2) + 1]
        self.assertEqual(expected + [
            "", "Named for no step of the flow:",
            "   - A capture of the full authorized amount is accepted. (no `flow:` line)",
            "   - A capture of zero is rejected. (names `7`, which is no step of the flow)",
            "   - A negative amount is rejected. (names `step 2`, which is no step of the flow)",
            "   - A capture above the authorized amount is rejected. (no `flow:` line)"],
            self.flow(plan))
        # From both lanes: the new tests first, then the pins.
        plan = flow_of(flow_of(EXAMPLE, "a capture of zero", "7."), "a capture of one cent,",
                       None)
        self.assertEqual(without(EX_GATE_FLOW, EX_ZERO, EX_CENT) + [
            "", "Named for no step of the flow:",
            EX_CENT + " (no `flow:` line)",
            EX_ZERO + " (names `7`, which is no step of the flow)"], self.flow(plan))

    def test_a_test_with_no_covers_line_prints_as_its_name(self):
        plan = covers_removed(EXAMPLE, "a capture of one cent,")
        expected = list(EX_GATE_FLOW)
        expected[expected.index(EX_CENT)] = ("   - `capture_succeeds_when_amount_is_one_cent` "
                                             "(no `covers:` line)")
        self.assertEqual(expected, self.flow(plan))
        plan = covers_removed(flow_of(EXAMPLE, "a capture of one cent,", None),
                              "a capture of one cent,")
        self.assertEqual(without(EX_GATE_FLOW, EX_CENT) + [
            "", "Named for no step of the flow:",
            "   - `capture_succeeds_when_amount_is_one_cent` (no `covers:` line) "
            "(no `flow:` line)"], self.flow(plan))

    def test_a_flow_value_is_read_without_its_period_marks_or_case(self):
        for value in ("2", "2.", "`2`", "`2`.", "**2.**", "_2_.", " 2 ."):
            with self.subTest(value):
                self.assertEqual(EX_GATE_FLOW,
                                 self.flow(flow_of(EXAMPLE, "a capture of zero", value)))
        for value in ("adjacent", "Adjacent.", "`ADJACENT`", "**adjacent**."):
            with self.subTest(value):
                self.assertEqual(without(EX_GATE_FLOW, EX_ZERO)
                                 + ["", "Beside the flow, 1 test covers the unchanged "
                                    "adjacent paths.", "", more_line(1)],
                                 self.flow(flow_of(EXAMPLE, "a capture of zero", value)))

    def test_a_step_no_new_test_names_says_so(self):
        plan = flow_of(EXAMPLE, "a second capture on", "3.")
        expected = list(EX_GATE_FLOW)
        at = expected.index(EX_STEP_4)
        self.assertEqual([EX_STEP_4, "", "   Newly covered:", EX_RECAPTURE, ""],
                         expected[at:at + 5])
        expected[at:at + 5] = [EX_STEP_4, "", NOTHING_NEW, ""]
        expected.insert(expected.index(EX_PARTIAL) + 1, EX_RECAPTURE)
        self.assertEqual(expected, self.flow(plan))
        # A step with only the tests it had before.
        plan = flow_of(flow_of(EXAMPLE, "a capture of one cent,", "3."),
                       "a capture one cent below", "3.")
        expected = list(EX_GATE_FLOW)
        at = expected.index(EX_STEP_2)
        self.assertEqual([EX_STEP_2, "", "   Covered before:"] + EX_PINS_2
                         + ["", "   Newly covered:", EX_CENT, EX_CENT_BELOW, ""],
                         expected[at:at + 12])
        expected[at:at + 12] = [EX_STEP_2, "", "   Covered before:"] + EX_PINS_2 \
            + ["", NOTHING_NEW, ""]
        at = expected.index(EX_PARTIAL) + 1
        expected[at:at] = [EX_CENT, EX_CENT_BELOW]
        self.assertEqual(expected, self.flow(plan))

    def test_only_a_step_marked_unchanged_goes_unprinted(self):
        self.assertEqual(EX_GATE_FLOW, self.flow(EXAMPLE.replace("1. (unchanged)",
                                                                 "1. (Unchanged)")))
        # A step with no mark at all is printed, and so is the text the plan
        # gives it.
        unmarked = "1. The merchant calls `POST /payments/{id}/capture` with an amount."
        expected = without(EX_GATE_FLOW, EX_QUIET)
        at = expected.index(EX_ADJACENT[0])
        self.assertEqual(["", ""], expected[at - 2:at])
        del expected[at - 1]
        at = expected.index(EX_STEP_2)
        expected[at:at] = [unmarked, "", NOTHING_NEW, ""]
        self.assertEqual(expected, self.flow(EXAMPLE.replace(EX_STEP_1, unmarked)))

    def test_a_mark_with_words_after_it_is_read_by_the_word_that_opens_it(self):
        """Existing plans write a mark with words after it, `(unchanged from
        1)` or `(unchanged, <why>)`, as well as bare. The word that opens the
        bracket is the mark, and a longer word is not."""
        for mark in ("(unchanged from 1)", "(unchanged, the route stays as it is)",
                     "(Unchanged from 1)"):
            with self.subTest(mark):
                self.assertEqual(EX_GATE_FLOW,
                                 self.flow(EXAMPLE.replace("1. (unchanged)", "1. " + mark)))
        for mark in ("(unchangeable)", "(unchangedness)"):
            with self.subTest(mark):
                step = EX_STEP_1.replace("(unchanged)", mark)
                expected = without(EX_GATE_FLOW, EX_QUIET)
                at = expected.index(EX_ADJACENT[0])
                self.assertEqual(["", ""], expected[at - 2:at])
                del expected[at - 1]
                at = expected.index(EX_STEP_2)
                expected[at:at] = [step, "", NOTHING_NEW, ""]
                self.assertEqual(expected, self.flow(EXAMPLE.replace(EX_STEP_1, step)))
        for mark in ("(removed, folded into step 2)", "(removed from 2)", "(REMOVED from 2)"):
            with self.subTest(mark):
                step = "5. " + mark + " Exact equality is no longer required."
                plan = flow_of(EXAMPLE.replace(EX_STEP_4 + NL, EX_STEP_4 + NL + step + NL),
                               "a capture of zero", "5.")
                expected = without(EX_GATE_FLOW, EX_ZERO)
                at = expected.index(EX_QUIET)
                expected[at:at] = [step, ""]
                self.assertEqual(expected + ["", "Named for no step of the flow:",
                                             EX_ZERO + " (names step 5, which the change "
                                             "removes)"], self.flow(plan))
        step = "5. (removedness) Exact equality is no longer required."
        plan = flow_of(EXAMPLE.replace(EX_STEP_4 + NL, EX_STEP_4 + NL + step + NL),
                       "a capture of zero", "5.")
        expected = without(EX_GATE_FLOW, EX_ZERO)
        at = expected.index(EX_QUIET)
        expected[at:at] = [step, "", "   Covered before:", EX_ZERO, "", NOTHING_NEW, ""]
        self.assertEqual(expected, self.flow(plan))

    def test_a_line_between_the_steps_prints_where_the_plan_has_it(self):
        plan = EXAMPLE.replace(EX_STEP_3 + NL, "When the capture succeeds:" + NL + EX_STEP_3 + NL)
        expected = list(EX_GATE_FLOW)
        expected.insert(expected.index(EX_STEP_3), "When the capture succeeds:")
        self.assertEqual(expected, self.flow(plan))
        # An indented line goes with its step, above the step's cases.
        plan = EXAMPLE.replace(EX_STEP_2 + NL, EX_STEP_2 + NL
                               + "   The rule is checked before the payment is loaded." + NL)
        expected = list(EX_GATE_FLOW)
        expected.insert(expected.index(EX_STEP_2) + 1,
                        "   The rule is checked before the payment is loaded.")
        self.assertEqual(expected, self.flow(plan))
        # So does an indented numbered line: a step is numbered at the start
        # of its line, and a list under a step is part of it.
        nested = ["   1. The remainder's hold is released.",
                  "   2. The event carries both amounts."]
        plan = EXAMPLE.replace(EX_STEP_3 + NL, NL.join([EX_STEP_3] + nested) + NL)
        expected = list(EX_GATE_FLOW)
        at = expected.index(EX_STEP_3) + 1
        expected[at:at] = nested
        self.assertEqual(expected, self.flow(plan))

    def test_a_flow_after_change_with_no_numbered_step_lists_the_cases_together(self):
        """Its tests may still carry `flow:` lines; there is no step to put
        them under, so the gate prints the flow as the plan has it, and the
        line before the list says why, without saying the tests name no step."""
        steps = NL.join([EX_STEP_1, EX_STEP_2, EX_STEP_3, EX_STEP_4]) + NL
        self.assertIn("Flow after change" + NL + steps, EXAMPLE)
        none = EXAMPLE.replace("Flow after change" + NL + steps,
                               "Flow after change: none — the capture route is removed." + NL)
        self.assertEqual(EX_CURRENT + ["Flow after change: none — the capture route is "
                                       "removed."] + EX_ADJACENT, self.flow(none))
        self.assertEqual([UNNUMBERED_LEAD] + EX_FLAT + ["", "Tests by file:"],
                         self.before_tests_by_file(none, UNNUMBERED_LEAD))
        bracket = [s.replace(". (", ") (", 1) for s in (EX_STEP_1, EX_STEP_2, EX_STEP_3,
                                                        EX_STEP_4)]
        written = EXAMPLE.replace(steps, NL.join(bracket) + NL)
        self.assertEqual(EX_CURRENT + ["Flow after change"] + bracket + EX_ADJACENT,
                         self.flow(written))
        self.assertEqual([UNNUMBERED_LEAD] + EX_FLAT + ["", "Tests by file:"],
                         self.before_tests_by_file(written, UNNUMBERED_LEAD))
        # Where the tests carry no `flow:` line either, that is what is said.
        plain = re.sub(r"  - flow: [^\n]*\n", "", written)
        self.assertNotIn("- flow:", plain)
        self.assertEqual([FLAT_LEAD] + EX_FLAT + ["", "Tests by file:"],
                         self.before_tests_by_file(plain, FLAT_LEAD))

    def test_a_current_flow_written_after_the_change_prints_where_the_plan_has_it(self):
        current = EX_CURRENT[2:]
        swapped = EXAMPLE.replace(NL.join(current) + NL, "", 1).replace(
            EX_ADJACENT[0], NL.join(current) + NL + EX_ADJACENT[0], 1)
        self.assertEqual(EX_CURRENT[:2] + EX_GATE_FLOW[len(EX_CURRENT):-2] + current
                         + EX_ADJACENT, self.flow(swapped))

    def test_a_flow_with_more_than_one_walk_lists_the_cases_together(self):
        """A `flow:` line names a step by its number, and a flow whose numbers
        start again, or that has a second `Flow after change`, cannot be read
        by it without putting a case under a step it does not cover."""
        refund = "1. (new) The merchant calls `POST /payments/{id}/refund`."
        again = EXAMPLE.replace(EX_STEP_4 + NL, EX_STEP_4 + NL + "For a refund:" + NL
                                + refund + NL)
        today = list(EX_TODAY)
        today[today.index(EX_STEP_4) + 1:today.index(EX_STEP_4) + 1] = ["For a refund:", refund]
        self.assertEqual(today, self.flow(again))
        self.assertEqual([WALKS_LEAD] + EX_FLAT + ["", "Tests by file:"],
                         self.before_tests_by_file(again, WALKS_LEAD))
        second = EXAMPLE.replace(EX_ADJACENT[0], "Flow after change, refund" + NL
                                 + "5. (new) A refund is accepted." + NL + EX_ADJACENT[0])
        today = list(EX_TODAY)
        today[today.index(EX_STEP_4) + 1:today.index(EX_STEP_4) + 1] = [
            "Flow after change, refund", "5. (new) A refund is accepted."]
        self.assertEqual(today, self.flow(second))
        self.assertEqual([WALKS_LEAD] + EX_FLAT + ["", "Tests by file:"],
                         self.before_tests_by_file(second, WALKS_LEAD))

    def test_a_plan_whose_tests_name_no_step_lists_its_cases_together(self):
        plain = re.sub(r"  - flow: [^\n]*\n", "", EXAMPLE)
        self.assertNotIn("- flow:", plain)
        self.assertEqual(EX_TODAY, self.flow(plain))
        lines = self.lines(run(plain, ["--gate"]))
        at = lines.index(FLAT_LEAD)
        self.assertEqual(["- Configuration: none.", ""], lines[at - 2:at])
        self.assertEqual([FLAT_LEAD] + EX_FLAT + ["", "Tests by file:"],
                         self.before_tests_by_file(plain, FLAT_LEAD))
        # The fixtures every other gate test reads: a flow, and a test that
        # names no step of it.
        self.assertEqual([FLAT_LEAD, "What the tests cover", "", "   Newly covered:",
                          "   - `t` (no `covers:` line)", "", "Tests by file:"],
                         self.before_tests_by_file(FULL_PLAN, FLAT_LEAD))
        self.assertEqual([FLAT_LEAD, "What the tests cover", "", "   Newly covered:",
                          "   - A `note` of 501 characters is rejected with `400`; 500 pass.",
                          "", "Tests by file:"],
                         self.before_tests_by_file(LANE_PLAN, FLAT_LEAD))

    def test_a_small_plan_lists_its_cases_with_no_flow(self):
        lines = self.lines(run(SMALL_PLAN, ["--gate"]))
        self.assertFalse([l for l in lines if l.startswith("Behavior flow")])
        self.assertNotIn(FLAT_LEAD, lines)
        self.assertEqual(["What the tests cover", "", "   Covered before:",
                          "   - A capture of the full authorized amount is accepted.", "",
                          "Tests by file:"],
                         self.before_tests_by_file(SMALL_PLAN, "What the tests cover"))


class CasesModeTests(unittest.TestCase):
    """`--cases` lists every case the gate counts without listing: every step
    of `Flow after change` with both groups in full, the cases on the adjacent
    paths, and the tests named for no step. It reads the plan and writes
    nothing, and takes its arguments the way `--as-built` does."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)

    def ask(self, *args):
        env = dict(os.environ)
        for var in ("CTDD_LAYERS", "CTDD_HARNESSES", "CLAUDE_PROJECT_DIR"):
            env.pop(var, None)
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=60,
                              env=env, cwd=str(self.dir))

    def cases(self, plan):
        (self.dir / "p.md").write_text(plan, encoding="utf-8", newline=NL)
        r = self.ask("p.md", "--cases")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return r.stdout.rstrip(NL).split(NL)

    HEADER = ["check-plan: cases. What the tests in p.md cover.", ""]
    # The example's steps 2 to 4 as `--cases` prints them.
    AFTER_1 = ([EX_STEP_2, "", "   Covered before:"] + EX_PINS_2
               + ["", "   Newly covered:", EX_CENT, EX_CENT_BELOW, "",
                  EX_STEP_3, "", "   Newly covered:", EX_PARTIAL, "",
                  EX_STEP_4, "", "   Newly covered:", EX_RECAPTURE])

    def test_every_step_is_printed_with_its_cases(self):
        self.assertEqual(self.HEADER + [CASES_HEAD, "", EX_STEP_1, "", NO_TEST, ""] + self.AFTER_1,
                         self.cases(EXAMPLE))

    def test_a_step_that_does_not_change_says_which_tests_name_it(self):
        """No new test is expected under a step that does not change, so
        nothing is said to be missing there. A step that changes keeps the
        line that says no new test names it."""
        for mark in ("(unchanged from 1)", "(unchanged, the route stays as it is)"):
            with self.subTest(mark):
                step = EX_STEP_1.replace("(unchanged)", mark)
                self.assertEqual(self.HEADER + [CASES_HEAD, "", step, "", NO_TEST, ""]
                                 + self.AFTER_1,
                                 self.cases(EXAMPLE.replace(EX_STEP_1, step)))
        for mark in ("(unchangeable)", "(unchangedness)"):
            with self.subTest(mark):
                step = EX_STEP_1.replace("(unchanged)", mark)
                self.assertEqual(self.HEADER + [CASES_HEAD, "", step, "", NOTHING_NEW, ""]
                                 + self.AFTER_1,
                                 self.cases(EXAMPLE.replace(EX_STEP_1, step)))
        plan = flow_of(flow_of(EXAMPLE, "a capture of zero", "1."), "a second capture on", "1.")
        self.assertEqual(self.HEADER + [
            CASES_HEAD, "",
            EX_STEP_1, "", "   Covered before:", EX_ZERO, "", "   Newly covered:", EX_RECAPTURE, "",
            EX_STEP_2, "", "   Covered before:", EX_FULL, EX_NEGATIVE, EX_ABOVE,
            "", "   Newly covered:", EX_CENT, EX_CENT_BELOW, "",
            EX_STEP_3, "", "   Newly covered:", EX_PARTIAL, "",
            EX_STEP_4, "", NOTHING_NEW], self.cases(plan))
        for mark in ("(removed, folded into step 2)", "(removed from 2)"):
            with self.subTest(mark):
                step = "5. " + mark + " Exact equality is no longer required."
                plan = EXAMPLE.replace(EX_STEP_4 + NL, EX_STEP_4 + NL + step + NL)
                self.assertEqual(self.HEADER + [CASES_HEAD, "", EX_STEP_1, "", NO_TEST, ""]
                                 + self.AFTER_1 + ["", step], self.cases(plan))
        step = "5. (removedness) Exact equality is no longer required."
        plan = EXAMPLE.replace(EX_STEP_4 + NL, EX_STEP_4 + NL + step + NL)
        self.assertEqual(self.HEADER + [CASES_HEAD, "", EX_STEP_1, "", NO_TEST, ""]
                         + self.AFTER_1 + ["", step, "", NOTHING_NEW], self.cases(plan))

    def test_what_the_gate_counts_is_listed(self):
        plan = flow_of(EXAMPLE, "a capture of zero", "1.")
        plan = flow_of(plan, "a negative amount", "adjacent.")
        plan = flow_of(plan, "a capture above", "7.")
        plan = plan.replace(EX_STEP_4 + NL, EX_STEP_4 + NL
                            + "5. (removed) Exact equality is no longer required." + NL)
        self.assertEqual(self.HEADER + [
            CASES_HEAD, "",
            EX_STEP_1, "", "   Covered before:", EX_ZERO, "",
            EX_STEP_2, "", "   Covered before:", EX_FULL,
            "", "   Newly covered:", EX_CENT, EX_CENT_BELOW, "",
            EX_STEP_3, "", "   Newly covered:", EX_PARTIAL, "",
            EX_STEP_4, "", "   Newly covered:", EX_RECAPTURE, "",
            "5. (removed) Exact equality is no longer required.", "",
            "Beside the flow, on the unchanged adjacent paths:",
            "", "   Covered before:", EX_NEGATIVE, "",
            "Named for no step of the flow:",
            "   - A capture above the authorized amount is rejected. (names `7`, which is no "
            "step of the flow)"], self.cases(plan))

    def test_a_plan_without_steps_to_name_gets_one_list(self):
        self.assertEqual(self.HEADER + ["What the tests cover", "", "   Covered before:",
                                        "   - A capture of the full authorized amount is "
                                        "accepted."], self.cases(SMALL_PLAN))
        plain = re.sub(r"  - flow: [^\n]*\n", "", EXAMPLE)
        self.assertEqual(self.HEADER + [FLAT_LEAD] + EX_FLAT, self.cases(plain))
        again = EXAMPLE.replace(EX_STEP_4 + NL, EX_STEP_4 + NL + "For a refund:" + NL
                                + "1. (new) The merchant calls `POST /payments/{id}/refund`."
                                + NL)
        self.assertEqual(self.HEADER + [WALKS_LEAD] + EX_FLAT, self.cases(again))

    def test_a_plan_that_names_no_test_says_so(self):
        none = FULL_PLAN.replace("New-behavior tests — must be observed failing first:" + NL
                                 + "- t" + NL, "New-behavior tests: none — refactor" + NL)
        self.assertEqual(["check-plan: cases. p.md names no test, so there is no case to "
                          "list."], self.cases(none))

    def test_it_takes_the_plan_and_nothing_else(self):
        (self.dir / "p.md").write_text(EXAMPLE, encoding="utf-8", newline=NL)
        usage = ("check-plan: --cases takes the plan's path and nothing else: "
                 "`check-plan.py <plan-path> --cases`. It reads the plan and writes nothing.")
        for args, said in ((("--cases",), usage),
                           (("-", "--cases"), usage),
                           (("p.md", "extra.md", "--cases"), usage),
                           (("missing.md", "--cases"), "check-plan: --cases cannot read "
                                                       "missing.md.")):
            with self.subTest(args):
                r = self.ask(*args)
                self.assertEqual(2, r.returncode, r.stdout)
                self.assertEqual([said], r.stdout.rstrip(NL).split(NL))
        (self.dir / "folder.md").mkdir()
        r = self.ask("folder.md", "--cases")
        self.assertEqual(2, r.returncode, r.stdout)
        self.assertEqual(["check-plan: --cases cannot read folder.md."],
                         r.stdout.rstrip(NL).split(NL))

    def test_a_trivial_declaration_has_no_cases(self):
        (self.dir / "p.md").write_text("Risk: trivial — typo in a log message. Skipping the "
                                       "plan gate." + NL, encoding="utf-8")
        r = self.ask("p.md", "--cases")
        self.assertEqual(2, r.returncode, r.stdout)
        self.assertEqual(["check-plan: --cases has nothing to list for a trivial-risk "
                          "declaration: it names no test."], r.stdout.rstrip(NL).split(NL))

    def test_it_writes_nothing(self):
        (self.dir / "p.md").write_text(EXAMPLE, encoding="utf-8", newline=NL)
        before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
        r = self.ask("p.md", "--cases")
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.dir.iterdir()})


NOTE = "check-plan: NOTE — items under `Proceeding unless you object`"
_CP_SPEC = importlib.util.spec_from_file_location("cp_proceeding", SCRIPT)
CP = importlib.util.module_from_spec(_CP_SPEC)
_CP_SPEC.loader.exec_module(CP)


class ProceedingAtTheGateTests(unittest.TestCase):
    """0.66.0, the owner's request: the gate prints the plan's own judgment
    calls, `Proceeding unless you object`, under the `Risk:` line, in the shape
    the hand-over gives its calls, and the list says nothing twice. Until then
    the block stopped above the list, and its words were on screen at 12 of
    117 pilot gates."""

    START, END = GatePresentationTests.START, GatePresentationTests.END
    setUp = AmendmentGateTests.setUp
    run_plan = AmendmentGateTests.run_plan
    gate = AmendmentGateTests.gate
    block = AmendmentGateTests.block
    record = AmendmentGateTests.record
    approved = AmendmentGateTests.approved
    CALL = ("1. A partial capture goes through the capture route as it is, with no route "
            "of its own. The other way leaves that route's contract untouched and gives "
            "clients a second route to call.")
    # The format's example until 0.66.0: two bullets, each a flow step said again.
    REPEATS = ("- Reject zero and negative capture amounts." + NL
               + "- Prevent a second capture of the released remainder.")

    def tearDown(self):
        shutil.rmtree(str(self.dir), True)

    def note(self, r):
        """The note's lines, the first one included, or [] when there is none."""
        out = r.stdout.split(NL)
        at = next((i for i, l in enumerate(out) if l.startswith(NOTE)), None)
        if at is None:
            return []
        end = next((i for i in range(at + 1, len(out)) if not out[i].startswith("  item ")),
                   len(out))
        return out[at:end]

    # ---------------------------------------------------------- on the gate
    def test_the_list_stands_under_the_break_check_and_above_the_hold_out(self):
        r = self.gate(EXAMPLE)
        self.assertEqual(0, r.returncode, r.stdout)
        lines = self.block(r).split(NL)
        self.assertIn("Proceeding unless you object", lines, "the gate does not print the list")
        at = lines.index("Proceeding unless you object")
        self.assertEqual([self.CALL, "", "Hold-out"], lines[at + 1:at + 4])
        risk = next(i for i, l in enumerate(lines) if l.startswith("Risk: "))
        check = next(i for i, l in enumerate(lines) if l.startswith("Break check: "))
        self.assertLess(risk, check)
        self.assertEqual(at - 2, check, "the list does not follow the break check")

    def test_the_list_ends_where_amendments_begin(self):
        """`Amendments` ends a section from 0.66.0. The format puts it right
        after the list when a plan has no `Decisions confirmed in session`, and
        without the boundary every amendment reached the gate as one more
        call, and made the list read as changed."""
        self.assertEqual("Proceeding unless you object" + NL + self.CALL,
                         CP._gate_visible(with_amendment(EXAMPLE, ENTRY))[
                             "Proceeding unless you object"])
        rev = self.approved(EXAMPLE)
        r = self.gate(with_amendment(EXAMPLE, ENTRY))
        self.assertEqual(0, r.returncode, r.stdout)
        b = self.block(r)
        self.assertEqual(1, b.count("A1, at the phase 2 checkpoint"), b)
        self.assertIn(f"Otherwise unchanged since revision {rev}: the decision summary, the "
                      "`Risk:` line, Proceeding unless you object, Hold-out,", b)

    def test_a_call_that_opens_with_a_sections_word_stays_in_the_list(self):
        """Every section pattern accepts a bullet and an indent, so a call that
        opened with a section's word ended the list there, and the gate printed
        what came before it as the whole list. Two of the pilot's 118 lists
        lost a call that way. Inside the list a bullet, a number or an indented
        line is a call, never the start of another section, so a call that
        opens with `Assumptions` no longer stands in for that section either."""
        calls = (self.CALL + NL
                 + "   Contract changes stay additive, so no client has to move." + NL
                 + "- Hold-out tests stay sealed until review. The other way runs them at once." + NL
                 + "- Risk: the remainder may lapse before a capture. The other way holds it." + NL
                 + "- Assumptions stay as the plan writes them. The other way asks first.")
        plan = EXAMPLE.replace(self.CALL, calls)
        visible = CP._gate_visible(plan)
        self.assertEqual("Proceeding unless you object" + NL + calls,
                         visible["Proceeding unless you object"])
        self.assertEqual(CP._gate_visible(EXAMPLE)["Assumptions"], visible["Assumptions"])
        r = self.gate(plan)
        self.assertEqual(0, r.returncode, r.stdout)
        lines = self.block(r).split(NL)
        self.assertIn("Proceeding unless you object", lines, "the gate does not print the list")
        at = lines.index("Proceeding unless you object")
        want = calls.split(NL) + ["", "Hold-out"]
        self.assertEqual(want, lines[at + 1:at + 1 + len(want)])

    def test_a_section_written_as_a_bullet_still_starts_where_the_list_has_ended(self):
        """The calls end at the next section's heading, so a section the plan
        writes as a bullet further down is that section again; and a hold-out
        written as a bullet straight after the calls is still the hold-out,
        since `holdout_block` finds it by its shape."""
        gaps = "Known gaps" + NL + "- `settlement-batch` has no consumer contract; only `checkout-web` is pinned."
        self.assertIn(gaps, EXAMPLE)
        bullet = "- Known gaps: `settlement-batch` has no consumer contract; only `checkout-web` is pinned."
        visible = CP._gate_visible(EXAMPLE.replace(gaps, bullet))
        self.assertIn("Known gaps", visible)
        self.assertEqual(bullet, visible["Known gaps"])
        hold = "Hold-out: not required — read path" + NL
        self.assertIn(hold, FULL_PLAN)
        plan = FULL_PLAN.replace(hold, "").replace(
            "- zero capture rejected" + NL, "- zero capture rejected" + NL + "- " + hold)
        visible = CP._gate_visible(plan)
        self.assertEqual("Proceeding unless you object:" + NL + "- zero capture rejected",
                         visible["Proceeding unless you object"])
        self.assertEqual("- " + hold.strip(), visible.get("Hold-out"))

    def test_a_changed_call_that_opens_with_a_sections_word_shows_in_the_delta(self):
        """Cut off, a call changed by an amendment never reached the block, and
        the block named the list as unchanged."""
        calls = self.CALL + NL + "- Contract changes stay additive. The other way versions the route."
        before = EXAMPLE.replace(self.CALL, calls)
        self.approved(before)
        after = before.replace("versions the route.", "adds a second route.")
        entry = "- A1, at the gate. Old: versions the route. New: adds a second route."
        r = self.gate(with_amendment(after, entry))
        self.assertEqual(0, r.returncode, r.stdout)
        lines = self.block(r).split(NL)
        self.assertIn("- Contract changes stay additive. The other way adds a second route.", lines)
        self.assertIn("Changed since then, and shown in full above: Proceeding unless you "
                      "object.", lines)

    def test_only_a_heading_on_its_own_line_is_an_amendments_boundary(self):
        """A line of prose that opens with the word, or a title that does, ended
        the section it stood in: a flow lost its walks, and a titled plan that
        passed before failed. The heading counts with a bracket or a colon,
        with no entry under it yet; and a title that is the heading alone is
        refused as a title, as one that opens with any section's name is."""
        prose = "Amendments to a capture are not possible once it is captured."
        plan = EXAMPLE.replace("Current flow" + NL, prose + NL + "Current flow" + NL, 1)
        self.assertIn("Flow after change", CP._gate_visible(plan)["Behavior flow"])
        title = "# A merchant may capture less than was authorized"
        self.assertIn(title, EXAMPLE)
        r = run(EXAMPLE.replace(title, "# Amendments to a capture keep the original authorization", 1))
        self.assertEqual(0, r.returncode, r.stdout)
        r = run(EXAMPLE.replace(title, "# Amendments", 1))
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertIn("which reads as a section, not as a title", r.stdout)
        bracket = EXAMPLE.replace("Risk level:", "Amendments (none yet):" + NL + "Risk level:", 1)
        self.assertEqual("Proceeding unless you object" + NL + self.CALL,
                         CP._gate_visible(bracket)["Proceeding unless you object"])

    def test_an_amendments_heading_with_words_ends_the_list_and_holds_the_entries(self):
        """A heading that carries words, with its entries straight under it, is
        the heading for both of its readers: the list ends there, and after an
        amendment the block shows the entry once and the list as unchanged."""
        self.approved(EXAMPLE)
        other = EXAMPLE.replace("returns `409` with no state change",
                                "returns `422` with no state change", 1)
        self.assertNotEqual(EXAMPLE, other)
        entry = "- A1, at the gate. Old: a later capture returns `409`. New: it returns `422`."
        amended = other.replace(self.CALL + NL, self.CALL + NL + "Amendments since approval:"
                                + NL + entry + NL, 1)
        self.assertEqual("Proceeding unless you object" + NL + self.CALL,
                         CP._gate_visible(amended)["Proceeding unless you object"])
        self.assertEqual([entry], CP.amendment_entries(amended))
        r = self.gate(amended)
        self.assertEqual(0, r.returncode, r.stdout)
        block = self.block(r)
        self.assertEqual(1, block.count("Old: a later capture returns `409`"), block)
        changed = [l for l in block.split(NL) if l.startswith("Changed since then")]
        self.assertTrue(changed, block)
        self.assertNotIn("Proceeding unless you object", changed[0])

    def test_a_title_that_opens_with_amendments_leaves_the_entries_to_the_heading(self):
        """A title that opens with the word is no heading for either reader:
        the plan passes, and at its first amendment the entries are read under
        `Amendments`, not under the title, where there are none."""
        title = "# A merchant may capture less than was authorized"
        self.assertIn(title, EXAMPLE)
        titled = EXAMPLE.replace(title, "# Amendments to a capture keep the original authorization")
        self.approved(titled)
        other = titled.replace("returns `409` with no state change",
                               "returns `422` with no state change", 1)
        entry = "- A1, at the gate. Old: a later capture returns `409`. New: it returns `422`."
        amended = with_amendment(other, entry)
        self.assertEqual([entry], CP.amendment_entries(amended))
        r = self.gate(amended)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn(entry, self.block(r))

    def test_a_changed_list_is_shown_in_full_after_an_amendment(self):
        self.approved(EXAMPLE)
        other = self.CALL.replace("a second route", "a route of their own")
        entry = ("- A1, at the gate. Old: clients get a second route. "
                 "New: clients get a route of their own.")
        r = self.gate(with_amendment(EXAMPLE.replace(self.CALL, other), entry))
        self.assertEqual(0, r.returncode, r.stdout)
        lines = self.block(r).split(NL)
        self.assertIn("Proceeding unless you object", lines, "the delta does not show the list")
        at = lines.index("Proceeding unless you object")
        self.assertEqual(other, lines[at + 1])
        self.assertIn("Changed since then, and shown in full above: Proceeding unless you "
                      "object.", lines)

    # ---------------------------------------------------------- said twice
    def test_items_that_repeat_a_flow_step_are_named_and_the_plan_still_passes(self):
        r = run(EXAMPLE.replace(self.CALL, self.REPEATS))
        self.assertEqual(0, r.returncode, r.stdout)
        note = self.note(r)
        self.assertEqual(3, len(note), r.stdout)
        self.assertTrue(note[1].startswith(
            "  item 1: '- Reject zero and negative capture amounts.' — Behavior flow: "
            "'- Zero, negative, and over-authorized amounts stay rejected;"), note[1])
        self.assertTrue(note[2].startswith(
            "  item 2: '- Prevent a second capture of the released remainder.' — "
            "Behavior flow: '4. (new) A later capture, including of the released "
            "remainder,"), note[2])

    def test_an_item_that_repeats_a_line_of_the_top_is_named_against_it(self):
        """A word's ending does not hide it: `deciding` is `decide` again."""
        line = "'2. Decide the hold-out: write the 2 sealed tests, or decline.'"
        for item in ("- Decide the hold-out: write the 2 sealed tests, or decline.",
                     "- Deciding the hold-out: writing the 2 sealed tests, or declining."):
            r = run(EXAMPLE.replace(self.CALL, item))
            self.assertEqual(0, r.returncode, r.stdout)
            self.assertEqual(["  item 1: " + repr(item) + " — the decision summary: " + line],
                             self.note(r)[1:])

    def test_an_item_that_answers_the_blocking_question_is_named_against_it(self):
        """`BLOCKING` is not on the gate, but the human answers it at the same
        stop: a default that answers it is the same question twice."""
        item = "- Release the authorization remainder when the original authorization expires."
        r = run(EXAMPLE.replace(self.CALL, item))
        self.assertEqual(0, r.returncode, r.stdout)
        note = self.note(r)
        self.assertEqual(2, len(note), r.stdout)
        self.assertTrue(note[1].startswith("  item 1: " + repr(item)
                                           + " — BLOCKING — I will not guess: "), note[1])

    def test_a_call_that_names_a_flow_step_and_adds_the_other_way_is_not_named(self):
        """The share is of the item's words, not of the line's: a call may name
        what a flow step names, so long as most of what it says is new. A
        short line all of whose words stand in a long call, as `Answer the
        BLOCKING question.` does here, is not a repeat of it either."""
        item = ("- A later capture, including of the released remainder, returns `409`; the "
                "other way returns `422` and lets clients retry with a new idempotency key.")
        r = run(EXAMPLE.replace(self.CALL, item))
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual([], self.note(r))
        self.assertEqual([], self.note(run(EXAMPLE)))
        holds = ("- Answer the BLOCKING question with the expiry default; the other way holds "
                 "the remainder until someone releases it by hand.")
        self.assertEqual([], self.note(run(EXAMPLE.replace(self.CALL, holds))))

    def test_an_item_of_fewer_than_four_words_is_not_weighed(self):
        """Under four words, one or two shared words are most of an item, and
        the note would name a short item beside any line that uses them."""
        r = run(EXAMPLE.replace(self.CALL, "- Released remainder expires."))
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual([], self.note(r))

    def test_a_list_above_the_risk_line_is_not_weighed_against_itself(self):
        """Where a plan puts the list above the `Risk:` line the top holds it,
        and the note named every call against itself."""
        block = "Proceeding unless you object" + NL + self.CALL + NL
        risk = next(l for l in EXAMPLE.split(NL) if l.startswith("Risk: "))
        plan = EXAMPLE.replace(block, "").replace(risk, block + NL + risk, 1)
        self.assertLess(plan.index("Proceeding unless you object"), plan.index(risk))
        r = run(plan)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual([], self.note(r))

    def test_no_note_in_a_run_that_checks_an_approved_plan(self):
        """`--post-approval` and `--approval` with its record say the plan is
        approved, and `--from-description` is the CI recipe, after approval:
        none of them has an approval log beside it."""
        asked = ("BLOCKING — I will not guess" + NL + "- What happens to the released "
                 "authorization remainder? Recommended answer: release it when the original "
                 "authorization expires." + NL)
        self.assertIn(asked, EXAMPLE)
        plan = EXAMPLE.replace(self.CALL, self.REPEATS).replace(
            asked, "BLOCKING — I will not guess: none — answered before approval" + NL)
        self.assertEqual(3, len(self.note(run(plan))))
        for flag in ("--post-approval", "--from-description"):
            r = run(plan, [flag])
            self.assertEqual(0, r.returncode, flag + NL + r.stdout)
            self.assertEqual([], self.note(r), flag)
        record = self.dir / "approval.log"
        record.write_text(f'Approved by: "looks right, go"; plan: p.md@{revision(plan)}. '
                          f'gate-token: {gate_token_of(plan)}.' + NL, encoding="utf-8")
        r = run(plan, ["--approval", str(record)])
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual([], self.note(r), "--approval")

    def test_no_note_once_the_plan_is_approved(self):
        """After approval an edit to the plan is an amendment, and a note that
        invites one for a line said twice would cost the human a gate."""
        plan = EXAMPLE.replace(self.CALL, self.REPEATS)
        self.assertEqual(3, len(self.note(self.gate(plan))))
        self.approved(plan)
        r = self.run_plan()
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertEqual([], self.note(r))


# A spec as brainstorming writes one into the plan folder: a title, a blank
# line, a line the categorical pattern matches, as every file in the pilot's
# plan folders had, two headings a plan has too, and headings of its own. The
# cold read of 0.66.2 took this shape for a plan: read across lines, the
# `risk level` pattern began on the blank line, the categorical line was not
# excluded, and it made the third section.
SPEC = NL.join([
    "# A capture may be less than was authorized",
    "",
    "Risk: normal \u00b7 contract: additive \u00b7 hold-out: not required",
    "",
    "## Goals",
    "- A merchant may capture less than was authorized.",
    "",
    "## Assumptions",
    "- The authorization is still open.",
    "",
    "## Verification",
    "The capture route takes an amount, and the rest of the authorization is released.",
    "",
])


class PlanShapeTests(unittest.TestCase):
    """Plan folders keep specs, designs and notes beside the plans. After a
    compaction the resume hook took a spec for the plan, and `--next`, which
    lints whatever it is given, sent the agent to fix it at step 5.4."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)

    def test_a_plan_reads_as_a_plan_and_a_spec_does_not(self):
        self.assertTrue(CP.is_plan(EXAMPLE))
        self.assertTrue(CP.is_plan(FULL_PLAN))
        self.assertFalse(CP.is_plan(SPEC))

    def test_three_of_the_required_sections_make_a_plan(self):
        """Every pilot plan holds at least eight of them, and every other file
        in the plan folders one at the most. A section quoted in a fence does
        not count, here or in the lint."""
        two = NL.join(["# Capture notes", "",
                       "Business requirement: one capture below the authorized amount.",
                       "Known gaps: none.", ""])
        self.assertFalse(CP.is_plan(two))
        self.assertTrue(CP.is_plan(two + "Assumptions: none." + NL))
        self.assertFalse(CP.is_plan(two + NL.join(["```", "Assumptions: none.", "```", ""])))

    def test_a_run_of_blank_lines_costs_no_more_than_its_length(self):
        """Read across lines, `^\\s*` at each blank line ran on through every
        blank line after it, so a long run of them cost its length squared:
        0.4 seconds at a thousand, minutes at twenty thousand, and each hook
        reads every file in the plan folder. Ten thousand took a minute."""
        import time
        started = time.perf_counter()
        self.assertFalse(CP.is_plan(NL * 10000 + "Business requirement: x" + NL))
        self.assertLess(time.perf_counter() - started, 5)

    def test_next_says_a_spec_is_not_a_plan(self):
        spec = self.dir / "orders.spec.md"
        spec.write_text(SPEC, encoding="utf-8")
        found = CP.next_step(str(spec))
        self.assertEqual(2, found["code"])
        self.assertIn("not a plan", found["why"])
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        r = subprocess.run([sys.executable, SCRIPT, str(spec), "--next"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60, env=env)
        self.assertEqual(2, r.returncode, r.stdout)
        self.assertIn("check-plan: --next cannot say where this stands: this file holds "
                      "fewer than 3 of the sections a plan requires, so it is not a plan.",
                      r.stdout)


class PinWalkTests(unittest.TestCase):
    """A pin not written yet sends the checker through the repository for its
    name in some other test file. Each file there that was neither a test nor
    a contract looked for the ADR directories again, which starts git and
    walks the whole tree: once per file. A real run took about 100 seconds."""

    PLAN = NL.join([
        "Preservation pins",
        "- `pin_not_written_yet` \u2014 legacy behavior",
        "  - covers: what the code does today.",
        "  - flow: 1.",
        "  - path: `tests/test_pinned.py`.",
        "- `pin_written_elsewhere` \u2014 legacy behavior",
        "  - covers: another thing the code does today.",
        "  - flow: 1.",
        "  - path: `tests/test_pinned.py`.",
        "",
    ])

    def test_the_walk_reads_the_tree_once_and_starts_no_git(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(root), True)
        for i in range(30):
            folder = root / "src" / f"m{i // 10}"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"f{i}.txt").write_text("plain" + NL, encoding="utf-8")
        (root / "tests").mkdir()
        (root / "tests" / "test_pinned.py").write_text(
            "def test_other():" + NL + "    pass" + NL, encoding="utf-8")
        (root / "tests" / "test_elsewhere.py").write_text(
            "def pin_written_elsewhere():" + NL + "    pass" + NL, encoding="utf-8")
        walks, gits = [], []
        real_walk, real_run = os.walk, subprocess.run

        def walk(*a, **k):
            walks.append(a[0] if a else k.get("top"))
            return real_walk(*a, **k)

        def run_(args, *a, **k):
            if args and args[0] == "git":
                gits.append(list(args))
            return real_run(args, *a, **k)

        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(os, "walk", walk), \
                mock.patch.object(subprocess, "run", run_):
            wrong, unwritten = CP.pin_path_findings(self.PLAN, str(root))
        self.assertEqual([("pin_not_written_yet", "tests/test_pinned.py")], unwritten)
        self.assertEqual([("pin_written_elsewhere", ["tests/test_elsewhere.py"])],
                         [(w[0], w[3]) for w in wrong])
        self.assertEqual(1, len(walks), walks)
        self.assertEqual([], gits)


class TurnsGreenNoteTests(unittest.TestCase):
    """A real plan noted something after the list a `turns green:` clause
    names, and failed as an UNKNOWN TEST: every backticked name to the end of
    the slice bullet was read as a test. After the full stop that ends the
    list a name is still a claim when a test bullet carries it or nearly does,
    and any other name is the note's, which a NOTE says. Both cold reads of
    0.66.2 found a shape that let a claim pass as a note."""

    FIRST = "turns green: `capture_succeeds_when_amount_is_below_authorized`."
    LAST = "turns green: `capture_fails_when_released_remainder_is_recaptured`."

    def plan(self, old, new):
        self.assertEqual(1, EXAMPLE.count(old), old)
        return EXAMPLE.replace(old, new, 1)

    def test_a_note_after_the_list_is_not_read_as_a_test(self):
        for note, names in ((". `CaptureService` keeps its public shape.", "`CaptureService`"),
                            (". `CaptureService` and `CaptureResult` keep their public shape.",
                             "`CaptureService`, `CaptureResult`")):
            r = run(self.plan(self.FIRST, self.FIRST[:-1] + note))
            self.assertEqual(0, r.returncode, note + NL + r.stdout)
            self.assertIn("check-plan: NOTE \u2014 read as a note, not as a test, after the full "
                          "stop that ends a `turns green:` list, because no test bullet "
                          "carries the name: " + names + " (slice "
                          "`payments/domain/CaptureService.cs`).", r.stdout)

    def test_only_a_full_stop_ends_the_list(self):
        """A semicolon parted two tests in 20 pilot clauses, a colon in 20, and
        neither came before a name that was surely a note. The cold read's
        plan listed a test with no bullet after a semicolon, and it passed."""
        for sign in ("; ", ": ", " (", " \u2014 ", " \u2013 ", " - ", "\u2014", " ["):
            r = run(self.plan(self.FIRST, self.FIRST[:-1] + sign
                              + "`capture_succeeds_when_amount_is_partial`."))
            self.assertEqual(1, r.returncode, repr(sign) + NL + r.stdout)
            self.assertIn("UNKNOWN TEST in `turns green:` \u2014 "
                          "capture_succeeds_when_amount_is_partial", r.stdout, repr(sign))

    def test_a_list_down_the_page_is_one_list(self):
        """Each sub-bullet under `turns green:` is an item of the list, and its
        own full stop ends only that item. The first build read a sub-bullet's
        `- ` as a spaced hyphen and its `2. ` as a full stop; the repair after
        it let an item ending in a full stop end the whole list. Either way an
        item after the first was a note, and a test it named with no bullet
        passed."""
        unlisted = "capture_is_refused_for_a_closed_authorization"
        for first, second in (("- ", "- "), ("* ", "* "), ("+ ", "+ "),
                              ("1. ", "2. "), ("1) ", "2) ")):
            for tail in ("", " \u2014 the smallest amount.",
                         " \u2014 the smallest amount. `CaptureService` keeps its shape."):
                listed = ("turns green:" + NL
                          + "  " + first + "`capture_succeeds_when_amount_is_one_cent`" + tail + NL
                          + "  " + second + "`capture_fails_when_released_remainder_is_recaptured`"
                          + tail)
                r = run(self.plan(self.LAST, listed))
                self.assertEqual(0, r.returncode, repr((first, tail)) + NL + r.stdout)
                r = run(self.plan(self.LAST, listed.replace(
                    "capture_fails_when_released_remainder_is_recaptured", unlisted)))
                self.assertEqual(1, r.returncode, repr((first, tail)) + NL + r.stdout)
                self.assertIn("UNKNOWN TEST in `turns green:` \u2014 " + unlisted, r.stdout,
                              repr((first, tail)))

    def test_a_full_stop_ends_the_list_only_with_a_space_after_it(self):
        """The hint and the docs say a full stop and a space; a full stop
        right before the next name is part of how the list is written."""
        unlisted = "capture_is_refused_for_a_closed_authorization"
        for sign in (".", ", e.g. ", ", i.e. "):
            r = run(self.plan(self.FIRST, self.FIRST[:-1] + sign + "`" + unlisted + "`."))
            self.assertEqual(1, r.returncode, repr(sign) + NL + r.stdout)
            self.assertIn("UNKNOWN TEST in `turns green:` \u2014 " + unlisted, r.stdout, repr(sign))

    def test_a_name_inside_the_list_is_still_a_claim(self):
        r = run(self.plan(self.FIRST, self.FIRST[:-1] + ", `CaptureService`."))
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertIn("UNKNOWN TEST in `turns green:` \u2014 CaptureService", r.stdout)
        self.assertIn("The list after `turns green:` runs to its first full stop and space, "
                      "not counting the closing full stop of an abbreviation dotted between its "
                      "letters, such as `e.g.`. A sub-bullet under it, and a second `turns "
                      "green:`, each start the list again. After that full stop, a backticked "
                      "name is a test when a test bullet carries it or nearly does, as a "
                      "misspelling would, and a wildcard still makes the clause vague; any other "
                      "name is read as a note.", r.stdout)

    def test_a_test_named_after_a_break_is_still_claimed(self):
        """The last slice's test, named only after a full stop: still a claim,
        so no test is left without an owner."""
        r = run(self.plan(self.LAST, "turns green: `capture_succeeds_when_amount_is_one_cent`. "
                                     "With it, `capture_fails_when_released_remainder_is_recaptured`."))
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertNotIn("check-plan: NOTE \u2014 read as a note", r.stdout)

    def test_a_second_turns_green_starts_its_list_again(self):
        """Found by the third cold read of 0.66.2: the first name of a second
        `turns green:` clause after the full stop was read as a note, so a test
        with no bullet passed, on the line or on the next one."""
        unlisted = "capture_is_refused_for_a_closed_authorization"
        for joint in (". After the backfill, turns green: `",
                      "." + NL + "  After the backfill it turns green: `"):
            r = run(self.plan(self.FIRST, self.FIRST[:-1] + joint + unlisted + "`."))
            self.assertEqual(1, r.returncode, repr(joint) + NL + r.stdout)
            self.assertIn("UNKNOWN TEST in `turns green:` \u2014 " + unlisted, r.stdout, repr(joint))
            self.assertNotIn("check-plan: NOTE \u2014 read as a note", r.stdout, repr(joint))

    def test_a_name_further_from_every_test_is_the_notes(self):
        """A name read as a misspelling lets about one letter in ten differ
        (NEAR). One that differs from the closest test bullet's by more, here
        by a word, is the note's even when it reads like a test."""
        other = "capture_succeeds_when_amount_is_one_dollar"
        r = run(self.plan(self.FIRST, self.FIRST[:-1] + ". Not `" + other + "`, which comes later."))
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("check-plan: NOTE \u2014 read as a note", r.stdout)
        self.assertIn("`" + other + "`", r.stdout)

    def test_a_misspelt_name_after_the_full_stop_is_still_a_claim(self):
        """A name after the full stop that nearly matches a test bullet's is a
        misspelt claim, not a note. Read as a note, it passed whenever another
        slice claimed the real test, and the NOTE printed outside the gate
        block, where the human does not read."""
        misspelt = "capture_fails_when_released_remainder_is_recaptued"
        for old, new in (
                (self.LAST, "turns green: `capture_succeeds_when_amount_is_one_cent`. "
                            "With it, `" + misspelt + "`."),
                (self.FIRST, self.FIRST[:-1] + ". With it, `" + misspelt + "`.")):
            r = run(self.plan(old, new))
            self.assertEqual(1, r.returncode, r.stdout)
            self.assertIn("UNKNOWN TEST in `turns green:` \u2014 " + misspelt, r.stdout)
            self.assertNotIn("check-plan: NOTE \u2014 read as a note", r.stdout)

    def test_a_wildcard_after_a_break_is_still_vague(self):
        r = run(self.plan(self.FIRST, self.FIRST[:-1] + ". Also every `capture_*` test."))
        self.assertEqual(1, r.returncode, r.stdout)
        self.assertIn("VAGUE OWNERSHIP", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=1)
