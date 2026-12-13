#!/usr/bin/env python3
"""Behavior controls for execution, source locations, ownership, and route closure."""

from __future__ import annotations

import json
import copy
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lean_runtime import aggregate_results, background_options, full_output, hash_json, process_identity, run, scan_file, sha256_file, write_json
from lake_build_guard import acquire, release
from lean_routes import evaluate_routes
from verify_lean_project import derive_target, inspection_source, make_parser, validate_type_representation, verify_project


class VerifierControls(unittest.TestCase):
	def setUp(self):
		self.Directory = tempfile.TemporaryDirectory(prefix="unit-", dir=os.environ.get("LEAN_VERIFY_TEST_TMPDIR"))
		self.Root = Path(self.Directory.name).resolve()

	def tearDown(self):
		self.Directory.cleanup()

	def test_incomplete_results_never_aggregate_to_success(self):
		for Status in ("missing", "timeout", "unavailable", "failed", "unknown"):
			with self.subTest(Status=Status):
				Result = aggregate_results([{"status": "passed", "exit_code": 0}, {"status": Status, "exit_code": None}])
				self.assertNotEqual(Result["status"], "passed")
				self.assertNotEqual(Result["exit_code"], 0)
		self.assertEqual(aggregate_results([])["status"], "not_run")
		self.assertEqual(aggregate_results([{"exit_code": None}])["status"], "unknown")

	def test_comments_preserve_actual_locations(self):
		Source = self.Root / "Comments.lean"
		Source.write_text('/- sorry\n/- admit -/ axiom bogus : False\n-/\ndef note := r##"sorry /- admit -/"##\n-- sorry\ntheorem unfinished : True := by\n  sorry\n')
		self.assertEqual([{Key: Hit[Key] for Key in ("line", "kind")} for Hit in scan_file(Source, set())], [{"line": 7, "kind": "sorry"}])

	def test_complete_logs_are_not_truncated(self):
		Result = run([sys.executable, "-c", "import sys; print('x'*30000); print('y'*20000, file=sys.stderr)"], self.Root, log_dir=self.Root / "logs")
		self.assertEqual(Result["status"], "passed")
		self.assertEqual(len(full_output(Result)), 30001)
		self.assertEqual(len(full_output(Result, "stderr")), 20001)
		self.assertLess(len(Result["stdout"]), len(full_output(Result)))

	def test_timeout_retains_partial_output(self):
		Result = run([sys.executable, "-u", "-c", "import sys,time; print('before-timeout',flush=True); print('partial-error',file=sys.stderr,flush=True); time.sleep(20)"], self.Root, timeout=0.3, log_dir=self.Root / "logs")
		self.assertEqual(Result["status"], "timeout")
		self.assertIsNone(Result["exit_code"])
		self.assertIn("before-timeout", full_output(Result))
		self.assertIn("partial-error", full_output(Result, "stderr"))

	def test_mock_timeout_cannot_pass(self):
		class TimedProcess:
			pid = 99999999
			returncode = None
			def communicate(self, Data, timeout):
				raise subprocess.TimeoutExpired("mock", timeout, output=b"not-used-as-complete-output")
			def wait(self, timeout):
				self.returncode = -9
		CleanupTarget = "lean_runtime.subprocess.run" if os.name == "nt" else "lean_runtime.os.killpg"
		with patch("lean_runtime.subprocess.Popen", return_value=TimedProcess()), patch(CleanupTarget) as Cleanup:
			Result = run(["mock"], self.Root, timeout=0.1, log_dir=self.Root / "logs")
		if(os.name == "nt"):
			Cleanup.assert_called_once_with(["taskkill", "/PID", str(TimedProcess.pid), "/T", "/F"], capture_output=True, timeout=10, **background_options())
		else:
			Cleanup.assert_called_once_with(TimedProcess.pid, signal.SIGKILL)
		self.assertEqual(Result["status"], "timeout")
		self.assertIsNone(Result["exit_code"])
		self.assertNotEqual(aggregate_results([Result])["exit_code"], 0)

	def test_unavailable_tool_and_missing_file(self):
		Result = run([str(self.Root / "no-compiler")], self.Root, log_dir=self.Root / "logs")
		self.assertEqual(Result["status"], "unavailable")
		Arguments = make_parser().parse_args(["--project", str(self.Root), "--build", "--build-targets", "Missing.lean", "--direct", "--lean", str(self.Root / "missing-lean"), "--lake", str(self.Root / "missing-lake"), "--output", str(self.Root / "output")])
		Manifest, _ = verify_project(Arguments)
		self.assertFalse(Manifest["machine_verification_passed"])
		self.assertFalse(Manifest["exact_root_passed"])
		self.assertEqual(Manifest["build"]["status"], "missing")

	def test_read_only_scan_runs_no_compiler(self):
		(self.Root / "Target.lean").write_text("theorem target : True := by sorry\n")
		Arguments = make_parser().parse_args(["--project", str(self.Root), "--output", str(self.Root / "output")])
		with patch("lean_runtime.subprocess.Popen", side_effect=AssertionError("no process expected")):
			Manifest, _ = verify_project(Arguments)
		self.assertFalse(Manifest["machine_verification_passed"])
		self.assertEqual(Manifest["machine"]["status"], "not_run")

	def test_guard_live_process_token_and_unlimited_iterations(self):
		First = acquire(self.Root, "source1")
		self.assertEqual(First["status"], "acquired")
		self.assertEqual(acquire(self.Root, "source2")["status"], "conflict")
		self.assertEqual(release(self.Root, "incorrect-token")["status"], "conflict")
		self.assertEqual(release(self.Root, First["token"])["status"], "released")
		for Index in range(7):
			Record = acquire(self.Root, str(Index))
			self.assertEqual(Record["status"], "acquired")
			release(self.Root, Record["token"])

	def test_guard_rejects_pid_reuse_and_retains_legacy_unknown(self):
		State = self.Root / ".lake"
		State.mkdir()
		write_json(State / "build_guard.lock", {"owner_pid": os.getpid(), "process_identity": "old-incarnation", "token": "old"})
		Record = acquire(self.Root)
		self.assertEqual(Record["status"], "acquired")
		release(self.Root, Record["token"])
		(State / "build_guard.lock").write_text("2025-01-01\n")
		self.assertEqual(acquire(self.Root)["status"], "conflict")

	@patch("lean_routes.recheck_manifest", return_value={"exact_root_passed": True, "semantic_sha256": hash_json("leaf-v1")})
	def test_route_cycle_open_leaves_and_alternative(self, Recheck):
		Evidence = self.Root / "evidence.json"
		write_json(Evidence, {"exact_root_passed": True, "target": {"semantic_sha256": "leaf-v1"}, "evidence": {"status": "current"}})
		Graph = {"nodes": [
			{"id": "root", "semantic_sha256": "root-v1", "routes": [{"id": "cyclic", "statement_sha256": "root-v1", "dependencies": ["cycle"]}, {"id": "two-open", "statement_sha256": "root-v1", "dependencies": ["one", "two"]}]},
			{"id": "cycle", "semantic_sha256": "cycle-v1", "routes": [{"id": "back", "statement_sha256": "cycle-v1", "dependencies": ["root"]}]},
			{"id": "one", "semantic_sha256": "one-v1"}, {"id": "two", "semantic_sha256": "two-v1"},
			{"id": "leaf", "semantic_sha256": "leaf-v1", "evidence": {"manifest": str(Evidence), "sha256": sha256_file(Evidence)}}]}
		for Node in Graph["nodes"]:
			Node["semantic_sha256"] = hash_json(Node["semantic_sha256"])
			for Route in Node.get("routes", []):
				Route["statement_sha256"] = Node["semantic_sha256"]
		self.assertEqual(evaluate_routes(Graph, "root")["status"], "open")
		Graph["nodes"][0]["routes"].append({"id": "alternative", "statement_sha256": hash_json("root-v1"), "dependencies": ["leaf"]})
		Result = evaluate_routes(Graph, "root")
		self.assertEqual(Result["status"], "ready_to_materialize")
		self.assertEqual(Result["selected_routes"]["root"], "alternative")
		self.assertFalse(Result["exact_root_passed"])
		Graph["nodes"][0]["routes"][-1]["statement_sha256"] = "old-version"
		self.assertEqual(evaluate_routes(Graph, "root")["status"], "open")

	def test_route_rejects_success_flags_without_receipts(self):
		Evidence = self.Root / "forged.json"
		write_json(Evidence, {"exact_root_passed": True, "target": {"semantic_sha256": hash_json("root")}, "evidence": {"status": "current"}})
		Graph = {"nodes": [{"id": "root", "semantic_sha256": hash_json("root"), "evidence": {"manifest": str(Evidence), "sha256": sha256_file(Evidence)}}]}
		Result = evaluate_routes(Graph, "root", Evidence)
		self.assertFalse(Result["exact_root_passed"])
		self.assertNotIn("root", Result["ready_nodes"])
		for Digest in (None, "", "not-a-hash"):
			Graph["nodes"][0]["semantic_sha256"] = Digest
			with self.assertRaises(ValueError):
				evaluate_routes(Graph, "root", Evidence)

	def test_schema_entries_agree_and_reject_incomplete_success(self):
		import jsonschema
		Scripts = Path(__file__).resolve().parents[1]
		Schema = json.loads((Scripts / "run_manifest.schema.json").read_text(encoding="utf-8"))
		self.assertEqual(Schema, json.loads((Scripts.parent / "assets/verification_output.schema.json").read_text(encoding="utf-8")))
		jsonschema.Draft202012Validator.check_schema(Schema)
		Arguments = make_parser().parse_args(["--project", str(self.Root), "--output", str(self.Root / "output")])
		Manifest, _ = verify_project(Arguments)
		jsonschema.validate(Manifest, Schema)
		Manifest["exact_root_passed"] = True
		with self.assertRaises(jsonschema.ValidationError):
			jsonschema.validate(Manifest, Schema)


