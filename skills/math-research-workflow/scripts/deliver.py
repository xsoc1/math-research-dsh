#!/usr/bin/env python3
"""Render a selected mathematical handoff, not a review verdict or a graph update."""

import argparse
from graphlib import TopologicalSorter
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import quote

from research_state import hidden_child_options, inside


KINDS = {
	"proof": ("证明稿", "Proof draft"),
	"disproof": ("否定结论稿", "Disproof draft"),
	"conditional": ("条件结论", "Conditional"),
	"observation": ("计算观察", "Observation"),
	"open": ("待解决", "Open"),
}
PAPER = {"proof", "disproof", "conditional"}
REUSE = {
	"use": ("用法", "Use"),
	"conditions": ("适用边界", "Conditions"),
	"example": ("应用", "Example"),
	"reopen": ("何时重试", "Revisit when"),
	"source": ("来源", "Source"),
}


def required(Data, Key):
	Value = Data.get(Key)
	if(not isinstance(Value, str) or not Value.strip()):
		raise ValueError(f"missing text: {Key}")
	return Value.strip()


def names(Node, Key):
	Value = Node.get(Key, [])
	if(not isinstance(Value, list) or not all(isinstance(X, str) and X for X in Value)):
		raise ValueError(f"{Key} must be a list of names")
	return Value


