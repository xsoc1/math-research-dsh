# One home for each fact

Follow existing layout, language and IDs. Preserve human notes and frozen
evidence. Replace initial “not checked” text and diagram after even a partial
survey. Update only pages whose answers change.

- **README.md**: one screen. Lead with the question and why it matters.
  Give the sharpest supported result, scope and direct source. Distinguish
  prior work from this project's contribution. Link map, survey and next step.
  Include a tested reproduction command if useful, not run history.
- **research_map.md**: stable IDs for questions, results and gaps. Solid arrow
  = input → consumer; dashed = proposed route. Give status in words, not just
  color. Split large branches into linked submaps.
- **literature/survey.md**: source comparisons and search gaps.
- **state/RESUME.md**: live jobs, uncertainty and the next action with pointers.
- **AGENTS.md**: local constraints, dated decisions and useful commands.

Grow on demand: `docs/` arguments, `tools/` reusable results, `research/library/`
managed sources, `research/artifacts/` evidence, `research/work/` scratch,
`lean-proof/` actual formalization. Back up local `.research-state/` with jobs.
Honor `blueprint-project.json` where present.

## Example: a graph family, not an imported result

> **图变大时, 谱隙还能远离零吗?** 单张连通图的正性没有给出全族共用的
> 下界. 已读的变分刻画把问题化为能量估计. 下一步检查瓶颈割.

```mermaid
flowchart LR
    S1["S1 · 文献: 变分刻画"] --> L1["L1 · 条件: 一致能量界"]
    L1 -. 仍缺统一常数 .-> Q1["Q1 · 谱隙下界待判定"]
    E1["E1 · 候选: 瓶颈割"] -. 尝试反驳 .-> Q1
```

Under the graph give the same dependencies in text: S1 gives a Rayleigh
minimum; L1 needs one positive lower bound for all mean-zero unit vectors
across the family. E1 tests that condition. For real nodes include quantifiers,
evidence or missing premise, and any obstruction with its retry condition.
Mark disputed dependents. A diagram conveys no approval.

Follow links. Use portable source IDs and locators for external material
rather than links that break outside this machine.
