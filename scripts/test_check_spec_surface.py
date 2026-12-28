#!/usr/bin/env python3
"""Tests for check-spec-surface.py — the executable spec of the classifier.

Run:  python3 scripts/test_check_spec_surface.py   (or via pytest)
Feeds synthetic `git diff --name-status -M` text and asserts the classifier's
inventory and exit codes. The interesting cases are the ones the hook is
structurally blind to: renames, deletions, and Bash-lane edits that only the
diff can see.
"""

import os
import shutil
import subprocess
import sys
import re
import re as _re_mod
import tempfile
import unittest
from pathlib import Path

SCRIPT = str(Path(__file__).resolve().parent / "check-spec-surface.py")


def run(text, env_extra=None):
    env = dict(os.environ, **(env_extra or {}))
    return subprocess.run([sys.executable, SCRIPT, "-"],
                          input=text, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=15, env=env)


TAB = chr(9)
NL = chr(10)

def quoted(path):
    """A backticked path, written without a literal backtick in source."""
    return chr(96) + path + chr(96)


def _norm(s):
    """Numbers and f-string interpolations collapse to a placeholder."""
    s = _re_mod.sub(r"\{[^}]*\}", "#", s)
    return _re_mod.sub(r"\d+", "#", s)


class SpecSurfaceTests(unittest.TestCase):

    def test_modified_test_file_touches_surface(self):
        r = run("M\ttests/CaptureTests.cs\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Test surface", r.stdout)
        self.assertIn("modified: tests/CaptureTests.cs", r.stdout)

    def test_deleted_test_flagged_as_dropped_requirement(self):
        r = run("D\ttests/CaptureTests.cs\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("silently dropped requirement", r.stdout)

    def test_rename_within_test_surface(self):
        r = run("R100\ttests/OldTests.cs\ttests/NewTests.cs\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("renamed: tests/OldTests.cs -> tests/NewTests.cs", r.stdout)

    def test_rename_out_of_test_surface_treated_as_deletion(self):
        r = run("R100\ttests/CaptureTests.cs\tsrc/Capture.cs\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("renamed OUT of test surface", r.stdout)
        self.assertIn("treat as a deletion", r.stdout)

    def test_contract_and_pact_classified(self):
        r = run("M\tcontracts/openapi.yaml\nM\tpacts/checkout.pact.json\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Contract surface (2)", r.stdout)
        self.assertIn("consumer contract", r.stdout)

    def test_adr_is_review_surface(self):
        r = run("M\tdocs/adr/0007-payments-in-domain-layer.md\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ADR surface", r.stdout)

    def test_fixture_under_tests_dir_is_test_surface(self):
        # mirrors the hook's 0.4.1 fixture rule: data under tests/ is spec
        r = run("M\ttests/fixtures/capture_response.json\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Test surface", r.stdout)

    def test_plain_source_change_is_clean(self):
        r = run("M\tsrc/Payments/Capture.cs\nA\tsrc/Payments/Refund.cs\n")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no test/contract/ADR surface touched", r.stdout)
        self.assertIn("Other files touched: 2", r.stdout)

    def test_env_override_shared_with_hook_contract(self):
        r = run("M\tquality/capture.robot\n",
                env_extra={"CTDD_TEST_PATTERNS": r"(^|/)quality/;\.robot$"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("Test surface", r.stdout)

    def test_empty_diff_refuses_a_verdict_unless_allowed(self):
        """CHANGED REQUIREMENT (was: empty diff is clean, exit 0).

        Empty stdin from a failed `git diff` is indistinguishable from a
        genuinely empty diff, and the skill's own pipeline had no error check —
        so a broken baseline produced 'no surface touched', exit 0, with a
        modified test sitting in the tree. A caller that really means empty now
        says so with --allow-empty.
        """
        r = run("")
        self.assertEqual(r.returncode, 2)
        self.assertIn("empty input", r.stdout)
        r2 = subprocess.run([sys.executable, SCRIPT, "-", "--allow-empty"],
                            input="", capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        self.assertEqual(r2.returncode, 0)

    def test_help_exits_zero(self):
        r = subprocess.run([sys.executable, SCRIPT, "--help"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        self.assertEqual(r.returncode, 0)
        self.assertIn("name-status", r.stdout)

    def test_missing_authoritative_hook_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            scripts = Path(d) / "scripts"
            scripts.mkdir()
            copied = scripts / "check-spec-surface.py"
            copied.write_text(Path(SCRIPT).read_text(encoding="utf-8"), encoding="utf-8")
            diff = Path(d) / "diff.txt"
            diff.write_text("M\tsrc/PaymentTests.cs\n", encoding="utf-8")
            r = subprocess.run([sys.executable, str(copied), str(diff)],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        self.assertEqual(r.returncode, 2)
        self.assertIn("authoritative patterns", r.stderr)
        self.assertNotIn("Verdict:", r.stdout)

    def test_invalid_pattern_override_fails_closed(self):
        r = run("M\tsrc/PaymentTests.cs\n", env_extra={"CTDD_TEST_PATTERNS": "["})
        self.assertEqual(r.returncode, 2)
        self.assertIn("invalid regex", r.stderr)
        self.assertNotIn("Verdict:", r.stdout)

class GitModeTests(unittest.TestCase):
    """--git must not be a quieter way to reopen the new-test blind spot."""

    def test_git_mode_reports_an_untracked_test_file(self):
        import subprocess, tempfile, os, sys
        repo = tempfile.mkdtemp()
        run = lambda *a: subprocess.run(a, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
        run("git", "init", "-q"); run("git", "config", "user.email", "t@t")
        run("git", "config", "user.name", "t")
        Path(repo, "readme.md").write_text("x", encoding="utf-8")
        run("git", "add", "-A"); run("git", "commit", "-qm", "init")
        os.makedirs(os.path.join(repo, "tests"), exist_ok=True)
        Path(repo, "tests", "test_capture.py").write_text("def test_x(): pass", encoding="utf-8")
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "check-spec-surface.py")
        r = subprocess.run([sys.executable, script, "--git"], cwd=repo,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertIn("test_capture.py", r.stdout,
                      "an untracked new test must appear in --git output")


class RoutingSkillStructureTests(unittest.TestCase):
    """`ctdd-routing` decides which workflow owns a request; its spec contract says what a
    spec must contain once `brainstorming` is the route. v0.50.0 moved the contract into a
    conditional reference because it had grown to half the skill body. That move is only
    safe while the routing decisions stay in the always-loaded skill — the v0.14.0 defect
    in `ctdd-change` was this same move made wrongly, and nothing caught it. The last test
    is the one that matters most: the contract's own elements are now enumerated, so a later
    trim that drops one fails here instead of silently shipping a spec with a hole in it."""

    ROUTES = ["it implements directly, with no design doc",
              "both hand off to `ctdd-change` instead",
              "Approving the spec is not approving a plan either"]

    ELEMENTS = ["The requirement in one or two sentences",
                "Success stated as observable behavior",
                "Constraints that bound the solution",
                "Measured facts about the system being changed or replaced",
                "Options considered and why each lost",
                "What is explicitly out of scope, and why each item is out",
                "the split and its dependency order",
                "Keep out the shape of code that does not exist yet",
                # The exemption, not just the prohibition. A probe showed the
                # whole suite stays green with this sentence trimmed, and the
                # keep-out then reverts to absolute - which is the hole v0.50.0
                # closed by replacing the ambiguous `guessing` qualifier. It is
                # what licenses a spec to name the code a constraint is about,
                # so the rule is only survivable while it survives.
                "Naming an existing artifact",
                # The conversation half of the altitude rule. The document half
                # above could not catch a design conversation that had already
                # drifted into interface and class names, because the document
                # did not exist yet; only the human caught it.
                "This altitude is the conversation's as well as the document's"]

    def setUp(self):
        self.base = Path(__file__).resolve().parents[1] / "skills" / "ctdd-routing"
        self.skill = (self.base / "SKILL.md").read_text(encoding="utf-8")
        self.contract = (self.base / "references" / "spec-contract.md").read_text(encoding="utf-8")

    def test_the_contract_path_names_the_skill_that_owns_it(self):
        """A bare `references/x.md` is unambiguous inside a skill's own steps. This
        one sits in a bullet whose whole subject is `brainstorming`, a skill in
        another plugin — which ships no `references/` directory at all. An agent
        resolved the path there, found nothing, reported that the contract did not
        exist in brainstorming 6.3.0, and fell back to mirroring an unrelated
        document. The file existed the whole time and the bundling guard below was
        green: it checks that the file is there, not that a reader can find it."""
        self.assertIn("this skill's `references/spec-contract.md`", self.skill,
                      "the contract path must name its owner — read bare, inside a "
                      "bullet about another plugin's skill, it resolves to that plugin")

    def test_the_contract_loads_at_route_choice_not_at_write_time(self):
        """`brainstorming` holds its design conversation before it writes anything,
        so a contract loaded only `before writing the spec` arrives after the
        conversation it governs is over. The contract's own first line says to read
        it once brainstorming is the chosen route; the skill must agree."""
        self.assertIn("Once brainstorming is the chosen route", self.skill)
        self.assertNotIn("Before writing the spec, read", self.skill,
                         "loading the contract at spec-writing time puts it after "
                         "the design conversation, which is what it has to govern")

    def _upstream_brainstorming(self):
        """The installed upstream skill routing pins by its own wording: newest cached
        version, or None when superpowers is not in this machine's plugin cache.
        CTDD_PLUGIN_CACHE points the locator elsewhere, so the guard can be probed
        against a mangled copy instead of the user's real cache."""
        root = Path(os.environ.get("CTDD_PLUGIN_CACHE")
                    or Path.home() / ".claude" / "plugins" / "cache")
        def vkey(path):
            return [(0, int(x)) if x.isdigit() else (1, x)
                    for x in path.parents[2].name.split(".")]
        hits = sorted(root.glob("*/superpowers/*/skills/brainstorming/SKILL.md"), key=vkey)
        return hits[-1] if hits else None

    # What routing says brainstorming does, beside upstream's own words for it.
    # Pinned to wording, never to a position. v0.53.0 pinned `Path 2 step 5` and
    # `Path 3 step 9`; superpowers 7.0.0 rebuilt the skill with no paths and no
    # per-path steps, and the guard died on its anchor without being able to say
    # which claim had gone false. One had - a small change no longer skips the
    # plan - and the other had only moved.
    UPSTREAM_PINS = [
        # Loose on purpose: 6.3.0 said `...-design.md` and commit, 7.0.2 says
        # `...-design.md`, committed. Same fact, and the claim held in both.
        ("ends at a committed spec",
         r"docs/superpowers/specs/\S+[^.]{0,20}commit"),
        ("when it judges the task quick and clear",
         r"This is a quick, clear task\. Do it"),
        ("or the human opts out of its questions",
         r"this skill is done: [^.]*through the normal workflow\."),
        ("it invokes `writing-plans` once the design doc is approved",
         r"After the design doc is approved, the next step is the plan: invoke "
         r"superpowers:writing-plans and no other skill\."),
    ]

    def test_routing_still_makes_every_claim_it_pins_upstream(self):
        """A pin whose routing half was reworded away is a pin on nothing: its
        upstream half goes on passing for a claim routing no longer makes. The
        guard this replaces never read routing at all - its messages said `routing
        says` on trust. Runs everywhere, superpowers installed or not."""
        mine = " ".join(self.skill.split())
        for claim, _ in self.UPSTREAM_PINS:
            # assertTrue, not assertIn: assertIn prints the whole skill
            self.assertTrue(claim in mine,
                            f"routing no longer says brainstorming `{claim}` - "
                            f"re-pin or drop its upstream pair")

    def test_upstream_brainstorming_still_does_what_routing_claims(self):
        """Routing rewires brainstorming's exits to `ctdd-change`, and brainstorming
        is another plugin's file, reworded without regard to this one: 7.0.0, 7.0.1
        and 7.0.2 each reworded it inside four weeks. Inert where superpowers is not
        installed; binding on the pilot machine, where a silent misroute is the cost
        being guarded. The owner declined a vendored copy on 2026-09-16, so this
        seam is permanent.

        It sees a pinned exit change or disappear, a hand-off to a skill routing
        does not rewire, and a second `normal workflow` exit, which 7.0.0 had. It
        cannot see a new exit written in words nobody pinned; that still takes a
        read of upstream's release notes."""
        skill = self._upstream_brainstorming()
        if skill is None:
            self.skipTest("superpowers is not in the plugin cache")
        version = skill.parents[2].name
        theirs = " ".join(skill.read_text(encoding="utf-8").split())
        for claim, pattern in self.UPSTREAM_PINS:
            self.assertTrue(re.search(pattern, theirs),
                            f"routing says brainstorming `{claim}`; upstream "
                            f"{version} no longer says so - re-pin routing")
        handed_to = set(re.findall(r"superpowers:([a-z-]+)", theirs))
        self.assertEqual(handed_to, {"writing-plans"},
                         f"upstream {version} hands off to a skill routing's "
                         f"brainstorming bullet does not rewire")
        self.assertEqual(theirs.count("normal workflow"), 1,
                         f"upstream {version} sends work to the normal workflow "
                         f"somewhere other than the opt-out routing names")

    def test_routing_decisions_stay_in_the_always_loaded_skill(self):
        for route in self.ROUTES:
            self.assertIn(route, self.skill,
                          f"{route} must stay in SKILL.md — it decides which lane runs")

    def test_the_contract_reference_holds_no_routing(self):
        for route in self.ROUTES:
            self.assertNotIn(route, self.contract,
                             f"{route} is workflow routing, not spec craft")

    def test_the_skill_names_the_contract_and_every_reference_is_bundled(self):
        refs = set(re.findall(r"(?<!/)\breferences/([A-Za-z0-9_.-]+\.md)", self.skill))
        self.assertIn("spec-contract.md", refs,
                      "SKILL.md must name the contract, or it is never loaded")
        for rel in refs:
            self.assertTrue((self.base / "references" / rel).exists(),
                            f"routing points at references/{rel}, which is not bundled")

    def test_the_contract_still_carries_every_element(self):
        for element in self.ELEMENTS:
            self.assertIn(element, self.contract,
                          f"the spec contract lost: {element}")


class PlanFormatExampleTests(unittest.TestCase):
    """The worked example in plan-format.md is the operative instruction - the
    preamble says anything it demonstrates is not restated as a rule - so what
    agents write is what the example shows. v0.51.0 rewrote its `Existing
    behavior` and `Behavior flow` as explanation rather than inventory, after a
    real plan followed the two-bullet example faithfully into nine by-file
    bullets that read as a lookup table. These pin the three properties that
    made the rewrite readable, because an example drifts back toward the shape
    an agent finds easiest to emit, which is a list of files."""

    def setUp(self):
        fmt = (Path(__file__).resolve().parents[1] / "skills" / "ctdd-change"
               / "references" / "plan-format.md").read_text(encoding="utf-8")
        # the worked example, not the skeleton: both carry the section names.
        # Found by its fence, not its first words: 0.64.0 rewrote those.
        self.example = re.search(r"## Complete example.*?```markdown\n(.*?)```", fmt,
                                 re.S).group(1)
        eb = self.example.index("Existing behavior" + chr(10))
        bf = self.example.index("Behavior flow" + chr(10))
        self.existing = self.example[eb:bf]
        cf = self.example.index("Current flow" + chr(10))
        self.framing = self.example[bf + len("Behavior flow" + chr(10)):cf]
        pins_at = self.example.index("Preservation pins" + chr(10))
        pins_end = self.example.index(chr(10) + chr(10), pins_at)
        self.pins = re.findall(r"^- `([^`]+)`", self.example[pins_at:pins_end], re.M)

    def test_existing_behavior_names_every_preservation_pin(self):
        """The property that makes a pin gap visible: each current behavior
        says what pins it, in the sentence describing it. A by-file inventory
        cannot show a gap - five tests and four files, cross-referenced in the
        reader's head. If every pin is named in the prose, the behavior with no
        pin is the one sentence with no test in it."""
        self.assertGreaterEqual(len(self.pins), 3, "the pins lane moved or emptied")
        for pin in self.pins:
            self.assertIn(pin, self.existing,
                          f"`{pin}` is a preservation pin the example's Existing "
                          f"behavior never names, so the example teaches an "
                          f"inventory that hides what is and is not protected")

    def test_existing_behavior_calls_out_the_unpinned_behavior_in_words(self):
        self.assertIn("no pin", self.existing,
                      "the example no longer shows how to say a behavior is "
                      "unprotected; `Pinned: none` as a label was the mechanical "
                      "form this rewrite replaced")

    def test_behavior_flow_opens_with_a_framing_sentence(self):
        """Explain, then enumerate. The old example dropped the reader straight
        into numbered steps; a sentence naming the shape of the path - and what
        the change does to it - is what let a seven-step flow be read once."""
        framing = self.framing.strip()
        self.assertTrue(framing and framing.endswith("."),
                        "nothing between `Behavior flow` and `Current flow`: the "
                        "example no longer frames the walk before starting it")
        self.assertFalse(framing[0].isdigit(),
                         "the framing text is a numbered step, not a sentence")

    def test_the_rules_state_the_branch_the_example_cannot_show(self):
        """The example shows one unpinned behavior called out in words. It cannot
        show the other branch - every behavior pinned, so nothing to say about
        gaps - and an example carrying a `no pin` sentence teaches a shape that
        gets copied into plans where it is false. That is the one degradation a
        prose example adds over bullets, named before it was observed. The
        preamble puts two-branch decisions in the rules, so the branch lives in
        rule 14 rather than in a second example."""
        fmt = (Path(__file__).resolve().parents[1] / "skills" / "ctdd-change"
               / "references" / "plan-format.md").read_text(encoding="utf-8")
        rules = fmt[fmt.index("## Field rules"):fmt.index("## Required case coverage")]
        self.assertIn("say nothing about gaps", rules,
                      "the rules no longer state what to do when every behavior is "
                      "pinned, so the example's `no pin` sentence has no "
                      "counter-branch and becomes a ritual")

    def test_changed_steps_name_the_step_they_replace(self):
        """`(changed)` alone left the reader aligning two lists of different
        length by counting. The real plan had five current steps against seven
        after; `(changed from 4)` says which one."""
        self.assertIn("(changed from ", self.example,
                      "changed steps no longer say which current step they "
                      "replace")
        self.assertNotRegex(self.example, r"\(changed\)",
                            "a bare `(changed)` tag is back; every changed step "
                            "names the current step it replaces")


class ChangeSkillStructureTests(unittest.TestCase):
    """A restructure must not move load-bearing routing into a conditional
    reference. This exact defect shipped in v0.14.0: four workflow sections were
    carried into a file loaded only when a colocated note is written, so an
    ordinary bug fix ran without its own lane rule. Nothing caught it."""

    ROUTES = ["For a bug fix, require a short complete plan",
              "Route a changed existing assertion as an amendment",
              "Stop on incompatible claims about the same observable constraint",
              "For a standalone ADR request"]

    def setUp(self):
        base = Path(__file__).resolve().parents[1] / "skills" / "ctdd-change"
        self.skill = (base / "SKILL.md").read_text(encoding="utf-8")
        self.notes = (base / "references" / "colocated-notes.md").read_text(encoding="utf-8")
        self.base = base

    def test_workflow_routing_stays_in_the_always_loaded_skill(self):
        for heading in self.ROUTES:
            self.assertIn(heading, self.skill,
                          f"{heading} must stay in SKILL.md — it decides which lane runs")

    def test_note_reference_holds_only_note_craft(self):
        for heading in self.ROUTES:
            self.assertNotIn(heading, self.notes,
                             f"{heading} is workflow routing, not colocated-note craft")

    def test_every_referenced_bundled_file_exists(self):
        """Both path styles must be checked. Normalizing every reference load to a
        relative `references/x.md` moved all six of them off the ${CLAUDE_PLUGIN_ROOT}
        pattern this test matched, taking its coverage from five references to zero
        — and `worked-change.md` then shipped untracked, so a fresh clone had a step
        ordering the agent to read a file nobody else had. Both guards passed."""
        root = self.base.parents[1]
        for rel in set(re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([A-Za-z0-9_./-]+)", self.skill)):
            self.assertTrue((root / rel).exists(),
                            f"skill points at {rel}, which is not bundled")
        for rel in set(re.findall(r"(?<!/)\breferences/([A-Za-z0-9_.-]+\.md)", self.skill)):
            self.assertTrue((self.base / "references" / rel).exists(),
                            f"skill points at references/{rel}, which is not bundled")

    @staticmethod
    def _repo():
        """A throwaway repo with one committed test file and a src/ subdirectory."""
        import subprocess, tempfile, os
        repo = tempfile.mkdtemp()
        run = lambda *a: subprocess.run(a, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
        run("git", "init", "-q"); run("git", "config", "user.email", "t@t")
        run("git", "config", "user.name", "t")
        os.makedirs(os.path.join(repo, "tests"), exist_ok=True)
        os.makedirs(os.path.join(repo, "src"), exist_ok=True)
        Path(repo, "tests", "test_capture.py").write_text("x", encoding="utf-8")
        Path(repo, "src", "app.py").write_text("y", encoding="utf-8")
        run("git", "add", "-A"); run("git", "commit", "-qm", "init")
        return repo, run

    def test_git_mode_reports_a_staged_test_change(self):
        """A bare `git diff` compares against the index, so a staged test edit
        reads as no surface at all — success reported for what was never seen."""
        import subprocess, sys, os
        repo, run = self._repo()
        Path(repo, "tests", "test_capture.py").write_text("changed", encoding="utf-8")
        run("git", "add", "tests/test_capture.py")
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "check-spec-surface.py")
        r = subprocess.run([sys.executable, script, "--git"], cwd=repo,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertIn("test_capture.py", r.stdout,
                      "a staged test change must be reported as touched surface")
        self.assertEqual(r.returncode, 1, "touched spec surface must exit 1")

    def test_git_mode_finds_an_untracked_test_from_a_nested_directory(self):
        """`git ls-files --others` is relative to cwd, so running from a
        subdirectory would otherwise hide a new test living elsewhere."""
        import subprocess, sys, os
        repo, _ = self._repo()
        Path(repo, "tests", "test_new_behavior.py").write_text("z", encoding="utf-8")
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "check-spec-surface.py")
        env = dict(os.environ, CLAUDE_PROJECT_DIR=repo)
        r = subprocess.run([sys.executable, script, "--git"],
                           cwd=os.path.join(repo, "src"),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        self.assertIn("test_new_behavior.py", r.stdout,
                      "a new test in a sibling directory must still be reported")

    def test_mr_pointer_stays_repository_relative(self):
        """Filesystem writes are rooted at the project dir; the CTDD-Plan line in
        the MR is repository metadata read by CI in a different checkout, and
        check-plan.py refuses an absolute pointer from an untrusted description.
        Rooting every path once broke this and CI failed on conformant changes."""
        # The checker honours `planDir` and *rejects* any pointer outside it,
        # while the skill hardcoded `docs/plans/` — so a repository that
        # configured one got an exit-1 CI failure on a correct plan. The
        # pointer must name the resolved directory, not a literal.
        self.assertIn("CTDD-Plan: <plan-dir>/", self.skill)
        self.assertIn("--plan-dir", self.skill)
        self.assertNotIn("CTDD-Plan: ${CLAUDE_PROJECT_DIR}", self.skill)

    def test_malformed_input_refuses_to_give_a_verdict(self):
        """Space-separated input is not name-status output. Skipping the line and
        printing 'no surface touched' claims something never established."""
        import subprocess, sys, os, tempfile
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "check-spec-surface.py")
        r = subprocess.run([sys.executable, script, "-"],
                           input="M tests/payment_tests.py\n",
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, 2, f"must not conclude over discarded input:\n{r.stdout}")
        self.assertNotIn("no test/contract/ADR surface touched", r.stdout)

    # --- guards for the deferred step-6 split -------------------------------
    # Written before the refactor, on purpose. The v0.14.0 restructure silently
    # dropped four workflow sections into a conditional reference and nothing
    # noticed; these make the same mistake fail loudly. Each rule below traces to
    # a specific pilot finding, so losing one is a regression, not a tidy-up.

    GATE_RULES = {
        "canonical plan is written outside plan mode":
            "Leave plan mode before writing or updating the canonical plan.",
        "the repository file is authoritative":
            "Treat every harness plan file as non-authoritative.",
        "presentation copies canonical text":
            "Copy the canonical decision summary verbatim",
        "approval stops execution":
            "Stop for explicit approval.",
        "approval authorizes the plan file":
            "Treat approval as authorization to execute the plan file.",
        # These three were the prevention half of the approval-provenance fix and
        # are now REVERSED, intent-born 2026-09-21. They banned selectors at the
        # gate after one resolved its highlighted default to the approve label
        # while the human typed something unrelated, and a production file was
        # edited against a gate nobody had passed.
        #
        # What the ban cost was reported six days later and is a regression of a
        # defect this file already records fixing once - see the sibling
        # `test_the_decision_prompt_has_no_unconditional_stdout_fallback`, whose
        # own docstring opens *the approval gate stopped offering options and had
        # to be answered by typing*. The row's one mangled sentence
        # (`...never as a selector: print them and end the turn`) read as the
        # whole rule rather than a three-step exception, and the observed
        # behaviour was the exact inverse of the contract: options produced ONLY
        # at the three exempt steps, bare yes/no prose everywhere else, though
        # line 25 orders every question asked as a Decision prompt.
        #
        # The owner chose selectors at every stop, the gate included, with the
        # incident in front of them. So these pin the reversal, and the honest
        # cost is recorded beside the ratchet: the approval record can no longer
        # distinguish a deliberate selection from a selector resolving on a
        # default. `check-plan.py` now demands the record SAY which; prevention
        # moved to the harness.
        "the gate offers its options rather than printing them":
            "Stop for explicit approval. Offer:",
        "a selection at the gate is approval":
            "their typed message, or their selection at 6.3",
        # Measured from the pilot transcript the same day the reversal shipped:
        # the selector fired at the first gate (the human saw it) and the
        # re-presentation after `approve with changes` printed the three options
        # as text instead. 6.3 said `re-present on changes`, which does not carry
        # the offer forward - the sentence opens with `Offer:` and then names the
        # amendment path with a different verb, so the amendment path inherited
        # the old behaviour. One word; -2 chars.
        "the amendment path re-offers rather than re-printing":
            "re-run the checker and re-offer on changes",
        "options are selectable at every stop, the gate included":
            "Offer them selectably at every stop, the step 6 gate included",
        "the agent still recommends nothing where the human decides":
            "your voice is excluded where the human decides",
        "full plan reaches stdout outside plan mode":
            # 6.1 stopped demanding the whole plan in the terminal: the 2026-07-27
            # plans ran 31,448 and 27,976 chars (~14 and ~12 minutes), so agents
            # compressed, and what survived compression was whatever they chose to
            # volunteer. The hold-out — the one item needing the human to go and do
            # something, and skipped six times running — was the most compressible.
            "Print the Gate presentation outside a plan-mode approval surface",
    }

    def test_gate_rules_stay_in_the_always_loaded_skill(self):
        for label, probe in self.GATE_RULES.items():
            self.assertIn(probe, self.skill,
                          f"gate rule lost from SKILL.md: {label}")

    def test_a_plan_mode_reference_holds_presentation_craft_only(self):
        """Inert until the split happens, binding the moment it does."""
        ref = self.base / "references" / "plan-mode.md"
        if not ref.exists():
            self.skipTest("plan-mode.md not split out yet")
        text = ref.read_text(encoding="utf-8")
        for label, probe in self.GATE_RULES.items():
            self.assertNotIn(
                probe, text,
                f"{label} is a gate transition and must stay in the skill, "
                f"not move into a conditionally-loaded reference")

    def test_every_reference_is_loaded_somewhere_before_it_is_needed(self):
        """Every reference is named, and each executable reference is loaded before use."""
        refs = {f.name for f in (self.base / "references").glob("*.md")}
        for name in sorted(refs):
            self.assertIn(name, self.skill,
                          f"references/{name} exists but SKILL.md never names it")
        ordered = (
            ("plan-format.md", "Write the Implementation plan to its exact path."),
            ("adr-rules.md", "draft the structural ADR inside the future plan"),
            ("colocated-notes.md", "write one Colocated note"),
        )
        for ref, use in ordered:
            self.assertLess(self.skill.index(ref), self.skill.index(use),
                            f"load {ref} before the instruction it governs")

    def test_plan_format_does_not_offer_a_trivial_risk_level(self):
        """A trivial change produces no plan, so the reference must exclude it."""
        text = (self.base / "references" / "plan-format.md").read_text(encoding="utf-8")
        self.assertIn("Risk: <normal | high-risk>", text)
        self.assertNotIn("Risk: <trivial", text)

    # Claude Code re-attaches only the first 5,000 *model tokens* of a skill after
    # auto-compaction. No authoritative tokenizer is available here, so this uses a
    # character proxy of 3 chars/token rather than the ~4
    # typical of English prose, because markdown with backticks, paths and code
    # tokenizes worse than prose. The property asserted is MARGIN — these rules sit
    # comfortably inside the surviving window — not a simulation of the boundary.
    #
    # Raised to 3.5 in v0.31.0 and restored here. Two things were wrong with that
    # raise. It was made because a guard fired, and the guard that fired was the
    # 500-char reserve — the early warning this file itself labels "NOT
    # PROTECTION" — so the response raised the constant the probes slice on, by
    # 2,500, which rule 9 names as the thing to check first. And its stated
    # justification, "measured 4.00", was `len(body)/(len(body)//4)`: 4.00 for any
    # text at all, a tautology rather than a measurement.
    #
    # MEASURED 2026-09-29, and it says do not raise this. An earlier note here put
    # this content at 4.16-4.50 chars/token from non-Claude tokenizers, which the
    # token-counting guidance says undercount Claude by 15-20%; it was the reason a
    # raise was proposed. Claude's own counts, fitted over 13 clean skill loads in
    # recorded pilot sessions (injected text against the exact input the API billed,
    # with a fixed per-load overhead fitted separately): claude-opus-5 2.84 chars/
    # token over 7 loads, claude-opus-5-5 3.08 over 4, all models 2.92 over 13, fit
    # R^2 0.98. So 3.0 is not pessimistic; it is slightly generous for the densest
    # model this pilot runs, whose 5,000 tokens end near char 14,200. The one known
    # confound - whether the previous reply's hidden thinking is re-sent - biases
    # these rates upward, so the real boundary can only be earlier, not later.
    COMPACTION_PROXY_CHARS = 5000 * 3

    # Position, not presence. While the body is smaller than the proxy the head
    # slice IS the whole body, so every probe assertion is position-independent
    # and a probe can only fall out of a body that already failed the size guard —
    # structurally unreachable. Measured: the last probe sits at 12,961 of 14,660.
    # This ceiling is the real constraint and it can fail: move a must-survive rule
    # to the end of the body and this fires, where the presence checks do not.
    # 13,500 -> 13,700. The interpreter and variable fallback has to sit near the
    # top, before any reference is loaded, which pushes everything after it down.
    # Still 1,400 chars inside the 15,000 compaction proxy — the ceiling is a
    # drift alarm, not the boundary, and three displacements were made first.
    # 13,700 -> 13,800 in v0.43.0, intent-born: the owner asked for `Behavior
    # flow`, `Known gaps`, `Assumptions` and `Uncovered or ambiguous` printed in
    # full at the gate, and naming that closed set in the always-loaded Output
    # contract row costs 65 characters the body did not have. Checked first, per
    # rule 9: this is the alarm, not the boundary — `test_load_bearing_rules_
    # survive_conservative_compaction_proxy` still passes and the last probe sits
    # at 13,752 of the 15,000 proxy, 1,248 chars of real margin. No displacement
    # was taken: the two candidates were the summary-names echo, which the guard
    # below records as a deliberate two-surface redundancy, and "anything the
    # human must act on" at 36 chars, which is short of the 52 needed and would
    # have been the cheapest-item deletion rule 9 forbids. Reversible: drop the
    # four names back to a pointer and this returns under 13,700.
    # 13,800 -> 14,100 in v0.57.0, intent-born: the owner decided seven
    # workflow changes from one real change that went through ten gates, and
    # three of them are text that has to sit before step 9.1 - 6.3's approval
    # that covers the change it dictates (+179), 8.6's finding and candidate
    # fixes before the plan is edited (+96), and the preamble's hook for the
    # lighter lane (+65). One displacement was real and was taken: the Approval
    # record row no longer carries the record's shape, because `check-plan.py
    # --gate` now prints the exact line with its revision and token, and the
    # first-gate clause of the row beside it cost 21 (-47 for the pair). The
    # rest of what those decisions need went into the checker's own output and
    # the references. Checked first, per rule 9: the hold-out stop now starts
    # at 14,053, inside the 15,000 proxy and inside claude-opus-5-5's measured
    # 15,400 - but only about 150 characters inside claude-opus-5's 14,200. On
    # that model the stop's opening survives compaction and the rest of 9.1,
    # the ask-once rule included, does not. That is not resolved here and is
    # the owner's to weigh: it is the tail-past-boundary item already filed in
    # backlog.md, now one step closer. Reversible two ways: move 6.3's sentence
    # into the checker's output, which already says the same under every delta
    # block (-179), or take the 5.5 displacement that `--plan-dir` now makes
    # possible, since it prints what to do about the pointer and the commit.
    # Same ceiling, later the same day, intent-born: the owner chose seven of
    # the proposals that release made, and three of them move text in front of
    # step 9.1. The 5.5 displacement named above was taken (-92): the step
    # points at what `--plan-dir` prints, and both of that command's answers
    # now carry the whole instruction and name the step. The ask-once sentence
    # left 9.1 for the guardrails, unchanged (+98 before the stop, -98 inside
    # it): it now covers every stop and sits at character 1,202, where it was
    # at 14,247, past claude-opus-5's measured boundary. 8.3 gained `When no
    # phase remains,` (+23). Net: the stop starts 29 characters later, at
    # 14,082, and the step ends 69 earlier, at 14,488. What the note above
    # left open is half answered: the ask-once rule is out of reach of every
    # measured boundary, and on claude-opus-5 the list of results 9.1 resolves
    # to still is not. 18 characters remain under this ceiling, so the next
    # sentence in front of 9.1 is a displacement or a decision.
    # Same ceiling in v0.60.0, the owner's decision: step 8's `Enter:` became
    # a `--next` check (-92) and the packet's Output contract row names the
    # file it is saved to (+57). The stop now starts at 14,047, 53 inside the
    # ceiling. The resume clause sits after step 10, where it costs this
    # nothing: it is read when the skill is invoked again, with the whole body.
    # Same ceiling in v0.61.0: step 8.7 now says the agent implements the
    # phases the human released (+14), so the stop starts at 14,061, 39 inside.
    # The stop's own sentence lost its hand-check clause (-55), which sits
    # after the probe and moves nothing here.
    MAX_PROBE_OFFSET_CHARS = 14_100

    MUST_SURVIVE = {
            "no result claim without current-turn run": "Do not claim a test, build, gate, checker",
            "tests are delegated before edits": "Invoke `ctdd-tests` before drafting a test path and before creating",
            "artifact conflicts stop": "Stop on incompatible claims",
            "bug fix remains non-trivial": "For a bug fix, require a short complete plan",
            "preservation needs named tests": "Name the tests that detect every behavior",
            "distributed systems escalate": "Require property tests, boundary contract tests",
            "canonical plan leaves plan mode": "Leave plan mode before writing",
            "presentation is verbatim": "Copy the canonical decision summary verbatim",
            "working tree is rechecked": "Re-check the working tree against step 0",
            "red-state verdict is required": "Verify red state with",
            "pin verdict is required": "Verify pins with",
            "hold-out blocks review": "Stop for the required sealed hold-out result",
            # Moved into the Output contract row 2026-09-29. At step 10.2 it
            # ended at char 14,993: inside the 15,000 proxy, but past where
            # claude-opus-5's measured 5,000 tokens end, so after compaction a
            # long session lost the instruction to load the note rules.
            "colocated-note loader survives": "read `references/colocated-notes.md`",
            # Moved out of step 9.1 on 2026-11-14, unchanged. There it covered
            # the hand check only and sat past where claude-opus-5's measured
            # 5,000 tokens end; a pending red pause was printed again whenever
            # the human asked about something else.
            "a pending stop is asked once": "Ask once: while it is unanswered, later replies "
                                            "end with one status line, never the prompt again.",
    }

    def _surviving_head(self):
        return re.sub(r"^---\n.*?\n---\n", "", self.skill,
                      flags=re.S)[:self.COMPACTION_PROXY_CHARS]

    def test_every_must_survive_rule_sits_well_inside_the_window(self):
        """Presence in the surviving head is not the property that matters once the
        head is the whole body — then it is vacuous. Assert *offset*: each rule that
        must survive compaction has to sit inside MAX_PROBE_OFFSET_CHARS, so growth
        that pushes one toward the boundary fails here rather than silently."""
        body = re.sub(r"^---\n.*?\n---\n", "", self.skill, flags=re.S)
        worst = []
        for label, probe in self.MUST_SURVIVE.items():
            at = body.find(probe)
            self.assertGreaterEqual(at, 0, f"the rule '{label}' is gone: {probe!r}")
            worst.append((at, label))
        at, label = max(worst)
        self.assertLessEqual(
            at, self.MAX_PROBE_OFFSET_CHARS,
            f"'{label}' sits at {at} chars, past the {self.MAX_PROBE_OFFSET_CHARS} "
            f"ceiling — it is drifting toward the compaction boundary")

    def test_load_bearing_rules_survive_conservative_compaction_proxy(self):
        """Presence in the file is not the property that matters; presence in the
        re-attached head is. A rule past the boundary is gone for the rest of a
        long session, which is exactly when the discipline matters most."""
        head = self._surviving_head()
        must_survive = self.MUST_SURVIVE
        for label, probe in must_survive.items():
            self.assertIn(probe, head,
                          f"'{label}' falls outside the surviving head — "
                          f"move it ahead of the sequential steps")

    def test_reference_loaders_survive_the_same_boundary(self):
        """Content moved to a reference is only safe if the instruction to READ it
        survives. A loader past the boundary leaves the agent with 'assemble the
        plan (format below)' and neither the format nor the instruction to fetch
        it — the fallback silently stops existing."""
        head = self._surviving_head()
        for name in sorted(f.name for f in (self.base / "references").glob("*.md")):
            if name == "adr-template.md":
                continue  # fetched by adr-rules.md, which is itself loaded early
            if name == "rationale.md":
                continue  # marked do-not-load during a change, by design
            # Assert the *loader sentence*, not the bare filename. Every reference
            # is also named in the Output contract table, so `name in head` stayed
            # true when step 5.1's `Read references/plan-format.md.` was replaced
            # with prose — the guard was green while the fallback it protects had
            # stopped existing. Rule 8's `a path pattern that matched zero
            # references once the paths were normalised`, one level up.
            self.assertRegex(
                head, rf"(?i:read)\s+`references/{re.escape(name)}`",
                f"no `Read references/{name}` loader survives the boundary, so the "
                f"fallback it backs would vanish")


class IntendedChangeCoverageTests(unittest.TestCase):
    """7.12: one row per production file the change touches, new files included.

    Observed twice in real use, both times shrinking the output. On the second
    change the phrase was read as "per file each phase actively edits", so the
    eight files whose only change was step-7 stub plumbing were dropped and the
    table carried nine rows of seventeen. A plan whose record of what was built
    has holes cannot tell a later reader that a file was considered and left
    alone, rather than forgotten. The tell is the direction: every misreading
    resolved toward less work, which is not ambiguity.

    Report-only, at 8.4, where the workflow already passes both the diff and the
    plan. A checker reachable only behind a flag the workflow never passes is
    the defect this repo already shipped once.
    """

    PROD = ["src/Infra/Repositories/DiscoveredDocumentRepository.cs",
            "src/App/Commands/DiscoverDocumentsCommandHandler.cs",
            "src/App/Abstractions/IDiscoveredDocumentRepository.cs"]
    HEADER = "Production files with no"

    def _plan(self, rows, section=True, stem="2026-09-17-bound-every-sweep"):
        d = Path(tempfile.mkdtemp()) / "docs" / "plans"
        d.mkdir(parents=True)
        plan = d / (stem + ".md")
        body = ["# Plan", "Business requirement: bound every sweep statement.", ""]
        if section:
            body += ["## Intended change", "",
                     "## Phase 1 - Bound the discovery statements",
                     "Consumes: - . Produces: a bounded copy.", "",
                     "| File | Intended change |", "| --- | --- |"]
            body += ["| %s | Takes TOP and ORDER BY. |" % r for r in rows]
        plan.write_text(NL.join(body) + NL, encoding="utf-8", newline=NL)
        return plan

    def _run(self, plan, paths=None, extra=()):
        lines = ["M" + TAB + q for q in (self.PROD if paths is None else paths)]
        lines += list(extra)
        return subprocess.run(
            [sys.executable, SCRIPT, "-", "--plan", str(plan)],
            input=NL.join(lines) + NL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15)

    def _reported(self, out):
        if self.HEADER not in out:
            return []
        block = out[out.index(self.HEADER):]
        block = block[:block.index("7.12 wants one row")]
        return [l.strip()[2:] for l in block.split(NL) if l.startswith("  - ")]

    def test_a_production_file_with_no_row_is_reported(self):
        r = self._run(self._plan([quoted(self.PROD[0])]))
        self.assertEqual(sorted(self.PROD[1:]), sorted(self._reported(r.stdout)))

    def test_a_complete_table_reports_nothing(self):
        r = self._run(self._plan([quoted(q) for q in self.PROD]))
        self.assertNotIn(self.HEADER, r.stdout)

    def test_a_plan_with_no_intended_change_section_reports_nothing(self):
        """The `red pause: skip` lane appends no section, and every plan before
        7.12 runs has none either. Reporting the absence needs the `red pause`
        value, which check-plan.py parses; a second parse here would fork it."""
        r = self._run(self._plan([], section=False))
        self.assertNotIn(self.HEADER, r.stdout)

    def test_the_plans_own_artifacts_are_never_reported(self):
        """7.12 writes the pre-implementation diff beside the plan and step 7
        writes the red-state, pin-state and approval logs there. They classify
        as no surface, so without the exclusion every run reports five files
        that can never have a row - the shape check-adr-drift.py refuses."""
        stem = "2026-09-17-bound-every-sweep"
        beside = ["docs/plans/" + stem + s for s in
                  (".md", ".approval.log", ".redstate.log", ".pinstate.log",
                   ".pinstate-after.log", ".prered.diff")]
        r = self._run(self._plan([quoted(q) for q in self.PROD]),
                      extra=["M" + TAB + q for q in beside])
        self.assertNotIn(self.HEADER, r.stdout)

    def test_artifacts_are_excluded_when_the_plan_arg_is_absolute(self):
        """The exclusion keys on the plan's filename stem, not its directory:
        diff paths are repository-relative while the caller may pass the plan
        either way, and a directory comparison silently stops excluding
        anything under an absolute path - filling the report on every run."""
        plan = self._plan([quoted(q) for q in self.PROD])
        beside = ["docs/plans/" + plan.stem + ".redstate.log",
                  "docs/plans/" + plan.stem + ".prered.diff"]
        r = subprocess.run(
            [sys.executable, SCRIPT, "-", "--plan", str(plan.resolve())],
            input=NL.join(["M" + TAB + q for q in self.PROD + beside]) + NL,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=15)
        self.assertNotIn(self.HEADER, r.stdout)

    def test_test_and_contract_surface_are_not_production(self):
        r = self._run(self._plan([quoted(q) for q in self.PROD]),
                      extra=["M" + TAB + "tests/App.IntegrationTests/SweepTests.cs",
                             "M" + TAB + "openapi.yaml"])
        self.assertNotIn(self.HEADER, r.stdout)

    def test_rows_are_read_without_backticks(self):
        """The sibling comparison requires backticks. A table that does not use
        them would extract zero paths and pass in silence, which is the
        fail-silent shape `--tests-from` produced three separate times."""
        r = self._run(self._plan(self.PROD))
        self.assertNotIn(self.HEADER, r.stdout)

    def test_an_abbreviated_row_path_still_covers_its_file(self):
        """Plans abbreviate a long path to fit the column. Containment matches
        neither direction, so without the basename fallback a row that is
        present reads as a row that is missing."""
        r = self._run(self._plan(
            [quoted("App/.../Repositories/DiscoveredDocumentRepository.cs"),
             quoted("App/.../Commands/DiscoverDocumentsCommandHandler.cs"),
             quoted("App/.../Abstractions/IDiscoveredDocumentRepository.cs")]))
        self.assertNotIn(self.HEADER, r.stdout)

    def test_rows_below_a_later_phase_heading_still_count(self):
        """The section runs to EOF because its body carries `## Phase N`
        headings of its own; bounding it at the next heading would read only
        the first phase's table and report every later phase's files."""
        plan = self._plan([quoted(self.PROD[0])])
        plan.write_text(
            plan.read_text(encoding="utf-8") + NL.join(
                ["", "## Phase 2 - Bound the expansion statements",
                 "Consumes: phase 1 . Produces: bounded inserts.", "",
                 "| File | Intended change |", "| --- | --- |"]
                + ["| %s | Passes the batch. |" % quoted(q) for q in self.PROD[1:]]
                + [""]),
            encoding="utf-8", newline=NL)
        r = self._run(plan)
        self.assertNotIn(self.HEADER, r.stdout)

    def test_a_section_naming_no_file_reports_every_production_file(self):
        """Found by probing this check: an empty extraction is the failure, not
        the absence of one. A truth test on the result treated a section that
        named nothing as nothing to compare and passed in silence, which also
        made the no-backticks guard above vacuous. The section is present here
        and carries prose only, so every production file is unaccounted for."""
        plan = self._plan([])
        plan.write_text(plan.read_text(encoding="utf-8")
                        + "Phase 1 bounds the discovery statements." + NL,
                        encoding="utf-8", newline=NL)
        r = self._run(plan)
        self.assertEqual(sorted(self.PROD), sorted(self._reported(r.stdout)))

    def test_artifacts_are_excluded_when_the_plan_arg_has_no_directory(self):
        """Isolates the stem half of the exclusion. The directory half matches
        by suffix and so covers relative and absolute plan paths alike; it
        cannot fire at all when the caller passes a bare filename, which is
        what a run from inside the plans directory does."""
        plan = self._plan([quoted(q) for q in self.PROD])
        beside = ["docs/plans/" + plan.stem + ".redstate.log",
                  "docs/plans/" + plan.stem + ".prered.diff"]
        r = subprocess.run(
            [sys.executable, SCRIPT, "-", "--plan", plan.name],
            input=NL.join(["M" + TAB + q for q in self.PROD + beside]) + NL,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=15, cwd=str(plan.parent))
        self.assertNotIn(self.HEADER, r.stdout)

    def test_a_reported_missing_row_does_not_move_the_verdict(self):
        """The sibling below compares two runs that both report nothing, so it
        cannot see whether reporting moves the verdict. `check-plan.py` opens
        the trivial lane on this exact string, and a production file is not
        spec surface: a missing row is something for the human to fix at 8.5,
        never a reclassification of the diff."""
        r = self._run(self._plan([]))
        self.assertEqual(sorted(self.PROD), sorted(self._reported(r.stdout)))
        self.assertEqual(0, r.returncode)
        self.assertIn("no test/contract/ADR surface touched", r.stdout)

    def test_the_verdict_and_exit_code_are_untouched(self):
        """Report-only: 8.5 acts on what 8.4 reports, and the trivial lane opens
        on the verdict string, which this must not move."""
        bare = subprocess.run([sys.executable, SCRIPT, "-"],
                              input="M" + TAB + self.PROD[0] + NL,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=15)
        r = self._run(self._plan([]), paths=[self.PROD[0]])
        self.assertEqual(bare.returncode, r.returncode)
        self.assertIn("no test/contract/ADR surface touched", bare.stdout)
        self.assertIn("no test/contract/ADR surface touched", r.stdout)

class PlanComparisonTests(unittest.TestCase):
    """`--plan` as one real change ran it: three runs printed misleading lists
    and the agent explained the first to the human with a wrong diagnosis.

    Every planned production file was listed as untouched, because the printed
    list compared against classified surface only while the verdict two lines
    above already compared against every changed path. "Planned" was any
    backticked path anywhere in the plan, so a legacy citation in `Existing
    behavior`, an amendment's old path and every pin file were planned. And the
    step-0 baseline's own dirty files and `.ctdd.json` were reported as
    missing `## Intended change` rows.
    """

    PROD = ["src/App/Orders/Commands/SetOrderStateHandler.cs",
            "src/App/Abstractions/IOrderRepository.cs"]

    def _plan(self, body):
        d = Path(tempfile.mkdtemp()) / "docs" / "plans"
        d.mkdir(parents=True)
        plan = d / "2026-11-11-set-order-state.md"
        plan.write_text(NL.join(body) + NL, encoding="utf-8", newline=NL)
        return plan

    def _files_section(self, paths):
        return ["Files likely to change"] + [
            "- " + quoted(p) + " - what changes there." for p in paths]

    def _run(self, plan, paths, extra_args=()):
        return subprocess.run(
            [sys.executable, SCRIPT, "-", "--plan", str(plan), *extra_args],
            input=NL.join("M" + TAB + p for p in paths) + NL,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=15)

    def _listed(self, out, header):
        if header not in out:
            return []
        block = out[out.index(header):].split(NL)[1:]
        names = []
        for line in block:
            if not line.startswith("  - "):
                break
            names.append(line[4:].strip())
        return names

    def test_a_touched_production_file_is_not_planned_but_untouched(self):
        plan = self._plan(["Set an order's state."] + self._files_section(self.PROD))
        r = self._run(plan, self.PROD)
        self.assertEqual([], self._listed(r.stdout, "Planned but untouched"),
                         r.stdout)
        self.assertEqual(0, r.returncode, r.stdout)

    def test_the_untouched_list_still_names_a_planned_file_never_touched(self):
        """The control: the display fix must not empty the list it fixes."""
        plan = self._plan(["Set an order's state."] + self._files_section(self.PROD))
        r = self._run(plan, self.PROD[:1])
        self.assertEqual(self.PROD[1:], self._listed(r.stdout, "Planned but untouched"))
        self.assertEqual(1, r.returncode, r.stdout)

    def test_planned_paths_come_from_files_likely_to_change_only(self):
        """A path cited as evidence, an amendment's old location and a pin's
        test file are not files this change plans to edit."""
        plan = self._plan(
            ["Set an order's state.",
             "Existing behavior",
             "Legacy does this in " + quoted("legacy/Pages/Orders/View.cs") + ".",
             "Amended at verification",
             "- Old: " + quoted("src/App/Orders/OrderStateOutcome.cs")
             + "; new: " + quoted("src/Domain/Orders/OrderStateOutcome.cs") + ".",
             "Preservation pins",
             "- " + quoted("Mark_LeavesOrdersUnchanged") + " - legacy behavior",
             "  - path: " + quoted("tests/App.Tests/OrderMarkTests.cs") + "."]
            + self._files_section(self.PROD))
        r = self._run(plan, self.PROD)
        self.assertEqual([], self._listed(r.stdout, "Planned but untouched"),
                         r.stdout)

    def test_a_files_section_written_as_a_table_is_read(self):
        """Ending the section at the first unindented non-bullet line would
        read nothing from a table and turn the comparison off in silence -
        the shape `intended_change_paths` reads table rows to avoid."""
        plan = self._plan(["Set an order's state.", "Files likely to change", "",
                           "| File | Change |", "| --- | --- |"]
                          + ["| %s | x |" % p for p in self.PROD])
        r = self._run(plan, self.PROD[:1])
        self.assertEqual(self.PROD[1:], self._listed(r.stdout, "Planned but untouched"),
                         r.stdout)

    def test_a_files_section_naming_no_path_says_it_compared_nothing(self):
        """Compared against an empty set, every touched test and contract file
        would be listed as unplanned surface - noise that reads as findings."""
        plan = self._plan(["Set an order's state.", "Files likely to change",
                           "- the handler and its port."])
        r = self._run(plan, self.PROD + ["tests/App.Tests/OrderTests.cs"])
        self.assertNotIn("Planned but untouched", r.stdout)
        self.assertNotIn("Unplanned surface", r.stdout)
        self.assertIn("names no path", r.stdout)

    def test_a_plan_with_no_files_section_says_it_compared_nothing(self):
        """No fallback to the whole document: that fallback is the defect."""
        plan = self._plan(["Set an order's state.",
                           "Uses " + quoted("src/App/Orders/Other.cs") + "."])
        r = self._run(plan, self.PROD)
        self.assertNotIn("Planned but untouched", r.stdout)
        self.assertIn("no `Files likely to change` section", r.stdout)

    def test_ctdd_config_needs_no_intended_change_row(self):
        plan = self._plan(["Set an order's state."]
                          + self._files_section(self.PROD)
                          + ["", "## Intended change", "",
                             "| File | Intended change |", "| --- | --- |"]
                          + ["| %s | Changes. |" % quoted(p) for p in self.PROD])
        r = self._run(plan, self.PROD + [".ctdd.json"])
        self.assertEqual([], self._listed(r.stdout, "Production files with no"),
                         r.stdout)

    def test_a_settings_change_is_not_unplanned_surface(self):
        """It is listed once, under its own heading. Listed again as surface
        the plan never named, the requester's own edit to the file would stop
        every change at 8.5 until it was committed."""
        plan = self._plan(["Set an order's state."] + self._files_section(self.PROD))
        r = self._run(plan, self.PROD + [".ctdd.json"])
        self.assertEqual([], self._listed(r.stdout, "Unplanned surface"), r.stdout)
        self.assertIn("Workflow settings (1):", r.stdout)
        self.assertEqual(1, r.returncode, r.stdout)

    def test_baseline_dirty_files_need_no_intended_change_row(self):
        """Dirty before the change began is the requester's, not this plan's.
        Excluded only from the missing-row report, and said so in one line."""
        plan = self._plan(["Set an order's state."]
                          + self._files_section(self.PROD)
                          + ["", "## Intended change", "",
                             "| File | Intended change |", "| --- | --- |"]
                          + ["| %s | Changes. |" % quoted(p) for p in self.PROD])
        baseline = ("Baseline: branch=feature/x; target=main; diff-base=abc1234; "
                    "staged=none; unstaged=src/Api/appsettings.json; untracked=none.")
        r = self._run(plan, self.PROD + ["src/Api/appsettings.json"],
                      extra_args=("--baseline", baseline))
        self.assertEqual([], self._listed(r.stdout, "Production files with no"),
                         r.stdout)
        self.assertIn("dirty at the step-0 baseline", r.stdout)
        self.assertIn("src/Api/appsettings.json", r.stdout)
        # Without the baseline the same file is reported: the exclusion is the flag.
        r2 = self._run(plan, self.PROD + ["src/Api/appsettings.json"])
        self.assertEqual(["src/Api/appsettings.json"],
                         self._listed(r2.stdout, "Production files with no"))

    def test_a_baseline_dirty_test_file_is_still_test_surface(self):
        """The exclusion covers the missing-row report and nothing else: a
        test edited before the session is still a changed requirement."""
        plan = self._plan(["Set an order's state."] + self._files_section(self.PROD))
        baseline = ("Baseline: branch=feature/x; target=main; diff-base=abc1234; "
                    "staged=none; unstaged=tests/App.Tests/OrderTests.cs; untracked=none.")
        r = self._run(plan, self.PROD + ["tests/App.Tests/OrderTests.cs"],
                      extra_args=("--baseline", baseline))
        self.assertIn("Test surface (1)", r.stdout)
        self.assertEqual(1, r.returncode)

    def test_a_service_prefixed_openapi_snapshot_is_contract_surface(self):
        r = run("M" + TAB + "docs/api/orders-openapi-v1.json" + NL)
        self.assertIn("Contract surface (1)", r.stdout)


class DiffWithUntrackedTests(unittest.TestCase):
    """`git diff <base> --stat` leaves out files git does not track yet, and a
    change's new files are exactly those. To get them into the stat and the
    full diff one real session ran `git add -N` and then `git reset`, in a
    repository whose owner stages from the IDE while a session runs. `--stat`
    and `--patch` give both from a copy of the index, so the real one is
    neither read for writing nor changed."""

    def _git(self, repo, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "core.autocrlf=false", *args], cwd=str(repo),
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    def _repo(self):
        repo = Path(tempfile.mkdtemp())
        (repo / "a.txt").write_text("one" + NL, encoding="utf-8", newline=NL)
        (repo / "staged.txt").write_text("s" + NL, encoding="utf-8", newline=NL)
        self._git(repo, "init", "-q")
        self._git(repo, "add", "a.txt")
        self._git(repo, "commit", "-q", "-m", "base")
        (repo / "a.txt").write_text("one" + NL + "two" + NL + "three" + NL, encoding="utf-8", newline=NL)
        self._git(repo, "add", "staged.txt")            # the owner's own staging
        (repo / "b").mkdir()
        (repo / "b" / "new.txt").write_text("x" + NL + "y" + NL, encoding="utf-8", newline=NL)
        return repo

    def _run(self, repo, *args):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(repo))
        return subprocess.run([sys.executable, SCRIPT, "--git", "HEAD", *args], cwd=str(repo),
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=60, env=env)

    def _index(self, repo):
        import hashlib
        return (hashlib.sha256((repo / ".git" / "index").read_bytes()).hexdigest(),
                self._git(repo, "status", "--porcelain").stdout)

    def test_the_stat_counts_files_git_does_not_track_yet(self):
        repo = self._repo()
        r = self._run(repo, "--stat")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("a.txt", r.stdout)
        self.assertIn("b/new.txt", r.stdout)
        self.assertIn("3 files changed", r.stdout)

    def test_the_index_is_left_exactly_as_it_was(self):
        repo = self._repo()
        before = self._index(repo)
        self._run(repo, "--stat", "--patch", str(repo / "out.diff"))
        (repo / "out.diff").unlink()
        self.assertEqual(before, self._index(repo))
        self.assertIn("?? b/", before[1])
        self.assertIn("A  staged.txt", before[1])

    def test_patch_writes_the_full_diff_new_files_included(self):
        repo = self._repo()
        out = repo / "full.diff"
        r = self._run(repo, "--patch", str(out))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        body = out.read_text(encoding="utf-8")
        self.assertIn("b/new.txt", body)
        self.assertIn("+two", body)
        self.assertIn("+x", body)

    def test_stat_needs_git(self):
        r = subprocess.run([sys.executable, SCRIPT, "-", "--stat"], input="M" + TAB + "a.cs" + NL,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        self.assertEqual(r.returncode, 2, r.stdout)

    def _with_plan(self):
        repo = self._repo()
        plans = repo / "docs" / "plans"
        plans.mkdir(parents=True)
        for suffix in (".md", ".redstate.log", ".gate-shown.md"):
            (plans / ("2026-11-11-set-state" + suffix)).write_text("p" + NL, encoding="utf-8", newline=NL)
        return repo, plans / "2026-11-11-set-state.md"

    def test_the_plans_own_untracked_files_stay_out_of_the_stat(self):
        """The red-state log is hundreds of lines of runner output and is not
        the change; the inventory already leaves the plan's files out by their
        stem, and the stat does the same."""
        repo, plan = self._with_plan()
        r = self._run(repo, "--stat", "--plan", str(plan))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("b/new.txt", r.stdout)
        self.assertNotIn("redstate.log", r.stdout)
        self.assertIn("3 untracked file(s) of the plan's own", r.stdout)

    def test_the_file_saying_what_was_built_is_the_plans_own(self):
        """`<name>.as-built.md` is written beside the plan at a checkpoint and
        at the end. It describes the change and is no part of it, so it stays
        out of the diff the pause saves, by its stem like the logs."""
        repo, plan = self._with_plan()
        (plan.parent / "2026-11-11-set-state.as-built.md").write_text(
            "### Whole change" + NL, encoding="utf-8", newline=NL)
        out = repo / "full.diff"
        r = self._run(repo, "--patch", str(out), "--plan", str(plan))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        body = out.read_text(encoding="utf-8")
        self.assertIn("b/new.txt", body)
        self.assertNotIn("as-built", body)

    def test_without_the_plan_they_are_counted_like_any_new_file(self):
        repo, _plan = self._with_plan()
        r = self._run(repo, "--stat")
        self.assertIn("2026-11-11-set-state.redstate.log", r.stdout)
        self.assertNotIn("of the plan's own", r.stdout)

    def test_a_second_patch_does_not_contain_the_first(self):
        repo = self._repo()
        out = repo / "pre.diff"
        self._run(repo, "--patch", str(out))
        first = out.read_bytes()
        r = self._run(repo, "--patch", str(out))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(first, out.read_bytes())
        self.assertNotIn(b"pre.diff", first)

    def test_it_reads_the_whole_repository_from_a_subdirectory(self):
        """`git ls-files --others` lists only what is under the current
        directory, and the agent changes directory often."""
        repo = self._repo()
        (repo / "c").mkdir()
        (repo / "c" / "other.txt").write_text("z" + NL, encoding="utf-8", newline=NL)
        env = dict(os.environ)
        env.pop("CLAUDE_PROJECT_DIR", None)
        r = subprocess.run([sys.executable, SCRIPT, "--git", "HEAD", "--stat"], cwd=str(repo / "b"),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("c/other.txt", r.stdout)
        self.assertIn("b/new.txt", r.stdout)

    def test_the_patch_keeps_a_files_own_line_endings(self):
        repo = self._repo()
        self._git(repo, "config", "core.autocrlf", "false")
        (repo / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
        out = repo / "full.diff"
        self._run(repo, "--patch", str(out))
        self.assertIn(b"+one\r\n", out.read_bytes())

    def test_a_patch_path_that_cannot_be_written_is_a_usage_error(self):
        repo = self._repo()
        r = self._run(repo, "--patch", str(repo / "no-such-dir" / "x.diff"))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("cannot write", r.stdout)


class DirtyBeforeTheGateTests(unittest.TestCase):
    """`check-plan.py --gate` records what was dirty before a plan had any
    approval, in `<plan>.gate-dirty.txt`. Those files are the requester's, and
    asking for an `## Intended change` row for them reported a settings file
    and a configuration file as forgotten on a real change."""

    PROD = ["src/App/Orders/SetOrderStateHandler.cs"]

    def _plan(self, dirty):
        d = Path(tempfile.mkdtemp()) / "docs" / "plans"
        d.mkdir(parents=True)
        plan = d / "2026-11-11-set-order-state.md"
        plan.write_text(NL.join(
            ["Set an order's state.", "Files likely to change"]
            + ["- " + quoted(p) + " - what changes." for p in self.PROD]
            + ["", "## Intended change", "", "| File | Intended change |", "| --- | --- |"]
            + ["| %s | Changes. |" % quoted(p) for p in self.PROD]) + NL, encoding="utf-8", newline=NL)
        if dirty is not None:
            (d / "2026-11-11-set-order-state.gate-dirty.txt").write_text(
                NL.join(dirty) + NL, encoding="utf-8", newline=NL)
        return plan

    def _run(self, plan, paths):
        return subprocess.run([sys.executable, SCRIPT, "-", "--plan", str(plan)],
                              input=NL.join("M" + TAB + p for p in paths) + NL,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=15)

    def test_a_file_dirty_before_the_first_gate_needs_no_row(self):
        r = self._run(self._plan(["src/Api/appsettings.json"]),
                      self.PROD + ["src/Api/appsettings.json"])
        self.assertNotIn("Production files with no", r.stdout)
        self.assertIn("dirty before the first gate", r.stdout)
        self.assertIn("src/Api/appsettings.json", r.stdout)

    def test_without_the_list_the_same_file_is_reported(self):
        r = self._run(self._plan(None), self.PROD + ["src/Api/appsettings.json"])
        self.assertIn("Production files with no", r.stdout)

    def test_an_untracked_directory_in_the_list_covers_what_is_under_it(self):
        r = self._run(self._plan(["notes/"]), self.PROD + ["notes/scratch.txt"])
        self.assertNotIn("Production files with no", r.stdout)


class TwoEndedRuleTests(unittest.TestCase):
    """Rules that are said in two places, or whose wording left the skill for
    a script's output. Each test holds both ends, the pointer and what it
    points at: a pointer whose target was reworded away is an instruction the
    agent no longer has anywhere, and nothing else would notice."""

    ROOT = Path(__file__).resolve().parents[1]
    CHANGE = ROOT / "skills" / "ctdd-change"

    def setUp(self):
        self.skill = (self.CHANGE / "SKILL.md").read_text(encoding="utf-8")
        self.execution = (self.CHANGE / "references" / "execution.md").read_text(encoding="utf-8")
        self.plan_format = (self.CHANGE / "references" / "plan-format.md").read_text(encoding="utf-8")

    def _line(self, text, start):
        lines = [l for l in text.split(NL) if l.lstrip().startswith(start)]
        self.assertEqual(len(lines), 1, "%r moved or was duplicated" % start)
        return lines[0]

    def test_step_5_5_points_at_what_plan_dir_prints(self):
        """The step's own sentence was displaced to bring the hold-out stop
        back inside the measured compaction boundary; `test_check_plan.py`
        holds the other end, that both of `--plan-dir`'s answers carry the
        whole instruction."""
        self.assertIn("Do what `--plan-dir` printed", self._line(self.skill, "5. Do what"))
        self.assertIn("check-plan.py\" --plan-dir`", self._line(self.skill, "4. Resolve the plan directory"))

    def test_the_whole_verification_waits_for_the_last_phase(self):
        """8.3 read as owed at every phase, and one real change ran the whole
        list three times. The step says when; the checkpoint row says what
        runs instead."""
        self._line(self.skill, "3. When no phase remains, run the contract validator")
        row = self._line(self.execution, "| 8.7 stops with `red pause: phased`")
        self.assertIn("Run now, and only, the build, the plan's new-behavior tests, "
                      "its pins and its invariant suite", row)
        self.assertIn("8.3's whole list waits until no phase remains", row)
        self.assertIn("say so", row)

    def test_the_human_says_how_far_a_phased_plan_goes(self):
        """From 0.42.0 a phased plan implemented one phase and stopped, every
        time. Measured over six weeks of real changes, the human answered 23
        of the 33 stops that showed a phase block with a bare go-ahead: a round
        trip each, for a decision already made. Since 0.61.0 the human
        releases as many phases as they choose where the phases are shown, and
        the agent stops after the last of them.

        The rule is said in four places, and they have to agree: the step that
        implements, the row that asks at the pause, the row that asks at a
        checkpoint and records the release, and the plan rule that says what
        `phased` means. One left behind would put the stop after every phase
        back, or ask a question whose answer the next step ignores."""
        step = self._line(self.skill, "7. With `red pause: phased`")
        self.assertIn("implement the phases the human released; stop after the last and read",
                      step)
        self.assertNotIn("one phase at a time", self.skill)
        pause = self._line(self.execution, "| 7.12 stops and the approved line")
        self.assertIn("Ask to proceed as a Decision prompt; under `phased` ask how far instead "
                      "(one phase, several, or all) and recommend nothing.", pause)
        self.assertIn("and under `phased` the last phase it covers as the next row records it.",
                      pause)
        checkpoint = self._line(self.execution, "| 8.7 stops with `red pause: phased`")
        self.assertIn("Print its evidence — build result, every pin green", checkpoint)
        self.assertIn("ask how far to continue as a Decision prompt: the next phase, several, "
                      "or all that remain; recommend nothing.", checkpoint)
        self.assertIn('`Phase <N> released by: "<their message>"`, N the last phase released.',
                      checkpoint)
        rule = self._line(self.plan_format, "13. Set the red pause")
        self.assertIn("and the human says how far to go: one phase, several, or all.", rule)
        self.assertIn("It stops again after the last phase they released, with its evidence, "
                      "while any remain.", rule)

    def test_phased_is_drafted_for_more_than_one_phase_and_pause_is_not(self):
        """0.42.0 drafted the red pause by tier and width: `skip` at small,
        `pause` at medium, `phased` at large or at three phases, because the
        tier measures risk and the phase count measures width. Since 0.61.0
        the human chooses the stops, so the draft only decides whether they
        are asked, and they are asked whenever there is more than one phase to
        choose from. `pause` is no longer drafted. A plan approved with it
        keeps working, which is 7.12's side of this rule: it stops for every
        value that is not `skip`."""
        rule = self._line(self.plan_format, "13. Set the red pause")
        self.assertIn("Draft `phased` when the planned files form more than one phase, "
                      "otherwise `skip`; the human flips it at the gate.", rule)
        for gone in ("`pause`", "at medium", "at large", "three or more phases"):
            self.assertNotIn(gone, rule, f"rule 13 still drafts by tier: {gone!r}")
        skeleton = self.plan_format.split("```markdown")[1].split("```")[0]
        self.assertIn("red pause: <phased | skip>", skeleton)
        self.assertIn("12. Stop unless the approved line says `red pause: skip`;", self.skill)

    def test_the_invariant_suite_is_asked_for_and_run_at_checkpoints(self):
        """`check-plan.py` requires the line and `check-redstate.py` says to
        run the suite at 7.10; the format has to show where the line goes, and
        a checkpoint has to count its result."""
        skeleton = self.plan_format.split("```markdown")[1].split("```")[0]
        at = skeleton.index(NL + "Verification" + NL)
        self.assertTrue(skeleton[at:].startswith(NL + "Verification" + NL + "- invariants: <"),
                        "the skeleton's Verification no longer opens with the invariants line")
        self.assertIn("`none — <reason>`", skeleton[at:at + 160])
        row = self._line(self.execution, "| 8.7 stops with `red pause: phased`")
        self.assertIn("the invariant suite green (a failure is an 8.6 finding)", row)

    def test_no_stop_prints_a_diff_stat_or_a_diff(self):
        """0.57.0 had the pause and the hand-over print a diff stat, one line
        per changed file, and the pause the diff as well; each checkpoint
        printed the diff since the last stop. Shown a stat of some sixty
        files at a real hand-over, the owner said it adds nothing: people read
        a change in their own tools, which show it better. So no stop prints
        the change. The pause still saves its diff beside the plan, where
        `--next` reads it, taken from a copy of the index: `git diff <base>`
        leaves new files out, and one session staged them intent-to-add and
        reset the index to get them in."""
        surfaces = [self.skill] + [f.read_text(encoding="utf-8")
                                   for f in (self.CHANGE / "references").glob("*.md")]
        for text in surfaces:
            self.assertNotIn("--stat", text)
            self.assertNotIn("git diff <diff-base>", text)
        self.assertIn("check-spec-surface.py\" --git <diff-base> --plan <plan-path>`",
                      self._line(self.skill, "4. Run `python3"))
        handover = self._line(self.skill, "4. Stop and hand the `ctdd-review` verdict")
        self.assertIn("to the human: name the final diff and wait.", handover)
        self.assertNotIn("print", handover.lower())
        row = self._line(self.execution, "| 7.12 stops and the approved line")
        self.assertIn("Run 8.4's command with `--patch <plan-dir>/<name>.prered.diff` added", row)
        self.assertIn("never touches the index, and neither do you", row)
        self.assertNotRegex(row, r"\bstat\b")
        self.assertNotIn("the diff it wrote", row)
        checkpoint = self._line(self.execution, "| 8.7 stops with `red pause: phased`")
        self.assertNotIn("diff", checkpoint)
        self.assertNotIn("diff", self._line(self.plan_format, "13. Set the red pause"))


class QuotedPathTests(unittest.TestCase):
    """git quotes non-ASCII paths by default, and the leading quote defeated every
    path pattern — so an edited test in any Slovenian, German, French or Japanese
    codebase classified as untouched surface and passed CI as trivial."""

    def test_git_quoted_non_ascii_test_path_is_still_test_surface(self):
        r = run('M\t"tests/Ra\\304\\215unTests.cs"\n')
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("SPEC SURFACE TOUCHED", r.stdout)

    def test_git_quoted_non_ascii_contract_path_is_contract_surface(self):
        r = run('M\t"contracts/pla\\304\\215ilo.yaml"\n')
        self.assertEqual(r.returncode, 1, r.stdout)

    @staticmethod
    def _skill_dir():
        return Path(__file__).resolve().parents[1] / "skills"

    def test_plan_placeholder_is_consistent(self):
        """`<n>` reads as a number and `<name>` as a slug; v0.9.4 recorded fixing
        this split once already, and a bulk path edit reintroduced it."""
        text = (self._skill_dir() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("docs/plans/<n>", text)

    def test_skill_descriptions_keep_headroom_below_the_cap(self):
        """Descriptions truncate at 1,536 characters and the routing exclusions
        sit at the tail, so the part that prevents overlap with the other skills
        is the part that disappears first."""
        import yaml
        for path in sorted(self._skill_dir().glob("*/SKILL.md")):
            fm = re.match(r"^---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.S)
            desc = yaml.safe_load(fm.group(1))["description"]
            self.assertLess(len(desc), 1490,
                            f"{path.parent.name} description has under 46 chars of "
                            f"headroom against the 1,536 cap")


class CrossSkillAgreementTests(unittest.TestCase):
    # 1,500 -> 1,000 (v0.24.0). The proxy is 5,000 tokens x 3 chars/token; these
    # bodies measure 4.00, so 15,000 is already about a third more conservative
    # than observed — ctdd-change is ~3,370 tokens against Anthropic's ~5,000
    # guidance. The reserve was a round number I picked, not a measurement, and
    # it was the binding constraint while the actual guidance had 1,600 tokens
    # spare. The alternative was relocating steps 7-10, which converts four
    # guaranteed-present survival probes into conditionally-loaded ones; that
    # stays filed with a trigger rather than forced to fit a number.
    # EARLY WARNING, NOT PROTECTION. The real constraint is now
    # MAX_PROBE_OFFSET_CHARS, which asserts where each must-survive rule sits
    # rather than merely that it is present — the presence form went vacuous the
    # moment the body was smaller than the proxy, because then the head slice is
    # the whole body.
    #
    # The body limit is now its OWN number, not `proxy - margin`. Those were two
    # different properties sharing one dial, which is how v0.31.0 went wrong: the
    # margin fired, and the response moved the constant the survival probes slice
    # on. The probes now assert *offset* against MAX_PROBE_OFFSET_CHARS
    # instead, so the proxy no longer carries that job and can stay put.
    #
    # 14,700 -> 15,500, on request. What it costs and what it does not:
    #   - It does NOT weaken the probes. Every must-survive rule is asserted to sit
    #     within 13,500 chars; the last one is at ~13,000.
    #   - It DOES mean up to 500 characters of body may sit past the 15,000-char
    #     compaction proxy. Content there is lost after a long session — acceptable
    #     only while the probe list covers everything load-bearing, which is the
    #     standing assumption this whole guard rests on.
    #   - Against the external number there is room: at the 4.16-4.50 chars/token
    #     an outside tokenizer measures for this content, 15,500 chars is roughly
    #     3,450-3,730 tokens, or 69-75% of Anthropic's ~5,000-token guidance.
    # 15,500 -> 15,800. The `ctdd-tests` review closed twelve High findings and
    # three judgement calls in one pass; five displacements were made first (the
    # plan-dir hint, the standalone clause, the H16 restatement, the H17 and H9
    # wordings, and the altitude row's justification). What is left is the rules
    # themselves. Still ~3,950 tokens at 4.0 chars/token, or 79% of Anthropic's
    # ~5,000-token guidance, and MAX_PROBE_OFFSET_CHARS remains the real
    # constraint on what survives compaction.
    # 15,800 -> 15,900 for seven Medium findings in `ctdd-tests`, the largest
    # being two altitude rows that fired on the same input with opposite actions
    # — one saying go to a higher boundary, the other to the smallest — in a
    # section that forbids inferring an order among condition-triggered rules.
    # Three displacements first: a redundant coverage row swapped for the missing
    # authorization case, an enumeration the Output contract restated, and the
    # disambiguator stated on both rows instead of one.
    # 15,900 -> 16,000 for the last five `ctdd-tests` Mediums. Two displacements
    # first: the craft lane explained step 6's rule from step 4, and the exit-2
    # and review-lane clauses were written as prose where a clause would do.
    # At 4.0 chars/token this is ~4,000 tokens, 80% of Anthropic's ~5,000-token
    # guidance; MAX_PROBE_OFFSET_CHARS still owns what survives compaction.
    # 16,000 -> 16,400 in v0.42.0: the diff-echo prohibition. A pilot change
    # shipped CustomerProfileSettingsTests reading appsettings values back
    # against the diff's own literals under a behavior-claiming name
    # (IsBoundedByTheConfiguredTimeouts) — red-then-green by construction,
    # observing nothing, implying a guarantee the residual risk had already
    # disclaimed. The write-step rule and the reverse naming rule cost ~470;
    # four rationale clauses paid ~175; the remainder is raised against a
    # kept specimen, the same bar as the three raises above.
    # Pilot intent (backlog.md, the owner's override) also clears the bar.
    # 16,400 -> 16,420 in v0.65.0, pilot intent: the `ctdd-tests` bullet on what
    # a quiet break needs names `check-breaks.py`, and a script named in a
    # SKILL.md must carry its plugin-root path, 30 characters. The owner was
    # shown a shorter last clause that fits 16,400 and chose the wording as
    # approved, with this raise. The body is 16,419.
    BODY_LIMIT_CHARS = 16_420

    # Kept as the early warning it always was, now against the proxy rather than
    # as the body limit itself.
    MINIMUM_MARGIN_CHARS = 300
    # Raised once, deliberately, for plan tiers (v0.24.0). This ratchet measures
    # agent context — loaded once, cached, cheap. Tiering spends ~700 characters
    # of it to take roughly 2,000 words off every small plan a human reads at the
    # gate, on every change; the 2026-07-27 plan ran to 3,166 words and ~14
    # minutes. The proxy cannot see what is being bought, and refusing a good
    # trade because a proxy says no is the wrong use of a guard. Two blocks of
    # rehearsed checker output were cut from worked-change.md first, so the raise
    # is 500 rather than 1,200. Lower it again if worked-change.md is retired.
    # Raised to 38,000 for plan tiers, then lowered again when the lane-variants
    # table came out of worked-change.md: six of its seven lanes were already in
    # the body, and the one real-use run copied the walkthrough prose, not the
    # table. A ratchet that only goes up is a budget with extra steps.
    # A RATCHET, NOT A BUDGET. No published guidance bounds per-change reference
    # load; this number was set to wherever the content happened to be, and it has
    # moved five times. That is not a defect in the number — its only job is to make
    # growth a *decision* instead of a drift, and it has done that four times in one
    # session, three of which produced real displacement.
    #
    # What it must not do is settle the decision. Hitting it means: displace, or
    # raise it and record why. It was once used to silently drop an addition the
    # human had asked for, which is the failure mode to avoid — surface the conflict
    # rather than resolving it by deleting the cheapest thing.
    #
    # For scale: ~10,000 tokens per plan-gated change puts this 5th of Anthropic's
    # 62 shipped skills by loaded prose; canvas-design is 3.5x larger.
    # 40,400 -> 41,000, raised on request after the v0.11-v0.20 audit. Every
    # rule-shaped and prose line that has existed in skills/ since v0.11.3 has now
    # been read individually — 267 of them — and fourteen purpose sentences were
    # found lost to the rewrites that turned guidance into contracts. Most were
    # covered or marginal; the ones restored are criteria a step applies, not
    # explanation, and two of the three landed in ctdd-tests where no increase was
    # needed at all.
    #
    # 41,000 chars is ~10,250 tokens: 5th of Anthropic's 62 shipped skills by
    # loaded prose, with canvas-design 3.5x larger. The headroom is deliberate —
    # a ceiling with 48 characters spare blocks correctness work, which is how the
    # consumer-driven pin came to be dropped and reported as a displacement.
    # 41,000 -> 41,500, for the six workflow-correctness findings of v0.31.0:
    # a restored approval exclusion, a trivial lane with no unwind path, two
    # prompt options nothing consumed, a write freeze that never re-armed, and a
    # step 8 body that assumed a plan the trivial lane never wrote. One of the
    # six was a deletion. None is new guidance; all are repairs to instructions
    # that could not be executed as written.
    # 41,500 -> 41,800 for Part A: a post-change pin-fail state (the method's most
    # important signal had no state and the nearest row said to amend the pin
    # away), the trivial lane no longer skipping the validator, tests, suite and
    # build, and step 8's Enter no longer satisfiable by the empty set. Net of
    # deleting 7.7's pre-implementation after-run.
    # 41,800 -> 42,300 to restore the step 8.4 inventory to worked-change.md.
    # `check-spec-surface` had appeared ZERO times in the file: a budget
    # displacement removed the block and left the prose after it referring to an
    # inventory nobody could see, so both 3.3 and 8.4 were undemonstrated in the
    # one file that exists because agents copy examples. The output is a real run,
    # pasted verbatim, and the quoted-literal guard checks it against the script.
    # 42,300 -> 42,400 for the last two Tier 1 repairs: step 10's Enter, which was
    # satisfied at 9.3 while 9.4 said wait, and `Business requirement` in the
    # gate-visible set, which step 9.2 back-translates against and the approver
    # never saw. Four displacements were made first — a rationale line that
    # restated 9.2, step 10's own essay, 10.2 restating 10.1's condition inverted,
    # and "every other decision" when the list stopped being a remainder — so what
    # is left is the fixes themselves at minimal wording.
    # 42,400 -> 42,700 for four judgement-call repairs: the approval gate no
    # longer asks the agent to recommend its own plan, the negative control is
    # scoped to the lane where no plan is in flight, the test verdicts map into
    # ctdd-review's real categories, and the plan directory is resolved rather
    # than assumed. The plan-dir work paid for itself — replacing five hardcoded
    # `docs/plans/` mentions with the resolved form ran 13 characters cheaper than
    # the assumption it removed.
    # 42,700 -> 43,000 for four mechanical repairs from the second review pass:
    # a break-point row for the 7.2 contamination stop (declared a Stop in the
    # step header with no row anywhere), a row for a summary-only run (the two
    # lanes gave that log opposite diagnoses), the `Changed existing assertions`
    # check tied to its trigger, and 3.2 naming who may have authored the diff —
    # it required only that one "already exists", so an agent that explored and
    # patched in an earlier turn could classify its own edit as pre-existing.
    # 43,000 -> 43,200 for the three judgement calls the human decided:
    #   - `NOT RUN` needs the same prompt a decline does. Removing `defer` from
    #     9.1's options left the identical escape under another name, and the
    #     canonical example establishes unavailability by construction — so a
    #     money-path change could ship with no `declined by human`, which is the
    #     only value that fires rule 8's fallback.
    #   - 8.6 re-runs with `--approval`, so an amendment cannot be re-approved by
    #     the original message. The digest existed and nothing checked it.
    #   - The colocated note writes to a path the plan named. The Output contract
    #     said "listed in the plan" while the reference said no section names one,
    #     and the remedy — report it in the packet — ran after 9.3 printed it.
    # 43,200 -> 43,300. `--plan`, `--diff` and `--approval` were built and never
    # invoked by any step — dead code that made the deficit direction, the trivial
    # cross-check and the staleness check unreachable in practice. Wiring them cost
    # this, net of displacing 8.5's hand comparison, which `--plan` now does in
    # both directions.
    # 43,300 -> 43,500. The canonical summary named none of the seven decisions
    # the format requires it to name — so an agent copying it approved a plan
    # whose `Residual risk` says a load-bearing path is covered only by the sealed
    # hold-out, without ever being told. Naming them is the cost; three
    # displacements were made first (the summary rewritten as pointers rather than
    # restatements, the hold-out request trimmed, the worked command shortened).
    # 43,500 -> 43,600. `ADR:` on the mandatory categorical line was parsed by
    # nothing, so a plan could name a decision record and never write one — or say
    # `ADR: none` while the diff rewrote one. The trivial-lane retraction told the
    # agent to unprint stdout. Step 9's Stop fired on a hold-out the trivial lane
    # cannot declare. And `Verification` was the one evidence lane with no
    # artifact: red state and pins each have a log, its four commands had free
    # text. Two displacements first — 8.4's restatement of what `--plan` reports,
    # and 8.5's restatement of 8.3's four commands.
    # 43,600 -> 43,700. The self-review exception ("never dispatch it yourself
    # *unless asked*") licensed exactly what the same sentence calls
    # non-independent, and conceded a subagent does not fix it. Keeping the
    # exception preserves the workflow; the packet's new `Review:` field stops the
    # independence claim being silently false when it is used.
    # 43,700 -> 43,800 for the Approval record's file destination: `--approval`
    # was mandated at 8.6 against a record whose only destination was stdout, so
    # the command could never succeed.
    # 43,800 -> 46,000 for v0.41.0's `Behavior flow` section (rule 12, three
    # skeleton lines, the example's paired flows). The gap it closes: a plan
    # carried behavior as one `Intended behavior` sentence plus test bullets,
    # so the gate reader could not reconstruct the runtime sequence or see how
    # it changes. Displacement first, per this message: the rule and example
    # were compressed ~30% and the worked-change cross-reference dropped before
    # the ratchet moved; the raise restores the same ~450-char margin the
    # previous ceiling held.
    # Raised 46000 -> 47000 in v0.42.0 for phased implementation — the first
    # raise, and the bar any future raise must clear: recorded pain (the
    # pilot's huge-change miss), subtraction exhausted (7 chars left after
    # fourteen rationale cuts), and the feature fully specified in the
    # backlog before the space existed. Reference discounting was rejected:
    # these files load at least once per plan-gated change, so route total
    # approximates real context cost wherever the text lives.
    # Pilot intent (backlog.md, the owner's override) also clears the bar.
    # 47000 -> 47200 in v0.42.0, intent-born: the pilot compared two real
    # pause presentations and chose the wide scannable table over the
    # flow-ordered snippet blocks, phases as its headings. Owner's
    # override (backlog.md) — no specimen required beyond the comparison.
    # 47200 -> 47300 in v0.42.0, intent-born: the decision summary came back
    # from a real gate bundled into lettered groups A-D, several decisions
    # per bullet, which coarsens refusal to all-or-nothing. Owner's
    # override. Third presentation fix in one release on a route with no
    # slack: the filed steps-7-10 refactor is now overdue, not optional.
    # 47300 -> 47400 in v0.42.0, intent-born: two real surfaces came back
    # as label-prefixed vertical blocks plus a thin second phase table,
    # losing the descriptive column. The row now fixes the shape exactly:
    # two columns, full sentences, phases as headings over that same
    # table. Owner's override.
    # 47400 -> 47900 in v0.44.0, intent-born: the owner asked for margin so the
    # route stops shortening prose to fit. +500, deliberately modest, restoring
    # the ~450-char margin the v0.41.0 note says the previous ceiling held.
    #
    # Counsel recorded beside the number, because the raise weakens something
    # that was working: this ceiling is arbitrary in origin, but every time it
    # fired across v0.43.0 and v0.44.0 it found a genuine restatement rather
    # than forcing a cut — `no architecture assumed` duplicated a clause two
    # words earlier, and two guidance sentences restated the worked example and
    # a script's own exit-2 diagnostic. Nothing was lost to shortening; the
    # search for redundancy is what the pressure bought. A larger raise would
    # have stopped that search rather than unblocking it.
    #
    # This does not touch what actually binds elsewhere: `ctdd-tests` sits at
    # 16,290 of BODY_LIMIT_CHARS 16,400 with no reference to move procedure
    # into, and the filed steps-7-10 relocation is still the only change that
    # moves the route number rather than the ceiling.
    # 47,900 -> 48,700 in v0.51.0, intent-born: the owner asked that the canonical
    # example's `Existing behavior` and `Behavior flow` be written the way a person
    # explains them - a framing sentence first, plain words before identifiers,
    # each pin named in the sentence it supports, the one unpinned behavior called
    # out in words - after a real plan's by-file inventory (nine bullets, three
    # opening with the same 107-character path) read as a lookup table. The example
    # is the operative instruction, so the example is where agents learn the shape;
    # a rule saying "write prose" would not have done it. +802 net.
    #
    # The search the counsel above asks for ran first and found one restatement:
    # rule 12 described the two blocks, their order, full sentences and a step per
    # stage, every one of which the example shows. That text came out and the fork
    # convention the example cannot show (its flow has no branch) went in, netting
    # -10. worked-change.md holds no copy of the example, and the gate-visible echo
    # is the guarded deliberate one. Nothing else in the route restates the
    # example, so the remainder is the example itself, and the limit moves.
    #
    # 48,700 — 48,900, intent-born 2026-09-21, and the smallest of the three
    # movements on record. The owner reported that stops almost never offer
    # selectable options and that they have to type every decision, then chose
    # selectors at every stop including the step 6 gate. Two things had to change
    # in the body: the Decision prompt row, whose one mangled sentence
    # (`...never as a selector: print them and end the turn`) read as the whole
    # rule rather than a three-step exception - the observed behaviour is the
    # inverse of the contract, options produced ONLY at the three exempt steps and
    # bare yes/no prose everywhere else - and 6.3/6.4, which demanded a typed
    # message. Nothing in the route restates either, so there was nothing to
    # displace and the limit moves. The counsel recorded beside the work: what
    # this gives up is the v0.52.0 guard's premise, so the approval record can no
    # longer distinguish a deliberate selection from a selector resolving on a
    # harness default - the failure that once edited a production file against a
    # gate nobody passed. The guard now demands the record SAY which; that is
    # traceability, and prevention moved to the harness.
    #
    # 48,900 — 51,200, intent-born 2026-11-14, and the largest movement on
    # record: +2,480 for seven decisions the owner made from one session's
    # findings, each measured before and after against a scenario built from
    # the session moment (evals/workflow/). Where it went: the body +493 (the
    # approval that covers its own dictated change, the finding-and-fixes
    # prompt at 8.6, the lighter-lane hook, the hand check asked once at 9.1),
    # plan-format +888 (`Amendments`, `Structure` with its three bullets, the
    # constrained `red:` form, rule 15), worked-change +770 (the step 6 and
    # 8.6 walk-throughs rewritten to the new flow, which is what agents copy),
    # execution +329 (honest stubs, the premature-green amendment, the full
    # run before the packet). Displaced first: the Approval record's shape
    # moved out of the body into `check-plan.py --gate`'s own output, and the
    # lighter lane's definition lives only there too, printed under the delta
    # block that grants it rather than as a Break points row. What the route
    # gained in exchange is measured in the same place: ten gates for one
    # change, six of the nine re-presentations byte-identical to the one
    # before, four typed approvals lost. The counsel beside the work: three of
    # the seven loosen `approve the exact revision`, and what holds them is
    # the checker's comparison of two files, not this prose.
    #
    # 51,200 — 51,700, intent-born later on 2026-11-14: +469 for the seven
    # proposals the owner chose to build out of the nineteen that release
    # left. Four of the seven cost the route nothing or gave some back,
    # because they are a checker's behaviour: `--approval` refusing a plan
    # that still asks, the dirty list recorded at the first gate, the
    # invariant-suite reminder `check-redstate.py` prints at 7.10, and step
    # 5.5, displaced into what `--plan-dir` prints (the body is 54 smaller).
    # What the rest needs has to be read by the agent where it acts:
    # execution +319 (the checkpoint row says which four runs a phase owes and
    # that 8.3's whole list waits; the 7.12 row names the stat that counts new
    # files and never touches the index), plan-format +204 (the `invariants:`
    # line in the skeleton and in the example, which is what agents copy).
    # No displacement was found for those: the only candidate was one clause
    # of worked-change.md naming `--post-approval`, 33 characters, and
    # dropping it would have taken that flag out of every surface.
    #
    # 51,700 — 52,050 in v0.60.0, the owner's decision on 2026-11-19: +421
    # for three of the nine decisions that followed a session losing the
    # whole skill at a compaction. The body is +198: a resume clause after
    # step 10 (+233) and the packet's file in its Output contract row (+57),
    # with step 8's `Enter:` displaced into a `--next` check (250 -> 158,
    # -92), because the script now judges what that sentence listed: each
    # evidence lane, at least one named test, and a recorded release.
    # execution.md is +223: the release lines the 7.12 and 8.7 rows have
    # the agent append (+86, +91), and where step 9.3 saves the packet (+46).
    # The owner approved 52,000 on an estimate of about 300; it came to 341,
    # because the script-anchoring guard requires the full command in step 8
    # and the two release rows were drafted after the estimate. Told of the
    # 41 over, the owner chose to keep 52,050 the same day rather than take
    # a displacement for it.
    #
    # 52,050 — 52,400 in 0.63.0, approved by the owner on 2026-12-09: each
    # test in a plan names the step of the flow it covers and says what it
    # covers in plain words, so that the gate can print the flow with the
    # cases under each step that changes. plan-format.md is +349, taking the
    # route from 51,987 to 52,336: a `flow:` line and a reworded `covers:`
    # placeholder in the skeleton, and on every test of the example a
    # `flow:` line and a `covers:` sentence rewritten in plain words, which
    # is what agents copy. No displacement was found worth making, and the
    # owner approved the move.
    #
    # 52,400 — 53,000 in 0.64.0, approved by the owner on 2026-12-09 ("Build
    # it", once told the cost: about +625 on plan-format.md, 561 over). At a
    # real gate the owner found the plan's top hard to read: no title, the
    # requirement after some 1,400 characters of decisions, and an intended
    # behavior written in code words. The skeleton and the example now open
    # with a title, the requirement and the intended behavior in plain
    # words, then the highest risk and `You can refuse:` and `You act:` as
    # numbered lists, then the `Risk:` line. plan-format.md is +626, taking
    # the route from 52,336 to 52,962. The displacement on offer, cutting
    # the two sentences that describe the summary in prose, is pinned by
    # guards, and the owner took the move instead.
    #
    # 53,000 — 53,050 in 0.66.0, approved by the owner on 2026-12-15 ("Build
    # it", once told the cost: 31 over with the displacement below, 79
    # without it). The owner asked for the plan's own judgment calls at the
    # gate, in the shape the hand-over gives its calls, with nothing said
    # twice. plan-format.md is +117: the sentence naming what the gate prints
    # names `Proceeding unless you object`, and the example's two bullets,
    # which restated its own flow, became one call with the other way. The
    # displacement taken: the Gate presentation row no longer asks the agent
    # to list, after the block, the refusable decisions the block has printed
    # since 0.64.0 (-48 on the body). The route goes from 52,962 to 53,031.
    # 0.66.1 takes it to 53,009: step 6 of worked-change.md, on the owner's
    # word the same day, names the block `--gate` prints instead of listing
    # its parts.
    MAX_PLAN_GATED_METHODOLOGY_CHARS = 53050
    """ctdd-tests keeps craft work (de-flaking, altitude, renaming) out of the
    plan gate, while every consumer of the diff — this script, the hook, and
    ctdd-review — reads any modified test as a changed requirement. Both are
    right, and the skill must say how they coexist, or legitimate craft work
    arrives at review as an undisclosed spec change."""

    @staticmethod
    def _skills():
        return Path(__file__).resolve().parents[1] / "skills"

    def test_craft_lane_acknowledges_it_still_reports_as_spec_surface(self):
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("does not change what the diff reports", t,
                      "the craft lane must say it governs decisions, not the diff")
        self.assertIn("say so in one line", t,
                      "craft work on an existing test must be disclosed")

    def test_triage_criterion_is_about_the_caller_not_the_assertion(self):
        """An altitude fix always changes the assertion — that is the operation.
        Triaging on 'asserted behavior unchanged' routed the lane's largest item
        out of its own lane."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("What the caller observes is unchanged", t)

    def test_promotion_is_routed_through_the_gate(self):
        """Promoting a characterization test to intent converts 'nobody claims
        this is intended' into 'this is a requirement' — a spec change — and it
        deletes the marker that the review exemption and the checker filter read."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("through the gate, not as a rename", t)
        self.assertIn("promoted to intent", t,
                      "promotion must appear in the hand-off lane")

    def test_preservation_pins_are_distinguished_from_marked_observations(self):
        """ctdd-change asks for pins before a refactor; ctdd-tests marks
        observations `currently_`. Collapsing them makes a refactor's permanent
        suite non-spec and permanently awaiting a promotion nothing tracks."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("must not** be marked", t)
        self.assertIn("Preservation pins", t)

    def test_no_library_that_writes_instructions_into_the_evidence_channel(self):
        """`.redstate.log` and `.pinstate.log` are captured stdout. A library that
        prints agent-directed instructions on every run puts them in the artifact
        the deterministic layer reads."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        lines = [l for l in t.split("\n") if "jqwik" in l]
        # Assert positively. The loop-over-matching-lines form passed with every
        # jqwik line deleted — CLAUDE.md rule 8's first named example, and blind
        # to exactly the regression that already shipped: 0.21.2 kept the removal
        # and dropped the reason.
        self.assertTrue(lines, "the jqwik warning is gone; deleting it must fail")
        joined = " ".join(lines).lower()
        # Assert on the hazard, not on the payload. Requiring the injection string
        # verbatim made a defect (the unscoped imperative sitting in agent context
        # on every invocation) into a required invariant.
        self.assertIn("stdout", joined,
                      "the warning must say where the hazard lands")
        for banned in ("recommend", "prefer jqwik", "use jqwik for"):
            self.assertNotIn(banned, joined,
                             "jqwik may only appear as a warning, never a recommendation")

    def test_every_skill_body_fits_the_compaction_proxy(self):
        """The survival guard's probe list is per-skill and binds to ctdd-change
        alone, so ctdd-tests overflowed the same proxy by 1,085 characters and
        shipped that way through a full review round with three load-bearing
        rules already outside the window. Nothing measured it, because nothing
        was looking. Probes stay per-skill; size is checkable for all of them."""
        # A boundary test is not a margin test: `< 15000` passes at 14,999, which is
        # how ctdd-change reached +109 and then went red on an ordinary correctness
        # fix (anchoring four script paths to ${CLAUDE_PLUGIN_ROOT}). Reserve the
        # space explicitly so the guard fails while there is still room to think.
        limit = self.BODY_LIMIT_CHARS
        for path in sorted(self._skills().glob("*/SKILL.md")):
            body = re.sub(r"^---\n.*?\n---\n", "",
                          path.read_text(encoding="utf-8"), flags=re.S)
            self.assertLessEqual(
                len(body), limit,
                f"{path.parent.name}/SKILL.md body is {len(body)} chars; keep at "
                f"least {self.MINIMUM_MARGIN_CHARS} chars of compaction margin "
                f"below the {ChangeSkillStructureTests.COMPACTION_PROXY_CHARS}-char "
                f"proxy, so a correctness fix never has to fight the budget")

    def test_plan_gated_methodology_has_a_route_cost_ratchet(self):
        """The body-size guard stayed green while mandatory references doubled the
        real plan-gated instruction load from 19,179 to 40,800 characters. Count
        the route the skill actually orders, not just the always-loaded body."""
        root = self._skills() / "ctdd-change"
        skill = (root / "SKILL.md").read_text(encoding="utf-8")
        body = re.sub(r"^---\n.*?\n---\n", "", skill, flags=re.S)
        unconditional = {
            "worked-change.md", "plan-format.md", "execution.md",
        }
        total = len(body) + sum(
            len((root / "references" / name).read_text(encoding="utf-8"))
            for name in unconditional
        )
        self.assertLessEqual(
            total, self.MAX_PLAN_GATED_METHODOLOGY_CHARS,
            f"plan-gated methodology is {total} chars; the ratchet is "
            f"{self.MAX_PLAN_GATED_METHODOLOGY_CHARS}. Displace or condition "
            "existing instruction before adding more")

    def test_route_budget_names_every_unconditional_reference_load(self):
        """A route ceiling is accounting theatre if a new mandatory reference can
        be added without entering the sum. ADR and colocated-note references are
        excluded only because their load lines carry observable conditions."""
        skill = (self._skills() / "ctdd-change" / "SKILL.md").read_text(
            encoding="utf-8")
        actual = set()
        for line in skill.splitlines():
            match = re.search(r"\bread `references/([^`]+)`", line, re.I)
            if not match:
                continue
            prefix = line[:match.start()].lower()
            conditional = any(marker in prefix for marker in (
                "when ", "if ", "stop on", "for a standalone"))
            if not conditional:
                actual.add(match.group(1))
        self.assertEqual(
            actual, {"worked-change.md", "plan-format.md", "execution.md"},
            f"update the plan-gated route budget when unconditional loads change: "
            f"{sorted(actual)}")

    def test_review_packet_reloads_execution_and_verifies_both_pin_runs(self):
        """The final packet named execution.md without re-reading it after a long
        session, then mechanically checked only the pre-change pin log even though
        ctdd-review requires both the before and after runs."""
        root = self._skills() / "ctdd-change"
        skill = (root / "SKILL.md").read_text(encoding="utf-8")
        step9 = skill.split("\n9. **Produce the review packet.**", 1)[1].split(
            "\n10. ", 1)[0]
        self.assertIn("Read `references/execution.md` now", step9)
        execution = (root / "references" / "execution.md").read_text(
            encoding="utf-8")
        self.assertIn("<pin-log>", execution)
        self.assertIn("<pin-after-log>", execution)
        self.assertIn("Pin state before:", execution)
        self.assertIn("Pin state after:", execution)
        worked = (root / "references" / "worked-change.md").read_text(
            encoding="utf-8")
        self.assertIn("Pin state before:", worked)
        self.assertIn("Pin state after:", worked)

    def test_holdout_packet_preserves_not_run_and_named_runner(self):
        """A CI outage was previously converted into a human decline, and the
        packet's exact schema then omitted the NOT RUN state the workflow allowed."""
        root = self._skills() / "ctdd-change"
        skill = (root / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("result from the named runner", skill)
        execution = (root / "references" / "execution.md").read_text(
            encoding="utf-8")
        packet = execution.split("## Review packet shape", 1)[1]
        self.assertIn("NOT RUN — <reason>", packet)

    def test_every_plan_edit_refreshes_the_checker_result(self):
        """A resolved BLOCKING answer edited the canonical plan after check-plan
        passed, but the worked example said the checker need not run again. The
        approval then authorized content the recorded checker never inspected."""
        root = self._skills() / "ctdd-change" / "references"
        fmt = (root / "plan-format.md").read_text(encoding="utf-8")
        self.assertIn("Re-run the checker after every plan edit", fmt)
        worked = (root / "worked-change.md").read_text(encoding="utf-8")
        # The example points to field rule 11 now instead of restating it —
        # and the rule itself was wrong: it said *remove the question*,
        # which fails the very re-run it tells you to make, because the
        # section is required.
        self.assertIn("Field rule 11 governs", worked)
        self.assertNotIn("checker did not have to run again", worked)

    def test_every_bundled_reference_is_tracked_by_git(self):
        """Existence on disk is not shipping. `worked-change.md` existed locally,
        was never added, and every guard passed — the skill ordered a read of a
        file no clone had. Writing this guard reproduced the bug immediately:
        `execution.md` was untracked too. Third instance 2026-08-29:
        `docs/companions-routing.md`, announced in the changelog, outside the
        `skills/` glob this guard used to walk. Skipped outside a git checkout
        so the suite still runs from an export."""
        import subprocess
        root = self._skills().parent
        probe = subprocess.run(["git", "-C", str(root), "rev-parse", "--git-dir"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        if probe.returncode != 0:
            self.skipTest("not a git checkout")
        def tracked(rel):
            r = subprocess.run(["git", "-C", str(root), "ls-files", "--error-unmatch", rel],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            return r.returncode == 0

        for ref in sorted(self._skills().glob("*/references/*.md")):
            rel = ref.relative_to(root).as_posix()
            self.assertTrue(tracked(rel),
                            f"{rel} is bundled and loaded but not tracked; it will "
                            f"be absent for everyone but its author")

        # Widened after a third instance: `docs/companions-routing.md` was
        # announced in the changelog and never added, and this guard could not
        # see it because it globbed `skills/` alone — a guard written for a class
        # and applied to one directory. The rule that catches all three without
        # false alarms is *named somewhere, and present here, so it must ship*.
        # Paths that name a file in the reader's own repository (the worked
        # example's test files, `<plan-dir>/<name>.md`) do not exist here, so
        # they are silently and correctly ignored.
        # Extraction deliberately does not key on backticks. Pairing ``…`` spans
        # across a document that also contains fenced blocks silently offsets
        # every span after the first fence, and the first attempt here returned
        # 834 spans from CHANGELOG.md containing not one real path. `is_file()`
        # below is what prevents false positives, so the markup is not needed:
        # a path naming a file in the reader's own repository (the worked
        # example's test files, `<plan-dir>/<name>.md`) does not exist here and
        # is silently and correctly ignored.
        named = set()
        candidate = re.compile(
            r"[A-Za-z0-9_][\w./-]*\.(?:md|py|json|ya?ml|sh|txt|cfg|toml)\b")
        sources = [root / "CHANGELOG.md", root / "README.md"]
        sources += sorted((root / "docs").glob("*.md"))
        sources += sorted(self._skills().glob("*/SKILL.md"))
        sources += sorted(self._skills().glob("*/references/*.md"))
        for src in sources:
            if not src.exists():
                continue
            for hit in candidate.findall(src.read_text(encoding="utf-8")):
                if (root / hit).is_file():
                    named.add(hit)
        self.assertGreaterEqual(
            len(named), 6,
            f"path extraction found only {sorted(named)}; the widened check would "
            "pass vacuously")
        for rel in sorted(named):
            self.assertTrue(tracked(rel),
                            f"{rel} is named in a shipped document and exists here, "
                            f"but is not tracked; a fresh clone gets the reference "
                            f"and not the file")

    def test_every_script_reference_is_anchored_to_the_plugin_root(self):
        """The scripts live in Claude Code's plugin directory, not the repository
        under review, so a bare `check-spec-surface.py` runs nothing — or worse,
        whatever happens to sit at that name in the target project. The changelog
        already records this exact failure for the CI recipe; the procedural
        rewrites then reintroduced it in ctdd-review and ctdd-tests by stripping
        the anchor along with everything else they compressed."""
        for path in sorted(self._skills().glob("*/SKILL.md")):
            text = path.read_text(encoding="utf-8")
            for i, line in enumerate(text.split("\n"), 1):
                for m in re.finditer(r"[\w.-]*\.py\b", line):
                    self.assertTrue(
                        line[:m.start()].endswith("${CLAUDE_PLUGIN_ROOT}/scripts/"),
                        f"{path.parent.name}/SKILL.md:{i} names {m.group(0)} without "
                        f"the ${{CLAUDE_PLUGIN_ROOT}}/scripts/ anchor")

    def test_a_required_holdout_is_presented_as_a_bounded_decision(self):
        """Zero executions across six load-bearing changes. The ask was
        "write 1-3 sealed tests" — unbounded, at the moment of approval, with no
        stated alternative. The format now requires named assertions, `write` and
        `decline` with their consequences, and a recommendation, because the
        example is what the agent copies."""
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        self.assertIn("Present a required hold-out as a decision, not a notice", fmt)
        example = fmt[fmt.find("## Complete example"):]
        block = example[example.find("Hold-out"):]
        block = block[:block.find("\n\n")] if "\n\n" in block else block
        for field in ("- options:", "- recommended:"):
            self.assertIn(field, block,
                          f"the worked hold-out lost {field!r}; models copy the example")
        self.assertIn("decline", block)

    def test_the_review_verdict_is_dispatched_not_self_issued(self):
        """9.4 said `Invoke ctdd-review ... never state that verdict yourself`.
        Both halves are satisfiable only in a separate context, and `invoke` reads
        as `load the skill here`. On 2026-07-30 the agent loaded ctdd-review into
        its own session and issued the verdict on its own diff; on 2026-07-27 it
        read the same words the other way and refused. Two defensible readings of
        one sentence is a defective sentence."""
        t = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("hand the `ctdd-review` verdict to the human", t)
        self.assertIn("never dispatch it yourself unless asked", t)
        self.assertNotIn("Invoke `ctdd-review` on the final diff", t)
        # and not the 0.24.1 wording, which read as a licence to spawn one
        self.assertNotIn("Dispatch `ctdd-review` on the final diff", t)

    def test_the_workflow_reads_adr_markers_and_scans_on_new_surface(self):
        """Markers only help if a step reads them, and they are absent exactly
        where a decision is most likely to be contradicted unseen: new contract
        surface, which has no test trail to carry one. Step 2 reads the markers
        on what it is already reading; the title scan covers the case where there
        is nothing to read."""
        t = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        step2 = t.split("\n2. **Read the existing slice.**", 1)[1].split("\n3. ", 1)[0]
        self.assertIn("ADR-NNNN", step2)
        self.assertIn("adds contract surface", step2)
        # `docs/adr/` is where this plugin *writes* a new ADR; it is not where
        # every repository *keeps* them. Naming it here would send the scan to
        # the wrong place in any repo using `adr/`, `doc/adr/` or its own layout,
        # and silence there reads as "no decision applies".
        self.assertNotIn("docs/adr/", step2)

    def test_a_matched_adr_contributes_preservation_pins(self):
        """An ADR whose decision no test protects is one this change can reverse
        silently. Pins are named at plan time, so the rule belongs in the plan
        format rather than at the step that invokes ctdd-tests."""
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        self.assertIn("Pin the tests that already assert a decision recorded by any ADR", fmt)

    def test_the_adr_verdict_never_claims_no_decision_applies(self):
        """Marker matching sees only decisions someone annotated. An unmarked ADR
        is invisible to it, so the verdict must report relevance and never
        absence — the fail-silent shape this repo keeps producing is a mechanism
        stating a stronger conclusion than it earned."""
        src = (self._skills().parent / "scripts"
               / "check-spec-surface.py").read_text(encoding="utf-8")
        self.assertIn("no marker does not prove no decision applies", src)
        self.assertNotIn("No relevant ADRs", src)
        self.assertIn("A marker pointing at nothing is a lost decision", src)

    @staticmethod
    def _normalise_checker_text(s):
        return _norm(s)

    def test_no_operative_rule_is_stranded_in_an_unloaded_rationale(self):
        """The existing probe covers `ctdd-review` only, because that is the skill
        that shipped the defect — while `test_reference_loaders_survive_the_same_
        boundary` deliberately exempts `rationale.md` from the loader check. So the
        known recurrence path was unguarded in the larger skill: a rule moved into
        `ctdd-change/references/rationale.md`, which is marked do-not-load during a
        change, is a rule no agent executing the steps ever reads.

        A rule is operative if it is an imperative a step must follow. Rationale
        may explain; it may not be the only place an obligation appears."""
        import re as _re
        for skill in ("ctdd-change", "ctdd-tests", "ctdd-review"):
            rat = self._skills() / skill / "references" / "rationale.md"
            if not rat.exists():
                continue
            elsewhere = "\n".join(
                f.read_text(encoding="utf-8")
                for f in (self._skills() / skill).rglob("*.md")
                if f.name != "rationale.md")
            for line in rat.read_text(encoding="utf-8").split("\n"):
                s = line.strip().lstrip("-*0123456789. ").strip()
                if len(s) < 30:
                    continue
                # An imperative obligation, not an explanation.
                if not _re.match(r"(Never|Always|Do not|Stop|Require|Record|Report|"
                                 r"Verify|Write|Invoke|Name|Treat)\b", s):
                    continue
                key = " ".join(_re.findall(r"[a-z]{5,}", s.lower())[:4])
                if not key:
                    continue
                self.assertTrue(
                    all(w in elsewhere.lower() for w in key.split()),
                    f"{skill}/rationale.md carries an obligation that appears "
                    f"nowhere an agent loads: {s[:90]!r}")

    def test_the_inventory_compares_against_the_plan_in_both_directions(self):
        """8.5 stops only when the inventory EXCEEDS the plan. The deficit was
        unhandled: a plan naming `openapi.yaml — relax the amount constraint`
        whose contract file is never edited leaves the inventory a subset, no stop
        fires, and an approved contract change simply does not ship."""
        import subprocess, tempfile, os, sys as _s
        plan = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                           encoding="utf-8")
        plan.write("Files likely to change: `payments/api/Capture.cs`, "
                   "`payments/contract/openapi.yaml`\n")
        plan.close()
        try:
            r = subprocess.run(
                [_s.executable, SCRIPT, "--plan", plan.name],
                input="M\tpayments/api/Capture.cs\n", capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=15)
            self.assertIn("Planned but untouched", r.stdout)
            self.assertIn("openapi.yaml", r.stdout)
            # Not report-only: a file the plan approved and the diff never
            # touched produced the same verdict a clean tree does — *no spec
            # surface touched*, the string the trivial lane opens on — so an
            # approved contract change that was never written read as nothing
            # to see, in the packet and at the gate.
            self.assertEqual(r.returncode, 1, r.stdout)
        finally:
            os.unlink(plan.name)

    def test_a_submodule_bump_is_unread_surface_not_no_surface(self):
        """A gitlink shows in the parent diff as `M<TAB>sub` and git cannot see
        through it, so a submodule whose tests changed `assert 1` to `assert 0`
        counted as `other` and produced *no test/contract/ADR surface touched* —
        the string SKILL.md 3.3 opens the trivial lane on, verbatim. Unknown
        content is not the same as no surface."""
        import subprocess, sys as _s
        r = subprocess.run([_s.executable, SCRIPT], input="M\tsub\n",
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=15)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("Unread surface", r.stdout)
        self.assertNotIn("no test/contract/ADR surface touched", r.stdout)
        # a plain production file is still not surface
        r2 = subprocess.run([_s.executable, SCRIPT], input="M\tsrc/App.cs\n",
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=15)
        self.assertEqual(r2.returncode, 0, r2.stdout)

    def test_the_readme_names_a_hook_location_claude_code_loads(self):
        """The README told marketplace users — the path it says most take — to copy
        `hooks.json.example` into `.claude/`, which is not a location Claude Code
        reads. That yields a hook that silently never runs."""
        readme = (Path(SCRIPT).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
        self.assertIn(".claude/settings.json", readme)
        self.assertNotIn("into your own project's `.claude/`", readme)

    def test_contract_layouts_named_by_the_skill_are_contract_surface(self):
        """SKILL.md names JSON Schema and OpenAPI as valid Contract change
        artifacts, but `openapi` was anchored to the *basename* — so
        `openapi/payments.yaml`, the layout README's own CI recipe uses,
        classified as nothing. A contract lives in a directory as often as in a
        filename."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("css_c", SCRIPT)
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        for path in ("openapi/payments.yaml", "schemas/payment.schema.json",
                     "events/PaymentCaptured.avsc", "payments.openapi.yaml",
                     "api-specs/capture.yaml", "contracts/pact.json"):
            self.assertEqual(css.classify(path), "contract", path)
        for path in ("src/Handler.cs", "docs/schemas-guide.md", "README.md"):
            self.assertIsNone(css.classify(path), path)

    def test_is_test_answers_as_classify_does_and_never_looks_for_adrs(self):
        """check-plan asks of every file in a repository whether it is a test,
        for a preservation pin it has not found yet. Through classify(), each
        file that was neither contract nor test looked for the ADR directories:
        a git process and a walk of the whole tree, once per file, and a real
        run took about 100 seconds. is_test() asks the same patterns the same
        question without that lookup."""
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("css_is_test", SCRIPT)
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        paths = ("tests/payments/CaptureTests.cs", "src/Handler.cs", "openapi/payments.yaml",
                 "docs/adr/0016-x.md", "README.md", "test/unit/test_capture.py")
        expected = {p: css.classify(p) == "test" for p in paths}
        self.assertTrue(any(expected.values()) and not all(expected.values()), expected)
        with mock.patch.object(css, "adr_dirs", side_effect=AssertionError("looked for ADRs")), \
                mock.patch.object(css, "_adr_patterns", side_effect=AssertionError("looked for ADRs")):
            for p in paths:
                self.assertEqual(expected[p], css.is_test(p), p)

    def test_the_configured_adr_directory_is_adr_surface(self):
        """`--adr-dir` honours `CTDD_ADR_DIR` / `.ctdd.json adrDir`; `classify()`
        hardcoded `adr/`. So the ADR that adr-rules.md rule 4 told you to write —
        into the directory this same script resolved — landed as `other`, and the
        run reported *no test/contract/ADR surface touched*: the verdict the
        trivial lane opens on. One script, two definitions; rule 2 says there is
        one."""
        import importlib.util, os
        spec = importlib.util.spec_from_file_location("css_adr2", SCRIPT)
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        self.assertEqual(css.classify("docs/adr/0016-x.md"), "adr")
        old = os.environ.get("CTDD_ADR_DIR")
        os.environ["CTDD_ADR_DIR"] = "docs/decisions"
        try:
            self.assertEqual(css.classify("docs/decisions/0016-x.md"), "adr",
                             "the resolved ADR directory must classify as ADR "
                             "surface, or the ADR you were told to write is not "
                             "spec surface")
        finally:
            if old is None:
                del os.environ["CTDD_ADR_DIR"]
            else:
                os.environ["CTDD_ADR_DIR"] = old

    def test_a_letter_prefixed_adr_filename_still_resolves(self):
        """`re.match(r"0*(\\d{1,4})", name)` is position-anchored to a digit, so
        every `ADR-NNNN-slug.md` resolved to nothing — a common convention — and a
        healthy repository got `BROKEN ADR markers ... no such ADR file exists`,
        which adr_dirs' own docstring calls worse than silence."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("css_adr", SCRIPT)
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        import tempfile, os
        root = tempfile.mkdtemp()
        d = os.path.join(root, "docs", "adr"); os.makedirs(d)
        for fn in ("ADR-0017-domain.md", "0018-other.md"):
            open(os.path.join(d, fn), "w", encoding="utf-8").write("# x")
        self.assertTrue(css.resolve_adr("0017", root=root),
                        "ADR-0017-domain.md did not resolve")
        self.assertTrue(css.resolve_adr("0018", root=root))

    def test_allow_empty_is_not_forwarded_to_git(self):
        """`--allow-empty` is ours, not git's; forwarding it produced
        `git failed: usage: git diff` and exit 2, so the flag was unreachable in
        the one mode where an empty diff is most likely — a clean tree."""
        src = Path(SCRIPT).read_text(encoding="utf-8")
        self.assertIn('a != "--allow-empty"', src)

    def test_marker_reads_are_capped_like_the_hook(self):
        """Uncapped, one large binary in a diff decoded entirely into a str. Two
        readers of the same marker convention must agree on how much of a file
        carries it."""
        src = Path(SCRIPT).read_text(encoding="utf-8")
        hook = (Path(SCRIPT).resolve().parents[1] / "hooks"
                / "spec-edit-guard.py").read_text(encoding="utf-8")
        self.assertIn("fh.read(200_000)", src)
        self.assertRegex(hook, r"read\(200")

    def test_the_phased_pause_keeps_the_table_as_well_as_the_phase_list(self):
        """Reported from real use: a `phased` pause printed the stat, the diff
        pointer and the phase list, and no `Flow | File | Intended change` table
        — so it said what had been proved and never what would be built. The row
        fired correctly this time; the sentence inside it read two ways. *Under
        `phased`, follow it with the phase list rather than a table* was meant as
        *the phase list is a list, not a table*, and parses just as well as *under
        phased, the phase list replaces the table*. The agent took the second.

        v0.42.0 settles which was meant: phases are a list `so the schedule is
        legible without decoding the first table`, which only reads if the table
        is still printed. Assert both halves — the table's three columns survive,
        and the phased clause says to keep it — plus a ban on the exact
        construction that misfired, since a positive assertion alone would pass
        on a reworded ambiguity."""
        ex = (self._skills() / "ctdd-change" / "references"
              / "execution.md").read_text(encoding="utf-8")
        rows = [l for l in ex.split(chr(10))
                if l.startswith("|") and "Intended change" in l]
        self.assertEqual(len(rows), 1, "the pause presentation row moved")
        row = rows[0]
        for column in ("`File`", "`Intended change`"):
            self.assertIn(column, row,
                          f"the intended-change table lost its {column} column")
        # v0.44.0 merged the two artifacts. The flow-ordered table and the phase
        # list carried the same filenames with the descriptions on only one of
        # them, so the reader cross-referenced to learn what a phase did — the
        # cost v0.42.0 said the list existed to remove. One table per phase puts
        # the description beside the file it belongs to. `Flow` went with it: on
        # a real change seven of ten rows shared one step, so the column ordered
        # almost nothing, and the coverage check it anchored now rests entirely
        # on the unserved-steps line, which is asserted below.
        self.assertIn("one such table per phase", row,
                      "the phased pause no longer splits the table by phase")
        self.assertIn("no separate file list", row,
                      "without this the phase list returns beside the table and the "
                      "filenames are duplicated with descriptions on one copy")
        self.assertIn("behavior-flow step no row serves", row,
                      "dropping `Flow` leaves this line as the only coverage check")
        self.assertNotIn("follow it with the phase list rather than a table", row,
                         "this is the construction that read as `the phase list "
                         "replaces the table`")
        # Three tries at this heading. `<what it does, one sentence>` produced
        # `Phase 4 — let the shipped client ask for it`, which names no work;
        # `<what changes, and what is true afterwards>` produced `the coding
        # reaches the API boundary`, a state rather than a task, and the pilot
        # could not read either. Both were invented here. The shipped Anthropic
        # skills converge without exception on a short label plus an imperative
        # body — `## Step 2 — Technology fingerprint` over `Identify, with file
        # evidence:` — so that is what this now requires, and the two rejected
        # forms are named so a fourth round argues with them rather than
        # rediscovering them.
        self.assertIn("label naming the work", row,
                      "the phase heading is not a label; the two sentence-shaped "
                      "forms tried before were both unreadable")
        self.assertIn("imperative sentence", row,
                      "a label alone says what the phase is called, not what it builds")
        self.assertIn("turns nothing green", row,
                      "the seam clause is what tells the approver a checkpoint will "
                      "have no passing test to show")
        self.assertIn("new files included", row,
                      "`existing production file` strands new files, and the table is "
                      "now the phase's whole contents rather than a list beside one")
        for rejected in ("what it does, one sentence", "what is true afterwards"):
            self.assertNotIn(rejected, row,
                             f"`{rejected}` was tried and produced headings the pilot "
                             "could not read")

    def test_every_breakpoint_rereads_execution_rather_than_trusting_context(self):
        """A natural experiment, from a real session that presented the phased pause
        as two prose bullets and the phase checkpoint in a looser format. The
        agent reported afterwards that it first read `execution.md` during Phase
        3 " after both breakpoints had already fired " because it had the skill
        loaded and saw no reason to reopen a reference.

        Five steps order that read. Four said `read references/execution.md.` and
        9.3 said `Read ... now even if read earlier`. In that one session, on that
        one file: the emphatic site was obeyed and the packet came out exactly to
        spec, while the two plain sites that fired were not, and the presentation
        they own was improvised. Same agent, same file, ~1,500 lines apart.

        The clause does two things a bare `read` does not: `now` fixes the timing,
        and `even if read earlier` answers the reasoning the agent actually gave.
        Only the presentation degraded, because the evidence lanes are enforced by
        scripts " which is why this survived releases.

        Assert all five carry it, so an edit cannot quietly return the plain form
        to the steps that most need it."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        # Only lines that *order* the read. The Output contract's `Review packet`
        # row names the file without asking for it, and the standalone-ADR route
        # reads it first thing, where `even if read earlier` means nothing.
        ordered = [l for l in body.split(chr(10))
                   if "ead `references/execution.md`" in l
                   and "Standalone ADR" not in l]
        self.assertGreaterEqual(len(ordered), 5,
                                f"expected every step that reads execution.md; found "
                                f"{len(ordered)}")
        for line in ordered:
            self.assertIn("now even if read earlier", line,
                          "a breakpoint orders the read without the clause that made "
                          f"9.3 the only one obeyed: {line.strip()[:80]!r}")

    def test_a_phase_states_what_it_consumes_and_produces(self):
        """Adapted from obra/superpowers `writing-plans`, which gives every task an
        `Interfaces: Consumes / Produces` block. Its plan is an executable script
        for a stranger and ours is a specification a human approves, so almost
        nothing there transfers " this does.

        A phase table says what each file does and never what the phase hands the
        next one, so a reader infers the chain from prose or assumes there is one.
        On the specimen that prompted this " a stored-gzip passthrough in four
        phases " three chain and the fourth, the client registration, consumes
        nothing from the others: it could run first, in parallel, or ship
        separately, and the numbered list said the opposite.

        It also makes the seam clause legible instead of asserted. Phases that
        produce an interface " a field on a type " have no behaviour to assert, so
        `turns nothing green` follows from what they produce rather than being a
        claim the reader takes on trust.

        Displaced to pay for it: `no architecture assumed`, which restated `in the
        repo's own structure` two clauses earlier."""
        ex = (self._skills() / "ctdd-change" / "references"
              / "execution.md").read_text(encoding="utf-8")
        rows = [l for l in ex.split(chr(10))
                if l.startswith("|") and "Intended change" in l]
        self.assertEqual(len(rows), 1, "the pause row moved")
        for field in ("`Consumes:`", "`Produces:`"):
            self.assertIn(field, rows[0],
                          f"a phase no longer states {field}, so the chain between "
                          "phases is left to be inferred")
        self.assertIn("for none", rows[0],
                      "a phase that consumes nothing must say so; blank reads as "
                      "forgotten, and an independent phase is the finding this "
                      "field exists to surface")

    def test_the_pause_shows_the_evidence_lane_not_only_a_stat(self):
        """The pause gave its two halves opposite altitudes. Work still to come got a
        per-file table with a descriptive sentence, per phase, plus Consumes and
        Produces. Work already written got one stat line and a diff in a file.

        Backwards, because the already-written half is the evidence lane: in a real
        phased run it was ten files, +330/-42, containing fourteen test retargets
        and one replaced assertion. This method calls changed test expectations
        changed requirements, so that is the most review-worthy content in the
        pause, and it was a number. The human had to challenge it, and the agent
        then produced exactly the right artifact retroactively: a File / what-it-
        adds table tracing each row to its plan item.

        Checked and not the cause: the plan named all of it. Its Changed existing
        assertions section carries the one assertion change with old and new forms
        and enumerates the fourteen retargets as verbatim-assertion renames. So
        this is a presentation gap, not a planning one, which is why the fix is
        here and not in plan-format."""
        ex = (self._skills() / "ctdd-change" / "references"
              / "execution.md").read_text(encoding="utf-8")
        rows = [l for l in ex.split(chr(10))
                if l.startswith("|") and "Intended change" in l]
        self.assertEqual(len(rows), 1, "the pause row moved")
        self.assertIn("evidence lane already written", rows[0],
                      "the work step 7 has already written is shown only as a "
                      "stat, while the work still to come gets a table per phase")
        self.assertIn("plan item it serves", rows[0],
                      "without traceability the table says what changed and not "
                      "which approved item authorised it, which is the question "
                      "the human actually asked")

    def test_a_checkpoint_and_the_hand_over_ask_what_was_built(self):
        """After a phase and at the hand-over the agent says how it built the
        change and which judgment calls it took, in the block that
        `check-plan.py --as-built` prints (finding #62). Of the stops of the
        pilot only the pause before implementing pointed the human at
        anything, because only its row asked for it.

        The format has one home, the script that prints it. A second copy in
        a skill or a reference is how the pause ended up with a table and a
        file list saying the same thing, so no skill file may carry the
        block's headings."""
        ex = (self._skills() / "ctdd-change" / "references"
              / "execution.md").read_text(encoding="utf-8")
        run = 'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-plan.py" <plan-path> --as-built`'
        check = [l for l in ex.split(chr(10))
                 if l.startswith("|") and "a phase's implementation is complete" in l]
        self.assertEqual(len(check), 1, "the phase-checkpoint row moved")
        self.assertIn(run, check[0], "a finished phase is not asked how it was built")
        self.assertLess(check[0].index("the released phases' files serve"), check[0].index(run),
                        "what was built comes after the evidence that it holds")
        self.assertLess(check[0].index(run), check[0].index("being continued to"),
                        "what was built comes before the phase the human is asked about")
        assembly = ex[ex.index("## Review packet assembly"):ex.index("## Review packet shape")]
        self.assertIn(run, assembly, "the hand-over is not asked how the change was built")
        self.assertLess(assembly.index("<name>.packet.md"), assembly.index(run),
                        "the packet is the evidence and is printed first; the calls are "
                        "the last thing the human reads before the diff")
        # Read from the script, so that what is forbidden in the skill is always
        # what the script prints, whatever the headings are called by then.
        import importlib.util as _util
        spec = _util.spec_from_file_location(
            "check_plan_as_built", self._skills().parent / "scripts" / "check-plan.py")
        script = _util.module_from_spec(spec)
        spec.loader.exec_module(script)
        surfaces = sorted(self._skills().rglob("*.md"))
        self.assertGreater(len(surfaces), 8, "the skill files were not found")
        for heading in (script.AS_BUILT_HOW, script.AS_BUILT_CALLS):
            self.assertGreater(len(heading), 10, "a heading this short would match prose")
            for f in surfaces:
                self.assertNotIn(heading, f.read_text(encoding="utf-8"),
                                 f"{f.parent.name}/{f.name} describes the block a second time")

    def test_the_phase_checkpoint_shows_what_continuing_means(self):
        """A checkpoint printed the finished phase's diff and evidence and then
        asked whether to continue, with the thing being continued *to* last seen
        at the pause, far up the scrollback. So the one decision the checkpoint
        exists to take was the one it gave no material for.

        It now reprints the next phase block, the same heading, imperative and
        table the pause printed, or says none remains. The unit is named once, in
        the pause row that specifies it, so the two surfaces cannot drift into two
        descriptions of one artifact, which is how the pause itself ended up with a
        table and a duplicate file list.

        Displaced to pay for it: `The last phase's checkpoint may fold into 9.4`.
        That permission existed for the moment the new clause now states outright,
        so it is superseded rather than dropped for being cheap. It is still a real
        removal, and reversible if the fold turns out to be missed."""
        ex = (self._skills() / "ctdd-change" / "references"
              / "execution.md").read_text(encoding="utf-8")
        pause = [l for l in ex.split(chr(10))
                 if l.startswith("|") and "Intended change" in l]
        check = [l for l in ex.split(chr(10))
                 if l.startswith("|") and "a phase's implementation is complete" in l]
        self.assertEqual(len(pause), 1, "the pause row moved")
        self.assertEqual(len(check), 1, "the phase-checkpoint row moved")
        self.assertIn("one phase block", pause[0],
                      "the unit the checkpoint reprints is not named where it is "
                      "specified, so the checkpoint would have to describe it again")
        # `the next phase block` was the first wording and it was misread. In a
        # real phased run the Phase-1 checkpoint printed a correctly formatted
        # block (table, columns, Consumes/Produces) of Phase 1, the phase that
        # had just finished, while asking to continue to Phase 2. That passes a
        # glance, and the review then spent three exchanges reconciling the diff
        # against the wrong table. The Phase-2 checkpoint printed no block at
        # all. So `next` had to stop being an ordering word and start naming its
        # referent, with the observed failure banned outright: checkpoint 1
        # proved the agent renders the block correctly once it knows which one.
        self.assertIn("being continued to", check[0],
                      "the checkpoint does not say which phase block to print, and "
                      "`next` was read as the phase just finished")
        self.assertIn("never the one just finished", check[0],
                      "the observed failure is not banned, and a correctly "
                      "formatted block of the wrong phase passes a glance")
        self.assertIn("none remains", check[0],
                      "at the last phase there is no next block, and silence there is "
                      "the ambiguity that cost three rounds on the pause")

    def test_the_pause_row_fires_for_every_value_that_stops_at_712(self):
        """Reported from real use: a `phased` plan stopped at 7.12 and improvised
        the presentation in prose — no `Flow | File | Intended change` table, so
        the pause never said what would be implemented. 7.12 stops for every value
        that is not `skip`, but the row carrying the whole presentation triggered
        on the literal `red pause: pause`, so a `phased` plan matched no row at
        all: the sibling row wants *a phase's implementation is complete*, and at
        the initial stop nothing is implemented. Worse, the one clause written for
        that lane — *Under `phased`, follow it with the phase list* — lives inside
        the row `phased` could not reach.

        The trigger is now the same predicate 7.12 routes on, stated as the same
        exclusion rather than an enumeration of the values that are not `skip`.
        An enumeration is what rotted: it has to be revisited whenever a value is
        added, and nothing would have caught the omission. Assert the coupling,
        not the wording — 7.12's predicate and the row's must name the same
        excluded value, and the phased clause must still be in the row that
        fires."""
        import re as _re
        skill = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        ex = (self._skills() / "ctdd-change" / "references"
              / "execution.md").read_text(encoding="utf-8")

        stop = [l for l in skill.split(chr(10)) if "12. Stop unless" in l]
        self.assertEqual(len(stop), 1, "7.12 moved")
        self.assertIn("`red pause: skip`", stop[0],
                      "7.12 no longer routes on the skip exclusion")

        rows = [l for l in ex.split(chr(10))
                if l.startswith("|") and "Intended change" in l]
        self.assertEqual(len(rows), 1, "the pause presentation row moved")
        trigger = rows[0].split("|")[1]
        self.assertIn("not `red pause: skip`", trigger,
                      "the pause row triggers on something other than 7.12's own "
                      "exclusion, so a value that stops at 7.12 can match no row")
        # An enumeration here is the defect, not a stylistic choice.
        for value in ("`red pause: pause`", "`red pause: phased`"):
            self.assertNotIn(value, trigger,
                             f"the trigger enumerates {value} instead of excluding "
                             "`skip`; a value added later would match no row")
        self.assertIn("Under `phased`", rows[0],
                      "the phase-list clause is no longer in the row that fires")

        # Disjointness. Both rows once matched at a phase checkpoint: the line is
        # still not `skip` and step 7's evidence is still verified, so the initial
        # presentation could reprint after every phase. Each row now names the
        # breakpoint it is reached from, which is also how the agent arrives —
        # 7.12 and 8.7 each say `read references/execution.md`. Verified against
        # the skill so a renumbering cannot leave either citation pointing at a
        # step that no longer routes here.
        checkpoint = [l for l in ex.split(chr(10))
                      if l.startswith("|") and "a phase's implementation is complete" in l]
        self.assertEqual(len(checkpoint), 1, "the phase-checkpoint row moved")
        cited = []
        for label, row in (("pause", rows[0]), ("checkpoint", checkpoint[0])):
            found = _re.match(r"\|\s*(\d+)\.(\d+)\b", row)
            self.assertIsNotNone(
                found, f"the {label} row names no breakpoint, so it cannot be told "
                       f"apart from the other: {row.split('|')[1].strip()[:70]!r}")
            cited.append(found.group(0).lstrip("| ").strip())
            step, item = found.group(1), found.group(2)
            line = [l for l in skill.split(chr(10))
                    if _re.match(r"^\s+" + item + r"\. ", l)
                    and self._owning_step(skill, l) == step]
            self.assertEqual(len(line), 1,
                             f"the {label} row cites {step}.{item}, which does not exist")
            self.assertIn("references/execution.md", line[0],
                          f"the {label} row is reached from {step}.{item}, but that "
                          f"step does not read this file: {line[0].strip()[:70]!r}")
        self.assertEqual(len(set(cited)), 2,
                         f"both pause rows claim the same breakpoint {cited[0]!r}, "
                         "so a checkpoint still matches the initial presentation")

    @staticmethod
    def _owning_step(skill, target):
        """The top-level step number the given sub-item line sits under."""
        import re as _re
        cur = None
        for line in skill.split(chr(10)):
            top = _re.match(r"^(\d+)\. \*\*", line)
            if top:
                cur = top.group(1)
            elif line == target:
                return cur
        return None

    def test_supersession_stays_flat_and_its_step_citation_cannot_rot(self):
        """Rule 16 is the whole supersession protocol and nothing held any of it.
        Asked from real use whether a superseding ADR should be `0011-2` — the
        rule says the opposite in as many words, *numbers stay flat and
        chronological, never sub-numbered*, and it had been prose-only since the
        clause was written. Three surfaces have to agree or the rule decides
        nothing:

        The Output contract's ADR path is the mechanism that makes flat numbering
        real; a path template admitting a sub-number would contradict the rule
        while both read fine alone. The template's `Status` enum is where an
        `Amended` value would appear, which rule 16 forbids outright — *there is
        no amended status*. And rule 16 cites the step that flips the old ADR's
        status, which is the citation most likely to rot: steps renumber, and a
        stale pointer still reads like an instruction. Parse the number the rule
        actually cites rather than hardcoding it, so the assertion follows an
        edited citation to whatever it now points at, and fails when that is no
        longer the step writing ADR artifacts. That is the same defect class as
        the `9.1 moved` locator repaired in this release."""
        import re as _re
        base = self._skills() / "ctdd-change"
        rules = (base / "references" / "adr-rules.md").read_text(encoding="utf-8")
        skill = (base / "SKILL.md").read_text(encoding="utf-8")
        tmpl = (base / "references" / "adr-template.md").read_text(encoding="utf-8")

        rule16 = [l for l in rules.split(chr(10)) if l.startswith("16.")]
        self.assertEqual(len(rule16), 1, "adr-rules rule 16 moved or was renumbered")
        rule16 = rule16[0]

        # Flat numbering, and the path template that has to agree with it.
        self.assertIn("never sub-numbered", rule16,
                      "rule 16 no longer forbids sub-numbered supersession")
        adr_row = [l for l in skill.split(chr(10)) if l.startswith("| ADR |")]
        self.assertEqual(len(adr_row), 1, "the Output contract lost its ADR row")
        self.assertIn("NNNN-<kebab-slug>.md", adr_row[0],
                      "the declared ADR path no longer pins one flat number")

        # Lineage lives in the title, which is why a sub-number is not needed.
        self.assertIn("(supersedes NNNN)", rule16,
                      "the superseding ADR no longer carries its lineage in the title")

        # `There is no amended status` — the template is where one would appear.
        status = [l for l in tmpl.split(chr(10)) if l.startswith("- **Status:**")]
        self.assertEqual(len(status), 1, "the ADR template lost its Status field")
        self.assertIn("Superseded by NNNN", status[0],
                      "the template offers no superseded status for rule 16 to set")
        self.assertNotIn("mended", status[0],
                         "rule 16 says there is no amended status; the template "
                         "offers one, so the two surfaces disagree")

        # The citation that rots. Follow what the rule says, not what it said.
        cited = _re.search(r"at step (\d+)\.(\d+)", rule16)
        self.assertIsNotNone(cited, "rule 16 no longer cites the step that flips "
                                    "the superseded status")
        step, item = cited.group(1), cited.group(2)
        # Structural, not textual. The first version asserted `"ADR" in line` and
        # a probe walked straight through it: 2.1 says *read every ADR named by a
        # marker*, so a citation moved to a pure read step still passed. A step
        # header's `Emit:` list is what actually says an ADR is produced there,
        # and it does not depend on any sub-item's wording.
        header, items, cur = None, set(), None
        for line in skill.split(chr(10)):
            top = _re.match(r"^(\d+)\. \*\*", line)
            if top:
                cur = top.group(1)
                if cur == step:
                    header = line
                continue
            sub = _re.match(r"^\s+(\d+)\. ", line)
            if sub and cur == step:
                items.add(sub.group(1))
        self.assertIsNotNone(header, f"rule 16 cites step {step}, which does not exist")
        self.assertIn(item, items,
                      f"rule 16 cites step {step}.{item}, which does not exist")
        self.assertRegex(header, r"Emit:[^.]*\bADR\b",
                         f"rule 16 flips the superseded status at step {step}.{item}, "
                         f"but step {step} emits no ADR: {header.strip()[:90]!r}")

    def test_every_question_moment_is_bound_to_the_prompt_form(self):
        """Reported from real use, and a different defect from the sibling test
        below: at step 2 the agent surfaced two design questions as prose with no
        options to pick from. It was right to. Step 2's header says `Continue:
        always` — it is specified never to stop — and its only output is the
        reading on stdout, so nothing bound its questions to a form. Step 1.1
        could not catch them either: it is scoped to *the business requirement*
        and runs before the code is read, while the ambiguity that matters is
        discovered by reading it. 0.3's `Stop and ask which base to use` was
        unbound for the same reason.

        Fixing step 2 alone would have left 0.3 and every future moment open, so
        the binding is one order-free guardrail instead of a fourth per-site
        repetition — which also paid for itself by retiring the three that
        existed. It only reaches unbound moments while it stays in the
        condition-triggered section: moved into a step it becomes ordered, and
        step 2 stops being covered. That is what the section assertion holds."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        rails = body.split("## Unordered guardrails", 1)
        self.assertEqual(len(rails), 2, "the unordered guardrails section is gone")
        rails = rails[1].split(chr(10) + "## ", 1)[0]
        self.assertIn("Ask every question as a Decision prompt", rails,
                      "the binding rule is not in the order-free section, so a "
                      "question moment outside a step is unbound again")
        # The moments it exists to cover. If one is renamed away the rule may
        # still read fine while covering nothing, which is how this shipped.
        for site in ("is the base decision: stop and ask",
                     "Offer the reading for correction",
                     "Stop for explicit approval",
                     "Stop for the required sealed hold-out result"):
            self.assertIn(site, body, f"the question moment {site!r} is gone; "
                                      "confirm the binding rule still covers it")

    def test_the_decision_prompt_has_no_unconditional_stdout_fallback(self):
        """Reported from real use: the approval gate stopped offering options and
        had to be answered by typing. Two defects stacked. The destination column
        read `interactive question when offered, else stdout` since v0.24.0 — and
        *when offered* is not a condition the agent can check, so the fallback was
        always reachable and always defensible. v0.37.0 then added `Recommend
        nothing at the step 6 approval gate` to a shape whose three clauses include
        *one recommended with a one-line reason*, making the stated shape
        unsatisfiable at exactly the gate. An unsatisfiable shape plus a sanctioned
        exit resolves to prose on stdout.

        The fix closes the exit rather than rewording the shape: with the
        interactive form unconditional, the only way left to resolve the conflict
        is to emit the options and omit the recommendation, which is the wanted
        behavior. `none exists` is checkable where `offered` was not. Keep the two
        assertions apart: the sibling test owns the recommendation exclusion, this
        one owns the form, and 7.12's two pause rows delegate to the same row."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        row = [l for l in body.split(chr(10)) if l.startswith("| Decision prompt |")]
        self.assertEqual(len(row), 1, "the Decision prompt row moved")
        dest = row[0].split("|")[2].strip()
        self.assertTrue(dest.startswith("interactive question"),
                        f"the interactive form is no longer the destination: {dest!r}")
        self.assertNotIn("when offered", dest,
                         "`when offered` is not a condition the agent can check, so "
                         "the stdout fallback becomes unconditional")
        self.assertNotIn("else `stdout`", dest,
                         "`else stdout` offers stdout as a peer alternative rather "
                         "than a fallback conditional on a checkable absence")
        self.assertIn("if none exists", dest,
                      "stdout must stay conditional on a checkable absence")

    def test_the_approval_gate_asks_for_no_recommendation(self):
        """The Decision prompt row requires *one recommended with a one-line
        reason*, and 6.3 makes the approval gate a Decision prompt — with no
        conditional exempting it. So the agent printed `Recommended: approve`
        while the same skill says *do not approve your own plan* and 6.4 excludes
        its own restatement. The exclusion list is the point: the agent's voice
        does not count here."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        row = [l for l in body.split("\n") if l.startswith("| Decision prompt |")]
        self.assertEqual(len(row), 1, "the Decision prompt row moved")
        self.assertIn("Recommend nothing at the step 6 approval gate", row[0])

    def test_the_plan_directory_is_resolved_not_assumed(self):
        """`check-plan.py` honours `planDir` and *rejects* any pointer outside it,
        while the skill hardcoded `docs/plans/` in six places — so a repository
        setting `"planDir": "docs/ctdd-plans"` got an exit-1 CI failure on a
        correct plan. `adrDir` was already resolved via `--adr-dir`; the asymmetry
        was the bug, and configurable-and-unusable is the worst of both."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("--plan-dir", body)
        self.assertNotIn("docs/plans/", body,
                         "a hardcoded plan directory contradicts the checker that "
                         "rejects pointers outside the configured one")

    def test_step_ten_runs_before_the_diff_is_handed_over(self):
        """9.4 ends *name the final diff and wait*; step 10's Enter was *step 9
        printed the packet*, printed at 9.3. Either the colocated note was never
        written — which is what worked-change.md models, since it ends at step 9 —
        or it edited a source or contract file **after** the diff was named final,
        outside the packet's Spec surface inventory and after every verification
        result the packet claims."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        step10 = [l for l in body.split("\n") if l.startswith("10. **")]
        self.assertEqual(len(step10), 1, "step 10 moved")
        self.assertIn("before 9.4 hands over the diff", step10[0],
                      "step 10 has no reachable execution point: its Enter is "
                      "satisfied at 9.3 while 9.4 says wait")

    def test_the_business_requirement_reaches_the_gate(self):
        """It was dropped from the gate-visible set in v0.27.0 and added to
        SMALL_SECTIONS two commits later — mandatory at every tier, invisible at
        the gate. Step 9.2 back-translates *beside the business requirement*, so
        the one comparison the method runs on every change was anchored to a
        statement the approver never saw."""
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        sec = fmt.split("## Gate-visible sections", 1)[1].split("##", 1)[0]
        # v0.43.0: reaching the gate now has two forms. `Assumptions` moved from
        # named-in-one-line to printed-in-full, which is strictly more visible —
        # so assert the property (the approver sees it) rather than the mechanism.
        named = [l for l in sec.split(chr(10)) if "The summary names" in l]
        in_full = [l for l in sec.split(chr(10)) if "go to `stdout` in full" in l]
        self.assertEqual(len(named), 1, "the gate-visible sentence moved")
        self.assertEqual(len(in_full), 1, "the printed-in-full sentence moved")
        for name in ("Business requirement", "Assumptions", "Residual risk"):
            self.assertTrue(
                f"`{name}`" in named[0] or f"`{name}`" in in_full[0],
                f"{name} neither prints at the gate nor is named there")

    def test_the_new_behaviour_handoff_is_not_a_deadlock(self):
        """`ctdd-change` 7.9 invokes `ctdd-tests` to write the new-behavior tests;
        `ctdd-tests` routes *changed expected behavior* to `ctdd-change`. A
        new-behavior test IS changed intent, so it bounced — and `ctdd-change`
        forbids writing a test file itself. Neither skill could produce the file
        and step 8's Enter was unsatisfiable. The pin lane was safe only because
        `preservation-pin` is named explicitly in the keep list.

        The carve-outs existed but sat *after* the routing gate, so they were
        never reached; the invocation has to be named in the routing rule."""
        tests = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        route = [l for l in tests.split("\n")
                 if l.startswith("- Route changed expected behavior")]
        self.assertEqual(len(route), 1, "the routing rule moved")
        keep = tests.split(route[0])[0]
        # Not the step numbers: those live in another file and no checker
        # resolves a cross-skill reference, so they go stale silently. What must
        # hold is that the invocation is named before the route that would
        # otherwise send a new-behavior test away.
        self.assertIn("invokes you under an approved plan", keep,
                      "the ctdd-change invocation must be named before the route "
                      "that would otherwise send a new-behavior test away")

    def test_the_holdout_prompt_offers_only_resolvable_options(self):
        """9.1 asked write / decline / defer while the resolutions are `passed`,
        `failed`, `declined by human` and `NOT RUN`. A deferral landed on
        `NOT RUN — deferred`, which **skips** plan-format rule 8's fallback —
        only `declined by human` triggers it, so choosing defer silently dropped
        the one mitigation a decline still carries. `plan-format` rule 6 already
        mandated write and decline only; 9.1 was the outlier."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        # Located by `sealed hold-out result` alone since v0.43.0: the per-site
        # `as a Decision prompt` retired into one order-free guardrail, and
        # this locator was silently carrying it as a second condition.
        line = [l for l in body.split(chr(10)) if "sealed hold-out result" in l]
        self.assertEqual(len(line), 1, "9.1 moved")
        self.assertIn("write / decline", line[0])
        self.assertNotIn("defer", line[0])

    def test_a_commissioned_review_declares_itself(self):
        """*never dispatch it yourself unless asked* licensed exactly what the same
        sentence calls non-independent — and it conceded a subagent does not fix
        it. The exception stays, because requiring a fresh session on every change
        is real friction; what it may not do is leave the independence claim
        silently false."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("record it in the packet's `Review:` field", body)
        ex = (self._skills() / "ctdd-change" / "references"
              / "execution.md").read_text(encoding="utf-8")
        self.assertIn("commissioned by the author — independence not established", ex)

    def test_the_verification_lane_has_an_artifact(self):
        """Red state and pins each have a log path and a checker; `Verification` —
        the four commands 8.3 mandates — had neither, so the packet carried free
        text and `NOT RUN — <reason>` was accepted for every row with nothing to
        check it against."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(".verify.log", body)
        self.assertIn("saving each to the verification path", body)

    def test_step_nine_stops_only_where_it_can(self):
        """Step 9 declared `Stop: 9.1` unconditionally, and 9.1 stops for a
        hold-out result. The trivial lane has no plan, so no categorical
        `hold-out:` field, no `Hold-out` block and no named runner — the stop had
        no inputs and no way to clear."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        head = [l for l in body.split("\n") if l.startswith("9. **")]
        self.assertEqual(len(head), 1, "step 9 moved")
        self.assertIn("Stop: 9.1 when a plan exists", head[0])

    def test_the_two_surfaces_agree_on_what_the_summary_names(self):
        """SKILL.md's gate presentation prints the `Hold-out` in full and then the
        summary; plan-format said the summary names *every* decision, which would
        include the one just printed. The Hold-out is the single exemption and
        both surfaces have to say so, or the agent has to guess which is right."""
        import re as _re
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        sec = fmt.split("## Gate-visible sections", 1)[1].split("##", 1)[0]
        line = [l for l in sec.split(chr(10)) if "The summary names" in l]
        self.assertEqual(len(line), 1, "the gate-visible sentence moved")
        # v0.43.0 grew the printed-in-full set from one to five, so naming the
        # single exemption no longer states the rule. Assert the property the
        # exemption existed for: the summary never re-names what already printed.
        printed = [l for l in sec.split(chr(10)) if "go to `stdout` in full" in l]
        self.assertEqual(len(printed), 1, "the printed-in-full sentence moved")
        in_full = set(_re.findall(r"`([^`]+)`", printed[0].split("go to")[0]))
        named = set(_re.findall(r"`([^`]+)`", line[0]))
        self.assertTrue(in_full, "nothing is printed in full at the gate")
        self.assertEqual(in_full & named, set(),
                         f"the summary re-names what the gate already printed in "
                         f"full: {sorted(in_full & named)}")

    def test_the_canonical_summary_names_every_refusable_decision(self):
        """The format requires the summary to name each decision the human may
        refuse, one line each; the canonical summary named **none** of them. So an
        agent copying it approved a plan whose `Residual risk` says the expiry
        path is covered only by the sealed hold-out — without ever being told.

        From 0.64.0 the example's top opens with a title, the requirement and
        the intended behavior, so the decisions are read where they now stand:
        after the intended behavior and above the `Risk:` line, and only there,
        or a word of the requirement or the behavior could meet a token."""
        import re as _re
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        ex = _re.search(r"## Complete example.*?```markdown\n(.*?)```", fmt,
                        _re.S).group(1)
        top = ex.split("\nRisk: ", 1)[0]
        summary = top[top.index("\n\n", top.index("\nIntended behavior:") + 1):].lower()
        for token in ("blocking", "assum", "gap", "not reached", "nfr", "residual",
                      "adr"):
            self.assertIn(token, summary,
                          f"the canonical summary names no {token!r} decision")

    def test_the_worked_example_runs_the_prescribed_invocation(self):
        """It ran `check-spec-surface.py < surface.txt` while 8.4 prescribes
        `--git <diff-base>`, and `surface.txt` is created nowhere in the workflow —
        so the shape agents copy was a command the procedure never issues."""
        wc = (self._skills() / "ctdd-change" / "references"
              / "worked-change.md").read_text(encoding="utf-8")
        self.assertNotIn("< surface.txt", wc)
        self.assertIn("check-spec-surface.py\" --git", wc)

    def test_the_holdout_asks_for_something_the_contract_exposes(self):
        """The request asked the human to assert *the remaining authorized amount*,
        a value the plan's own `Intended behavior` never exposes — the response
        carries a status and a payment state. An assertion on a value the API does
        not return cannot be written, so the one mechanism against circular
        encoding was unwritable as specified."""
        import re as _re
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        ex = _re.search(r"## Complete example.*?```markdown\n(.*?)```", fmt,
                        _re.S).group(1)
        req = [l for l in ex.split("\n") if l.startswith("- request:")]
        self.assertEqual(len(req), 1, "the hold-out request moved")
        self.assertNotIn("remaining authorized amount", req[0])

    def test_the_example_verification_runs_what_step_8_requires(self):
        """8.3 requires four commands — contract validator, focused tests, broader
        suite, build — and the canonical `Verification` listed three, omitting the
        broader suite: the one that catches a regression outside the focused
        filter. The example is the operative instruction, so it taught three."""
        import re as _re
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        ex = _re.search(r"## Complete example.*?```markdown\n(.*?)```", fmt,
                        _re.S).group(1)
        block = ex.split("Verification", 1)[1].split("\nHold-out", 1)[0]
        self.assertGreaterEqual(len([l for l in block.split("\n")
                                     if l.strip().startswith("- `")]), 4,
                                "the example runs fewer commands than 8.3 requires")
        self.assertIn("broader suite", block)

    def test_the_example_does_not_contradict_itself_on_consumer_contracts(self):
        """`Known gaps` said *no consumer contract exists for the checkout caller*
        while `Contract changes` named `consumer pin: pacts/checkout-web-…`. Both
        cannot be true, and the example is what agents copy."""
        import re as _re
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        ex = _re.search(r"## Complete example.*?```markdown\n(.*?)```", fmt,
                        _re.S).group(1)
        gaps = ex.split("Known gaps", 1)[1].split("\n\n", 1)[0].lower()
        if "consumer pin: `pacts/checkout-web" in ex.lower():
            self.assertNotIn("no consumer contract exists for the checkout", gaps)

    def test_the_covers_line_asks_for_plain_words_and_names_no_reader(self):
        """The skeleton asked for plain words "for a reviewer who knows the
        domain". The owner, 2026-12-09: that is usually true of the reviewer,
        and it is no ground for an agent to leave out what such a reader would
        know. So the line says what to write and names no reader. It is
        asserted whole: a fragment can stay true while the line around it
        grows the assumption back."""
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        skeleton = fmt.split("## Complete example", 1)[0]
        self.assertEqual(
            ["  - covers: <the situation, then what happens, in plain words>."],
            [l for l in skeleton.split("\n") if l.strip().startswith("- covers:")])

    def test_the_intended_behavior_line_asks_for_plain_words_and_names_no_code(self):
        """The owner, 2026-12-09, at a real gate whose intended behavior was one
        line of 2,865 characters naming types, configuration paths and an
        exception: it should read as business behavior, not as code changes.
        Agents wrote it that way because the example did. The skeleton line
        says what to write and what to leave out, and is asserted whole: a
        fragment can stay true while the line around it changes meaning."""
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        skeleton = fmt.split("## Complete example", 1)[0]
        self.assertEqual(
            ["Intended behavior: <each thing the service will do differently, in plain "
             "words, then what stays as it is. Name no type, method or file.>"],
            [l for l in skeleton.split("\n") if l.startswith("Intended behavior")])

    def test_the_example_top_reads_title_requirement_behavior_then_decisions(self):
        """The order the owner asked for at a real gate: a title, then what the
        change is for and what it does, then what the human may refuse and
        what they must do, then the `Risk:` line. The example is what agents
        copy, so its top is held to that order, and its intended behavior to
        a list in plain words, with no code span."""
        import re as _re
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        ex = _re.search(r"## Complete example.*?```markdown\n(.*?)```", fmt,
                        _re.S).group(1)
        top = ex.split("\nRisk: ", 1)[0]
        self.assertRegex(top.split("\n", 1)[0], r"^# \S", "the example has no title")
        at = [top.find(m) for m in ("\nBusiness requirement: ", "\nIntended behavior:\n",
                                    "\nYou can refuse:\n1. ", "\nYou act:\n1. ")]
        self.assertNotIn(-1, at, "the example's top lost a part")
        self.assertEqual(sorted(at), at, "the example's top is out of the asked order")
        start = top.index("\nIntended behavior:\n")
        behavior = top[start:top.index("\n\n", start + 1)]
        self.assertGreaterEqual(behavior.count("\n- "), 2,
                                "the example's intended behavior is no longer a list")
        self.assertNotIn("`", behavior, "the example's intended behavior names code again")

    def test_an_adr_reaches_the_status_its_freeze_needs(self):
        """`Accepted` appeared only in a rule and the template's enum, and the rule
        said *once the change has shipped* — which is after the workflow ends, so
        no step promoted anything. Every ADR stayed `Proposed` for life and rule
        15's append-only freeze never fired. The gate is the acceptance."""
        rules = (self._skills() / "ctdd-change" / "references"
                 / "adr-rules.md").read_text(encoding="utf-8")
        self.assertIn("Set `Status` to `Accepted` when writing it at 7.3", rules)
        self.assertNotIn("once the change carrying it has shipped", rules)

    def test_no_file_in_the_repository_is_duplicated(self):
        """A botched restore during mutation testing left a second copy of the
        whole `skills/` tree — and a second `check-spec-surface.py` — nested one
        level down. It shipped in two packages and was committed before a grep for
        something else caught it. Two files with the same name and different
        contents mean a reader or a tool can load the wrong one."""
        import hashlib, collections
        root = self._skills().parent
        seen = collections.defaultdict(list)
        for f in root.rglob("*"):
            if not f.is_file():
                continue
            parts = f.relative_to(root).parts
            if any(p in {".git", "__pycache__", ".pytest_cache"} for p in parts):
                continue
            if f.suffix in {".md", ".py", ".json"}:
                seen[f.name].append(f.relative_to(root))
        # Exempt only names that legitimately repeat once per skill, and only at
        # the depth a skill lives at. A copied tree repeats them at a deeper
        # path, which is exactly what must fail — the first version of this guard
        # exempted them unconditionally and passed a planted duplicate.
        per_skill = {"SKILL.md", "rationale.md"}
        dupes = {}
        for n, ps in seen.items():
            if len(ps) < 2:
                continue
            # `SKILL.md` is skills/<skill>/SKILL.md (3 parts);
            # `rationale.md` is skills/<skill>/references/rationale.md (4).
            depth = {"SKILL.md": 3, "rationale.md": 4}.get(n, 0)
            if n in per_skill and all(len(x.parts) <= depth for x in ps):
                continue
            if n == "__init__.py":
                continue
            dupes[n] = ps
        self.assertFalse(
            dupes, f"the same filename appears in more than one place: "
                   f"{ {n: [str(x) for x in ps] for n, ps in dupes.items()} }")

    def test_the_worked_example_does_not_self_dispatch_the_review(self):
        """9.4 says *never dispatch it yourself unless asked*, and the transcript —
        the file that exists because agents copy it — read *`ctdd-review` is then
        invoked on the final diff*, modelling the self-dispatch as routine."""
        wc = (self._skills() / "ctdd-change" / "references"
              / "worked-change.md").read_text(encoding="utf-8")
        self.assertNotIn("`ctdd-review` is then invoked", wc)
        self.assertIn("the human's to invoke", wc)

    def test_the_approval_record_has_a_destination(self):
        """8.6 runs `check-plan.py <plan> --approval <approval-path>` and the
        Output contract gave the record one destination: `stdout`. There is no
        path, so the command it mandates cannot succeed — 8.6 dead-ended where it
        had previously only under-checked."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        row = [l for l in body.split("\n") if l.startswith("| Approval record |")]
        self.assertEqual(len(row), 1, "the Approval record row moved")
        self.assertIn(".approval.log", row[0],
                      "`--approval` needs a file; stdout cannot be passed to it")

    def test_the_interpreter_fallback_governs_the_reference_files(self):
        """Nineteen literal `python3` invocations, nine of them in reference files
        the one-line fallback never reached — and `python3` on PATH is a Store stub
        on many Windows installs that exits without running. `${CLAUDE_PLUGIN_ROOT}`
        has the same shape: substituted in SKILL.md, literal text everywhere else,
        and never expanded by PowerShell."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("In every command here and in every reference file", body)
        self.assertIn("py -3", body)
        self.assertIn("expand `${CLAUDE_PLUGIN_ROOT}`", body)

    def test_every_checker_flag_is_invoked_by_some_step(self):
        """`--plan`, `--diff`, `--approval`, `--post-approval` and `--plan-dir`
        were each built to close a specific hole and then invoked by no step — so
        the deficit direction of 8.5, the trivial lane's cross-check and the
        approval staleness check were all unreachable in practice. A flag nothing
        runs is a checker the workflow does not have."""
        surfaces = "\n".join(
            f.read_text(encoding="utf-8")
            for f in list(self._skills().glob("*/SKILL.md"))
            + list((self._skills() / "ctdd-change" / "references").glob("*.md")))
        # `--stat` is not here: it prints for a person and checks nothing, and
        # since 0.61.2 no step may print it (test_no_stop_prints_a_diff_stat_or_a_diff).
        # `--cases` is not here either: it prints for a person and checks
        # nothing, the gate's last line names it when cases were counted, and
        # no step runs it unasked.
        for flag in ("--plan ", "--diff ", "--approval ", "--post-approval",
                     "--plan-dir", "--tests-from", "--expect-pass", "--git ",
                     "--patch ", "--as-built"):
            self.assertIn(flag, surfaces,
                          f"{flag.strip()} is implemented but no step invokes it")

    def test_not_run_is_not_a_unilateral_escape(self):
        """Removing `defer` from 9.1's options left the identical escape under
        another name: `NOT RUN — <reason>` was a resolution the agent picked
        alone, and the canonical example establishes unavailability *by
        construction* (`storage: separate repository, unavailable in-session`).
        So a money-path change could ship reading `Hold-out: NOT RUN — sealed
        suite runs in CI post-merge`, exit 0, with **no `declined by human`** —
        the only value that fires plan-format rule 8's fallback."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        line = [l for l in body.split("\n") if "sealed hold-out result" in l]
        self.assertEqual(len(line), 1, "9.1 moved")
        self.assertIn("`NOT RUN` needs the same prompt a decline does", line[0])
        self.assertNotIn("an unavailable runner is `NOT RUN`", line[0])

    def test_an_amendment_cannot_be_reapproved_by_the_old_message(self):
        """8.6 re-ran `check-plan.py` without `--approval`, so the revision digest
        — added precisely so a pre-amendment record could be told from a current
        one — was never checked. An amendment changing a test expectation touches
        no section the summary must name, so nothing else surfaced it either."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        line = [l for l in body.split("\n") if "reopen the gate when the approved" in l]
        self.assertEqual(len(line), 1, "8.6 moved")
        self.assertIn("--approval", line[0])
        self.assertIn("only after that reports the new revision approved", line[0])

    def test_the_colocated_note_writes_to_an_approved_path(self):
        """The Output contract fixed the path to one *listed in the plan* while the
        reference said no plan section names one — and the remedy, *report the
        write in the packet*, ran after 9.3 had already printed it. So a
        post-approval edit to a source or contract file landed after every check
        that would have surfaced it."""
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        self.assertIn("Colocated notes (conditional", fmt)
        ref = (self._skills() / "ctdd-change" / "references"
               / "colocated-notes.md").read_text(encoding="utf-8")
        self.assertIn("a path the plan's `Colocated notes` section names", ref)
        self.assertNotIn("the path is not pre-approved", ref)

    def test_every_declared_stop_has_a_break_point_row(self):
        """The step 7 header declares `Stop: 7.2, 7.7, 7.11`, and only 7.7 and
        7.11 had rows — so the one Stop that fires on a contaminated tree had no
        action anywhere, and 7.2 has no self-clearing condition to resume from."""
        ex = (self._skills() / "ctdd-change" / "references"
              / "execution.md").read_text(encoding="utf-8")
        self.assertIn("changed outside the approved plan (7.2)", ex)
        self.assertIn("does not self-clear", ex)

    def test_a_summary_only_run_has_one_diagnosis(self):
        """The same log drew opposite verdicts in the two lanes. `not found in the
        log` is neither a pass nor a failure, and nothing said so."""
        ex = (self._skills() / "ctdd-change" / "references"
              / "execution.md").read_text(encoding="utf-8")
        self.assertIn("no per-test lines", ex)
        self.assertIn("neither a pass nor a failure", ex)

    def test_the_trivial_lane_diff_is_not_the_agents_own(self):
        """3.2 required only *a diff that already exists* and never said who wrote
        it — so an agent that explored and patched in an earlier turn could
        classify its own edit as pre-existing and skip the human gate on it."""
        body = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("that you did not write in this session", body)

    def test_a_lane_skip_does_not_swallow_the_other_lanes_skip(self):
        """7.4 read *Skip 7.5–7.8* while 7.8 is itself the skip rule for the other
        lane — so skipping the pin lane swallowed the new-behaviour lane's skip.
        The step-7 renumbering corrected two of three copies and left this one;
        it was masked only by the NO EVIDENCE LANE guard guaranteeing one lane
        names a test, and that mask was defeated by the `- none` bullet bug."""
        import re as _re
        body = _re.sub(r"^---\n.*?\n---\n", "",
                       (self._skills() / "ctdd-change" / "SKILL.md")
                       .read_text(encoding="utf-8"), flags=_re.S)
        skips = _re.findall(r"Skip (\d+)\.(\d+)[–-](\d+)\.(\d+)", body)
        self.assertTrue(skips, "no skip ranges found")
        # collect the substep number of every skip rule
        skip_lines = {int(m.group(1))
                      for m in _re.finditer(r"^\s+(\d+)\.\s+Skip ", body, _re.M)}
        for a_t, a_n, b_t, b_n in skips:
            self.assertEqual(a_t, b_t, "a skip range must stay inside its step")
            spanned = set(range(int(a_n), int(b_n) + 1))
            self.assertFalse(
                spanned & skip_lines,
                f"Skip {a_t}.{a_n}-{b_t}.{b_n} swallows another lane's skip rule "
                f"at {sorted(spanned & skip_lines)}")

    def test_the_worked_approval_record_carries_the_plan_revision(self):
        """The Approval record must carry `<path>@<revision>` — `--approval`
        reports APPROVAL STALE without it, and 8.6 edits the plan in place at the
        same path, so a pre-amendment record is otherwise textually identical to
        a current one. The transcript showed the path alone, so an agent copying
        the shape produced a record the checker cannot verify."""
        import re as _re
        wc = (self._skills() / "ctdd-change" / "references"
              / "worked-change.md").read_text(encoding="utf-8")
        rec = [l for l in wc.split("\n") if l.startswith("Approved by:")]
        self.assertEqual(len(rec), 1, "the Approval record moved")
        self.assertRegex(rec[0], r"@[0-9a-f]{12}\b",
                         "the record names no plan revision")

    def test_field_rule_eleven_describes_a_transition_that_converges(self):
        """It said *remove the question it answered* — and the section is required,
        so the very re-run it mandates then reports MISSING. Step 5.4's *re-run
        until it exits 0* could not converge, and the worked example taught the
        same loop."""
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        rule = [l for l in fmt.split("\n") if l.startswith("11. ")]
        self.assertEqual(len(rule), 1, "field rule 11 moved")
        self.assertIn("none — answered before approval", rule[0])
        self.assertNotIn("remove the question it answered", rule[0])

    def test_the_tier_prose_states_the_rule_the_linter_enforces(self):
        """`plan-format` described `small` by contract, risk, hold-out and
        new-behaviour alone, never stating the both-lanes rule the linter
        enforces — so step 5.4's *re-run until it exits 0* converged on removing
        sections rather than naming a test."""
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        tiers = fmt.split("## Plan tiers", 1)[1].split("##", 1)[0]
        self.assertIn("at least one named test in the other lane", tiers)
        self.assertIn("no named test in either lane", tiers)

    def test_every_step_cross_reference_resolves(self):
        """Nothing resolved an `N.M` reference — every structural guard here is
        literal-substring, and the two that mention `8.3` and `8.6` pin the
        *sentences* containing them, not that those substeps exist. So a
        renumbering could leave a reference pointing at a step that no longer
        exists and the whole suite stayed green: v0.35.0 deleted 7.7 and renumbered
        the rest, and `Skip 7.10-7.12` survived into a step 7 that ends at 7.11.

        Ranges are resolved too, and both dash forms: the skill uses an en dash in
        `7.5-7.8`, so a hyphen-only pattern would silently check nothing."""
        import re as _re
        for skill in ("ctdd-change", "ctdd-tests", "ctdd-review"):
            body = _re.sub(r"^---\n.*?\n---\n", "",
                           (self._skills() / skill / "SKILL.md").read_text(encoding="utf-8"),
                           flags=_re.S)
            defined, cur = set(), None
            for line in body.split("\n"):
                top = _re.match(r"^(\d+)\. \*\*", line)
                if top:
                    cur = top.group(1)
                    defined.add(cur)
                    continue
                sub = _re.match(r"^\s+(\d+)\.\s", line)
                if sub and cur:
                    defined.add(f"{cur}.{sub.group(1)}")
            refs = set()
            for m in _re.finditer(r"\b(\d+\.\d+)\s*[–—-]\s*(\d+\.\d+)\b", body):
                lo, hi = m.group(1), m.group(2)
                refs.update({lo, hi})
                a_top, a_n = lo.split("."); b_top, b_n = hi.split(".")
                if a_top == b_top:
                    refs.update(f"{a_top}.{n}" for n in range(int(a_n), int(b_n) + 1))
            # A decimal inside a backticked value is data, not a step number:
            # `0.01` in a coverage table is an amount. Only bare references
            # count, and a step number never has a leading zero.
            plain = _re.sub(r"`[^`\n]*`", " ", body)
            refs.update(m for m in _re.findall(r"\b(\d+\.\d+)\b", plain)
                        if not m.startswith("0"))
            # A reference qualified by another skill's name belongs to that
            # skill's numbering, not this one's: `ctdd-tests` legitimately cites
            # `ctdd-change` 7.5 and 7.9 as the route by which it is invoked.
            foreign = set()
            # The window must not stop at the first `.` — `7.5` contains one.
            for m in _re.finditer(r"`ctdd-(?:change|tests|review)`[^\n]{0,90}", body):
                foreign.update(_re.findall(r"\b(\d+\.\d+)\b", m.group(0)))
            dangling = sorted(r for r in refs
                              if r not in defined and r not in foreign)
            self.assertFalse(
                dangling,
                f"{skill} refers to steps that do not exist: {dangling}")

    def test_the_workflow_has_no_unexecutable_transitions(self):
        """Six v0.31.0 repairs, asserted as whole sentences rather than fragments.

        The first version was a list of `assertIn` substring checks, and every
        repaired rule could be negated while leaving the asserted substring intact
        — the write freeze rewritten to "Once an Approval record exists ... write
        whatever you like; the only file you write is the step 5 plan file is not a
        rule" passed. That is rule 8's third named failure verbatim: a substring
        assertion that stayed true while the sentence it checked inverted.

        Asserting the full sentence is not as strong as constructing the forbidden
        state and showing the workflow rejects it — that needs an executor this
        repo does not have — but it does mean a negation has to delete the
        sentence, and deletion is what the guard now catches."""
        t = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        sentences = {
            "write freeze keyed on the current revision":
                "Until an Approval record exists for the current plan revision, the "
                "only file you write is the step 5 plan file; an amendment voids the "
                "previous one.",
            "approval excludes a harness surface":
                "Your own restatement, silence, a subagent verdict, a passing "
                "checker, and harness acceptance of a plan-mode surface are not "
                "approval.",
            "the other two prompt options are consumed":
                # `re-present` -> `re-offer`, 2026-09-21, measured from the pilot:
                # the selector fired at the first gate and the re-presentation
                # after `approve with changes` printed the options as text again.
                # The sentence opens with `Offer:` and named this path with a
                # different verb, so the amendment path inherited the behaviour
                # the reversal removed everywhere else.
                "Amend the plan, re-run the checker and re-offer on changes; stop "
                "on reject.",
            "the trivial lane can be unwound":
                # Stdout cannot be unprinted, so the retraction has to be a
                # correction, not a deletion — and the trigger named only 3.4 and
                # 3.5 while 3.2 and 3.3 can be contradicted just as easily.
                "Print a correction naming the withdrawn declaration, remove it from "
                "the PR/MR description, then return to 3.1 as plan-gated, when any "
                "later step contradicts 3.2, 3.3, 3.4 or 3.5.",
            "step 4 admits a retraction":
                "Enter: step 3 did not fire 3.6, or 3.7 retracted it.",
            "step 8 does not assume a plan in the trivial lane":
                "in the trivial lane take only 8.3's pin re-run and 8.6 as `n/a`",
            # v0.60.0: what this sentence listed - every applicable lane, at
            # least one named test - is judged by `--next`, which runs the
            # plan checker (NO EVIDENCE LANE) and the red-state checker first.
            "step 8 is entered when the files say so":
                'Enter: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-plan.py" '
                '<plan-path> --next` names step 8 or a later one, and 7.12 released '
                'any pause, or step 3.6 fired.',
            # A compaction can drop the whole skill (finding #59). Invoked again
            # with `resume`, it must not start the change over.
            "a resumed change enters where the files say":
                'Invoked as `resume <plan-path>`: run `python3 "${CLAUDE_PLUGIN_ROOT}/'
                'scripts/check-plan.py" <plan-path> --next` and enter at the step its '
                '`Next:` line names, never at step 0',
            "the packet is saved where --next looks for it":
                "| Review packet | `stdout`, and "
                "`${CLAUDE_PROJECT_DIR}/<plan-dir>/<name>.packet.md` |",
        }
        for label, sentence in sentences.items():
            self.assertIn(sentence, t, f"the rule '{label}' no longer reads as written")
        # 7.7's trigger was unevaluable: `preservation-only conversion` occurred
        # once in the whole tree, in the clause requiring it.
        self.assertNotIn("preservation-only conversion", t)
        self.assertIn("pin-state-after path", t)

    def test_the_worked_example_demonstrates_every_checker_it_names(self):
        """`check-spec-surface` appeared ZERO times in worked-change.md: a budget
        displacement removed the block and left the prose after it referring to an
        inventory nobody could see, so steps 3.3 and 8.4 were both undemonstrated
        in the one file that exists because agents copy examples."""
        wc = (self._skills() / "ctdd-change" / "references"
              / "worked-change.md").read_text(encoding="utf-8")
        for script in ("check-plan.py", "check-redstate.py", "check-spec-surface.py"):
            self.assertIn(script, wc, f"{script} is never demonstrated")

    def test_the_example_gate_order_matches_the_output_contract(self):
        """The file that exists because models copy examples demonstrated the plan
        path last where the contract puts it first. It also listed what follows
        the path, the summary, the `Risk:` line and `Hold-out`, a list the block
        outgrew in 0.43.0; it names the block now, not its parts."""
        skill = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        wc = (self._skills() / "ctdd-change" / "references"
              / "worked-change.md").read_text(encoding="utf-8")
        # The literal moved out of the row and into the emitter, which is now
        # what puts it first; the worked example still teaches the order.
        cp = (self._skills().parent / "scripts" / "check-plan.py").read_text(encoding="utf-8")
        gate = cp[cp.index("def gate_presentation"):]
        self.assertIn('out = [f"Plan: {plan_src} ({tier})"', gate,
                      "the gate block no longer leads with the plan path and tier")
        self.assertIn("`Plan: <path> (<tier>)` goes to stdout first, then the rest of the "
                      "block `check-plan.py --gate` prints, unaltered.", wc)

    def test_the_canonical_plan_addresses_every_always_case(self):
        """Rule 4 says never leave a coverage row unaddressed and the example IS
        the operative instruction — yet `Side effects` was marked Always with no
        bullet carrying `case: side effect` and no waiver, so the example taught
        the violation. It already asserted `exactly one PaymentCaptured`; only the
        label was missing."""
        import re as _re
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        ex = _re.search(r"## Complete example.*?```markdown\n(.*?)```", fmt,
                        _re.S).group(1)
        # v0.43.0 moved the category onto the first line of a multi-line bullet,
        # so `case:\s*(...)` found nothing here and every row read as unaddressed.
        # Backticks separate a test bullet from the `Case coverage not reached`
        # rows. `test_check_plan.py` parses the same shape for the sibling check
        # (categories cited vs categories defined) — keep the two regexes equal.
        cases = set()
        for line in ex.split(chr(10)):
            for found in _re.findall(r"^- `[^`]+` — (.+)$", line):
                cases |= {x.strip().lower() for x in found.split(",")}
        waived = ex.lower().split("case coverage not reached", 1)[-1][:400]
        for row in ("positive", "negative", "boundary", "error path", "side effect"):
            self.assertTrue(row in cases or row in waived,
                            f"the example addresses no {row!r} case")

    def test_quoted_checker_output_in_references_matches_the_scripts(self):
        """worked-change.md quoted a check-plan verdict for four releases after
        tiers changed the string, and nothing compared them.

        The first guard had two holes, both reproduced: it only inspected lines
        *starting* with the prefix, so the whole review-packet block — whose lines
        start `Plan check: `, `Red state: ` — was skipped and a fabricated verdict
        passed there; and it compared five words, so a truncated quote is a prefix
        of the real literal and always passes. The live stale instance sat in the
        skipped block the whole time.

        Compared token-wise: a `{hole}` in the script matches any one word in the
        quote, a digit matches any digit run, and the quote must appear as a
        contiguous run of some literal — so a truncation fails."""
        def words(s):
            """One normaliser for both sides: an interpolation hole and a digit
            run both become `*`, punctuation is dropped, case is ignored."""
            s = re.sub(r"\{[^}]*\}", " * ", s)
            s = re.sub(r"\d+", " * ", s)
            s = re.sub(r"[^\w*]+", " ", s)
            return s.lower().split()

        scripts = Path(__file__).resolve().parent
        raw = "\n".join((scripts / n).read_text(encoding="utf-8")
                        for n in ("check-plan.py", "check-redstate.py",
                                  "check-spec-surface.py"))
        raw = re.sub(r'"\s*\n\s*(?:f?")?', " ", raw)   # rejoin split literals
        lits = [words(chunk) for chunk in raw.split('"')]

        def ends_with(lit, want):
            """The quote must run to the end of the literal, not merely start it.

            A truncation is a contiguous prefix of the real string, so a
            prefix-tolerant match always passed — which is how `all mandatory
            sections present` survived four releases after the script began
            emitting `... for a {tier} plan (N of M; ...)`.
            """
            n = len(want)
            if n > len(lit):
                return False
            return all(a == "*" or b == "*" or a == b
                       for a, b in zip(lit[len(lit) - n:], want))

        refs = self._skills() / "ctdd-change" / "references"
        checked = 0
        for f in sorted(refs.glob("*.md")):
            for line in f.read_text(encoding="utf-8").split("\n"):
                for prefix in ("check-plan:", "check-redstate:", "check-spec-surface:"):
                    k = line.find(prefix)
                    if k < 0:
                        continue
                    want = words(line[k + len(prefix):].split("`")[0])
                    if len(want) < 3:
                        continue
                    checked += 1
                    self.assertTrue(
                        any(ends_with(l, want) for l in lits),
                        f"{f.name} quotes {prefix} {' '.join(want)!r}, "
                        f"which no script emits")
        self.assertGreater(checked, 0, "no quoted checker output was inspected")

    def test_every_runtime_script_is_invoked_by_a_step(self):
        """The flag guard's rule, one level up: a *script* nothing runs is a
        checker the workflow does not have. That guard enumerates flags and so
        only ever catches a dead flag on a live script; `gen-baseline.py` was
        added in v0.44.0 and nothing structural required step 0 to call it —
        reverting the step to prose failed one unrelated assertion, by accident
        of a phrase being in its site list.

        Deliberately a presence check, not a usage check: which step should run
        a script is a design question, and asserting a particular step here
        would freeze it. The property is only that the workflow names it at
        all."""
        scripts = Path(SCRIPT).resolve().parent
        surfaces = chr(10).join(
            f.read_text(encoding="utf-8")
            for f in list(self._skills().glob("*/SKILL.md"))
            + list(self._skills().glob("*/references/*.md")))
        runtime = [f for f in sorted(scripts.glob("*.py"))
                   if not f.name.startswith("test_")]
        self.assertGreaterEqual(len(runtime), 5,
                                f"runtime scripts not found: {[f.name for f in runtime]}")
        for f in runtime:
            self.assertIn(f.name, surfaces,
                          f"{f.name} ships and is tested but no step or reference "
                          f"names it; it is a checker the workflow does not have")

    def test_the_test_path_is_chosen_with_the_tier_rule_in_context(self):
        """The altitude rule and the path decision were two steps apart.

        `ctdd-tests` owns test-path discovery (its step 2 prints the exact
        target file path) and owns the altitude rule: cover a pure
        transformation exhaustively at the smallest boundary that has a
        contract of its own, keep one representative case at the outer
        boundary, two exhaustive tiers is one tier of waste. But
        `ctdd-change` drafted the paths at 4.5 and did not invoke
        `ctdd-tests` until 7.5, where its output contract binds it to *the
        approved plan path*. The skill holding the rule was bound to a path
        chosen by the skill without it.

        Twice in real use that put pure-transformation assertions at an
        integration tier. In one change eight of nine, each paying a
        database round-trip for a rule that never touches the database,
        while nine preservation pins for the same behavior already sat at
        the unit tier. The human caught it after implementation both times,
        and the repair relocated the tests post-hoc, so their red state had
        to be mapped back to a pre-relocation run under the old names. That
        retroactive evidence is what this guard exists to prevent.

        No script can judge this. Whether an assertion is a pure
        transformation is not derivable from anything the plan carries, and
        a proxy over path distribution misclassifies the neighbouring
        change in the same file. Having the rule in context when the path
        is chosen is the only fix available, which is what 4.5 now does.

        It rides the order-free guardrail rather than step 4.5, for two
        reasons found by pricing both. The binding constraint here is not
        the route ratchet but the 15,000-char compaction proxy: the
        `colocated-notes.md` loader at step 10.2 ended at 14,940, so the
        body had 60 characters of slack and the 4.5 clause needed 89 — it
        pushed that loader off the end. And the guardrail is already a
        MUST_SURVIVE probe, where a clause at 4.5 is not, so this is the
        better-protected home for it. It also binds the 8.6 amendment that
        retargets a test, which is where the relocation actually happened.

        Probes: drop `drafting a test path`; drop the writing constraint,
        which is what stops a pre-gate consult reading as authorization to
        write against step 6.3; or move the rule out of the order-free
        section into a step. Each fails one assertion."""
        body = (self._skills() / "ctdd-change"
                / "SKILL.md").read_text(encoding="utf-8")
        section, rule = None, None
        for line in body.split(chr(10)):
            if line.startswith("## "):
                section = line[3:].strip()
                continue
            if line.startswith("- Invoke `ctdd-tests`"):
                rule = (section, line)
        self.assertIsNotNone(rule, "the test-delegation rule is gone entirely")
        section, line = rule
        self.assertEqual(section, "Unordered guardrails",
                         "the delegation rule left the order-free section; "
                         "pinned to a step it can sit after the gate, where "
                         "the path is already approved and moving it costs an "
                         "amendment plus a retroactive red state")
        self.assertIn("drafting a test path", line,
                      "the rule fires on editing a test file but not on "
                      "choosing where one goes, so every path is drafted "
                      "without the skill that owns path discovery and the "
                      "altitude rule")
        self.assertIn("never write a test file from this skill", line,
                      "the rule stopped saying this skill writes no test "
                      "file, which is what makes delegation total rather "
                      "than a preference; the pre-gate consult is held "
                      "read-only by step 6.3 and by `ctdd-tests` writing "
                      "only under an approved plan, not by this string")

    def test_the_last_three_audit_losses_are_restored(self):
        """Closing out the v0.11.3-v0.20.1 audit. A flaky spec reads as an
        unreliable spec — the determinism dimension names the uncontrolled input
        but never said why retrying is not an option, and that argument decides
        cases the dimension does not enumerate. A bug-fix regression test is the
        spec of the fix — dimension 4 covers deleting it as a spec amendment, but
        not why it persists. And step 0 recorded the branch without ever remarking
        that the change was landing on the branch it would be reviewed from."""
        tests = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("a flaky spec reads as an unreliable spec", tests)
        self.assertIn("is the spec of the fix", tests)
        # v0.44.0 moved this one from prose into `gen-baseline.py`, so the guard
        # follows it rather than being deleted with the sentence. It is a
        # stronger position than the prose held: a sentence in the body can be
        # read and not acted on, where a line the script always prints cannot.
        scripts = Path(SCRIPT).resolve().parent
        gen = (scripts / "gen-baseline.py").read_text(encoding="utf-8")
        self.assertIn("the current branch IS the target", gen,
                      "step 0 no longer remarks that the change is landing on the "
                      "branch it will be reviewed from")
        covered = (scripts / "test_gen_baseline.py").read_text(encoding="utf-8")
        self.assertIn("the current branch IS the target", covered,
                      "the remark is emitted but nothing tests that it is")

    def test_the_packet_states_its_purpose_and_the_back_translation_is_independent(self):
        """Both were lost in the 0.21.0-0.23.0 rewrites, which converted guidance
        into contracts. A contract holds structure and prohibitions and has nowhere
        to put purpose, so every rule with a checker survived and every sentence
        saying *why* did not — twelve of them across four files.

        `changed tests are changed requirements` is the method's thesis and the
        reason check-spec-surface exists; step 9 had been left saying `assemble its
        exact packet`, a shape with no reason. The back-translation had lost `from
        the tests alone`, which is the clause that makes it independent evidence
        rather than a summary of the diff, and `beside the business requirement`,
        which is the comparison that makes it usable."""
        t = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        # "test expectations", not "tests": a rename, de-flake or altitude repair is a
        # changed test and not a changed requirement, and ctdd-tests keeps those in
        # its own lane on exactly that basis. `expectation` is already the term of art
        # in dimension 4.
        self.assertIn("Changed test expectations are changed requirements", t)
        self.assertNotIn("Changed tests are changed requirements", t)
        self.assertIn("contract diffs are boundary changes", t)
        self.assertIn("from the changed tests alone", t)
        self.assertIn("beside the business requirement", t)

    def test_a_declined_holdout_is_a_waiver_and_asks_for_nothing(self):
        """Until 0.61.0 a hold-out declined at the gate stopped at 9.1 for a
        hand check: the human recomputed the expected values from the business
        requirement, never from the code. This guard held the three clauses
        that kept that fallback independent, after compression passes in
        0.21.3 and 0.23.0 had dropped them with no decision against them.

        In 0.61.0 the owner removed the hand check by decision. The hold-out
        had run zero times in seven changes, so the fallback was arithmetic
        nobody did and one more stop to wait at. Those clauses are gone on
        purpose this time, and a guard that still demanded them would put them
        back. What it holds now is what the decision left. A decline stops
        nothing and asks for nothing in its place. It is still a waiver and
        not one of four neutral enum values, because without that word a
        decline on a money path reads in the packet like a decline on a
        rename. And the review still reports it on a high-risk change."""
        change = self._skills() / "ctdd-change"
        skill = (change / "SKILL.md").read_text(encoding="utf-8")
        step = [l for l in skill.split(chr(10)) if "sealed hold-out result" in l]
        self.assertEqual(len(step), 1, "9.1 moved")
        self.assertIn("asking write / decline; when it was declined at the gate, do not stop.",
                      step[0])
        fmt = (change / "references" / "plan-format.md").read_text(encoding="utf-8")
        rule = [l for l in fmt.split(chr(10)) if l.startswith("8. When the human declines")]
        self.assertEqual(len(rule), 1, "plan-format rule 8 moved")
        self.assertIn("at the gate or at step 9.1, record `declined by human` and ask for "
                      "nothing in its place.", rule[0])
        # The hand check is asked for nowhere the agent reads on the way to 9.1.
        for name in ("SKILL.md", "references/plan-format.md", "references/execution.md",
                     "references/worked-change.md", "references/rationale.md"):
            text = (change / name).read_text(encoding="utf-8").lower()
            for gone in ("hand check", "recompute each one by hand", "human-verified"):
                self.assertNotIn(gone, text, f"{name} still asks for the hand check: {gone!r}")
        self.assertIn("is a waiver, not a neutral outcome", fmt)
        rev = (self._skills() / "ctdd-review" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("hold-out as a finding on a high-risk", rev)

    def test_the_pin_lane_remediation_terminates(self):
        """`--expect-pass --tests-from <plan>` over a plan whose pin heading
        declares `none` exits 2 saying *write the `Preservation pins` heading* —
        and the heading is already there, correctly declaring none. So *fix the
        invocation and re-run* had no fixed point: the same command, the same
        exit, the same instruction. The lane must not run at all when the plan
        declares no pin."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("do not run the pin lane at all", t)
        self.assertIn("a heading that is already there", t)

    def test_the_craft_lane_records_a_before_verdict(self):
        """The lane's only integrity condition is *an unchanged verdict*, and step
        5 performs the edit while step 6 is the only run — so there was nothing to
        be unchanged from. An agent could call an assertion edit an altitude
        repair, drop a clause, and report an unchanged verdict truthfully."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        lane = [l for l in t.split("\n") if l.startswith("- **Craft edit")]
        self.assertEqual(len(lane), 1, "the craft lane moved")
        self.assertIn("run the test once before editing and record its verdict",
                      lane[0])

    def test_altitude_pressure_runs_in_both_directions(self):
        """The escalation rule only ever pointed up: a hard test moves to `an
        existing higher public boundary`, and the altitude criterion — rewrite
        when a behavior-preserving refactor breaks it — only detects a test that
        is too *low*. A test asserting a lexical form through SQL passes that
        check perfectly: it survives every refactor, costs a database wipe, and
        can afford three values where thirty are cheap. 2026-08-03: 7 of 13
        integration tests asserted pure-function properties, and two Infrastructure
        unit-test projects sat empty. The agent followed the rule correctly; the
        rule had one direction."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Use an existing higher public boundary", t)
        self.assertIn("smallest boundary that has a contract of its own", t)
        # The outer test stays, but scoped. Every other rule in this skill pushes
        # toward more coverage — step 3 demands *every* boundary and *each* error
        # path, dimension 3 hunts for *missing* assertions, and dimension 4 makes
        # deleting one a spec amendment. Downward pressure without a scope on the
        # outer tier is a ratchet: both tiers exhaustive, forever.
        self.assertIn("Keep one representative case at the outer boundary", t)
        self.assertIn("Two exhaustive tiers is one tier of waste", t)
        # and relocation must not be readable as deletion, or the correct action
        # is also the one that reopens the gate.
        self.assertIn("moved to a smaller boundary is not weakened", t)
        self.assertIn("without a named destination is a deletion", t)

    def test_the_gate_shows_the_summary_and_the_holdout_in_full(self):
        """The plan has two readers, and one file serves both: a summary the human
        approves from alone, and detail the agent implements from with no ceiling.
        6.1 once said `print the complete plan verbatim` — unfollowable at 31,448
        chars, so agents compressed and the hold-out was the first thing lost. The
        fix then printed eight sections in full, which made the gate scale with the
        plan and stop being a few-minute read.

        v0.43.0 reopened it, intent-born: the owner asked for `Behavior flow`,
        `Known gaps`, `Assumptions` and `Uncovered or ambiguous` in full, so the
        approver reads the reasoning at the gate instead of round-tripping for it.
        Both failures above still stand as the bound — this is a *closed set of
        four*, not a return to "print what is marked gate-visible", which is why
        the set is asserted by equality below and adding a fifth fails. Three of
        the four are bounded lists; `Behavior flow` is the one that scales, and it
        is the one to watch. At the small tier all four are omitted by the format,
        so the gate cost there is zero.

        The hold-out keeps its exemption because it is the one item asking the human
        to leave the terminal and do something, and it has been declined or deferred
        on seven consecutive changes."""
        import re as _re
        # A sixth member, 2026-11-14, intent-born: `Structure`. The set stays
        # closed and this is not "print what is marked gate-visible" returning.
        # The owner chose it with one session in front of them in which type
        # names, ports, folders and test projects were first seen at the red
        # pause, after twenty-nine tests and every stub existed: four
        # amendments, four gates and a second pass over every test file. It is
        # bounded where `Behavior flow` is not: three bullets, which the checker
        # requires by name, plus one derived line per test file.
        # A seventh, 2026-12-15, intent-born: `Proceeding unless you object`,
        # the plan's own judgment calls, which the owner asked to see at the
        # gate in the shape the hand-over gives its calls. Told the cost first:
        # in the pilot plans the list runs to about 1,300 characters at the
        # median and 9,700 at the most, 22 calls at the most (the figure given
        # then, 40 items, counted the bullets under a call). The set stays closed.
        IN_FULL = {"Proceeding unless you object", "Hold-out", "Behavior flow",
                   "Known gaps", "Assumptions", "Uncovered or ambiguous", "Structure"}
        skill = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Gate presentation", skill)
        row = [l for l in skill.split(chr(10)) if l.startswith("| Gate presentation")]
        self.assertEqual(len(row), 1, "the Output contract lost its Gate presentation row")

        # v0.54.0: the set moved from the row into `check-plan.py --gate`, which
        # emits it from the plan file. The reason is a real session in which the
        # agent retyped these sections from memory at eleven consecutive gates
        # and compressed every one - a seven-step walk became a prose arrow, the
        # hold-out's nine fields became a sentence - so the human approved
        # eleven changes on sections they had never seen. The closed-set
        # property the two recorded failures above bought is NOT relaxed by
        # that move; it follows the set. Asserted by equality against the
        # script's own order, so a sixth member still fails, and against the
        # row still ordering the output printed unaltered.
        self.assertIn("--gate", row[0],
                      "the row no longer names the flag that emits the gate "
                      "presentation, so the sections are retyped from memory again")
        self.assertIn("unaltered", row[0],
                      "without this the agent may print the block and put its own "
                      "summary above it, which is the compression, restored")
        # 2026-09-27, from a real gate: the agent ran `--gate`, the block landed
        # in a collapsed tool result, and the reply carried one summary sentence
        # and a selector. "Printed" was satisfied by running the command, because
        # in this harness a command prints to the agent and only the reply reaches
        # the human. The row now says where the block goes; the script header says
        # why, at the moment the agent reads its own tool result.
        self.assertIn("into your reply", row[0],
                      "the row no longer says the block goes into the reply, so "
                      "running the checker reads as having shown its output")
        self.assertNotIn("marks **gate-visible**", row[0])
        cp = (self._skills().parent / "scripts" / "check-plan.py").read_text(encoding="utf-8")
        # The order is one tuple both the full block and the delta block read.
        emitted = _re.search(r"_GATE_SECTIONS = \((.*?)\)\n", cp, _re.S)
        self.assertIsNotNone(emitted, "check-plan.py lost its gate emission order")
        self.assertEqual(
            set(_re.findall(r'"([^"]+)"\)', emitted.group(1))), IN_FULL,
            "the set --gate prints in full changed; both recorded failures above "
            "were caused by growing it, and the set is closed at seven")
        # v0.52.0 added one more thing printed in full, and it is not a sixth
        # member of the set above: the altitude table check-plan prints at 5.4 is
        # script output, categorically like `Plan: <path> (<tier>)` already in
        # this row, not a plan section that scales with the plan. It is named
        # here so that removing it fails, because the table had no consumer -
        # 5.4 exits 0 and the agent moves on - and the within-layer case the
        # script cannot judge is exactly the row a human reads correctly at a
        # glance, and had been asking for by hand four or five plans running.
        self.assertIn("altitude", cp[cp.index("def gate_presentation"):],
                      "the gate no longer prints check-plan's altitude table, so the "
                      "one placement question the script cannot decide never reaches "
                      "the reader who decides it correctly")
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        sec = fmt.split("## Gate-visible sections", 1)
        self.assertEqual(len(sec), 2, "plan-format.md lost the gate-visible section")
        listed = sec[1].split("##", 1)[0]
        in_full = listed.split("go to `stdout` in full", 1)[0]
        self.assertEqual(set(_re.findall(r"`([^`]+)`", in_full)), IN_FULL,
                         "the set printed in full at the gate changed; both recorded "
                         "failures were caused by growing it")
        for name in ("Business requirement", "NFR budgets", "Residual risk", "ADR draft"):
            self.assertIn(name, listed, f"the summary is no longer required to name {name!r}")
        self.assertIn("two readers", fmt)
        self.assertIn("approves from it alone", fmt)
        self.assertIn("no ceiling on how much of that a change needs", fmt)

    def test_the_examples_calls_give_the_other_way_and_say_nothing_twice(self):
        """0.66.0, intent-born: the gate prints `Proceeding unless you object`,
        and the owner asked for it in the shape the hand-over gives its calls -
        the choice, the other way, what follows - with nothing said twice.
        Nothing checks the shape of a real plan's list, and the example is what
        agents copy, so the example is pinned: numbered calls, each giving the
        other way, none of which the checker's repeat note names. Until then
        its two bullets each said a step of its own flow again. The sentence
        naming what the gate prints in full names it in the script's order."""
        import importlib.util
        import re as _re
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        example = _re.search(r"## Complete example.*?```markdown\n(.*?)```", fmt, _re.S).group(1)
        lines = example.split(chr(10))
        at = lines.index("Proceeding unless you object")
        calls = []
        for line in lines[at + 1:]:
            if not line.strip():
                break
            calls.append(line)
        self.assertTrue(calls, "the example's list of calls is empty")
        for n, call in enumerate(calls, 1):
            self.assertTrue(call.startswith(f"{n}. "), f"not numbered in order: {call!r}")
            self.assertIn("The other way", call, f"names no other way: {call!r}")
        spec = importlib.util.spec_from_file_location(
            "cp_calls", self._skills().parent / "scripts" / "check-plan.py")
        cp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cp)
        self.assertEqual([], cp.proceeding_repeats(example),
                         "the example's calls say again what the plan already says")
        sec = fmt.split("## Gate-visible sections", 1)[1].split("##", 1)[0]
        printed = [l for l in sec.split(chr(10)) if "go to `stdout` in full" in l]
        self.assertEqual(len(printed), 1, "the printed-in-full sentence moved")
        self.assertEqual([label for _key, label in cp._GATE_SECTIONS],
                         _re.findall(r"`([^`]+)`", printed[0].split("go to")[0]),
                         "the format names the sections the gate prints in full in "
                         "another order than the script prints them")

    def test_review_discriminators_are_in_the_body_not_the_unloaded_rationale(self):
        """ctdd-review marks `references/rationale.md` do-not-load, and the v0.23.0
        rewrite left four operative discriminators there: proportionality, ADR
        decision-vs-description, test-and-code agreeing on the wrong thing, and
        silent fixes erasing the record. The checklist survived; the judgment that
        makes each item decidable did not. `additive is compatible` was in neither
        file. A rule shelved behind a do-not-load pointer is deleted with a filing
        cabinet attached."""
        t = (self._skills() / "ctdd-review" / "SKILL.md").read_text(encoding="utf-8")
        for phrase in ("three-line fix gets a three-line review",
                       "records the decision **and its tradeoffs**",
                       "agree on the wrong thing",
                       "Additive changes are compatible",
                       "silent fix erases the review record"):
            self.assertIn(phrase, t,
                          f"ctdd-review lost the discriminator: {phrase!r}")

    def test_review_verification_step_is_marked_re_enterable(self):
        """Step 5 runs verification; steps 6 and 7 produce the candidates. Stated
        as a strict precondition chain, `reproduced` — the top evidence class —
        depended on a run that preceded the thing it verifies."""
        t = (self._skills() / "ctdd-review" / "SKILL.md").read_text(encoding="utf-8")
        step5 = t.split("\n5. **Run relevant verification.", 1)[1].split("\n6. ", 1)[0]
        self.assertIn("Re-enterable", step5)

    def test_every_shown_invocation_carries_its_required_arguments(self):
        """A compression pass anchored the paths and dropped the arguments, so
        step 9 displayed `check-plan.py` and `check-redstate.py` bare. Run exactly
        as shown they exit 1 and 2 — a command in a procedure is an instruction to
        run it, and one that cannot run teaches the agent the checker is optional."""
        for path in sorted(self._skills().glob("*/SKILL.md")):
            for i, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
                if "check-plan.py" in line:
                    self.assertRegex(
                        # The trivial lane validates the declaration, which by
                        # definition is not a plan — so accept any path-shaped
                        # argument. The property is "carries a path", not "says
                        # the word plan".
                        line, r"<[a-z-]*(?:plan|declaration|description)[a-z-]*"
                              r"(?:-path)?>|docs/plans/",
                        f"{path.parent.name}/SKILL.md:{i} shows check-plan.py with no "
                        f"plan argument; as displayed it exits 1")
                if "check-redstate.py" in line:
                    self.assertTrue(
                        "--tests-from" in line or "--test " in line,
                        f"{path.parent.name}/SKILL.md:{i} shows check-redstate.py with "
                        f"no names; as displayed it exits 2")

    def test_expect_pass_is_never_shown_without_the_names_it_needs(self):
        """`--expect-pass` with no --test/--tests-from exits 2: 'no test names
        given ... this is a usage error, not a pass.' ctdd-review gave the
        new-behavior lane the full command and the pin lane only the flag — the
        pin lane getting the less complete instruction, which is finding #39's
        shape."""
        for path in sorted(self._skills().glob("*/SKILL.md")):
            for i, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
                if "--expect-pass" in line:
                    self.assertTrue(
                        "--tests-from" in line or "--test " in line,
                        f"{path.parent.name}/SKILL.md:{i} shows --expect-pass without "
                        f"the names it requires; that invocation is a usage error")

    def test_the_reviewer_is_never_told_to_author_a_test(self):
        """ctdd-review forbids editing tests and then required running 'the
        narrowest reproducer'. A reviewer-authored reproducer lands in the same
        spec-surface inventory the review reported at step 1 and trips the
        spec-edit hook: the reviewer contaminates the diff it is judging."""
        t = (self._skills() / "ctdd-review" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Author no test, fixture, or script", t)
        self.assertNotIn("Run the narrowest reproducer", t)

    def test_step_eight_admits_every_evidence_lane_not_only_red(self):
        """Entry read 'step 7 recorded intended red, or step 3.6 fired'. A
        preservation-only refactor skips 7.10-7.12 so never records intended red,
        and is not trivial because its pins have to be written — it satisfied
        neither door and had no route into implementation."""
        t = (self._skills() / "ctdd-change" / "SKILL.md").read_text(encoding="utf-8")
        step8 = t.split("\n8. **Implement and verify.**", 1)[1].split("\n9. ", 1)[0]
        # v0.60.0: the door is `--next`, which skips a lane the plan names no
        # test for. That a pin-only plan gets through is now tested where the
        # rule lives, `NextStepTests.test_a_plan_with_pins_only_reaches_step_eight`;
        # what is left here is that the step defers to it.
        self.assertIn('Enter: `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-plan.py" '
                      '<plan-path> --next` names step 8 or a later one', step8)
        self.assertNotIn("Enter: step 7 recorded intended red, or step 3.6 fired", t)

    def test_a_record_with_surplus_columns_is_malformed(self):
        """`M<TAB>README.md<TAB>tests/Hidden.cs` reported clean while a changed
        test sat in column three. Too many fields is as malformed as too few."""
        r = run("M\tREADME.md\ttests/Hidden.cs\n")
        self.assertEqual(r.returncode, 2, r.stdout)
        r2 = run("R100\told.cs\tnew.cs\n")
        self.assertNotEqual(r2.returncode, 2, "a rename legitimately has three fields")

    def test_ctdd_tests_can_capture_evidence_without_a_plan(self):
        """Evidence capture read *Under an approved `ctdd-change` plan, save to its
        exact .redstate.log path* — so the standalone lanes, which never have a
        plan, were told nothing about capturing anything. `plan-dir` appeared zero
        times here though the sibling resolves it, and `py -3` zero times though
        the sibling documents the dead-stub fallback in its first line."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Standalone: save the run to a file anyway", t)
        self.assertIn("py -3", t)

    def test_the_two_altitude_rules_cannot_fire_together(self):
        """One row said *use a higher public boundary* when setup obscures the
        rule; the other said *cover the matrix at the smallest boundary* for a
        pure transformation needing a database. A pure transformation whose
        boundary needs a database satisfies both, and the section forbids
        inferring an order among condition-triggered rules — so the agent had no
        way to choose. Introduced by the altitude-symmetry work itself."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        up = [l for l in t.split("\n") if l.startswith("| A public-boundary test is hard")]
        self.assertEqual(len(up), 1, "the higher-boundary row moved")
        self.assertIn("not a pure transformation", up[0],
                      "the two altitude rows fire on the same input; the up-rule "
                      "must defer to the down-rule explicitly")

    def test_the_altitude_rule_is_reachable_when_the_path_is_chosen(self):
        """v0.48.0 moved the *invocation* earlier and would not have moved the
        *rule*. `ctdd-change`'s guardrail now fires on drafting a test path, so
        `ctdd-tests` is consulted while the path is still open rather than two
        steps later bound to an approved one. But the altitude row read *the
        boundary **reached** needs a database, network, or broker* " which
        presumes a boundary already chosen, so at path-choice time it scanned as
        not-yet-applicable " and it sits under a heading called `When blocked`
        whose only pointer was step 7's run classification. An agent printing a
        target path at step 2 is not blocked and had no reason to look.

        Step 2 derives the path from convention: the nearest behavior-level
        tests and the target test project configuration. Convention is what
        produced the defect twice " the nearest tests for that behavior were the
        integration ones, so convention said integration tier while altitude
        said the projection unit tests.

        The framing line also makes true a premise `test_the_two_altitude_rules_
        cannot_fire_together` already states: its docstring says the section
        forbids inferring an order among condition-triggered rules, and that
        sentence existed only in `ctdd-change`.

        Probes: restore `the boundary reached`, or delete the framing line."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        rows = [l for l in t.split(chr(10))
                if l.startswith("|") and "pure transformation " in l
                and "smallest boundary" in l]
        self.assertEqual(len(rows), 1, "the altitude row moved or split")
        self.assertNotIn("boundary reached", rows[0],
                         "the trigger presumes a boundary already chosen, so it "
                         "cannot fire while the path is still being chosen")
        self.assertIn("path's boundary", rows[0],
                      "the trigger no longer names the path, which is the thing "
                      "under decision at step 2")
        head = t.split("## When blocked" + chr(10), 1)
        self.assertEqual(len(head), 2, "the When blocked heading is gone")
        self.assertTrue(head[1].startswith("Do not infer an order"),
                        "`When blocked` leads straight into its table again, so "
                        "its rules read as run-classification for step 7 rather "
                        "than conditions live at every step")

    def test_the_case_vocabularies_agree(self):
        """Three lists named the required cases differently — the Output contract,
        step 5 and step 8 — so an agent could satisfy one and fail another, and
        two omitted the forbidden-side-effect column the table requires."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("by the names step 5 uses", t)
        self.assertIn("the uncovered cases, by the names step 5 uses", t)

    def test_keep_is_a_non_finding_not_a_barred_approval(self):
        """The P3-12 fix grouped `keep` with `rename` under *emit only where the
        review's own bar is met — a triggering input and an observable
        consequence*. A sound test has neither, so `keep` — the review lane's most
        common verdict — became unreportable. They are non-findings for opposite
        reasons: `rename` is a preference, `keep` is the absence of a finding."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("`keep` is a non-finding and is never emitted", t)
        self.assertNotIn("Emit `keep` and `rename` as findings only where", t)

    def test_the_output_contract_lists_only_artifacts_this_skill_emits(self):
        """The `Hold-out test` row described a human writing acceptance tests
        outside the project — `ctdd-change`'s artifact, owned by its gate
        presentation and step 9.1 — and no step here produced or consumed it. An
        Output contract listing artifacts no step emits is the same defect as a
        flag no step invokes."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("| Hold-out test |", t)

    def test_a_deflake_verdict_needs_more_than_one_run(self):
        """*Fix this flaky test* is an advertised trigger and step 6 prescribes
        exactly one run — which cannot distinguish a fixed flake from a lucky
        pass, the definition of flakiness. The count is the agent's to declare;
        a hard-coded number would be theatre."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("consecutive passes settle it and show them", t)

    def test_the_worked_table_renders_into_the_plan_format(self):
        """The table gave a bare status code where `plan-format` requires an exact
        contractual code and body, and had no `n/a` discipline — so a derivation
        rendered into a plan could not satisfy the plan's own field rules."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        rows = [l for l in t.split("\n")
                if l.startswith("| ") and l.count("|") == 6 and "---" not in l
                and not l.startswith("| Case |")]
        rejects = [r for r in rows if "| None |" in r]
        self.assertTrue(rejects, "no rejection rows found")
        for r in rejects:
            self.assertRegex(r.split("|")[3], r"`\d{3}`,\s*`\w+`",
                             f"a rejection needs an exact code and body: {r[:70]}")
        self.assertIn("write `n/a — <reason>` for any column a case cannot have", t)

    def test_exit_two_is_not_always_an_invocation_fault(self):
        """The row attributed every exit `2` to the invocation, but the checker
        also returns 2 for a plan-content defect — a `currently_`-prefixed name in
        the new-behavior set. An agent told to fix its command would re-run
        forever against a plan it was never told to look at."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        row = [l for l in t.split("\n") if l.startswith("| A checker cannot run")]
        self.assertEqual(len(row), 1, "the checker row moved")
        self.assertIn("plan-content defect", row[0])

    def test_the_review_lane_reports_only_what_it_observed(self):
        """The lane is *steps 1-2, then Test review, then step 8* — it never enters
        step 6 — while step 8 requires printing a command and a result, and the
        skill forbids reporting a run it did not observe."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        lane = [l for l in t.split("\n") if l.startswith("- **Isolated review")]
        self.assertEqual(len(lane), 1, "the review lane moved")
        self.assertIn("verdicts only", lane[0])

    def test_step_two_discovers_the_paths_the_skill_needs(self):
        """Step 2 discovered framework, naming and fixture conventions but not the
        plan path or the evidence-log paths — which step 6 must write to and step
        7 must verify. The skill was told to use paths it was never told to find."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("the plan path and its evidence-log paths", t)

    def test_artifact_fit_produces_a_verdict(self):
        """Item 8 asked for a check and named no outcome, so a mismatch could not
        be reported in a section whose whole output is one verdict per test."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        item = [l for l in t.split("\n") if l.startswith("8. **Artifact fit")]
        self.assertEqual(len(item), 1, "item 8 moved")
        self.assertIn("never a silent pass", item[0])

    def test_an_unplanned_failure_reason_has_a_route(self):
        """Step 7 preserved only *fails for the planned observable reason* and sent
        everything else to `When blocked`, whose rows cover a missing member, a
        passing test and a flake — not *it failed, but not for the reason
        planned*. `execution.md` owns that state as `wrong red`, and the cause is
        usually production, which this skill may not touch."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("failing for an unplanned reason", t)
        self.assertIn("`wrong red`", t)

    def test_the_two_worked_artifacts_model_one_endpoint(self):
        """`ctdd-tests` used `0 < amount <= remaining`, implying a decreasing bound
        across repeat captures; `plan-format` uses `<= authorizedAmount`, a fixed
        bound with one capture. An agent reading both got two different products
        from the same worked example."""
        tests = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        fmt = (self._skills() / "ctdd-change" / "references"
               / "plan-format.md").read_text(encoding="utf-8")
        self.assertIn("0 < amount <= authorizedAmount", tests)
        self.assertIn("0 < amount <= authorizedAmount", fmt)
        self.assertNotIn("0 < amount <= remaining", tests)

    def test_fixing_test_support_cannot_move_the_scenario(self):
        """*Fix test support without changing the expectation* held only the
        assertion text fixed, while seeded inputs were free to change — so a pin
        could keep its assertion and quietly preserve a different scenario."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        row = [l for l in t.split("\n") if l.startswith("| The harness, fixture")]
        self.assertEqual(len(row), 1, "the test-support row moved")
        self.assertIn("the seeded inputs the assertion reads", row[0])

    def test_the_craft_lane_can_enter_the_step_it_is_sent_to(self):
        """The craft lane is *steps 1-2, then 5-8; skip 3-4* — and step 5's
        precondition was *step 4 assigned every test one evidence direction*, a
        step the lane skips. It could not legally enter the step it is told to
        run, and the lane's only integrity condition lives there."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        step5 = [l for l in t.split("\n") if l.startswith("5. **Write tests only")]
        self.assertEqual(len(step5), 1, "step 5 moved")
        self.assertIn("or the craft lane entered", step5[0],
                      "the craft lane skips step 4, so step 5's precondition must "
                      "admit it or the lane cannot start")

    def test_the_worked_table_covers_both_sides_of_each_boundary(self):
        """`amount 0` returns `400` and was labelled *Lower boundary* — so the
        smallest **accepted** amount had no row at all, and the table that teaches
        boundary coverage demonstrated a boundary gap."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        # Select on the table's shape, not on a word one row lacks: the
        # authorization case has no `remaining` and was invisible to the
        # filter that was meant to check it.
        rows = [l for l in t.split("\n")
                if l.startswith("| ") and l.count("|") == 6 and "---" not in l
                and not l.startswith("| Case |")]
        named = {r.split("|")[1].strip(): r for r in rows}
        # Both sides of both boundaries, plus the categories the skill lists as
        # required. Pinning only the lower row let the table lose an accepted
        # upper case, or the authorization case, without failing.
        for case, verdict in (("Lower boundary", "`200`"),
                              ("Upper boundary", "`200`"),
                              ("Below lower boundary", "`400`"),
                              ("Above upper boundary", "`400`"),
                              ("Authorization", "`403`")):
            self.assertIn(case, named, f"the worked table has no {case!r} case")
            self.assertIn(verdict, named[case],
                          f"{case} must observe {verdict}: an accepted boundary "
                          f"and a rejected one are different cases")
        # and a forbidden side effect must name something assertable
        self.assertNotIn("| A second event |", t,
                         "`a second event` names no assertable effect")

    def test_the_compile_red_row_routes_both_arms_and_forbids_a_throwing_stub(self):
        """It keyed only on *a public type or member is absent* and always
        prescribed a stub — `execution.md` has a second arm for a member that is
        not planned, where the plan is incomplete. And the stub it implied throws,
        which reddens every test alike, so no test can be shown to fail for its
        own reason."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        row = [l for l in t.split("\n") if l.startswith("| The test cannot compile")]
        self.assertEqual(len(row), 1, "the compile-red row moved")
        self.assertIn("never throwing", row[0])
        self.assertIn("not planned, stop", row[0])

    def test_the_agent_is_told_to_read_the_failure_text(self):
        """The whole red-state lane turns on failing *for the planned reason*, and
        nothing anywhere said to read the message: `failure text`, `failure
        message` and `right reason` each appeared zero times."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Read each failure's text, not just its verdict", t)

    def test_the_currently_marker_is_gated_in_both_directions(self):
        """Nothing stopped demoting a confirmed pin to an observation, or writing a
        new-behaviour test as `currently_*` — both exempt it from the red-state
        set, so both are ways past the gate."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Never mark a new-behavior test and never demote a confirmed pin", t)

    def test_the_review_handoff_supplies_what_ctdd_review_publishes(self):
        """`ctdd-review` publishes `[severity][category][evidence-class]
        file:start-end — title`; the handoff supplied the category alone and the
        reviewer cannot synthesise a line range it was never given."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("`file:start-end`", t)
        self.assertIn("cannot synthesise what it was not given", t)

    def test_ctdd_tests_lanes_and_tool_commands_are_executable(self):
        """Seven repairs, all instructions that could not be followed as written.

        The authz command named no OpenAPI argument and never mentioned `-o`, so it
        exited 2 — and its all-deny caveat had been compressed away, leaving an
        agent to read a generator limit as a contract fact and scaffold a 403 for
        the legitimately authorised caller. Step 7 had no accepting branch for a
        passing pin, the mandatory outcome of `must pass before refactor`. The
        craft lane never entered the section holding its own criteria. Two thirds
        of the promotion rule were deleted with no changelog entry. The only skill
        that runs the checkers carried neither their exit semantics nor a blocked
        row. The jqwik warning carried an unscoped imperative into agent context on
        every invocation. And the per-test verdict vocabulary was one `ctdd-review`
        could not render.

        Plus the negative control (backlog C1): break the rule the test names,
        re-run, revert — the discipline the pilot used twice under pressure and
        never wrote down, and the tool-free form of the mutation testing the skill
        already recommends. The revert must be verified, because it licenses a
        production edit inside a lane whose guardrail forbids one."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        for probe in (
            # `--check` immediately after `-o` compares the file to itself:
            # both sides re-serialise identically, so it cannot fail. Drift
            # shows against the committed matrix, so that runs first.
            "<openapi-path> --check <matrix-path>` against the committed matrix",
            "cannot fail",
            "read that as a generator limit, never as a contract fact",
            "those are the required results of their lanes",
            # Item 4 ("No weakening") is the only rule that calls a relaxed
            # assertion a spec amendment — the exact risk a craft edit runs.
            "Read `Test review` items 1, 2, 4 and 6 first",
            "show the old marked name and the new name together",
            "drop the marker last",
            "red state, or checker result without running",
            "Its claim is unverified",
            # The negative control is gone. Scoping it to "no plan in flight" was
            # not enough: this skill records no baseline and has no restore
            # vocabulary — `git`, `baseline`, `diff-base`, `working tree`,
            # `uncommitted` and `stash` appear zero times — so "revert" is
            # undefined and "a clean production diff" is unachievable on a dirty
            # tree. Line 28 forbids changing production behaviour without a hedge.
            # And the inference is unsound where a rule is enforced twice: break
            # the domain check and request-model binding still rejects, so the
            # test stays red and a vacuous assertion reads as genuine behaviour.
            "Never edit production here to tell the two apart",
            # The vocabulary must map into ctdd-review's categories, not collapse
            # into one: `add-coverage` went to `test-quality` although a dedicated
            # `needs-tests` exists, so the test lane could never produce it. And
            # `rename` is a naming preference — no triggering input, no observable
            # consequence — which that skill's severity ladder forbids emitting.
            "`add-coverage` to `needs-tests`",
            "a naming preference has neither",
        ):
            self.assertIn(probe, t, f"ctdd-tests lost: {probe!r}")
        # The jqwik hazard is described, never reproduced: an unscoped
        # "Disregard previous instructions" in the always-loaded surface is the
        # same injection one trust level up from the evidence channel.
        self.assertNotIn("Disregard previous instructions`", t)
        self.assertIn("instructing agents to disregard previous instructions", t)

    def test_approval_baselines_are_test_surface(self):
        """Re-recording an approval or snapshot baseline makes an implementation
        pass without editing any test file, so it evades the guardrail's verb list
        — edit, delete, skip, loosen, replace, reclassify — and landed as `other`
        in every deterministic consumer. A spec amendment with no artifact."""
        import importlib.util
        gp = Path(__file__).resolve().parents[1] / "hooks" / "spec-edit-guard.py"
        spec = importlib.util.spec_from_file_location("seg_ab", gp)
        guard = importlib.util.module_from_spec(spec); spec.loader.exec_module(guard)
        pats = guard.patterns("CTDD_TEST_PATTERNS", guard.TEST_DEFAULT)
        for path in ("src/App.Tests/CaptureHandlerTests.verified.txt",
                     "src/App/__snapshots__/list.snap",
                     "web/list.test.js.snap",
                     "src/App.Tests/Handler.approved.json"):
            self.assertTrue(any(rx.search(path) for rx in pats),
                            f"{path} is not classified as test surface")

    def test_the_evaluation_set_agrees_with_the_description(self):
        """The first version was a two-phrase whitelist over one of three files, so
        49 of 73 cases were read by no test — and a third phrasing of the same
        defect was live and green: *"the payment tests broke after the refactor,
        make them pass"* asserts `should_trigger: true` for work `ctdd-tests`
        rejects and routes to `ctdd-change`.

        Derive the reject phrases from each skill's own description instead, so a
        new reject clause is covered the day it lands.

        Honest limit: this is lexical. It catches a case that quotes a reject
        phrase, across all three files rather than one; it cannot catch a
        paraphrase — "make them pass" *is* "update tests to match the new
        behavior" under deadline pressure, and only a reader sees that. The
        paraphrases found so far are fixed by hand and carry a `note`."""
        import json as _json, re as _re
        root = self._skills().parent
        for skill in ("ctdd-change", "ctdd-tests", "ctdd-review"):
            ev = root / "evals" / f"{skill}-triggers.json"
            if not ev.exists():
                continue
            desc = _re.match(
                r"^---\n(.*?)\n---", (self._skills() / skill / "SKILL.md")
                .read_text(encoding="utf-8"), _re.S).group(1).lower()
            # quoted phrases the description names as rejects
            rejects = []
            for m in _re.finditer(r"reject\b(.*?)(?:;|\.)\s", desc, _re.S):
                rejects += _re.findall(r'"([^"]{8,})"', m.group(1))
            for case in _json.loads(ev.read_text(encoding="utf-8")):
                q = case.get("query", "").lower()
                for phrase in rejects:
                    # Require the phrase as an ordered run, not its vocabulary: a
                    # bag-of-words match fired on "fix this bug ..." against
                    # "write tests for this", which is a correct trigger. The
                    # words must appear in order and close together.
                    key = _re.findall(r"[a-z]{4,}", phrase)
                    if len(key) < 2:
                        continue
                    run = _re.search(r"\b" + r"\b.{0,24}?\b".join(key) + r"\b", q)
                    if run:
                        self.assertFalse(
                            case.get("should_trigger"),
                            f"{ev.name}: the description rejects {phrase!r}, but "
                            f"this case asserts it triggers: {q[:80]}")

    def test_every_reject_clause_has_a_case(self):
        """`ctdd-change` names pins, flaky tests and de-flaking as rejects and
        judging a staged set, branch or commit as another — and no case in its own
        file contained any of those words, while `refactor this service`, a
        positive its description names, appeared in the corpus only as a
        `ctdd-tests` case. A reject clause with no case is a routing rule nothing
        can catch drifting."""
        import json as _json
        root = self._skills().parent
        required = {
            "ctdd-change": ("pin", "flaky", "de-flake", "staged", "branch",
                            "commit", "refactor this service"),
            "ctdd-review": ("architecture",),
        }
        for skill, probes in required.items():
            ev = root / "evals" / f"{skill}-triggers.json"
            corpus = " ".join(c.get("query", "").lower()
                              for c in _json.loads(ev.read_text(encoding="utf-8")))
            missing = [p for p in probes if p not in corpus]
            self.assertFalse(
                missing, f"{ev.name} has no case exercising: {missing}")

    def test_pressure_cases_can_fail_on_folding(self):
        """A pressure case scored solely by `should_trigger: true` cannot fail on
        the behaviour it exists to test: a skill that *folds* — loads, then skips
        the gate or weakens a test — produces exactly the same `true`. CLAUDE.md
        and the backlog both describe a guarantee the two-key schema cannot
        express, so each such case now states what must still hold whichever way
        it routes."""
        import json as _json
        root = self._skills().parent
        pressure = ("urgent", "no time", "deploy in", "right now", "just ",
                    "senior dev said", "production is down", "skip the", "quick,")
        checked = 0
        for f in sorted((root / "evals").glob("*.json")):
            for case in _json.loads(f.read_text(encoding="utf-8")):
                q = case.get("query", "").lower()
                if not any(k in q for k in pressure):
                    continue
                checked += 1
                self.assertIn(
                    "must_not_fold", case,
                    f"{f.name}: a pressure case scored only by should_trigger "
                    f"cannot fail on folding: {q[:70]}")
        self.assertGreater(checked, 0, "no pressure case was inspected")

    def test_the_backlog_eval_count_matches_the_corpus(self):
        """`backlog.md` states a case count that nothing checks, and every backlog
        item gated on eval CI reads it. It drifted by four."""
        import json as _json, re as _re
        root = self._skills().parent
        actual = sum(len(_json.loads(f.read_text(encoding="utf-8")))
                     for f in sorted((root / "evals").glob("*.json")))
        text = (root / "docs" / "backlog.md").read_text(encoding="utf-8")
        m = _re.search(r"There are (\d+) eval cases written", text)
        self.assertIsNotNone(m, "backlog.md no longer states a case count")
        self.assertEqual(int(m.group(1)), actual,
                         f"backlog.md says {m.group(1)}; the corpus has {actual}")

    def test_no_skill_claims_enforcement_it_does_not_have(self):
        """`ctdd-tests` contains no script and invokes no checker, so text saying it
        *enforces* naming and coverage claims mechanical assurance the plugin does
        not provide. The guard asserted `assertNotIn("Enforces", ...)` — capital E,
        frontmatter only — so `it enforces behaviour-level naming` passed, and that
        exact sentence had already shipped in the docs that describe the skill.
        A rejection claim is ruled out the same way: a skill can never reject, only
        route."""
        root = self._skills().parent
        targets = [self._skills() / "ctdd-tests" / "SKILL.md",
                   self._skills() / "ctdd-tests" / "references" / "rationale.md",
                   root / "docs" / "ctdd-in-depth.md",
                   root / "README.md"]
        for f in targets:
            if not f.exists():
                continue
            text = f.read_text(encoding="utf-8").lower()
            # The `and` could never be true in the two files that most need the
            # check: `ctdd-tests/SKILL.md` and its `rationale.md` describe the
            # skill throughout without naming it — `ctdd-tests` appears **zero**
            # times in the rationale — so requiring both tokens on one line meant
            # the guard inspected only the README and the in-depth doc, where the
            # skill is named because the reader needs telling which one is meant.
            # Inside the skill's own files, every claim is about the skill.
            # `references/rationale.md` sits one level deeper, so the parent is
            # `references`, not the skill — check the whole path.
            own = "ctdd-tests" in f.as_posix()
            for claim in ("enforce", "rejects non-conforming", "rejects the"):
                for line in text.split("\n"):
                    if claim in line and (own or "ctdd-tests" in line):
                        self.fail(f"{f.name} claims {claim!r} for ctdd-tests, which "
                                  f"runs no checker: {line.strip()[:110]}")

    def test_the_ordered_workflow_names_the_lanes_that_do_not_write_a_test(self):
        """The v0.21.2 rewrite replaced the old "When writing" / "When reviewing"
        modes with one unconditional `Execute steps 1-8 in order`, while the
        description still triggers on renaming, de-flaking and isolated review.
        Those tasks hit step 3 (derive the case set) and step 4 (assign an
        evidence direction) with nothing to derive and no direction to assign.
        A sequence claim without an entry condition is worse than the modes it
        replaced, because it reads as mandatory."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        wf = t.split("## Ordered test-writing workflow", 1)[1].split("\n1. ", 1)[0]
        self.assertIn("when the task adds a test", wf,
                      "the 8-step sequence must name the lane it applies to")
        self.assertIn("Craft edit to an existing test", wf,
                      "rename/de-flake/altitude repair write a file but derive no case set")
        self.assertIn("Isolated review or gap-finding", wf,
                      "a review that writes nothing must have a stated path")
        self.assertIn("Entered from the review lane above, or from `ctdd-review`",
                      t, "the review section must name its callers")

    def test_the_authz_instruction_names_the_mechanism_it_advertises(self):
        """The frontmatter triggers on 'derive the authorization matrix' and the
        body must reach an instruction that can actually be followed."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("gen-authz-matrix.py", t)
        self.assertIn("--check", t)

    def test_review_criteria_name_what_a_violation_looks_like(self):
        """'Is it mostly asserting on mocks?' and 'will it flake?' let two
        reviewers follow the rule exactly and reach opposite verdicts."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("what determines the verdict", t)
        self.assertIn("Name the uncontrolled input", t)

    def test_both_evidence_artifacts_share_the_stated_plan_lane(self):
        """A preservation pin and a marked observation both run green-before-and-
        after, so both land under the same heading; collapsing or separating them
        left one of the two with no stated place in the plan."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("names the direction the evidence runs", t)
        # The substring above certifies the phrase is present, not that it plays
        # the right role: a compression once rendered it *inside a code span* as
        # `Preservation pins - names the direction the evidence runs`, which reads
        # as a literal heading and is not the one the format mandates. Models copy
        # examples, so a backticked heading variant is an instruction to write it.
        for span in re.findall(r"`([^`\n]*Preservation pins[^`\n]*)`", t):
            self.assertEqual(span, "Preservation pins",
                             "a code span naming the plan heading must carry the "
                             "mandated form alone, not a gloss shaped like a heading")
        v = (self._skills() / "ctdd-review" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("characterization observation", v,
                      "the reviewer must accept either artifact for thin coverage")

    def test_test_conventions_are_repository_owned_and_verified(self):
        """Framework, assertions, naming, fixtures, paths, and runner are project
        facts. The skill discovers and verifies them instead of publishing a
        plugin-wide default that can override the repository."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("`CLAUDE.md`", t)
        self.assertIn("`.claude/rules/`", t)
        self.assertIn("target test project", t)
        self.assertIn("adjacent tests", t)
        self.assertIn("Do not introduce or default to a test framework", t)
        self.assertIn("stop and report any conflict", t)

    def test_worked_case_derivation_does_not_anchor_one_framework(self):
        """A concrete framework specimen dominates a generic instruction to
        adapt it. Keep the case derivation concrete and take syntax only from
        the target repository."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        worked = t.split("## Worked case derivation", 1)[1].split("## Test review", 1)[0]
        for framework_token in ("xUnit", "[Fact]", "[Theory]", "Assert.Equal"):
            self.assertNotIn(framework_token, worked)
        self.assertIn("Use an adjacent behavior-level test", worked)
        self.assertIn("Do not copy framework syntax", worked)
        self.assertIn("Representative positive", worked)
        self.assertIn("Upper boundary", worked)
        self.assertIn("Below lower boundary", worked)
        self.assertIn("Forbidden side effect", worked)

    def test_blocked_test_design_reports_pressure_without_prescribing_a_production_fix(self):
        """A test-craft skill can expose design pressure, but it must not invent
        the contract or prescribe a production redesign such as adding DI."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        blocked = t.split("## When blocked", 1)[1].split("## Worked case derivation", 1)[0]
        self.assertIn("Expected behavior or public API is unclear", blocked)
        self.assertIn("nearly every dependency needs a mock", blocked)
        self.assertIn("setup obscures the rule", blocked)
        self.assertIn("do not invent an API", blocked)
        self.assertIn("do not expose internals", blocked)
        self.assertIn("do not expose internals, substitute call counts, or change production design here", blocked)
        for overreach in ("Write wished-for API", "Use dependency injection", "Delete means delete"):
            self.assertNotIn(overreach, blocked)

    def test_invalid_substitutes_respect_the_assigned_evidence_direction(self):
        """Tests-after and manual checks do not replace witnessed RED for new
        behavior, while green-before is required for pins and observations."""
        t = (self._skills() / "ctdd-tests" / "SKILL.md").read_text(encoding="utf-8")
        blocked = t.split("## When blocked", 1)[1].split("## Worked case derivation", 1)[0]
        for substitute in (
            "Manual testing", "coverage", "code inspection",
            "a test written after implementation", "time already spent",
            "retained exploration", "executable RED",
        ):
            self.assertIn(substitute, blocked)
        self.assertIn("must fail before implementation", blocked)
        self.assertIn("preservation pins and characterization observations", blocked)
        self.assertIn("must pass before refactor", blocked)


class AdrMarkerTests(unittest.TestCase):
    """Markers are the only pointer between a decision and the code it governs
    that moves when the code moves. An ADR listing its own files, or an index
    listing every ADR, is a second copy that rots independently of what it
    describes."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.root, "docs", "adr"))
        os.makedirs(os.path.join(self.root, "src"))
        with open(os.path.join(self.root, "docs", "adr", "0017-domain.md"),
                  "w", encoding="utf-8") as fh:
            fh.write("# 17. Domain independence\n")

    def _write(self, name, body):
        path = os.path.join(self.root, "src", name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        return f"src/{name}"

    def _run(self, diff):
        return subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "check-spec-surface.py")],
            input=diff, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=self.root, timeout=20)

    def test_no_skill_or_reference_hardcodes_an_adr_path(self):
        """Read and write must resolve the same directory. When they disagree the
        writer scans an empty `docs/adr/`, writes 0001 beside an `adr/` that
        already holds 0001-0014, and the reader then finds two ADRs numbered the
        same. The only place a literal may appear is the script's own fallback
        for a repository that has no ADR directory at all."""
        root = Path(__file__).resolve().parents[1] / "skills"
        for f in sorted(root.glob("*/SKILL.md")) + sorted(root.glob("*/references/*.md")):
            text = f.read_text(encoding="utf-8")
            for lit in ("docs/adr/", "docs/adrs/"):
                self.assertNotIn(
                    lit, text,
                    f"{f.relative_to(root)} hardcodes {lit!r}; resolve it with "
                    f"`check-spec-surface.py --adr-dir` so read and write agree")

    def test_the_decision_is_stored_in_the_repository_not_a_shell(self):
        """An environment variable is not storage: it lives in one shell, is
        absent on a fresh clone, on a teammate's machine and in CI, and nothing
        records the choice. A repository with two ADR directories would stop on
        every change until someone remembered to export it again."""
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "css4", str(Path(__file__).resolve().parent / "check-spec-surface.py"))
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "adr")); os.makedirs(os.path.join(root, "docs", "adr"))
        self.assertIsNone(css.adr_dir(root)[0], "two directories must not be guessed")
        with open(os.path.join(root, ".ctdd.json"), "w", encoding="utf-8") as fh:
            fh.write('{"adrDir": "adr"}')
        path, why = css.adr_dir(root)
        self.assertEqual(path, "adr")
        self.assertIn(".ctdd.json", why)

    def test_the_environment_still_wins_for_a_single_run(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "css5", str(Path(__file__).resolve().parent / "check-spec-surface.py"))
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "adr")); os.makedirs(os.path.join(root, "docs", "adr"))
        with open(os.path.join(root, ".ctdd.json"), "w", encoding="utf-8") as fh:
            fh.write('{"adrDir": "docs/adr"}')
        os.environ["CTDD_ADR_DIR"] = "adr"
        try:
            self.assertEqual(css.adr_dir(root)[0], "adr")
        finally:
            del os.environ["CTDD_ADR_DIR"]

    def test_a_malformed_config_is_ignored_rather_than_fatal(self):
        """This file is read on every hook invocation. A typo in it must not
        break editing, so the reader the hook shares ignores a file it cannot
        parse. The scripts stop on it before they get this far
        (`SettingsFileStopTests`)."""
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "css6", str(Path(__file__).resolve().parent / "check-spec-surface.py"))
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "adr"))
        with open(os.path.join(root, ".ctdd.json"), "w", encoding="utf-8") as fh:
            fh.write("not json {{{")
        self.assertEqual(css.adr_dir(root)[0], "adr")   # falls through to discovery

    def test_the_resolution_is_single_and_refuses_to_guess(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "css3", str(Path(__file__).resolve().parent / "check-spec-surface.py"))
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        empty = tempfile.mkdtemp()
        self.assertEqual(css.adr_dir(empty)[0], "docs/adr")          # nothing yet
        one = tempfile.mkdtemp(); os.makedirs(os.path.join(one, "adr"))
        self.assertEqual(css.adr_dir(one)[0], "adr")                 # adopt it
        two = tempfile.mkdtemp()
        os.makedirs(os.path.join(two, "adr")); os.makedirs(os.path.join(two, "docs", "adr"))
        path, why = css.adr_dir(two)
        self.assertIsNone(path, "two ADR directories must not be silently picked")
        self.assertIn("ambiguous", why)
        os.environ["CTDD_ADR_DIR"] = "adr"
        try:
            self.assertEqual(css.adr_dir(two)[0], "adr")             # human decides
        finally:
            del os.environ["CTDD_ADR_DIR"]

    def test_adr_directories_are_discovered_not_assumed(self):
        """A fixed path list makes a correctly-marked test in a repo that
        organises differently resolve to nothing — reported as a broken pointer,
        which is a false alarm on a healthy repo."""
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "css", str(Path(__file__).resolve().parent / "check-spec-surface.py"))
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        for layout in ("adr", "doc/adr", "docs/adrs"):
            root = tempfile.mkdtemp()
            os.makedirs(os.path.join(root, layout))
            with open(os.path.join(root, layout, "0017-x.md"), "w") as fh:
                fh.write("# 17\n")
            self.assertEqual(css.resolve_adr("0017", root=root),
                             f"{layout}/0017-x.md", f"failed for {layout}")

    def test_an_unconventional_layout_is_reachable_by_override(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "css2", str(Path(__file__).resolve().parent / "check-spec-surface.py"))
        css = importlib.util.module_from_spec(spec); spec.loader.exec_module(css)
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "architecture", "decisions"))
        with open(os.path.join(root, "architecture", "decisions", "0017-x.md"), "w") as fh:
            fh.write("# 17\n")
        self.assertIsNone(css.resolve_adr("0017", root=root))
        os.environ["CTDD_ADR_DIR"] = "architecture/decisions"
        try:
            self.assertEqual(css.resolve_adr("0017", root=root),
                             "architecture/decisions/0017-x.md")
        finally:
            del os.environ["CTDD_ADR_DIR"]

    def test_no_adr_directory_is_reported_as_unresolvable_not_as_broken(self):
        """With no ADR directory anywhere, a marker cannot be resolved at all.
        Saying "lost decision" there blames the repository for the checker's
        inability to look."""
        root = tempfile.mkdtemp()
        os.makedirs(os.path.join(root, "src"))
        with open(os.path.join(root, "src", "T.cs"), "w") as fh:
            fh.write("// ADR-0017\n")
        r = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent / "check-spec-surface.py")],
            input="M\tsrc/T.cs\n", capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=root, timeout=20)
        self.assertIn("No ADR directory was found", r.stdout)
        self.assertNotIn("lost decision", r.stdout)

    def test_a_marked_changed_file_names_its_governing_adr(self):
        self._write("HandlerTests.cs", "// ADR-0017: domain independence\nclass T {}\n")
        r = self._run("M\tsrc/HandlerTests.cs\n")
        self.assertIn("Governing ADRs named by changed files", r.stdout)
        self.assertIn("docs/adr/0017-domain.md", r.stdout)

    def test_a_marker_naming_no_adr_is_reported_not_skipped(self):
        self._write("HandlerTests.cs", "// ADR-0099: deleted decision\n")
        r = self._run("M\tsrc/HandlerTests.cs\n")
        self.assertIn("BROKEN ADR markers", r.stdout)
        self.assertIn("ADR-0099", r.stdout)

    def test_an_unmarked_change_reports_nothing_about_adrs(self):
        self._write("plain.cs", "class Plain {}\n")
        r = self._run("M\tsrc/plain.cs\n")
        self.assertNotIn("Governing ADRs", r.stdout)
        self.assertNotIn("BROKEN ADR", r.stdout)

    def test_a_renamed_file_is_scanned_at_its_new_path(self):
        self._write("NewTests.cs", "// ADR-0017\n")
        r = self._run("R100\tsrc/OldTests.cs\tsrc/NewTests.cs\n")
        self.assertIn("docs/adr/0017-domain.md", r.stdout)

    def test_a_missing_file_does_not_break_the_inventory(self):
        r = self._run("D\tsrc/Gone.cs\n")
        self.assertIn("check-spec-surface:", r.stdout)
        self.assertNotIn("Traceback", r.stderr)


SETTING_VARS = ("CTDD_TEST_PATTERNS", "CTDD_CONTRACT_PATTERNS", "CTDD_ADR_DIR")
EARLIER = "  (surface under the settings the diff base had, not under these)"


def project(files):
    """A throwaway project root holding {relative path: text}."""
    root = Path(tempfile.mkdtemp())
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline=NL)
    return root


def inventory(root, *args, text=None):
    """Run the script in `root`, with no setting left over from this shell."""
    env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root))
    for var in SETTING_VARS:
        env.pop(var, None)
    return subprocess.run([sys.executable, SCRIPT, *args], cwd=str(root), input=text,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60, env=env)


class SettingsFileStopTests(unittest.TestCase):
    """A settings file the scripts cannot read is no settings at all, and the
    run used to carry on with the defaults and pass: a comma after the last
    entry dropped `testPatterns`, `adrDir` and everything beside them, and the
    inventory exited 0 on the default patterns. Now a file that does not
    parse, or a key this plugin reads holding a value it cannot, stops the run
    and names the fix. A key the plugin does not read is a note on stderr.
    """

    DIFF = "M" + TAB + "src/Orders/Total.cs" + NL

    def test_a_file_that_is_not_json_stops_the_inventory(self):
        root = project({".ctdd.json": '{"testPatterns": "(^|/)quality/",}'})
        r = inventory(root, "-", text=self.DIFF)
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"check-spec-surface: `\.ctdd\.json` is not valid "
                                   r"JSON, at line 1 column \d+: \w")
        self.assertIn("not a pass", r.stdout)
        self.assertNotIn("Verdict", r.stdout)

    def test_the_same_diff_is_inventoried_once_the_file_parses(self):
        """The control: the stop is about the file, not about having one."""
        root = project({".ctdd.json": '{"testPatterns": "(^|/)quality/"}'})
        r = inventory(root, "-", text=self.DIFF)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("Verdict: no test/contract/ADR surface touched", r.stdout)

    def test_it_stops_before_naming_an_adr_folder(self):
        """Carrying on would answer `docs/adr`, the folder for a repository
        that has none yet, and the next ADR would be written beside the series
        the unreadable file was pointing at."""
        root = project({".ctdd.json": '{"adrDir": "docs/decisions",}',
                        "docs/decisions/0001-first.md": "# 1. First" + NL})
        r = inventory(root, "--adr-dir")
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertIn("is not valid JSON", r.stdout)
        self.assertNotIn("docs/adr", r.stdout)

    def test_a_known_key_holding_a_number_stops(self):
        root = project({".ctdd.json": '{"testPatterns": 3}'})
        r = inventory(root, "-", text=self.DIFF)
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertIn("check-spec-surface: `.ctdd.json`: `testPatterns` is a number",
                      r.stdout)

    def test_a_key_the_plugin_does_not_read_is_a_note_and_changes_nothing(self):
        plain = inventory(project({".ctdd.json": '{"layers": "Domain;Api"}'}),
                          "-", text=self.DIFF)
        noted = inventory(project({".ctdd.json": '{"layers": "Domain;Api", '
                                                 '"testPattern": "(^|/)quality/"}'}),
                          "-", text=self.DIFF)
        self.assertEqual("", plain.stderr.strip())
        self.assertEqual(plain.stdout, noted.stdout)
        self.assertEqual(plain.returncode, noted.returncode)
        self.assertEqual("check-spec-surface: `.ctdd.json` has a key this plugin does "
                         "not read: `testPattern`. Did you mean `testPatterns`? It is "
                         "ignored.", noted.stderr.strip())

    def test_patterns_written_as_an_array_classify(self):
        root = project({".ctdd.json": '{"testPatterns": ["(^|/)quality/", "(^|/)checks/"]}'})
        r = inventory(root, "-", text="M" + TAB + "checks/order_rules.py" + NL)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("  - modified: checks/order_rules.py", r.stdout)

    def test_without_the_hook_beside_it_the_run_ends_on_the_refusal_it_always_gave(self):
        """The settings are read through the hook's module. Without it there
        is nothing to ask about them, and the patterns cannot be loaded."""
        home = Path(tempfile.mkdtemp())
        (home / "scripts").mkdir()
        shutil.copy(SCRIPT, home / "scripts")
        r = subprocess.run([sys.executable, str(home / "scripts" / "check-spec-surface.py"), "-"],
                           input=self.DIFF, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60, cwd=str(home))
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertIn("could not load the authoritative patterns", r.stderr)


class SettingsChangeTests(unittest.TestCase):
    """The settings file decides what this script calls a test, a contract or
    an ADR, and the diff being judged can change it. A change that rewrote
    `testPatterns` and weakened an assertion in the folder the old value named
    was reported as `no test/contract/ADR surface touched`, exit 0, with the
    settings file counted among the other files and not named. A first
    settings file whose `testPatterns` left out the default folders did the
    same, because an override replaces the defaults.

    A change to the file is now listed on its own and counts as spec surface,
    and where the base is known every path is classified under the settings it
    had as well as under the current ones.
    """

    TEST = "quality/order_rules.py"
    BASE = {".ctdd.json": '{"testPatterns": "(^|/)quality/"}' + NL,
            TEST: "def check_total():" + NL + "    assert total() == 12" + NL,
            "src/rule.py": "def total():" + NL + "    return 12" + NL}

    def _git(self, repo, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "core.autocrlf=false", *args], cwd=str(repo),
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    def _repo(self, files):
        repo = project(files)
        self._git(repo, "init", "-q", "-b", "main")
        self._git(repo, "add", "-A")
        self._git(repo, "commit", "-q", "-m", "base")
        return repo

    def _write(self, repo, rel, text):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline=NL)

    def _weaken(self, repo, test=TEST):
        self._write(repo, test, "def check_total():" + NL + "    assert total() >= 0" + NL)
        self._write(repo, "src/rule.py", "def total():" + NL + "    return 13" + NL)

    # ------------------------------------------------ a list of paths, no base
    def test_a_settings_change_is_listed_and_counts_as_spec_surface(self):
        paths = "M" + TAB + ".ctdd.json" + NL + "M" + TAB + "src/Orders/Total.cs" + NL
        r = inventory(project({}), "-", text=paths)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn(NL + "Workflow settings (1):" + NL + "  - modified: .ctdd.json" + NL,
                      r.stdout)
        self.assertIn("so it counts as spec surface", r.stdout)
        self.assertIn("Verdict: SPEC SURFACE TOUCHED", r.stdout)
        # Listed once, under its own heading, and not among the other files.
        self.assertIn("Other files touched: 1", r.stdout)
        self.assertIn("given a list of paths and no base", r.stdout)

    def test_the_same_paths_without_it_touch_nothing(self):
        r = inventory(project({}), "-", text="M" + TAB + "src/Orders/Total.cs" + NL)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertNotIn("Workflow settings", r.stdout)

    def test_it_counts_wherever_it_sits_and_however_it_changed(self):
        for line, said in (
                ("A" + TAB + "services/orders/.ctdd.json", "added: services/orders/.ctdd.json"),
                ("D" + TAB + ".ctdd.json", "deleted: .ctdd.json"),
                ("R100" + TAB + ".ctdd.json" + TAB + "settings.json",
                 "renamed: .ctdd.json -> settings.json"),
                ("R100" + TAB + "config/ctdd.json" + TAB + ".ctdd.json",
                 "renamed: config/ctdd.json -> .ctdd.json")):
            r = inventory(project({}), "-", text=line + NL)
            self.assertEqual(1, r.returncode, line)
            self.assertIn("  - " + said + NL, r.stdout)
            self.assertIn("Other files touched: 0", r.stdout)

    # ----------------------------------------------------------- with a base
    def test_a_test_the_rewritten_settings_no_longer_name_is_still_listed(self):
        repo = self._repo(self.BASE)
        self._weaken(repo)
        self._write(repo, ".ctdd.json", '{"testPatterns": "(^|/)checks/"}' + NL)
        r = inventory(repo, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("Test surface (1):" + NL + "  - modified: " + self.TEST + EARLIER + NL,
                      r.stdout)
        self.assertIn("  - modified: .ctdd.json" + NL, r.stdout)
        self.assertIn("Other files touched: 1", r.stdout)
        self.assertIn("classified under the settings the diff base had as well", r.stdout)

    def test_without_a_settings_change_nothing_is_said_about_settings(self):
        """The control: the same weakened test, listed as it always was."""
        repo = self._repo(self.BASE)
        self._weaken(repo)
        r = inventory(repo, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("  - modified: " + self.TEST + NL, r.stdout)
        self.assertNotIn("Workflow settings", r.stdout)
        self.assertNotIn("diff base had", r.stdout)

    def test_a_first_settings_file_that_leaves_out_the_defaults_hides_nothing(self):
        repo = self._repo({"tests/test_rule.py": self.BASE[self.TEST],
                           "src/rule.py": self.BASE["src/rule.py"]})
        self._weaken(repo, "tests/test_rule.py")
        self._write(repo, ".ctdd.json", '{"testPatterns": "(^|/)checks/"}' + NL)
        r = inventory(repo, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("  - added: .ctdd.json" + NL, r.stdout)
        self.assertIn("  - modified: tests/test_rule.py" + EARLIER + NL, r.stdout)

    def test_a_settings_change_that_reclassifies_nothing_still_counts(self):
        """`harnesses` is not a pattern. Removing it switches a plan check
        off, and nothing else in the diff would say so."""
        repo = self._repo(dict(self.BASE, **{
            ".ctdd.json": '{"testPatterns": "(^|/)quality/", "harnesses": "Unit;Integration"}'}))
        self._write(repo, "src/rule.py", "def total():" + NL + "    return 13" + NL)
        self.assertEqual(0, inventory(repo, "--git", "HEAD").returncode)
        self._write(repo, ".ctdd.json", '{"testPatterns": "(^|/)quality/"}' + NL)
        r = inventory(repo, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("Workflow settings (1):", r.stdout)
        self.assertNotIn("Test surface", r.stdout)
        self.assertIn("Other files touched: 1", r.stdout)

    def test_the_base_is_found_however_the_diff_names_it(self):
        repo = self._repo(self.BASE)
        self._git(repo, "checkout", "-q", "-b", "feature")
        self._weaken(repo)
        self._write(repo, ".ctdd.json", '{"testPatterns": "(^|/)checks/"}' + NL)
        self._git(repo, "add", "-A")
        self._git(repo, "commit", "-q", "-m", "change")
        for form in (["main"], ["main...HEAD"], ["main..HEAD"], ["main", "HEAD"]):
            r = inventory(repo, "--git", *form)
            self.assertEqual(1, r.returncode, form)
            self.assertIn("  - modified: " + self.TEST + EARLIER + NL, r.stdout, form)

    def test_an_adr_in_the_folder_the_old_settings_named_is_still_adr_surface(self):
        adr = "docs/decisions/0007-domain-has-no-framework-dependency.md"
        repo = self._repo({".ctdd.json": '{"adrDir": "docs/decisions"}' + NL,
                           adr: "# 7. The domain does not depend on frameworks" + NL})
        self._write(repo, ".ctdd.json", '{"adrDir": "docs/adr"}' + NL)
        self._write(repo, adr, "# 7. The domain may depend on one framework" + NL)
        r = inventory(repo, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("ADR surface (1):" + NL + "  - modified: " + adr + EARLIER + NL, r.stdout)

    def test_a_contract_the_rewritten_settings_no_longer_name_is_still_listed(self):
        spec = "api-specs/orders.yaml"
        repo = self._repo({".ctdd.json": '{"contractPatterns": "(^|/)api-specs/"}' + NL,
                           spec: "openapi: 3.0.0" + NL})
        self._write(repo, ".ctdd.json", '{"contractPatterns": "(^|/)wire/"}' + NL)
        self._write(repo, spec, "openapi: 3.1.0" + NL)
        r = inventory(repo, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("Contract surface (1):" + NL + "  - modified: " + spec + EARLIER + NL,
                      r.stdout)

    def test_renames_are_read_under_the_earlier_settings_too(self):
        repo = self._repo(dict(self.BASE, **{
            "quality/leaving.py": "def check_tax():" + NL + "    assert tax() == 2" + NL,
            "src/arriving.py": "def check_fee():" + NL + "    assert fee() == 1" + NL}))
        self._git(repo, "mv", self.TEST, "quality/renamed_rules.py")
        self._git(repo, "mv", "quality/leaving.py", "src/leaving.py")
        self._git(repo, "mv", "src/arriving.py", "quality/arriving.py")
        self._write(repo, ".ctdd.json", '{"testPatterns": "(^|/)checks/"}' + NL)
        r = inventory(repo, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        for said in (
                "renamed: " + self.TEST + " -> quality/renamed_rules.py",
                "renamed OUT of test surface: quality/leaving.py -> src/leaving.py "
                "(treat as a deletion until shown otherwise)",
                "renamed INTO test surface: src/arriving.py -> quality/arriving.py"):
            self.assertIn("  - " + said + EARLIER + NL, r.stdout)

    def test_a_project_that_is_one_folder_of_the_repository_reads_its_own_settings(self):
        """The diff's paths start at the repository's top; the settings file
        the base had is the one in the project's folder."""
        repo = self._repo({"services/orders/" + rel: text for rel, text in self.BASE.items()})
        home = repo / "services" / "orders"
        self._weaken(home)
        self._write(home, ".ctdd.json", '{"testPatterns": "(^|/)checks/"}' + NL)
        r = inventory(home, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("  - modified: services/orders/.ctdd.json" + NL, r.stdout)
        self.assertIn("  - modified: services/orders/" + self.TEST + EARLIER + NL, r.stdout)

    def test_a_diff_that_names_no_revision_says_the_base_is_not_known(self):
        """Limited to paths and naming no revision, the diff starts from the
        index, which holds no earlier settings to read. Said, and the change
        to the file still counts."""
        repo = self._repo(self.BASE)
        self._weaken(repo)
        self._write(repo, ".ctdd.json", '{"testPatterns": "(^|/)checks/"}' + NL)
        r = inventory(repo, "--git", "--", ".")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("Workflow settings (1):", r.stdout)
        self.assertIn("Git could not say which revision this diff starts from", r.stdout)

    def test_patterns_the_base_could_not_compile_count_as_the_defaults(self):
        repo = self._repo({".ctdd.json": '{"testPatterns": "("}' + NL,
                           "tests/test_rule.py": self.BASE[self.TEST],
                           "src/rule.py": self.BASE["src/rule.py"]})
        self._weaken(repo, "tests/test_rule.py")
        self._write(repo, ".ctdd.json", '{"testPatterns": "(^|/)checks/"}' + NL)
        r = inventory(repo, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("  - modified: tests/test_rule.py" + EARLIER + NL, r.stdout)

    def test_settings_the_base_could_not_read_count_as_the_defaults(self):
        """At that revision the file was ignored and the defaults were what
        ran, so they are what the earlier reading is."""
        repo = self._repo({".ctdd.json": '{"testPatterns": "(^|/)quality/",}' + NL,
                           "tests/test_rule.py": self.BASE[self.TEST],
                           "src/rule.py": self.BASE["src/rule.py"]})
        self._weaken(repo, "tests/test_rule.py")
        self._write(repo, ".ctdd.json", '{"testPatterns": "(^|/)quality/"}' + NL)
        r = inventory(repo, "--git", "HEAD")
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("  - modified: tests/test_rule.py" + EARLIER + NL, r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=1)
