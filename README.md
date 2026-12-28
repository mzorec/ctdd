# CTDD, Contract- and Test-Driven Development

A Claude Code plugin for backend work. It keeps an AI coding agent honest about *what a service is supposed to do* by treating your API contract and your behaviour tests as the specification: the thing the agent reads before it writes code, and the thing you review after.

The idea in one line: stop maintaining a separate technical spec that quietly goes out of date, and let the contract and the tests carry the technical spec instead. They can still be wrong about intent — that is the method's central weakness and it is discussed at length in the rationale — but once they are enforced they cannot *silently* disagree with the implementation they cover. A prose spec can.

If you want the reasoning behind that before you trust it, read [`docs/ctdd-in-depth.md`](docs/ctdd-in-depth.md). If you just want to feel what a change looks like, read [`docs/ctdd-in-practice.md`](docs/ctdd-in-practice.md). This file is the operating manual: what the plugin does, how to install it, and how to wire it into CI.

## What using it actually looks like

You ask for a change in plain language:

> "Add partial capture to the payments service, allow capturing less than the authorized amount."

Instead of writing code straight away, the agent stops and hands you a plan. The plan leads with the one thing that isn't routine about this change (what surprised it, or what it refuses to guess at) and then lists what it found: the existing behaviour (cited to real files and test names), the tests it intends to write, the contract change with backward-compatibility flagged, and any questions only you can answer. On a change that alters a flow, each step that changes is followed by what the tests already covered there and what the new ones add, in plain words, so that you can see what is missing. You read it, resolve the questions, and approve.

Only then does it write the tests, apply the contract change, and implement until both are green. It finishes by showing you the tests and the contract diff and asking you to review *those* as the spec for the change, because under CTDD, that is the spec.

When it stops after a phase of a larger plan, and again when it hands the change over, it also tells you how it built it: one bullet per area, then the judgment calls it took where the plan left the choice open, each with the other way and what follows from it. The calls are numbered across the whole change, so you can answer "3 is wrong". The blocks are kept beside the plan as `<name>.as-built.md`.

That pause before coding is the **first** guard, not the only one: it catches a wrong *direction* while the misunderstanding is still a sentence in a plan rather than something already in the code. It cannot catch a wrong *encoding* — a plan whose test names are right while the assertion bodies underneath encode the wrong rule — because at plan time those bodies do not exist yet. Reviewing the tests as the spec, and the hold-out, are what cover that half.

Reviewing someone else's change works the same way from the other side:

> "Review this PR before I merge it."

The reviewer skill reads the diff spec-first: a changed test is a changed requirement, a contract diff is a boundary change, new behaviour needs a test, and so on. It returns findings with an overall verdict.

## Install

The plugin installs from any marketplace that lists it: a marketplace is just a git repo with a `.claude-plugin/marketplace.json` at its root.

From the published repo:

```
/plugin marketplace add mzorec/ctdd
/plugin install ctdd
/reload-plugins
```

From a local clone, point the marketplace at the checkout directory instead:

```
/plugin marketplace add /path/to/ctdd
/plugin install ctdd
```