class CompleteTypeRepresentationControls(unittest.TestCase):
	"""Representation-only fixtures; these flags do not claim a native Lean run."""
	def fixture(self):
		Default, Implicit = "Lean.BinderInfo.default", "Lean.BinderInfo.implicit"
		Constructors = [["sort", "Lean.Level.zero"], ["const", "True", []], ["const", "True.intro", []], ["bvar", 0], ["lam", "h", Default, 1, 3], ["app", 4, 2], ["let", "p", 1, 5, 3, False], ["forall", "h", Implicit, 1, 6], ["app", 0, 7], ["projection", "PProd", 0, 8], ["literal", "Lean.Literal.natVal 7"], ["app", 9, 10]]
		# This hand-written expected transport is independent of the validator.
		Canonical = [["sort", "Lean.Level.zero"], ["const", ["True", []]], ["const", ["True.intro", []]], ["bvar", 0], ["lam", Default, 1, 3], ["app", 4, 2], ["let", 1, 5, 3, False], ["forall", Implicit, 1, 6], ["app", 0, 7], ["projection", "PProd", 0, 8], ["literal", "Lean.Literal.natVal 7"], ["app", 9, 10]]
		Scopes = {"bvar": "index 0 is the nearest surrounding binder", "lam": "domain uses current scope; body pushes this typed binder", "forall": "domain uses current scope; body pushes this typed binder", "let": "domain and value use current scope; body pushes this typed let binder"}
		Atoms = {0: "Prop", 1: "True", 2: "True.intro", 10: "7"}
		Rows = [{"constructor": Node, "scope": Scopes.get(Node[0], "all children use current scope"), "atomic_pp_all": Atoms.get(Index)} for Index, Node in enumerate(Constructors)]
		Original = {"encoding": "lean-expr-dag-v2", "root": 11, "nodes": Canonical}
		View = {"encoding": "lean-kernel-scope-dag-v1", "declaration": "fixture", "universes": [], "root": 11, "nodes": Rows, "type_expression": copy.deepcopy(Original), "all_nodes_reconstructed": True, "root_structurally_equal": True, "original_transport_equal": True, "atomic_ppExpr_calls": 4, "compound_ppExpr_calls": 0}
		Target = {"declaration": "fixture", "universes": [], "type_expression": Original, "type_representation": "lean-kernel-scope-dag-v1", "type_view": View}
		self.render(Target)
		return Target

	def render(self, Target):
		View = Target["type_view"]
		Target["actual_type"] = "lean-kernel-scope-dag-v1\nuniverses " + json.dumps(View["universes"]) + "\nroot " + str(View["root"]) + "\n" + "".join("@" + str(Index) + " := " + json.dumps(Row, ensure_ascii=False, separators=(",", ":")) + "\n" for Index, Row in enumerate(View["nodes"]))

	def test_complete_scoped_data_reconstructs_all_constructor_fields(self):
		Target = self.fixture()
		Digest = validate_type_representation(Target, {"type_representation": "lean-kernel-scope-dag-v1"})
		self.assertEqual(len(Digest), 64)
		self.assertEqual(validate_type_representation(dict(Target, type_representation_sha256=Digest), {"type_representation": "lean-kernel-scope-dag-v1"}), Digest)
		self.assertIn('"True.intro"', Target["actual_type"])
		self.assertIn('"let"', Target["actual_type"])

	def test_complete_scoped_data_rejects_corruption_despite_native_true_flags(self):
		Mutations = [
			("missing row", lambda T: T["type_view"]["nodes"].pop()),
			("forward child", lambda T: T["type_view"]["nodes"][5]["constructor"].__setitem__(1, 11)),
			("proof-valued let argument", lambda T: T["type_view"]["nodes"][6]["constructor"].__setitem__(3, 2)),
			("universe payload", lambda T: T["type_view"]["nodes"][1]["constructor"].__setitem__(2, ["Lean.Level.zero"])),
			("binder kind", lambda T: T["type_view"]["nodes"][7]["constructor"].__setitem__(2, "Lean.BinderInfo.default")),
			("loose binder", lambda T: T["type_view"]["nodes"][3]["constructor"].__setitem__(1, 99)),
			("unreachable literal", lambda T: T["type_view"]["nodes"][11]["constructor"].__setitem__(2, 9)),
			("scope", lambda T: T["type_view"]["nodes"][6].__setitem__("scope", "body uses current scope")),
			("compound printer", lambda T: T["type_view"]["nodes"][5].__setitem__("atomic_pp_all", "a b")),
			("ellipsis", lambda T: T["type_view"]["nodes"][1].__setitem__("atomic_pp_all", "⋯")),
			("printer failure", lambda T: T["type_view"]["nodes"][1].__setitem__("atomic_pp_all", "failed to pretty print expression (use 'set_option pp.rawOnError true' for raw representation)")),
			("count", lambda T: T["type_view"].__setitem__("atomic_ppExpr_calls", 0)),
			("compound count", lambda T: T["type_view"].__setitem__("compound_ppExpr_calls", 1)),
			("unknown constructor", lambda T: T["type_view"]["nodes"][5]["constructor"].__setitem__(0, "mdata")),
			("unknown field", lambda T: T["type_view"].__setitem__("future", True)),
			("universe identity", lambda T: T["type_view"].__setitem__("universes", ["u"])),
			("declaration identity", lambda T: T["type_view"].__setitem__("declaration", "different"))]
		for Role, Mutate in Mutations:
			with self.subTest(Role=Role):
				Target = self.fixture()
				Mutate(Target)
				self.render(Target)
				self.assertTrue(Target["type_view"]["all_nodes_reconstructed"])
				with self.assertRaises((ValueError, KeyError, TypeError)):
					validate_type_representation(Target, {"type_representation": "lean-kernel-scope-dag-v1"})

	def test_complete_scoped_data_rejects_text_and_encoding_mismatch(self):
		Target = self.fixture()
		for Contract in ({}, {"type_representation": None}, {"type_representation": "future"}):
			with self.subTest(Contract=Contract), self.assertRaises(ValueError):
				validate_type_representation(Target, Contract)
		for Text in (Target["actual_type"][:-1], Target["actual_type"].replace('"True.intro"', '"False.elim"'), Target["actual_type"].replace("root 11", "root 0")):
			with self.subTest(Text=Text), self.assertRaises(ValueError):
				validate_type_representation(dict(Target, actual_type=Text), {"type_representation": "lean-kernel-scope-dag-v1"})
		with self.assertRaisesRegex(ValueError, "digest mismatch"):
			validate_type_representation(dict(Target, type_representation_sha256="0" * 64), {"type_representation": "lean-kernel-scope-dag-v1"})
		self.assertIsNone(validate_type_representation({"actual_type": "True"}, {}))

	def test_complete_scoped_identity_cannot_reuse_flat_display_review(self):
		Original = {"encoding": "lean-expr-dag-v2", "root": 0, "nodes": [["sort", "Lean.Level.zero"]]}
		Target = {"declaration": "fixture", "kind": "axiom", "actual_type": "Prop", "type_expression": Original, "expression_transport": "lean-expr-dag-v2", "universes": [], "binder_kinds": [], "axioms": ["fixture"], "dependencies": [{"name": "fixture", "kind": "axiom", "universes": [], "unsafe": False, "type_dependencies": [], "body_dependencies": []}], "semantic_dependencies": [], "semantic_modules": [], "expected_statement": None, "comparison": {"status": "not_requested"}, "imported_modules": [{"module": "Init", "olean": "fixture-only"}], "import_artifacts": {"Init": {"sha256": "fixture-import"}}, "loaded_module_count": 1, "module_inventory_scope": "loaded_environment"}
		Flat = derive_target(Target, {"sha256": "fixture-runtime"}, {})
		self.assertEqual(Flat["semantic_sha256"], hash_json({"declaration": "fixture", "type": Flat["type_sha256"], "definitions": Flat["definition_hashes"], "environment": Flat["semantic_environment_sha256"], "expected_statement": None}))
		Scoped = dict(Target, type_representation="lean-kernel-scope-dag-v1", type_view={"encoding": "lean-kernel-scope-dag-v1", "declaration": "fixture", "universes": [], "root": 0, "nodes": [{"constructor": ["sort", "Lean.Level.zero"], "scope": "all children use current scope", "atomic_pp_all": "Prop"}], "type_expression": copy.deepcopy(Original), "all_nodes_reconstructed": True, "root_structurally_equal": True, "original_transport_equal": True, "atomic_ppExpr_calls": 1, "compound_ppExpr_calls": 0})
		self.render(Scoped)
		Scoped = derive_target(Scoped, {"sha256": "fixture-runtime"}, {"type_representation": "lean-kernel-scope-dag-v1"})
		self.assertEqual(Flat["type_sha256"], Scoped["type_sha256"])
		self.assertNotEqual(Flat["semantic_sha256"], Scoped["semantic_sha256"])
		self.assertNotIn("type_representation_sha256", Flat)

	def test_replay_preserves_scoped_contract_and_rejects_mode_switch_before_runtime(self):
		with tempfile.TemporaryDirectory(prefix="representation-replay-", dir=os.environ.get("LEAN_VERIFY_TEST_TMPDIR")) as Directory:
			Root = Path(Directory)
			(Root / "Target.lean").write_text("theorem target : True := True.intro\n", encoding="utf-8")
			Previous = {"target": {"file": "Target.lean", "declaration": "target", "expected_type": "True", "universes": [], "semantic_sha256": "s", "semantic_environment_sha256": "e", "definition_hashes": {}, "type_sha256": "t", "type_representation_sha256": "a" * 64}, "evidence": {"contract": {"type_representation": "lean-kernel-scope-dag-v1"}}}
			PreviousPath = Root / "previous.json"
			write_json(PreviousPath, Previous)
			Captured = []
			def Observe(Project, Contract):
				Captured.append(dict(Contract))
				raise ValueError("captured before runtime")
			Arguments = make_parser().parse_args(["--project", str(Root), "--output", str(Root / "output"), "--expect-manifest", str(PreviousPath)])
			with patch("verify_lean_project.bound_input_changes", side_effect=Observe), patch("lean_runtime.LeanRuntime.environment", side_effect=AssertionError("no runtime expected")), self.assertRaisesRegex(ValueError, "captured before runtime"):
				verify_project(Arguments)
			self.assertEqual(Captured[0]["type_representation"], "lean-kernel-scope-dag-v1")
			self.assertEqual(Captured[0]["type_representation_sha256"], "a" * 64)
			Arguments.type_representation = "flat-pp-all"
			with patch("lean_runtime.LeanRuntime.environment", side_effect=AssertionError("no runtime expected")), self.assertRaisesRegex(ValueError, "cannot silently change"):
				verify_project(Arguments)

	def test_type_representation_contract_preserves_default_and_rejects_unknown_before_runtime(self):
		Base = {"file": "Target.lean", "declaration": "target", "expected_type": "True"}
		self.assertNotIn(" representation ", inspection_source(Base, "Target", "declaration.json"))
		self.assertIn('representation "lean-kernel-scope-dag-v1"', inspection_source(dict(Base, type_representation="lean-kernel-scope-dag-v1"), "Target", "declaration.json"))
		with tempfile.TemporaryDirectory(prefix="representation-unit-", dir=os.environ.get("LEAN_VERIFY_TEST_TMPDIR")) as Directory:
			Root = Path(Directory)
			(Root / "Target.lean").write_text("theorem target : True := True.intro\n", encoding="utf-8")
			for Index, Mode in enumerate((None, "unknown", 0, False, {})):
				PathValue = Root / ("contract-" + str(Index) + ".json")
				write_json(PathValue, dict(Base, type_representation=Mode))
				Arguments = make_parser().parse_args(["--project", str(Root), "--output", str(Root / ("out-" + str(Index))), "--contract", str(PathValue)])
				with patch("lean_runtime.LeanRuntime.environment", side_effect=AssertionError("encoding must fail before runtime")), self.assertRaisesRegex(ValueError, "unsupported type representation"):
					verify_project(Arguments)


	def test_present_scoped_contract_digest_is_validated_before_runtime_and_pinned(self):
		Contract = {"type_representation": "lean-kernel-scope-dag-v1"}
		Target = self.fixture()
		Digest = validate_type_representation(Target, Contract)
		self.assertEqual(validate_type_representation(Target, dict(Contract, type_representation_sha256=Digest)), Digest)
		WrongDigest = "0" * 64 if Digest != "0" * 64 else "1" * 64
		with self.assertRaisesRegex(ValueError, "contract digest mismatch"):
			validate_type_representation(Target, dict(Contract, type_representation_sha256=WrongDigest))
		with tempfile.TemporaryDirectory(prefix="representation-pin-", dir=os.environ.get("LEAN_VERIFY_TEST_TMPDIR")) as Directory:
			Root = Path(Directory)
			(Root / "Target.lean").write_text("theorem target : True := True.intro\n", encoding="utf-8")
			Base = dict(Contract, file="Target.lean", declaration="target", expected_type="True")
			InvalidPins = (None, False, 0, "", [], {}, True, 1, "a" * 63, "a" * 65, "g" * 64, "A" * 64, "a" * 64 + "\n")
			for Index, Pin in enumerate(InvalidPins):
				with self.subTest(Pin=Pin):
					PathValue = Root / ("invalid-pin-" + str(Index) + ".json")
					write_json(PathValue, dict(Base, type_representation_sha256=Pin))
					Arguments = make_parser().parse_args(["--project", str(Root), "--output", str(Root / ("out-" + str(Index))), "--contract", str(PathValue)])
					with patch("verify_lean_project.bound_input_changes", side_effect=AssertionError("invalid pin must fail before bound inputs")), patch("lean_runtime.LeanRuntime.environment", side_effect=AssertionError("invalid pin must fail before runtime")), self.assertRaisesRegex(ValueError, "type_representation_sha256"):
						verify_project(Arguments)
			Captured = []
			def Observe(Project, Selected):
				Captured.append(dict(Selected))
				raise ValueError("valid pin captured before runtime")
			PathValue = Root / "valid-pin.json"
			write_json(PathValue, dict(Base, type_representation_sha256=Digest))
			Arguments = make_parser().parse_args(["--project", str(Root), "--output", str(Root / "valid-output"), "--contract", str(PathValue)])
			with patch("verify_lean_project.bound_input_changes", side_effect=Observe), patch("lean_runtime.LeanRuntime.environment", side_effect=AssertionError("no runtime expected")), self.assertRaisesRegex(ValueError, "valid pin captured before runtime"):
				verify_project(Arguments)
			self.assertEqual(Captured[0]["type_representation_sha256"], Digest)


	def test_replay_rejects_invalid_or_conflicting_present_scoped_digest_before_overwrite(self):
		with tempfile.TemporaryDirectory(prefix="representation-replay-pin-", dir=os.environ.get("LEAN_VERIFY_TEST_TMPDIR")) as Directory:
			Root = Path(Directory)
			(Root / "Target.lean").write_text("theorem target : True := True.intro\n", encoding="utf-8")
			Previous = {"target": {"file": "Target.lean", "declaration": "target", "expected_type": "True", "universes": [], "semantic_sha256": "s", "semantic_environment_sha256": "e", "definition_hashes": {}, "type_sha256": "t", "type_representation_sha256": "a" * 64}, "evidence": {"contract": {"type_representation": "lean-kernel-scope-dag-v1"}}}
			PreviousPath = Root / "previous.json"
			write_json(PreviousPath, Previous)
			Base = {"file": "Target.lean", "declaration": "target", "expected_type": "True", "type_representation": "lean-kernel-scope-dag-v1"}
			InvalidPins = (None, False, 0, "", [], {}, True, 1, "a" * 63, "a" * 65, "g" * 64, "A" * 64, "a" * 64 + "\n")
			for Index, Pin in enumerate(InvalidPins + ("b" * 64,)):
				with self.subTest(Pin=Pin):
					PathValue = Root / ("pin-" + str(Index) + ".json")
					write_json(PathValue, dict(Base, type_representation_sha256=Pin))
					Arguments = make_parser().parse_args(["--project", str(Root), "--output", str(Root / ("out-" + str(Index))), "--contract", str(PathValue), "--expect-manifest", str(PreviousPath)])
					Message = "recorded representation digest" if Index == len(InvalidPins) else "type_representation_sha256"
					with patch("verify_lean_project.bound_input_changes", side_effect=AssertionError("explicit pin must not be overwritten")), patch("lean_runtime.LeanRuntime.environment", side_effect=AssertionError("pin must fail before runtime")), self.assertRaisesRegex(ValueError, Message):
						verify_project(Arguments)
			Captured = []
			def Observe(Project, Contract):
				Captured.append(dict(Contract))
				raise ValueError("matching replay pin captured before runtime")
			PathValue = Root / "matching.json"
			write_json(PathValue, dict(Base, type_representation_sha256="a" * 64))
			Arguments = make_parser().parse_args(["--project", str(Root), "--output", str(Root / "matching-output"), "--contract", str(PathValue), "--expect-manifest", str(PreviousPath)])
			with patch("verify_lean_project.bound_input_changes", side_effect=Observe), patch("lean_runtime.LeanRuntime.environment", side_effect=AssertionError("no runtime expected")), self.assertRaisesRegex(ValueError, "matching replay pin captured before runtime"):
				verify_project(Arguments)
			self.assertEqual(Captured[0]["type_representation_sha256"], "a" * 64)


if(__name__ == "__main__"):
	unittest.main()
