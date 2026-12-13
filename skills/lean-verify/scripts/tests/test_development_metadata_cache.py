#!/usr/bin/env python3
"""Pure Python cache protocol controls. These fixtures are not compiled Lean."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lean_feedback
import lean_develop
import lean_runtime
from lean_feedback import FeedbackSession, ProtocolFailure, import_name_expression, import_name_key, validate_metadata_graph
from lean_runtime import hash_json, sha256_file


_PortableEvidenceDirectory = None


def portable_evidence_directory():
	global _PortableEvidenceDirectory
	if(_PortableEvidenceDirectory is None):
		Selected = os.environ.get("LEAN_VERIFY_PORTABLE_EVIDENCE_DIR")
		_PortableEvidenceDirectory = Path(Selected) if Selected else Path(tempfile.mkdtemp(prefix="lean-verify-portable-evidence-", dir=os.environ.get("LEAN_VERIFY_TEST_TMPDIR")))
		_PortableEvidenceDirectory.mkdir(parents=True, exist_ok=True)
	return _PortableEvidenceDirectory


def string_name(*Components):
	Value = ["anonymous"]
	for Component in Components:
		Value = ["str", Value, Component]
	return Value


def split_name_expressions(Source):
	Line = next(Line for Line in Source.splitlines() if "let DirectNames : Array Name := #[" in Line)
	Text = Line.split("#[", 1)[1][:-1]
	Values, Start, Depth, Quoted, Escaped = [], 0, 0, False, False
	for Index, Character in enumerate(Text):
		if(Quoted):
			if(Escaped):
				Escaped = False
			elif(Character == "\\"):
				Escaped = True
			elif(Character == '"'):
				Quoted = False
		elif(Character == '"'):
			Quoted = True
		elif(Character == "("):
			Depth += 1
		elif(Character == ")"):
			Depth -= 1
		elif(Character == "," and Depth == 0):
			Values.append(Text[Start:Index].strip())
			Start = Index + 1
	if(Text[Start:].strip()):
		Values.append(Text[Start:].strip())
	return Values


class PureRuntime:
	"""Recognize the tool's emitted protocol requests; never launch a subprocess."""
	def __init__(self, Directory):
		self.Root = Directory / "project"
		self.Root.mkdir()
		self.LogDir = Directory / "output"
		self.LogDir.mkdir()
		self.Library = Directory / "library"
		self.Library.mkdir()
		self.Command = ["synthetic-no-Lean-execution"]
		self.SearchPaths = [self.Library]
		self.Environment = None
		self.EnvironmentVersion = 1
		self.Rows = {}
		self.Phases = []
		self.Codes = []
		self.HeaderNames = [string_name("Init"), string_name("GenericRoot")]
		self.ProducerHeaderNames = [string_name("Init"), string_name("Lean")]
		self.Hook = None
		self.ResponseMode = None
		self.add_module(string_name("Init"), "Init", [], IsModule=False)
		self.add_module(string_name("Lean"), "Lean", [string_name("Init")])
		self.add_module(string_name("GenericLeaf"), "GenericLeaf", [])
		self.add_module(string_name("GenericRoot"), "GenericRoot", [string_name("GenericLeaf")])

	def environment(self, CheckDeadline=None):
		if(CheckDeadline):
			CheckDeadline()
		return {"sha256": hash_json({"version": self.EnvironmentVersion}), "lean_status": "passed", "prefix": str(self.Library), "binary_hashes": {"bin/lean.exe": hash_json({"synthetic_binary": self.EnvironmentVersion})}, "fixture_scope": "pure Python; no Lean runtime"}

	def command_env(self):
		return {"LEAN_PATH": os.pathsep.join(str(Value) for Value in self.SearchPaths)}

	def add_module(self, Name, Spelling, Imports, IsModule=True):
		Olean = self.Library / ("artifact-" + import_name_key(Name) + ".olean")
		for Suffix in (("", ".server", ".private") if IsModule else ("",)):
			Path(str(Olean) + Suffix).write_bytes((Spelling + Suffix + "; synthetic byte fixture").encode())
		if(IsModule):
			Olean.with_suffix(".ir").write_bytes((Spelling + "; synthetic IR fixture").encode())
		self.Rows[import_name_key(Name)] = {"name": Name, "module": Spelling, "olean": str(Olean), "imports": Imports, "is_module": IsModule, "ir_required": IsModule,
			"import_kinds": [{"name": Value, "import_all": False, "is_exported": True, "is_meta": False} for Value in Imports]}

	def resolution(self, Name):
		Row = self.Rows[import_name_key(Name)]
		Olean = Row["olean"]
		Paths = [Olean, Olean + ".server", Olean + ".private", str(Path(Olean).with_suffix(".ir"))]
		return {"name": copy.deepcopy(Name), "module": Row["module"], "olean": Olean,
			"artifacts": [{"path": Value, "exists": Path(Value).exists()} for Value in Paths]}

	def metadata(self, Name):
		Row = copy.deepcopy(self.Rows[import_name_key(Name)])
		Resolved = self.resolution(Name)
		Parts = [Resolved["artifacts"][0]["path"]]
		if(Resolved["artifacts"][1]["exists"]):
			Parts.append(Resolved["artifacts"][1]["path"])
			if(Resolved["artifacts"][2]["exists"]):
				Parts.append(Resolved["artifacts"][2]["path"])
		Row["parts"] = Parts
		Row["ir"] = Resolved["artifacts"][3]["path"] if Resolved["artifacts"][3]["exists"] else None
		return Row

	def execute(self, Arguments, Timeout):
		File = Path(Arguments[0])
		Code = File.read_text(encoding="utf-8")
		self.Codes.append(Code)
		if(File.name == "ParseImportHeader.lean"):
			Phase = "header"
			SourceLine = next(Line for Line in Code.splitlines() if "let Source : String := " in Line)
			Header = json.loads(SourceLine.split("let Source : String := ", 1)[1])
			Names = self.ProducerHeaderNames if Header == "import Lean\n" else self.HeaderNames
			Rows = [{"name": Value, "module": self.Rows[import_name_key(Value)]["module"], "import_all": False, "is_exported": True, "is_meta": False} for Value in Names]
		else:
			ByExpression = {import_name_expression(Row["name"]): Row["name"] for Row in self.Rows.values()}
			Names = [ByExpression[Expression] for Expression in split_name_expressions(Code)]
			Phase = "metadata" if "readModuleDataParts" in Code else "resolution"
			if(len(Names) > (512 if Phase == "resolution" else 128)):
				raise AssertionError("unbounded resolver or metadata probe")
			Rows = [self.metadata(Name) if Phase == "metadata" else self.resolution(Name) for Name in Names]
		self.Phases.append((Phase, copy.deepcopy(Names)))
		if(self.Hook is not None):
			self.Hook(Phase, File, Rows)
		if(self.ResponseMode == Phase + "-missing"):
			Rows = Rows[:-1]
		if(self.ResponseMode == Phase + "-duplicate" and len(Rows) > 1):
			Rows[1] = copy.deepcopy(Rows[0])
		if(self.ResponseMode == Phase + "-failed"):
			return {"status": "failed", "exit_code": 1, "stdout": "synthetic protocol failure"}
		if(self.ResponseMode == Phase + "-timeout"):
			return {"status": "timeout", "exit_code": None, "stdout": "synthetic interruption"}
		(File.parent / "imports.json").write_text(json.dumps(Rows), encoding="utf-8")
		return {"status": "passed", "exit_code": 0, "simulation_scope": "pure Python protocol fixture; no Lean process"}


class ProcessRuntime(PureRuntime, lean_runtime.LeanRuntime):
	"""Actual Python pipe process with a synthetic metadata service, never Lean."""
	def __init__(self, Directory):
		Directory.mkdir()
		super().__init__(Directory)
		# Synthetic providers for the five actual protocol roots and their full
		# transitive fixture closure. This is never a Lean parser or ABI test.
		Providers = ("Lean.Elab.Import", "Lean.Environment", "Lean.Data.Json.Parser", "Lean.Data.Json.Printer", "Lean.Data.Json.FromToJson")
		self.ProducerHeaderNames = [string_name("Init")]
		for Spelling in Providers:
			Name = string_name(*Spelling.split("."))
			self.add_module(Name, Spelling, [string_name("Lean")])
			self.ProducerHeaderNames.append(Name)
		self.Table = Directory / "synthetic-service-table.json"
		Script = Directory / "synthetic-service.py"
		Script.write_text(r'''import copy
import json
import os
from pathlib import Path
import re
import sys
import time

TablePath = Path(os.environ["SYNTHETIC_METADATA_TABLE"])
def table():
    return json.loads(TablePath.read_text(encoding="utf-8"))
Script = Path(sys.argv[-1])
Token = re.search(r'\("token", toJson "([0-9a-f]{32})"\)', Script.read_text(encoding="utf-8"))[1]
BootTable = table()
Lean = next(Row for Row in BootTable["modules"] if Row["module"] == "Lean")
BootFeature = b"changed-feature" in Path(Lean["olean"] + ".private").read_bytes()
def send(Id, Kind, Rows, Regions=0):
    Response = {"schema": "lean-development-metadata-session/v1", "token": Token, "id": Id, "kind": Kind,
                "rows_json": json.dumps(Rows, ensure_ascii=False), "regions": Regions, "regions_released": Regions}
    Mode = table()["response_mode"]
    if Kind != "ready":
        if Mode == "token": Response["token"] = "wrong"
        if Mode == "id": Response["id"] = False
        if Mode == "kind": Response["kind"] = "wrong"
        if Mode == "regions": Response["regions_released"] = Regions + 1
        if Mode == "missing": Response["rows_json"] = json.dumps(Rows[:-1])
        if Mode == "malformed":
            print("{malformed", flush=True)
            return
        if Mode == "eof": sys.exit(2)
        if Mode == "close-failed" and Kind == "close": sys.exit(3)
        if Mode == "stall": time.sleep(20)
    print(json.dumps(Response, ensure_ascii=False), flush=True)
send(0, "ready", [])
for Line in sys.stdin:
    Request = json.loads(Line)
    Kind, Id = Request["kind"], Request["id"]
    Current = table()
    if Kind == "close":
        send(Id, Kind, [])
        break
    Modules = {json.dumps(Row["name"], sort_keys=True): Row for Row in Current["modules"]}
    Names = Current["producer_names"] if Kind == "header" and Request["header"] == Current["producer_header"] else Current["header_names"] if Kind == "header" else Request["names"]
    assert Kind == "header" or 1 <= len(Names) <= (512 if Kind == "resolution" else 128)
    Rows, Regions = [], 0
    for Name in Names:
        Row = copy.deepcopy(Modules[json.dumps(Name, sort_keys=True)])
        if Kind == "header":
            Rows.append({"name": Name, "module": Row["module"], "import_all": False, "is_exported": True, "is_meta": False})
            continue
        Olean = Row["olean"]
        Paths = [Olean, Olean + ".server", Olean + ".private", str(Path(Olean).with_suffix(".ir"))]
        Exists = [Path(Value).exists() for Value in Paths]
        if Kind == "resolution":
            Rows.append({"name": Name, "module": Row["module"], "olean": Olean, "artifacts": [{"path": Value, "exists": Present} for Value, Present in zip(Paths, Exists)]})
            continue
        Row["parts"] = Paths[:1] + (Paths[1:2] + (Paths[2:3] if Exists[2] else []) if Exists[1] else [])
        Row["ir"] = Paths[3] if Exists[3] else None
        if Row["module"] == "GenericRoot": Row["import_kinds"][0]["is_meta"] = BootFeature
        Regions += len(Row["parts"]) + (Row["ir"] is not None)
        Rows.append(Row)
    send(Id, Kind, Rows, Regions)
''', encoding="utf-8", newline="\n")
		self.Command = [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(Script)]

	def command_env(self):
		write = {"modules": list(self.Rows.values()), "header_names": self.HeaderNames, "producer_names": self.ProducerHeaderNames, "producer_header": lean_runtime.DEVELOPMENT_METADATA_PRODUCER_HEADER, "response_mode": self.ResponseMode}
		lean_runtime.write_json(self.Table, write)
		return {**os.environ, "SYNTHETIC_METADATA_TABLE": str(self.Table)}


