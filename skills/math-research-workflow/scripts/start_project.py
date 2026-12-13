#!/usr/bin/env python3
"""Start a local mathematics project. No network, staging, commits or existing projects."""

from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import stat
import subprocess

from research_state import hidden_child_options


def one_line(Text):
	if(not Text.strip() or len(Text.strip().splitlines()) != 1 or "\x00" in Text):
		raise argparse.ArgumentTypeError("use a nonempty single line")
	return Text.strip()


def opening_files(Title, Question, Language, *, Reading=None, Finding=None, Action=None, Gap=None):
	Today = date.today().isoformat()
	Chinese = Language == "zh"
	def tr(Zh, En):
		return Zh if Chinese else En

	Home = tr("项目首页", "Overview")
	Map = tr("研究地图", "Research map")
	Survey = tr("开题调研", "Initial survey")
	Resume = tr("接续", "Resume")
	Initial = tr("尚未核对文献", "Literature not checked")
	Unknown = tr("待判定", "Unassessed")
	Compare = tr("比较假设", "Compare hypotheses")
	Next = tr("先找与 Q1 最接近的原始陈述, 对照量词和假设, 再确定缺口.",
		"Find the closest primary statement to Q1. Compare quantifiers and hypotheses before identifying a gap.")
	Rule = tr("按委托范围工作. 续接先读当前进度和相关原文. 数值、条件结果与证明分列. 结论或依赖改变时更新地图, 读者所见结论改变时同步首页.",
		"Follow the requested scope. Resume from current progress and relevant sources. Separate numerics, reductions and proofs. Update the map on claim or dependency changes and the overview on reader-facing changes.")
	Status = Initial
	Summary = f"**{Initial}.** {Next}"
	MapNote = f"**{Unknown}.** {Next}"
	Diagram = f'S1["S1 · {Initial}"] -. {Compare} .-> Q1["Q1 · {Unknown}"]'
	if(Reading):
		Status = tr("限定调研", "Scoped survey")
		Next = Action
		MapNote = Finding
		if(Gap):
			# Only short plain labels go into Mermaid. Keep full math in the keyed text.
			Label = tr("缺口", "Gap")
			if(len(Gap) <= 52 and all(C.isalnum() or C in " ,.:;?-，。；：、？" for C in Gap)):
				Label = Gap
			Diagram = (f'S1["S1 · {Survey}"] --> G1["G1 · {Label}"]\n'
				f'    G1 -. {tr("待查", "To check")} .-> Q1["Q1 · {tr("待判定", "Unresolved")}"]')
			MapNote += f"\n\n## G1\n\n{Gap}"
			Summary = f"{Finding}\n\n**[{tr('待判定', 'Unresolved')}](research_map.md#g1)**: {Gap}"
		else:
			Diagram = f'S1["S1 · {Survey}"] --> Q1["Q1 · {tr("原文已答", "Answered in source")}"]'
			Summary = f"**{tr('原文已答', 'Answered in source')}**: {Finding}"
	SurveyBody = Reading or f"{Question}\n\n{Next}"
	return {
		"README.md": f"""# {Title}

{Question}

{Summary}

[{Survey}](literature/survey.md) · [{Map}](research_map.md) · [{Resume}](state/RESUME.md)
""",
		"research_map.md": f"""# {Map} · {Title}

```mermaid
flowchart LR
    {Diagram}
```

## Q1

{Question}

{MapNote}

[S1 · {Survey}](literature/survey.md)

[{Home}](README.md) · [{Resume}](state/RESUME.md)
""",
		"literature/survey.md": f"""# S1 · {Survey}

[Q1](../research_map.md#q1) · {Today} · **{Status}**

{SurveyBody}
""",
		"state/RESUME.md": f"""# {Resume} · {Today}

[Q1](../research_map.md#q1) · [S1](../literature/survey.md) · {Status}.

{Next}
""",
		"AGENTS.md": f"""# {Title}

{Rule}

[{Resume}](state/RESUME.md) · [{Map}](research_map.md)

## {Today}

{tr("研究目标", "Research objective")}: [Q1](research_map.md#q1) · {Title}

{tr("本地建仓", "Local initialization")}. {Status}. {Next}
""",
		".gitignore": "/.research-state/\n/research/work/\n__pycache__/\n",
	}


def start_project(Project, Files):
	Target = Project.expanduser()
	if(Target.is_symlink() or (Target.exists() and
			getattr(Target.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)):
		raise ValueError("choose a real directory, not a link")
	Root = Target.resolve()
	if(not Root.parent.is_dir()):
		raise ValueError("choose an existing workspace parent")
	if(Root.exists() and (not Root.is_dir() or any(Root.iterdir()))):
		raise ValueError("target is occupied; inspect it instead of reinitializing")
	for Parent in Root.parents:
		if(os.path.lexists(Parent / ".git") or
				((Parent / "HEAD").is_file() and (Parent / "objects").is_dir() and (Parent / "refs").is_dir())):
			raise ValueError(f"inside a repository ({Parent}); use a sibling or the existing project")

	# A calling hook's GIT_DIR / GIT_WORK_TREE must not redirect initialization.
	Environment = {K: V for K, V in os.environ.items() if not K.upper().startswith("GIT_")}
	Result = subprocess.run(["git", "init", "--quiet", "--template=", "--initial-branch=main", "--", str(Root)],
		env=Environment, capture_output=True, **hidden_child_options())
	if(Result.returncode):
		raise ValueError(Result.stderr.decode(errors="replace").strip())
	for Name, Body in Files.items():
		Item = Root / Name
		Item.parent.mkdir(exist_ok=True)
		with Item.open("x", encoding="utf-8", newline="\n") as Output:
			Output.write(Body)
	return Root


def main():
	Parser = argparse.ArgumentParser(description=__doc__)
	Parser.add_argument("--project", type=Path, required=True, help="new or empty directory outside any Git repository")
	Parser.add_argument("--title", type=one_line, required=True)
	Parser.add_argument("--question", type=one_line, required=True, help="precise one-line research question, not the whole prompt")
	Parser.add_argument("--lang", choices=("zh", "en"), required=True)
	Parser.add_argument("--survey", help="actual reading, source locations and limits (Markdown)")
	Parser.add_argument("--finding", type=one_line, help="scoped takeaway for the reader")
	Parser.add_argument("--next", type=one_line, help="next action or stopping point")
	Scope = Parser.add_mutually_exclusive_group()
	Scope.add_argument("--gap", type=one_line, help="specific missing link, including inaccessible evidence")
	Scope.add_argument("--answered", action="store_true", help="the checked source answers the exact question")
	Args = Parser.parse_args()
	Survey = (Args.survey or "").strip()
	if(any((Args.survey is not None, Args.finding, Args.next, Args.gap, Args.answered))
			and not (Survey and Args.finding and Args.next and (Args.gap or Args.answered))):
		Parser.error("provide --survey, --finding, --next and either --gap or --answered together")
	try:
		Files = opening_files(Args.title, Args.question, Args.lang, Reading=Survey,
			Finding=Args.finding, Action=Args.next, Gap=Args.gap)
		Root = start_project(Args.project, Files)
	except (OSError, ValueError) as Error:
		Parser.error(str(Error))
	print(json.dumps(dict(project=str(Root), survey="literature/survey.md",
		survey_status="RECORDED" if Survey else "NOT_STARTED"), ensure_ascii=False))


if(__name__ == "__main__"):
	main()
