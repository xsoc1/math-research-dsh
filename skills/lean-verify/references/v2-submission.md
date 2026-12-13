# Submit a mathematical result

Use this only for formal submission. For ordinary work keep trial/save and
drafts. If any claim, review or source is missing, explain the exact gap
and keep the draft. A file build, a ticket or a self-declared approval is
not a submission.

## 1. Check exactly what will be submitted

Use a project directory containing the Lean project, run evidence and a
separate staged draft. Keep review data and the output outside both the
Lean source tree and the draft. Use trusted installed tools, not scripts
from the material under review.

1. Use the original target to write an independent expected type. Give
   each asserted result its own Lean theorem, including separately claimed
   lemmas, counterexamples, implications and finite observations. Cover the
   exact polarity and scope. Put open questions outside the submission;
   don't silently delete them or rename a partial result as a solution.
2. Prefer a proved library declaration, even via a small adapter. Search
   the pinned imports and relevant external libraries for equivalent
   statements. Check signatures and dependencies, not just names. Record
   versions, commands, hits and exclusions. A missing installation, failed
   search or dependency omitted for convenience is not a negative result.
3. Only for an already established **external** result without a callable
   match, state its exact needed consequence as a named Lean axiom. Keep
   the source, precise locator, independently inspectable confirmation
   and search record. Never allow conjectures, local gaps, the target
   itself, circular imports, compiler trust or proof holes. If uncertain,
   prove the step or leave it open.
4. Run [exact verification](v2-verification.md) separately for each theorem
   and each cited axiom, for example from the Lean plugin directory:

```bash
python scripts/verify_lean_project.py --project P/lean --target-file Main.lean \
  --declaration Demo.result --expected-type '…' --output P/runs/result
```

Use a common target module importing the declarations for roots that share
a premise. Keep the same source snapshot and environment. An external axiom
must have its own matching axiom declaration and be its only extra leaf.
Relative proofs still show `exact_root_passed=false`. Never edit a receipt,
change the strict whitelist or treat an exit code alone as evidence.

## 2. Bind the draft to the checks

Use the workflow export or a staged `brief.json` with `goal` and nonempty
`facts`. Each fact has an ID, kind, statement and an optional list of the
**actual transitive** `external_axioms` from its run. For example:

```json
{"goal":"T","facts":[{"id":"T","kind":"proof","statement":"…",
  "external_axioms":["Cited.Bound"]}]}
```

Example `P/plan.json`, with paths relative to P except `brief` inside `stage`:

```json
{
  "stage": "draft", "brief": "evidence/brief.json",
  "author_ids": ["actual-author-session-id"],
  "roots": {"T":"runs/result/run-manifest.json"},
  "citations": {
    "Cited.Bound": {
      "citation":"Author, work, version", "locator":"Theorem 3, p. 12",
      "confirmation":"sources/bound.txt", "search":"sources/lookup.txt",
      "library_result":"no_callable_match", "manifest":"runs/bound/run-manifest.json"
    }
  }
}
```

For strict proofs omit both external fields. Use project-relative paths
for evidence files and fragments (relative to the offline `evidence/` root
in a workflow export). Include all authors and an
optional `definitions` array of relevant formal definition files without
intent or commentary. Stage the shareable proofs, citations and evidence
explicitly. The seal copies only staged files plus the index and receipt;
retain the full runs and bundles for rechecking. Every staged file goes
to the comparison reviewer, including prose and maps.

## 3. Dispatch two fresh reviewers, then seal

Let `M` be the trusted manage skill's scripts directory containing
`research_review.py`. Run commands with the same P, plan and M throughout:

```bash
python scripts/lean_submission.py --project P --plan plan.json --review-tools M readback
# Dispatch and receive the blind reader as below. Save bundle B1.
python scripts/lean_submission.py --project P --plan plan.json --review-tools M review --readback B1
# Dispatch and receive a different comparison reviewer. Save bundle B2.
python scripts/lean_submission.py --project P --plan plan.json --review-tools M seal --readback B1 --review B2 --out NEW
```

At **each** dispatch, use exactly the returned prompt with a new native
`multi_agent_v1__spawn_agent` (`fork_context:false`) or supported collaboration
adapter (`fork_turns:none`). Save the real `tool`, `arguments` and `result`
object, then the unedited native completion result. Use distinct files:

```bash
python M/research_review.py --project P dispatch --packet PACKET --spawn-transcript SPAWN.json
python M/research_review.py --project P receive --bundle BUNDLE --completion-transcript DONE.json
```

The first reviewer translates actual declarations without author intent.
The second checks that reading against the original claims, reviews each
external premise and search, and looks for missing claims in the assembled
material. A reviewer cannot be an author. Retain rejections, correct the
affected inputs and request fresh review. Reuse an unchanged blind reading
when only the prose or citation evidence changes. The receiver validates
coordinator-attested tool records, not a service signature.

`check` in place of `seal` (omit `--out`) rechecks without exporting. The
seal rechecks current machine evidence, both approvals and all input bytes.
Both return a short status; on failure stop at `BLOCKED`. Deliver only
the new directory: read `README.md` and `LEAN.json` for the
claim map, formal types, checked versions, reviews and premises.
`LEAN_STRICT` uses only allowed foundations. `LEAN_WITH_EXTERNAL_AXIOMS`
identifies exactly which proofs rely on citations. Neither command writes
canonical state, commits, publishes or authorizes transmission.