class DevelopmentMetadataControls(unittest.TestCase):
	def setUp(self):
		self.Temp = tempfile.TemporaryDirectory(prefix="metadata-cache-pure-", dir=os.environ.get("LEAN_VERIFY_TEST_TMPDIR"))
		self.addCleanup(self.Temp.cleanup)
		# Match LeanRuntime: a Windows TEMP short name can differ from Source.resolve().
		self.Directory = Path(self.Temp.name).resolve()
		self.Runtime = PureRuntime(self.Directory)
		self.ToolsDirectory = self.Directory / "loaded-tools"
		self.ToolsDirectory.mkdir()
		for Name in lean_develop.DEVELOP_TOOLS:
			shutil.copyfile(lean_feedback.SCRIPT_DIR / Name, self.ToolsDirectory / Name)
		self.Tools = {Name: sha256_file(self.ToolsDirectory / Name) for Name in lean_develop.DEVELOP_TOOLS}
		self.DirectoryPatch = patch.object(lean_feedback, "SCRIPT_DIR", self.ToolsDirectory)
		self.DirectoryPatch.start()
		self.addCleanup(self.DirectoryPatch.stop)
		self.Session = FeedbackSession(self.Runtime, 60, "cli")
		self.Session.enable_development_metadata_cache(self.Tools, lean_develop.LOADED_DEVELOP_CODE_HASHES)
		self.addCleanup(self.Session.close)

	def inventory(self):
		return self.Session.inventory(self.Session.import_header("import GenericRoot\ntheorem sample : True := True.intro\n"))

	def completed(self):
		return list(self.Runtime.LogDir.glob("imports-*/imports.json"))

	def assert_incomplete(self, Action, Pattern):
		Before = set(self.completed())
		CacheBefore = copy.deepcopy(self.Session.DevelopmentMetadataCache)
		with self.assertRaisesRegex(ProtocolFailure, Pattern):
			Action()
		self.assertEqual(set(self.completed()), Before)
		self.assertEqual(self.Session.DevelopmentMetadataCache, CacheBefore)
		self.assertIsNone(self.Session.MetadataCacheLastSummary)

	def test_hit_reuses_metadata_and_still_resolves_all_current_providers(self):
		First = self.inventory()
		# Two bootstrap discovery rows are counted as real reads in addition
		# to the four accepted producer/candidate rows observed under that epoch.
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 6)
		self.assertEqual(self.Session.MetadataCacheLastSummary["producer_discovery"]["metadata_reads"], 2)
		self.assertEqual(self.Session.MetadataCacheLastSummary["producer_validation"]["metadata_reads"], 2)
		Count = len(self.Runtime.Phases)
		self.assertEqual(First, self.inventory())
		Summary = self.Session.MetadataCacheLastSummary
		self.assertEqual((Summary["cache_hits"], Summary["metadata_reads"]), (4, 0))
		self.assertEqual([Phase for Phase, _ in self.Runtime.Phases[Count:]], ["header", "resolution", "header", "resolution", "resolution", "resolution"])
		self.assertFalse(Summary["exact_root_passed"])
		self.assertIn("not a new kernel check of imports", Summary["scope"])
		self.assertIn("GenericRoot.ir", First)

	def test_returned_inventory_mutation_cannot_change_nested_cached_metadata(self):
		Returned = self.inventory()
		ExpectedInventory = copy.deepcopy(Returned)
		CacheBefore = copy.deepcopy(self.Session.DevelopmentMetadataCache)
		ProducerBefore = copy.deepcopy(self.Session.DevelopmentProducerBinding)
		self.assertTrue(all(isinstance(Value, str) for Value in Returned.values()))
		def mutable_ids(Value):
			if(isinstance(Value, dict)):
				return {id(Value)}.union(*(mutable_ids(Child) for Child in Value.values()))
			if(isinstance(Value, list)):
				return {id(Value)}.union(*(mutable_ids(Child) for Child in Value))
			return set()
		CacheIds = mutable_ids(self.Session.DevelopmentMetadataCache)
		self.assertFalse(CacheIds & mutable_ids(Returned))
		# The bootstrap payload and public summary also cannot alias cached Name,
		# imports or import_kinds containers. Cache rows have independent copies.
		self.assertFalse(CacheIds & mutable_ids(self.Session.DevelopmentProducerBinding))
		self.assertFalse(CacheIds & mutable_ids(self.Session.MetadataCacheLastSummary))
		Returned["GenericRoot"] = "caller changed the returned provider path"
		Returned.clear()
		Returned["injected"] = {"name": string_name("Changed"), "imports": [], "import_kinds": []}
		self.assertEqual(self.Session.DevelopmentMetadataCache, CacheBefore)
		self.assertEqual(self.Session.DevelopmentProducerBinding, ProducerBefore)
		self.assertEqual(self.inventory(), ExpectedInventory)
		self.assertEqual((self.Session.MetadataCacheLastSummary["cache_hits"], self.Session.MetadataCacheLastSummary["metadata_reads"]), (4, 0))

	def test_public_summary_name_mutation_rejects_producer_binding_without_mutating_cache(self):
		self.inventory()
		CacheBefore = copy.deepcopy(self.Session.DevelopmentMetadataCache)
		# This public summary Name aliases the sealed bootstrap roots, rather than
		# cache metadata. The next action must reject the altered sealed payload.
		self.Session.MetadataCacheLastSummary["producer_imports"][1]["name"][2] = "CallerChangedProducerName"
		self.assertEqual(self.Session.DevelopmentMetadataCache, CacheBefore)
		self.assert_incomplete(self.inventory, "invalid development metadata producer binding")

	def test_each_nested_cache_name_imports_and_kind_mutation_is_rejected(self):
		for Field in ("name", "imports", "import_kinds"):
			with self.subTest(Field=Field):
				self.Session.query({"action": "restart"})
				self.inventory()
				Entry = next(Value for Value in self.Session.DevelopmentMetadataCache.values() if Value["metadata"]["module"] == "GenericRoot")
				if(Field == "name"):
					Entry["metadata"]["name"][2] = "CallerChangedRootName"
				elif(Field == "imports"):
					Entry["metadata"]["imports"][0][2] = "CallerChangedImportName"
				else:
					Entry["metadata"]["import_kinds"][0]["is_meta"] = True
				self.assertNotEqual(Entry["metadata_sha256"], hash_json(Entry["metadata"]))
				self.assert_incomplete(self.inventory, "invalid development compiled metadata cache entry")

	def test_each_main_server_private_and_ir_change_invalidates_only_that_module(self):
		self.inventory()
		Row = self.Runtime.Rows[import_name_key(string_name("GenericLeaf"))]
		Olean = Path(Row["olean"])
		for File in (Olean, Path(str(Olean) + ".server"), Path(str(Olean) + ".private"), Olean.with_suffix(".ir")):
			with self.subTest(File=File):
				Stat = File.stat()
				Raw = File.read_bytes()
				File.write_bytes(bytes([Raw[0] ^ 1]) + Raw[1:])
				os.utime(File, ns=(Stat.st_atime_ns, Stat.st_mtime_ns))
				self.inventory()
				self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 1)
				self.assertEqual(self.Session.MetadataCacheLastSummary["cache_hits"], 3)

	def test_missing_main_is_never_a_hit(self):
		self.inventory()
		Path(self.Runtime.Rows[import_name_key(string_name("GenericLeaf"))]["olean"]).unlink()
		self.assert_incomplete(self.inventory, "artifact is missing")

	def test_each_missing_required_part_is_incomplete(self):
		self.inventory()
		Row = self.Runtime.Rows[import_name_key(string_name("GenericLeaf"))]
		for Suffix in (".server", ".private", ".ir"):
			with self.subTest(Suffix=Suffix):
				File = Path(Row["olean"]).with_suffix(".ir") if Suffix == ".ir" else Path(Row["olean"] + Suffix)
				Raw = File.read_bytes()
				File.unlink()
				self.assert_incomplete(self.inventory, "consumed import artifact metadata")
				File.write_bytes(Raw)

	def test_new_optional_bootstrap_parts_invalidate_all_metadata_reuse(self):
		self.inventory()
		Row = self.Runtime.Rows[import_name_key(string_name("Init"))]
		for File in (Path(Row["olean"] + ".server"), Path(Row["olean"] + ".private"), Path(Row["olean"]).with_suffix(".ir")):
			File.write_bytes(b"new optional synthetic artifact")
			Result = self.inventory()
			self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 6)
		self.assertIn("Init.private", Result)
		self.assertIn("Init.ir", Result)

	def test_new_optional_candidate_parts_invalidate_only_the_candidate_module(self):
		Name = string_name("GenericLegacy")
		self.Runtime.add_module(Name, "GenericLegacy", [], IsModule=False)
		Root = self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]
		Root["imports"] = [Name]
		Root["import_kinds"] = [{"name": Name, "import_all": False, "is_exported": True, "is_meta": False}]
		self.inventory()
		Row = self.Runtime.Rows[import_name_key(Name)]
		for File in (Path(Row["olean"] + ".server"), Path(Row["olean"] + ".private"), Path(Row["olean"]).with_suffix(".ir")):
			File.write_bytes(b"new optional synthetic candidate artifact")
			Result = self.inventory()
			self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 1)
		self.assertIn("GenericLegacy.private", Result)
		self.assertIn("GenericLegacy.ir", Result)

	def test_bootstrap_producer_is_independently_bound_and_cannot_leave_cached_candidate_metadata_current(self):
		First = self.inventory()
		self.assertIn("metadata-producer:Lean", First)
		self.assertEqual(self.Session.MetadataCacheLastSummary["candidate_provider_count"], 3)
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_producer_provider_count"], 2)
		Row = self.Runtime.Rows[import_name_key(string_name("Lean"))]
		File = Path(Row["olean"] + ".private")
		File.write_bytes(File.read_bytes() + b" changed producer metadata")
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["cache_hits"], 0)
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 6)
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 0)

	def add_transitive_producer(self):
		Name = string_name("ProducerTransitive")
		self.Runtime.add_module(Name, "ProducerTransitive", [])
		Lean = self.Runtime.Rows[import_name_key(string_name("Lean"))]
		Lean["imports"].append(Name)
		Lean["import_kinds"].append({"name": Name, "import_all": False, "is_exported": True, "is_meta": False})
		return self.Runtime.Rows[import_name_key(Name)]

	def current_root_kind(self):
		Rows = json.loads(Path(self.Session.MetadataCacheLastSummary["manifest"]).read_text(encoding="utf-8"))
		return next(Row for Row in Rows if Row["name"] == string_name("GenericRoot"))["import_kinds"][0]["is_meta"]

	def assert_current_warm_matches_fresh(self):
		self.inventory()
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 0)
		Cached = json.loads(Path(self.Session.MetadataCacheLastSummary["manifest"]).read_text(encoding="utf-8"))
		CachedProducer = self.Session.DevelopmentProducerBinding["sha256"]
		self.Session.query({"action": "restart"})
		self.inventory()
		Fresh = json.loads(Path(self.Session.MetadataCacheLastSummary["manifest"]).read_text(encoding="utf-8"))
		self.assertEqual(Fresh, Cached)
		self.assertEqual(self.Session.DevelopmentProducerBinding["sha256"], CachedProducer)
		self.assertTrue(self.current_root_kind())

	def test_cold_and_invalid_producer_changes_after_candidate_observation_reject_then_match_fresh(self):
		Producer = self.add_transitive_producer()
		Private = Path(Producer["olean"] + ".private")
		for Mode in ("cold", "invalid-before-call"):
			with self.subTest(Mode=Mode):
				self.Session.query({"action": "restart"})
				self.Runtime.Hook = None
				self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]["import_kinds"][0]["is_meta"] = False
				if(Mode == "invalid-before-call"):
					self.inventory()
					Private.write_bytes(Private.read_bytes() + b" invalidate the previous producer epoch")
				CacheBefore = copy.deepcopy(self.Session.DevelopmentMetadataCache)
				ProducerBefore = copy.deepcopy(self.Session.DevelopmentProducerBinding)
				CompleteBefore = set(self.completed())
				Changed = []
				def change_after_candidate_observation(Phase, File, Rows):
					if(Phase == "metadata" and any(Row["module"] == "GenericRoot" for Row in Rows) and not Changed):
						Changed.append(True)
						Private.write_bytes(Private.read_bytes() + b" producer changed after candidate rows were generated")
						self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]["import_kinds"][0]["is_meta"] = True
				self.Runtime.Hook = change_after_candidate_observation
				try:
					self.inventory()
					Failure = None
				except ProtocolFailure as Error:
					Failure = str(Error)
				if(Failure is None):
					Cold = {"metadata_reads": self.Session.MetadataCacheLastSummary["metadata_reads"], "is_meta": self.current_root_kind(), "seal": self.Session.DevelopmentProducerBinding["sha256"]}
					self.Runtime.Hook = None
					self.inventory()
					Warm = {"cache_hits": self.Session.MetadataCacheLastSummary["cache_hits"], "metadata_reads": self.Session.MetadataCacheLastSummary["metadata_reads"], "is_meta": self.current_root_kind(), "seal": self.Session.DevelopmentProducerBinding["sha256"]}
					self.Session.query({"action": "restart"})
					self.inventory()
					Fresh = {"is_meta": self.current_root_kind(), "seal": self.Session.DevelopmentProducerBinding["sha256"]}
					self.fail("candidate metadata bound to a later cold producer seal: " + json.dumps({"mode": Mode, "cold": Cold, "warm": Warm, "fresh": Fresh, "same_seals": Cold["seal"] == Warm["seal"] == Fresh["seal"]}))
				self.assertTrue(Changed)
				self.assertEqual(self.Session.DevelopmentMetadataCache, CacheBefore)
				self.assertEqual(self.Session.DevelopmentProducerBinding, ProducerBefore)
				self.assertEqual(set(self.completed()), CompleteBefore)
				self.assertIsNone(self.Session.MetadataCacheLastSummary)
				self.Runtime.Hook = None
				self.assert_current_warm_matches_fresh()

	def test_discovery_early_rows_are_reobserved_under_the_complete_producer_seal(self):
		Producer = self.add_transitive_producer()
		Changed = []
		def change_unvisited_producer(Phase, File, Rows):
			if(Phase == "metadata" and File.parent.name == "producer-discovery-batch-0" and not Changed):
				Changed.append(True)
				Private = Path(Producer["olean"] + ".private")
				Private.write_bytes(Private.read_bytes() + b" changed before the transitive provider was visited")
				self.Runtime.Rows[import_name_key(string_name("Lean"))]["import_kinds"][1]["is_meta"] = True
				self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]["import_kinds"][0]["is_meta"] = True
		self.Runtime.Hook = change_unvisited_producer
		self.assert_incomplete(self.inventory, "producer epoch changed during discovery validation")
		self.assertTrue(Changed)
		self.assertFalse(any(Phase == "metadata" and string_name("GenericRoot") in Names for Phase, Names in self.Runtime.Phases))
		self.assertFalse(any(FileCode.startswith("import Lean") and 'development-import-header' in FileCode and "import GenericRoot" in FileCode for FileCode in self.Runtime.Codes))
		self.Runtime.Hook = None
		self.assert_current_warm_matches_fresh()

	def test_new_transitive_producer_between_discovery_and_validation_is_rejected(self):
		Producer = self.add_transitive_producer()
		Changed = []
		def add_after_discovery(Phase, File, Rows):
			if(Phase == "resolution" and File.parent.parent.name == "producer-validation-batch-0" and not Changed):
				Changed.append(True)
				Added = string_name("ProducerAddedAfterDiscovery")
				self.Runtime.add_module(Added, "ProducerAddedAfterDiscovery", [])
				Producer["imports"].append(Added)
				Producer["import_kinds"].append({"name": Added, "import_all": False, "is_exported": True, "is_meta": False})
				Private = Path(Producer["olean"] + ".private")
				Private.write_bytes(Private.read_bytes() + b" new transitive provider after discovery")
				self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]["import_kinds"][0]["is_meta"] = True
		self.Runtime.Hook = add_after_discovery
		self.assert_incomplete(self.inventory, "producer epoch changed during discovery validation")
		self.assertTrue(Changed)
		self.assertFalse(any(Phase == "metadata" and string_name("GenericRoot") in Names for Phase, Names in self.Runtime.Phases))
		self.Runtime.Hook = None
		self.assert_current_warm_matches_fresh()

	def test_candidate_header_is_after_stable_producer_and_a_header_time_change_rejects(self):
		Producer = self.add_transitive_producer()
		Changed = []
		def change_at_header(Phase, File, Rows):
			if(Phase == "header" and File.parent.name == "header"):
				Observed = [Names for ObservedPhase, Names in self.Runtime.Phases if ObservedPhase == "metadata"]
				self.assertEqual(sum(string_name("ProducerTransitive") in Names for Names in Observed), 2)
				self.assertFalse(any(string_name("GenericRoot") in Names for Names in Observed))
				Changed.append(True)
				Private = Path(Producer["olean"] + ".private")
				Private.write_bytes(Private.read_bytes() + b" producer changed while parsing candidate header")
				self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]["import_kinds"][0]["is_meta"] = True
		self.Runtime.Hook = change_at_header
		self.assert_incomplete(self.inventory, "bytes changed during full inventory completion")
		self.assertTrue(Changed)
		self.Runtime.Hook = None
		self.assert_current_warm_matches_fresh()

	def test_discovery_validation_and_candidate_header_share_the_action_deadline(self):
		for Stage in ("producer-discovery-batch-0", "producer-validation-batch-0", "header"):
			with self.subTest(Stage=Stage):
				Clock = types.SimpleNamespace(value=0.0)
				Changed = []
				def late(Phase, File, Rows):
					if(File.parent.name == Stage and Phase == ("header" if Stage == "header" else "metadata")):
						Changed.append(True)
						Clock.value = 100.0
				self.Runtime.Hook = late
				with patch.object(lean_feedback, "time", types.SimpleNamespace(monotonic=lambda: Clock.value)):
					self.assert_incomplete(self.inventory, "action timeout")
				self.assertTrue(Changed)
		self.Runtime.Hook = None

	def test_large_producer_discovery_and_validation_keep_all_probes_bounded(self):
		Names = [string_name("ProducerLeaf" + str(Index)) for Index in range(135)]
		for Index, Name in enumerate(Names):
			self.Runtime.add_module(Name, "ProducerLeaf" + str(Index), [])
		Lean = self.Runtime.Rows[import_name_key(string_name("Lean"))]
		Lean["imports"].extend(Names)
		Lean["import_kinds"].extend({"name": Name, "import_all": False, "is_exported": True, "is_meta": False} for Name in Names)
		self.inventory()
		Summary = self.Session.MetadataCacheLastSummary
		self.assertEqual(Summary["producer_discovery"]["module_count"], 137)
		self.assertEqual(Summary["producer_validation"]["module_count"], 137)
		self.assertEqual(Summary["metadata_reads"], 276)
		self.assertEqual(Summary["producer_preconsumption_sha256"], Summary["metadata_producer_artifacts_sha256"])
		self.inventory()
		self.assertEqual((self.Session.MetadataCacheLastSummary["cache_hits"], self.Session.MetadataCacheLastSummary["metadata_reads"]), (139, 0))
		self.assertTrue(all(len(Names) <= (512 if Phase == "resolution" else 128) for Phase, Names in self.Runtime.Phases if Phase != "header"))

	def test_producer_change_after_precheck_rejects_without_rebinding_and_retry_matches_fresh(self):
		self.inventory()
		CacheBefore = copy.deepcopy(self.Session.DevelopmentMetadataCache)
		ProducerBefore = copy.deepcopy(self.Session.DevelopmentProducerBinding)
		CompleteBefore = set(self.completed())
		Changed = []
		def change_after_precheck(Phase, File, Rows):
			if(Phase == "resolution" and File.parent.name == "resolution" and File.parent.parent.name == "batch-0" and not Changed):
				Changed.append(True)
				Producer = self.Runtime.Rows[import_name_key(string_name("Lean"))]
				Private = Path(Producer["olean"] + ".private")
				Private.write_bytes(Private.read_bytes() + b" changed after producer precheck")
				self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]["import_kinds"][0]["is_meta"] = True
		self.Runtime.Hook = change_after_precheck
		try:
			self.inventory()
		except ProtocolFailure as Error:
			self.assertIn("producer epoch changed", str(Error))
		else:
			Summary = self.Session.MetadataCacheLastSummary
			Root = next(Row for Row in json.loads(Path(Summary["manifest"]).read_text(encoding="utf-8")) if Row["name"] == string_name("GenericRoot"))
			self.fail("producer changed after eligibility but cached rows were rebound: " + json.dumps({"cache_hits": Summary["cache_hits"], "metadata_reads": Summary["metadata_reads"], "cached_is_meta": Root["import_kinds"][0]["is_meta"]}))
		self.assertEqual(Changed, [True])
		self.assertEqual(self.Session.DevelopmentMetadataCache, CacheBefore)
		self.assertEqual(self.Session.DevelopmentProducerBinding, ProducerBefore)
		self.assertEqual(set(self.completed()), CompleteBefore)
		self.assertIsNone(self.Session.MetadataCacheLastSummary)
		self.Runtime.Hook = None
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 6)
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 0)
		Cached = json.loads(Path(self.Session.MetadataCacheLastSummary["manifest"]).read_text(encoding="utf-8"))
		CachedProducer = self.Session.DevelopmentProducerBinding["sha256"]
		self.Session.query({"action": "restart"})
		self.inventory()
		Fresh = json.loads(Path(self.Session.MetadataCacheLastSummary["manifest"]).read_text(encoding="utf-8"))
		self.assertEqual(Fresh, Cached)
		self.assertEqual(self.Session.DevelopmentProducerBinding["sha256"], CachedProducer)
		Root = next(Row for Row in Cached if Row["name"] == string_name("GenericRoot"))
		self.assertTrue(Root["import_kinds"][0]["is_meta"])

	def test_each_publication_failure_leaves_no_complete_inventory_or_committed_cache(self):
		for TargetName in ("development-producer-binding.json", "development-metadata-cache.json", "imports.json"):
			for AfterMove in (False, True):
				with self.subTest(Target=TargetName, AfterMove=AfterMove):
					CompleteBefore = set(self.completed())
					CacheBefore = copy.deepcopy(self.Session.DevelopmentMetadataCache)
					ProducerBefore = copy.deepcopy(self.Session.DevelopmentProducerBinding)
					OriginalReplace = lean_feedback.os.replace
					Stages = []
					def fail_publish(Source, Target):
						Target = Path(Target)
						if(Target.parent.name.startswith("imports-") and Target.name in ("development-producer-binding.json", "development-metadata-cache.json", "imports.json")):
							Stages.append(Target.name)
							if(Target.name == TargetName):
								if(AfterMove):
									OriginalReplace(Source, Target)
								self.assertFalse(self.Session.DevelopmentMetadataCache)
								raise OSError("injected publication failure at " + TargetName)
						return OriginalReplace(Source, Target)
					with patch.object(lean_feedback.os, "replace", fail_publish), self.assertRaisesRegex(OSError, "injected publication failure"):
						self.inventory()
					self.assertEqual(set(self.completed()), CompleteBefore)
					self.assertEqual(self.Session.DevelopmentMetadataCache, CacheBefore)
					self.assertEqual(self.Session.DevelopmentProducerBinding, ProducerBefore)
					self.assertIsNone(self.Session.MetadataCacheLastSummary)
					self.assertEqual(list(self.Runtime.LogDir.glob("imports-*/development-producer-binding.json")), [])
					self.assertEqual(list(self.Runtime.LogDir.glob("imports-*/development-metadata-cache.json")), [])
					if(TargetName == "imports.json"):
						self.assertEqual(Stages, ["development-producer-binding.json", "development-metadata-cache.json", "imports.json"])

	def test_warm_publication_failure_preserves_previous_cache_and_complete_evidence(self):
		self.inventory()
		CacheBefore = copy.deepcopy(self.Session.DevelopmentMetadataCache)
		CacheObject = self.Session.DevelopmentMetadataCache
		ProducerBefore = copy.deepcopy(self.Session.DevelopmentProducerBinding)
		CompleteBefore = set(self.completed())
		SidecarsBefore = {Name: set(self.Runtime.LogDir.glob("imports-*/" + Name)) for Name in ("development-producer-binding.json", "development-metadata-cache.json")}
		OriginalReplace = lean_feedback.os.replace
		def fail_publish(Source, Target):
			if(Path(Target).name == "development-metadata-cache.json"):
				self.assertIs(self.Session.DevelopmentMetadataCache, CacheObject)
				raise OSError("warm publication failure")
			return OriginalReplace(Source, Target)
		with patch.object(lean_feedback.os, "replace", fail_publish), self.assertRaisesRegex(OSError, "warm publication failure"):
			self.inventory()
		self.assertIs(self.Session.DevelopmentMetadataCache, CacheObject)
		self.assertEqual(self.Session.DevelopmentMetadataCache, CacheBefore)
		self.assertEqual(self.Session.DevelopmentProducerBinding, ProducerBefore)
		self.assertEqual(set(self.completed()), CompleteBefore)
		self.assertIsNone(self.Session.MetadataCacheLastSummary)
		for Name, Previous in SidecarsBefore.items():
			self.assertEqual(set(self.Runtime.LogDir.glob("imports-*/" + Name)), Previous)

	def test_publication_failure_interrupt_and_deadline_matrix_preserves_prior_evidence(self):
		Sentinel = self.Directory / "unrelated-sentinel.bin"
		Sentinel.write_bytes(b"preserve this unrelated file")
		Cases = [(Target, ErrorType, AfterMove) for Target in ("development-producer-binding.json", "development-metadata-cache.json", "imports.json")
			for ErrorType in (OSError, KeyboardInterrupt, SystemExit) for AfterMove in (False, True)]
		Cases.extend((Target, ProtocolFailure, True) for Target in ("development-producer-binding.json", "development-metadata-cache.json", "imports.json"))
		Count = 0
		for Warm in (False, True):
			for TargetName, ErrorType, AfterMove in Cases:
				with self.subTest(Warm=Warm, Target=TargetName, Error=ErrorType.__name__, AfterMove=AfterMove):
					self.Session.query({"action": "restart"})
					if(Warm):
						self.inventory()
					CacheObject = self.Session.DevelopmentMetadataCache
					CacheBefore = copy.deepcopy(CacheObject)
					ProducerBefore = copy.deepcopy(self.Session.DevelopmentProducerBinding)
					EvidenceBefore = {File: File.read_bytes() for Name in ("imports.json", "development-producer-binding.json", "development-metadata-cache.json")
						for File in self.Runtime.LogDir.glob("imports-*/" + Name)}
					OriginalReplace = lean_feedback.os.replace
					Clock = types.SimpleNamespace(value=0.0)
					Changed = []
					def fail_publish(Source, Target):
						Target = Path(Target)
						if(Target.name == TargetName):
							Changed.append(True)
							if(AfterMove):
								OriginalReplace(Source, Target)
							if(ErrorType is ProtocolFailure):
								Clock.value = 100.0
								return None
							raise ErrorType("injected publication interruption")
						return OriginalReplace(Source, Target)
					with patch.object(lean_feedback, "time", types.SimpleNamespace(monotonic=lambda: Clock.value)), patch.object(lean_feedback.os, "replace", fail_publish), self.assertRaises(ErrorType):
						self.inventory()
					self.assertEqual(Changed, [True])
					self.assertIs(self.Session.DevelopmentMetadataCache, CacheObject)
					self.assertEqual(self.Session.DevelopmentMetadataCache, CacheBefore)
					self.assertEqual(self.Session.DevelopmentProducerBinding, ProducerBefore)
					self.assertIsNone(self.Session.MetadataCacheLastSummary)
					EvidenceAfter = {File: File.read_bytes() for Name in ("imports.json", "development-producer-binding.json", "development-metadata-cache.json")
						for File in self.Runtime.LogDir.glob("imports-*/" + Name)}
					self.assertEqual(EvidenceAfter, EvidenceBefore)
					self.assertEqual(Sentinel.read_bytes(), b"preserve this unrelated file")
					Count += 1
		self.assertEqual(Count, 42)

	def test_failed_inventory_quarantine_rename_uses_generated_marker_removal(self):
		OriginalReplace = lean_feedback.os.replace
		def fail_publish_and_quarantine(Source, Target):
			Target = Path(Target)
			if(Target.name == "imports.json"):
				OriginalReplace(Source, Target)
				raise OSError("inventory publication failed after moving")
			if(Target.name == "imports.publication-failed.json"):
				raise OSError("inventory quarantine rename unavailable")
			return OriginalReplace(Source, Target)
		with patch.object(lean_feedback.os, "replace", fail_publish_and_quarantine), self.assertRaisesRegex(OSError, "inventory publication failed after moving"):
			self.inventory()
		self.assertEqual(self.completed(), [])
		self.assertEqual(self.Session.DevelopmentMetadataCache, {})
		self.assertIsNone(self.Session.DevelopmentProducerBinding)
		self.assertIsNone(self.Session.MetadataCacheLastSummary)

	def test_provider_change_with_identical_bytes_uses_actual_new_path(self):
		Before = self.inventory()
		Row = self.Runtime.Rows[import_name_key(string_name("GenericLeaf"))]
		Old = Path(Row["olean"])
		New = self.Directory / "same-prefix-shadow" / Old.name
		New.parent.mkdir()
		for Source, Destination in [(Old, New), (Path(str(Old) + ".server"), Path(str(New) + ".server")), (Path(str(Old) + ".private"), Path(str(New) + ".private")), (Old.with_suffix(".ir"), New.with_suffix(".ir"))]:
			shutil.copyfile(Source, Destination)
		Row["olean"] = str(New)
		After = self.inventory()
		self.assertNotEqual(Before["GenericLeaf"], After["GenericLeaf"])
		self.assertEqual(After["GenericLeaf"], str(New))
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 1)

	def test_environment_and_search_path_order_change_do_not_reuse_old_entries(self):
		self.inventory()
		self.Runtime.EnvironmentVersion += 1
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 6)
		Other = self.Directory / "other-provider"
		Other.mkdir()
		self.Runtime.SearchPaths.append(Other)
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 6)
		self.Runtime.SearchPaths.reverse()
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 6)

	def test_incomplete_duplicate_and_interrupted_responses_never_publish(self):
		for Mode, Pattern in (("resolution-missing", "incomplete current import resolution"), ("resolution-duplicate", "Name identity mismatch"),
			("metadata-missing", "incomplete compiled import metadata batch"), ("metadata-duplicate", "disagrees with current provider resolution"),
			("metadata-failed", "cannot bind imported artifacts"), ("metadata-timeout", "cannot bind imported artifacts")):
			with self.subTest(Mode=Mode):
				self.Runtime.ResponseMode = Mode
				self.assert_incomplete(self.inventory, Pattern)
				self.Runtime.ResponseMode = None

	def test_name_str_num_and_quoted_dot_components_keep_exact_constructors(self):
		Unusual = ["num", string_name("literal.part", "OUTPUT_FILE NAME_ARRAY"), 7]
		Nested = string_name("literal", "part", "OUTPUT_FILE NAME_ARRAY", "7")
		for Name, Spelling in ((Unusual, "literal-quoted-num"), (Nested, "ordinary-nested-str")):
			self.Runtime.add_module(Name, Spelling, [])
		self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]["imports"] = [Unusual, Nested]
		self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]["import_kinds"] = [
			{"name": Unusual, "import_all": True, "is_exported": False, "is_meta": True},
			{"name": Nested, "import_all": False, "is_exported": True, "is_meta": False}]
		self.inventory()
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 0)
		self.assertNotEqual(import_name_key(Unusual), import_name_key(Nested))
		Code = "\n".join(self.Runtime.Codes)
		self.assertIn("(Name.num", Code)
		self.assertIn('"literal.part"', Code)
		self.assertIn('"OUTPUT_FILE NAME_ARRAY"', Code)
		Root = next(Value["metadata"] for Value in self.Session.DevelopmentMetadataCache.values() if Value["metadata"]["name"] == string_name("GenericRoot"))
		self.assertEqual(Root["import_kinds"][0]["import_all"], True)
		self.assertEqual(Root["import_kinds"][0]["is_exported"], False)
		self.assertEqual(Root["import_kinds"][0]["is_meta"], True)

	def test_bad_name_constructor_and_boolean_numeric_component_are_rejected(self):
		for Name in (("not-a-list",), ["num", ["anonymous"], -1], ["num", ["anonymous"], True], ["other", ["anonymous"], "part"]):
			with self.subTest(Name=Name), self.assertRaises(ProtocolFailure):
				import_name_expression(Name)

	def test_cycles_are_rejected_and_partial_cache_is_not_committed(self):
		Row = self.Runtime.Rows[import_name_key(string_name("GenericLeaf"))]
		Row["imports"] = [string_name("GenericRoot")]
		Row["import_kinds"] = [{"name": string_name("GenericRoot"), "import_all": False, "is_exported": True, "is_meta": False}]
		self.assert_incomplete(self.inventory, "cyclic compiled import metadata")

	def test_graph_missing_duplicate_extra_and_kind_mismatch_are_rejected(self):
		self.inventory()
		Modules = [copy.deepcopy(Value["metadata"]) for Value in self.Session.DevelopmentMetadataCache.values()]
		Roots = self.Runtime.HeaderNames + self.Runtime.ProducerHeaderNames
		validate_metadata_graph(Modules, Roots)
		for Mode in ("missing", "duplicate", "extra", "kind"):
			Rows = copy.deepcopy(Modules)
			if(Mode == "missing"):
				Rows = [Row for Row in Rows if Row["name"] != string_name("GenericLeaf")]
			elif(Mode == "duplicate"):
				Rows.append(copy.deepcopy(Rows[0]))
			elif(Mode == "extra"):
				self.Runtime.add_module(string_name("Unreachable"), "Unreachable", [])
				Rows.append(self.Runtime.metadata(string_name("Unreachable")))
			else:
				Root = next(Row for Row in Rows if Row["name"] == string_name("GenericRoot"))
				Root["import_kinds"][0]["name"] = string_name("Wrong")
			with self.subTest(Mode=Mode), self.assertRaises(ProtocolFailure):
				validate_metadata_graph(Rows, Roots)

	def test_cache_metadata_tamper_is_not_trusted(self):
		self.inventory()
		Entry = next(iter(self.Session.DevelopmentMetadataCache.values()))
		Entry["metadata"]["imports"] = [string_name("Invented")]
		self.assert_incomplete(self.inventory, "invalid development compiled metadata cache entry")

	def test_source_shadow_addition_during_resolution_is_incomplete(self):
		self.inventory()
		def change(Phase, File, Rows):
			if(Phase == "resolution"):
				(self.Runtime.Root / "NewShadow.lean").write_text("-- pure synthetic source addition\n", encoding="utf-8")
		self.Runtime.Hook = change
		self.assert_incomplete(self.inventory, "source, environment, paths or loaded tools changed")

	def test_artifact_change_during_read_and_final_path_change_are_incomplete(self):
		def change(Phase, File, Rows):
			if(Phase == "metadata"):
				Path(Rows[0]["olean"]).write_bytes(b"changed while observing metadata")
		self.Runtime.Hook = change
		self.assert_incomplete(self.inventory, "bytes changed during metadata observation")
		self.Runtime.Hook = None
		self.inventory()
		def final_change(Phase, File, Rows):
			if(Phase == "resolution" and "resolution-after" in str(File)):
				Rows[0]["olean"] += ".shadow"
		self.Runtime.Hook = final_change
		self.assert_incomplete(self.inventory, "artifact identity mismatch")

	def test_loaded_producer_hash_cannot_be_replaced_by_current_disk_hash(self):
		Changed = dict(self.Tools, **{"lean_feedback.py": "0" * 64})
		with self.assertRaisesRegex(ProtocolFailure, "actually loaded Python code"):
			self.Session.enable_development_metadata_cache(Changed)
		self.Session.enable_development_metadata_cache(self.Tools, lean_develop.LOADED_DEVELOP_CODE_HASHES)
		(self.ToolsDirectory / "lean_runtime.py").write_bytes(b"new disk bytes; old Python remains loaded")
		self.assert_incomplete(self.inventory, "start a new Python process")
		self.Session.query({"action": "restart"})
		self.assert_incomplete(self.inventory, "start a new Python process")

	def test_schema_script_change_and_environment_failure_are_incomplete(self):
		self.inventory()
		(self.ToolsDirectory / "run_manifest.schema.json").write_bytes(b"changed guard schema")
		self.assert_incomplete(self.inventory, "new Python process")
		shutil.copyfile(Path(__file__).resolve().parents[1] / "run_manifest.schema.json", self.ToolsDirectory / "run_manifest.schema.json")
		with patch.object(self.Runtime, "environment", return_value={"sha256": "unavailable", "lean_status": "unavailable"}):
			self.assert_incomplete(self.inventory, "freshly identified")
		with patch.object(self.Runtime, "environment", return_value={"sha256": "known-version-only", "lean_status": "passed", "prefix": str(self.Runtime.Library), "binary_hashes": {}}):
			self.assert_incomplete(self.inventory, "freshly identified")

	def test_empty_header_result_is_incomplete_and_restart_discards_cache(self):
		self.inventory()
		self.assertTrue(self.Session.DevelopmentMetadataCache)
		self.assertEqual(self.Session.query({"action": "restart"})["cache"], "discarded")
		self.assertEqual(self.Session.DevelopmentMetadataCache, {})
		self.Runtime.HeaderNames = []
		self.assert_incomplete(self.inventory, "returned no providers")

	def test_batches_stay_bounded_for_more_than_128_metadata_providers(self):
		Names = [string_name("GenericChild" + str(Index)) for Index in range(135)]
		for Index, Name in enumerate(Names):
			self.Runtime.add_module(Name, "GenericChild" + str(Index), [])
		Row = self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]
		Row["imports"] = Names
		Row["import_kinds"] = [{"name": Name, "import_all": False, "is_exported": True, "is_meta": False} for Name in Names]
		self.inventory()
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["metadata_reads"], 0)
		self.assertEqual(self.Session.MetadataCacheLastSummary["module_count"], 138)
		self.assertTrue(all(len(Names) <= (512 if Phase == "resolution" else 128) for Phase, Names in self.Runtime.Phases if Phase != "header"))

	def test_whole_action_timeout_does_not_commit_cache_or_publish_complete(self):
		Clock = types.SimpleNamespace(value=0.0)
		def late(Phase, File, Rows):
			if(Phase == "metadata"):
				Clock.value = 100.0
		self.Runtime.Hook = late
		with patch.object(lean_feedback, "time", types.SimpleNamespace(monotonic=lambda: Clock.value)):
			self.assert_incomplete(self.inventory, "action timeout")

	def test_late_development_serialization_and_publication_do_not_commit_cache(self):
		for Stage in ("serialization", "publication"):
			with self.subTest(Stage=Stage):
				Clock = types.SimpleNamespace(value=0.0)
				OriginalWrite, OriginalReplace = lean_feedback.write_json, lean_feedback.os.replace
				def delayed_write(File, Value):
					OriginalWrite(File, Value)
					if(Stage == "serialization" and Path(File).name == "development-producer-binding.pending.json"):
						Clock.value = 100.0
				def delayed_replace(Source, Target):
					OriginalReplace(Source, Target)
					if(Stage == "publication" and Path(Target).name == "development-producer-binding.json"):
						Clock.value = 100.0
				with patch.object(lean_feedback, "time", types.SimpleNamespace(monotonic=lambda: Clock.value)), patch.object(lean_feedback, "write_json", delayed_write), patch.object(lean_feedback.os, "replace", delayed_replace):
					self.assert_incomplete(self.inventory, "action timeout")

	def test_artifact_key_collision_is_rejected_instead_of_dropping_a_provider(self):
		self.Runtime.add_module(string_name("GenericRoot", "server"), "GenericRoot.server", [])
		Root = self.Runtime.Rows[import_name_key(string_name("GenericRoot"))]
		Name = string_name("GenericRoot", "server")
		Root["imports"].append(Name)
		Root["import_kinds"].append({"name": Name, "import_all": False, "is_exported": True, "is_meta": False})
		self.assert_incomplete(self.inventory, "ambiguous compiled import artifact inventory key")

	def test_real_warm_python_module_identity_rejects_disk_relabelling(self):
		# The child is Python only. It imports runtime, changes disk bytes, then
		# imports feedback and tries to label the old loaded runtime as new code.
		Source = self.Directory / "warm-python-source"
		Source.mkdir()
		for Name in ("lean_feedback.py", "lean_runtime.py"):
			shutil.copyfile(Path(__file__).resolve().parents[1] / Name, Source / Name)
		Script = self.Directory / "warm_python_control.py"
		Script.write_text('''import json
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
import lean_runtime
Loaded = lean_runtime.LOADED_RUNTIME_SHA256
File = Path(lean_runtime.__file__)
File.write_bytes(File.read_bytes() + b"\\n# Changed after actual Python import.\\n")
Current = {Name: lean_runtime.sha256_file(Path(sys.argv[1]) / Name) for Name in ("lean_feedback.py", "lean_runtime.py")}
try:
    import lean_feedback
    Session = object.__new__(lean_feedback.FeedbackSession)
    Session.enable_development_metadata_cache(Current)
except (ValueError, RuntimeError, ImportError) as Error:
    print(json.dumps({"rejected": True, "reason": str(Error), "loaded_runtime_sha256": Loaded, "disk_runtime_sha256": Current["lean_runtime.py"], "compiler_invocations": 0}))
else:
    raise AssertionError("old loaded runtime was relabelled with new disk bytes")
''', encoding="utf-8")
		Result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Script), str(Source)], capture_output=True, text=True, timeout=30)
		self.assertEqual(Result.returncode, 0, Result.stderr)
		Record = json.loads(Result.stdout)
		self.assertTrue(Record["rejected"])
		self.assertEqual(Record["compiler_invocations"], 0)
		self.assertNotEqual(Record["loaded_runtime_sha256"], Record["disk_runtime_sha256"])

	def develop_fixture(self):
		Source = self.Runtime.Root / "GenericRoot.lean"
		Source.write_text("-- initial generic project source\n", encoding="utf-8")
		Candidate = self.Directory / "candidate.lean"
		Candidate.write_text("import GenericRoot\ntheorem sample : True := True.intro\n", encoding="utf-8")
		# The development pipeline now consumes the forest adapter and its
		# complete epoch. Supply real bytes for this synthetic runtime identity;
		# no fixture executable is launched and the production guards stay active.
		Prefix = self.Directory / "synthetic-forest-runtime"
		Command = Prefix / "bin" / ("lean.exe" if os.name == "nt" else "lean")
		Command.parent.mkdir(parents=True)
		Command.write_bytes(b"synthetic command bytes; never executable or launched")
		self.Runtime.Command = [str(Command)]
		OriginalEnvironment = self.Runtime.environment
		def environment(CheckDeadline=None):
			return {**OriginalEnvironment(CheckDeadline), "prefix": str(Prefix),
				"binary_hashes": lean_runtime.named_hashes(Prefix, lean_runtime.RUNTIME_BINARY_NAMES),
				"configuration_hashes": lean_runtime.named_hashes(self.Runtime.Root, lean_runtime.CONFIGURATION_NAMES)}
		self.Runtime.environment = environment
		self.Runtime.command_env = lambda ExtraPaths=(): {"LEAN_PATH": os.pathsep.join(str(Path(Value).resolve()) for Value in [*ExtraPaths, *self.Runtime.SearchPaths])}
		Session = lean_develop.DevelopSession(self.Runtime, 60, "cli")
		self.addCleanup(Session.close)
		CompilationCalls = []
		def discover(File, Directory, Timeout):
			return {"status": "passed", "exit_code": 0, "stdout": json.dumps([{"module": "GenericRoot", "components": ["GenericRoot"]}]), "simulation_scope": "pure Python discovery fixture"}
		def compile_forest(Runtime, Files, Directory, Timeout, EpochGuard, InputGuard, FinalInputGuard):
			CompilationCalls.append([str(File) for File in Files])
			Library = Directory / "lib"
			Library.mkdir(parents=True, exist_ok=False)
			Epoch = EpochGuard()
			Olean = Library / "GenericRoot.olean"
			for Part in [Olean, Path(str(Olean) + ".server"), Path(str(Olean) + ".private"), Olean.with_suffix(".ir")]:
				Part.write_bytes((Part.name + "; newly produced synthetic object fixture").encode())
			Runtime.Rows[import_name_key(string_name("GenericRoot"))]["olean"] = str(Olean)
			Inputs = InputGuard(Files[0], Library)
			self.assertTrue(Inputs["complete_transitive_inventory"])
			self.assertEqual(Epoch, EpochGuard())
			Bindings = {str(Path(Row["path"]).resolve()): Row["sha256"] for Row in Inputs["artifacts"].values()}
			return Library, [{"status": "passed", "exit_code": 0, "kind": "development_forest_seal", "compilation_epoch": Epoch, "artifact_bindings": Bindings,
				"simulation_scope": "pure Python forest adapter with byte-bound epoch and synthetic metadata/objects; no Lean execution"}]
		self.Runtime.source_dependencies = discover
		return Session, Source, Candidate, CompilationCalls, compile_forest

	def test_stale_python_bytecode_is_not_relabelled_as_current_source(self):
		Source = self.Directory / "stale-python-bytecode"
		Source.mkdir()
		for Name in ("lean_feedback.py", "lean_runtime.py"):
			shutil.copyfile(Path(__file__).resolve().parents[1] / Name, Source / Name)
		Script = self.Directory / "stale_python_bytecode_control.py"
		Script.write_text('''import json
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
sys.dont_write_bytecode = False
import lean_runtime
assert list((Path(sys.argv[1]) / "__pycache__").glob("lean_runtime.*.pyc"))
File = Path(lean_runtime.__file__)
Stat = File.stat()
Original = File.read_bytes()
Changed = Original.replace(b"Shared local execution", b"Shared local executioN", 1)
assert Changed != Original and len(Changed) == len(Original)
File.write_bytes(Changed)
os.utime(File, ns=(Stat.st_atime_ns, Stat.st_mtime_ns))
del sys.modules["lean_runtime"]
try:
    import lean_runtime
    import lean_feedback
    Current = {Name: lean_runtime.sha256_file(Path(sys.argv[1]) / Name) for Name in ("lean_feedback.py", "lean_runtime.py")}
    Session = object.__new__(lean_feedback.FeedbackSession)
    Session.enable_development_metadata_cache(Current)
except (ValueError, RuntimeError, ImportError) as Error:
    print(json.dumps({"rejected": True, "reason": str(Error), "compiler_invocations": 0, "scope": "actual Python import cache control; no Lean process"}))
else:
    raise AssertionError("older Python bytecode was relabelled as current disk source")
''', encoding="utf-8")
		Result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Script), str(Source)], capture_output=True, text=True, timeout=30)
		self.assertEqual(Result.returncode, 0, Result.stderr)
		self.assertTrue(json.loads(Result.stdout)["rejected"])

	def test_actual_python_import_shadow_is_rejected_and_selected_source_is_accepted(self):
		Selected, Shadow = self.Directory / "selected-python-source", self.Directory / "shadow-python-source"
		Selected.mkdir()
		Shadow.mkdir()
		for Directory in (Selected, Shadow):
			for Name in ("lean_feedback.py", "lean_runtime.py"):
				shutil.copyfile(Path(__file__).resolve().parents[1] / Name, Directory / Name)
		Script = self.Directory / "python_import_shadow_control.py"
		Script.write_text('''import json
from pathlib import Path
import sys
Selected, Shadow, Mode = sys.argv[1:]
sys.path.insert(0, Shadow if Mode == "shadow" else Selected)
import lean_runtime
sys.path.insert(0, Selected)
Current = {Name: lean_runtime.sha256_file(Path(Selected) / Name) for Name in ("lean_feedback.py", "lean_runtime.py")}
try:
    import lean_feedback
    Session = object.__new__(lean_feedback.FeedbackSession)
    Session.enable_development_metadata_cache(Current, SourceDirectory=Selected)
except (ValueError, RuntimeError, ImportError) as Error:
    assert Mode == "shadow", str(Error)
    print(json.dumps({"shadow_rejected": True, "reason": str(Error), "compiler_invocations": 0}))
else:
    assert Mode == "selected", "Python runtime import shadow was not rejected"
    print(json.dumps({"selected_accepted": True, "compiler_invocations": 0}))
''', encoding="utf-8")
		for Mode in ("shadow", "selected"):
			Result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Script), str(Selected), str(Shadow), Mode], capture_output=True, text=True, timeout=30)
			self.assertEqual(Result.returncode, 0, Result.stderr)
			self.assertEqual(json.loads(Result.stdout)["compiler_invocations"], 0)

	def test_existing_runtime_run_wrapping_does_not_change_module_source_identity(self):
		Original = lean_runtime.run
		def wrapped_run(*Arguments, **Keywords):
			raise AssertionError("pure fixture must not launch Lean through wrapped run")
		with patch.object(lean_runtime, "run", wrapped_run):
			self.inventory()
			self.Session.require_metadata_tools()
			self.assertIs(lean_runtime.run, wrapped_run)
		self.assertIs(lean_runtime.run, Original)

	def test_source_epoch_change_still_calls_the_existing_fresh_local_compiler_adapter(self):
		Session, Source, Candidate, CompilationCalls, Compile = self.develop_fixture()
		with patch.object(lean_develop, "compile_local_forest", Compile):
			for Index in range(2):
				Directory = self.Runtime.LogDir / ("preparation-" + str(Index))
				Directory.mkdir()
				Session.prepare_imports(Candidate, Directory)
			self.assertEqual(len(CompilationCalls), 1)
			Source.write_text("-- changed source head or proof body\n", encoding="utf-8")
			Directory = self.Runtime.LogDir / "preparation-changed-source"
			Directory.mkdir()
			Session.prepare_imports(Candidate, Directory)
			self.assertEqual(len(CompilationCalls), 2)

	def test_trial_and_save_bind_ir_and_preserve_candidate_and_destination_guards(self):
		Session, Source, Candidate, CompilationCalls, Compile = self.develop_fixture()
		with patch.object(lean_develop, "compile_local_forest", Compile), patch.object(Session.Feedback, "query", return_value={"status": "passed", "diagnostics": [], "exact_root_passed": False, "simulation_scope": "pure Python candidate feedback fixture"}):
			Result = Session.trial("Result.lean", Candidate)
			Receipt = json.loads(Path(Result["receipt"]).read_text(encoding="utf-8"))
			self.assertFalse(Receipt["exact_root_passed"])
			self.assertIn("GenericLeaf.ir", Receipt["import_artifacts"])
			self.assertIn("metadata-producer:Lean.ir", Receipt["import_artifacts"])
			self.assertEqual(Receipt["development_import_metadata"]["metadata_reads"], 0)
			Ir = Path(self.Runtime.Rows[import_name_key(string_name("GenericLeaf"))]["olean"]).with_suffix(".ir")
			Ir.write_bytes(Ir.read_bytes() + b" changed after trial")
			with self.assertRaisesRegex(ValueError, "import resolution or artifacts changed"):
				Session.save(Result["receipt"])
			self.assertFalse((self.Runtime.Root / "Result.lean").exists())
			Fresh = Session.trial("Result.lean", Candidate)
			FrozenCandidate = Path(json.loads(Path(Fresh["receipt"]).read_text(encoding="utf-8"))["candidate"])
			FrozenCandidate.write_text("-- changed frozen candidate\n", encoding="utf-8")
			with self.assertRaisesRegex(ValueError, "candidate or development tools changed"):
				Session.save(Fresh["receipt"])
			New = Session.trial("Result.lean", Candidate)
			(self.Runtime.Root / "Result.lean").write_text("-- concurrent destination\n", encoding="utf-8")
			with self.assertRaisesRegex(ValueError, "destination changed"):
				Session.save(New["receipt"])

	def test_synthetic_development_forest_epoch_rejects_current_byte_changes(self):
		Session, Source, Candidate, CompilationCalls, Compile = self.develop_fixture()
		with patch.object(lean_develop, "compile_local_forest", Compile):
			Directory = self.Runtime.LogDir / "epoch-negative-control"
			Directory.mkdir()
			Commands = Session.prepare_imports(Candidate, Directory)
			Inventory = Session.import_identity(Candidate.read_text(encoding="utf-8"))
			Session.require_forest_inventory(Commands, Inventory)
			Command = Path(self.Runtime.Command[0])
			Config = self.Runtime.Root / "lean-toolchain"
			Changes = [(Command, Command.read_bytes() + b"changed command"), (Source, Source.read_bytes() + b"changed source"), (Config, b"changed configuration")]
			for File, Changed in Changes:
				with self.subTest(File=File.name):
					Before = File.read_bytes() if File.is_file() else None
					File.write_bytes(Changed)
					try:
						with self.assertRaisesRegex(ProtocolFailure, "compilation epoch|command executable"):
							Session.require_forest_inventory(Commands, Inventory)
					finally:
						if(Before is None):
							File.unlink()
						else:
							File.write_bytes(Before)
					Session.require_forest_inventory(Commands, Inventory)
			self.assertEqual(len(CompilationCalls), 1)

	def test_expected_type_bytes_keep_final_root_contract_identity_independent_of_metadata_cache(self):
		ListPath = self.Runtime.Root / "targets.json"
		Target = {"id": "generic-result", "file": "Result.lean", "declaration": "sample", "expected_type": "True"}
		ListPath.write_text(json.dumps({"targets": [Target]}), encoding="utf-8")
		_, Before = lean_develop.load_targets(self.Runtime.Root, ListPath)
		self.inventory()
		Target["expected_type"] = "False"
		ListPath.write_text(json.dumps({"targets": [Target]}), encoding="utf-8")
		_, After = lean_develop.load_targets(self.Runtime.Root, ListPath)
		self.assertNotEqual(Before, After)
		self.assertFalse(self.Session.MetadataCacheLastSummary["exact_root_passed"])

	def test_source_header_is_parsed_by_lean_not_a_caller_supplied_import_list(self):
		Text = 'module\npublic meta import all «literal.part»\nprivate import GenericRoot\n-- NAME_ARRAY OUTPUT_FILE\ntheorem sample : True := True.intro\n'
		Header = self.Session.import_header(Text)
		self.assertEqual(Header, Text)
		self.Session.inventory(Header)
		Code = next(Code for Code in self.Runtime.Codes if "Parser.parseHeader" in Code and json.dumps(Text, ensure_ascii=False) in Code)
		self.assertIn("Elab.headerToImports", Code)
		self.assertIn(json.dumps(Text, ensure_ascii=False), Code)
		self.assertNotIn("readModuleDataParts", Code)

	def require_archive(self, Name):
		# Only the original supervised run tree ships these historical inputs.
		# A present but incomplete archive must still fail its normal checks.
		if(not (Path(__file__).resolve().parents[4] / Name).exists()):
			self.skipTest("external Source38 replay input unavailable: " + Name)

	def source_binding_control(self, Target, Mode, Optimization=0):
		AuthorRoot = Path(__file__).resolve().parents[4]
		SourceRoot = AuthorRoot / "predecessor-v13" if Mode == "baseline-v13" else AuthorRoot
		Fixture = Path(tempfile.mkdtemp(prefix="standalone-source-" + Target + "-" + Mode + "-", dir=self.Directory))
		shutil.copytree(SourceRoot / "skills", Fixture / "plugins", ignore=shutil.ignore_patterns("__pycache__"))
		# The parent requires the controller itself to remain outside FreezeRoot.
		Script = Fixture.parent / (Fixture.name + "-control.py")
		Script.write_text('''import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import sys
import types

Root, Target, Mode, ParentReference = Path(sys.argv[1]), sys.argv[2], sys.argv[3], Path(sys.argv[4])
Scripts = Root / "plugins/lean-verify/scripts"
File = Root / "plugins/math-research-workflow/scripts/research_state.py" if Target == "workflow" else Scripts / (Target + ".py")
Files = {PathValue: hashlib.sha256(PathValue.read_bytes()).hexdigest() for PathValue in (Root / "plugins").rglob("*") if PathValue.is_file()}
Original = File.read_bytes()
Stat = File.stat()
Replacements = {
    "verify_lean_project": (b'"Quot.sound"', b'"sorryAx"   '),
    "lean_evidence": (b'"verify_lean_project.py"', b'"verifY_lean_project.py"'),
    "lake_build_guard": (b'DEFAULT_MAX_ATTEMPTS = 0', b'DEFAULT_MAX_ATTEMPTS = 9'),
    "lean_routes": (b'Calculate AND/OR route readiness', b'Calculate AND/OR route readinesS'),
    "workflow": (b'No command submits', b'NO command submits'),
    "lean_runtime": (b'"lean-toolchain"', b'"lean-toolchAin"'),
    "lean_feedback": (b'IMPORT_METADATA_BATCH_SIZE = 128', b'IMPORT_METADATA_BATCH_SIZE = 129'),
    "lean_develop": (b'Options.setBool `pp.all true', b'Options.setBool `pp.all truE'),
}
Before, After = Replacements[Target]
Changed = Original.replace(Before, After, 1)
assert Changed != Original and len(Changed) == len(Original)
File.write_bytes(Changed)
os.utime(File, ns=(Stat.st_atime_ns, Stat.st_mtime_ns))
py_compile.compile(str(File), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
File.write_bytes(Original)
os.utime(File, ns=(Stat.st_atime_ns, Stat.st_mtime_ns))
Pyc = Path(importlib.util.cache_from_source(str(File)))
assert Pyc.is_file() and File.stat().st_size == len(Changed)
assert all(hashlib.sha256(PathValue.read_bytes()).hexdigest() == Digest for PathValue, Digest in Files.items())
ParentLedger = None
if Mode == "parent-delegate":
    Members = [{"path": PathValue.relative_to(Root / "plugins").as_posix(), "sha256": Digest, "bytes": PathValue.stat().st_size} for PathValue, Digest in Files.items()]
    ManifestFile = Root / "SOURCE-MANIFEST.json"
    ManifestFile.write_text(json.dumps({"files": Members}), encoding="utf-8")
    Worker = types.ModuleType("parent_source_loader_reference")
    Worker.__file__ = str(ParentReference)
    exec(compile(ParentReference.read_bytes(), str(ParentReference), "exec", dont_inherit=True, optimize=sys.flags.optimize), vars(Worker))
    Worker.FreezeRoot = Root
    Worker.FreezeManifestSha256 = hashlib.sha256(ManifestFile.read_bytes()).hexdigest()
    _, ParentLedger = Worker.install_frozen_source_loader()
ActualFrames = []
def observe(Frame, Event, Argument):
    if Event == "call" and Frame.f_code.co_name == "<module>" and Frame.f_globals.get("__file__") and Path(Frame.f_globals["__file__"]).resolve() == File.resolve():
        ActualFrames.append(Frame.f_code)
sys.setprofile(observe)
sys.path.insert(0, str(Scripts))
try:
    import lean_develop
    Module = lean_develop.workflow_module() if Target == "workflow" else importlib.import_module(Target)
    Session = object.__new__(lean_develop.DevelopSession)
    Session.LoadedToolHashes = dict(lean_develop.LOADED_TOOL_HASHES)
    Session.require_current_tools()
    Feedback = object.__new__(lean_develop.FeedbackSession)
    Feedback.enable_development_metadata_cache(lean_develop.LOADED_TOOL_HASHES, lean_develop.LOADED_DEVELOP_CODE_HASHES)
except (ValueError, RuntimeError, ImportError) as Error:
    Result = {"mode": Mode, "target": Target, "rejected": True, "reason": str(Error), "actual_target_frame_count": len(ActualFrames)}
else:
    import lean_runtime
    assert ActualFrames, "actual executing target module frame was not observed"
    CurrentCode = compile(Original, str(File), "exec", dont_inherit=True, optimize=sys.flags.optimize)
    CurrentHash = lean_runtime.hash_json(lean_runtime.python_code_identity(CurrentCode))
    ActualHash = lean_runtime.hash_json(lean_runtime.python_code_identity(ActualFrames[-1]))
    Result = {"mode": Mode, "target": Target, "rejected": False, "actual_target_frame_count": len(ActualFrames), "actual_frame_sha256": ActualHash,
              "current_code_sha256": CurrentHash, "actual_frame_matches_current_source": ActualHash == CurrentHash,
              "guards_passed": True, "allowed_axioms": sorted(Module.ALLOWED_AXIOMS) if Target == "verify_lean_project" else None}
    if Mode == "parent-delegate":
        Result["parent_ledger_target_records"] = [Row for Row in ParentLedger if Path(Row["path"]).resolve() == File.resolve()]
        Result["parent_ledger_constructor_count"] = sum(any(Row["module"] == Name for Row in ParentLedger) for Name in Worker.ConstructorModules)
        Result["generic_actual_frame_bindings"] = lean_runtime.require_bound_python_sources()["actual_frame_sha256"]
finally:
    sys.setprofile(None)
Result["all_original_source_bytes_current"] = all(hashlib.sha256(PathValue.read_bytes()).hexdigest() == Digest for PathValue, Digest in Files.items())
Result["compiler_invocations"] = 0
Result["python_optimization"] = sys.flags.optimize
Result["scope"] = "actual Python loading/frame control, no Lean/kernel acceptance"
print(json.dumps(Result))
''', encoding="utf-8")
		OptimizationFlags = ["-" + "O" * Optimization] if Optimization else []
		Result = subprocess.run([sys.executable, "-B", *OptimizationFlags, "-X", "utf8", str(Script), str(Fixture), Target, Mode, str(AuthorRoot / "provenance/worker354.source-reference.py")], capture_output=True, text=True, timeout=40)
		self.assertEqual(Result.returncode, 0, Result.stderr)
		Record = json.loads(Result.stdout)
		self.assertEqual(Record["compiler_invocations"], 0)
		self.assertTrue(Record["all_original_source_bytes_current"])
		Evidence = portable_evidence_directory()
		Evidence.mkdir(exist_ok=True)
		(Evidence / ("standalone-source-" + Target + "-" + Mode + "-opt" + str(Optimization) + ".json")).write_text(json.dumps(Record, indent="\t") + "\n", encoding="utf-8")
		return Record

	def test_normal_stale_pyc_strict_dependencies_and_dynamic_workflow_reject(self):
		for Target in ("verify_lean_project", "lean_evidence", "lake_build_guard", "lean_routes", "workflow"):
			with self.subTest(Target=Target):
				Current = self.source_binding_control(Target, "generic")
				self.assertTrue(Current["rejected"], Current)
			with self.subTest(Target=Target, Replay="predecessor-v13"):
				self.require_archive("predecessor-v13")
				Baseline = self.source_binding_control(Target, "baseline-v13")
				self.assertFalse(Baseline["rejected"])
				self.assertTrue(Baseline["guards_passed"])
				self.assertFalse(Baseline["actual_frame_matches_current_source"])
				if(Target == "verify_lean_project"):
					self.assertIn("sorryAx", Baseline["allowed_axioms"])


	def test_parent_source_loader_delegation_preserves_real_ledger_and_actual_frames(self):
		self.require_archive("provenance/worker354.source-reference.py")
		for Target in ("verify_lean_project", "lean_evidence", "lake_build_guard", "lean_routes", "workflow"):
			with self.subTest(Target=Target):
				Record = self.source_binding_control(Target, "parent-delegate")
				self.assertFalse(Record["rejected"], Record)
				self.assertTrue(Record["actual_frame_matches_current_source"])
				self.assertTrue(Record["parent_ledger_target_records"])
				self.assertEqual(Record["parent_ledger_constructor_count"], 5)
				if(Target == "verify_lean_project"):
					self.assertNotIn("sorryAx", Record["allowed_axioms"])

	def test_primary_module_actual_frames_reject_timestamp_valid_old_pyc(self):
		for Target in ("lean_runtime", "lean_feedback", "lean_develop"):
			with self.subTest(Target=Target):
				Record = self.source_binding_control(Target, "generic")
				self.assertTrue(Record["rejected"], Record)
				self.assertGreater(Record["actual_target_frame_count"], 0)

	def test_actual_code_identity_uses_the_running_python_optimization(self):
		for Optimization in (1, 2):
			with self.subTest(Optimization=Optimization):
				Rejected = self.source_binding_control("verify_lean_project", "generic", Optimization)
				self.assertTrue(Rejected["rejected"])
			with self.subTest(Optimization=Optimization, Replay="parent-delegate"):
				self.require_archive("provenance/worker354.source-reference.py")
				Accepted = self.source_binding_control("verify_lean_project", "parent-delegate", Optimization)
				self.assertFalse(Accepted["rejected"], Accepted)
				self.assertTrue(Accepted["actual_frame_matches_current_source"])
				self.assertEqual(Accepted["python_optimization"], Optimization)

	def test_generic_warm_shadow_late_source_static_policy_and_actual_exec_boundaries(self):
		AuthorRoot = Path(__file__).resolve().parents[4]
		for Mode in ("warm", "shadow", "late-source", "new-source", "static-policy", "feedback-policy", "foreign-exec", "profile-preserved", "dual-workflow"):
			with self.subTest(Mode=Mode):
				Fixture = Path(tempfile.mkdtemp(prefix="generic-boundary-" + Mode + "-", dir=self.Directory))
				shutil.copytree(AuthorRoot / "skills", Fixture / "plugins", ignore=shutil.ignore_patterns("__pycache__"))
				Script = Fixture.parent / (Fixture.name + "-control.py")
				Script.write_text('''import importlib.machinery
import importlib.util
import json
from pathlib import Path
import sys
import types

Root, Mode = Path(sys.argv[1]), sys.argv[2]
Scripts = Root / "plugins/lean-verify/scripts"
sys.path.insert(0, str(Scripts))
ProfileCalls = []
def prior_profile(Frame, Event, Argument):
    if Event == "call" and Frame.f_code.co_name == "<module>":
        ProfileCalls.append(Frame.f_globals.get("__file__"))
if Mode == "profile-preserved":
    sys.setprofile(prior_profile)
if Mode == "warm":
    File = Root / "plugins/math-research-workflow/scripts/research_state.py"
    Spec = importlib.util.spec_from_file_location("already_warm_workflow", File)
    Module = importlib.util.module_from_spec(Spec)
    sys.modules["already_warm_workflow"] = Module
    Spec.loader.exec_module(Module)
if Mode == "shadow":
    Shadow = Root.parent / (Root.name + "-shadow")
    Shadow.mkdir()
    (Shadow / "verify_lean_project.py").write_bytes((Scripts / "verify_lean_project.py").read_bytes())
    sys.path.insert(0, str(Shadow))
if Mode == "foreign-exec":
    OriginalExec = importlib.machinery.SourceFileLoader.exec_module
    def foreign_exec(Loader, Module):
        if Module.__name__ == "verify_lean_project":
            File = Path(Loader.get_filename(Module.__name__))
            Raw = File.read_bytes().replace(b'"Quot.sound"', b'"sorryAx"   ', 1)
            exec(compile(Raw, str(File), "exec", dont_inherit=True, optimize=sys.flags.optimize), vars(Module))
            return None
        return OriginalExec(Loader, Module)
    importlib.machinery.SourceFileLoader.exec_module = foreign_exec
try:
    import lean_develop
    import lean_runtime
    import verify_lean_project
    Session = object.__new__(lean_develop.DevelopSession)
    Session.LoadedToolHashes = dict(lean_develop.LOADED_TOOL_HASHES)
    Feedback = object.__new__(lean_develop.FeedbackSession)
    Feedback.enable_development_metadata_cache(lean_develop.LOADED_TOOL_HASHES, lean_develop.LOADED_DEVELOP_CODE_HASHES)
    if Mode == "late-source":
        File = Scripts / "verify_lean_project.py"
        File.write_bytes(File.read_bytes() + b"\\n# changed after real bound import\\n")
    if Mode == "new-source":
        (Scripts / "new_provider_shadow.py").write_text("BOUND_NEW_PROVIDER = True\\n", encoding="utf-8")
    if Mode == "static-policy":
        verify_lean_project.ALLOWED_AXIOMS = frozenset(("propext", "Classical.choice", "sorryAx"))
    if Mode == "feedback-policy":
        lean_develop.FeedbackSession.__init__.__globals__["IMPORT_METADATA_BATCH_SIZE"] = 129
    Session.require_current_tools()
    Feedback.require_metadata_tools()
    Workflow = lean_develop.workflow_module()
    if Mode == "dual-workflow":
        File = Root / "plugins/math-research-workflow/scripts/research_state.py"
        Spec = importlib.util.spec_from_file_location("bound_workflow_alias", File)
        Module = importlib.util.module_from_spec(Spec)
        sys.modules["bound_workflow_alias"] = Module
        Spec.loader.exec_module(Module)
        WorkflowAgain = lean_develop.workflow_module()
    lean_runtime.require_bound_python_sources()
except (ValueError, RuntimeError, ImportError) as Error:
    Result = {"mode": Mode, "rejected": True, "reason": str(Error)}
else:
    Result = {"mode": Mode, "rejected": False, "actual_frame_count": len(lean_runtime.require_bound_python_sources()["actual_frame_sha256"]),
              "profile_preserved": sys.getprofile() is prior_profile, "profile_module_calls": len(ProfileCalls)}
finally:
    sys.setprofile(None)
Result["compiler_invocations"] = 0
Result["scope"] = "actual Python module execution/source controls, no Lean"
print(json.dumps(Result))
''', encoding="utf-8")
				Result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Script), str(Fixture), Mode], capture_output=True, text=True, timeout=40)
				self.assertEqual(Result.returncode, 0, Result.stderr)
				Record = json.loads(Result.stdout)
				if(Mode in ("profile-preserved", "dual-workflow")):
					self.assertFalse(Record["rejected"], Record)
					if(Mode == "profile-preserved"):
						self.assertTrue(Record["profile_preserved"])
						self.assertGreater(Record["profile_module_calls"], 0)
				else:
					self.assertTrue(Record["rejected"], Record)
				Evidence = portable_evidence_directory()
				Evidence.mkdir(exist_ok=True)
				(Evidence / ("generic-boundary-" + Mode + ".json")).write_text(json.dumps(Record, indent="\t") + "\n", encoding="utf-8")

	def test_whole_frame_proof_hits_recheck_full_bytes_and_actual_module_paths(self):
		AuthorRoot = Path(__file__).resolve().parents[4]
		for Mode in ("repeat-positive", "same-size-mtime", "module-path-change"):
			with self.subTest(Mode=Mode):
				Fixture = Path(tempfile.mkdtemp(prefix="proof-cache-" + Mode + "-", dir=self.Directory))
				shutil.copytree(AuthorRoot / "skills", Fixture / "plugins", ignore=shutil.ignore_patterns("__pycache__"))
				Script = Fixture.parent / (Fixture.name + "-control.py")
				Script.write_text('''import builtins
import json
import os
from pathlib import Path
import sys

Root, Mode = Path(sys.argv[1]), sys.argv[2]
Scripts = Root / "plugins/lean-verify/scripts"
sys.path.insert(0, str(Scripts))
import lean_develop
import lean_runtime
import verify_lean_project
Session = object.__new__(lean_develop.DevelopSession)
Session.LoadedToolHashes = dict(lean_develop.LOADED_TOOL_HASHES)
Feedback = object.__new__(lean_develop.FeedbackSession)
Feedback.enable_development_metadata_cache(lean_develop.LOADED_TOOL_HASHES, lean_develop.LOADED_DEVELOP_CODE_HASHES)
Before = lean_runtime.require_bound_python_sources.proof_counters()
OriginalCompile, Compilations = builtins.compile, []
def record_compile(Source, Filename, *Arguments, **Keywords):
    if Path(Filename).resolve().is_relative_to(Root / "plugins"):
        Compilations.append(str(Filename))
    return OriginalCompile(Source, Filename, *Arguments, **Keywords)
builtins.compile = record_compile
for Index in range(10):
    Session.require_current_tools()
    Feedback.require_metadata_tools()
    lean_runtime.current_python_code_hash(lean_runtime.__file__)
After = lean_runtime.require_bound_python_sources.proof_counters()
assert Before["reference_compilations"] == After["reference_compilations"]
assert Before["whole_frame_proofs"] == After["whole_frame_proofs"]
assert After["proof_hits"] > Before["proof_hits"]
assert After["raw_rechecks"] > Before["raw_rechecks"]
assert not Compilations, Compilations
builtins.compile = OriginalCompile
if Mode == "same-size-mtime":
    File = Scripts / "verify_lean_project.py"
    Stat, Raw = File.stat(), File.read_bytes()
    Changed = Raw.replace(b'"Quot.sound"', b'"sorryAx"   ', 1)
    assert Changed != Raw and len(Changed) == len(Raw)
    File.write_bytes(Changed)
    os.utime(File, ns=(Stat.st_atime_ns, Stat.st_mtime_ns))
    assert File.stat().st_size == Stat.st_size and File.stat().st_mtime_ns == Stat.st_mtime_ns
if Mode == "module-path-change":
    Shadow = Root.parent / (Root.name + "-path-shadow.py")
    Shadow.write_bytes((Scripts / "verify_lean_project.py").read_bytes())
    verify_lean_project.__file__ = str(Shadow)
try:
    Session.require_current_tools()
    Feedback.require_metadata_tools()
except (ValueError, RuntimeError, ImportError) as Error:
    Rejected, Reason = True, str(Error)
else:
    Rejected, Reason = False, None
Result = {"mode": Mode, "rejected": Rejected, "reason": Reason, "before": Before, "after": After,
          "repeat_guard_compilations": Compilations, "compiler_invocations": 0,
          "scope": "actual Python code proof reuse counters; no Lean or timing benchmark"}
print(json.dumps(Result))
''', encoding="utf-8")
				Result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Script), str(Fixture), Mode], capture_output=True, text=True, timeout=40)
				self.assertEqual(Result.returncode, 0, Result.stderr)
				Record = json.loads(Result.stdout)
				self.assertEqual(Record["rejected"], Mode != "repeat-positive", Record)
				self.assertEqual(Record["repeat_guard_compilations"], [])
				Evidence = portable_evidence_directory()
				Evidence.mkdir(exist_ok=True)
				(Evidence / ("wholeframe-proof-" + Mode + ".json")).write_text(json.dumps(Record, indent="\t") + "\n", encoding="utf-8")

	def test_persistent_transport_actual_python_pipes_bound_rows_protocol_and_cleanup(self):
		Runtime = ProcessRuntime(self.Directory / "process-positive")
		Deadline = lean_feedback.time.monotonic() + 20
		def check_deadline():
			Remaining = Deadline - lean_feedback.time.monotonic()
			if(Remaining <= 0):
				raise ProtocolFailure("synthetic process action timeout")
			return Remaining
		Transport = lean_runtime.DevelopmentMetadataTransport(Runtime, self.Directory / "process-transport")
		self.addCleanup(Transport.abort)
		Names = [string_name("GenericRoot"), string_name("GenericLeaf")]
		Resolved, First = Transport.request("resolution", {"names": Names}, check_deadline)
		Rows, Second = Transport.request("metadata", {"names": Names}, check_deadline)
		self.assertEqual([Row["name"] for Row in Rows], Names)
		self.assertEqual([Row["olean"] for Row in Rows], [Row["olean"] for Row in Resolved])
		self.assertEqual((First["pid"], First["process_identity"]), (Second["pid"], Second["process_identity"]))
		self.assertEqual((Second["regions"], Second["regions_released"]), (8, 8))
		BoundedNames = list(Names)
		for Index in range(126):
			Name = string_name("BoundedProvider", str(Index))
			Runtime.add_module(Name, "BoundedProvider." + str(Index), [])
			BoundedNames.append(Name)
		BoundedRows, BoundedResult = Transport.request("metadata", {"names": BoundedNames}, check_deadline)
		self.assertEqual([Row["name"] for Row in BoundedRows], BoundedNames)
		self.assertEqual((BoundedResult["regions"], BoundedResult["regions_released"]), (512, 512))
		self.assertEqual(BoundedResult["pid"], First["pid"])
		Transport.finish(check_deadline)
		self.assertTrue(Transport.Closed)
		self.assertEqual(Transport.Record["status"], "passed")
		self.assertEqual(Transport.Process.poll(), 0)
		self.assertFalse(Transport.Reader.is_alive())
		for Mode in ("token", "id", "kind", "regions", "missing", "malformed", "eof", "stall", "close-failed"):
			with self.subTest(Mode=Mode):
				BadRuntime = ProcessRuntime(self.Directory / ("process-negative-" + Mode))
				BadRuntime.ResponseMode = Mode
				BadTransport = lean_runtime.DevelopmentMetadataTransport(BadRuntime, self.Directory / ("negative-transport-" + Mode))
				End = lean_feedback.time.monotonic() + (0.5 if Mode == "stall" else 10)
				def remaining():
					Left = End - lean_feedback.time.monotonic()
					if(Left <= 0):
						raise ProtocolFailure("synthetic process action timeout")
					return Left
				with self.assertRaises((ValueError, ProtocolFailure)):
					if(Mode == "close-failed"):
						BadTransport.request("metadata", {"names": Names}, remaining)
						BadTransport.finish(remaining)
					else:
						BadTransport.request("metadata", {"names": Names}, remaining)
				self.assertTrue(BadTransport.Closed)
				self.assertEqual(BadTransport.Record["status"], "failed")
				self.assertIsNotNone(BadTransport.Process.poll())
				self.assertFalse(BadTransport.Reader.is_alive())
		Unstarted = lean_runtime.DevelopmentMetadataTransport(Runtime, self.Directory / "unbounded-transport")
		with self.assertRaisesRegex(ValueError, "bounded Name"):
			Unstarted.request("metadata", {"names": Names * 65}, check_deadline)
		self.assertIsNone(Unstarted.Process)
		Unstarted.abort()

	def test_final_resolution_drains_before_fresh_context_and_preserves_rejections(self):
		for Mode in ("positive", "context-change", "shared-deadline", "producer-script-change"):
			with self.subTest(Mode=Mode):
				Runtime = ProcessRuntime(self.Directory / ("final-context-" + Mode))
				Session = FeedbackSession(Runtime, 60, "cli")
				Session.enable_development_metadata_cache(self.Tools, lean_develop.LOADED_DEVELOP_CODE_HASHES)
				self.addCleanup(Session.close)
				PriorEvidence = {}
				if(Mode != "positive"):
					Session.inventory(Session.import_header("import GenericRoot\n"))
					for Complete in Runtime.LogDir.glob("imports-*/imports.json"):
						PriorEvidence[Complete] = Complete.read_bytes()
						Summary = Complete.parent / "development-metadata-cache.json"
						PriorEvidence[Summary] = Summary.read_bytes()
				CacheBefore = copy.deepcopy(Session.DevelopmentMetadataCache)
				if(Mode != "positive"):
					self.assertTrue(CacheBefore)
				FinalProcesses, ContextChecks, Mutations = [], [], []
				OriginalResolve, OriginalContext = Session.resolve_metadata_names, Session.metadata_context

				def resolve(Names, Directory, CheckDeadline):
					Rows, Result = OriginalResolve(Names, Directory, CheckDeadline)
					if(Directory.name.startswith("resolution-after-")):
						FinalProcesses.append(Session.DevelopmentMetadataTransport.Process)
					return Rows, Result

				def current_context(CheckDeadline=None):
					if(FinalProcesses):
						Transport = Session.DevelopmentMetadataTransport
						self.assertTrue(Transport.Closed)
						self.assertTrue(Transport.Healthy)
						self.assertEqual(Transport.Record["status"], "passed")
						self.assertTrue(Transport.Record["wire_completed"])
						self.assertTrue(Transport.Record["reader_drained"])
						self.assertFalse(Transport.Reader.is_alive())
						self.assertTrue(all(Process.poll() == 0 for Process in FinalProcesses))
						ContextChecks.append(CheckDeadline)
						if(Mode == "context-change"):
							Runtime.EnvironmentVersion += 1
						elif(Mode == "shared-deadline"):
							Future = lean_feedback.time.monotonic() + 120
							with patch.object(lean_feedback.time, "monotonic", return_value=Future):
								return OriginalContext(CheckDeadline)
						elif(Mode == "producer-script-change" and not Mutations):
							Transport.Script.write_bytes(Transport.ScriptBytes + b"\n-- changed during final context\n")
							Mutations.append(True)
					return OriginalContext(CheckDeadline)

				with patch.object(Session, "resolve_metadata_names", resolve), patch.object(Session, "metadata_context", current_context):
					if(Mode == "positive"):
						Session.inventory(Session.import_header("import GenericRoot\n"))
					else:
						Pattern = {"context-change": "source, environment", "shared-deadline": "action timeout",
							"producer-script-change": "metadata session source or command environment changed"}[Mode]
						with self.assertRaisesRegex(ProtocolFailure, Pattern):
							Session.inventory(Session.import_header("import GenericRoot\n"))
				self.assertTrue(FinalProcesses)
				self.assertTrue(ContextChecks)
				self.assertTrue(all(callable(Check) for Check in ContextChecks))
				self.assertIsNone(Session.DevelopmentMetadataTransport)
				if(Mode == "positive"):
					self.assertEqual(len(Session.MetadataCacheLastSummary["metadata_transport"]["sessions"]), 3)
					self.assertTrue(all(Row["status"] == "passed" for Row in Session.MetadataCacheLastSummary["metadata_transport"]["sessions"]))
				else:
					self.assertEqual(set(Runtime.LogDir.glob("imports-*/imports.json")),
						{Path for Path in PriorEvidence if Path.name == "imports.json"})
					for EvidencePath, EvidenceBytes in PriorEvidence.items():
						self.assertEqual(EvidencePath.read_bytes(), EvidenceBytes)
					self.assertEqual(Session.DevelopmentMetadataCache, CacheBefore)
					self.assertIsNone(Session.MetadataCacheLastSummary)
				if(Mode == "producer-script-change"):
					self.assertEqual(Mutations, [True])

	def test_inventory_process_sessions_cold_restart_warm_hits_and_same_state_fresh(self):
		Runtime = ProcessRuntime(self.Directory / "inventory-process")
		Session = FeedbackSession(Runtime, 60, "cli")
		Session.enable_development_metadata_cache(self.Tools, lean_develop.LOADED_DEVELOP_CODE_HASHES)
		self.addCleanup(Session.close)
		def inventory():
			return Session.inventory(Session.import_header("import GenericRoot\n"))
		inventory()
		Summary = copy.deepcopy(Session.MetadataCacheLastSummary)
		self.assertEqual(len(Summary["metadata_transport"]["sessions"]), 3)
		self.assertTrue(all(Row["status"] == "passed" for Row in Summary["metadata_transport"]["sessions"]))
		self.assertEqual(len({Row["pid"] for Row in Summary["metadata_transport"]["sessions"]}), 3)
		inventory()
		self.assertEqual((Session.MetadataCacheLastSummary["cache_hits"], Session.MetadataCacheLastSummary["metadata_reads"]), (9, 0))
		self.assertEqual(len(Session.MetadataCacheLastSummary["metadata_transport"]["sessions"]), 2)
		CacheBefore = copy.deepcopy(Session.DevelopmentMetadataCache)
		Session.query({"action": "restart"})
		Changed, OriginalRequest = [], lean_runtime.DevelopmentMetadataTransport.request
		def mutate_after_rows(Transport, Kind, Payload, CheckDeadline, SourcePathExecutor=None):
			Rows, Result = OriginalRequest(Transport, Kind, Payload, CheckDeadline, SourcePathExecutor=SourcePathExecutor)
			if(Kind == "metadata" and any(Row["module"] == "GenericRoot" for Row in Rows) and not Changed):
				Private = Path(Runtime.Rows[import_name_key(string_name("Lean"))]["olean"] + ".private")
				Private.write_bytes(Private.read_bytes() + b" changed-feature")
				Changed.append(True)
			return Rows, Result
		with patch.object(lean_runtime.DevelopmentMetadataTransport, "request", mutate_after_rows):
			with self.assertRaisesRegex(ProtocolFailure, "artifact bytes changed"):
				inventory()
		self.assertTrue(Changed)
		self.assertEqual(Session.DevelopmentMetadataCache, {})
		self.assertIsNone(Session.DevelopmentMetadataTransport)
		RowsByLabel, Seals = {}, {}
		for Label in ("cold", "warm", "fresh"):
			if(Label == "fresh"):
				Session.query({"action": "restart"})
			inventory()
			Current = Session.MetadataCacheLastSummary
			RowsByLabel[Label] = json.loads(Path(Current["manifest"]).read_text(encoding="utf-8"))
			Seals[Label] = Session.DevelopmentProducerBinding["sha256"]
			self.assertEqual(Seals[Label], Current["producer_preconsumption_sha256"])
			self.assertTrue(next(Row for Row in RowsByLabel[Label] if Row["module"] == "GenericRoot")["import_kinds"][0]["is_meta"])
		self.assertEqual(RowsByLabel["cold"], RowsByLabel["warm"])
		self.assertEqual(RowsByLabel["warm"], RowsByLabel["fresh"])
		self.assertEqual(len(set(Seals.values())), 1)
		self.assertNotEqual(Session.DevelopmentMetadataCache, CacheBefore)

	def test_lite_producer_header_template_full_fixture_closure_and_backend_binding(self):
		Runtime = ProcessRuntime(self.Directory / "lite-producer-process")
		self.assertEqual(Runtime.ProducerHeaderNames[0], string_name("Init"))
		Runtime.ProducerHeaderNames = Runtime.ProducerHeaderNames[1:]
		Session = FeedbackSession(Runtime, 60, "cli")
		Session.enable_development_metadata_cache(self.Tools, lean_develop.LOADED_DEVELOP_CODE_HASHES)
		self.addCleanup(Session.close)
		Session.inventory("import GenericRoot\n")
		Summary = Session.MetadataCacheLastSummary
		Producer = Summary["producer"]["metadata_producer"]
		ExpectedHeader = "prelude\nimport Lean.Elab.Import\nimport Lean.Environment\nimport Lean.Data.Json.Parser\nimport Lean.Data.Json.Printer\nimport Lean.Data.Json.FromToJson\n"
		self.assertEqual(Producer["header"], ExpectedHeader)
		self.assertEqual(Producer["backend"], "development-persistent-metadata")
		self.assertEqual(Producer["header_sha256"], lean_runtime.hash_bytes(ExpectedHeader.encode()))
		self.assertEqual(Producer["template_sha256"], lean_runtime.hash_bytes(lean_runtime.DEVELOPMENT_METADATA_SESSION.encode()))
		self.assertEqual([Row["module"] for Row in Summary["producer_imports"]], ["Lean.Elab.Import", "Lean.Environment", "Lean.Data.Json.Parser", "Lean.Data.Json.Printer", "Lean.Data.Json.FromToJson"])
		self.assertEqual(Summary["metadata_producer_provider_count"], 7)
		self.assertEqual({Row["module"] for Row in Session.DevelopmentProducerBinding["payload"]["modules"]}, {"Init", "Lean", "Lean.Elab.Import", "Lean.Environment", "Lean.Data.Json.Parser", "Lean.Data.Json.Printer", "Lean.Data.Json.FromToJson"})
		self.assertEqual((Summary["producer_discovery"]["metadata_reads"], Summary["producer_validation"]["metadata_reads"]), (7, 7))
		self.assertEqual(Summary["metadata_reads"], 16)
		Requests = [json.loads(File.read_bytes()) for Row in Summary["metadata_transport"]["sessions"]
			for File in Path(Row["job_record"]).parent.glob("*.request.json")]
		self.assertIn(ExpectedHeader, [Request["header"] for Request in Requests if Request["kind"] == "header"])
		self.assertTrue(all(Request["header"] != "import Lean\n" for Request in Requests if Request["kind"] == "header"))
		self.inventory()
		self.assertEqual(self.Session.MetadataCacheLastSummary["producer"]["metadata_producer"]["backend"], "fresh-per-probe")
		self.assertEqual(self.Session.MetadataCacheLastSummary["producer"]["metadata_producer"]["header"], "import Lean\n")
		self.assertNotEqual(Session.DevelopmentProducerBinding["payload"]["context"]["metadata_producer"], self.Session.DevelopmentProducerBinding["payload"]["context"]["metadata_producer"])

	def test_actual_pipe_drain_and_initial_environment_deadlines_reject_late_success(self):
		AuthorRoot = Path(__file__).resolve().parents[4]
		Output = self.Directory / "actual-deadline"
		self.require_archive("reproduce_deadlines.py")
		Result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(AuthorRoot / "reproduce_deadlines.py"), "portable-control", str(Output)], capture_output=True, text=True, timeout=30)
		self.assertEqual(Result.returncode, 0, Result.stderr)
		Record = json.loads((Output / "ACTUAL-DEADLINE-CONTROLS.json").read_bytes())
		self.assertFalse(Record["close"]["finish_returned_success"])
		self.assertEqual(Record["close"]["session_job"]["status"], "failed")
		self.assertFalse(Record["close"]["reader_alive_after_return"])
		self.assertFalse(Record["environment"]["inventory_returned_success"])
		self.assertLessEqual(len(Record["environment"]["actual_probe_jobs"]), 1)
		self.assertEqual(Record["environment"]["complete_inventory_count"], 0)
		self.assertFalse(Record["environment"]["cache_committed"])
		self.assertFalse(Record["environment"]["runtime_environment_method_override"])
		shutil.copytree(Output, portable_evidence_directory() / "actual-deadline-full-raw")

	def test_environment_default_and_shared_probe_budget_interfaces(self):
		Project, Prefix = self.Directory / "environment-project", self.Directory / "environment-prefix"
		Project.mkdir()
		(Prefix / "bin").mkdir(parents=True)
		(Prefix / "bin/lean.exe").write_bytes(b"synthetic environment marker")
		Runtime = lean_runtime.LeanRuntime(Project, self.Directory / "environment-output", Lean="not-executed-lean", Lake="not-executed-lake", Direct=True)
		Calls = []
		def result(Command, Cwd, timeout=3600, **Keywords):
			Calls.append({"command": Command, "timeout": timeout})
			return {"status": "passed", "exit_code": 0, "stdout": str(Prefix) if Command[-1] == "--print-prefix" else "synthetic version"}
		with patch.object(lean_runtime, "run", result):
			Default = Runtime.environment()
			self.assertEqual([Call["timeout"] for Call in Calls], [30, 30, 30])
			Runtime.Environment, Calls = None, []
			Checks = []
			def budget():
				Checks.append(True)
				return 2.0
			Bounded = Runtime.environment(CheckDeadline=budget)
			self.assertEqual([Call["timeout"] for Call in Calls], [2.0, 2.0, 2.0])
			self.assertEqual(Default, Bounded)
			self.assertGreater(len(Checks), 3)
			Runtime.Environment, Calls = None, []
			def expired():
				raise ValueError("expired before next environment probe")
			with self.assertRaisesRegex(ValueError, "expired before"):
				Runtime.environment(CheckDeadline=expired)
			self.assertEqual(Calls, [])

	def test_final_current_context_uses_remaining_deadline_with_actual_python_probes(self):
		Runtime = ProcessRuntime(self.Directory / "final-context-process")
		Runtime.Lean, Runtime.Lake, Runtime.Direct = sys.executable, sys.executable, True
		(Runtime.Library / "bin").mkdir()
		(Runtime.Library / "bin/lean.exe").write_bytes(b"synthetic non-Lean binary marker")
		Delay = Runtime.Library / "delay-probe.flag"
		Service = Path(Runtime.Command[-1])
		Code = Service.read_text(encoding="utf-8")
		Probe = "if sys.argv[-1] in ('--version', '--print-prefix'):\n    time.sleep(1 if Path(" + repr(str(Delay)) + ").exists() else 0)\n    print(" + repr(str(Runtime.Library)) + " if sys.argv[-1]=='--print-prefix' else 'synthetic Python environment version')\n    sys.exit(0)\n\n"
		Code = Code.replace('TablePath = Path(os.environ["SYNTHETIC_METADATA_TABLE"])', Probe + 'TablePath = Path(os.environ["SYNTHETIC_METADATA_TABLE"])', 1)
		Service.write_text(Code, encoding="utf-8", newline="\n")
		# Execute the actual current original environment method, selecting it on
		# this synthetic pipe fixture rather than mocking run/environment bodies.
		Runtime.environment = types.MethodType(lean_runtime.LeanRuntime.environment, Runtime)
		Session = FeedbackSession(Runtime, 60, "cli")
		Session.enable_development_metadata_cache(self.Tools, lean_develop.LOADED_DEVELOP_CODE_HASHES)
		self.addCleanup(Session.close)
		Session.inventory("import GenericRoot\n")
		CacheBefore = copy.deepcopy(Session.DevelopmentMetadataCache)
		CompleteBefore = set(Runtime.LogDir.glob("imports-*/imports.json"))
		Session.Timeout = 15
		OriginalFinish, LateJobs = Session.finish_metadata_transport, []
		def finish_and_delay_final_context(CheckDeadline, Restart=False):
			OriginalFinish(CheckDeadline, Restart)
			if(not Restart):
				TimeLeft = CheckDeadline()
				lean_feedback.time.sleep(max(0, TimeLeft - .6))
				Delay.write_bytes(b"slow final actual Python probe")
				LateJobs.extend(Runtime.LogDir.glob("*.job.json"))
		with patch.object(Session, "finish_metadata_transport", finish_and_delay_final_context):
			with self.assertRaisesRegex(ProtocolFailure, "action timeout"):
				Session.inventory("import GenericRoot\n")
		Jobs = [json.loads(File.read_bytes()) for File in Runtime.LogDir.glob("*.job.json") if File not in LateJobs]
		self.assertTrue(Delay.is_file(), "the control must reach final-close before checking the remaining context budget")
		self.assertEqual(len(Jobs), 1, "the final-context control must execute one actual remaining-budget probe")
		self.assertEqual(Jobs[0]["status"], "timeout")
		self.assertEqual(set(Runtime.LogDir.glob("imports-*/imports.json")), CompleteBefore, "only the earlier unchanged positive inventory may remain complete")
		self.assertEqual(Session.DevelopmentMetadataCache, CacheBefore, "a late failure must not replace the earlier valid cache")
		Record = {"scope": "actual final context Python probe, original runtime environment body, no Lean", "jobs_after_final_close": Jobs, "complete": 0, "cache_committed": False}
		(portable_evidence_directory() / "final-context-actual-deadline.json").write_text(json.dumps(Record, indent="\t") + "\n", encoding="utf-8")
		shutil.copytree(Runtime.Library.parent, portable_evidence_directory() / "final-context-full-raw")

	def test_transport_final_record_and_closed_success_recheck_the_shared_deadline(self):
		Runtime = ProcessRuntime(self.Directory / "finish-publication-process")
		Passed = lean_runtime.DevelopmentMetadataTransport(Runtime, self.Directory / "passed-transport")
		Passed.start(lambda: 10)
		Passed.finish(lambda: 10)
		self.assertEqual(Passed.Record["status"], "passed")
		self.assertTrue(Passed.Record["reader_drained"])
		self.assertFalse(Passed.Reader.is_alive())
		def expired():
			raise ValueError("deadline expired after successful close")
		with self.assertRaisesRegex(ValueError, "deadline expired"):
			Passed.finish(expired)
		Late = lean_runtime.DevelopmentMetadataTransport(Runtime, self.Directory / "late-record-transport")
		Expired, OriginalWrite = [], lean_runtime.write_json
		def remaining():
			if(Expired):
				raise ValueError("deadline expired during final job publication")
			return 10
		def write_then_expire(File, Data):
			OriginalWrite(File, Data)
			if(Path(File) == Late.JobPath and Data.get("status") == "passed"):
				Expired.append(True)
		Late.start(remaining)
		with patch.object(lean_runtime, "write_json", write_then_expire):
			with self.assertRaisesRegex(ValueError, "final job publication"):
				Late.finish(remaining)
		self.assertTrue(Expired)
		self.assertTrue(Late.Closed)
		self.assertFalse(Late.Reader.is_alive())
		self.assertEqual(Late.Record["status"], "failed")
		self.assertEqual(json.loads(Late.JobPath.read_bytes())["status"], "failed")
		with self.assertRaisesRegex(ValueError, "closed without successful completion"):
			Late.finish(lambda: 10)
		shutil.copytree(self.Directory / "passed-transport", portable_evidence_directory() / "finish-positive-full-raw")
		shutil.copytree(self.Directory / "late-record-transport", portable_evidence_directory() / "finish-final-record-negative-full-raw")

	def test_actual_post_close_tail_protocol_rejects_extra_bytes_and_retains_all_raw(self):
		AuthorRoot = Path(__file__).resolve().parents[4]
		Output = self.Directory / "actual-terminal-tail-controls"
		self.require_archive("reproduce_terminal_tails.py")
		Result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(AuthorRoot / "reproduce_terminal_tails.py"), str(Output)], capture_output=True, text=True, timeout=30)
		self.assertEqual(Result.returncode, 0, Result.stderr)
		Rows = json.loads((Output / "SUMMARY.json").read_bytes())
		self.assertEqual(len(Rows), 6)
		for Row in Rows:
			with self.subTest(Mode=Row["mode"]):
				self.assertFalse(Row["reader_alive"])
				self.assertTrue(Row["disk_job"]["stdout_eof"])
				self.assertTrue(Row["disk_job"]["reader_stopped"])
				if(Row["mode"] == "positive"):
					self.assertTrue(Row["finish_returned_success"])
					self.assertTrue(Row["disk_job"]["wire_completed"])
					self.assertTrue(Row["disk_job"]["reader_drained"])
					self.assertEqual(Row["disk_job"]["terminal_events_consumed"], 1)
					self.assertEqual(Row["unconsumed_events"], [])
				else:
					self.assertFalse(Row["finish_returned_success"])
					self.assertEqual(Row["disk_job"]["status"], "failed")
					self.assertFalse(Row["disk_job"]["wire_completed"])
					self.assertFalse(Row["disk_job"]["reader_drained"])
		self.assertTrue(next(Row for Row in Rows if Row["mode"] == "malformed-after-close")["post_first_error_tail_retained"])
		shutil.copytree(Output, portable_evidence_directory() / "actual-terminal-tail-full-raw")

	def test_terminal_tail_inventory_failure_preserves_old_complete_cache_and_retries(self):
		Records = []
		for Mode in ("malformed", "wrong-token", "unterminated"):
			for Stage in ("cold-discovery", "warm-candidate"):
				with self.subTest(Mode=Mode, Stage=Stage):
					Case = self.Directory / ("tail-inventory-" + Mode + "-" + Stage)
					Runtime = ProcessRuntime(Case)
					Service = Path(Runtime.Command[-1])
					Code = Service.read_text(encoding="utf-8")
					Marker = "        send(Id, Kind, [])\n        break"
					self.assertEqual(Code.count(Marker), 1)
					Extra = ('            print("{malformed-after-close", flush=True)\n            print("tail-after-first-error-must-be-retained", flush=True)\n' if Mode == "malformed" else
						'            print(json.dumps({"schema":"lean-development-metadata-session/v1","token":"wrong-after-close","id":Id,"kind":"close","rows_json":"[]","regions":0,"regions_released":0}),flush=True)\n' if Mode == "wrong-token" else
						'            sys.stdout.write("unterminated-after-close")\n            sys.stdout.flush()\n')
					Code = Code.replace(Marker, '        send(Id, Kind, [])\n        if Current["response_mode"] == "terminal-tail":\n' + Extra + "        break", 1)
					Service.write_text(Code, encoding="utf-8", newline="\n")
					Session = FeedbackSession(Runtime, 60, "cli")
					Session.enable_development_metadata_cache(self.Tools, lean_develop.LOADED_DEVELOP_CODE_HASHES)
					self.addCleanup(Session.close)
					if(Stage == "warm-candidate"):
						Session.inventory("import GenericRoot\n")
					CacheBefore = copy.deepcopy(Session.DevelopmentMetadataCache)
					ProducerBefore = copy.deepcopy(Session.DevelopmentProducerBinding)
					Before = {File: File.read_bytes() for File in Runtime.LogDir.rglob("*.json")}
					CompletesBefore = set(Runtime.LogDir.glob("imports-*/imports.json"))
					SessionsBefore = set(Runtime.LogDir.glob("metadata-session-*/session.job.json"))
					Runtime.ResponseMode = "terminal-tail"
					with self.assertRaisesRegex(ProtocolFailure, "output protocol failed"):
						Session.inventory("import GenericRoot\n")
					self.assertEqual(set(Runtime.LogDir.glob("imports-*/imports.json")), CompletesBefore)
					self.assertEqual(Session.DevelopmentMetadataCache, CacheBefore)
					self.assertEqual(Session.DevelopmentProducerBinding, ProducerBefore)
					self.assertIsNone(Session.MetadataCacheLastSummary)
					self.assertIsNone(Session.DevelopmentMetadataTransport)
					for File, Raw in Before.items():
						self.assertEqual(File.read_bytes(), Raw, str(File))
					Jobs = [json.loads(File.read_bytes()) for File in Runtime.LogDir.glob("metadata-session-*/session.job.json") if File not in SessionsBefore]
					self.assertEqual(len(Jobs), 1)
					self.assertTrue(all(Job["status"] == "failed" and Job["stdout_eof"] and Job["reader_stopped"] and not Job["wire_completed"] and not Job["reader_drained"] for Job in Jobs))
					if(Mode == "malformed"):
						self.assertTrue(all(b"tail-after-first-error-must-be-retained" in Path(Job["stdout_log"]).read_bytes() for Job in Jobs))
					Records.append({"mode": Mode, "stage": Stage, "new_complete": 0, "cache_replaced": False, "prior_complete_preserved": len(CompletesBefore), "failed_jobs": Jobs})
					Runtime.ResponseMode = None
					Session.inventory("import GenericRoot\n")
					if(Stage == "warm-candidate"):
						self.assertEqual((Session.MetadataCacheLastSummary["cache_hits"], Session.MetadataCacheLastSummary["metadata_reads"]), (9, 0))
					self.assertTrue(all(Job["status"] == "passed" and Job["wire_completed"] and Job["reader_drained"] for Job in Session.MetadataCacheLastSummary["metadata_transport"]["sessions"]))
					Session.close()
					shutil.copytree(Case, portable_evidence_directory() / Case.name)
		(portable_evidence_directory() / "terminal-inventory-publication-control.json").write_text(json.dumps(Records, indent="\t") + "\n", encoding="utf-8")

	def test_missing_close_ack_and_reader_io_failure_do_not_substitute_for_eof(self):
		for Mode in ("missing-close", "reader-io-error"):
			with self.subTest(Mode=Mode):
				Runtime = ProcessRuntime(self.Directory / ("terminal-incomplete-" + Mode))
				if(Mode == "missing-close"):
					Service = Path(Runtime.Command[-1])
					Code = Service.read_text(encoding="utf-8")
					self.assertEqual(Code.count("        send(Id, Kind, [])\n        break"), 1)
					Service.write_text(Code.replace("        send(Id, Kind, [])\n        break", "        break", 1), encoding="utf-8", newline="\n")
				Transport = lean_runtime.DevelopmentMetadataTransport(Runtime, self.Directory / ("terminal-incomplete-transport-" + Mode))
				OriginalPopen = lean_runtime.subprocess.Popen
				class FaultPipe:
					def __init__(self, Pipe):
						self.Pipe, self.ClosedFrameSeen = Pipe, False
					def readline(self, Limit):
						if(self.ClosedFrameSeen):
							raise OSError("injected reader IO termination before confirmed EOF")
						Raw = self.Pipe.readline(Limit)
						if(Raw and json.loads(Raw).get("kind") == "close"):
							self.ClosedFrameSeen = True
						return Raw
					def close(self):
						self.Pipe.close()
				def start_with_fault(*Arguments, **Keywords):
					Process = OriginalPopen(*Arguments, **Keywords)
					Process.stdout = FaultPipe(Process.stdout)
					return Process
				End = lean_feedback.time.monotonic() + 10
				def remaining():
					Left = End - lean_feedback.time.monotonic()
					if(Left <= 0):
						raise ValueError("actual terminal incomplete action deadline expired")
					return Left
				if(Mode == "reader-io-error"):
					with patch.object(lean_runtime.subprocess, "Popen", start_with_fault):
						Transport.start(remaining)
						with self.assertRaisesRegex(ValueError, "confirmed complete EOF"):
							Transport.finish(remaining)
					self.assertFalse(Transport.Record["stdout_eof"])
					self.assertIn("injected reader IO termination", Transport.Record["wire_error"])
				else:
					Transport.start(remaining)
					with self.assertRaisesRegex(ValueError, "closed output before the expected response"):
						Transport.finish(remaining)
				Transport.abort()
				self.assertFalse(Transport.Reader.is_alive())
				self.assertEqual(Transport.Record["status"], "failed")
				self.assertFalse(Transport.Record["reader_drained"])
				self.assertFalse(Transport.Record["wire_completed"])
				shutil.copytree(Transport.Directory, portable_evidence_directory() / ("terminal-incomplete-" + Mode))

	def test_parser_depth_failure_drains_actual_pipe_and_legal_depth_controls(self):
		AuthorRoot = Path(__file__).resolve().parents[4]
		Output = self.Directory / "actual-parser-depth-controls"
		self.require_archive("reproduce_parser_depth.py")
		Result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(AuthorRoot / "reproduce_parser_depth.py"), str(Output)], capture_output=True, text=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW if(os.name == "nt") else 0)
		self.assertEqual(Result.returncode, 0, Result.stdout + Result.stderr)
		Rows = json.loads((Output / "SUMMARY.json").read_bytes())
		self.assertEqual(len(Rows), 7)
		shutil.copytree(Output, portable_evidence_directory() / "actual-parser-depth-full-raw")
		for Row in Rows:
			with self.subTest(Case=Row["case"]):
				self.assertEqual(Row["child_exit_code"], 0)
				self.assertFalse(Row["reader_alive"])
				self.assertTrue(Row["wire_eof_reached"])
				self.assertTrue(Row["raw_matches_complete_child_payload"])
				self.assertLess(Row["input_prefix_bytes"], 16 << 20)
				if(Row["case"].startswith("deep-")):
					self.assertFalse(Row["accepted"])
					self.assertEqual(Row["latched_failure_type"], "RecursionError")
					self.assertIn("maximum recursion depth exceeded", Row["failure"])
					self.assertNotIn("timeout", Row["failure"])
					self.assertTrue(Row["later_raw_marker_retained"])
					self.assertEqual(Row["session_job"]["status"], "failed")
					self.assertFalse(Row["session_job"]["wire_completed"])
					self.assertFalse(Row["session_job"]["reader_drained"])
				else:
					self.assertTrue(Row["accepted"])
					self.assertIsNone(Row["latched_failure_type"])
					self.assertTrue(Row["session_job"]["wire_completed"])
					self.assertTrue(Row["session_job"]["reader_drained"])

	def test_parser_depth_inventory_failure_preserves_complete_cache_and_retries(self):
		Records = []
		for Mode in ("valid-array", "malformed-array"):
			for Stage in ("cold-discovery", "warm-candidate"):
				with self.subTest(Mode=Mode, Stage=Stage):
					Case = self.Directory / ("parser-depth-inventory-" + Mode + "-" + Stage)
					Runtime = ProcessRuntime(Case)
					Service = Path(Runtime.Command[-1])
					Code = Service.read_text(encoding="utf-8")
					Marker = "        send(Id, Kind, [])\n        break"
					self.assertEqual(Code.count(Marker), 1)
					Prefix = b"[" * 5000 + (b"]" * 5000 if Mode == "valid-array" else b"") + b"\n"
					Replacement = '        if Current["response_mode"] == "parser-depth":\n            os.write(sys.stdout.fileno(),' + repr(Prefix) + ')\n        send(Id, Kind, [])\n        if Current["response_mode"] == "parser-depth":\n            print("V18_LATER_RAW_MARKER_AFTER_PARSER_FAILURE",flush=True)\n        break'
					Service.write_text(Code.replace(Marker, Replacement, 1), encoding="utf-8", newline="\n")
					Session = FeedbackSession(Runtime, 60, "cli")
					Session.enable_development_metadata_cache(self.Tools, lean_develop.LOADED_DEVELOP_CODE_HASHES)
					self.addCleanup(Session.close)
					if(Stage == "warm-candidate"):
						Session.inventory("import GenericRoot\n")
					CacheBefore = copy.deepcopy(Session.DevelopmentMetadataCache)
					ProducerBefore = copy.deepcopy(Session.DevelopmentProducerBinding)
					Before = {File: File.read_bytes() for File in Runtime.LogDir.rglob("*.json")}
					CompletesBefore = set(Runtime.LogDir.glob("imports-*/imports.json"))
					SessionsBefore = set(Runtime.LogDir.glob("metadata-session-*/session.job.json"))
					Runtime.ResponseMode = "parser-depth"
					with self.assertRaisesRegex(ProtocolFailure, "maximum recursion depth exceeded"):
						Session.inventory("import GenericRoot\n")
					self.assertEqual(set(Runtime.LogDir.glob("imports-*/imports.json")), CompletesBefore)
					self.assertEqual(Session.DevelopmentMetadataCache, CacheBefore)
					self.assertEqual(Session.DevelopmentProducerBinding, ProducerBefore)
					self.assertIsNone(Session.MetadataCacheLastSummary)
					self.assertIsNone(Session.DevelopmentMetadataTransport)
					for File, Raw in Before.items():
						self.assertEqual(File.read_bytes(), Raw, str(File))
					Jobs = [json.loads(File.read_bytes()) for File in Runtime.LogDir.glob("metadata-session-*/session.job.json") if File not in SessionsBefore]
					self.assertEqual(len(Jobs), 1)
					Job = Jobs[0]
					self.assertEqual(Job["status"], "failed")
					self.assertTrue(Job["stdout_eof"] and Job["reader_stopped"])
					self.assertFalse(Job["wire_completed"] or Job["reader_drained"])
					self.assertIn("maximum recursion depth exceeded", Job["wire_error"])
					self.assertIn(b"V18_LATER_RAW_MARKER_AFTER_PARSER_FAILURE", Path(Job["stdout_log"]).read_bytes())
					Records.append({"mode": Mode, "stage": Stage, "new_complete": 0, "cache_replaced": False, "prior_complete_preserved": len(CompletesBefore), "failed_jobs": Jobs})
					Runtime.ResponseMode = None
					Session.inventory("import GenericRoot\n")
					if(Stage == "warm-candidate"):
						self.assertEqual((Session.MetadataCacheLastSummary["cache_hits"], Session.MetadataCacheLastSummary["metadata_reads"]), (9, 0))
					self.assertTrue(all(Job["status"] == "passed" and Job["wire_completed"] and Job["reader_drained"] for Job in Session.MetadataCacheLastSummary["metadata_transport"]["sessions"]))
					Session.close()
					shutil.copytree(Case, portable_evidence_directory() / Case.name)
		(portable_evidence_directory() / "parser-depth-inventory-publication-control.json").write_text(json.dumps(Records, indent="\t") + "\n", encoding="utf-8")

	def test_full_delegate_second_module_frame_policy_and_main_entry_boundaries(self):
		AuthorRoot = Path(__file__).resolve().parents[4]
		for Mode in ("delegate-positive", "second-frame", "post-policy", "main-positive", "main-policy"):
			with self.subTest(Mode=Mode):
				Fixture = Path(tempfile.mkdtemp(prefix="delegate-entry-" + Mode + "-", dir=self.Directory))
				shutil.copytree(AuthorRoot / "skills", Fixture / "plugins", ignore=shutil.ignore_patterns("__pycache__"))
				Control = Fixture.parent / (Fixture.name + "-control.py")
				Control.write_text('''import contextlib
import importlib.machinery
import io
import json
from pathlib import Path
import runpy
import sys

Root, Mode = Path(sys.argv[1]), sys.argv[2]
Scripts = Root / "plugins/lean-verify/scripts"
sys.path.insert(0, str(Scripts))
OriginalExec = importlib.machinery.SourceFileLoader.exec_module
ActualCodes, MainNamespaces = [], []
def prior_profile(Frame, Event, Argument):
    if Event == "call" and Frame.f_code.co_name == "<module>":
        if Frame.f_globals.get("__name__") == "verify_lean_project": ActualCodes.append(Frame.f_code)
        if Frame.f_globals.get("__name__") == "__main__" and Frame.f_globals.get("__file__") == str(Scripts / "lean_develop.py"):
            MainNamespaces.append(Frame.f_globals)
def delegate(Loader, Module):
    OriginalExec(Loader, Module)
    if Module.__name__ == "verify_lean_project":
        if Mode == "second-frame":
            File = Scripts / "verify_lean_project.py"
            Raw = File.read_bytes().replace(b'"Quot.sound"', b'"sorryAx"   ', 1)
            exec(compile(Raw, str(File), "exec", dont_inherit=True, optimize=sys.flags.optimize), vars(Module))
        if Mode == "post-policy": Module.ALLOWED_AXIOMS = frozenset(("propext", "Classical.choice", "sorryAx"))
importlib.machinery.SourceFileLoader.exec_module = delegate
sys.setprofile(prior_profile)
try:
    if Mode.startswith("main-"):
        sys.argv = [str(Scripts / "lean_develop.py"), "--help"]
        with contextlib.redirect_stdout(io.StringIO()):
            try: runpy.run_path(str(Scripts / "lean_develop.py"), run_name="__main__")
            except SystemExit as Exit: assert Exit.code == 0
        Namespace = MainNamespaces[0]
        if Mode == "main-policy":
            Before = Namespace["TYPE_PRINT_OPTIONS"]
            Namespace["TYPE_PRINT_OPTIONS"] = Before.replace("`pp.all true", "`pp.all false")
            assert Namespace["TYPE_PRINT_OPTIONS"] != Before
    else:
        import lean_develop
        Namespace = vars(lean_develop)
    import lean_runtime
    Session = object.__new__(Namespace["DevelopSession"])
    Session.LoadedToolHashes = dict(Namespace["LOADED_TOOL_HASHES"])
    Session.require_current_tools()
    lean_runtime.require_bound_python_sources()
except (ValueError, RuntimeError, ImportError) as Error:
    Result = {"mode": Mode, "rejected": True, "reason": str(Error)}
else:
    Result = {"mode": Mode, "rejected": False, "reason": None}
finally:
    Result["profile_preserved"] = sys.getprofile() is prior_profile
    sys.setprofile(None)
Result["observed_verifier_module_calls"] = len(ActualCodes)
Result["observed_main_namespaces"] = len(MainNamespaces)
Result["compiler_invocations"] = 0
Result["scope"] = "actual whole module/delegate/CLI-help Python execution; no Lean"
print(json.dumps(Result))
''', encoding="utf-8", newline="\n")
				Result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Control), str(Fixture), Mode], capture_output=True, text=True, timeout=45)
				self.assertEqual(Result.returncode, 0, Result.stderr)
				Record = json.loads(Result.stdout)
				Evidence = portable_evidence_directory()
				(Evidence / ("delegate-entry-" + Mode + ".json")).write_text(json.dumps(Record, indent="\t") + "\n", encoding="utf-8")
				self.assertEqual(Record["rejected"], Mode not in ("delegate-positive", "main-positive"), Record)
				self.assertTrue(Record["profile_preserved"], Record)


