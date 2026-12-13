#!/usr/bin/env python3
"""Lean file checks and exact, input-bound root verification. See v2-verification.md."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
import uuid
from pathlib import Path

from lean_runtime import _ArtifactBindingWindow, LeanRuntime, aggregate_results, bound_input_changes, full_output, hash_json, host_path, mask_lean_source, now_iso, result_status, run, scan_file, sha256_file, snapshot_exclusions, source_snapshot, tool_path, write_json
from lake_build_guard import acquire, release
from lean_evidence import TOOL_NAMES, bind_receipt

ALLOWED_AXIOMS = frozenset(("propext", "Classical.choice", "Quot.sound"))
SCRIPT_DIR = Path(__file__).resolve().parent
PROBE_TEMPLATE = SCRIPT_DIR / "LeanVerifyProbe.lean.template"
LAKE_BUILD_GUARD = SCRIPT_DIR / "lake_build_guard.py"
NAME_PATTERN = re.compile(r"[^\W\d]\w*(?:'*)?(?:\.[^\W\d]\w*(?:'*)?)*", re.UNICODE)



DAG_ENCODING = "lean-expr-dag-v2"
DAG_ENCODINGS = frozenset(("lean-expr-dag-v1", DAG_ENCODING))
DAG_CHILD_SLOTS = {"app": (1, 2), "lam": (2, 3), "forall": (2, 3), "let": (1, 2, 3), "projection": (3,), "mdata": (1,)}
DAG_ARITIES = {"bvar": 2, "fvar": 2, "mvar": 2, "sort": 2, "const": 2, "app": 3, "lam": 4, "forall": 4, "let": 5, "literal": 2, "projection": 4, "mdata": 2}
SEMANTIC_NODE_KINDS = frozenset(("axiom", "theorem", "definition", "opaque", "inductive", "constructor", "recursor", "quotient_primitive"))


def validate_expression_node(Node, Metadata=False):
	if(not isinstance(Node, list) or not Node or not isinstance(Node[0], str) or DAG_ARITIES.get(Node[0]) != len(Node)):
		raise ValueError("invalid expression node arity/tag")
	Tag = Node[0]
	if(Tag == "mdata" and not Metadata):
		raise ValueError("invalid expression node metadata barrier in legacy/v1 transport")
	if(Tag in ("bvar", "projection") and (type(Node[1 if Tag == "bvar" else 2]) is not int or Node[1 if Tag == "bvar" else 2] < 0)):
		raise ValueError("invalid expression natural index")
	if(Tag in ("fvar", "mvar", "sort", "literal", "projection") and not isinstance(Node[1], str)):
		raise ValueError("invalid expression atom")
	if(Tag in ("lam", "forall") and Node[1] not in ("Lean.BinderInfo.default", "Lean.BinderInfo.implicit", "Lean.BinderInfo.strictImplicit", "Lean.BinderInfo.instImplicit")):
		raise ValueError("invalid expression binder kind")
	if(Tag == "const" and (not isinstance(Node[1], list) or len(Node[1]) != 2 or not isinstance(Node[1][0], str) or not isinstance(Node[1][1], list) or any(not isinstance(Level, str) for Level in Node[1][1]))):
		raise ValueError("invalid expression universe levels")
	if(Tag == "let" and type(Node[4]) is not bool):
		raise ValueError("invalid expression let dependency flag")
	return DAG_CHILD_SLOTS.get(Tag, ())


def validate_expression_tree(Value):
	Pending, Active = [(False, Value)], set()
	while(Pending):
		Leaving, Node = Pending.pop()
		if(Leaving):
			Active.remove(id(Node))
			continue
		Slots = validate_expression_node(Node)
		if(Slots):
			if(id(Node) in Active):
				raise ValueError("cyclic legacy expression tree")
			Active.add(id(Node))
			Pending.append((True, Node))
			Pending.extend((False, Node[Slot]) for Slot in reversed(Slots))
	return Value


def validate_expression_dag(Value):
	if(not isinstance(Value, dict) or set(Value) != {"encoding", "root", "nodes"} or not isinstance(Value["encoding"], str) or Value["encoding"] not in DAG_ENCODINGS):
		raise ValueError("invalid expression DAG envelope")
	Nodes, Root = Value["nodes"], Value["root"]
	if(not isinstance(Nodes, list) or not Nodes or type(Root) is not int or Root != len(Nodes) - 1):
		raise ValueError("invalid expression DAG root or node inventory")
	Keys = set()
	for Index, Node in enumerate(Nodes):
		Slots = validate_expression_node(Node, Value["encoding"] == DAG_ENCODING)
		for Slot in Slots:
			if(type(Node[Slot]) is not int or not 0 <= Node[Slot] < Index):
				raise ValueError("invalid expression DAG child; references must be earlier nodes")
		Key = json.dumps(Node, ensure_ascii=False, separators=(",", ":"))
		if(Key in Keys):
			raise ValueError("duplicate expression DAG node")
		Keys.add(Key)
	Seen, Pending = set(), [Root]
	while(Pending):
		Index = Pending.pop()
		if(Index in Seen):
			continue
		Seen.add(Index)
		Pending.extend(Nodes[Index][Slot] for Slot in DAG_CHILD_SLOTS.get(Nodes[Index][0], ()))
	if(len(Seen) != len(Nodes)):
		raise ValueError("unreachable expression DAG nodes")
	return Nodes


def expression_json_fragment_cache(Nodes):
	# Nodes have already passed full transport validation. Induction over their
	# backward child references establishes that each cached fragment is exactly
	# the original metadata-erased canonical byte stream for that node.
	Cache, Allocated = [], 0
	for Node in Nodes:
		if(Node[0] == "mdata"):
			Cache.append(Cache[Node[1]])
			continue
		Slots = DAG_CHILD_SLOTS.get(Node[0], ())
		Parts, Size = [], 2 + len(Node) - 1
		for Slot, Value in enumerate(Node):
			Part = Cache[Value] if Slot in Slots else json.dumps(Value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
			if(Part is None):
				Size = 4097
				break
			Parts.append(Part)
			Size += len(Part)
			if(Size > 4096):
				break
		if(Size <= 4096 and Allocated + Size <= 4 * 1024 * 1024):
			Fragment = b"[" + b",".join(Parts) + b"]"
			assert len(Fragment) == Size
			Cache.append(Fragment)
			Allocated += Size
		else:
			Cache.append(None)
	return Cache


def semantic_json_chunks(Data):
	# Expand only while hashing. Pending work and the output buffer are bounded by
	# graph depth/size, never by the unfolded expression-tree byte length.
	Pending = [("value", Data)]
	while(Pending):
		Action, Value = Pending.pop()
		if(Action == "raw"):
			yield Value
			continue
		if(Action == "ref"):
			Nodes, Index, Cache = Value
			if(Cache[Index] is not None):
				yield Cache[Index]
				continue
			Node = Nodes[Index]
			if(Node[0] == "mdata"):
				# Preserve the raw binder barrier in transport, but keep the original
				# complete canonical expression hash, which erased metadata.
				Pending.append(("ref", (Nodes, Node[1], Cache)))
				continue
			Slots = DAG_CHILD_SLOTS.get(Node[0], ())
			Pending.append(("raw", b"]"))
			for Slot in range(len(Node) - 1, -1, -1):
				Pending.append(("ref", (Nodes, Node[Slot], Cache)) if Slot in Slots else ("value", Node[Slot]))
				if(Slot):
					Pending.append(("raw", b","))
			yield b"["
			continue
		if(isinstance(Value, dict)):
			if("encoding" in Value or ("root" in Value and "nodes" in Value)):
				Nodes = validate_expression_dag(Value)
				Cache = expression_json_fragment_cache(Nodes)
				Pending.append(("ref", (Nodes, Value["root"], Cache)))
				continue
			Keys = sorted(Value)
			Pending.append(("raw", b"}"))
			for Index in range(len(Keys) - 1, -1, -1):
				Key = Keys[Index]
				Pending.append(("value", Value[Key]))
				Pending.append(("raw", b":"))
				Pending.append(("value", Key))
				if(Index):
					Pending.append(("raw", b","))
			yield b"{"
		elif(isinstance(Value, (list, tuple))):
			Pending.append(("raw", b"]"))
			for Index in range(len(Value) - 1, -1, -1):
				Pending.append(("value", Value[Index]))
				if(Index):
					Pending.append(("raw", b","))
			yield b"["
		else:
			yield json.dumps(Value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def hash_semantic_json(Data):
	Hasher = hashlib.sha256()
	Buffer = bytearray()
	for Chunk in semantic_json_chunks(Data):
		Buffer.extend(Chunk)
		if(len(Buffer) >= 65536):
			Hasher.update(Buffer)
			Buffer.clear()
	Hasher.update(Buffer)
	return Hasher.hexdigest()


def validate_name_inventory(Value, Role):
	if(not isinstance(Value, list) or any(not isinstance(Name, str) or not Name for Name in Value) or len(set(Value)) != len(Value)):
		raise ValueError("invalid " + Role + " inventory")
	return set(Value)


def expression_constants(Value, ProjectionDependencies=False):
	# Lean's foldConsts changed how .proj visits the structure name. The
	# compiled probe measures that behavior once, not per expression.
	if(isinstance(Value, dict)):
		Constants = {Node[1][0] for Node in Value["nodes"] if Node[0] == "const"}
		if(ProjectionDependencies):
			Constants.update(Node[1] for Node in Value["nodes"] if Node[0] == "projection")
		return Constants
	Constants, Seen, Pending = set(), set(), [Value]
	while(Pending):
		Node = Pending.pop()
		if(id(Node) in Seen):
			continue
		Seen.add(id(Node))
		if(Node[0] == "const"):
			Constants.add(Node[1][0])
		elif(ProjectionDependencies and Node[0] == "projection"):
			Constants.add(Node[1])
		Pending.extend(Node[Slot] for Slot in DAG_CHILD_SLOTS.get(Node[0], ()))
	return Constants


def expression_binder_kinds(Value):
	Nodes = Value["nodes"] if isinstance(Value, dict) else None
	Node = Nodes[Value["root"]] if Nodes is not None else Value
	Binders = []
	while(Node[0] == "forall"):
		Binders.append(Node[1])
		Node = Nodes[Node[3]] if Nodes is not None else Node[3]
	return Binders


def validate_dependency_closures(Statement, Actual, ProjectionDependencies=False):
	Nodes = {Node["name"]: Node for Node in Statement["dependencies"]}
	Seeds = expression_constants(Statement["type_expression"], ProjectionDependencies)
	def closure(Pending, Semantic):
		Seen, Pending = set(), list(Pending)
		while(Pending):
			Name = Pending.pop()
			if(Name in Seen):
				continue
			Seen.add(Name)
			if(Name not in Nodes):
				raise ValueError("reachable dependency is absent from expression dependency inventory: " + Name)
			Node = Nodes[Name]
			if(Node.get("missing") is True):
				continue
			if(Semantic):
				if("type_expression" not in Node):
					raise ValueError("semantic dependency requires type_expression: " + Name)
				if(set(Node["type_dependencies"]) != expression_constants(Node["type_expression"], ProjectionDependencies)):
					raise ValueError("semantic type dependencies disagree with complete expression: " + Name)
				if(Node["kind"] in ("definition", "opaque")):
					if("value_expression" not in Node):
						raise ValueError("semantic definition requires value_expression: " + Name)
					if(set(Node["body_dependencies"]) != expression_constants(Node["value_expression"], ProjectionDependencies)):
						raise ValueError("semantic body dependencies disagree with complete expression: " + Name)
				elif("value_expression" in Node):
					raise ValueError("native semantic declaration has no value_expression: " + Name)
			Pending.extend(Node["type_dependencies"])
			if(not Semantic or Node["kind"] != "theorem"):
				Pending.extend(Node["body_dependencies"])
		return Seen
	Semantic = closure(Seeds, True)
	if(Semantic != set(Statement["semantic_dependencies"])):
		raise ValueError("semantic dependency membership disagrees with reconstructed closure")
	if(Actual):
		Name = Statement["declaration"]
		Root = Nodes.get(Name)
		if(Root is None or Root.get("missing") is True):
			raise ValueError("actual declaration root is absent from dependency inventory")
		if(Root["kind"] != Statement["kind"] or Root["universes"] != Statement["universes"] or set(Root["type_dependencies"]) != Seeds):
			raise ValueError("actual declaration root disagrees with statement kind/universes/type dependencies")
		Full = closure([Name], False)
	else:
		Full = closure(Seeds, False)
	if(Full != set(Nodes)):
		raise ValueError("full dependency inventory disagrees with reconstructed closure")
	for Name, Node in Nodes.items():
		if(Name not in Semantic and any(Key in Node for Key in ("type_expression", "value_expression"))):
			raise ValueError("nonsemantic dependency unexpectedly has expression payload: " + Name)


def validate_statement_transport(Target):
	if("expression_transport" in Target):
		if(not isinstance(Target["expression_transport"], str) or Target["expression_transport"] not in DAG_ENCODINGS):
			raise ValueError("unsupported expression transport; an explicit null marker is not legacy")
		def Validate(Value):
			Nodes = validate_expression_dag(Value)
			if(Value["encoding"] != Target["expression_transport"]):
				raise ValueError("invalid expression DAG envelope: mixed transport versions")
			return Nodes
	else:
		Validate = validate_expression_tree
	Expected, Comparison = Target["expected_statement"], Target["comparison"]
	if(not isinstance(Comparison, dict) or (Expected is not None and not isinstance(Expected, dict))):
		raise ValueError("invalid expression statement inventory")
	if(Expected is None):
		if(Comparison != {"status": "not_requested"}):
			raise ValueError("unrequested expected statement has comparison fields or status")
	else:
		if(Comparison.get("status") not in ("matched", "mismatched")):
			raise ValueError("requested expected statement requires matched/mismatched comparison status")
		Flags = ("definitionally_equal", "universe_parameters_match", "binder_kinds_match")
		if(any(type(Comparison.get(Key)) is not bool for Key in Flags)):
			raise ValueError("comparison flags must be present booleans")
		if((Comparison["status"] == "matched") != all(Comparison[Key] for Key in Flags)):
			raise ValueError("comparison status contradicts exact comparison flags")
		if("expected_type_expression" not in Comparison):
			raise ValueError("requested comparison requires expected type expression")
	Expressions = []
	if(Expected is not None):
		Expressions.append(Comparison["expected_type_expression"])
	Statements = [Target, Expected] if Expected is not None else [Target]
	for Statement in Statements:
		Expressions.append(Statement["type_expression"])
		if(not isinstance(Statement["dependencies"], list)):
			raise ValueError("invalid expression dependency inventory")
		validate_name_inventory(Statement.get("semantic_dependencies"), "semantic dependency membership")
		validate_name_inventory(Statement.get("universes"), "universe parameter")
		Names = set()
		for Node in Statement["dependencies"]:
			if(not isinstance(Node, dict)):
				raise ValueError("invalid expression dependency node")
			Name = Node.get("name")
			if(not isinstance(Name, str) or not Name or Name in Names):
				raise ValueError("invalid or duplicate expression dependency name")
			Names.add(Name)
			if("missing" in Node and type(Node["missing"]) is not bool):
				raise ValueError("invalid missing-dependency flag")
			if(Node.get("missing") is not True):
				if(not isinstance(Node.get("kind"), str) or Node["kind"] not in SEMANTIC_NODE_KINDS):
					raise ValueError("invalid semantic dependency declaration kind")
				validate_name_inventory(Node.get("universes"), "dependency universe parameter")
				validate_name_inventory(Node.get("type_dependencies"), "dependency type edge")
				validate_name_inventory(Node.get("body_dependencies"), "dependency body edge")
				if(type(Node.get("unsafe")) is not bool):
					raise ValueError("invalid unsafe-dependency flag")
				if(Node["kind"] not in ("definition", "opaque", "theorem", "inductive") and Node["body_dependencies"]):
					raise ValueError("native declaration kind has no body dependencies: " + Name)
			Expressions.extend(Node[Key] for Key in ("type_expression", "value_expression") if Key in Node)
	for Expression in Expressions:
		Validate(Expression)
	for Statement in Statements:
		if(Statement.get("binder_kinds") != expression_binder_kinds(Statement["type_expression"])):
			raise ValueError("binder summary disagrees with complete raw type expression")
		Nodes = {Node["name"]: Node for Node in Statement["dependencies"]}
		for Node in Statement["dependencies"]:
			if(Node.get("missing") is not True and Node["kind"] == "inductive"):
				for Name in Node["body_dependencies"]:
					Child = Nodes.get(Name)
					if(Child is not None and Child.get("missing") is not True and Child["kind"] != "constructor"):
						raise ValueError("inductive body dependency is not a constructor: " + Name)
		ProjectionDependencies = Target.get("projection_dependencies", False)
		if(type(ProjectionDependencies) is not bool):
			raise ValueError("invalid projection dependency convention")
		validate_dependency_closures(Statement, Statement is Target, ProjectionDependencies)
	if(Expected is not None):
		if(hash_semantic_json(Comparison["expected_type_expression"]) != hash_semantic_json(Expected["type_expression"])):
			raise ValueError("comparison expected expression disagrees with expected statement")
		if(expression_binder_kinds(Comparison["expected_type_expression"]) != expression_binder_kinds(Expected["type_expression"])):
			raise ValueError("comparison expected binder spine disagrees with complete expected type expression")
		if("expected_universes" not in Comparison or Comparison["expected_universes"] != Expected["universes"]):
			raise ValueError("comparison expected universes disagree with expected statement")
		if(Comparison["universe_parameters_match"] != (len(Target["universes"]) == len(Expected["universes"]))):
			raise ValueError("comparison universe flag disagrees with parameter counts")
		if(Comparison["binder_kinds_match"] != (Target["binder_kinds"] == Expected["binder_kinds"])):
			raise ValueError("comparison binder flag disagrees with complete type spines")


TYPE_REPRESENTATIONS = ("flat-pp-all", "lean-kernel-scope-dag-v1")
SCOPED_TYPE_ENCODING = TYPE_REPRESENTATIONS[1]
SCOPED_CHILD_SLOTS = {"bvar": (), "sort": (), "const": (), "app": (1, 2), "lam": (3, 4), "forall": (3, 4), "let": (2, 3, 4), "literal": (), "projection": (3,)}
SCOPED_ARITIES = {"bvar": 2, "sort": 2, "const": 3, "app": 3, "lam": 5, "forall": 5, "let": 6, "literal": 2, "projection": 4}


def requested_type_representation(Contract):
	if(not isinstance(Contract, dict)):
		raise ValueError("type representation contract must be an object")
	Mode = Contract.get("type_representation", TYPE_REPRESENTATIONS[0])
	if(not isinstance(Mode, str) or Mode not in TYPE_REPRESENTATIONS):
		raise ValueError("unsupported type representation; choose an explicit supported encoding")
	if("type_representation_sha256" in Contract and (not isinstance(Contract["type_representation_sha256"], str) or not re.fullmatch(r"[a-f0-9]{64}", Contract["type_representation_sha256"]))):
		raise ValueError("type_representation_sha256 must be a lowercase SHA256 hex string")
	if(Mode == TYPE_REPRESENTATIONS[0] and "type_representation_sha256" in Contract):
		raise ValueError("a scoped representation digest cannot bind flat output")
	return Mode


def scoped_chunk_scope(Tag):
	if(Tag == "bvar"):
		return "index 0 is the nearest surrounding binder"
	if(Tag in ("lam", "forall")):
		return "domain uses current scope; body pushes this typed binder"
	if(Tag == "let"):
		return "domain and value use current scope; body pushes this typed let binder"
	return "all children use current scope"


def validate_type_representation(Target, Contract):
	"""Reconstruct the complete scoped IR independently of the native success flags."""
	Mode = requested_type_representation(Contract)
	Observed = requested_type_representation({"type_representation": Target.get("type_representation", TYPE_REPRESENTATIONS[0])})
	if(Observed != Mode):
		raise ValueError("type representation does not match the explicit target contract")
	if(Mode == TYPE_REPRESENTATIONS[0]):
		if("type_view" in Target or "type_representation_sha256" in Target):
			raise ValueError("flat output cannot carry scoped type evidence")
		return None
	View = Target.get("type_view")
	Fields = {"encoding", "declaration", "universes", "root", "nodes", "type_expression", "all_nodes_reconstructed", "root_structurally_equal", "original_transport_equal", "atomic_ppExpr_calls", "compound_ppExpr_calls"}
	if(not isinstance(View, dict) or set(View) != Fields or View.get("encoding") != SCOPED_TYPE_ENCODING):
		raise ValueError("unknown or incomplete scoped type envelope")
	if(View["declaration"] != Target.get("declaration") or View["universes"] != Target.get("universes")):
		raise ValueError("scoped type declaration/universe identity mismatch")
	validate_name_inventory(View["universes"], "scoped type universe parameter")
	if(any(View[Key] is not True for Key in ("all_nodes_reconstructed", "root_structurally_equal", "original_transport_equal"))):
		raise ValueError("missing native structural reconstruction bridges")
	Original = Target.get("type_expression")
	validate_expression_dag(Original)
	if(Original["encoding"] != DAG_ENCODING or View["type_expression"] != Original):
		raise ValueError("scoped type must retain the complete original v2 type_expression")
	Rows, Root = View["nodes"], View["root"]
	if(not isinstance(Rows, list) or not Rows or type(Root) is not int or Root != len(Rows) - 1):
		raise ValueError("incomplete scoped type node/root inventory")
	Canonical, CanonicalIds, CanonicalKeys, Demands = [], [], {}, []
	Atoms = 0
	for Index, Row in enumerate(Rows):
		if(not isinstance(Row, dict) or set(Row) != {"constructor", "scope", "atomic_pp_all"}):
			raise ValueError("invalid scoped readable row fields")
		Node = Row["constructor"]
		if(not isinstance(Node, list) or not Node or not isinstance(Node[0], str) or SCOPED_ARITIES.get(Node[0]) != len(Node)):
			raise ValueError("unsupported or incomplete scoped type constructor")
		Tag = Node[0]
		if(Row["scope"] != scoped_chunk_scope(Tag)):
			raise ValueError("incorrect scoped binder interpretation")
		for Slot in SCOPED_CHILD_SLOTS[Tag]:
			if(type(Node[Slot]) is not int or not 0 <= Node[Slot] < Index):
				raise ValueError("scoped type child must refer to an earlier node")
		if(Tag == "bvar" and (type(Node[1]) is not int or Node[1] < 0)):
			raise ValueError("invalid scoped bound index")
		if(Tag in ("sort", "literal") and not isinstance(Node[1], str)):
			raise ValueError("missing complete scoped atomic payload")
		if(Tag == "const" and (not isinstance(Node[1], str) or not isinstance(Node[2], list) or any(not isinstance(Level, str) for Level in Node[2]))):
			raise ValueError("missing scoped constant name or universes")
		if(Tag in ("lam", "forall") and (not isinstance(Node[1], str) or Node[2] not in ("Lean.BinderInfo.default", "Lean.BinderInfo.implicit", "Lean.BinderInfo.strictImplicit", "Lean.BinderInfo.instImplicit"))):
			raise ValueError("missing scoped binder name or kind")
		if(Tag == "let" and (not isinstance(Node[1], str) or type(Node[5]) is not bool)):
			raise ValueError("missing scoped let name or dependency flag")
		if(Tag == "projection" and (not isinstance(Node[1], str) or type(Node[2]) is not int or Node[2] < 0)):
			raise ValueError("missing scoped projection data")
		Atomic = Tag in ("sort", "const", "literal")
		AtomicText = Row["atomic_pp_all"]
		if((Atomic and (not isinstance(AtomicText, str) or not AtomicText or "⋯" in AtomicText or AtomicText == "failed to pretty print expression (use 'set_option pp.rawOnError true' for raw representation)")) or (not Atomic and AtomicText is not None)):
			raise ValueError("atomic output omitted or compound printer evidence present")
		Atoms += int(Atomic)
		if(Tag == "const"):
			Normal = ["const", [Node[1], Node[2]]]
		elif(Tag in ("lam", "forall")):
			Normal = [Tag, Node[2], CanonicalIds[Node[3]], CanonicalIds[Node[4]]]
		elif(Tag == "let"):
			Normal = ["let", CanonicalIds[Node[2]], CanonicalIds[Node[3]], CanonicalIds[Node[4]], Node[5]]
		elif(Tag == "app"):
			Normal = ["app", CanonicalIds[Node[1]], CanonicalIds[Node[2]]]
		elif(Tag == "projection"):
			Normal = ["projection", Node[1], Node[2], CanonicalIds[Node[3]]]
		else:
			Normal = list(Node)
		Key = json.dumps(Normal, ensure_ascii=False, separators=(",", ":"))
		if(Key not in CanonicalKeys):
			CanonicalKeys[Key] = len(Canonical)
			Canonical.append(Normal)
		CanonicalIds.append(CanonicalKeys[Key])
		if(Tag == "bvar"):
			Demand = Node[1] + 1
		elif(Tag in ("lam", "forall")):
			Demand = max(Demands[Node[3]], max(0, Demands[Node[4]] - 1))
		elif(Tag == "let"):
			Demand = max(Demands[Node[2]], Demands[Node[3]], max(0, Demands[Node[4]] - 1))
		else:
			Demand = max((Demands[Node[Slot]] for Slot in SCOPED_CHILD_SLOTS[Tag]), default=0)
		Demands.append(Demand)
	if(Demands[Root] != 0):
		raise ValueError("scoped reconstruction has loose bound variables")
	Reached, Pending = set(), [Root]
	while(Pending):
		Index = Pending.pop()
		if(Index in Reached):
			continue
		Reached.add(Index)
		Node = Rows[Index]["constructor"]
		Pending.extend(Node[Slot] for Slot in SCOPED_CHILD_SLOTS[Node[0]])
	if(len(Reached) != len(Rows)):
		raise ValueError("extra or unreachable scoped type rows")
	Transported = {"encoding": DAG_ENCODING, "root": CanonicalIds[Root], "nodes": Canonical}
	if(Transported != Original):
		raise ValueError("scoped readable IR does not reconstruct the complete original type_expression")
	if(type(View["atomic_ppExpr_calls"]) is not int or View["atomic_ppExpr_calls"] != Atoms or type(View["compound_ppExpr_calls"]) is not int or View["compound_ppExpr_calls"] != 0):
		raise ValueError("scoped atomic/compound printer inventory mismatch")
	Display = Target.get("actual_type")
	if(not isinstance(Display, str) or not Display.endswith("\n") or "⋯" in Display):
		raise ValueError("complete scoped readable type unavailable")
	Lines = Display[:-1].split("\n")
	if(len(Lines) != len(Rows) + 3 or Lines[0] != Mode or not Lines[1].startswith("universes ") or Lines[2] != "root " + str(Root)):
		raise ValueError("incomplete scoped readable header or row inventory")
	if(json.loads(Lines[1][10:]) != View["universes"]):
		raise ValueError("scoped readable universe inventory mismatch")
	for Index, Row in enumerate(Rows):
		Prefix = "@" + str(Index) + " := "
		if(not Lines[Index + 3].startswith(Prefix) or json.loads(Lines[Index + 3][len(Prefix):]) != Row):
			raise ValueError("scoped readable row differs from the complete constructor/atomic text")
	Digest = hash_json({"encoding": Mode, "view": View, "actual_type": Display})
	if("type_representation_sha256" in Target and Target["type_representation_sha256"] != Digest):
		raise ValueError("scoped type representation digest mismatch")
	if("type_representation_sha256" in Contract and Contract["type_representation_sha256"] != Digest):
		raise ValueError("scoped type representation contract digest mismatch")
	return Digest


def valid_name(Name):
	if(not isinstance(Name, str) or not NAME_PATTERN.fullmatch(Name)):
		raise ValueError(f"unsupported Lean name spelling: {Name!r}; use an ordinary fully qualified name")
	return Name


def dependency_paths(Result, Suffix):
	Names = [Line.strip() for Line in full_output(Result).splitlines() if Line.strip()]
	if(any(not Name.endswith(Suffix) for Name in Names)):
		raise ValueError("unsupported Lean dependency output; see the retained compiler log")
	return [host_path(Name).resolve() for Name in Names]


def source_imports(Result, Root):
	Imports = json.loads(full_output(Result))
	if(not isinstance(Imports, list)):
		raise ValueError("Lean import header output is not an array")
	Sources = []
	for Item in Imports:
		Parts = Item["components"]
		if(not Parts or any(not isinstance(Part, str) or not Part or Part in (".", "..") or "/" in Part or "\\" in Part for Part in Parts)):
			raise ValueError("module name cannot be mapped safely to a local source")
		Source = Root.joinpath(*Parts).with_suffix(".lean")
		# Append the extension; a quoted name component can itself contain a dot.
		Source = Source.parent / (Parts[-1] + ".lean")
		if(not Source.resolve().is_relative_to(Root) or Source.resolve().is_relative_to(Root / ".lake")):
			raise ValueError("import source escapes the current project source tree")
		Sources.append(Source.resolve() if Source.is_file() else None)
	return Imports, Sources


def compile_local_tree(Runtime, FilePath, WorkDir, Timeout):
	return _compile_local_sources(Runtime, [FilePath], WorkDir, Timeout, None, None)


class ForestInputGuards(tuple):
	"""Two explicit batch phases in the existing seven-argument forest adapter."""
	__slots__ = ()

	def __new__(Class, FinalGuard, RecheckGuard):
		if(not callable(FinalGuard) or not callable(RecheckGuard)):
			raise ValueError("forest input guard bundle requires both explicit phase handlers")
		return tuple.__new__(Class, (FinalGuard, RecheckGuard))

	def __call__(self, Sources, Library, CheckInputs):
		return self[0](Sources, Library, CheckInputs)

	def recheck(self, Sources, Library, CheckInputs, Deadline):
		return self[1](Sources, Library, CheckInputs, Deadline)


def compile_local_forest(Runtime, FilePaths, WorkDir, Timeout, EpochGuard, InputGuard, FinalInputGuard, RecheckInputGuard=None):
	"""One development action; input guards use the existing complete metadata inventory."""
	if(isinstance(FinalInputGuard, ForestInputGuards)):
		if(RecheckInputGuard is not None):
			raise ValueError("forest input guards specify duplicate recheck handlers")
		RecheckInputGuard = FinalInputGuard.recheck
	if(not callable(EpochGuard) or not callable(InputGuard) or not callable(FinalInputGuard)
		or (RecheckInputGuard is not None and not callable(RecheckInputGuard))):
		raise ValueError("same-action forest requires current epoch, complete input and final aggregate guards")
	return _compile_local_sources(Runtime, list(FilePaths), WorkDir, Timeout, EpochGuard, InputGuard, FinalInputGuard, RecheckInputGuard)


def _compile_local_sources(Runtime, FilePaths, WorkDir, Timeout, EpochGuard, InputGuard, FinalInputGuard=None, RecheckInputGuard=None):
	Library = WorkDir / "lib"
	Commands = []
	Visiting = set()
	Completed = {}
	Seals = {}
	Forest = EpochGuard is not None

	def failed(Source, Reason):
		Commands.append({"status": "failed", "exit_code": None, "kind": "development_forest_binding",
			"reason": Reason, "file": str(Source), "exact_root_passed": False})
		return False

	try:
		Library.mkdir(parents=True, exist_ok=not Forest)
	except OSError as Error:
		if(not Forest):
			raise
		failed(Runtime.Root, "forest requires a new exclusive output library: " + str(Error))
		return Library, Commands

	def current_epoch():
		Value = EpochGuard()
		Required = {"project", "library", "sources", "environment_sha256", "configuration_hashes", "binary_hashes",
			"command", "command_binary_bindings", "command_environment_sha256", "search_paths", "loaded_tool_hashes", "loaded_code_hashes"}
		if(not isinstance(Value, dict) or not Required.issubset(Value)
			or Value["project"] != str(Runtime.Root.resolve()) or Value["library"] != str(Library.resolve())
			or any(not isinstance(Value[Key], dict) or not Value[Key] for Key in ("sources", "binary_hashes", "command_binary_bindings", "loaded_tool_hashes", "loaded_code_hashes"))):
			raise ValueError("incomplete same-action forest source/code/environment epoch")
		return json.loads(json.dumps(Value, sort_keys=True))

	try:
		Epoch = current_epoch() if Forest else None
	except (OSError, ValueError, TypeError, KeyError, RuntimeError) as Error:
		failed(Runtime.Root, str(Error))
		return Library, Commands

	def require_epoch():
		if(Forest and current_epoch() != Epoch):
			raise ValueError("same-action forest source, loaded tools or environment changed")

	def artifact_parts(Olean, Window=None):
		if(Window is not None):
			return Window.parts(Olean)
		Olean = Path(Olean).resolve()
		Parts = [Olean, Path(str(Olean) + ".server"), Path(str(Olean) + ".private"), Olean.with_suffix(".ir")]
		Bindings = []
		for Part in Parts:
			if(Part.exists() and not Part.is_file()):
				raise ValueError("compiled forest artifact is not a file")
			Bindings.append({"path": str(Part.resolve()), "sha256": sha256_file(Part) if Part.is_file() else None})
		if(Bindings[0]["sha256"] is None):
			raise ValueError("compiled forest artifact is missing: " + str(Olean))
		return Bindings

	def complete_inputs(Source, Resolved, Value=None, Window=None):
		if(Value is None):
			Value = InputGuard(Source, Library)
		if(not isinstance(Value, dict) or Value.get("schema") != "same-action-forest-input-binding/v1"
			or Value.get("complete_transitive_inventory") is not True or Value.get("source_sha256") != sha256_file(Source)
			or not isinstance(Value.get("producer_epoch_sha256"), str) or len(Value["producer_epoch_sha256"]) != 64
			or not isinstance(Value.get("artifacts"), dict) or not Value["artifacts"]):
			raise ValueError("complete compile-time input inventory is unavailable; forest reuse is forbidden")
		Artifacts = Value["artifacts"]
		Bases = set()
		Canonical = {}
		for Name, Row in Artifacts.items():
			if(not isinstance(Name, str) or not isinstance(Row, dict) or not isinstance(Row.get("path"), str)
				or not isinstance(Row.get("sha256"), str) or len(Row["sha256"]) != 64):
				raise ValueError("invalid complete forest input binding")
			if(Window is None):
				Part = Path(Row["path"]).resolve()
				CurrentDigest = sha256_file(Part) if Part.is_file() else None
			else:
				Current = Window.bind(Row["path"], True)
				Part, CurrentDigest = Path(Current["path"]), Current["sha256"]
			if(CurrentDigest != Row["sha256"]):
				raise ValueError("forest compile-time imported artifact bytes changed")
			Canonical[Name] = {"path": str(Part), "sha256": Row["sha256"]}
			Text = str(Part)
			if(Text.endswith(".olean.server")):
				Bases.add(Path(Text[:-len(".server")]))
			elif(Text.endswith(".olean.private")):
				Bases.add(Path(Text[:-len(".private")]))
			elif(Text.endswith(".olean")):
				Bases.add(Part)
			elif(Text.endswith(".ir")):
				Bases.add(Part.with_suffix(".olean"))
			else:
				raise ValueError("unsupported forest imported artifact part")
		for Part in Resolved:
			if(str(Part.resolve()) not in {Row["path"] for Row in Canonical.values()}):
				raise ValueError("direct Lean resolution is absent from the complete compile-time inventory")
		return {"source_sha256": Value["source_sha256"], "producer_epoch_sha256": Value["producer_epoch_sha256"],
			"artifacts": Canonical, "parts": {str(Base): artifact_parts(Base, Window) for Base in sorted(Bases)}}

	def discover(Source, Reuse=False):
		Discovery = Runtime.source_dependencies(Source, WorkDir, Timeout)
		Discovery.update(kind="source_dependencies", file=str(Source.relative_to(Runtime.Root)))
		if(Reuse):
			Discovery["forest_reuse_recheck"] = True
		Commands.append(Discovery)
		if(result_status(Discovery) != "passed"):
			Discovery["reason"] = "Lean import header parsing failed or is unsupported by this compiler; no source freshness claim was made"
			return None
		try:
			Imports, Dependencies = source_imports(Discovery, Runtime.Root)
		except (ValueError, KeyError, TypeError) as Failure:
			Discovery.update(status="unavailable", reason=str(Failure))
			return None
		Discovery["local_sources"] = [str(Dependency.relative_to(Runtime.Root)) for Dependency in Dependencies if Dependency is not None]
		return Imports, Dependencies

	def resolve(Source, Dependencies, Reuse=False):
		Resolution = Runtime.execute(["--deps", tool_path(Source, Runtime.Command)], Timeout, [Library])
		Resolution.update(kind="import_resolution", file=str(Source.relative_to(Runtime.Root)))
		if(Reuse):
			Resolution["forest_reuse_recheck"] = True
		Commands.append(Resolution)
		if(result_status(Resolution) != "passed"):
			return None
		try:
			Resolved = dependency_paths(Resolution, ".olean")
			if(len(Dependencies) != len(Resolved)):
				raise ValueError("source and artifact dependency discovery disagree")
			for Dependency, Artifact in zip(Dependencies, Resolved):
				if(Dependency is not None and Artifact != (Library / Dependency.relative_to(Runtime.Root)).with_suffix(".olean").resolve()):
					raise ValueError("project-local import did not resolve to its fresh build: " + str(Dependency))
		except ValueError as Failure:
			Resolution.update(status="unavailable", reason=str(Failure))
			return None
		return Resolved

	def recheck_seal(Source, Checked, Pending=None):
		require_epoch()
		if(Source in Checked):
			return
		Seal = Seals[Source]
		if(not Source.is_file() or sha256_file(Source) != Seal["source_sha256"]
			or artifact_parts(Seal["olean"]) != Seal["generated_parts"]):
			raise ValueError("compiled forest source or generated object bytes changed")
		Parsed = discover(Source, True)
		if(Parsed is None):
			raise ValueError("reused forest source could not be freshly parsed")
		Imports, Dependencies = Parsed
		if(Imports != Seal["imports"] or [str(PathValue) if PathValue is not None else None for PathValue in Dependencies] != Seal["dependencies"]):
			raise ValueError("reused forest source parser imports changed")
		Checked.add(Source)
		for Dependency in Dependencies:
			if(Dependency is not None):
				recheck_seal(Dependency, Checked, Pending)
		Resolved = resolve(Source, Dependencies, True)
		if(Resolved is None or [str(Part) for Part in Resolved] != Seal["resolved"]):
			raise ValueError("reused forest current Lean import resolution changed")
		if(Pending is None):
			if(complete_inputs(Source, Resolved) != Seal["inputs"]):
				raise ValueError("reused forest full transitive input paths or bytes changed")
		else:
			Pending[Source] = [str(Part) for Part in Resolved]
		require_epoch()
		if(artifact_parts(Seal["olean"]) != Seal["generated_parts"]):
			raise ValueError("generated forest object bytes changed during reuse checks")

	def recheck_seal_batch(Source):
		# This set and its pending inputs belong to one reuse closure only.
		# Native header/deps observations remain; no new local object is compiled.
		import time
		Pending = {}
		recheck_seal(Source, set(), Pending)
		ExpectedKeys = [str(Part) for Part in Pending]
		if(not ExpectedKeys):
			raise ValueError("empty reused forest closure")
		# One absolute inventory deadline also covers the post-return byte checks.
		Deadline = time.monotonic() + Timeout
		def check_recheck_deadline():
			Remaining = Deadline - time.monotonic()
			if(Remaining <= 0):
				raise ValueError("reused forest input batch exceeded its action timeout")
			return Remaining
		ConsumedInputs = None
		ComparisonState = {"calls": 0, "completed": False, "failed": False}
		def compare_reused_snapshot(Values, CheckDeadline):
			if(not callable(CheckDeadline) or not isinstance(Values, dict)
				or list(Values) != ExpectedKeys or any(not isinstance(Value, dict) for Value in Values.values())):
				raise ValueError("missing exact reused forest input comparison")
			CheckDeadline()
			check_recheck_deadline()
			require_epoch()
			Snapshot = json.loads(json.dumps(Values, ensure_ascii=False))
			Window = _ArtifactBindingWindow(CheckDeadline)
			for Part, Resolved in Pending.items():
				CheckDeadline()
				check_recheck_deadline()
				Seal = Seals[Part]
				if(not Part.is_file() or sha256_file(Part) != Seal["source_sha256"]
					or artifact_parts(Seal["olean"], Window) != Seal["generated_parts"]):
					raise ValueError("reused forest source or generated bytes changed before input consumption")
				if(complete_inputs(Part, [Path(Name) for Name in Resolved], Snapshot[str(Part)], Window) != Seal["inputs"]):
					raise ValueError("reused forest complete transitive input paths or bytes changed")
				CheckDeadline()
			Window.finish()
			# Preserve the legacy ordering: epoch, then a terminal generated-part
			# reread. Generated objects are intentionally outside the source epoch.
			for Part in Pending:
				CheckDeadline()
				check_recheck_deadline()
				require_epoch()
				Seal = Seals[Part]
				if(not Part.is_file() or sha256_file(Part) != Seal["source_sha256"]
					or artifact_parts(Seal["olean"]) != Seal["generated_parts"]):
					raise ValueError("reused forest source or generated bytes changed after terminal epoch check")
				CheckDeadline()
				check_recheck_deadline()
			return Snapshot
		def check_reused_inputs(Values, CheckDeadline):
			nonlocal ConsumedInputs
			ComparisonState["calls"] += 1
			if(ComparisonState["calls"] != 1 or ComparisonState["failed"]):
				ComparisonState["failed"] = True
				ComparisonState["completed"] = False
				ConsumedInputs = None
				raise ValueError("reused forest comparison callback invoked more than once")
			try:
				Snapshot = compare_reused_snapshot(Values, CheckDeadline)
				CheckDeadline()
				check_recheck_deadline()
			except BaseException:
				ComparisonState["failed"] = True
				ComparisonState["completed"] = False
				ConsumedInputs = None
				raise
			ConsumedInputs = Snapshot
			ComparisonState["completed"] = True
		Batch = RecheckInputGuard(list(Pending), Library, check_reused_inputs, Deadline)
		check_recheck_deadline()
		if(not isinstance(Batch, dict) or set(Batch) != {"schema", "phase", "inputs", "evidence"}
			or Batch["schema"] != "same-action-forest-recheck-input-batch/v1"
			or Batch["phase"] != "same-action-forest-recheck" or not isinstance(Batch["inputs"], dict)
			or list(Batch["inputs"]) != ExpectedKeys or ConsumedInputs is None or Batch["inputs"] != ConsumedInputs
			or not isinstance(Batch["evidence"], dict) or ComparisonState["calls"] != 1
			or not ComparisonState["completed"] or ComparisonState["failed"]):
			raise ValueError("missing exact per-source reused forest aggregate inputs")
		# Producer completion/close/publication has now ended. Open a NEW binding
		# window and retain the original InputGuard-returned transitive reread.
		ReturnedInputs = compare_reused_snapshot(Batch["inputs"], check_recheck_deadline)
		if(ReturnedInputs != ConsumedInputs):
			raise ValueError("reused forest inputs changed after producer return")
		check_recheck_deadline()
		Commands.append({"status": "passed", "exit_code": 0, "kind": "development_forest_recheck_batch",
			"scope": "one freshly observed reuse closure with callback and post-return compiler-time comparisons; not a kernel execution",
			"phase": Batch["phase"], "sources": ExpectedKeys, "input_batch_evidence": Batch["evidence"],
			"exact_root_passed": False})

	def compile_file(Source):
		Source = Path(Source).resolve()
		try:
			require_epoch()
			if(Source in Visiting):
				Commands.append({"status": "failed", "exit_code": None, "reason": "cyclic local imports", "file": str(Source)})
				return False
			if(Source in Completed):
				if(Forest and Completed[Source]):
					if(RecheckInputGuard is None):
						recheck_seal(Source, set())
					else:
						recheck_seal_batch(Source)
					Commands.append({"status": "passed", "exit_code": 0, "kind": "development_forest_reuse", "file": str(Source.relative_to(Runtime.Root)),
						"scope": "same-action source, parser, current resolution and full transitive byte recheck; not a new kernel execution",
						"seal_sha256": hash_json(Seals[Source]), "exact_root_passed": False})
				return Completed[Source]
			if(not Source.is_relative_to(Runtime.Root)):
				raise ValueError("target and project-local imports must be inside the project")
			if(not Source.is_file()):
				Commands.append({"status": "missing", "exit_code": None, "reason": "target file not found", "file": str(Source)})
				return False
			Visiting.add(Source)
			SourceHash = sha256_file(Source) if Forest else None
			Parsed = discover(Source)
			if(Parsed is None):
				return False
			Imports, Dependencies = Parsed
			for Dependency in Dependencies:
				if(Dependency is not None and not compile_file(Dependency)):
					Completed[Source] = False
					return False
			Resolved = resolve(Source, Dependencies)
			if(Resolved is None):
				return False
			Inputs = complete_inputs(Source, Resolved) if Forest else None
			require_epoch()
			Relative = Source.relative_to(Runtime.Root)
			Olean = (Library / Relative).with_suffix(".olean")
			Olean.parent.mkdir(parents=True, exist_ok=True)
			if(Forest and any(Part.exists() for Part in [Olean, Path(str(Olean) + ".server"), Path(str(Olean) + ".private"), Olean.with_suffix(".ir")])):
				return failed(Source, "expected forest output already exists before this compilation")
			Command = Runtime.execute(["-R", tool_path(Runtime.Root, Runtime.Command), "-o", tool_path(Olean, Runtime.Command), tool_path(Source, Runtime.Command)], Timeout, [Library])
			Command.update(kind="target", file=str(Relative), olean=str(Olean))
			Commands.append(Command)
			Passed = result_status(Command) == "passed" and Olean.is_file()
			if(result_status(Command) == "passed" and not Olean.is_file()):
				Command.update(status="unknown", reason="compiler returned without expected artifact")
			if(Passed and Forest):
				Generated = artifact_parts(Olean)
				After = complete_inputs(Source, Resolved)
				require_epoch()
				if(Inputs != After or SourceHash != sha256_file(Source) or Generated != artifact_parts(Olean)):
					return failed(Source, "source or complete transitive artifact bytes changed during local compilation")
				Seals[Source] = {"source_sha256": SourceHash, "imports": json.loads(json.dumps(Imports)),
					"dependencies": [str(Part) if Part is not None else None for Part in Dependencies], "resolved": [str(Part) for Part in Resolved],
					"inputs": Inputs, "olean": str(Olean.resolve()), "generated_parts": Generated,
					"compiler_job": Command.get("job_record"), "epoch_sha256": hash_json(Epoch)}
			Completed[Source] = Passed
			return Passed
		except (OSError, ValueError, TypeError, KeyError, RuntimeError) as Error:
			if(not Forest):
				raise
			Completed[Source] = False
			return failed(Source, str(Error))
		finally:
			Visiting.discard(Source)

	for FilePath in FilePaths:
		if(not compile_file(FilePath)):
			break
	else:
		if(Forest):
			try:
				require_epoch()
				for Source, Seal in Seals.items():
					if(sha256_file(Source) != Seal["source_sha256"] or artifact_parts(Seal["olean"]) != Seal["generated_parts"]):
						raise ValueError("forest source or generated bytes changed before final batch")
				ExpectedKeys = [str(Source) for Source in Seals]
				ConsumedInputs = None
				def check_final_inputs(Values, CheckDeadline):
					nonlocal ConsumedInputs
					if(ConsumedInputs is not None or not callable(CheckDeadline) or not isinstance(Values, dict) or list(Values) != ExpectedKeys
						or any(not isinstance(Value, dict) for Value in Values.values())):
						raise ValueError("missing exact once-only precommit compiler-time input comparison")
					CheckDeadline()
					require_epoch()
					Window = _ArtifactBindingWindow(CheckDeadline)
					for Source, Seal in Seals.items():
						CheckDeadline()
						if(sha256_file(Source) != Seal["source_sha256"] or artifact_parts(Seal["olean"], Window) != Seal["generated_parts"]):
							raise ValueError("forest source or generated bytes changed before final input consumption")
						if(complete_inputs(Source, [Path(Part) for Part in Seal["resolved"]], Values[str(Source)], Window) != Seal["inputs"]):
							raise ValueError("forest complete transitive resolution or bytes changed before final input consumption")
						CheckDeadline()
					Window.finish()
					require_epoch()
					CheckDeadline()
					ConsumedInputs = json.loads(json.dumps(Values, ensure_ascii=False))
					CheckDeadline()
				FinalBatch = FinalInputGuard(list(Seals), Library, check_final_inputs)
				if(not isinstance(FinalBatch, dict) or set(FinalBatch) != {"schema", "phase", "inputs", "evidence"}
					or FinalBatch["schema"] != "same-action-forest-final-input-batch/v1" or FinalBatch["phase"] != "final-forest-completion"
					or not isinstance(FinalBatch["inputs"], dict) or list(FinalBatch["inputs"]) != ExpectedKeys
					or any(not isinstance(Value, dict) for Value in FinalBatch["inputs"].values())
					or ConsumedInputs is None or FinalBatch["inputs"] != ConsumedInputs):
					raise ValueError("missing exact per-source final forest aggregate inputs")
				Evidence = FinalBatch["evidence"]
				if(not isinstance(Evidence, dict) or set(Evidence) != {"batch_manifest", "batch_summary", "consumers"}
					or not isinstance(Evidence["consumers"], dict) or list(Evidence["consumers"]) != ExpectedKeys):
					raise ValueError("incomplete final forest per-source batch evidence")
				def require_final_evidence():
					Rows = [Evidence["batch_manifest"], Evidence["batch_summary"]]
					for Key in ExpectedKeys:
						Consumer = Evidence["consumers"][Key]
						if(not isinstance(Consumer, dict) or set(Consumer) != {"manifest", "summary"}):
							raise ValueError("incomplete final forest consumer evidence")
						Rows.extend([Consumer["manifest"], Consumer["summary"]])
					for Row in Rows:
						if(not isinstance(Row, dict) or set(Row) != {"path", "sha256"} or not isinstance(Row["path"], str)
							or not isinstance(Row["sha256"], str) or len(Row["sha256"]) != 64
							or not Path(Row["path"]).is_file() or sha256_file(Row["path"]) != Row["sha256"]):
							raise ValueError("final forest projection evidence paths or bytes changed")
				require_final_evidence()
				require_epoch()
				ExpectedParts = {}
				CompletionWindow = _ArtifactBindingWindow()
				for Source, Seal in Seals.items():
					if(sha256_file(Source) != Seal["source_sha256"] or artifact_parts(Seal["olean"], CompletionWindow) != Seal["generated_parts"]):
						raise ValueError("forest source or generated bytes changed before action completion")
					if(complete_inputs(Source, [Path(Part) for Part in Seal["resolved"]], FinalBatch["inputs"][str(Source)], CompletionWindow) != Seal["inputs"]):
						raise ValueError("forest complete transitive resolution or bytes changed before action completion")
					for Base, Parts in Seal["inputs"]["parts"].items():
						if(artifact_parts(Base, CompletionWindow) != Parts):
							raise ValueError("forest transitive imported bytes changed before action completion")
					for Parts in [Seal["generated_parts"], *Seal["inputs"]["parts"].values()]:
						for Part in Parts:
							if(Part["path"] in ExpectedParts and ExpectedParts[Part["path"]] != Part["sha256"]):
								raise ValueError("different compile-time forest artifact byte epochs")
							ExpectedParts[Part["path"]] = Part["sha256"]
				require_epoch()
				for Source, Seal in Seals.items():
					if(sha256_file(Source) != Seal["source_sha256"] or artifact_parts(Seal["olean"]) != Seal["generated_parts"]):
						raise ValueError("forest source or generated bytes changed during final metadata completion")
				for Name, Digest in ExpectedParts.items():
					if((Digest is None and Path(Name).exists()) or (Digest is not None and (not Path(Name).is_file() or sha256_file(Name) != Digest))):
						raise ValueError("forest artifact bytes changed during final completion checks")
				CompletionWindow.finish()
				require_final_evidence()
				require_epoch()
				Commands.append({"status": "passed", "exit_code": 0, "kind": "development_forest_seal",
					"scope": "compile-time and completed same-action transitive artifact identity; not a kernel replay",
					"artifact_bindings": ExpectedParts, "compilation_epoch": Epoch, "source_seals_sha256": hash_json({str(Source): Seal for Source, Seal in Seals.items()}),
					"final_input_batch": json.loads(json.dumps(Evidence)), "exact_root_passed": False})
			except (OSError, ValueError, TypeError, KeyError, RuntimeError) as Error:
				failed(Runtime.Root, str(Error))
	return Library, Commands



def module_artifacts(Modules, ExcludedModules=()):
	Files = {}
	Missing = []
	for Module in Modules:
		if(Module["module"] in ExcludedModules):
			continue
		Olean = host_path(Module["olean"])
		for Suffix in ("", ".server", ".private"):
			FilePath = Path(str(Olean) + Suffix)
			if(FilePath.is_file()):
				Files[Module["module"] + Suffix] = {"path": str(FilePath), "sha256": sha256_file(FilePath), "mtime_ns": FilePath.stat().st_mtime_ns}
			elif(not Suffix):
				Missing.append(str(FilePath))
	return Files, Missing


def inspection_source(Contract, ModuleName, OutputName):
	Declaration = valid_name(Contract["declaration"])
	Representation = requested_type_representation(Contract)
	ExpectedName = "LeanVerifyV2.no_expected"
	ExpectedSource = ""
	if(Contract.get("expected_type")):
		Universes = [valid_name(Name) for Name in Contract.get("universes", [])]
		ExpectedName = "LeanVerifyV2.expected_statement"
		Parameters = ".{" + ",".join(Universes) + "}" if Universes else ""
		ExpectedSource = f"axiom {ExpectedName}{Parameters} : {Contract['expected_type']}\n"
	RepresentationClause = " representation " + json.dumps(Representation) if Representation != TYPE_REPRESENTATIONS[0] else ""
	return f"import LeanVerifyProbe\nimport {ModuleName}\nset_option maxRecDepth 100000\nset_option maxHeartbeats 0\n" + ExpectedSource + f"#lean_verify_v2 {Declaration} expected {ExpectedName}{RepresentationClause} output {json.dumps(OutputName)}\n"


def extract_target(Runtime, Contract, WorkDir, Timeout):
	FilePath = (Runtime.Root / Contract["file"]).resolve()
	StartedNs = time.time_ns()
	Library, Commands = compile_local_tree(Runtime, FilePath, WorkDir, Timeout)
	if(aggregate_results(Commands)["status"] != "passed"):
		return {"status": "unavailable", "reason": "target compilation incomplete", "commands": Commands}
	ModuleName = valid_name(".".join(FilePath.relative_to(Runtime.Root).with_suffix("").parts))
	Declaration = valid_name(Contract["declaration"])
	# Lean forbids tab tokens. The maintained template uses tabs and is expanded only in generated Lean.
	ProbeSource = WorkDir / "LeanVerifyProbe.lean"
	ProbeSource.write_text(PROBE_TEMPLATE.read_text(encoding="utf-8").expandtabs(2), encoding="utf-8")
	ProbeOlean = Library / "LeanVerifyProbe.olean"
	# Keep the project cwd for elan's toolchain pin and Lake configuration.
	Probe = Runtime.execute(["-R", tool_path(WorkDir, Runtime.Command), "-o", tool_path(ProbeOlean, Runtime.Command), tool_path(ProbeSource, Runtime.Command)], Timeout, [Library])
	Probe.update(kind="inspector_compile", olean=str(ProbeOlean))
	Commands.append(Probe)
	if(result_status(Probe) != "passed" or not ProbeOlean.is_file()):
		return {"status": "unavailable", "reason": "inspector unsupported by this Lean environment", "commands": Commands}
	Output = WorkDir / "declaration.json"
	Inspector = WorkDir / "InspectRoot.lean"
	Inspector.write_text(inspection_source(Contract, ModuleName, tool_path(Output, Runtime.Command)), encoding="utf-8")
	Inspection = Runtime.execute([tool_path(Inspector, Runtime.Command)], Timeout, [Library])
	Inspection["kind"] = "declaration_inspection"
	Commands.append(Inspection)
	if(result_status(Inspection) != "passed" or not Output.is_file()):
		return {"status": "unavailable", "reason": "declaration extraction did not complete", "commands": Commands}
	Target = json.loads(Output.read_text(encoding="utf-8"))
	Target.update(status="checked", commands=Commands, file=Contract["file"], module=ModuleName, expected_type=Contract.get("expected_type"), extraction_file=str(Output))
	Artifacts, Missing = module_artifacts(Target["imported_modules"], (ModuleName, "LeanVerifyProbe"))
	Target["import_artifacts"] = Artifacts
	Target["missing_artifacts"] = Missing
	# Local imports were freshly compiled from the snapshotted sources. External imports must predate this run.
	Target["imports_changed_during_check"] = [Name for Name, Item in Artifacts.items() if Item["mtime_ns"] > StartedNs and not Path(Item["path"]).is_relative_to(Library)]
	Target.update(derive_target(Target, Runtime.environment(), Contract))
	return Target


def derive_target(Target, Environment, Contract):
	Target = dict(Target)
	validate_statement_transport(Target)
	RepresentationDigest = validate_type_representation(Target, Contract)
	if(not isinstance(Target.get("actual_type"), str) or not Target["actual_type"].strip() or "⋯" in Target["actual_type"]):
		raise ValueError("complete readable type unavailable; replay with the supported pretty-printing options")
	Modules = [Item["module"] for Item in Target["imported_modules"]]
	if(Target.get("module_inventory_scope") != "loaded_environment" or Target.get("loaded_module_count") != len(Modules) or len(set(Modules)) != len(Modules)):
		raise ValueError("incomplete loaded-module inventory; replay is required")
	Artifacts = Target["import_artifacts"]
	Expected = Target["expected_statement"]
	if(bool(Contract.get("expected_type")) != (Expected is not None)):
		raise ValueError("the elaborated expected statement is missing or unrequested")
	ExpectedModules = Expected["semantic_modules"] if Expected else []
	Target["environment_sha256"] = hash_json({"runtime": Environment["sha256"], "imports": {Name: Item["sha256"] for Name, Item in Artifacts.items()}})
	SemanticKeys = {Name + Suffix for Name in Target["semantic_modules"] + ExpectedModules for Suffix in ("", ".server", ".private")}
	Target["semantic_environment_sha256"] = hash_json({"runtime": Environment["sha256"], "imports": {Name: Item["sha256"] for Name, Item in Artifacts.items() if Name in SemanticKeys}})
	Definitions = definition_hashes(Target)
	Target["definition_hashes"] = Definitions
	Target["type_sha256"] = hash_semantic_json({"type": Target["type_expression"], "universes": Target["universes"]})
	if(Expected is not None):
		Expected = dict(Expected)
		ExpectedKeys = {Name + Suffix for Name in ExpectedModules for Suffix in ("", ".server", ".private")}
		Expected["definition_hashes"] = definition_hashes(Expected)
		Expected["type_sha256"] = hash_semantic_json({"type": Expected["type_expression"], "universes": Expected["universes"]})
		Expected["semantic_environment_sha256"] = hash_json({"runtime": Environment["sha256"], "imports": {Name: Item["sha256"] for Name, Item in Artifacts.items() if Name in ExpectedKeys}})
		Expected["semantic_sha256"] = hash_json({"type": Expected["type_sha256"], "definitions": Expected["definition_hashes"], "environment": Expected["semantic_environment_sha256"]})
	Target["expected_statement"] = Expected
	SemanticIdentity = {"declaration": Target["declaration"], "type": Target["type_sha256"], "definitions": Definitions, "environment": Target["semantic_environment_sha256"], "expected_statement": Expected["semantic_sha256"] if Expected else None}
	if(RepresentationDigest is not None):
		Target["type_representation_sha256"] = RepresentationDigest
		SemanticIdentity["type_representation"] = {"encoding": SCOPED_TYPE_ENCODING, "sha256": RepresentationDigest}
	Target["semantic_sha256"] = hash_json(SemanticIdentity)
	Nodes = Target["dependencies"] + (Expected["dependencies"] if Expected else [])
	Axioms = Target["axioms"] + (Expected["axioms"] if Expected else [])
	Target["unexpected_axioms"] = sorted(set(Axioms) - ALLOWED_AXIOMS)
	Target["allowed_axioms"] = sorted(ALLOWED_AXIOMS)
	Target["unsafe_dependencies"] = sorted({Node["name"] for Node in Nodes if Node.get("unsafe")})
	Target["unknown_dependencies"] = sorted({Node["name"] for Node in Nodes if Node.get("missing")})
	Target["identity_mismatches"] = compare_identity(Target, Contract)
	return Target


def definition_hashes(Statement):
	SemanticNames = set(Statement["semantic_dependencies"])
	return {Node["name"]: hash_semantic_json({Key: Node[Key] for Key in ("kind", "universes", "unsafe", "type_expression", "value_expression", "missing") if Key in Node}) for Node in Statement["dependencies"] if Node["name"] in SemanticNames}


def compare_identity(Target, Expected):
	Mismatches = []
	for Key in ("declaration", "semantic_sha256", "environment_sha256", "semantic_environment_sha256", "type_sha256", "type_representation_sha256"):
		if(Expected.get(Key) and Expected[Key] != Target.get(Key)):
			Mismatches.append(Key)
	for Name, Digest in Expected.get("definition_hashes", {}).items():
		if(Target.get("definition_hashes", {}).get(Name) != Digest):
			Mismatches.append("definition:" + Name)
	return Mismatches


def semantic_review(Target, AuditPath, Root):
	Result = {"status": "not_reviewed", "reused": False, "semantic_sha256": Target.get("semantic_sha256")}
	if(not AuditPath):
		return Result
	try:
		Audit = json.loads(Path(AuditPath).read_text(encoding="utf-8"))
		Binding = Audit.get("binding", {})
		Missing = [Key for Key in ("declaration", "semantic_sha256") if not Binding.get(Key)]
		if(not Binding.get("semantic_environment_sha256") and not Binding.get("environment_sha256")):
			Missing.append("semantic_environment_sha256")
		Mismatch = Missing + compare_identity(Target, Binding)
		for Name, Digest in Audit.get("source_hashes", {}).items():
			Source = (Root / Name).resolve()
			if(not Source.is_file() or sha256_file(Source) != Digest):
				Mismatch.append("mathematical_source:" + Name)
		Accepted = Audit.get("result") == "faithful" and bool(Audit.get("reviewer")) and bool(Audit.get("notes"))
		Result.update(status="reviewed" if not Mismatch and Accepted else "stale" if Mismatch else "not_accepted", reused=not Mismatch and Accepted, binding_mismatches=Mismatch, audit_file=str(Path(AuditPath).resolve()), audit_sha256=sha256_file(AuditPath), reviewer=Audit.get("reviewer"), independence=Audit.get("independence", "not_recorded"), result=Audit.get("result"))
	except (OSError, ValueError, TypeError) as Failure:
		Result.update(status="unavailable", reason=str(Failure))
	return Result


def root_result(Target, MachinePassed, Fresh):
	if(not Target):
		return {"status": "not_requested", "exact_root_passed": False, "reason": "only file/build scope was requested"}
	if(Target.get("status") != "checked" or not MachinePassed or not Fresh):
		return {"status": "incomplete", "exact_root_passed": False, "reason": "execution or evidence is incomplete"}
	Leaves = Target["unexpected_axioms"] + Target["unknown_dependencies"] + Target["unsafe_dependencies"]
	if(Leaves):
		return {"status": "open", "exact_root_passed": False, "unproved_or_untrusted_leaves": sorted(set(Leaves))}
	if(Target["identity_mismatches"] or Target["comparison"]["status"] == "mismatched"):
		return {"status": "target_mismatch", "exact_root_passed": False, "reason": "the expected type or frozen definition/environment identity does not match"}
	if(Target["comparison"]["status"] != "matched"):
		return {"status": "declaration_closed_uncompared", "exact_root_passed": False, "declaration_closed": True}
	return {"status": "closed", "exact_root_passed": True, "declaration_closed": True, "scope": "expected Lean type in the recorded environment; semantic review is separate"}


def verify_project(Arguments):
	Root = Path(Arguments.project).resolve()
	Output = Path(Arguments.output).resolve() if Arguments.output else Root
	Output.mkdir(parents=True, exist_ok=True)
	RunId = uuid.uuid4().hex
	RunDir = Output / "lean-verification-runs" / RunId
	RunDir.mkdir(parents=True)
	Logs = RunDir / "logs"
	Exclusions = snapshot_exclusions(Root, Output)
	Initial = source_snapshot(Root, Exclusions)
	ToolHashes = {Name: sha256_file(SCRIPT_DIR / Name) for Name in TOOL_NAMES}
	Runtime = LeanRuntime(Root, Logs, Arguments.lean, Arguments.lake, Arguments.direct)
	Environment = None
	Whitelist = {Name.strip() for Name in Arguments.whitelist.split(",") if Name.strip()}
	Files = [Root / Name for Name in Arguments.lean_files] if Arguments.lean_files is not None else [Root / Name for Name in Initial if Name.endswith(".lean")]
	MissingFiles = [str(File) for File in Files if not File.is_file()]
	Hits = [Hit for File in Files if File.is_file() for Hit in scan_file(File, Whitelist)]
	Contract = json.loads(Path(Arguments.contract).read_text(encoding="utf-8")) if Arguments.contract else {}
	if(Arguments.target_file):
		Contract["file"] = str((Root / Arguments.target_file).resolve().relative_to(Root))
	if(Arguments.declaration):
		Contract["declaration"] = Arguments.declaration
	if(Arguments.expected_type):
		Contract["expected_type"] = Arguments.expected_type
	if(Arguments.universes):
		Contract["universes"] = Arguments.universes.split(",")
	if(getattr(Arguments, "type_representation", None) is not None):
		if("type_representation" in Contract and Contract["type_representation"] != Arguments.type_representation):
			raise ValueError("type representation CLI/contract mismatch")
		Contract["type_representation"] = Arguments.type_representation
	requested_type_representation(Contract)
	if(Arguments.expect_manifest):
		PreviousManifest = json.loads(Path(Arguments.expect_manifest).read_text(encoding="utf-8"))
		Previous = PreviousManifest["target"]
		PreviousContract = PreviousManifest["evidence"]["contract"]
		PreviousRepresentation = requested_type_representation(PreviousContract)
		if("type_representation" in Contract and requested_type_representation(Contract) != PreviousRepresentation):
			raise ValueError("replay cannot silently change the recorded type representation")
		if("type_representation" in PreviousContract):
			Contract.setdefault("type_representation", PreviousRepresentation)
		if(PreviousRepresentation != TYPE_REPRESENTATIONS[0]):
			if(not Previous.get("type_representation_sha256")):
				raise ValueError("previous scoped manifest lacks a representation identity")
			if("type_representation_sha256" in Contract and Contract["type_representation_sha256"] != Previous["type_representation_sha256"]):
				raise ValueError("replay cannot silently change the recorded representation digest")
			Contract["type_representation_sha256"] = Previous["type_representation_sha256"]
		for Key in ("file", "declaration", "expected_type", "universes"):
			Contract.setdefault(Key, Previous.get(Key))
		for Key in ("semantic_sha256", "semantic_environment_sha256", "definition_hashes", "type_sha256"):
			if(not Previous.get(Key) and Key != "definition_hashes"):
				raise ValueError("previous manifest lacks a usable target identity")
			Contract[Key] = Previous[Key]
		if("input_file_hashes" in PreviousManifest["evidence"]["contract"]):
			Contract["input_file_hashes"] = PreviousManifest["evidence"]["contract"]["input_file_hashes"]
	requested_type_representation(Contract)
	BoundInputChanges = bound_input_changes(Root, Contract)
	Environment = Runtime.environment() if Arguments.build or Contract else {"lean_version": None, "lake_version": None, "lean_status": "not_probed", "lake_status": "not_probed", "scope": "source scan; no runtime launched"}
	Build = None
	Target = None
	if(Contract and (not Contract.get("file") or not Contract.get("declaration"))):
		raise ValueError("exact checks require both file and full declaration name")
	if(Contract):
		Contract["file"] = str((Root / Contract["file"]).resolve().relative_to(Root))
	write_json(RunDir / "input-snapshot.json", {"run_id": RunId, "inputs": Initial, "tool_hashes": ToolHashes, "contract": Contract})
	Guard = None
	Commands = []
	try:
		if(Arguments.build or Contract):
			# Read-only isolated checks can run concurrently; full project builds share one process lock.
			if(Arguments.build and not Arguments.build_targets and not Contract):
				Guard = acquire(Root, hash_json(Initial))
				if(Guard["status"] != "acquired"):
					Commands.append({"status": "conflict", "exit_code": None, "reason": Guard})
			if(not Commands and Arguments.use_cache):
				Commands.append({"kind": "cache", **run([Runtime.Lake, "exe", "cache", "get"], Root, Arguments.build_timeout, Logs)})
			if(not Commands or aggregate_results(Commands)["status"] == "passed"):
				if(Contract):
					Target = extract_target(Runtime, Contract, RunDir, Arguments.build_timeout)
					Commands.extend(Target.pop("commands"))
				elif(Arguments.build_targets):
					for Index, Name in enumerate(Arguments.build_targets):
						_, Results = compile_local_tree(Runtime, (Root / Name).resolve(), RunDir / f"target-{Index}", Arguments.build_timeout)
						Commands.extend(Results)
				elif(Arguments.build):
					Commands.append({"kind": "full", **run([Runtime.Lake, "build"], Root, Arguments.build_timeout, Logs)})
			Build = {"mode": "declaration" if Contract else "targets" if Arguments.build_targets else "full", "commands": Commands, **aggregate_results(Commands)}
	finally:
		if(Guard and Guard["status"] == "acquired"):
			release(Root, Guard["token"])
	Final = source_snapshot(Root, Exclusions)
	Changed = sorted(Name for Name in set(Initial) | set(Final) if Initial.get(Name) != Final.get(Name))
	Changed += sorted(set(BoundInputChanges + bound_input_changes(Root, Contract)))
	ArtifactChanges = []
	if(Target and Target.get("status") == "checked"):
		for Name, Item in Target["import_artifacts"].items():
			if(not Path(Item["path"]).is_file() or sha256_file(Item["path"]) != Item["sha256"]):
				ArtifactChanges.append(Name)
		ArtifactChanges += Target["imports_changed_during_check"] + Target["missing_artifacts"]
	Fresh = not Changed and not ArtifactChanges
	ChangedTools = [Name for Name, Digest in ToolHashes.items() if sha256_file(SCRIPT_DIR / Name) != Digest]
	Fresh = Fresh and not ChangedTools
	ExecutionPassed = bool(Build and Build["status"] == "passed" and not MissingFiles and Fresh)
	MachinePassed = ExecutionPassed and (Target.get("status") == "checked" if Target else not Hits)
	Semantic = semantic_review(Target or {}, Arguments.semantic_audit, Root)
	RootClosure = root_result(Target, MachinePassed, Fresh)
	Manifest = {
		"schema_version": 2, "run_id": RunId, "generated_at": now_iso(), "project_root": str(Root),
		"environment": Environment, "files_scanned": sum(File.is_file() for File in Files), "input_hashes": Initial,
		"whitelist": sorted(Whitelist), "sorry_axiom_hits": Hits, "build": Build,
		"machine_verification_available": Environment.get("lean_status") == "passed" and (Arguments.direct or Environment.get("lake_status") == "passed"),
		"machine_verification_passed": MachinePassed, "exact_root_passed": RootClosure["exact_root_passed"],
		"machine": {"status": Build["status"] if Build else "not_run", "execution_passed": ExecutionPassed, "scope": "exact_declaration" if Contract else "specified_files" if Arguments.build_targets else "default_build_targets" if Arguments.build else "source_scan_only", "missing_files": MissingFiles, "scan_is_authoritative": False},
		"target": Target, "semantic": Semantic, "root_closure": RootClosure,
		"evidence": {"status": "current" if Fresh else "stale", "run_directory": str(RunDir), "input_sha256": hash_json(Initial), "snapshot_exclusions": [str(Item) for Item in Exclusions], "changed_inputs": Changed, "changed_imports": ArtifactChanges, "changed_tools": ChangedTools, "tool_hashes": ToolHashes, "contract": Contract, "contract_sha256": hash_json(Contract), "checker": "Lean compiler and Lean collectAxioms; no independent second kernel"},
	}
	bind_receipt(Manifest)
	write_json(RunDir / "run-manifest.json", Manifest)
	write_json(Output / "run-manifest.json", Manifest)
	return Manifest, Output / "run-manifest.json"


def make_parser():
	Parser = argparse.ArgumentParser(description=__doc__)
	Parser.add_argument("--project", required=True)
	Parser.add_argument("--lean-files", nargs="*", default=None)
	Parser.add_argument("--build", action="store_true")
	Parser.add_argument("--build-targets", nargs="*", default=None)
	Parser.add_argument("--use-cache", action="store_true")
	Parser.add_argument("--build-timeout", type=float, default=3600)
	Parser.add_argument("--whitelist", default="", help="legacy source-location filter only; cannot whitelist root sorryAx or extra axioms")
	Parser.add_argument("--output")
	Parser.add_argument("--target-file")
	Parser.add_argument("--declaration")
	Parser.add_argument("--expected-type")
	Parser.add_argument("--universes")
	Parser.add_argument("--type-representation", choices=TYPE_REPRESENTATIONS, default=None, help="explicit complete type display; default keeps flat pp.all")
	Parser.add_argument("--contract")
	Parser.add_argument("--expect-manifest")
	Parser.add_argument("--semantic-audit")
	Parser.add_argument("--lean", default="lean")
	Parser.add_argument("--lake", default="lake")
	Parser.add_argument("--direct", action="store_true")
	Parser.add_argument("--strict-exit", action="store_true")
	return Parser


def main():
	Arguments = make_parser().parse_args()
	if(not Path(Arguments.project).is_dir()):
		print(json.dumps({"error": "project directory not found", "project": Arguments.project}))
		return 2
	try:
		Manifest, ManifestPath = verify_project(Arguments)
	except (OSError, ValueError, KeyError, TypeError) as Failure:
		print(json.dumps({"error": str(Failure), "machine_verification_passed": False, "exact_root_passed": False}))
		return 2
	print(json.dumps({"manifest": str(ManifestPath), "files_scanned": Manifest["files_scanned"], "hits": Manifest["sorry_axiom_hits"], "build_exit_code": Manifest["build"] and Manifest["build"]["exit_code"], "machine_verification_passed": Manifest["machine_verification_passed"], "exact_root_passed": Manifest["exact_root_passed"], "root_closure": Manifest["root_closure"], "semantic": Manifest["semantic"]}, ensure_ascii=False, indent="\t"))
	Passed = Manifest["exact_root_passed"] if Manifest["target"] is not None else Manifest["machine_verification_passed"]
	return 1 if Arguments.strict_exit and not Passed else 0


if(__name__ == "__main__"):
	sys.exit(main())
