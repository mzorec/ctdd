# Implementation plan format

**This plan has two readers.** The summary is for the human at the gate: a few minutes, and a reader who agrees with every recommendation approves from it alone — so it names every decision they might refuse, including the hold-out and anything they must act on. Everything below is for the agent implementing it and for the reader who disagrees: exact names, exact values, exact paths, and no ceiling on how much of that a change needs. Length below the summary is not a fault; a summary that does not stand alone is, and so is a section repeating what another already carries. 
Close the summary with the categorical `Risk:` line: it is form-like, and it is what `check-plan.py` parses to derive the tier.

Load this file only at `SKILL.md` step 5.1.

1. Write the sections below in the displayed order.
2. Replace every placeholder.
3. Use exact repository-relative paths and exact test names.
4. Write an empty mandatory section as `<Section name>: none — <reason>` on the heading line itself, with no bullet under it. A bullet reading `none` is extracted by `check-redstate.py` as a test name and fails the run.
5. Omit only the sections marked conditional.

```markdown
# <Title: what changes, in one plain line>

Business requirement:

Intended behavior: <each thing the service will do differently, in plain words, then what stays as it is. Name no type, method or file.>

<The highest risk and every unresolved decision.>

You can refuse:
1. <a decision the human may refuse>

You act:
1. <something only the human can do; no list when there is nothing>

Risk: <normal | high-risk> · contract: <none | additive | breaking> · ADR: <none | NNNN required> · red pause: <phased | skip> · hold-out: <not required | required: 1-3 sealed tests from human>

BLOCKING - I will not guess
Proceeding unless you object
Decisions confirmed in session (conditional: include only when a BLOCKING question was answered before approval)
Amendments (conditional: include from the first change made after a gate presentation)
Risk level: <normal | high-risk> - <one-line reason>
Existing behavior
Behavior flow (conditional: omitted at the small tier)
Current flow (conditional: with Behavior flow)
Flow after change (conditional: with Behavior flow)
Known gaps (conditional: omitted at the small or medium tier)
Assumptions (conditional: omitted at the small tier)
Uncovered or ambiguous (conditional: omitted at the small tier)
Structure (conditional: omitted at the small tier)
- Types: <new or changed public types and where each lives>.
- Ports: <the abstractions the change crosses, or none touched>.
- Configuration: <bindings, or none>.

New-behavior tests
- `<exact test name>` — <positive | negative | boundary | error path | authorization | side effect | legacy behavior>
  - covers: <the situation, then what happens, in plain words>.
  - flow: <the step of `Flow after change` it covers, or `adjacent`; only with `Behavior flow`>.
  - path: `<path>`.
  - red: <expected pre-implementation failure, or `none at step 7 — <why>; constrained by <slice>`>.
Case coverage not reached (conditional: omitted at the small or medium tier)
Preservation pins
Changed existing assertions (conditional: include only when an existing assertion changes)
Colocated notes (conditional: include only when step 10.2 will write one)

Contract changes (conditional: omitted at the small or medium tier)
NFR budgets (conditional: omitted at the small or medium tier)
ADR draft (conditional: include only when `SKILL.md` step 4.3 fires)
Implementation slices (conditional: omitted at the small tier)
Verification
- invariants: <fast command for the repository's standing rules, or `none — <reason>`>
Hold-out (conditional: omitted at the small tier)
Files likely to change
Residual risk (conditional: omitted at the small tier)
```

Name the plan file `<TICKET>-<kebab-slug>.md`, or `<YYYY-MM-DD>-<kebab-slug>.md` without a ticket.

## Gate-visible sections

The summary, `Proceeding unless you object`, the `Hold-out` block, `Behavior flow`, `Known gaps`, `Assumptions`, `Uncovered or ambiguous` and `Structure` go to `stdout` in full at step 6.1. After an amendment the checker prints only what changed since the revision last approved.

The summary names — one line each, not the sections — every remaining decision the human may refuse: `Business requirement`, `NFR budgets`, `Residual risk`, and an `ADR draft` when one exists. One line, one decision, refusable alone — never lettered groups or paragraphs bundling several. Offer those sections; print them when asked.

## Plan tiers

`check-plan.py` requires a different section set per tier and names the tier it applied on every run. The tier is **derived, never written**: `small` needs `contract: none`, `risk: normal`, `hold-out: not required`, `New-behavior tests: none`, and at least one named test in the other lane; any contract delta, `high-risk`, a required hold-out, or **no named test in either lane** is `large`; everything else is `medium`.