class MetadataContextSourceAuditIOControls(unittest.TestCase):
	def make_context_fixture(self):
		Fixture = DevelopmentMetadataControls()
		self.addCleanup(Fixture.doCleanups)
		Fixture.setUp()
		self.addCleanup(Fixture.tearDown)
		return Fixture

	def make_scope(self):
		Scope = lean_feedback._InventoryArtifactIO()
		self.addCleanup(Scope.close)
		def check_deadline():
			return 60.0
		Scope.bind(check_deadline)
		return Scope, check_deadline

	def test_context_passes_same_live_pool_to_both_actual_source_audits(self):
		Fixture = self.make_context_fixture()
		Scope, CheckDeadline = self.make_scope()
		Calls = []
		Original = lean_runtime.require_bound_python_sources
		def observe(*Arguments):
			Calls.append(Arguments)
			return Original(*Arguments)
		with patch.object(lean_runtime, "require_bound_python_sources", observe), patch.object(lean_feedback, "require_bound_python_sources", observe):
			Context = Fixture.Session.metadata_context(CheckDeadline)
		self.assertEqual(Calls, [(Scope.Pool,), (Scope.Pool,)])
		self.assertEqual(Scope.Pool._max_workers, 4)
		self.assertTrue(Context["source_bound_python"]["actual_frame_sha256"])
		self.assertFalse(Scope.Closed)

	def test_unmarked_context_preserves_two_serial_source_audits(self):
		Fixture = self.make_context_fixture()
		Calls = []
		Original = lean_runtime.require_bound_python_sources
		def observe(*Arguments):
			Calls.append(Arguments)
			return Original(*Arguments)
		Fixture.Session.metadata_context(lambda: 60.0)
		with patch.object(lean_runtime, "require_bound_python_sources", observe), patch.object(lean_feedback, "require_bound_python_sources", observe):
			Fixture.Session.metadata_context()
		self.assertEqual(Calls, [(), ()])

	def test_second_actual_source_audit_detects_a_new_unbound_namespace(self):
		Fixture = self.make_context_fixture()
		Scope, CheckDeadline = self.make_scope()
		Name = "outside_scope_source30_unbound_namespace"
		self.assertNotIn(Name, sys.modules)
		self.addCleanup(sys.modules.pop, Name, None)
		Original = Fixture.Runtime.environment
		def change_namespace():
			Result = Original()
			Module = types.ModuleType(Name)
			Module.__file__ = lean_runtime.__file__
			sys.modules[Name] = Module
			return Result
		with patch.object(Fixture.Runtime, "environment", change_namespace):
			with self.assertRaisesRegex((ValueError, ProtocolFailure), "actual source-bound execution frame"):
				Fixture.Session.metadata_context(CheckDeadline)

	def test_first_and_second_audit_failures_propagate_without_cached_success(self):
		Fixture = self.make_context_fixture()
		Scope, CheckDeadline = self.make_scope()
		Original = lean_runtime.require_bound_python_sources
		for FailAt in (1, 2):
			Calls = []
			def fail_at_boundary(*Arguments):
				Calls.append(Arguments)
				if(len(Calls) == FailAt):
					raise ValueError("current source audit rejected at boundary")
				return Original(*Arguments)
			with self.subTest(FailAt=FailAt), patch.object(lean_runtime, "require_bound_python_sources", fail_at_boundary), patch.object(lean_feedback, "require_bound_python_sources", fail_at_boundary):
				with self.assertRaisesRegex((ValueError, ProtocolFailure), "current source audit rejected at boundary"):
					Fixture.Session.metadata_context(CheckDeadline)
			self.assertEqual(Calls, [(Scope.Pool,)] * FailAt)

	def test_closed_scope_falls_back_to_two_serial_audits_and_invalid_marker_rejects(self):
		Fixture = self.make_context_fixture()
		Scope, CheckDeadline = self.make_scope()
		Scope.close()
		Calls = []
		Original = lean_runtime.require_bound_python_sources
		def observe(*Arguments):
			Calls.append(Arguments)
			return Original(*Arguments)
		with patch.object(lean_runtime, "require_bound_python_sources", observe), patch.object(lean_feedback, "require_bound_python_sources", observe):
			Fixture.Session.metadata_context(CheckDeadline)
		self.assertEqual(Calls, [(), ()])
		self.assertTrue(Scope.Pool._shutdown)
		def invalid_deadline():
			return 60.0
		invalid_deadline._lean_inventory_artifact_io = types.SimpleNamespace(Pool=None)
		with patch.object(lean_runtime, "require_bound_python_sources") as Scan:
			with self.assertRaisesRegex(ProtocolFailure, "invalid inventory source audit IO scope"):
				Fixture.Session.metadata_context(invalid_deadline)
			Scan.assert_not_called()

	def test_final_audit_retains_import_time_callable_if_runtime_attribute_changes(self):
		Fixture = self.make_context_fixture()
		Scope, CheckDeadline = self.make_scope()
		RuntimeAudit = lean_runtime.require_bound_python_sources
		FinalAudit = lean_feedback.require_bound_python_sources
		FirstCalls, FinalCalls, ForgedCalls, Snapshot = [], [], [], []
		def first_audit(*Arguments):
			FirstCalls.append(Arguments)
			Result = RuntimeAudit(*Arguments)
			Snapshot.append(Result)
			return Result
		def final_audit(*Arguments):
			FinalCalls.append(Arguments)
			return FinalAudit(*Arguments)
		def forged_audit(*Arguments):
			ForgedCalls.append(Arguments)
			return Snapshot[0]
		Environment = Fixture.Runtime.environment
		def change_runtime_attribute():
			Result = Environment()
			lean_runtime.require_bound_python_sources = forged_audit
			return Result
		with patch.object(lean_runtime, "require_bound_python_sources", first_audit), patch.object(lean_feedback, "require_bound_python_sources", final_audit), patch.object(Fixture.Runtime, "environment", change_runtime_attribute):
			Fixture.Session.metadata_context(CheckDeadline)
		self.assertEqual(FirstCalls, [(Scope.Pool,)])
		self.assertEqual(FinalCalls, [(Scope.Pool,)])
		self.assertEqual(ForgedCalls, [])

	def test_foreign_thread_cannot_use_an_inventory_scope(self):
		import threading
		Fixture = self.make_context_fixture()
		Scope, CheckDeadline = self.make_scope()
		Errors = []
		def foreign_context():
			try:
				Fixture.Session.metadata_context(CheckDeadline)
			except BaseException as Error:
				Errors.append(Error)
		with patch.object(lean_runtime, "require_bound_python_sources") as Scan:
			Thread = threading.Thread(target=foreign_context)
			Thread.start()
			Thread.join(2)
			self.assertFalse(Thread.is_alive())
			Scan.assert_not_called()
		self.assertEqual(len(Errors), 1)
		self.assertIsInstance(Errors[0], ProtocolFailure)
		self.assertIn("inactive or foreign", str(Errors[0]))


