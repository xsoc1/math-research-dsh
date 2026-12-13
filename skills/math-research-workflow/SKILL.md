---
name: math-research-workflow
description: Start, survey, resume or hand over mathematics research, prepare reports and papers, coordinate verification and corrections.
---

## DSH runtime notes (DSH adaptation)

Load a relevant `$skill-name` with DSH's `skill` tool using its exact name.
Resolve bundled files from the returned `resourceBase`. Run Python helpers
with a local interpreter (`PYTHONUTF8=1` on Windows).

Plugin-level helpers are merged into this bundle's `scripts/`, including
`research_state.py`, `validate_pipeline.py` and `legacy_pipeline.py`.
Blueprint uses the manage skill's `resourceBase/runtime/blueprintctl.py`.

[DSH execution options](references/dsh-execution.md).

# Mathematics research workflow

Match the brief. Answer one-off questions directly. Assessment alone needs
no setup, execution or manuals.

- **New project:** [start locally](references/project-start.md). Survey before
  solving. For a short opening read first, then create Git, survey, README,
  map and next action together. For long work initialize first. No remote or
  publication without authorization.
- **Continuation:** use current notes and evidence. Check a lost request by
  its original identity before retrying. Independent work can proceed.
  [Job commands](references/v2-continuity.md) only for execution or recovery.

Pursue the original goal. Use `$rigorous-open-math-research` for arguments,
`$manage-math-research-program` for sources and reuse, `$lean-verify` for Lean.
Work directly unless independent outputs help. Only authorized coordinators
with dispatch tools need [collaboration](references/collaboration.md).
Use the results; never pass self-checks off as independent.

Give the result, evidence and gaps. Keep [pages](references/project-pages.md)
current. Use [delivery](references/delivery.md) for drafts. Submit mathematics
only through `$lean-verify`'s seal: a theorem per claim, disclosed external
axioms, blind readback and independent citation and coverage review.

For audits, formal comparison and corrections use [isolated review](references/v2-verification-loop.md):
fresh reviewers, minimal frozen inputs, no inherited context or verdicts.
Suspend disputed reuse, trace dependencies, recheck and independently review
before restoration. Canonical claims require the reviewed receiver.

[History](references/changelog.md) · [Sealed 1.x](references/v1-compatibility.md)