Tiers shrink **documentation**, never **evidence**. Both test headings, the risk line, the verification commands, and the approval gate are required at every tier.

## Field rules

The complete example below is the operative instruction: anything it demonstrates is not restated here. These are the rules an example cannot carry — prohibitions, decisions with more than one branch, and transitions that leave no trace in a finished plan.

1. Use `normal` or `high-risk`; never write `trivial` in a plan.
2. Set `contract: breaking` when an existing route, response shape, request shape, event shape, or error code changes incompatibly.
3. Put each changed existing assertion in `Changed existing assertions` with its old and new forms.
4. Cover every applicable row of **Required case coverage** below, and record every row the change does not reach under `Case coverage not reached` as `<case> — n/a — <reason>`; never leave a row unaddressed.
5. Require a hold-out for money, authorization, state-machine, rounding, inclusivity, timezone, fee-treatment, or other load-bearing boundary semantics.
6. Present a required hold-out as a decision, not a notice: name the 1–3 assertions to write, each an observable input and *which* output to assert — never the value, which the human computes; give `write` and `decline` with their consequences; recommend one with a reason. Contents stay outside the agent-readable tree.
7. Use `result: pending` until the required hold-out runs. Before the packet, replace it with `passed`, `failed`, `declined by human`, or `NOT RUN — <reason>`; `declined by human` is a waiver, not a neutral outcome — record it as one; unavailability is never a decline.
8. When the human declines a required hold-out, at the gate or at step 9.1, record `declined by human` and ask for nothing in its place.
9. Use exact file paths; never write wildcards, directories, `(+ tests)`, `TBD`, or unnamed future files.
10. Pin the tests that already assert a decision recorded by any ADR this change touches.
11. Capture the human's stated direction, not a competing one; a decision handed back unresolved returns to `BLOCKING` with their version as the default. Record every resolved BLOCKING answer under `Decisions confirmed in session` and replace the question with `none — answered before approval`; the answer must be findable without the chat. Re-run the checker after every plan edit; re-present when the answer changes any other presented decision.
12. `Behavior flow` is one numbered walk per touched entry point, no step ceiling; when steps apply only to some inputs, state the condition once before them rather than opening each step with it. Derive `Current flow` from the reading `Existing behavior` cites, never from the implementation; write `Current flow: none — greenfield` after a greenfield step 2. That section owns *where* behavior is pinned, this one owns *what happens*, and `Implementation slices` owns the code delta: name no function or file here, and enumerate no boundary values — the test lanes own those.

13. Set the red pause: `phased` stops after step 7 with the intended changes by phase, and the human says how far to go: one phase, several, or all. It stops again after the last phase they released, with its evidence, while any remain. `skip` implements at once. Draft `phased` when the planned files form more than one phase, otherwise `skip`; the human flips it at the gate. The field is required on the line, and the tier never reads it.
14. Name each pin beside the behavior it protects; say in words when a behavior has none, and say nothing about gaps when every behavior is pinned.
15. After a gate presentation, record every change as one bullet under `Amendments`, giving `Old: …` and `New: …` and quoting the human when they dictated it; the next gate shows that bullet, not the plan.

`ctdd-tests` owns test naming, altitude, assertion form, and what may not be asserted. Do not restate them here.

## Required case coverage

Name the tests here; `ctdd-tests` owns how each one is written.

**Section follows the evidence direction, not the case.** A case this change adds or alters goes under `New-behavior tests`; the same case goes under `Preservation pins` when the change must leave it exactly as it is. The column below names the usual direction — write the other one when this change inverts it, and do not record a case as not reached when it is covered in the other direction.

| Case | Required trigger | Assertion form | Usual section | Plan must name it |
|---|---|---|---|---|
| Positive | The change adds or alters an accepted input | Observable success result | New-behavior | Always |
| Negative | An input the rule must reject | Observable rejection, no state change | New-behavior | Always |
| Boundary | The rule has a minimum, a maximum, or a split | Result at the edge and one step past it, on each edge that exists | New-behavior | When an edge exists |
| Error path | An observable failure, not-found, conflict, or malformed input | Exact contractual code and body, state unchanged | New-behavior | When an error path changes |
| Authorization | The operation is secured | Denied identity observes the contractual denial code | New-behavior | When the route or handler authorizes |
| Side effects | The operation emits, publishes, or writes | Exactly the required effects and none of the forbidden ones | Both | Always |
| Legacy behavior | Existing behavior must survive | Same observable result before and after | Preservation | Always |

