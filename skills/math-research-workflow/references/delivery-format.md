# Preparing the selection

The model or human edits one small JSON selection, not four parallel accounts.
[Open example](../assets/handoff/brief.json) · [Completed argument](../assets/handoff/solved.json) · [Exporter](../scripts/deliver.py).
Use the existing files directly where possible. Only package material you have
authority to share.

- `title`, `goal` (one selected ID), `result` (scope and strongest conclusion),
  `idea`, `facts`. Optional `lang`: `zh` (default) or `en`. Use `notation` for
  shared definitions and `references` for exact citations with locations.
- For an open goal give `routes` (mechanisms, proven limits and what remains)
  and `decision` (which judgment changes the next step). Optional otherwise.
  `replay` is Markdown in the overview: include command, environment, expected
  observations and limitations when computation matters.
- Each selected node: `id` (stable ASCII, letters, digits, dot, dash or underscore),
  short plain `label` (no TeX or underscores), `kind`, exact `statement`, and `body`. Optional `needs`
  lists mathematical inputs by ID. Use `related` for diagnostic examples or
  failed routes, never as premises. `evidence` lists files, not directories.
  Put the verbatim goal in the goal statement. Preserve the original question
  even for a negative answer.
- For a proof using outside axioms, copy the exact transitive names from that
  Lean root into `"external_axioms":["Cited.Result"]`. The map draws them
  separately from proved inputs. This declaration never grants permission:
  the submission check compares it with Lean and requires independent review.

| Kind | Body | Where |
| --- | --- | --- |
| `proof` / `disproof` | Complete argument for / against the exact statement | Note |
| `conditional` | Proof of the explicitly conditional statement | Note |
| `open` | Precise gap, its scope and consequences | Brief |
| `observation` | Computation, coverage and limitations | Brief |

### Optional: a step worth taking to another problem

Add `reuse` to the selected fact, not to an open goal. For example:

```json
"reuse": {
  "use": "Subtract the endpoint value to enforce zero boundary data.",
  "conditions": "The energy depends only on differences. Control the loss in the numerator.",
  "example": "A shifted power law gives the matching lower bound."
}
```

Only `use` and `conditions` are required. Optional `example` is an actual use
or counterexample, `reopen` says what change would justify retrying a failed
method, and `source` credits an earlier work with edition and locator.
Use short inline text suitable for TeX and Markdown. Prefer one useful
move to a catalogue. Recheck the original before selecting a library lead.

The overview and brief show the fact's own status and proof number or
observation; the overview links the selected files. These notes add no
proof text or dependency. Keep a genuine premise in `needs` even when adapted;
use `related` for motivation or a diagnostic, not for an implicit assumption.

### Evidence and packaging

Use an open goal for partial work. In proofs use only established inputs; cite
a disproof for the negation it establishes. Conditional arguments may build on
explicit conditionals. In the proof explain why each input applies; listing
edges does not prove a bridge. Omit surrounding document and proof environments.
Write TeX in the content fields (escape backslashes in JSON)
or use `@relative/file.tex` for a whole existing fragment. Use forward slashes
relative to the project. A file in `evidence` alone is copied, never executed.
For a monolithic source select the exact passage and keep its version and locator.
Retain the original brief and mathematical changes separately from any rewrite.

Python 3.10+, no pip packages. Choose a fresh output path with existing parent.
The optional PDF build runs XeLaTeX twice without shell escape (Chinese: ctex
and Fandol); this is not a sandbox. Inspect trusted fragments before compiling.
The source copy under `evidence/` is itself a replay project. No graph discovery,
review, upload, or modification of existing pages happens in the renderer.

For a publication, edit the generated standalone note as a new version: add
context, attribution and checked references. Recompile and review the exact
final text including joins. Do not publish without authorization.
