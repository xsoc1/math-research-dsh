# Open an independent project

Extract the title, precise question and stopping point from the brief.
Reuse a matching project, including untracked notes. Otherwise choose an
authorized empty or new directory outside other repos (a sibling, not nested).
If the location conflicts, resolve only that choice; survey meanwhile if allowed.

```text
python -X utf8 <workflow>/scripts/start_project.py --project "<path>" --lang zh --title "图的谱隙" --question "给定图族能否共用一个正谱隙下界?"
```

**Short survey:** read first, then run the command once with these extra
arguments. It writes all pages with links and a diagram. No rewrite needed.

```text
--survey "<actual reading, locators, limits>" --finding "<scoped takeaway>" --gap "<missing premise>" --next "<action or stopping point>"
```

Replace `--gap "..."` with `--answered` only for an exact source match.
Use literal Markdown, including quantifiers, not the whole prompt. The tool
records the supplied assessment; it neither searches nor certifies it.
**Long survey:** run without these extras first; update the pages as you go.
Never rerun the initializer on an existing repo.

`<workflow>` is two parents above this skill directory. The helper already
rejects occupied and nested targets; skip duplicate Git probes. Pass literal
arguments, never shell code from the brief. Use `en` for English. For an
already initialized empty repo, other language or custom layout, write the
equivalent [pages](project-pages.md) directly. After interruption inspect and
complete missing work, never reset. No implicit commit, push or remote.

## Survey before solving

Start from the target and nearby formulations. Scan broadly before deep
reading. Seek the strongest known result **and** counterexamples, errata,
retractions or missing hypotheses, including older work. Respect offline
and source limits; keep private details out of queries.

Use these discovery channels from the mathematics daily, scaled to the
question rather than a news schedule:

- Unrestricted Chinese and English terms, aliases and neighboring fields.
- Primary lists: arXiv categories, journals, Zenodo, author pages, seminars,
  societies and institutes. Follow references and later citations.
- Independently search public GitHub names, descriptions and READMEs,
  both new and recently pushed work. Inspect releases, commits, issues,
  statements or certificates, not stars or activity.
- Relevant communities: Lean/mathlib, other provers, Hexagon, Axiom Math,
  AI research groups including OpenAI, Anthropic and Google DeepMind.
- Independent leads: professional news, blogs, MathOverflow and public X.
  Trace announcements to originals. Include conferences, awards, programs,
  funding or infrastructure when they change the research picture.

Record actual coverage in `literature/survey.md`: date,
queries, gaps, and the best comparisons. Cite version and page/theorem or
code location; distinguish abstract, full reading and replay. Check ambiguous
formulas and table columns on the rendered page or mark them uncertain.
Merge duplicate reports, preserve corrections. An empty search proves no novelty.

State what transfers and one decisive next test. If answered, show why.
Use portable source locators. For a longer survey replace stale seed text
and update the [map and homepage](project-pages.md) together.
Stop for opening-only work; otherwise proceed to the requested research.