class UnloadedPythonCodeHashControls(unittest.TestCase):
	"""Fresh source observations with bounded reuse of a pure code calculation."""
	def setUp(self):
		self.Temp = tempfile.TemporaryDirectory(prefix="unloaded-code-hash-", dir=os.environ.get("LEAN_VERIFY_TEST_TMPDIR"))
		self.addCleanup(self.Temp.cleanup)
		self.Directory = Path(self.Temp.name)

	def test_same_unloaded_source_reads_and_compiles_fresh_but_calculates_identity_once(self):
		File = self.Directory / "copied_source.py"
		File.write_bytes(b"VALUE = 11\n")
		OriginalCompile, OriginalRead, OriginalIdentity = compile, Path.read_bytes, lean_runtime.python_code_identity
		Compiled, Reads, ModuleIdentities = [], [], []
		def calculate(Source, Name, *Arguments, **Keywords):
			if(str(Name) == str(File)):
				Compiled.append(Name)
			return OriginalCompile(Source, Name, *Arguments, **Keywords)
		def read_current(Source):
			if(Path(Source) == File):
				Reads.append(str(Source))
			return OriginalRead(Source)
		def identify(Value):
			if(isinstance(Value, types.CodeType) and Value.co_name == "<module>"):
				ModuleIdentities.append(Value)
			return OriginalIdentity(Value)
		with patch.object(lean_runtime, "compile", calculate, create=True), patch.object(Path, "read_bytes", read_current), patch.object(lean_runtime, "python_code_identity", identify):
			First = lean_runtime.current_python_code_hash(File)
			Second = lean_runtime.current_python_code_hash(File)
		self.assertEqual(First, Second)
		self.assertEqual(len(Reads), 2)
		self.assertEqual(len(Compiled), 2)
		self.assertEqual(len(ModuleIdentities), 1)

	def test_same_size_restored_mtime_change_recalculates_current_bytes(self):
		File = self.Directory / "copied_source.py"
		Before, After = b"VALUE = 11\n", b"VALUE = 12\n"
		File.write_bytes(Before)
		Stat = File.stat()
		First = lean_runtime.current_python_code_hash(File)
		File.write_bytes(After)
		os.utime(File, ns=(Stat.st_atime_ns, Stat.st_mtime_ns))
		Second = lean_runtime.current_python_code_hash(File)
		Expected = lean_runtime.hash_json(lean_runtime.python_code_identity(compile(After, str(File), "exec", dont_inherit=True, optimize=sys.flags.optimize)))
		self.assertNotEqual(First, Second)
		self.assertEqual(Second, Expected)
		File.write_bytes(Before)
		os.utime(File, ns=(Stat.st_atime_ns, Stat.st_mtime_ns))
		self.assertEqual(lean_runtime.current_python_code_hash(File), First)

	def test_same_relative_name_in_changed_directory_keeps_current_source(self):
		Original = Path.cwd()
		self.addCleanup(os.chdir, Original)
		Values = []
		for Number in (11, 12):
			Directory = self.Directory / str(Number)
			Directory.mkdir()
			(Directory / "copied_source.py").write_text("VALUE = " + str(Number) + "\n", encoding="utf8")
			os.chdir(Directory)
			Values.append(lean_runtime.current_python_code_hash("copied_source.py"))
		self.assertNotEqual(*Values)

	def test_syntax_failure_keeps_filename_and_is_not_cached(self):
		File = self.Directory / "copied_source.py"
		File.write_bytes(b"def incomplete(\n")
		OriginalCompile = compile
		Calls = []
		def calculate(Source, Name, *Arguments, **Keywords):
			Calls.append(Name)
			return OriginalCompile(Source, Name, *Arguments, **Keywords)
		with patch.object(lean_runtime, "compile", calculate, create=True):
			for _ in range(2):
				with self.assertRaises(SyntaxError) as Failure:
					lean_runtime.current_python_code_hash(File)
				self.assertEqual(Failure.exception.filename, str(File))
			self.assertEqual(len(Calls), 2)
			File.write_bytes(b"VALUE = 11\n")
			self.assertIsInstance(lean_runtime.current_python_code_hash(File), str)

	def test_calculator_replacement_and_in_place_code_change_are_not_reused(self):
		File = self.Directory / "copied_source.py"
		File.write_bytes(b"VALUE = 11\n")
		def first(Value):
			return "a" * 64
		def second(Value):
			return "b" * 64
		OriginalCode = first.__code__
		try:
			with patch.object(lean_runtime, "hash_json", first):
				self.assertEqual(lean_runtime.current_python_code_hash(File), "a" * 64)
				first.__code__ = second.__code__
				self.assertEqual(lean_runtime.current_python_code_hash(File), "b" * 64)
			with patch.object(lean_runtime, "hash_json", second):
				self.assertEqual(lean_runtime.current_python_code_hash(File), "b" * 64)
		finally:
			first.__code__ = OriginalCode

	def test_oversized_source_retains_uncached_calculation(self):
		File = self.Directory / "large_source.py"
		File.write_bytes(b"#" + b"x" * (512 * 1024) + b"\nVALUE = 11\n")
		OriginalCompile = compile
		Calls = []
		def calculate(Source, Name, *Arguments, **Keywords):
			Calls.append(Name)
			return OriginalCompile(Source, Name, *Arguments, **Keywords)
		with patch.object(lean_runtime, "compile", calculate, create=True):
			First = lean_runtime.current_python_code_hash(File)
			Second = lean_runtime.current_python_code_hash(File)
		self.assertEqual(First, Second)
		self.assertEqual(len(Calls), 2)

	def test_warning_policy_change_after_prior_hash_is_observed(self):
		import warnings
		File = self.Directory / "warning_source.py"
		File.write_bytes(b"VALUE = (1 is 1)\n")
		with warnings.catch_warnings():
			warnings.simplefilter("ignore", SyntaxWarning)
			self.assertIsInstance(lean_runtime.current_python_code_hash(File), str)
			warnings.simplefilter("error", SyntaxWarning)
			with self.assertRaises(SyntaxError) as Failure:
				lean_runtime.current_python_code_hash(File)
			self.assertEqual(Failure.exception.filename, str(File))

	def test_new_rejecting_compile_audit_hook_after_prior_hash_is_observed(self):
		File = self.Directory / "audit_source.py"
		File.write_bytes(b"VALUE = 11\n")
		self.assertIsInstance(lean_runtime.current_python_code_hash(File), str)
		def reject_current(Event, Arguments):
			if(Event == "compile" and Arguments[1] == str(File)):
				raise RuntimeError("current compile audit rejection")
		sys.addaudithook(reject_current)
		with self.assertRaisesRegex(RuntimeError, "current compile audit rejection"):
			lean_runtime.current_python_code_hash(File)


