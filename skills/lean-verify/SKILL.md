---
name: lean-verify
description: Develop Lean 4 proofs, check exact statements and transitive axioms, and prepare reviewed mathematical submissions with complete Lean coverage.
---

## DSH runtime notes (DSH adaptation)

Load a relevant `$skill-name` with DSH's `skill` tool using its exact name.
Resolve bundled files from the returned `resourceBase`. Run Python helpers
with a local interpreter (`PYTHONUTF8=1` on Windows).

Plugin-level Lean helpers, templates and tests live in this bundle's
`scripts/` and `assets/`. Resolve the Lean toolchain for the actual project.

[DSH execution options](references/dsh-execution.md).

# Lean verification

During research use [proof development](references/v2-development.md) for
library search, interface probes, trial/save and durable jobs. Test small
lemmas directly. Warm compiler sessions are fine. No submission paperwork.

For a result, write the intended Lean type from the original problem before
checking the [exact declaration](references/v2-verification.md). Inspect
binders, definitions, universes, dependencies and current evidence. A build
or scan cannot replace a proof. An implication proves only the implication.
Timeouts and open leaves remain unresolved. Preserve failed runs.

**Before submitting mathematics**, follow [submission](references/v2-submission.md).
Map every asserted result to a checked theorem, including supporting lemmas,
negative answers and finite claims. Use proved library declarations first.
Only an independently confirmed external result with no callable library
equivalent may be a named axiom. Never axiomatize our work or a missing bridge.

Have a fresh subagent read back actual types and definitions blind. A different
fresh reviewer must check the intended mathematics, every cited premise and
library search, and coverage of the complete material. No inherited author
context or self-approval. Missing evidence or review leaves a draft.

Seal only the reviewed bytes. Report strict results separately from proofs
relative to named external axioms; never turn an open strict root into a pass.
Reuse unchanged evidence, recheck changed inputs. Keep formal checks, semantic
review and publication separate.

[Release history](references/changelog.md).