def selection(Project, Brief):
	"""Read only the requested files, once. Keep source bytes for the offline copy."""
	Files = {}

	def collect(Name):
		PathName = Path(Name)
		if(not Name or PathName.anchor or ".." in PathName.parts or "\\" in Name
				or PathName.as_posix() != Name or ":" in Name):
			raise ValueError(f"expected project-relative path: {Name}")
		if(Name not in Files):
			Files[Name] = inside(Project, Name).read_bytes()
		return Files[Name]

	def material(Value, Links):
		if(not Value.startswith("@")):
			return Value
		Name = Value[1:]
		Links.append(Name)
		Text = collect(Name).decode("utf-8-sig").strip()
		if(not Text):
			raise ValueError(f"empty material: {Name}")
		return Text

	Data = json.loads(collect(Brief))
	if(Data.get("lang", "zh") not in ("zh", "en")):
		raise ValueError("lang must be zh or en")
	Goal = required(Data, "goal")
	Diagram = {}
	ById = {}
	for Node in Data["facts"]:
		Key = required(Node, "id")
		Extra = set(Node) - {"id", "label", "kind", "statement", "body", "needs", "related", "evidence", "reuse", "external_axioms"}
		if(Extra):
			raise ValueError(f"{Key}: unrecognized fields {sorted(Extra)}")
		if(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", Key) or Key in ById):
			raise ValueError(f"invalid or duplicate id: {Key}")
		Kind = required(Node, "kind")
		if(Kind not in KINDS or (Key == Goal and Kind in ("conditional", "observation"))):
			raise ValueError(f"{Key}: use an open goal for partial progress")
		Label = required(Node, "label")
		if("_" in Label or not re.fullmatch(r"[\w .,:;()?!，。；：、？（）+−–-]+", Label)):
			raise ValueError(f"{Key}: use a short plain label")
		Links = names(Node, "evidence").copy()
		External = names(Node, "external_axioms")
		if(len(set(External)) != len(External) or any(not re.fullmatch(r"[\w.'«»]+", X) for X in External)):
			raise ValueError(f"{Key}: expected distinct qualified Lean axiom names")
		for Name in Links:
			collect(Name)
		ById[Key] = dict(kind=Kind, label=Label, links=Links, related=names(Node, "related"),
			statement=material(required(Node, "statement"), Links), external_axioms=External,
			body=material(required(Node, "body"), Links))
		if("reuse" in Node):
			Asset = Node["reuse"]
			if(Kind == "open" or not isinstance(Asset, dict) or set(Asset) - REUSE.keys()):
				raise ValueError(f"{Key}: mark a supported step, not an open target; check reuse fields")
			ById[Key]["reuse"] = {Field: required(Asset, Field) for Field in REUSE
				if Field in ("use", "conditions") or Field in Asset}
		Diagram[Key] = names(Node, "needs")

	if(Goal not in ById):
		raise ValueError("goal must name a selected fact")
	Ordered = {}
	for Key in TopologicalSorter(Diagram).static_order():
		if(Key not in ById):
			raise ValueError(f"missing dependency: {Key}")
		Node = ById[Key]
		for Parent in Diagram[Key]:
			Prior = ById[Parent]["kind"]
			if(Node["kind"] in PAPER and Prior not in ("proof", "disproof")
					and not (Node["kind"] == Prior == "conditional")):
				raise ValueError(f"{Key}: cannot use {Parent} ({Prior}) as an established premise")
		Ordered[Key] = dict(Node, needs=Diagram[Key])
		for Other in Node["related"]:
			if(Other not in ById or Other == Key or Other in Diagram[Key]):
				raise ValueError(f"{Key}: missing or ambiguous reference {Other}")

	Meta = {"goal": Goal, "lang": Data.get("lang", "zh")}
	for Key in ("title", "result", "idea", "routes", "decision", "notation", "references"):
		if(Key in Data or Key in ("title", "result", "idea")
				or (Key in ("routes", "decision") and Ordered[Goal]["kind"] == "open")):
			Meta[Key] = material(required(Data, Key), [])
	Meta["replay"] = required(Data, "replay") if "replay" in Data else ""
	return Meta, Ordered, Files


def tex_start(Chinese, Tag, Title):
	Style = (r"\documentclass[UTF8,fontset=fandol,scheme=plain,11pt,a4paper]{ctexart}"
		if Chinese else r"\documentclass[11pt,a4paper]{article}")
	return Style + r"""
\usepackage[margin=26mm,top=23mm,bottom=24mm]{geometry}
\usepackage{amsmath,amssymb,amsthm,xcolor}
\usepackage[hidelinks]{hyperref}
\definecolor{ink}{HTML}{132D43}
\definecolor{accent}{HTML}{00695D}
\setlength{\parindent}{0pt}
\setlength{\parskip}{5pt}
\setlength{\emergencystretch}{2em}
\linespread{1.14}
\raggedbottom
\newcommand{\topic}[1]{\par\addvspace{10pt}{\large\bfseries\color{accent}#1}\par\nobreak}
\begin{document}
\color{ink}
{\sffamily\bfseries\color{accent}""" + Tag + r"""}\hfill{\color{accent}\rule{0.41\linewidth}{1pt}}\par
{\LARGE\bfseries """ + Title + r"""}\par
"""


def reusable_steps(Nodes, Translate):
	Sections = proof_numbers(Nodes)
	for Key, Node in Nodes.items():
		if("reuse" not in Node):
			continue
		Where = (Translate("正文", "Note") + f" {Sections[Key]}") if Key in Sections else Translate("简报", "Brief")
		Title = f"{Node['label']} / {Translate(*KINDS[Node['kind']])} / {Where}"
		Lines = [Translate(*REUSE[Field]) + ": " + Value for Field, Value in Node["reuse"].items()]
		yield Key, Title, Lines


def render(Meta, Nodes):
	Zh = Meta["lang"] == "zh"
	def tr(Chinese, English):
		return Chinese if Zh else English

	def topic(Heading, Body):
		return "\\topic{" + Heading + "}\n" + Body + "\n"

	Goal = Meta["goal"]
	Root = Nodes[Goal]
	Numbers = proof_numbers(Nodes)
	def status(Node):
		return tr(*KINDS[Node["kind"]])

	def heading(K):
		return f"{Numbers[K]}. {Nodes[K]['label']}"

	def math_start(Label):
		Start = tex_start(Zh, Label, Meta["title"])
		if("notation" in Meta):
			Start += Meta["notation"] + "\n"
		return Start

	Report = math_start(tr("研究简报", "RESEARCH BRIEF") + " / " + status(Root))
	Report += topic(tr("原问题", "Question"), Root["statement"])
	Report += topic(tr("目前能确定什么", "Strongest result"), Meta["result"])
	Report += topic(tr("核心思想", "Key idea"), Meta["idea"])
	if("routes" in Meta):
		Report += topic(tr("路线与限制", "Approaches and limits"), Meta["routes"])
	if(Root["kind"] == "open"):
		Report += topic(tr("尚缺的一步", "Unresolved step"), Root["body"])
	if("decision" in Meta):
		Report += topic(tr("值得判断的问题", "Decision for the reader"), Meta["decision"])

	Paper = math_start(tr("数学正文 / 研究稿", "MATHEMATICAL NOTE / DRAFT"))
	Paper += topic(tr("研究目标", "Target"), Root["statement"])
	Paper += topic(tr("范围", "Scope") + " / " + status(Root), Meta["result"])
	HasPaper = False
	Index = []
	for K, Node in Nodes.items():
		if(Node["kind"] not in PAPER):
			if(K != Goal):
				Report += topic(Node["label"] + " / " + status(Node), Node["statement"] + "\n\n" + Node["body"])
			continue
		HasPaper = True
		Index.append(heading(K) + " (" + status(Node) + ")")
		Paper += topic(heading(K) + " / " + status(Node), Node["statement"] if K != Goal else "")
		Paper += "\\begin{proof}[" + tr("证明", "Proof") + "]\n" + Node["body"] + "\n\\end{proof}\n"
	Docs = {}
	Steps = [r"\textbf{" + Title + r"}\par " + "\\par\n".join(Lines)
		for _, Title, Lines in reusable_steps(Nodes, tr)]
	if(Steps):
		Report += topic(tr("可复用成果", "Reusable steps"), "\n\n".join(Steps))
	if(HasPaper):
		Report += topic(tr("证明见配套正文", "Proofs in the companion note"), " \\quad ".join(Index))
		Docs["paper"] = Paper
	Docs["report"] = Report
	End = topic(tr("出处", "Sources"), Meta["references"]) if "references" in Meta else ""
	return {Key: Body + End + "\\end{document}\n" for Key, Body in Docs.items()}


def proof_numbers(Nodes):
	return {K: I for I, K in enumerate((K for K, N in Nodes.items() if N["kind"] in PAPER), 1)}


def navigation(Meta, Nodes, Docs, Files, Pdf):
	def tr(Zh, En):
		return Zh if Meta["lang"] == "zh" else En

	def link(Name):
		return "[" + Name.replace("[", "\\[").replace("]", "\\]") + "](evidence/" + quote(Name) + ")"

	Intro = ["# " + Meta["title"], Meta["result"]]
	for Key, Label in [("report", tr("研究简报", "Brief")), ("paper", tr("数学正文", "Proofs"))]:
		if(Key in Docs):
			Intro.append(f"[{Label}]({Key}.pdf) · [{Key}.tex]({Key}.tex)" if Pdf else f"[{Label}]({Key}.tex)")
	Intro.append(tr("[依赖图与逐项证据](research_map.md)", "[Map and evidence](research_map.md)"))
	if("paper" in Docs):
		Intro.append(tr("正文按选定材料编排. 整稿复核以该版本的独立意见为准.",
			"Check the independent review of this exact draft, including the links between results."))
	Steps = list(reusable_steps(Nodes, tr))
	if(Steps):
		Intro.append(tr("## 可复用成果", "## Reusable steps"))
	for Key, Title, Lines in Steps:
		Doc = "paper" if Nodes[Key]["kind"] in PAPER else "report"
		Intro.append(f"### [{Title}]({Doc}.{'pdf' if Pdf else 'tex'})")
		Intro.append("\n".join("- " + Line for Line in Lines))
		if(Nodes[Key]["links"]):
			Intro.append(" · ".join(link(F) for F in dict.fromkeys(Nodes[Key]["links"])))
	if(Meta["replay"]):
		Intro.append(tr("## 复现", "## Reproduce") + "\n\n" + Meta["replay"])
	Intro.append(tr("## 材料", "## Materials") + "\n\n" + "\n".join("- " + link(F) for F in Files))

	Numbers = {K: I for I, K in enumerate(Nodes, 1)}
	Sections = proof_numbers(Nodes)
	Graph = ["```mermaid", "flowchart TD"]
	Axioms = {}
	Details = []
	for K, Node in Nodes.items():
		N = Numbers[K]
		IsOpen = Node["kind"] == "open"
		Status = tr(*KINDS[Node["kind"]])
		Graph.append(f'    n{N}["{K} · {Node["label"]} ({Status})"]')
		for P in Node["needs"]:
			Graph.append(f"    n{Numbers[P]} " + ("-.->" if IsOpen else "-->") + f" n{N}")
		for Name in Node["external_axioms"]:
			if(Name not in Axioms):
				Axioms[Name] = "ext" + str(len(Axioms) + 1)
				Graph.append(f'    {Axioms[Name]}(["{tr("引用公理", "External axiom")} · {Name}"])')
			Graph.append(f"    {Axioms[Name]} --> n{N}")
		for P in Node["related"]:
			Graph.append(f"    n{Numbers[P]} -. " + tr("参考", "Context") + f" .-> n{N}")
		Details.append(f"## {K} · {Node['label']} / {Status}")
		Details.append(Node["statement"].replace(r"\[", "$$").replace(r"\]", "$$"))
		if(Node["needs"]):
			Details.append(tr("依赖: ", "Inputs: ") + ", ".join(Node["needs"]))
		if(Node["external_axioms"]):
			Details.append(tr("引用公理: ", "External axioms: ") + ", ".join(Node["external_axioms"]))
		if(Node["related"]):
			Details.append(tr("仅供参考, 非证明前提: ", "Context only, not premises: ") + ", ".join(Node["related"]))
		if(Node["kind"] in PAPER):
			Details.append(f"[{tr('正文', 'Note')} {Sections[K]}](paper.{'pdf' if Pdf else 'tex'})")
		else:
			Details.append(Node["body"])
		if(Node["links"]):
			Details.append(" · ".join(link(X) for X in dict.fromkeys(Node["links"])))
	Graph.append("```")
	Map = [tr("# 研究地图", "# Research map") + " / " + Meta["goal"],
		tr("[交付首页](README.md) · 实线表示依赖, 虚线表示待补路线. 标有“参考”的边不参与证明.",
			"[Overview](README.md) · Solid: dependency. Dashed: proposed. Context edges are not premises."),
		"\n".join(Graph), *Details]
	return {"README.md": "\n\n".join(Intro), "research_map.md": "\n\n".join(Map)}


def compile_pdf(Folder, Key):
	Tool = shutil.which("xelatex")
	if(not Tool):
		raise ValueError("XeLaTeX unavailable; omit --pdf for source only")
	Options = ["-no-shell-escape", "-halt-on-error", "-interaction=nonstopmode"]
	if("miktex" in Tool.lower()):
		Options.append("--disable-installer")
	for _ in range(2):
		Run = subprocess.run([Tool, *Options, Key + ".tex"], cwd=Folder,
			stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **hidden_child_options())
		if(Run.returncode):
			raise ValueError(f"{Key}: " + Run.stdout.decode("utf-8", "replace")[-1400:])
	Log = (Folder / (Key + ".log")).read_text(encoding="utf-8", errors="replace")
	if("Missing character:" in Log or "undefined references" in Log or "undefined citations" in Log):
		raise ValueError(f"{Key}: missing glyphs or unresolved references")


def deliver(Project, Brief, Out, Pdf=False):
	if(os.path.lexists(Out)):
		raise ValueError("choose a new output directory; never replace a previous delivery")
	Meta, Nodes, Files = selection(Project, Brief)
	Docs = render(Meta, Nodes)
	Pages = navigation(Meta, Nodes, Docs, Files, Pdf)
	with tempfile.TemporaryDirectory(dir=Out.parent) as Temp:
		Folder = Path(Temp)
		Package = Folder / "packet"
		for Name, Raw in Files.items():
			Item = Package / "evidence" / Name
			Item.parent.mkdir(parents=True, exist_ok=True)
			Item.write_bytes(Raw)
		for Page, Text in Pages.items():
			(Package / Page).write_text(Text.strip() + "\n", encoding="utf-8", newline="\n")
		for Key, Source in Docs.items():
			PathTex = Package / (Key + ".tex")
			PathTex.write_text(Source, encoding="utf-8", newline="\n")
			if(Pdf):
				shutil.copyfile(PathTex, Folder / PathTex.name)
				compile_pdf(Folder, Key)
				shutil.copyfile(Folder / (Key + ".pdf"), Package / (Key + ".pdf"))
		Package.rename(Out)
	return sorted(P.name for P in Out.iterdir())


def main():
	Parser = argparse.ArgumentParser(description=__doc__)
	Parser.add_argument("--project", required=True, type=Path)
	Parser.add_argument("--brief", required=True, help="selection JSON relative to project")
	Parser.add_argument("--out", required=True, type=Path, help="new directory under an existing parent")
	Parser.add_argument("--pdf", action="store_true", help="compile trusted TeX with XeLaTeX")
	Args = Parser.parse_args()
	try:
		Written = deliver(Args.project, Args.brief, Args.out, Args.pdf)
	except (ValueError, OSError, TypeError, KeyError, AttributeError) as Error:
		Parser.error(str(Error))
	print(json.dumps(dict(directory=str(Args.out), files=Written), ensure_ascii=False))


if(__name__ == "__main__"):
	main()
