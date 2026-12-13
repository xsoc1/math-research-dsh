#!/usr/bin/env python3
"""Seal a complete mathematical submission. No upload, canonical write or proof-policy override."""

import argparse
from graphlib import TopologicalSorter
from html import escape
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from lean_evidence import current_module_resolution, recheck_manifest, require
from lean_runtime import hash_bytes
from verify_lean_project import ALLOWED_AXIOMS


def checked_target(PathName, IsCitation):
	"""The strict verifier leaves external axioms open even after a submission passes."""
	Check = recheck_manifest(PathName)
	Raw = PathName.read_bytes()
	require(Check.get("manifest_sha256") == hash_bytes(Raw), f"invalid run {PathName}: {Check.get('reasons')}")
	Run = json.loads(Raw)
	Target = Run["target"]
	Name = Target["declaration"]
	Extra = set(Target["unexpected_axioms"])
	require(Target["kind"] == ("axiom" if IsCitation else "theorem"), f"{Name}: wrong declaration kind")
	require(Target["comparison"]["status"] == "matched" and not Target["identity_mismatches"],
		f"{Name}: intended type, binders or identity mismatch")
	require(not Target["unsafe_dependencies"] and not Target["unknown_dependencies"], f"{Name}: unsafe or unknown dependency")
	require(set(Target["expected_statement"]["axioms"]) <= ALLOWED_AXIOMS, f"{Name}: extra axiom in expected type")
	require(not (Extra & {"sorryAx", "Lean.ofReduceBool", "Lean.ofReduceNat", "Lean.trustCompiler"})
		and not any(A.startswith("LeanVerifyV2.") for A in Extra),
		f"{Name}: proof hole or compiler trust")
	if(IsCitation):
		require(Extra == {Name}, f"{Name}: not a single external axiom")
	if(Extra):
		# A strict open result normally stops before live module resolution.
		require(Check["reasons"] == ["root_not_closed"] and Run["root_closure"]["status"] == "open"
			and set(Run["root_closure"]["unproved_or_untrusted_leaves"]) == Extra,
			f"{Name}: not open solely on the listed axioms: {Check['reasons']}")
		Changes = current_module_resolution(Path(Run["project_root"]), Path(Run["evidence"]["run_directory"]),
			Run["environment"], Target["imported_modules"])
		require(not Changes, f"{Name}: current imports do not resolve to the checked modules")
	else:
		require(Check["exact_root_passed"] is True, f"{Name}: strict verification failed: {Check['reasons']}")
	Formal = {K: Target[K] for K in ("declaration", "kind", "actual_type", "universes", "axioms",
		"semantic_sha256", "environment_sha256", "type_sha256")}
	Formal["lean_version"] = Run["environment"]["lean_version"]
	Root = Path(Run["project_root"]).resolve()
	Scope = (Root, Run["evidence"]["input_sha256"], Target["module"], Target["environment_sha256"])
	Receipt = dict(declaration=Name, manifest_sha256=Check["manifest_sha256"],
		run_id=Run["run_id"], machine_verification_passed=Run["machine_verification_passed"],
		input_snapshot_sha256=Run["evidence"]["snapshot_sha256"], file=Target["file"],
		source_sha256=Run["input_hashes"][Target["file"]], environment_sha256=Target["environment_sha256"],
		expected_type=Target["expected_type"], exact_root_passed=Check["exact_root_passed"],
		external_axioms=sorted(Extra), semantic_sha256=Target["semantic_sha256"])
	return Formal, Scope, Receipt, Root / Target["file"], Run["input_hashes"], Path(Run["evidence"]["run_directory"])


