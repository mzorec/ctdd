# Working on the CTDD plugin

This repo *is* the CTDD Claude Code plugin. This file is for an agent doing meta-work **on the plugin** — editing skills, scripts, hooks, docs — not for using CTDD on a service. (Using CTDD is what the skills themselves do; the method is in `docs/ctdd-in-practice.md` and `docs/ctdd-in-depth.md`.)

## What this is

A skills-based plugin that brings Contract- and Test-Driven Development to backend work: four skills (`ctdd-change`, `ctdd-tests`, `ctdd-review`, `ctdd-routing`), three hooks (one on, two opt-in), and seven deterministic Python scripts. The skills route and instruct; the scripts are the only mechanical enforcement; CI (a README recipe) is where "when run" becomes "always run." A skill can never *reject* — it can only route. Keep that boundary in mind when someone asks the plugin to "enforce" something.

## Layout

- `skills/{ctdd-change,ctdd-tests,ctdd-review,ctdd-routing}/SKILL.md` — the four skills. `ctdd-change` owns the change workflow and the plan gate; `ctdd-tests` owns test craft; `ctdd-review` owns spec-level review; `ctdd-routing` decides which of the three owns a piece of work, and which companion skills from other plugins are superseded. It writes nothing itself.
- `scripts/` — `check-spec-surface.py` (diff → tests/contracts/ADRs inventory), `check-plan.py` (plan linter + `--diff` trivial-vs-surface cross-check + `--next`, where a change stands from the files beside its plan, + `--as-built`, the block that says how a phase or a change was built, + `--cases`, what a plan's tests cover, step by step of its flow), `gen-authz-matrix.py` (OpenAPI → authz matrix), `check-redstate.py` (verifies named new tests were observed failing before implementation), `check-adr-drift.py` (ADRs whose last `ADR-NNNN` marker a diff removes), `gen-baseline.py` (emits step 0's diff base, refusing when the base is not ours to pick), `check-breaks.py` (once a change is green, applies the agent's list of one-line breaks to the working tree one at a time, puts each file back, and records which tests notice; `--verify` only reads). Each has a `test_*.py` beside it.
- `hooks/spec-edit-guard.py` (+ `test_`, `hooks.json.example`) — advisory PreToolUse reminder on spec-surface edits.
- `hooks/ctdd-resume.py` (+ `test_`) — SessionStart note after a compaction or a resume: the plan, the evidence on disk, the next step from `check-plan.py --next`, and to invoke `ctdd-change` again as `resume <plan-path>`. It ships enabled in `hooks/hooks.json`; the spec-edit guard stays opt-in (its entries are merged from `hooks.json.example`). The plugin is installed from this checkout as a directory marketplace, so any edit to `hooks/hooks.json` goes live in every new session that has the plugin on, pilot sessions included: what it registers is the owner's decision.
- `hooks/ctdd-continue.py` (+ `test_`) — Stop hook that sends an agent back to work when it ends a turn inside an approved change with nothing owed to the human. It blocks only after the human's go-ahead, and only when `stop` from `check-plan.py`'s `next_step()` is `none`. Opt-in, through the `Stop` entry of `hooks.json.example`. What counts as the human's word was taken from real transcripts (a queued message, a refusal, an answer to a question tool): count the shapes again before changing it.
- `evals/*.json` — trigger cases per skill (incl. pressure scenarios).
- `docs/` — `ctdd-in-practice.md` (first-timers), `ctdd-in-depth.md` (rationale + status pin), `backlog.md` (deferred ideas + triggers).
- `.claude-plugin/{plugin.json,marketplace.json}` — manifest + marketplace entry.

## Non-negotiable rules for changing this repo

**1. Behavior changes ship with tests in the same commit.** This is a hard-learned rule: a `check-plan.py` regex fix once broke a fixture silently because the change had no test. Any edit to a script's behavior updates or adds cases in its `test_*.py`. Run `python3 -m pytest scripts/ hooks/ -q` — it must stay green (currently **1,150 passing, 1 skipped** across the seven script suites and the three hook suites; count by running them, not by grepping `def test_`). `pytest` is not installed on the pilot machine — `python -m unittest scripts.test_<name>` runs each suite there.

**2. One definition of "spec surface."** `check-spec-surface.py` holds the test/contract/ADR patterns. `check-plan.py` and the hook import or mirror that one definition (env overrides included) — never fork a second copy. If you touch the patterns, touch them there.

**3. Skill prose changes need the human's approval — stop and ask.** The scarce resource is the agent's *attention across rules*, not word count. Before adding or rewording anything in a `SKILL.md` or a reference, say what it displaces, what it costs against the body and route budgets, and what evidence demanded it — then wait. The bar to argue is "a real-use finding demanded it", not "a review suggested it"; reviews are an exhausted source, and three rounds re-proposed each other's rejections. Prefer script-side, reference-side, or a displacement (delete instruction X, replace with mechanical check Y). Where the only honest resolution is a human decision, say so rather than resolving it quietly — a budget guard firing is not permission to drop the cheapest item and call it a displacement. Project-specific framework syntax and conventions belong to the target repository's applicable `CLAUDE.md` / `.claude/rules/`, project configuration, and adjacent tests; keep skill examples framework-neutral unless a CTDD-specific mechanism requires exact syntax.

**4. Deterministic > prompted.** If a check can live in a script (mechanical, testable) instead of skill prose (attention-costly, unenforceable), it goes in the script. The skills point at the scripts; they don't reimplement them.

**5. Grep exact anchors before editing docs.** `docs/ctdd-in-depth.md` is edited between sessions and its wording drifts. Before any `str_replace`, grep the current exact string — do not edit from memory. Verify all anchors across all target files *before* writing any; apply atomically or abort.

**6. This repo is public — never name a client project in it.** The changelog, `docs/pilot-findings.md`, and every doc are MIT-licensed and headed for GitHub. Findings come from real client work, so anonymise as you write: no employer or client names, no service/solution/database/schema names, no domain nouns that identify a sector, no real class, test, or identifier names, no absolute paths, no commit hashes, and no third-party vendor names that would fingerprint the stack. Describe the *shape* — "a list endpoint", "a hand-written projection replaced by a generated one", "a status-filter rule" — which is what makes a finding portable to another reader anyway. If a lesson cannot survive anonymisation, it is a project note, not a finding, and it does not belong here.

**7. Honesty tags are load-bearing.** Unbuilt mechanisms are tagged `(Proposed — not yet built.)`. Rejected ideas are recorded *with their reason* (changelog + `backlog.md` table) so a future round argues with the reasoning instead of re-litigating. Never quietly upgrade a proposal to shipped, or a rejection to open.

**8. A guard can pass without guarding.** Three in this repo did: a loop over lines containing a term that no longer appeared anywhere, a path pattern that matched zero references once the paths were normalised, and a substring assertion that stayed true while the sentence it checked inverted its meaning. After writing or changing a guard, delete the rule it covers and confirm it fails. If it doesn't, it is documentation with a `test_` prefix.

**9. When a budget guard fires, displace or decide — never shave, and never resolve it alone.** Trimming sentences until the number passes breaks the rules the survival probes protect and hides the decision. Move something out, or move the limit and record the reason in the guard beside the number. **Check what the number is first:** the compaction reserve is early warning — the survival probes are the real constraint — and the route ratchet was set to wherever the content happened to be, not derived from anything. If the fire forces dropping something the human asked for, say so and let them choose; deleting the cheapest item is not a resolution.

**10. A repair pass is where the next defects come from.** Several defects in recent releases were introduced by the fixes for the previous review, and two by the budget work that followed them. Re-run and re-read after a repair; don't trust a pass because it was corrective.

## Versioning & release

- **Version bumps only on runtime changes** (skills, scripts, hooks). Docs-only changes collect under `## Unreleased` in `CHANGELOG.md` and fold into the next runtime release. The rationale's status pin dates every doc change already.
- On a runtime release: bump `.claude-plugin/plugin.json`, add a dated CHANGELOG entry — **lead with what changed**, then at most one sentence of what it replaced; reasoning belongs in `docs/pilot-findings.md`, and rejections are recorded with their reason, re-pin `docs/ctdd-in-depth.md` ("This appendix describes plugin **vX.Y.Z**…") and re-measure the sizes/eval-counts in that pin if they changed.
- Validate before packaging: pytest green; every `SKILL.md` frontmatter parses as YAML; every JSON manifest/eval parses; in-depth heading anchors resolve. Clean `__pycache__`/`.pytest_cache`. Exclude them from any zip.

## The standing priority

Runtime changes wait for **pilot data** and for the human's explicit go-ahead — real changes run through the loop on a real service, with pre-registered criteria and an annoyance journal. The grade is B+, capped by *Evidence: Incomplete*, and only the pilot moves it. So: the highest-value change to this repo is usually **no change** — resist polishing. A runtime edit is justified when a real-use finding demands it (v0.8.0's file-backed plan output was the first such: the plan gate was too dense to review in a terminal). Backlog items are gated on their named triggers in `docs/backlog.md`; don't build one because it's cheap — build it because the pilot asked.

## Scripts note

Plain Python 3, no deps except PyYAML (`gen-authz-matrix.py` only). On Windows the docs say `python3`; use `python`/`py` or alias it. `.gitattributes` pins LF — keep it, or shebang'd scripts break on CRLF checkouts.

## Owner requests

A plain directive from the repository owner is `pilot intent` — see the owner's override in `docs/backlog.md`. Build it, record it intent-born with the reason, question only its shape, and counsel in one line beside the work.
