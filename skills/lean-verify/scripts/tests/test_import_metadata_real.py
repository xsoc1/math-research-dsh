#!/usr/bin/env python3
"""Actual compiled metadata inventory regressions; opt in with a pinned Lean."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lean_feedback import FeedbackSession, ProtocolFailure
from lean_runtime import LeanRuntime, full_output, host_path, result_status, sha256_file, tool_path, write_json

LEAN = os.environ.get("LEAN_VERIFY_REAL_LEAN")
LAKE = os.environ.get("LEAN_VERIFY_REAL_LAKE", "lake")


@unittest.skipUnless(LEAN, "set LEAN_VERIFY_REAL_LEAN for actual compiler tests")
class RealImportMetadata(unittest.TestCase):
	@classmethod
	def setUpClass(Class):
		Class.Temp = tempfile.TemporaryDirectory(prefix="inventory-real-", dir=os.environ.get("LEAN_VERIFY_TEST_TMPDIR"))
		Class.Base = Path(Class.Temp.name).resolve()
		Class.Results = []
		Class.Counter = 0

	@classmethod
	def tearDownClass(Class):
		Report = os.environ.get("LEAN_IMPORT_METADATA_TEST_REPORT")
		if(Report):
			write_json(Report, {"scope": "Actual metadata traversal versus original importModules inventory; generic fixture, not a mathematical proof or whole Mathlib equivalence theorem.", "results": Class.Results})
		if(os.environ.get("LEAN_VERIFY_KEEP_TEST_ARTIFACTS")):
			Class.Temp._finalizer.detach()
		else:
			Class.Temp.cleanup()

	def fixture(self):
		type(self).Counter += 1
		Base = self.Base / str(self.Counter)
		Root = Base / "project"
		Root.mkdir(parents=True)
		(Root / "lean-toolchain").write_text("leanprover/lean4:v4.31.0\n", encoding="utf-8")
		Library = Root / ".lake/build/lib/lean"
		Library.mkdir(parents=True)
		Runtime = LeanRuntime(Root, Base / "output", LEAN, LAKE, True)
		Sources = {
			"InvLeaf": "module\npublic section\ndef inventory_public : Nat := 1\nprivate def inventory_hidden : Nat := 2\ntheorem inventory_leaf (n : Nat) : n + 0 = n := Nat.add_zero n\n",
			"InvSide": "module\npublic section\ndef inventory_side : Nat := 3\n",
			"InvBranch": "module\npublic import InvLeaf\nimport InvSide\npublic section\ndef inventory_branch : Nat := inventory_public\nprivate def inventory_branch_private : Nat := inventory_side\n",
			"InvConsumer": "module\nimport all InvBranch\npublic section\ndef inventory_consumer : Nat := inventory_branch\n"}
		for Name, Code in Sources.items():
			Source = Root / (Name + ".lean")
			Source.write_text(Code, encoding="utf-8")
			Result = Runtime.execute(["-R", tool_path(Root, Runtime.Command), "-o", tool_path(Library / (Name + ".olean"), Runtime.Command), tool_path(Source, Runtime.Command)], 60)
			self.assertEqual(result_status(Result), "passed", full_output(Result))
			self.Results.append({"test": self.id(), "actual_fixture_compilation": Result})
		return Root, Library, Runtime

	def original_inventory(self, Runtime, Names, Tag, RequireFailure=False):
		Directory = Runtime.LogDir / ("original-inventory-" + Tag)
		Directory.mkdir(parents=True)
		Output = Directory / "imports.json"
		Imports = "#[" + ", ".join("{ module := `" + Name + " }" for Name in ["Init", *Names]) + "]"
		Code = "import Lean\nopen Lean Elab Command\nrun_cmd do\n  let Environment ← importModules " + Imports + " {}\n  let mut Modules := #[]\n  for Name in Environment.header.moduleNames do\n    let File ← findOLean Name\n    Modules := Modules.push (Json.mkObj [(\"module\", toJson Name.toString), (\"olean\", toJson File.toString)])\n  IO.FS.writeFile " + json.dumps(tool_path(Output, Runtime.Command)) + " (Json.arr Modules |>.compress)\n"
		Source = Directory / "Inventory.lean"
		Source.write_text(Code, encoding="utf-8")
		Result = Runtime.execute([tool_path(Source, Runtime.Command)], 60)
		if(RequireFailure):
			self.assertNotEqual(result_status(Result), "passed", full_output(Result))
			self.assertFalse(Output.is_file())
			self.Results.append({"test": self.id(), "reference_names": Names, "original_importModules_execution": Result, "original_rejected_incomplete_or_corrupt_module": True})
			return None
		self.assertEqual(result_status(Result), "passed", full_output(Result))
		Expected = {}
		for Item in json.loads(Output.read_text(encoding="utf-8")):
			Olean = host_path(Item["olean"])
			for Suffix in ("", ".server", ".private"):
				PathValue = Path(str(Olean) + Suffix)
				if(PathValue.is_file()):
					Expected[Item["module"] + Suffix] = os.path.normcase(str(PathValue.resolve()))
		self.Results.append({"test": self.id(), "reference_names": Names, "original_importModules_execution": Result, "original_inventory_sha256": sha256_file(Output), "original_inventory_count_with_parts": len(Expected)})
		return Expected

	def test_exact_module_and_part_paths_for_private_transitive_and_duplicate_imports(self):
		_, Library, Runtime = self.fixture()
		self.assertTrue((Library / "InvBranch.olean.server").is_file())
		self.assertTrue((Library / "InvBranch.olean.private").is_file())
		Session = FeedbackSession(Runtime, 60, "cli")
		try:
			Cases = [[], ["InvLeaf"], ["InvBranch"], ["InvConsumer"], ["InvBranch", "InvLeaf", "InvBranch"]]
			for Index, Names in enumerate(Cases):
				with self.subTest(Names=Names):
					Expected = self.original_inventory(Runtime, Names, str(Index))
					Actual = Session.inventory("\n".join("import " + Name for Name in Names))
					Normalized = {Name: os.path.normcase(str(Path(Value).resolve())) for Name, Value in Actual.items()}
					self.assertEqual(Normalized, Expected)
					self.Results.append({"test": self.id(), "names": Names, "exact_module_and_part_paths_equal": True, "artifact_count": len(Actual), "inv_parts": sorted(Name for Name in Actual if Name.startswith("Inv"))})
		finally:
			Session.close()

	def test_missing_transitive_artifact_fails_and_restored_artifact_succeeds(self):
		_, Library, Runtime = self.fixture()
		Session = FeedbackSession(Runtime, 60, "cli")
		Artifact = Library / "InvLeaf.olean"
		Preserved = Artifact.with_suffix(".preserved-olean")
		Artifact.rename(Preserved)
		try:
			with self.assertRaises(ProtocolFailure) as Failure:
				Session.inventory("import InvConsumer")
			self.Results.append({"test": self.id(), "missing_transitive_artifact_error": str(Failure.exception), "missing_path": str(Artifact)})
		finally:
			Preserved.rename(Artifact)
		try:
			self.assertIn("InvLeaf", Session.inventory("import InvConsumer"))
		finally:
			Session.close()

	def test_corrupt_public_server_and_private_metadata_fail(self):
		_, Library, Runtime = self.fixture()
		Session = FeedbackSession(Runtime, 60, "cli")
		try:
			for Suffix in ("", ".server", ".private"):
				with self.subTest(Suffix=Suffix):
					Artifact = Path(str(Library / "InvBranch.olean") + Suffix)
					Original = Artifact.read_bytes()
					Artifact.write_bytes(b"invalid compiled metadata\n")
					try:
						with self.assertRaises(ProtocolFailure) as Failure:
							Session.inventory("import InvConsumer")
						self.Results.append({"test": self.id(), "corrupted_part": Suffix, "failure": str(Failure.exception)})
					finally:
						Artifact.write_bytes(Original)
					self.assertIn("InvBranch", Session.inventory("import InvConsumer"))
		finally:
			Session.close()

	def test_missing_required_parts_match_original_direct_transitive_and_import_all_rejection(self):
		_, Library, Runtime = self.fixture()
		Session = FeedbackSession(Runtime, 60, "cli")
		Initial = {str(File.relative_to(Library)): sha256_file(File) for File in Library.rglob("*") if File.is_file()}
		Cases = [
			(["InvBranch"], ["InvBranch.olean.server"]),
			(["InvBranch"], ["InvBranch.olean.private"]),
			(["InvConsumer"], ["InvBranch.olean.server", "InvBranch.olean.private"]),
			(["InvConsumer"], ["InvConsumer.olean.server"]),
			(["InvConsumer"], ["InvConsumer.olean.private"]),
			(["InvConsumer"], ["InvLeaf.olean.private"]),
			(["InvConsumer"], ["InvBranch.ir"]),
			(["InvConsumer"], ["InvLeaf.ir"]),
		]
		try:
			for Index, (Names, RelativeParts) in enumerate(Cases):
				with self.subTest(Names=Names, Parts=RelativeParts):
					Moved = []
					try:
						for Relative in RelativeParts:
							Artifact = Library / Relative
							self.assertTrue(Artifact.is_file(), Relative)
							Preserved = Path(str(Artifact) + ".required-part-preserved")
							self.assertFalse(Preserved.exists())
							Artifact.rename(Preserved)
							Moved.append((Artifact, Preserved))
						self.original_inventory(Runtime, Names, "missing-required-" + str(Index), RequireFailure=True)
						with self.assertRaises(ProtocolFailure) as Failure:
							Session.inventory("\n".join("import " + Name for Name in Names))
						self.Results.append({"test": self.id(), "names": Names, "missing_required_parts": RelativeParts, "new_inventory_error": str(Failure.exception), "old_and_new_rejected": True})
					finally:
						for Artifact, Preserved in reversed(Moved):
							Preserved.rename(Artifact)
					Expected = self.original_inventory(Runtime, Names, "restored-required-" + str(Index))
					Actual = Session.inventory("\n".join("import " + Name for Name in Names))
					self.assertEqual({Name: os.path.normcase(str(Path(Value).resolve())) for Name, Value in Actual.items()}, Expected)
					self.assertEqual({str(File.relative_to(Library)): sha256_file(File) for File in Library.rglob("*") if File.is_file()}, Initial)
					self.Results.append({"test": self.id(), "parts_restored": RelativeParts, "full_original_map_equal_after_restore": True, "all_compiled_bytes_restored": True})
		finally:
			Session.close()

	def test_legacy_nonmodule_without_side_and_ir_parts_remains_valid(self):
		Root, Library, Runtime = self.fixture()
		Source = Root / "InvLegacy.lean"
		Source.write_text("import InvConsumer\ntheorem inventory_legacy : True := True.intro\n", encoding="utf-8")
		Result = Runtime.execute(["-R", tool_path(Root, Runtime.Command), "-o", tool_path(Library / "InvLegacy.olean", Runtime.Command), tool_path(Source, Runtime.Command)], 60)
		self.assertEqual(result_status(Result), "passed", full_output(Result))
		self.Results.append({"test": self.id(), "actual_legacy_compilation": Result})
		for Relative in ("InvLegacy.olean.server", "InvLegacy.olean.private", "InvLegacy.ir"):
			self.assertFalse((Library / Relative).exists())
		Expected = self.original_inventory(Runtime, ["InvLegacy"], "legacy-no-optional-parts")
		Session = FeedbackSession(Runtime, 60, "cli")
		try:
			Actual = Session.inventory("import InvLegacy")
			self.assertEqual({Name: os.path.normcase(str(Path(Value).resolve())) for Name, Value in Actual.items()}, Expected)
			self.Results.append({"test": self.id(), "legacy_without_optional_parts_original_map_equal": True})
		finally:
			Session.close()

	def test_corrupt_interpreter_metadata_matches_original_rejection(self):
		_, Library, Runtime = self.fixture()
		Artifact = Library / "InvBranch.ir"
		Original = Artifact.read_bytes()
		OriginalHash = sha256_file(Artifact)
		Session = FeedbackSession(Runtime, 60, "cli")
		try:
			Artifact.write_bytes(b"invalid interpreter metadata\n")
			try:
				self.original_inventory(Runtime, ["InvConsumer"], "corrupt-ir", RequireFailure=True)
				with self.assertRaises(ProtocolFailure) as Failure:
					Session.inventory("import InvConsumer")
				self.Results.append({"test": self.id(), "corrupt_interpreter_metadata": str(Artifact), "new_inventory_error": str(Failure.exception), "old_and_new_rejected": True})
			finally:
				Artifact.write_bytes(Original)
			Expected = self.original_inventory(Runtime, ["InvConsumer"], "restored-ir")
			Actual = Session.inventory("import InvConsumer")
			self.assertEqual({Name: os.path.normcase(str(Path(Value).resolve())) for Name, Value in Actual.items()}, Expected)
			self.assertEqual(sha256_file(Artifact), OriginalHash)
		finally:
			Session.close()

	def test_every_compiled_part_and_source_change_invalidates_the_dependency_key(self):
		Root, Library, Runtime = self.fixture()
		Target = Root / "Target.lean"
		Text = "import InvConsumer\ntheorem target : True := True.intro\n"
		Target.write_text(Text, encoding="utf-8")
		Session = FeedbackSession(Runtime, 60, "cli")
		try:
			OriginalKey = Session.dependency_key(Target, Text)
			for Suffix in ("", ".server", ".private"):
				with self.subTest(Suffix=Suffix):
					Artifact = Path(str(Library / "InvBranch.olean") + Suffix)
					Original = Artifact.read_bytes()
					Artifact.write_bytes(Original + b"changed artifact identity")
					try:
						Changed = Session.dependency_key(Target, Text)
						self.assertNotEqual(Changed, OriginalKey)
						self.Results.append({"test": self.id(), "changed_part": Suffix, "original_key": OriginalKey, "changed_key": Changed, "artifact_hash_changed_without_source_change": True})
					finally:
						Artifact.write_bytes(Original)
					self.assertEqual(Session.dependency_key(Target, Text), OriginalKey)
			Source = Root / "InvLeaf.lean"
			OriginalSource = Source.read_bytes()
			Source.write_bytes(OriginalSource + b"\n-- source version changed\n")
			try:
				self.assertNotEqual(Session.dependency_key(Target, Text), OriginalKey)
			finally:
				Source.write_bytes(OriginalSource)
			self.assertEqual(Session.dependency_key(Target, Text), OriginalKey)
		finally:
			Session.close()


if(__name__ == "__main__"):
	unittest.main()
