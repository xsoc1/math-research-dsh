---
name: manage-math-research-program
description: Retrieve and curate mathematical literature, reusable tools, research experience, maps and human annotations. Trace disputed claims and manage accepted knowledge in Blueprint projects.
---

## DSH runtime notes (DSH adaptation)

Load a relevant `$skill-name` with DSH's `skill` tool using its exact name.
Resolve bundled files from the returned `resourceBase`. Run Python helpers
with a local interpreter (`PYTHONUTF8=1` on Windows).

This bundle includes `scripts/`, `assets/` and `runtime/`. For Blueprint,
`<manage-plugin>` and `<active-manage-plugin>` mean this `resourceBase`;
the gateway is `runtime/blueprintctl.py`.

[DSH execution options](references/dsh-execution.md).

# Long-term mathematics research

Start with the current question. Use the existing progress page and map,
not a parallel ledger. For a new independent project use `$math-research-workflow`
when available: local Git, focused survey first, then a reader's README,
`research_map.md` and a next action. The legacy `init_project.py` creates
management files, not a Git repository. A lookup needs no setup.

## Use knowledge

- [Library and experience](references/v2-library.md): use [research_library.py](scripts/research_library.py)
  for capture, bounded reading, cards, annotations and index rebuilding.
  Check the actual source, version, locator and conditions. Capture is not
  reading; inspect the original when extraction may have damaged formulas.
- [Find a step](references/task-context.md): try `reuse` by obstacle or operation,
  `query` for breadth, `read` for the gated statement. Check the bridge yourself.
  `context` bundles selected material; Lean links need explicit rechecking.
- Annotate a useful proof move once: obstacle, move, locator. Make a separate
  card when reused or cited on its own. Keep actual premises apart from analogies.
  Record where a method fails and what could reopen it. Interruptions are not
  counterexamples; cross-route predictions remain candidates until tested.
- Keep the map's IDs, scope, dependencies and evidence in sync with actual
  changes. Edit diagrams alongside their text. `update_research_map.py` appends
  to legacy sectioned maps. Preserve human notes in `docs/PROJECT_UNDERSTANDING.md`;
  only refresh marked generated regions. Leave a concrete next step and
  reconcile live work before repeating it.

## Disputes and acceptance

Use [corrections](references/v2-corrections.md) to suspend disputed reuse
and trace dependents. Retain original versions. A new index, annotation or
historical lookup cannot clear a finding. Restoration requires [fresh isolated
review](references/v2-review.md) bound to the issue and repaired evidence,
with real dispatch and completion records.

For canonical operations in a project with `blueprint-project.json` follow
the [runtime guide](references/blueprint-runtime-gateway.md). Resolve the
active manage plugin's `runtime/blueprintctl.py`, run `ensure` once for this
project/runtime and use its gateway and reviewed receiver. Never copy or
run project-local Blueprint tools. Ordinary notes require no submission.

[Release history](references/changelog.md)