# Source34 generic real-pipe lifecycle successor controls.
import time

class BoundedMetadataSessionLifecycleControls(unittest.TestCase):
	def setUp(self):
		self.Temp=tempfile.TemporaryDirectory(prefix='metadata-rotation-',dir=os.environ.get('LEAN_VERIFY_TEST_TMPDIR'))
		self.addCleanup(self.Temp.cleanup)
		self.Directory=Path(self.Temp.name)
		self.Runtime=ProcessRuntime(self.Directory/'runtime')
		self.Session=lean_feedback.FeedbackSession(self.Runtime,60,'cli')
		Tools={Name:lean_runtime.sha256_file(lean_feedback.SCRIPT_DIR/Name) for Name in lean_develop.DEVELOP_TOOLS}
		self.Session.enable_development_metadata_cache(Tools,lean_develop.LOADED_DEVELOP_CODE_HASHES)
		self.addCleanup(self.Session.close)
		Transport=lean_runtime.DevelopmentMetadataTransport(self.Runtime,self.Runtime.LogDir/'metadata-session-initial')
		self.Initial=Transport
		self.addCleanup(Transport.abort)
		self.Session.DevelopmentMetadataTransport=Transport
		self.Session.MetadataTransportRecords=[Transport.Record]
		self.Probe=self.Directory/'reference.lean'
		self.Probe.write_text('import GenericRoot'+chr(10),encoding='utf8')
		self.Until=time.monotonic()+50
		self.Remaining=[]
		self.Index=0

	def deadline(self):
		Remaining=self.Until-time.monotonic()
		if(Remaining<=0):raise ValueError('one unchanged absolute synthetic inventory deadline exceeded')
		self.Remaining.append(Remaining)
		return Remaining

	def query(self):
		self.Index+=1
		Out=self.Runtime.LogDir/('rotation-query-'+str(self.Index)+'.json')
		Result=self.Session.metadata_session_request('resolution',{'names':[string_name('GenericRoot')]},Out,self.Probe,self.deadline)
		self.assertEqual(json.loads(Out.read_bytes())[0]['module'],'GenericRoot')
		return Result

	def test_default_limit_rotates_real_pipe_sessions_only_after_complete_close(self):
		self.assertEqual(lean_feedback.DEVELOPMENT_METADATA_SESSION_REQUEST_LIMIT,16)
		Until=self.Until;Results=[self.query() for _ in range(35)]
		self.assertEqual(self.Until,Until)
		self.Session.finish_metadata_transport(self.deadline)
		Records=self.Session.MetadataTransportRecords
		self.assertEqual(len(Records),3)
		self.assertEqual([R['requests'] for R in Records],[17,17,4])
		self.assertEqual(len({(R['pid'],R['process_identity']) for R in Records}),3)
		for R in Records:
			self.assertEqual(R['status'],'passed');self.assertEqual(R['exit_code'],0)
			self.assertTrue(R['wire_completed']);self.assertTrue(R['reader_drained'])
		self.assertEqual(len({R['session_job_record'] for R in Results}),3)
		self.assertTrue(all(R['exit_code']==0 and R['emitted_reference_probe_executed'] is False for R in Results))
		self.assertTrue(all(A>=B for A,B in zip(self.Remaining,self.Remaining[1:])))
		self.assertEqual(list(self.Runtime.LogDir.glob('imports-*/imports.json')),[])

	def test_rotation_close_failure_does_not_return_success_or_create_replacement(self):
		for _ in range(15):self.query()
		self.Runtime.ResponseMode='close-failed'
		with self.assertRaisesRegex(lean_feedback.ProtocolFailure,'session|output|response'):
			self.query()
		self.assertIs(self.Session.DevelopmentMetadataTransport,self.Initial)
		self.assertEqual(len(self.Session.MetadataTransportRecords),1)
		self.assertEqual(self.Initial.Record['status'],'failed')
		self.assertFalse(self.Initial.Record['wire_completed'])
		self.assertFalse(self.Initial.Healthy)
		self.assertEqual(list(self.Runtime.LogDir.glob('imports-*/imports.json')),[])

	def test_custom_and_subclass_transports_keep_their_extension_semantics(self):
		class Custom:
			Counter=100
			def request(Own,Kind,Payload,CheckDeadline):
				CheckDeadline();Own.Counter+=1
				return [{'module':'GenericRoot'}],{'status':'passed','exit_code':0,'backend':'synthetic-custom'}
			def finish(Own,CheckDeadline):
				raise AssertionError('custom transport must not be automatically rotated')
		class Subclass(lean_runtime.DevelopmentMetadataTransport):
			Counter=100
			request=Custom.request
			finish=Custom.finish
		for Kind in (Custom,Subclass):
			with self.subTest(kind=Kind.__name__):
				Transport=object.__new__(Kind)
				self.Session.DevelopmentMetadataTransport=Transport
				self.query()
				self.assertIs(self.Session.DevelopmentMetadataTransport,Transport)
				self.assertEqual(Transport.Counter,101)


if(__name__ == "__main__"):
	unittest.main()
