---
name: rigorous-open-math-research
description: Prove, disprove or audit a mathematical claim and make the result independently readable.
---

## DSH runtime notes (DSH adaptation)

Load a relevant `$skill-name` with DSH's `skill` tool using its exact name.
Resolve bundled files from the returned `resourceBase`. Run Python helpers
with a local interpreter (`PYTHONUTF8=1` on Windows).

Research methods and evidence rules come from the parent skill below.

[DSH execution options](references/dsh-execution.md).

# Research mathematics

Preserve the objects, hypotheses, quantifiers and parameter dependence.
Choose methods freely. Resolve the exact claim or its negation; a failed
estimate is not a refutation. Use primary sources where needed, checking
the actual hypotheses and citing versions and locations.

Give a complete, compact argument. If open, deliver the strongest justified
result, its proof and the precise missing implication. Distinguish conditional
reductions, computations and conjectures. A Lean fragment is not the whole
theorem. Retain reusable results and specific obstructions in existing notes.
[Route comparisons](references/v2-research-experience.md) only if helpful.

Audits require fresh independent review of a minimal frozen packet without
inherited context or verdicts. For formal comparison read the actual declaration,
definitions and environment back blind; another fresh reviewer compares with
the original target. Self-checks do not substitute for unavailable review.

Investigate findings, suspend affected reuse, trace dependents and preserve
originals. Use manage's correction module where present. Restore only after
independent review and applicable rechecks. Canonical changes require the
[active Blueprint gateway and reviewed receiver](references/blueprint-math-graph-integration.md).

[History](references/changelog.md)