Add a row of your own for concurrency, idempotency, duplicate delivery, persistence, serialization, or cancellation when the change touches one.

## Complete example

Request: `Add partial capture to the payments service.`

```markdown
# A merchant may capture less than was authorized

Business requirement: The merchant is allowed one capture below the authorized amount.

Intended behavior:
- A capture is accepted for any amount above zero, up to the authorized amount.
- The payment is then captured, and the rest of the authorization is released.
- Any later capture on that payment is refused.
- Zero, negative and over-authorized amounts stay rejected.

Highest risk: nothing says how long the released remainder stays on hold. It is the BLOCKING question; assumed for now: it releases at once.

You can refuse:
1. Business requirement, as worded above.
2. Gap: `settlement-batch` has no consumer contract.
3. Not reached: authorization.
4. NFR budgets: all unchanged.
5. Residual risk: the expiry path rides on the hold-out.
6. No ADR.

You act:
1. Answer the BLOCKING question.
2. Decide the hold-out: write the 2 sealed tests, or decline.

Risk: normal · contract: additive · ADR: none · red pause: skip · hold-out: required: 2 sealed tests from human

BLOCKING — I will not guess
- What happens to the released authorization remainder? Recommended answer: release it when the original authorization expires.

Proceeding unless you object
1. A partial capture goes through the capture route as it is, with no route of its own. The other way leaves that route's contract untouched and gives clients a second route to call.

Risk level: normal — one service and one additive rule change on a money path.

Existing behavior
One validation rule stands between a capture request and the payment state: the amount must equal the authorized amount exactly, and anything else is rejected with no state change. The contract states it — `payments/contract/openapi.yaml` constrains the amount on `POST /payments/{id}/capture` — and four tests in `tests/payments/CaptureTests.cs` hold it in place: `capture_succeeds_when_amount_equals_authorized_amount` pins the accepted case, and `capture_fails_when_amount_is_zero`, `capture_fails_when_amount_is_negative` and `capture_fails_when_amount_exceeds_authorized_amount` pin the three rejections.

Nothing today releases a remainder, because no capture below the authorized amount can succeed. No test covers that path — it is the one behavior this change touches that has no pin.

Behavior flow
The request is one straight path: validate the amount, move the state, publish the event. The change loosens the validation and adds a guard against capturing the released remainder; the state move and the event are otherwise untouched.
Current flow
1. The merchant calls `POST /payments/{id}/capture` with an amount.
2. The amount is accepted only when it equals the authorized amount exactly; anything else is rejected with no state change.
3. On success the payment moves `AUTHORIZED` to `CAPTURED` and one `PaymentCaptured` is published.
Flow after change
1. (unchanged) The merchant calls `POST /payments/{id}/capture` with an amount.
2. (changed from 2) Any amount in `0 < amount <= authorizedAmount` is now accepted; before, only exact equality was.
3. (changed from 3) On success the remainder is released — its hold lifetime is the BLOCKING question — and the one `PaymentCaptured` now carries both amounts.
4. (new) A later capture, including of the released remainder, returns `409` with no state change and no second event.
Unchanged adjacent paths
- Zero, negative, and over-authorized amounts stay rejected; full capture at the exact amount stays accepted.

Known gaps
- `settlement-batch` has no consumer contract; only `checkout-web` is pinned.

Assumptions
- A successful partial capture moves the payment to `CAPTURED`.
- The released remainder is not re-capturable.

Uncovered or ambiguous
- The released remainder's hold lifetime requires the BLOCKING answer.

Structure
- Types: none new; `CaptureService` gains the released-remainder guard, in `payments/domain`.
- Ports: none touched.
- Configuration: none.

New-behavior tests
- `capture_succeeds_when_amount_is_below_authorized` — positive, side effect
  - covers: a capture of `87.50` against an authorization of `100.00` is accepted: the call returns `200` and exactly one `PaymentCaptured` is published.
  - flow: 3.
  - path: `tests/payments/CaptureTests.cs`.
  - red: current equality rule rejects the request.
- `capture_succeeds_when_amount_is_one_cent` — boundary
  - covers: a capture of one cent, the smallest amount above zero, is accepted.
  - flow: 2.
  - path: `tests/payments/CaptureTests.cs`.
  - red: current equality rule rejects the request.
- `capture_succeeds_when_amount_is_one_cent_below_authorized` — boundary
  - covers: a capture one cent below the authorized amount is accepted.
  - flow: 2.
  - path: `tests/payments/CaptureTests.cs`.
  - red: current equality rule rejects the request.
- `capture_fails_when_released_remainder_is_recaptured` — error path
  - covers: a second capture on a payment whose remainder was released is refused with `409`, and no second `PaymentCaptured` is published.
  - flow: 4.
  - path: `tests/payments/CaptureTests.cs`.
  - red: no released-remainder guard exists.

Case coverage not reached
- authorization — n/a — the capture policy on the route is unchanged.

Preservation pins
- `capture_succeeds_when_amount_equals_authorized_amount` — legacy behavior, side effect
  - covers: a capture of the full authorized amount is accepted.
  - flow: 2.
  - path: `tests/payments/CaptureTests.cs`.
- `capture_fails_when_amount_is_zero` — boundary
  - covers: a capture of zero is rejected.
  - flow: 2.
  - path: `tests/payments/CaptureTests.cs`.
- `capture_fails_when_amount_is_negative` — negative
  - covers: a negative amount is rejected.
  - flow: 2.
  - path: `tests/payments/CaptureTests.cs`.
- `capture_fails_when_amount_exceeds_authorized_amount` — boundary
  - covers: a capture above the authorized amount is rejected.
  - flow: 2.
  - path: `tests/payments/CaptureTests.cs`.

Contract changes
- `payments/contract/openapi.yaml` — change the amount constraint to `0 < amount <= authorizedAmount`; compatibility: backward-compatible; consumers: checkout-web, settlement-batch; consumer pin: `pacts/checkout-web-payments.json` runs in CI — a break fails the build, not production; rollout: single deploy.

NFR budgets
- latency/throughput: unchanged — no new external call or loop.
- authorization: unchanged — existing capture policy remains on the route.
- tenant isolation: unchanged — payment lookup remains tenant-scoped.
- retention/audit: unchanged — the existing audit event already records authorized and captured amounts.
- observability: unchanged — the existing capture log line already carries both amounts.

Implementation slices
- `payments/domain/CaptureService.cs` — accept an amount below the authorized amount; turns green: `capture_succeeds_when_amount_is_below_authorized`.
- `payments/domain/CaptureService.cs` — accept the smallest positive amount; turns green: `capture_succeeds_when_amount_is_one_cent`.
- `payments/domain/CaptureService.cs` — accept the upper interior boundary; turns green: `capture_succeeds_when_amount_is_one_cent_below_authorized`.
- `payments/domain/CaptureService.cs` — reject a capture of the released remainder; turns green: `capture_fails_when_released_remainder_is_recaptured`.

Verification
- invariants: `dotnet test --filter ArchitectureTests` — expected: passes; run at step 7.10 and at every checkpoint.
- `dotnet test --filter CaptureTests` — expected: all listed new-behavior and pin tests pass.
- `dotnet test` — expected: broader suite green.
- `dotnet build` — expected: exit 0.
- `spectral lint payments/contract/openapi.yaml` — expected: no errors.

Hold-out
- decision: required
- reason: money-path amount and boundary semantics
- request: 2 sealed tests. (1) capture 33.33 against an authorization of 100.00, assert the response status and resulting payment state, computed by you from the requirement. (2) capture the exact authorized amount, assert the resulting state. Your own words, not the names above.
- options: `write` — 2 assertions, ~5 minutes; `decline` — recorded as `declined by human`; nothing is asked of you in its place.
- recommended: `write` — the edge was derived from the same document the implementation reads, so nothing in the agent's suite is independent evidence it is right.
- storage: separate repository, unavailable to this session
- runner: CI hold-out job, once the visible suite is green
- result: pending

Files likely to change
- `payments/contract/openapi.yaml` — relax the capture amount constraint.
- `payments/domain/CaptureService.cs` — implement partial capture and released-remainder handling.
- `tests/payments/CaptureTests.cs` — add new-behavior tests and preserve over-capture rejection.

Residual risk
- The released remainder's expiry path is exercised only by the sealed hold-out.
```