The three skills load automatically and need nothing beyond Claude Code. The hooks and the CI scripts need Python 3 (see [Requirements](#requirements)).

You can also skip the plugin entirely and copy `skills/*` into a project's `.claude/skills/`, or into `~/.claude/skills/` to have them everywhere.

### Requirements

- Claude Code with plugin support.
- The three skills need nothing else.
- The hooks and the CI scripts need a Python 3 launcher on your `PATH`. The resume hook is on as soon as the plugin is; where no launcher works it says nothing, and the skills run without it. On Linux that's `python3`; on Windows it's usually `python` or `py`, and you'll need to adjust the commands accordingly. The only third-party dependency is PyYAML, and only for the authz-matrix script.

A word of warning on that last point: if a CTDD script ever seems to do nothing, check that `python3` actually resolves to a working interpreter. On Windows, `python3` sometimes resolves to a Store shortcut that prints a message and exits without running anything, which looks like success and isn't. The skills fall back to following the plan by hand when Python is missing, but the *deterministic* checks only run when a real Python 3 is on the path.

## The three skills

The plugin is three skills that trigger on natural phrasing. You don't invoke them by name; you describe what you want and the right one fires.

**`ctdd-change`** drives a backend change. You say "implement this endpoint" or "add this field," and it reads the existing contract and the relevant tests, then produces the pre-coding plan described above and waits for your approval before writing anything. It scales its ceremony to the risk: a genuinely trivial change gets a one-line declaration you can veto, while a change touching money or auth gets a hold-out decision and an architecture-decision record. Crucially, if a change would alter what an existing test asserts, that's routed to you as a reviewed spec change, never a silent test edit.

**`ctdd-tests`** writes and reviews tests as the spec. It derives behaviour-level names (so tests read as requirements, not as descriptions of the current implementation), flags brittle tests that will break on a harmless refactor, and adds property-based tests for the invariants that matter, idempotency, ordering, validation, state-machine rules. It never changes a requirement on its own; anything that would touch an asserted expectation goes back through `ctdd-change`.

**`ctdd-review`** is the reviewer's side. Given a finished diff, it runs a checklist spec-first: changed or deleted tests are changed requirements, contract diffs are boundary changes, thin coverage on a risky change escalates the severity, and a missing hold-out record on a **load-bearing** diff is a finding rather than a pass — load-bearing meaning money, authorization, state machines, or externally consumed boundary semantics, which is a different axis from implementation risk. A payment amendment is routinely normal-risk and still load-bearing.

They hand off to each other (`ctdd-change` calls `ctdd-tests` for the test-writing, `ctdd-review` calls it for the test portion of a diff) and `ctdd-tests` also stands alone when you just need to write or review tests.

If a skill doesn't fire when you expect, or fires too eagerly, edit the `description` at the top of its `SKILL.md`; nothing about the workflow depends on the wording. The `evals/` folder has trigger test cases per skill so you can tune a description against examples rather than by feel.

### Who owns which artifact

| Artifact / activity | `ctdd-change` | `ctdd-tests` | `ctdd-review` |
|---|---|---|---|
| Design plan (brief why) | writes | | |
| ADR (structural decisions, standalone requests) | writes | | checks it exists |
| API contract (OpenAPI / protobuf / AsyncAPI) | writes | | checks compatibility |
| Consumer contract (Pact) | writes | | checks it exists |
| Implementation plan (pre-coding gate) | writes | | checks diff against it |
| Hold-out decision & record | requires + records | | missing record is a finding |
| Behaviour-level tests | delegates | owns the craft | |
| Characterization tests (`currently_*`) | delegates | owns | flags when missing |
| Property tests / mutation testing | delegates | owns | |
| NFR budgets & authz matrix | plan states them | proposes the checks | absence is a finding |
| Reviewing existing tests | | owns | delegates |
| Pre-merge review of a whole change | | | owns |

## Where plans go

When `ctdd-change` produces a plan, it writes it to `docs/plans/<name>.md` and gives you a pointer plus a short summary in chat. It writes to a file on purpose: a chat window is a bad place to read and annotate a plan, and an editor with folding and syntax highlighting is a good one. Filenames are `<TICKET>-<slug>` when you have a ticket and `<date>-<slug>` otherwise, kebab-case, so the folder reads as a timeline.

**Whether you commit `docs/plans/` is your call**, and the two choices give you different things. Committed, each plan becomes part of the change's history, PR-linked context for reviewers, and a record of *why* a change was made that outlives the diff. In a regulated shop that's the raw material an audit trail draws on. Git-ignored, the plan is scratch: useful for this one review, then gone.

Either way, one thing holds by design: **a plan is never maintained after its change ships.** It's a decision record for a single change, not a living document, and nothing updates it when the code later moves on. That's deliberate: the executable artifacts are the spec, and the plan is disposable input to them. It must never become a second source of truth competing with the tests and the contract.

### A note on plan mode

On a high-risk change you'll often be in Claude Code's plan mode, which makes the gate mechanical: nothing touches a file until you approve. The plan still lives in `docs/plans/<name>.md`; plan mode's own prompt is a pointer to that file plus the summary, not a second copy.

The two responses mean different things, and it's worth being clear about them. **Approving** means "the plan is right, implement it": it's the go signal. **Declining** means "the plan's content is wrong, revise it." If the plan is right but you're simply not ready to start, that's still an approve-then-review flow; declining repeatedly to mean "not yet" just leaves the session stuck and the agent idle.

One catch worth knowing: the plan file has to be written *before* the agent enters plan mode, because plan mode restricts writes to its own scratch file. The skill handles this, but if you ever see a plan land somewhere outside your repo, that's the cause.

## Honest about what's enforced

This matters, so it gets said plainly: almost everything in this plugin is *prompted*, not enforced. A skill is prose a model chooses to follow. It is not a gate, and a model under pressure can drift from it.

Seven pieces are actually deterministic:

- **the spec-edit hook**, when a team enables it, and even then it's advisory, not blocking;
- **`check-plan.py`**, checks a plan for missing sections, and given a diff, mechanically contradicts a "trivial" claim when the diff actually touched tests, contracts or the settings file;
- **`check-spec-surface.py`**, lists exactly which tests, contracts, and ADRs a diff touches, including the renames and deletions the hook can't see;
- **`gen-authz-matrix.py`**, derives an authorization matrix from the OpenAPI contract, and with `--check`, fails CI when a new endpoint ships without its rows;
- **`check-redstate.py`**, verifies from a captured test run that new tests were seen failing before implementation (or with `--expect-pass`, that preservation tests were seen passing);
- **`check-breaks.py`**, on a risky change or when the human asks at the gate, breaks each line the change wrote, one at a time, and records which tests notice; a break none notices gets a test, unless the plan's `Known gaps` already says that it goes untested;
- **the test suites** that pin all of the above.

The only genuinely *blocking* gate in the whole workflow is Claude Code's plan mode, and that's provided by the host, not this plugin.

There's one honest gap in that list. `check-plan.py` and `check-spec-surface.py` run in CI (see the recipe below), but `check-redstate.py` doesn't: a red-state log belongs to one specific change, and CI can't generically know which log goes with the diff in front of it. So red state is deterministic *when you run it* and reviewed at the gate, but it isn't enforced by the pipeline the way the surface checks are. Closing that properly would need the plan to name its own evidence files, which isn't built yet.

## The spec-edit hook (optional, off by default)

The plugin ships three hooks. The resume note, described further down in this section, is on. The other two are **not active when you install**: the spec-edit hook (`hooks/spec-edit-guard.py`), described here, and the continue hook, described at the end of this section. The skills are the product; the spec-edit hook is an opt-in backstop for teams that want a mechanical reminder that doesn't depend on a skill staying in the model's attention over a long session. It stays dormant until you turn it on, so a company-wide install never interrupts a colleague who didn't ask for it.

When enabled, it does two things. When an existing test file is modified, it injects a reminder that a changed test is a changed spec, say which requirement changed and why, because a test weakened to make failing code pass is a spec regression. When a contract file is touched, it injects a boundary-change reminder to state backward compatibility. Creating a *new* test file stays silent; only modifying an existing one fires.

To enable it for your team, add the `PostToolUse` and `PreToolUse` entries of `hooks/hooks.json.example` to `hooks/hooks.json`, beside the resume note's `SessionStart` entry that already ships there, and run `/reload-plugins`. Copying the example over `hooks/hooks.json` would switch the resume note off.

That works from a clone. **For a marketplace install it does not**, and the reason is worth knowing: the plugin lives under `~/.claude/plugins/cache/<version>/`, a fresh directory per version whose predecessor is reclaimed some days after an update — so a file you copy there is both awkward to find and temporary. Either keep a clone for the teams that want the hook, or **merge the `hooks` key from `hooks.json.example` into your project's `.claude/settings.json`** and point it at the plugin's script with `${CLAUDE_PLUGIN_ROOT}`. A standalone `.claude/hooks.json` is not a location Claude Code reads — hooks load from `~/.claude/settings.json`, `.claude/settings.json`, `.claude/settings.local.json`, a plugin's own `hooks/hooks.json`, and skill or subagent frontmatter, and nowhere else, so a file copied there yields a hook that silently never runs. Whether `${CLAUDE_PLUGIN_ROOT}` expands inside project settings is not documented either way: check that the hook fires once before relying on it.

Because it fires on every matching edit, consider narrowing it first, contract files only is a good default, since they're higher-stakes and edited far less often than tests. You tune detection with semicolon-separated regexes, matched case-insensitively against the path:

```
CTDD_TEST_PATTERNS="(^|/)quality/;\.robot$"
CTDD_CONTRACT_PATTERNS="(^|/)api-specs/"
```

An override *replaces* the defaults, so include the originals if you want both. SOAP shops will want `CTDD_CONTRACT_PATTERNS="\.wsdl$;\.xsd$"`.

### Settings that should outlive a shell

An environment variable is set in one shell. It is absent on a fresh clone, on a teammate's machine, and in CI — so a decision made once has to be remade every session, and the plugin quietly falls back in between. Put settings that describe the *repository* in a `.ctdd.json` at its root and commit it:

```json
{
  "adrDir": "adr",
  "planDir": "docs/plans",
  "testPatterns": "(^|/)quality/;\\.robot$",
  "contractPatterns": "(^|/)api-specs/",
  "layers": "Domain;Application;Infrastructure.Persistence;Infrastructure;Api",
  "harnesses": "UnitTests;IntegrationTests"
}
```

`layers` lists the repository's layers lowest first, as they appear in project and folder names. With it set, `check-plan.py` checks that every new-behavior test sits at the layer of the production file that turns it green — a test one layer above pays for a boundary it does not assert. Without it the check still requires each test to be claimed, by exact name, in an `Implementation slices` `turns green:` clause, and prints the test/owner table without judging placement.

`harnesses` lists the kinds of test project lightest first, as they appear in project and folder names. A layer often has two, and the layer check reads them as one place. With `harnesses` set, the same table shows the harness beside the layer, and a new-behavior test in a heavier harness must say what it needs from it, on a `- needs:` line under the test, wherever a lighter project of the same layer sits on disk beside the test's own. Without that line `check-plan.py` exits 1 and prints the line to add, and the reason is printed at the gate, where the human judges it. A layer with one test project is not asked, and neither is a test that sits where a plan already approved had it. Without the setting nothing changes.

Environment variables still win when set, for a single deliberate run. Everything else reads the file. A list can be written either way: as one string with `;` between entries, as above, or as a JSON array, `"harnesses": ["UnitTests", "IntegrationTests"]`.

A file written slightly wrong used to switch checks off without a word, so the scripts stop on one. `check-plan.py`, `check-spec-surface.py` and `check-adr-drift.py` exit 2 and say what to fix when the file is not valid JSON, where a comma after the last entry is the usual cause, or when a key they read holds a value they cannot read. A key the plugin does not read is named on stderr, with the key it resembles when there is one, and ignored. The hook is the exception: it runs on every edit, so it reads what it can and stays silent, because a typo in this file must not break editing.

A change to the file is reported too, because it decides what the checks read. `check-spec-surface.py` lists it under `Workflow settings` and counts it as spec surface. With `--git <base>` it classifies every path under the settings the base had as well as the current ones, so rewriting `testPatterns` cannot take a changed test out of the inventory. `check-plan.py --diff` refuses a trivial claim over a diff that changes the file.

`adrDir` matters most. The plugin finds ADR directories by the `adr`/`adrs` convention, and both **reads** markers from and **writes** new ADRs into the one it resolves. `check-adr-drift.py` reads the setting too: the folder it names is where that script finds an ADR's status, and its files are not scanned as code that still carries a marker. A repository holding both `adr/` and `docs/adr/` is ambiguous: rather than guess, `check-spec-surface.py --adr-dir` stops and asks you to declare it, because writing into the wrong one restarts the numbering beside an existing series.

Two limits worth knowing. Edits made through Bash (`sed -i`, heredocs, `patch`, `git apply`) never reach the hook: it covers the Edit/Write lane only, deliberately, because scanning Bash command strings would false-fire on every test *run*. And a plugin update may replace the plugin directory, so re-check that your copied `hooks.json` survived after an upgrade.

To turn it back off, remove those two entries from `hooks/hooks.json` and `/reload-plugins`.

### After a compaction or a resume: the resume note (on by default)

A long change outlives its context. When Claude Code compacts a conversation it re-attaches the skills it still knows were invoked, and that is not always all of them: a session that was resumed loses, at its next compaction, the skills it invoked before the resume. In one real change two compactions each brought back `ctdd-tests` and not `ctdd-change`, and what followed ran from the summary. The red pause came out without its content, no verification was saved, and step 9 never ran.

`hooks/ctdd-resume.py` is a `SessionStart` hook for the `compact` and `resume` sources, registered in the plugin's own `hooks/hooks.json`, so it runs wherever the plugin is enabled. After a compaction or a resume it finds the plan the session's tools named last, asks `check-plan.py --next` where that change stands, and adds a short note of at most 1,500 characters to the context: the plan, its approved revision, the evidence on disk, the next step, and to invoke `ctdd-change` again, as `resume <plan-path>`, before anything else. `ctdd-change` invoked that way enters at the step `--next` names instead of step 0. The resume is where the loss is decided, so the note comes then too: a skill invoked again after a resume survives the next compaction. A file in the plan folder counts as a plan when it holds three of the sections `check-plan.py` requires, so a spec kept beside the plans is not resumed; when the last tool call to name a file in the plan folder, or a call sent with it, names one that is not a plan, no note is added.

It reads and never writes. It says nothing unless `ctdd-change` ran in the session, and nothing when the change is done or when something it needs cannot be read. Its command tries `py -3` and then `python3`, and says nothing if neither runs, so the same line serves Windows with Git Bash, Linux and macOS. To turn it off, remove its `SessionStart` entry from `hooks/hooks.json` and `/reload-plugins`.

You can ask the same question by hand at any point of a change:

```
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-plan.py" docs/plans/<name>.md --next
```

It prints one `Evidence:` line and one `Next:` line, read from the plan, its approval log and the files steps 7 to 9 save beside it: the pin and red-state logs, the pre-implementation diff, `## Intended change`, the release of the pause and of each phase that the agent records in the approval log, the verification, the pins re-run after the change, and the review packet. It runs no test and writes nothing. Step 8 is entered on what it says.

A release line quotes the human's message as the agent wrote it down, so `--next` reports a release as recorded, not as verified, the same trust an approval record carries. It says the same of the verification log: the tick means the file is there, and the line adds that nobody read it. A packet that names an earlier approved revision than the plan's is not the hand-over of the plan as it stands, so a finished change whose amendment was approved reads as open again.

What was checked and what was not: the hook was run by Claude Code itself after a real `/compact` and after a real resume, on one CLI version on Windows with Git Bash. It has not been run on Linux or macOS, or on a Windows machine without Git Bash, where the command's shell syntax would not parse.

### Between the stops: the continue hook (off by default)

A change made with ctdd stops for the human at a short list of moments: the gate, the red pause and the checkpoints of a phased plan, an amendment, a question or a finding, and the hold-out. Nothing held an agent to that list. An agent that ends its turn anywhere else has stopped for nothing, and the change then waits until someone looks.

`hooks/ctdd-continue.py` is a `Stop` hook. When a turn ends it finds the plan the session's tools named last, as the resume hook does, and asks `check-plan.py` where that change stands. It blocks the stop, and names the next step, only when all of this holds: the last thing you gave the session was a go-ahead, the agent then edited or ran something, its last message asks nothing and names no finding, the plan is approved at its current revision, and the files say the next step is the agent's own. The agent goes on, or asks what it needs to ask and stops again.

Your last word decides. A go-ahead is an approval, a release or a "continue": short, in English, and with nothing in it that holds the agent back. After anything else the hook says nothing, so "commit and stop there for today", a side task, a question of yours, a tool call you refused or an interruption all leave the stop alone. A message you type while the agent is working counts as your last word, and so does your answer to a question it asked through the question tool.

It reads and never writes, and when in doubt it lets the stop stand. It also says nothing when a stop hook already continued this turn, in plan mode, while a background task or a scheduled wake-up is pending, when `ctdd-change` did not run in the session or no plan is found, and when the change is waiting at one of its stops. It never approves anything and never answers a question, and a second attempt to stop always succeeds.

To enable it, add the `Stop` entry of `hooks/hooks.json.example` to `hooks/hooks.json` and run `/reload-plugins`. `hooks/hooks.windows.json.example` has the same entry with the `py -3` launcher. It is independent of the spec-edit hook's two entries, so take either or both. To turn it off, remove the entry.

Its limits. Under a phased plan it says nothing from the release of the pause until the verification is saved, because the files beside the plan cannot tell a finished phase from the middle of one. It says nothing when your go-ahead was a resume through a slash command, or the choice of an option whose label does not read as assent. And it finds no plan when the session's shell has moved into a subfolder of the project.

What was checked is narrow. Claude Code itself ran the hook in real sessions, on one CLI version on Windows with Git Bash, each against a synthetic approved plan. After "go on", the model ran a command and stopped: the hook's block reached the model, the turn continued, and the next stop passed. After "run it and stop there for today", and with "stop there" typed while the model was working, the hook said nothing. Its other decisions are covered by its tests. It has not yet run inside a real change, nor on Linux or macOS.

The first version of this hook, in 0.61.0, blocked after any turn that had done work, whatever you had said. Do not enable that one: take the hook from 0.61.1 or later.

## Hold-out acceptance tests

For load-bearing changes, money, auth, state machines, boundary semantics, the plan carries a mandatory **hold-out** decision, and `ctdd-review` treats a missing record as a finding regardless of whether the change's implementation risk is normal or high.

Be clear about the division of labour here, because it's easy to get wrong. The skill can *require the decision and record it*. It **cannot seal anything**: an instruction can't guarantee the agent never sees a file sitting in its own workspace. Sealing is CI's job: keep the one to three human-written acceptance tests in a branch or repo the agent's session never reads, and run them once, after the visible suite is green. A hold-out the agent could read is just another visible test, and proves nothing about independence.

Use a trait or category, `[Trait("ctdd", "hold-out")]`, `[Category("HoldOut")]`, but *only* as the selector CI uses to pick the sealed set from its separate location. Don't turn it into an in-repo path like `tests/HoldOut/<ticket>/`: a well-known folder in the working repo makes hold-outs *more* discoverable to the agent while labelling them sealed, which is worse than not pretending.

## CI recipe (GitLab)

The scripts only bind when something runs them; CI is where "when run" becomes "always." A minimal merge-request pipeline:

Installing the plugin puts the scripts in Claude Code's plugin directory on a developer's machine, **not** in your application repository — so CI has to fetch them, pinned to a version, and must never run whatever happens to sit at `scripts/` in the project being checked:

```yaml
variables:
  CTDD_VERSION: "<latest-release-tag>"   # e.g. v0.16.1 — a literal here goes stale every release     # pin it; an unpinned checker is a moving gate

.ctdd-tools: &ctdd-tools
  - git clone --depth 1 --branch "$CTDD_VERSION" https://github.com/mzorec/ctdd.git .ctdd
  # keep the clone out of the surface inventory: without this the plugin's own
  # tests report as your changed spec surface, and a verdict that over-reports
  # trains the reader to ignore it, which is the same outcome as under-reporting
  - grep -qxF '.ctdd/' .gitignore 2>/dev/null || echo '.ctdd/' >> .gitignore

ctdd:spec-surface:
  stage: test
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
  script:
    - *ctdd-tools
    - git fetch origin $CI_MERGE_REQUEST_TARGET_BRANCH_NAME
    - git diff --name-status -M "origin/$CI_MERGE_REQUEST_TARGET_BRANCH_NAME...HEAD" > surface.txt
    # Inventory is attention, not error — print it loudly, never fail on it:
    - python3 .ctdd/scripts/check-spec-surface.py surface.txt || echo "SPEC SURFACE TOUCHED — review changed tests as changed requirements"
    # If you adopted the generated authz matrix: fail when the contract
    # gained an endpoint with no matrix rows (regenerate + review as a spec change):
    - python3 .ctdd/scripts/gen-authz-matrix.py openapi/payments.yaml --check tests/authz-matrix.json
    # The gate: the MR description carries one pointer line —
    #   CTDD-Plan: docs/plans/PAY-123-partial-capture.md
    # — and CI resolves and validates THAT file, so CI, the reviewer, and the
    # skill all read the same plan. A 'trivial' claim is declared visibly in the
    # description and mechanically contradicted if the diff moved spec surface.
    - echo "$CI_MERGE_REQUEST_DESCRIPTION" | python3 .ctdd/scripts/check-plan.py - --from-description --diff surface.txt

ctdd:hold-out:
  stage: hold-out            # a stage AFTER the normal test stage is green
  rules:
    - if: $CI_MERGE_REQUEST_LABELS =~ /load-bearing/
  script:
    # Sealed tests live where the agent's session cannot read them — a
    # separate repo or branch, cloned only here. The trait is CI's selector:
    - git clone --depth 1 "$CTDD_HOLDOUT_REPO_URL" holdout
    - dotnet test holdout --filter "ctdd=hold-out"   # adjust to your runner
```

Adapt the filter syntax and stage names to your stack. The shape is what matters: the surface inventory is always printed, the plan lint is the failing gate, and hold-outs run from outside the working tree only after the visible suite is green.

The `--from-description` mode resolves the `CTDD-Plan:` pointer and validates the plan file, which CI can only do if `docs/plans/` is committed. If your team git-ignores plans instead, drop the pointer and paste the plan into the MR description, CI then validates that copy, at the cost of the copy being able to drift from what the reviewer reads. Committing the plans is what keeps one artifact authoritative from the skill that writes it, through the MR that points at it, to the review and CI that read it.

## Co-installing with Superpowers

Superpowers and CTDD make the same bet, discipline as plain text, at different altitudes. Superpowers governs the *loop* (brainstorming, task plans, red/green, subagent dispatch); CTDD governs the *spec* (what tests mean, who may change them, where the contract and hold-outs sit). They compose well, with one collision: both want to own the plan for "build something," and Superpowers' session-start bootstrap tends to win by going first, so you'd get its execution-focused task-list plan instead of the CTDD intent-for-a-human plan, and `check-plan.py` will correctly reject the former as the wrong format.

The fix is one adjudication note in the project's `CLAUDE.md`:

```markdown
## CTDD owns backend-change planning
For any change to a backend service's behaviour, contract, or tests, the
ctdd-change skill owns the plan gate and its plan format. Superpowers'
brainstorming applies upstream, when intent is genuinely fuzzy (greenfield
ideation feeding the business spec). Its execution-level skills (worktrees,
systematic-debugging, subagent dispatch) apply inside ctdd-change's
implementation step. Never substitute a task-list plan for the CTDD plan.
```

Everything else in Superpowers coexists freely, worktrees, debugging discipline, and fresh-context subagents all serve the implementation step well.

## Adopting CTDD from zero

The method is cheap only if the artifacts already exist. If they don't, adopt in this order, each rung pays for itself before the next:

1. **Behaviour-level test naming.** Costs nothing but discipline, and it's what makes the suite readable as a spec at all.
2. **Contract validation in CI.** Validate requests and responses against the OpenAPI or protobuf definition, so the contract stops being prose in a YAML file.
3. **The spec-edit hook, contract-only at minimum.** The one mechanical reminder; enable it and, if test-edit reminders feel noisy, turn `CTDD_TEST_PATTERNS` down and keep the contract branch.
4. **Consumer-driven contracts (Pact).** The moment a second service depends on the first, cross-service drift protection nothing else gives you.
5. **Property-based tests.** Where the real invariants live: money, quotas, idempotency, ordering, state machines.
6. **Mutation testing.** Critical core only, to prove the tests actually protect the rules they cover.

Stop climbing when the next rung costs more than the failures it would prevent. A CRUD service with one consumer may never need rung 6.

## Repository layout

```
ctdd/
├──.claude-plugin/plugin.json
├── README.md                          ← you are here
├── CHANGELOG.md
├── docs/
│   ├── ctdd-in-practice.md            ← the ten-minute introduction
│   ├── ctdd-in-depth.md               ← the full argument: reasoning, weaknesses, prior art
│   └── backlog.md                     ← deferred ideas and the triggers that would justify building them
├── hooks/
│   ├── hooks.json                     ← registers the resume note (on by default)
│   ├── hooks.json.example             ← the two opt-in hooks' entries, to merge into hooks.json (off by default)
│   ├── spec-edit-guard.py             ← the spec-edit reminder
│   ├── test_spec_edit_guard.py        ← its test suite
│   ├── ctdd-resume.py                 ← the note after a compaction or a resume
│   ├── test_ctdd_resume.py            ← its test suite
│   ├── ctdd-continue.py               ← sends an agent back to work between the stops
│   └── test_ctdd_continue.py          ← its test suite
├── scripts/
│   ├── check-plan.py                  ← lints a plan; --diff cross-checks trivial claims; --next says where a change stands; --as-built prints the block that says how it was built; --cases lists what the tests cover, step by step
│   ├── check-spec-surface.py          ← lists which tests/contracts/ADRs a diff touches
│   ├── gen-authz-matrix.py            ← authz matrix from OpenAPI (--check is a CI drift gate)
│   ├── check-redstate.py              ← verifies new tests were seen failing before implementation
│   ├── check-breaks.py                ← breaks each line a change wrote, records which tests notice
│   └── test_*.py                      ← each script's own test suite
├── evals/                             ← trigger test cases, one file per skill
└── skills/
    ├── ctdd-change/
    │   ├── SKILL.md                   ← the change workflow
    │   └── references/adr-template.md ← ADR scaffold
    ├── ctdd-tests/SKILL.md            ← the test craft
    └── ctdd-review/SKILL.md           ← the pre-merge review
```

## What's deliberately not here

Two things are missing on purpose. The customer's **business spec** is external (it's the source of intent this plugin consumes, not something it produces. And there's no long-lived **technical prose spec**, because replacing it with contracts, tests, ADRs, and short disposable plans is the entire idea. (The design plan isn't missing) it's a step inside `ctdd-change`, just too lightweight to be its own skill.)