def inventory(Brief, Roots):
	Facts = Brief["facts"]
	require(isinstance(Facts, list) and Facts and isinstance(Roots, dict), "nonempty facts and root mapping required")
	Ids = set()
	for Fact in Facts:
		Key = Fact["id"]
		require(isinstance(Key, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", Key)
			and Key not in Ids, "invalid or duplicate fact ID")
		require(Fact["kind"] in ("proof", "disproof", "conditional", "observation"), f"{Key}: open material is draft only")
		require(isinstance(Fact["statement"], str) and Fact["statement"].strip(), f"{Key}: missing statement")
		Ids.add(Key)
	require(Brief["goal"] in Ids and Ids == set(Roots), "roots must cover every submitted fact exactly")
	for Fact in Facts:
		for Field in ("needs", "related"):
			Links = Fact.get(Field, [])
			require(isinstance(Links, list) and set(Links) <= Ids, f"{Fact['id']}: missing {Field} entry")
	tuple(TopologicalSorter({F["id"]: F.get("needs", []) for F in Facts}).static_order())
	return Facts


def check_material(Brief, Stage, Base):
	"""Resolve the deliver.py project-relative fragments in its offline evidence copy."""
	References = []
	for Node in [Brief, *Brief["facts"]]:
		for Key in ("title", "result", "idea", "routes", "decision", "notation", "references", "statement", "body"):
			Value = Node.get(Key, "").strip()
			if(Value.startswith("@")):
				References.append(Value[1:])
		Evidence = Node.get("evidence", [])
		require(isinstance(Evidence, list), "expected a list of evidence files")
		References.extend(Evidence)
	for Name in References:
		require(isinstance(Name, str) and Name and not Path(Name).anchor and ".." not in Path(Name).parts
			and (Base / Name).as_posix() in Stage, f"not in staged evidence: {Name}")


def prepare_inputs(Project, PlanFile, Review):
	Lib = Review.library
	Files = {}
	def include(Name, Role, Expected=None):
		Source = Review.bound_path(Project, str(Name))
		PathName = Lib.relative(Project, Source)
		Raw = Source.read_bytes()
		Digest = hash_bytes(Raw)
		require(Expected is None or Digest == Expected, "input changed: " + PathName)
		if(PathName in Files):
			require(Files[PathName]["sha256"] == Digest, "input changed: " + PathName)
		else:
			Files[PathName] = dict(path=PathName, role=Role, sha256=Digest)
		return Raw

	Plan = json.loads(include(PlanFile, "coverage plan"), object_pairs_hook=Review.unique_object)
	Folder = Lib.inside(Project, Plan["stage"])
	require(Folder.is_dir(), "missing staged submission")
	BriefPath = Lib.inside(Folder, Plan["brief"])
	Stage = {}
	for Item in sorted(Folder.rglob("*")):
		require(not Item.is_symlink() and Item.resolve().is_relative_to(Folder), "no links outside the staged file set")
		if(Item.is_file()):
			include(Item, "submitted material")
			Stage[Item.relative_to(Folder).as_posix()] = Lib.relative(Project, Item)
	require(Lib.relative(Project, BriefPath) in Stage.values(), "brief must be a staged file")
	Brief = json.loads(include(BriefPath, "submitted material"), object_pairs_hook=Review.unique_object)
	Facts = inventory(Brief, Plan["roots"])
	Relative = BriefPath.relative_to(Folder)
	check_material(Brief, Stage, Path("evidence") if Relative.parts[0] == "evidence" else Path("."))
	Citations = Plan.get("citations", {})
	require(isinstance(Citations, dict), "citations must map exact axiom names to records")
	Formal, Roots, External, Claims = [], {}, {}, []
	Used = {}
	Names = set()
	LeanFiles = set()
	def inspect(Manifest, IsCitation):
		View, Scope, Record, Source, Inputs, RunDir = checked_target(Review.bound_path(Project, Manifest), IsCitation)
		require(View["declaration"] not in Names, "each submitted item needs its own declaration")
		Names.add(View["declaration"])
		Formal.append(View)
		include(Source, "Lean source", Record["source_sha256"])
		include(RunDir / "input-snapshot.json", "verified inputs and expected statement", Record["input_snapshot_sha256"])
		LeanFiles.update(Digest for PathName, Digest in Inputs.items() if PathName.endswith(".lean"))
		return Scope, Record

	for Fact in Facts:
		Key = Fact["id"]
		Scope, Row = inspect(Plan["roots"][Key], False)
		Listed = Fact.get("external_axioms", [])
		require(isinstance(Listed, list) and sorted(Listed) == Row["external_axioms"],
			f"{Key}: brief must show actual external axioms: {Row['external_axioms']}")
		Roots[Key] = Row
		for Name in Row["external_axioms"]:
			Used.setdefault(Name, set()).add(Scope)
		Claims.append(dict(id="fact:" + Key, verification="formal", statement=
			f"Compare submitted fact {Key} ({Fact['kind']}) and the blind readback of {Row['declaration']}. "
			"Check all definitions, quantifiers, scope, dependencies, and the exact conclusion including polarity. "
			"Reject weakened targets, hidden premises and observations presented as general proofs."))
	require(set(Citations) == set(Used), "missing or unused external citation; required: " + str(sorted(Used)))
	for Name, Item in Citations.items():
		require(Item["library_result"] == "no_callable_match", f"{Name}: use an available library result")
		for Key in ("citation", "locator"):
			Review.required_text(Item[Key], Key)
		Confirmation = include(Item["confirmation"], "independent published confirmation")
		Search = include(Item["search"], "library lookup evidence")
		require(Confirmation.strip() and Search.strip() and Confirmation != Search, "separate confirmation and lookup evidence required")
		Scope, Row = inspect(Item["manifest"], True)
		require(Row["declaration"] == Name and Used[Name] == {Scope}, f"{Name}: citation must be checked in the consuming module and environment")
		External[Name] = dict(Row, citation=Item["citation"], locator=Item["locator"])
		Claims.append(dict(id="citation:" + Name, verification="formal", statement=
			f"Audit external axiom {Name}. Check independent confirmation at the exact cited locator, "
			"the formal reading against the source including assumptions, and actual search for callable equivalents "
			"in the pinned libraries and relevant external libraries. Reject missing evidence, available results, "
			"artificially narrowed searches, conjectures, local gaps, "
			"circularity, or any strengthened or disguised target."))
	for Name, Source in Stage.items():
		if(Name.endswith(".lean")):
			require(Files[Source]["sha256"] in LeanFiles, f"Lean source outside verified snapshots: {Name}")
	Claims.append(dict(id="coverage", verification="formal", statement=
		"Check the entire submitted material against the inventory. Every mathematical assertion, including "
		"lemmas, counterexamples and finite results, must have Lean coverage. Flag omissions, unsupported prose "
		"or misleading claims of unconditional closure. Check how all cited axioms are used. "
		"Check that supplied Lean sources are the actual verified versions, not unrelated snapshot files."))
	BlindInputs = []
	for Name in Plan.get("definitions", []):
		include(Name, "definitions")
		BlindInputs.append(dict(Files[Lib.relative(Project, Lib.inside(Project, Name))], role="definitions"))
	def sheet(Data, Role):
		Raw = Lib.json_bytes(Data)
		PathName = ".lean-verify/checks/" + hash_bytes(Raw)[:24] + ".json"
		Lib.immutable_write(Lib.inside(Project, PathName), Raw)
		include(PathName, Role, hash_bytes(Raw))
		return Files[PathName]
	BlindInputs.append(sheet(Formal, "formal-statement"))
	Blind = dict(kind="formal-readback", author_ids=Plan["author_ids"], inputs=BlindInputs,
		claims=[dict(id=str(I), declaration=V["declaration"]) for I, V in enumerate(Formal, 1)])
	Summary = dict(roots=Roots, citations=External, status="LEAN_WITH_EXTERNAL_AXIOMS" if External else "LEAN_STRICT")
	sheet(Summary, "machine coverage and external premises")
	return Blind, Claims, Files, Stage, Summary, Formal, Folder, Brief.get("lang", "zh")


def approved(Project, Review, Spec, Bundle):
	Receipt = Review.verify_review_bundle(Project, Bundle)
	Folder, _, Packet, _ = Review.load_dispatch(Project, Bundle)
	require(Receipt["verdict"] == "APPROVED" and Receipt["kind"] == Spec["kind"], "review incomplete or rejected")
	require(Packet["author_ids"] == sorted(Spec["author_ids"]) and Packet["claims"] == Spec["claims"],
		"review has different authors or obligations")
	Bindings = {Item["path"]: (Item["role"], Item["sha256"]) for Item in Spec["inputs"]}
	require(Bindings == {K: (V["role"], V["sha256"]) for K, V in Packet["inputs"].items()},
		"review does not cover these exact inputs")
	return Receipt, Folder / "report.json"


def coverage_page(Summary, Lang):
	def tr(Zh, En):
		return En if Lang == "en" else Zh
	def code(Name):
		return "<code>" + escape(Name).replace("|", "&#124;") + "</code>"
	Lines = ["# " + tr("Lean 提交核验", "Lean submission"), "",
		tr("[交付材料]", "[Material]") + "(material/" + ("README.md" if "README.md" in Summary["files"] else "") + ") · "
		+ tr("[声明、出处与核验记录]", "[Declarations, citations and checks]") + "(LEAN.json)", "",
		tr("事实 | Lean 定理 | 额外引用公理", "Fact | Lean theorem | External axioms"), "---|---|---"]
	for Key, Row in Summary["roots"].items():
		Names = ", ".join(map(code, Row["external_axioms"])) or tr("无", "None")
		Lines.append(f"{Key} | {code(Row['declaration'])} | {Names}")
	if(Summary["citations"]):
		Lines.extend(["", tr("列出公理的定理仅在这些前提下通过 Lean 核验. 引用本身未由 Lean 证明.",
			"Theorems listing axioms are checked relative to those premises. Lean did not prove the cited results.")])
	return ("\n".join(Lines) + "\n").encode("utf-8")


def run_gate(Args, Review):
	Project = Args.project.resolve()
	Lib = Review.library
	Blind, Claims, Files, Stage, Summary, Formal, StageDir, Lang = prepare_inputs(Project, Args.plan, Review)
	if(Args.action == "readback"):
		return Review.create_packet(Project, Blind)
	Reader, Report = approved(Project, Review, Blind, Args.readback)
	# Keep the comparison packet shallow even on platforms with limited path lengths.
	Raw = Report.read_bytes()
	Short = ".lean-verify/checks/" + hash_bytes(Raw)[:24] + ".json"
	Lib.immutable_write(Lib.inside(Project, Short), Raw)
	Inputs = [*Files.values(), dict(path=Short, role="blind readback", sha256=hash_bytes(Raw))]
	Comparison = dict(kind="mathematics", author_ids=Blind["author_ids"] + [Reader["reviewer_id"]],
		claims=Claims, inputs=Inputs)
	if(Args.action == "review"):
		return Review.create_packet(Project, Comparison)
	Audit, _ = approved(Project, Review, Comparison, Args.review)
	require(Audit["reviewer_id"] != Reader["reviewer_id"], "separate reviewers required")
	Summary.update(schema="lean-submission/v1", declarations=Formal,
		readback=Reader["packet_sha256"], review=Audit["packet_sha256"],
		reviewers=[Reader["reviewer_id"], Audit["reviewer_id"]], trust=Audit["trust"],
		limitations={"readback": Reader["limitations"], "review": Audit["limitations"]},
		files={Name: Files[Source]["sha256"] for Name, Source in Stage.items()})
	if(Args.action == "seal"):
		Out = Args.out.resolve()
		require(not os.path.lexists(Args.out), "new output directory required")
		require(not Out.is_relative_to(StageDir), "output must be outside the staged material")
		with tempfile.TemporaryDirectory(dir=Out.parent) as Tmp:
			Packet = Path(Tmp) / "submission"
			for Name, Source in Stage.items():
				Raw = Lib.inside(Project, Source).read_bytes()
				require(hash_bytes(Raw) == Summary["files"][Name], "staged input changed: " + Name)
				Lib.immutable_write(Packet / "material" / Name, Raw)
			Lib.immutable_write(Packet / "LEAN.json", Lib.json_bytes(Summary))
			Lib.immutable_write(Packet / "README.md", coverage_page(Summary, Lang))
			Packet.rename(Out)
	return dict(status=Summary["status"], claims=len(Summary["roots"]),
		external_axioms=sorted(Summary["citations"]), review=Summary["review"],
		output=str(Out) if Args.action == "seal" else None)


def main():
	Parser = argparse.ArgumentParser(description=__doc__)
	Parser.add_argument("--project", type=Path, required=True)
	Parser.add_argument("--plan", required=True, help="project-relative coverage plan")
	Parser.add_argument("--review-tools", type=Path, required=True, help="trusted manage skill scripts directory")
	Commands = Parser.add_subparsers(dest="action", required=True)
	Commands.add_parser("readback")
	for Action in ("review", "check", "seal"):
		Command = Commands.add_parser(Action)
		Command.add_argument("--readback", required=True, help="accepted formal-readback bundle")
		if(Action != "review"):
			Command.add_argument("--review", required=True, help="accepted comparison and citation bundle")
		if(Action == "seal"):
			Command.add_argument("--out", type=Path, required=True)
	Args = Parser.parse_args()
	try:
		require((Args.review_tools / "research_review.py").is_file(), "trusted review tools missing")
		sys.path.insert(0, str(Args.review_tools.resolve()))
		import research_review
		Result = run_gate(Args, research_review)
		print(json.dumps(Result, ensure_ascii=False))
		return 0
	except (OSError, ImportError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as Error:
		print(json.dumps(dict(status="BLOCKED", reason=str(Error)), ensure_ascii=False))
		return 1


if(__name__ == "__main__"):
	sys.exit(main())
