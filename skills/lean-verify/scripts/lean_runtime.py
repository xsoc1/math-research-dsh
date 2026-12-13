#!/usr/bin/env python3
"""Shared local execution, identity, and source-location helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import types
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

CONFIGURATION_NAMES = ("lean-toolchain", "lake-manifest.json", "lakefile.lean", "lakefile.toml", "lakefile")
RUNTIME_BINARY_NAMES = ("bin/lean", "bin/lean.exe", "bin/lake", "bin/lake.exe", "bin/libleanshared.dll", "lib/lean/libleanshared.so", "lib/lean/libleanshared.dylib")
RAW_STRING_PREFIX_PATTERN = re.compile(r'r(#+)?"')


def named_hashes(Root, Names):
	return {Name: sha256_file(Path(Root) / Name) for Name in Names if (Path(Root) / Name).is_file()}


def snapshot_exclusions(Root, Output):
	Root, Output = Path(Root).resolve(), Path(Output).resolve()
	return [Output] if Output != Root and Output.is_relative_to(Root) else [Output / "lean-verification-runs"]


def now_iso():
	return datetime.now(timezone.utc).isoformat()


def hash_bytes(Data):
	return hashlib.sha256(Data).hexdigest()


def hash_json(Data):
	return hash_bytes(json.dumps(Data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())


def sha256_file(PathName):
	Digest = hashlib.sha256()
	with Path(PathName).open("rb") as Stream:
		for Chunk in iter(lambda: Stream.read(1 << 20), b""):
			Digest.update(Chunk)
	return Digest.hexdigest()


class _ArtifactBindingWindow:
	"""One read-only validation phase; every observed path is freshly rechecked.

	No instance may cross a compiler/metadata phase or survive finish(). Shared
	provider bytes are read once at phase entry and once again before closure.
	All aliases and absent companion parts remain explicit bound inputs.
	"""
	def __init__(self, CheckDeadline=None):
		if(CheckDeadline is not None and not callable(CheckDeadline)):
			raise ValueError('artifact window deadline must be callable')
		self.CheckDeadline = CheckDeadline or (lambda: None)
		self.Aliases = {}
		self.Bindings = {}
		self.Closed = False

	def require_open(self):
		if(self.Closed):
			raise ValueError('artifact validation window is already closed')
		self.CheckDeadline()

	def bind(self, File, Required=False):
		self.require_open()
		Name = str(Path(File))
		if(Name not in self.Aliases):
			self.Aliases[Name] = str(Path(Name).resolve())
		Canonical = self.Aliases[Name]
		if(Canonical not in self.Bindings):
			Part = Path(Canonical)
			if(Part.exists() and not Part.is_file()):
				raise ValueError('forest artifact is not a regular file')
			Digest = sha256_file(Part) if Part.is_file() else None
			self.CheckDeadline()
			self.Bindings[Canonical] = {'path': Canonical, 'sha256': Digest}
		Row = self.Bindings[Canonical]
		if(Required and Row['sha256'] is None):
			raise ValueError('required forest artifact is missing: ' + Canonical)
		return dict(Row)

	def parts(self, Olean):
		self.require_open()
		Base = Path(self.bind(Olean, True)['path'])
		Names = [Base, Path(str(Base) + '.server'), Path(str(Base) + '.private'), Base.with_suffix('.ir')]
		return [self.bind(Name, Index == 0) for Index, Name in enumerate(Names)]

	def finish(self):
		if(self.Closed):
			raise ValueError('artifact validation window is already closed')
		try:
			self.require_open()
			if(not self.Bindings):
				raise ValueError('empty forest artifact validation window')
			for Name, Canonical in self.Aliases.items():
				self.CheckDeadline()
				if(str(Path(Name).resolve()) != Canonical):
					raise ValueError('forest artifact path target changed during validation')
			for Canonical, Row in self.Bindings.items():
				self.CheckDeadline()
				File = Path(Canonical)
				if((Row['sha256'] is None and File.exists()) or (Row['sha256'] is not None and (not File.is_file() or sha256_file(File) != Row['sha256']))):
					raise ValueError('forest artifact bytes or companion presence changed during validation')
				self.CheckDeadline()
			# Check aliases again after the byte scan; a redirected path cannot
			# hide behind a still unchanged former physical target.
			for Name, Canonical in self.Aliases.items():
				self.CheckDeadline()
				if(str(Path(Name).resolve()) != Canonical):
					raise ValueError('forest artifact path target changed during closure')
			self.CheckDeadline()
		finally:
			self.Closed = True


LOADED_RUNTIME_SHA256 = sha256_file(__file__)
LOADED_RUNTIME_PATH = str(Path(__file__).resolve())


def python_code_identity(Value):
	"""Stable identity for the actual executing code, independent of marshal refs."""
	if(isinstance(Value, types.CodeType)):
		Fields = ("co_argcount", "co_posonlyargcount", "co_kwonlyargcount", "co_nlocals", "co_stacksize", "co_flags", "co_name", "co_qualname", "co_firstlineno")
		return {"fields": {Name: getattr(Value, Name, None) for Name in Fields},
			"bytecode": Value.co_code.hex(), "exceptions": getattr(Value, "co_exceptiontable", b"").hex(),
			"locations": (Value.co_linetable if hasattr(Value, "co_linetable") else Value.co_lnotab).hex(),
			"names": list(Value.co_names), "variables": list(Value.co_varnames),
			"free_variables": list(Value.co_freevars), "cell_variables": list(Value.co_cellvars),
			"constants": [python_code_identity(Item) for Item in Value.co_consts]}
	if(isinstance(Value, tuple)):
		return {"tuple": [python_code_identity(Item) for Item in Value]}
	if(isinstance(Value, frozenset)):
		return {"frozenset": sorted((python_code_identity(Item) for Item in Value), key=hash_json)}
	if(isinstance(Value, bytes)):
		return {"bytes": Value.hex()}
	if(Value is Ellipsis):
		return {"ellipsis": True}
	if(Value is None or type(Value) in (bool, int, str)):
		return {"type": type(Value).__name__, "value": Value}
	if(type(Value) in (float, complex)):
		return {"type": type(Value).__name__, "value": repr(Value)}
	raise ValueError("unsupported Python code constant for loaded identity")


@lru_cache(maxsize=16)
def _cached_python_source_code_hash(SourceName, Raw, Optimization, Code, Operations):
	# Only code identity and JSON hashing are reused after a fresh compilation.
	CodeIdentity, JsonHash = (Entry[0] for Entry in Operations[1:3])
	return JsonHash(CodeIdentity(Code))


def current_python_code_hash(FilePath):
	Raw = Path(FilePath).read_bytes()
	# Compilation is an observation: preserve current warnings and compile audit
	# hooks on every call, even when the subsequent pure calculation is cached.
	Code = compile(Raw, str(FilePath), "exec", dont_inherit=True, optimize=sys.flags.optimize)
	Operations = tuple((Operation, getattr(Operation, "__code__", None))
		for Operation in (compile, python_code_identity, hash_json, hash_bytes, json.dumps))
	# Bound retained source buffers to at most 16 * 512 KiB. Large buffers and
	# unhashable custom calculators retain the original uncached calculation.
	Calculator = _cached_python_source_code_hash.__wrapped__
	if(len(Raw) <= 512 * 1024):
		try:
			hash((Code, Operations))
		except TypeError:
			pass
		else:
			Calculator = _cached_python_source_code_hash
	return Calculator(str(FilePath), Raw, sys.flags.optimize, Code, Operations)


LOADED_RUNTIME_CODE_SHA256 = hash_json(python_code_identity(sys._getframe().f_code))


def workflow_scripts(Scripts):
	"""Resolve the matching companion, never the newest arbitrary cache entry."""
	Root = Scripts.parents[1]
	if(Root.name == "lean-verify" and (Scripts.parent / ".codex-plugin/plugin.json").is_file()):
		return Root.parent / "math-research-workflow" / "2.4.0" / "scripts"
	return Root / "math-research-workflow" / "scripts"


def install_python_source_bindings():
	"""Bind actual module frames and subsequent imports to selected source bytes."""
	import importlib.machinery
	Scripts = Path(__file__).resolve().parent
	PluginRoot = Scripts.parents[1]
	if((PluginRoot / "lean-verify/scripts").resolve() == Scripts):
		Roots = [PluginRoot / Name for Name in ("lean-verify", "manage-math-research-program", "math-research-workflow", "rigorous-open-math-research") if (PluginRoot / Name).is_dir()]
	else:
		Roots = [Scripts]
		if(PluginRoot.name == "lean-verify" and workflow_scripts(Scripts).is_dir()):
			Roots.append(workflow_scripts(Scripts))

	def resolve_current_paths(Files, Executor):
		def resolve_chunk(Chunk):
			return [File.resolve() for File in Chunk]
		ChunkSize = max(1, (len(Files) + 15) // 16)
		Futures = [Executor.submit(resolve_chunk, Files[Start:Start + ChunkSize]) for Start in range(0, len(Files), ChunkSize)]
		return [File for Future in Futures for File in Future.result()]

	def source_paths(Executor=None):
		if(Executor is None):
			return {File.resolve() for Root in Roots for File in Root.rglob("*.py") if "__pycache__" not in File.parts}
		# Enumerate on the owner thread. Resolve every occurrence afresh; do not
		# retain path observations across this invocation or skip raw byte reads.
		Files = [File for Root in Roots for File in Root.rglob("*.py") if "__pycache__" not in File.parts]
		return set(resolve_current_paths(Files, Executor))

	Sources = {File: sha256_file(File) for File in source_paths()}
	Names = {File.stem for File in Sources} | {"lean_runtime", "lean_feedback", "lean_develop", "lean_evidence", "lean_routes", "verify_lean_project", "lake_build_guard", "research_state"}
	Frames = {}
	Active = {}
	DelegateReturns = set()
	ObservationFailures = []
	ReferenceCodes, ProvenCodes = {}, {}
	Counters = {"reference_compilations": 0, "whole_frame_proofs": 0, "proof_hits": 0, "raw_rechecks": 0}
	OriginalGetCode = importlib.machinery.SourceFileLoader.get_code
	OriginalExecModule = importlib.machinery.SourceFileLoader.exec_module

	@lru_cache(maxsize=512)
	def within_selected_roots(FileName, RootNames):
		# Pure lexical classification only; callers already resolved current paths.
		File = Path(FileName)
		return any(File.is_relative_to(Root) for Root in RootNames)

	def selected_resolved_path(File, ModuleName):
		if(File in Sources):
			return File
		if(within_selected_roots(str(File), tuple(str(Root) for Root in Roots)) or ModuleName.rsplit(".", 1)[-1] in Names):
			raise ValueError("Python import shadow does not match selected source: " + str(File))
		return None

	def selected_path(File, ModuleName):
		return selected_resolved_path(Path(File).resolve(), ModuleName)

	def current_source(File):
		Raw = File.read_bytes()
		Counters["raw_rechecks"] += 1
		if(hash_bytes(Raw) != Sources[File]):
			raise ValueError("Python dependency changed since source binding; start a new Python process: " + str(File))
		return Raw

	def prove_code(Code, File, Raw):
		if(not isinstance(Code, types.CodeType) or Path(Code.co_filename).resolve() != File):
			raise ValueError("actual Python code does not match selected source path")
		# Code objects are immutable. Keep their actual identity strongly held,
		# and reuse a proof only for the same code, canonical path, complete raw
		# SHA and optimization. Every caller has just read all current bytes.
		Key = (File, hash_bytes(Raw), sys.flags.optimize)
		Prior = ProvenCodes.get((Key, id(Code)))
		if(Prior is not None and Prior[0] is Code):
			Counters["proof_hits"] += 1
			return Prior[1]
		Expected = ReferenceCodes.get(Key)
		if(Expected is None):
			Expected = hash_json(python_code_identity(compile(Raw, str(File), "exec", dont_inherit=True, optimize=sys.flags.optimize)))
			ReferenceCodes[Key] = Expected
			Counters["reference_compilations"] += 1
		Actual = hash_json(python_code_identity(Code))
		if(Actual != Expected):
			raise ValueError("actually loaded Python module frame differs from current source: " + str(File))
		ProvenCodes[(Key, id(Code))] = (Code, Actual)
		Counters["whole_frame_proofs"] += 1
		return Actual

	def static_values(Namespace):
		def value_identity(Value):
			if(Value is None or type(Value) in (bool, int, str, float, bytes)):
				return (type(Value).__name__, repr(Value))
			if(isinstance(Value, Path)):
				return ("path", str(Value.resolve()))
			if(isinstance(Value, re.Pattern)):
				return ("pattern", Value.pattern, Value.flags)
			if(isinstance(Value, (tuple, list, frozenset, set))):
				Items = [value_identity(Item) for Item in Value]
				return (type(Value).__name__, sorted(Items, key=repr) if isinstance(Value, (set, frozenset)) else Items)
			if(isinstance(Value, dict)):
				return ("dict", sorted(((value_identity(Key), value_identity(Item)) for Key, Item in Value.items()), key=repr))
			raise TypeError("not static data")
		Values = {}
		for Name, Value in Namespace.items():
			if(not Name.isupper() or Name.startswith("_") or Name == "SCRIPT_DIR"):
				continue
			try:
				Values[Name] = value_identity(Value)
			except TypeError:
				continue
		return Values

	def register_frame(Frame, File):
		if(Frame.f_code.co_name != "<module>" or Path(Frame.f_code.co_filename).resolve() != File
			or Path(Frame.f_globals.get("__file__", "")).resolve() != File):
			raise ValueError("actual Python module frame does not match selected source path")
		Raw = current_source(File)
		Actual = prove_code(Frame.f_code, File, Raw)
		current_source(File)
		Binding = Frames.setdefault(File, {"frame_sha256": Actual, "namespaces": {}})
		if(Binding["frame_sha256"] != Actual):
			raise ValueError("different Python module frames for one selected source")
		Binding["namespaces"].setdefault(id(Frame.f_globals), {"namespace": Frame.f_globals, "code": Frame.f_code, "static": None})

	Frame = sys._getframe()
	while(Frame is not None):
		if(Frame.f_code is getattr(OriginalExecModule, "__code__", None)):
			DelegateReturns.add(id(Frame))
		FileName = Frame.f_globals.get("__file__")
		if(Frame.f_code.co_name == "<module>" and FileName):
			File = selected_path(FileName, Frame.f_globals.get("__name__", ""))
			if(File is not None):
				register_frame(Frame, File)
				Active[id(Frame)] = (File, Frame.f_globals)
		Frame = Frame.f_back
	for Name, Module in tuple(sys.modules.items()):
		FileName = getattr(Module, "__file__", None)
		if(FileName):
			File = selected_path(FileName, Name)
			if(File is not None and (File not in Frames or id(vars(Module)) not in Frames[File]["namespaces"]
				or Frames[File]["namespaces"][id(vars(Module))]["namespace"] is not vars(Module))):
				raise ValueError("Python dependency already loaded without an actual bound module frame; use a fresh Python process: " + Name)

	def bound_source_code(Loader, FullName):
		File = selected_path(Loader.get_filename(FullName), FullName)
		if(File is None):
			return OriginalGetCode(Loader, FullName)
		Raw = current_source(File)
		# Always delegate first, retaining an existing parent's actual loader ledger.
		# Its rejection propagates. A normal timestamp-valid stale pyc is rejected.
		Code = OriginalGetCode(Loader, FullName)
		prove_code(Code, File, Raw)
		current_source(File)
		return Code

	def bound_source_exec(Loader, Module):
		File = selected_path(Loader.get_filename(Module.__name__), Module.__name__)
		if(File is None):
			return OriginalExecModule(Loader, Module)
		PreviousProfile, Observed, Failures = sys.getprofile(), [], []
		def observe_actual_frame(Frame, Event, Argument):
			try:
				if(Frame.f_code.co_name == "<module>" and Frame.f_globals is vars(Module)):
					if(Event == "call"):
						register_frame(Frame, File)
						Observed.append(Frame.f_code)
					elif(Event == "return"):
						if(any(Frame.f_code is Code for Code in Observed)):
							Frames[File]["namespaces"][id(vars(Module))]["static"] = static_values(vars(Module))
				# Observe the entire delegate lifetime. A second exec must be proven,
				# and policy is captured at real module return before delegate edits.
			except BaseException as Failure:
				Failures.append(Failure)
				# Raising inside a CPython profile callback clears the installed
				# profile. Keep the failure and reject after the delegate finishes.
			if(PreviousProfile is not None):
				PreviousProfile(Frame, Event, Argument)
		sys.setprofile(observe_actual_frame)
		try:
			Result = OriginalExecModule(Loader, Module)
			if(Failures or sys.getprofile() is not observe_actual_frame):
				raise ValueError("Python loader delegate suppressed actual module-frame observation")
		finally:
			sys.setprofile(PreviousProfile)
		if(not Observed):
			raise ValueError("Python dependency did not execute an observed module frame: " + str(File))
		current_source(File)
		Baseline = Frames[File]["namespaces"][id(vars(Module))]["static"]
		if(Baseline is None or static_values(vars(Module)) != Baseline):
			raise ValueError("Python loader delegate changed policy after actual source module return")
		return Result

	def require_bindings(Executor=None):
		if(Executor is not None):
			from concurrent.futures import ThreadPoolExecutor
			if(type(Executor) is not ThreadPoolExecutor or Executor._max_workers != 4):
				raise ValueError("source path IO requires the existing four-worker inventory executor")
		if(ObservationFailures):
			raise ValueError("Python actual-frame or policy observation failed: " + str(ObservationFailures[0]))
		if(source_paths(Executor) != set(Sources)):
			raise ValueError("Python source closure changed; start a new Python process")
		RawSources = {File: current_source(File) for File in Sources}
		if(Executor is None):
			for Name, Module in tuple(sys.modules.items()):
				FileName = getattr(Module, "__file__", None)
				if(FileName):
					File = selected_path(FileName, Name)
					if(File is not None and (File not in Frames or id(vars(Module)) not in Frames[File]["namespaces"]
						or Frames[File]["namespaces"][id(vars(Module))]["namespace"] is not vars(Module))):
						raise ValueError("Python module lacks its actual source-bound execution frame: " + Name)
		else:
			# Sample sys.modules and __file__ on the original caller. Workers only
			# resolve those captured paths; frame/namespace/policy decisions stay here.
			Entries = []
			for Name, Module in tuple(sys.modules.items()):
				FileName = getattr(Module, "__file__", None)
				if(FileName):
					Entries.append((Name, Module, Path(FileName)))
			Resolved = resolve_current_paths([File for _, _, File in Entries], Executor)
			if(len(Resolved) != len(Entries)):
				raise ValueError("incomplete current Python module path resolution")
			for (Name, Module, _), File in zip(Entries, Resolved):
				File = selected_resolved_path(File, Name)
				if(File is not None and (File not in Frames or id(vars(Module)) not in Frames[File]["namespaces"]
					or Frames[File]["namespaces"][id(vars(Module))]["namespace"] is not vars(Module))):
					raise ValueError("Python module lacks its actual source-bound execution frame: " + Name)
		for File, Binding in Frames.items():
			for Namespace in Binding["namespaces"].values():
				if(Path(Namespace["namespace"].get("__file__", "")).resolve() != File
					or prove_code(Namespace["code"], File, RawSources[File]) != Binding["frame_sha256"]):
					raise ValueError("Python dependency actual frame or path binding changed")
				if(Namespace["static"] is not None and static_values(Namespace["namespace"]) != Namespace["static"]):
					raise ValueError("Python dependency static policy changed after source-bound execution: " + str(File))
		return {"source_sha256": {str(File): Digest for File, Digest in sorted(Sources.items())},
			"actual_frame_sha256": {str(File): Binding["frame_sha256"] for File, Binding in sorted(Frames.items())}}

	UncachedCurrentCodeHash = current_python_code_hash
	def bound_current_code_hash(FilePath):
		if(ObservationFailures):
			raise ValueError("Python actual-frame or policy observation failed: " + str(ObservationFailures[0]))
		File = Path(FilePath).resolve()
		if(File not in Frames):
			# Historical callers may compare an explicit separate source copy.
			# Fresh whole bytes feed the pure calculator; this is no loaded-frame proof.
			return UncachedCurrentCodeHash(FilePath)
		Raw = current_source(File)
		Binding = Frames[File]
		for Namespace in Binding["namespaces"].values():
			if(Path(Namespace["namespace"].get("__file__", "")).resolve() != File
				or prove_code(Namespace["code"], File, Raw) != Binding["frame_sha256"]):
				raise ValueError("Python dependency actual frame or path binding changed")
		current_source(File)
		return Binding["frame_sha256"]

	require_bindings.current_code_hash = bound_current_code_hash
	require_bindings.proof_counters = lambda: dict(Counters)

	importlib.machinery.SourceFileLoader.get_code = bound_source_code
	importlib.machinery.SourceFileLoader.exec_module = bound_source_exec
	if(Active or DelegateReturns):
		# These module calls began before the hook existed. Their actual frames
		# were checked above; seal static values at their real import completion.
		PreviousProfile = sys.getprofile()
		def observe_active_event(Frame, Event, Argument):
			if(Event == "call" and Frame.f_code.co_name == "<module>" and Frame.f_globals.get("__file__")):
				File = selected_path(Frame.f_globals["__file__"], Frame.f_globals.get("__name__", ""))
				if(File is not None):
					register_frame(Frame, File)
					Active[id(Frame)] = (File, Frame.f_globals)
			if(Event == "call" and Frame.f_code.co_name == "main"):
				for FrameId, (File, Namespace) in tuple(Active.items()):
					Binding = Frames[File]["namespaces"][id(Namespace)]
					if(Namespace.get("__name__") == "__main__" and Frame.f_globals is Namespace
						and any(Frame.f_code is Constant for Constant in Binding["code"].co_consts if isinstance(Constant, types.CodeType))):
						# Seal entry policy before main can serve/block/parse --help,
						# after actual current module code initialized its constants.
						Binding["static"] = static_values(Namespace)
						Active.pop(FrameId)
			if(Event == "return" and id(Frame) in Active):
				File, Namespace = Active.pop(id(Frame))
				Frames[File]["namespaces"][id(Namespace)]["static"] = static_values(Namespace)
			if(Event == "return" and id(Frame) in DelegateReturns):
				DelegateReturns.remove(id(Frame))
				for Binding in Frames.values():
					for Namespace in Binding["namespaces"].values():
						if(Namespace["static"] is not None and static_values(Namespace["namespace"]) != Namespace["static"]):
							raise ValueError("Python early loader delegate changed source module policy")
			if(not Active and not DelegateReturns and sys.getprofile() is observe_active_return):
				sys.setprofile(PreviousProfile)
		def observe_active_return(Frame, Event, Argument):
			try:
				observe_active_event(Frame, Event, Argument)
			except BaseException as Failure:
				ObservationFailures.append(Failure)
				Active.clear()
				DelegateReturns.clear()
				if(sys.getprofile() is observe_active_return):
					sys.setprofile(PreviousProfile)
			if(PreviousProfile is not None):
				PreviousProfile(Frame, Event, Argument)
		sys.setprofile(observe_active_return)
	return require_bindings


require_bound_python_sources = install_python_source_bindings()
current_python_code_hash = require_bound_python_sources.current_code_hash


DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE = 512
DEVELOPMENT_METADATA_PRODUCER_HEADER = "prelude\nimport Lean.Elab.Import\nimport Lean.Environment\nimport Lean.Data.Json.Parser\nimport Lean.Data.Json.Printer\nimport Lean.Data.Json.FromToJson\n"
DEVELOPMENT_METADATA_SESSION = DEVELOPMENT_METADATA_PRODUCER_HEADER + r'''open Lean

private def required (Value : Except String α) : IO α :=
  match Value with
  | .ok Result => pure Result
  | .error Message => throw (IO.userError Message)

private partial def name_json : Name → Json
  | .anonymous => Json.arr #[toJson "anonymous"]
  | .str Parent Value => Json.arr #[toJson "str", name_json Parent, toJson Value]
  | .num Parent Value => Json.arr #[toJson "num", name_json Parent, toJson Value]

private partial def json_name (Value : Json) : IO Name := do
  let Parts ← required Value.getArr?
  if Parts == #[toJson "anonymous"] then return .anonymous
  if Parts.size != 3 then throw (IO.userError "invalid Name constructor")
  let Kind ← required Parts[0]!.getStr?
  let Parent ← json_name Parts[1]!
  if Kind == "str" then return .str Parent (← required Parts[2]!.getStr?)
  if Kind == "num" then return .num Parent (← required Parts[2]!.getNat?)
  throw (IO.userError "invalid Name constructor tag")

private def request_names (Request : Json) (Kind : String) : IO (Array Name) := do
  if Kind != "resolution" && Kind != "metadata" then
    throw (IO.userError "invalid bounded Name request kind")
  let Limit := if Kind == "resolution" then 512 else 128
  let Values ← required (← required (Request.getObjVal? "names")).getArr?
  if Values.isEmpty || Values.size > Limit then
    throw (IO.userError "invalid bounded Name batch")
  Values.mapM json_name

private def resolve_names (Names : Array Name) : IO String := do
  let mut Modules : Array Json := #[]
  for Name in Names do
    let File ← findOLean Name
    let mut Artifacts : Array Json := #[]
    for Path in #[File, System.FilePath.mk (File.toString ++ ".server"),
        System.FilePath.mk (File.toString ++ ".private"), File.withExtension "ir"] do
      Artifacts := Artifacts.push (Json.mkObj [("path", toJson Path.toString),
        ("exists", toJson (← Path.pathExists))])
    Modules := Modules.push (Json.mkObj [("module", toJson Name.toString),
      ("name", name_json Name), ("olean", toJson File.toString), ("artifacts", Json.arr Artifacts)])
  return (Json.arr Modules).compress

-- The noinline collector returns only a serialized heap String and region handles.
-- No ModuleData, Name or Json reference into a loaded region escapes this frame.
@[noinline] private def collect_names (Names : Array Name) : IO (String × Array CompactedRegion) := do
  let mut Regions : Array CompactedRegion := #[]
  let mut Modules : Array Json := #[]
  for Name in Names do
    let File ← findOLean Name
    let mut Parts := #[File]
    let Server := System.FilePath.mk (File.toString ++ ".server")
    if ← Server.pathExists then
      Parts := Parts.push Server
      let Private := System.FilePath.mk (File.toString ++ ".private")
      if ← Private.pathExists then Parts := Parts.push Private
    let Loaded ← readModuleDataParts Parts
    let some (PublicData, _) := Loaded[0]? | throw (IO.userError "missing main module data")
    let MainIndex := if PublicData.isModule then 2 else 0
    let some (Data, _) := Loaded[MainIndex]? | throw (IO.userError "missing private module data")
    for (_, Region) in Loaded do Regions := Regions.push Region
    let Interpreter := File.withExtension "ir"
    let HasInterpreter ← Interpreter.pathExists
    if HasInterpreter then
      let (_, Region) ← readModuleData Interpreter
      Regions := Regions.push Region
    else if Data.isModule then throw (IO.userError "missing IR module data")
    let Imports := Data.imports.map fun Dependency => name_json Dependency.module
    let Kinds := Data.imports.map fun Dependency => Json.mkObj [
      ("name", name_json Dependency.module), ("import_all", toJson Dependency.importAll),
      ("is_exported", toJson Dependency.isExported), ("is_meta", toJson Dependency.isMeta)]
    Modules := Modules.push (Json.mkObj [("module", toJson Name.toString),
      ("name", name_json Name), ("olean", toJson File.toString), ("imports", Json.arr Imports),
      ("import_kinds", Json.arr Kinds), ("parts", toJson (Parts.map fun Part => Part.toString)),
      ("is_module", toJson PublicData.isModule), ("ir_required", toJson Data.isModule),
      ("ir", if HasInterpreter then toJson Interpreter.toString else Json.null)])
  return ((Json.arr Modules).compress, Regions)

private unsafe def read_names (Names : Array Name) : IO (String × Nat) := do
  let (Serialized, Regions) ← collect_names Names
  let Count := Regions.size
  -- Each read creates separate region handles. Free in reverse dependency order
  -- only after the collector's borrowed metadata and JSON references have died.
  for Region in Regions.reverse do Region.free
  return (Serialized, Count)

private unsafe def inventory_bundle (Request : Json) : IO (String × Nat) := do
  let NameValues ← required (← required (Request.getObjVal? "names")).getArr?
  let ReadValues ← required (← required (Request.getObjVal? "read_names")).getArr?
  if NameValues.isEmpty || NameValues.size > 512 || ReadValues.size > NameValues.size then
    throw (IO.userError "invalid inventory bundle size")
  let Names ← NameValues.mapM json_name
  let ReadNames ← ReadValues.mapM json_name
  let mut Unique : Array Name := #[]
  for Name in Names do
    if Unique.contains Name then throw (IO.userError "duplicate inventory bundle Name")
    Unique := Unique.push Name
  if Names.filter (fun Name => ReadNames.contains Name) != ReadNames then
    throw (IO.userError "foreign, duplicate or reordered inventory bundle read Name")
  let Expected ← required (Request.getObjVal? "expected")
  let Epoch ← required (← required (Request.getObjVal? "epoch")).getStr?
  let Before ← required (Json.parse (← resolve_names Names))
  if Before != Expected then
    throw (IO.userError "bundle current resolution differs before metadata")
  let mut Metadata : Array Json := #[]
  let mut Chunks : Array Json := #[]
  let mut Offset := 0
  let mut Total := 0
  while Offset < ReadNames.size do
    let Stop := min (Offset + 128) ReadNames.size
    let Group := ReadNames.extract Offset Stop
    let (Serialized, Count) ← read_names Group
    -- read_names has freed every region before this next owned-JSON parse.
    let Rows ← required (← required (Json.parse Serialized)).getArr?
    if Rows.size != Group.size || Count > 4 * Group.size then
      throw (IO.userError "incomplete bounded inventory bundle chunk")
    Metadata := Metadata ++ Rows
    Chunks := Chunks.push (Json.mkObj [("names", Json.arr (Group.map name_json)),
      ("regions", toJson Count), ("regions_released", toJson Count)])
    Total := Total + Count
    Offset := Stop
  let After ← required (Json.parse (← resolve_names Names))
  if After != Before then
    throw (IO.userError "bundle current resolution changed after metadata")
  let mut Prefetch : Array Name := #[]
  for Row in Metadata do
    let Imports ← required (← required (Row.getObjVal? "imports")).getArr?
    for Value in Imports do
      let Name ← json_name Value
      if Prefetch.size < 512 && !Prefetch.contains Name then
        Prefetch := Prefetch.push Name
  let Next ← required (Json.parse (← resolve_names Prefetch))
  let Bundle := Json.mkObj [("schema", toJson "lean-development-inventory-bundle/v1"),
    ("epoch", toJson Epoch), ("before", Before), ("after", After),
    ("metadata", Json.arr Metadata), ("prefetch", Next), ("chunks", Json.arr Chunks)]
  return ((Json.arr #[Bundle]).compress, Total)

private def parse_header (Source : String) : IO String := do
  let (Header, _, Messages) ← Parser.parseHeader (Parser.mkInputContext Source "development-import-header")
  if Messages.hasErrors then throw (IO.userError "Lean import header parse failed")
  let Records := (Elab.headerToImports Header).map fun Dependency => Json.mkObj [
    ("module", toJson Dependency.module.toString), ("name", name_json Dependency.module),
    ("import_all", toJson Dependency.importAll), ("is_exported", toJson Dependency.isExported),
    ("is_meta", toJson Dependency.isMeta)]
  return (Json.arr Records).compress

private def respond (Id : Nat) (Kind : String) (Rows : String) (Regions : Nat) : IO Unit := do
  let Out ← IO.getStdout
  Out.putStrLn (Json.mkObj [("schema", toJson "lean-development-metadata-session/v1"),
    ("token", toJson SESSION_TOKEN), ("id", toJson Id), ("kind", toJson Kind),
    ("extensions", if Kind == "ready" then toJson (#["inventory_bundle/v1"] : Array String) else toJson (#[] : Array String)),
    ("rows_json", toJson Rows), ("regions", toJson Regions), ("regions_released", toJson Regions)]).compress
  Out.flush

unsafe def main : IO UInt32 := do
  let Input ← IO.getStdin
  respond 0 "ready" "[]" 0
  try
    repeat
      let Line ← Input.getLine
      if Line.isEmpty then throw (IO.userError "metadata session closed without completion")
      let Request ← required (Json.parse Line)
      let Token ← required (← required (Request.getObjVal? "token")).getStr?
      if Token != SESSION_TOKEN then throw (IO.userError "metadata session token mismatch")
      let Id ← required (← required (Request.getObjVal? "id")).getNat?
      let Kind ← required (← required (Request.getObjVal? "kind")).getStr?
      if Kind == "close" then
        respond Id Kind "[]" 0
        return 0
      if Kind == "header" then
        let Source ← required (← required (Request.getObjVal? "header")).getStr?
        respond Id Kind (← parse_header Source) 0
      else if Kind == "resolution" then
        respond Id Kind (← resolve_names (← request_names Request Kind)) 0
      else if Kind == "metadata" then
        let (Rows, Regions) ← read_names (← request_names Request Kind)
        respond Id Kind Rows Regions
      else if Kind == "inventory_bundle" then
        let (Rows, Regions) ← inventory_bundle Request
        respond Id Kind Rows Regions
      else throw (IO.userError "unknown metadata request kind")
    return 1
  catch Failure =>
    (← IO.getStderr).putStrLn ("metadata session failed: " ++ Failure.toString)
    return 1
'''


DEVELOPMENT_METADATA_BUNDLE_PROVIDER_LIMIT = 512
DEVELOPMENT_METADATA_BUNDLE_SCHEMA = "lean-development-inventory-bundle/v1"


def metadata_bundle_name_key(Value):
	Current, Seen = Value, set()
	while(Current != ["anonymous"]):
		if(not isinstance(Current, list) or len(Current) != 3 or id(Current) in Seen
			or Current[0] not in ("str", "num")
			or (Current[0] == "str" and not isinstance(Current[2], str))
			or (Current[0] == "num" and (type(Current[2]) is not int or Current[2] < 0))):
			raise ValueError("invalid bounded bundle Name constructor")
		Seen.add(id(Current))
		Current = Current[1]
	return json.dumps(Value, ensure_ascii=False, separators=(",", ":"))


def metadata_bundle_resolution_rows(Rows, Names):
	if(not isinstance(Rows, list) or len(Rows) != len(Names)):
		raise ValueError("incomplete bundle resolution rows")
	for Row, Name in zip(Rows, Names):
		if(not isinstance(Row, dict) or set(Row) != {"module", "name", "olean", "artifacts"}
			or Row["name"] != Name or not isinstance(Row["module"], str)
			or not isinstance(Row["olean"], str) or not Row["olean"]
			or not isinstance(Row["artifacts"], list) or len(Row["artifacts"]) != 4):
			raise ValueError("bundle resolution identity mismatch")
		Expected = [Row["olean"], Row["olean"] + ".server", Row["olean"] + ".private", str(Path(Row["olean"]).with_suffix(".ir"))]
		for Artifact, File in zip(Row["artifacts"], Expected):
			if(not isinstance(Artifact, dict) or set(Artifact) != {"path", "exists"}
				or Artifact["path"] != File or type(Artifact["exists"]) is not bool):
				raise ValueError("bundle four-part resolution differs")


def metadata_bundle_payload(Payload):
	if(not isinstance(Payload, dict) or set(Payload) != {"names", "read_names", "expected", "epoch"}
		or not isinstance(Payload["names"], list) or not 1 <= len(Payload["names"]) <= DEVELOPMENT_METADATA_BUNDLE_PROVIDER_LIMIT
		or not isinstance(Payload["read_names"], list) or len(Payload["read_names"]) > len(Payload["names"])
		or not isinstance(Payload["epoch"], str) or len(Payload["epoch"]) != 64
		or any(Value not in "0123456789abcdef" for Value in Payload["epoch"])):
		raise ValueError("invalid bounded inventory bundle payload")
	Keys = [metadata_bundle_name_key(Name) for Name in Payload["names"]]
	ReadKeys = [metadata_bundle_name_key(Name) for Name in Payload["read_names"]]
	if(len(set(Keys)) != len(Keys) or len(set(ReadKeys)) != len(ReadKeys)
		or ReadKeys != [Key for Key in Keys if Key in set(ReadKeys)]):
		raise ValueError("bundle duplicate, foreign or reordered read Name")
	metadata_bundle_resolution_rows(Payload["expected"], Payload["names"])


def metadata_bundle_response(Payload, Rows, Regions):
	metadata_bundle_payload(Payload)
	if(not isinstance(Rows, list) or len(Rows) != 1 or not isinstance(Rows[0], dict)
		or set(Rows[0]) != {"schema", "epoch", "before", "after", "metadata", "prefetch", "chunks"}):
		raise ValueError("incomplete inventory bundle response")
	Bundle = Rows[0]
	if(Bundle["schema"] != DEVELOPMENT_METADATA_BUNDLE_SCHEMA or Bundle["epoch"] != Payload["epoch"]):
		raise ValueError("inventory bundle epoch identity mismatch")
	metadata_bundle_resolution_rows(Bundle["before"], Payload["names"])
	metadata_bundle_resolution_rows(Bundle["after"], Payload["names"])
	if(Bundle["before"] != Payload["expected"] or Bundle["after"] != Payload["expected"]):
		raise ValueError("current provider resolution changed inside inventory bundle")
	Metadata, ReadNames, Chunks = Bundle["metadata"], Payload["read_names"], Bundle["chunks"]
	if(not isinstance(Metadata, list) or len(Metadata) != len(ReadNames) or not isinstance(Chunks, list)
		or len(Chunks) != (len(ReadNames) + 127) // 128):
		raise ValueError("incomplete inventory bundle metadata/chunks")
	ExpectedPrefetch, PrefetchKeys = [], set()
	ExpectedFields = {"module", "name", "olean", "imports", "import_kinds", "parts", "is_module", "ir_required", "ir"}
	ExpectedByName = {metadata_bundle_name_key(Row["name"]): Row for Row in Payload["expected"]}
	for Module, Name in zip(Metadata, ReadNames):
		if(not isinstance(Module, dict) or set(Module) != ExpectedFields or Module["name"] != Name
			or not isinstance(Module["imports"], list) or not isinstance(Module["parts"], list)
			or not 1 <= len(Module["parts"]) <= 3 or any(not isinstance(Part, str) for Part in Module["parts"])
			or not (Module["ir"] is None or isinstance(Module["ir"], str))):
			raise ValueError("inventory bundle metadata Name/parts mismatch")
		Resolution = ExpectedByName[metadata_bundle_name_key(Name)]
		Artifacts = Resolution["artifacts"]
		Parts = [Artifacts[0]["path"]]
		if(Artifacts[1]["exists"]):
			Parts.append(Artifacts[1]["path"])
			if(Artifacts[2]["exists"]):
				Parts.append(Artifacts[2]["path"])
		Interpreter = Artifacts[3]["path"] if Artifacts[3]["exists"] else None
		Kinds = Module["import_kinds"]
		if(Module["module"] != Resolution["module"] or Module["olean"] != Resolution["olean"]
			or Module["parts"] != Parts or Module["ir"] != Interpreter
			or type(Module["is_module"]) is not bool or type(Module["ir_required"]) is not bool
			or (Module["is_module"] and len(Parts) != 3) or (Module["ir_required"] and Interpreter is None)
			or not isinstance(Kinds, list) or len(Kinds) != len(Module["imports"])):
			raise ValueError("inventory bundle full module/IR/import fields differ")
		for Imported, Kind in zip(Module["imports"], Kinds):
			if(not isinstance(Kind, dict) or set(Kind) != {"name", "import_all", "is_exported", "is_meta"}
				or Kind["name"] != Imported or any(type(Kind[Flag]) is not bool for Flag in ("import_all", "is_exported", "is_meta"))):
				raise ValueError("inventory bundle import kind flags differ")
		for Imported in Module["imports"]:
			Key = metadata_bundle_name_key(Imported)
			if(Key not in PrefetchKeys and len(ExpectedPrefetch) < DEVELOPMENT_METADATA_BUNDLE_PROVIDER_LIMIT):
				PrefetchKeys.add(Key)
				ExpectedPrefetch.append(Imported)
	Total = 0
	for Index, Chunk in enumerate(Chunks):
		Start = Index * 128
		Names = ReadNames[Start:Start + 128]
		Consumed = sum(len(Module["parts"]) + (Module["ir"] is not None) for Module in Metadata[Start:Start + 128])
		if(not isinstance(Chunk, dict) or set(Chunk) != {"names", "regions", "regions_released"}
			or Chunk["names"] != Names or type(Chunk["regions"]) is not int
			or type(Chunk["regions_released"]) is not int
			or Chunk["regions"] != Consumed or Chunk["regions_released"] != Consumed
			or not 0 <= Consumed <= 4 * len(Names) <= 512):
			raise ValueError("inventory bundle chunk region release mismatch")
		Total += Consumed
	if(type(Regions) is not int or Regions != Total or not 0 <= Total <= 2048):
		raise ValueError("inventory bundle aggregate region mismatch")
	metadata_bundle_resolution_rows(Bundle["prefetch"], ExpectedPrefetch)
	ByName = {metadata_bundle_name_key(Row["name"]): Row for Row in Bundle["after"]}
	for Row in Bundle["prefetch"]:
		Prior = ByName.get(metadata_bundle_name_key(Row["name"]))
		if(Prior is not None and Row != Prior):
			raise ValueError("bundle dependency resolution changed after metadata")
	return Bundle

class DevelopmentMetadataTransport:
	"""One bounded metadata session; complete evidence never implies kernel checking."""
	def __init__(self, Runtime, Directory):
		import queue
		self.Runtime, self.Directory = Runtime, Path(Directory)
		self.Directory.mkdir(parents=True, exist_ok=False)
		self.Token, self.Counter = uuid.uuid4().hex, 0
		self.Script = self.Directory / "MetadataSession.lean"
		self.ScriptBytes = DEVELOPMENT_METADATA_SESSION.replace("SESSION_TOKEN", json.dumps(self.Token)).encode("utf-8")
		self.Script.write_bytes(self.ScriptBytes)
		self.Queue, self.Process, self.Reader = queue.Queue(), None, None
		self.WireEOF, self.WireEOFReached, self.WireFailure = object(), False, None
		self.Closed, self.Healthy = False, True
		self.InventoryBundleVersion = None
		self.BaseCommand, self.RootPath = list(Runtime.Command), Path(Runtime.Root).resolve()
		self.Command = self.BaseCommand + ["-j1", "--run", tool_path(self.Script, Runtime.Command)]
		self.EnvironmentHash = hash_json(Runtime.command_env())
		self.Started = time.monotonic()
		self.JobPath = self.Directory / "session.job.json"
		self.OutputPath, self.ErrorPath = self.Directory / "session.stdout.log", self.Directory / "session.stderr.log"
		self.Record = {"schema": "development-metadata-session-job/v1", "scope": "development metadata IO; not strict verification or new kernel execution per request",
			"job_id": self.Token, "command": self.Command, "cwd": str(Runtime.Root), "started_at": now_iso(), "status": "not_started", "exit_code": None,
			"job_record": str(self.JobPath), "stdout_log": str(self.OutputPath), "stderr_log": str(self.ErrorPath),
			"source_path": str(self.Script), "source_sha256": hash_bytes(self.ScriptBytes), "batch_limit": 128, "resolution_batch_limit": DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE, "requests": 0,
			"stdout_eof": False, "wire_completed": False}

	def require_current(self, SourcePathExecutor=None):
		if(SourcePathExecutor is None):
			require_bound_python_sources()
		else:
			require_bound_python_sources(SourcePathExecutor)
		if(self.Script.read_bytes() != self.ScriptBytes or hash_json(self.Runtime.command_env()) != self.EnvironmentHash
			or list(self.Runtime.Command) != self.BaseCommand or Path(self.Runtime.Root).resolve() != self.RootPath):
			raise ValueError("metadata session source or command environment changed")

	def start(self, CheckDeadline):
		import threading
		if(self.Process is not None):
			return
		self.require_current()
		CheckDeadline()
		self.Output = self.OutputPath.open("wb")
		self.Error = self.ErrorPath.open("wb")
		try:
			self.Process = subprocess.Popen(self.Command, cwd=self.Runtime.Root, env=self.Runtime.command_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.Error, start_new_session=os.name == "posix", **background_options())
			self.Record.update(status="running", pid=self.Process.pid, process_identity=process_identity(self.Process.pid))
			write_json(self.JobPath, self.Record)
			def read_responses():
				SawClose, Failed = False, False
				try:
					while(True):
						Line = self.Process.stdout.readline((16 << 20) + 1)
						if(not Line):
							self.WireEOFReached = True
							self.Queue.put(self.WireEOF)
							break
						self.Output.write(Line)
						self.Output.flush()
						# Once a protocol error is observed, retain every later raw byte
						# through EOF without parsing or queueing unbounded invalid tails.
						if(Failed):
							continue
						try:
							if(len(Line) > 16 << 20 or not Line.endswith(b"\n")):
								raise ValueError("metadata session response exceeded its framing limit")
							if(SawClose):
								raise ValueError("metadata session emitted unexpected output after its close response")
							Response = json.loads(Line.decode("utf-8"))
							self.Queue.put(Response)
							SawClose = isinstance(Response, dict) and Response.get("kind") == "close"
						except (ValueError, RecursionError) as Failure:
							self.WireFailure, Failed = Failure, True
							self.Queue.put(Failure)
				except (OSError, ValueError) as Failure:
					self.WireFailure = Failure
					self.Queue.put(Failure)
			self.Reader = threading.Thread(target=read_responses, daemon=True)
			self.Reader.start()
			_, Ready = self.receive(0, "ready", CheckDeadline)
			self.InventoryBundleVersion = "v1" if Ready.get("extensions") == ["inventory_bundle/v1"] else None
			if(self.InventoryBundleVersion is not None):
				self.Record["inventory_bundle_version"] = self.InventoryBundleVersion
		except BaseException:
			self.Healthy = False
			self.abort()
			raise

	def receive(self, Id, Kind, CheckDeadline):
		import queue
		try:
			Response = self.Queue.get(timeout=CheckDeadline())
		except queue.Empty as Failure:
			raise ValueError("metadata session exceeded its action timeout") from Failure
		CheckDeadline()
		if(Response is self.WireEOF):
			raise ValueError("metadata session closed output before the expected response")
		if(isinstance(Response, BaseException)):
			raise ValueError(str(Response)) from Response
		if(not isinstance(Response, dict) or Response.get("schema") != "lean-development-metadata-session/v1"
			or Response.get("token") != self.Token or type(Response.get("id")) is not int or Response["id"] != Id or Response.get("kind") != Kind
			or not isinstance(Response.get("rows_json"), str) or type(Response.get("regions")) is not int or type(Response.get("regions_released")) is not int
			or not 0 <= Response["regions"] <= (2048 if Kind == "inventory_bundle" else 512) or Response["regions_released"] != Response["regions"]):
			raise ValueError("invalid metadata session response binding or region completion")
		if("extensions" in Response and Response["extensions"] not in ([[], ["inventory_bundle/v1"]] if Kind == "ready" else [[]])):
			raise ValueError("invalid metadata session extension negotiation")
		Rows = json.loads(Response["rows_json"])
		if(not isinstance(Rows, list) or (Kind not in ("metadata", "inventory_bundle") and Response["regions"] != 0)):
			raise ValueError("invalid metadata session row/region shape")
		if(Kind in ("ready", "close") and Rows):
			raise ValueError("metadata session bootstrap or close returned unexpected rows")
		return Rows, Response

	def request(self, Kind, Payload, CheckDeadline, SourcePathExecutor=None):
		import threading
		if(self.Closed or not self.Healthy):
			raise ValueError("metadata session is not eligible for further requests")
		if(Kind == "inventory_bundle"):
			metadata_bundle_payload(Payload)
		elif(Kind not in ("header", "resolution", "metadata", "close") or not isinstance(Payload, dict)
			or set(Payload) != ({"header"} if Kind == "header" else {"names"} if Kind in ("resolution", "metadata") else set())
			or (Kind == "header" and not isinstance(Payload["header"], str))):
			raise ValueError("invalid metadata session request shape")
		if(Kind in ("resolution", "metadata") and (not isinstance(Payload.get("names"), list) or not 1 <= len(Payload["names"]) <= (DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE if Kind == "resolution" else 128))):
			raise ValueError("metadata session request exceeds its bounded Name batch")
		self.start(CheckDeadline)
		if(Kind == "inventory_bundle" and self.InventoryBundleVersion != "v1"):
			self.Healthy = False
			self.abort()
			raise ValueError("inventory bundle was not negotiated by the bound compiler")
		if(SourcePathExecutor is None):
			self.require_current()
		else:
			self.require_current(SourcePathExecutor)
		self.Counter += 1
		Request = {"token": self.Token, "id": self.Counter, "kind": Kind, **Payload}
		Raw = (json.dumps(Request, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
		if(len(Raw) > 16 << 20):
			raise ValueError("metadata session request exceeded its framing limit")
		RequestPath = self.Directory / (str(self.Counter) + ".request.json")
		RequestPath.write_bytes(Raw)
		Started, StartedAt = time.monotonic(), now_iso()
		try:
			CheckDeadline()
			WriteDone, WriteFailures = threading.Event(), []
			def write_request():
				try:
					self.Process.stdin.write(Raw)
					self.Process.stdin.flush()
				except (OSError, ValueError) as Failure:
					WriteFailures.append(Failure)
				finally:
					WriteDone.set()
			Writer = threading.Thread(target=write_request, daemon=True)
			Writer.start()
			if(not WriteDone.wait(CheckDeadline())):
				raise ValueError("metadata session request write exceeded its action timeout")
			if(WriteFailures):
				raise ValueError(str(WriteFailures[0])) from WriteFailures[0]
			Rows, Response = self.receive(self.Counter, Kind, CheckDeadline)
			if(SourcePathExecutor is None):
				self.require_current()
			else:
				self.require_current(SourcePathExecutor)
			if(Kind == "inventory_bundle"):
				metadata_bundle_response(Payload, Rows, Response["regions"])
			if(Kind in ("resolution", "metadata") and len(Rows) != len(Payload["names"])):
				raise ValueError("metadata session returned incomplete bounded rows")
			if(Kind == "metadata" and Response["regions"] > 4 * len(Payload["names"])):
				raise ValueError("metadata session exceeded its per-request region bound")
			if(Kind == "metadata" and (any(not isinstance(Row, dict) or not isinstance(Row.get("parts"), list) for Row in Rows)
				or Response["regions"] != sum(len(Row["parts"]) + (Row.get("ir") is not None) for Row in Rows))):
				raise ValueError("metadata session region release count disagrees with consumed parts")
			OutputPath = self.Directory / (str(self.Counter) + ".response.json")
			write_json(OutputPath, Response)
			Result = {"status": "passed", "exit_code": 0, "backend": "development-persistent-metadata", "scope": self.Record["scope"], "session_job_record": str(self.JobPath),
				"request_id": self.Counter, "kind": Kind, "request_sha256": hash_bytes(Raw), "response_sha256": sha256_file(OutputPath),
				"pid": self.Process.pid, "process_identity": self.Record["process_identity"], "regions": Response["regions"], "regions_released": Response["regions_released"],
				"started_at": StartedAt, "finished_at": now_iso(), "elapsed_seconds": time.monotonic() - Started, "response_file": str(OutputPath)}
			if(Kind == "inventory_bundle"):
				Bundle = Rows[0]
				Result["inventory_bundle"] = {"schema": DEVELOPMENT_METADATA_BUNDLE_SCHEMA,
					"epoch": Payload["epoch"], "provider_count": len(Payload["names"]),
					"metadata_provider_count": len(Payload["read_names"]), "chunk_count": len(Bundle["chunks"]),
					"prefetch_provider_count": len(Bundle["prefetch"]), "one_wire_request_one_response": True}
			self.Record["requests"] += 1
			write_json(self.Directory / (str(self.Counter) + ".request-result.json"), Result)
			return Rows, Result
		except BaseException:
			self.Healthy = False
			self.abort()
			raise

	def finish(self, CheckDeadline):
		if(self.Closed):
			if(not self.Healthy or self.Record["status"] != "passed"):
				raise ValueError("metadata session closed without successful completion")
			CheckDeadline()
			return
		try:
			self.request("close", {}, CheckDeadline)
			Code = self.Process.wait(timeout=CheckDeadline())
			CheckDeadline()
			if(Code != 0):
				raise ValueError("metadata session did not exit successfully")
			self.close_streams(CheckDeadline)
			self.require_wire_completion(CheckDeadline)
			self.require_current()
			CheckDeadline()
			self.Record.update(status="passed", exit_code=Code)
			write_json(self.JobPath, self.Record)
			CheckDeadline()
		except BaseException:
			self.Healthy = False
			self.abort()
			raise

	def require_wire_completion(self, CheckDeadline):
		import queue
		CheckDeadline()
		if(self.Reader is None or self.Reader.is_alive() or not self.WireEOFReached):
			raise ValueError("metadata session output ended without confirmed complete EOF")
		if(self.WireFailure is not None):
			raise ValueError("metadata session output protocol failed: " + str(self.WireFailure)) from self.WireFailure
		EOFCount = 0
		while(True):
			CheckDeadline()
			try:
				Event = self.Queue.get_nowait()
			except queue.Empty:
				break
			if(Event is not self.WireEOF):
				raise ValueError("metadata session left an unexpected terminal response or error")
			EOFCount += 1
		if(EOFCount != 1):
			raise ValueError("metadata session did not consume exactly one terminal EOF")
		self.Record.update(wire_completed=True, reader_drained=True, terminal_events_consumed=1)
		CheckDeadline()

	def close_streams(self, CheckDeadline=None):
		if(self.Reader is not None):
			self.Reader.join(timeout=CheckDeadline() if CheckDeadline else 2)
			if(CheckDeadline):
				CheckDeadline()
			if(self.Reader.is_alive()):
				if(CheckDeadline):
					raise ValueError("metadata session reader did not drain within its action deadline")
				# A pipe can remain held after the main process exits. Never block
				# Stream.close on the live reader's buffer lock or label it drained.
				self.Closed = True
				self.Record.update(status="failed", cleanup="reader_drain_unconfirmed", reader_stopped=False, reader_drained=False, wire_completed=False,
					finished_at=now_iso(), elapsed_seconds=time.monotonic() - self.Started)
				write_json(self.JobPath, self.Record)
				return
		for Stream in (getattr(self, "Output", None), getattr(self, "Error", None), self.Process.stdin if self.Process else None, self.Process.stdout if self.Process else None):
			if(Stream is not None):
				Stream.close()
			if(CheckDeadline):
				CheckDeadline()
		self.Closed = True
		self.Record.update(reader_stopped=True, reader_drained=False, stdout_eof=self.WireEOFReached,
			wire_error=str(self.WireFailure) if self.WireFailure is not None else None,
			finished_at=now_iso(), elapsed_seconds=time.monotonic() - self.Started)
		for Kind, File in (("stdout", self.OutputPath), ("stderr", self.ErrorPath)):
			if(File.is_file()):
				self.Record[Kind + "_bytes"] = File.stat().st_size
				self.Record[Kind + "_sha256"] = sha256_file(File)
			if(CheckDeadline):
				CheckDeadline()
		write_json(self.JobPath, self.Record)
		if(CheckDeadline):
			CheckDeadline()

	def abort(self):
		if(self.Closed):
			if(not self.Healthy):
				self.Record.update(status="failed", reader_drained=False, wire_completed=False)
				write_json(self.JobPath, self.Record)
			return
		self.Healthy = False
		if(self.Process is not None and self.Process.poll() is None):
			if(os.name == "posix"):
				try:
					os.killpg(self.Process.pid, signal.SIGKILL)
				except ProcessLookupError:
					pass
			elif(os.name == "nt"):
				subprocess.run(["taskkill", "/PID", str(self.Process.pid), "/T", "/F"], capture_output=True, timeout=10, **background_options())
			self.Process.wait(timeout=5)
		self.Record.update(status="failed", exit_code=self.Process.returncode if self.Process else None, cleanup="owned_process_stopped", wire_completed=False, reader_drained=False)
		self.close_streams()


class ArtifactHashCache:
	"""Disposable acceleration for editor feedback on a trusted local filesystem."""
	def __init__(self):
		self.Entries = {}

	def digest(self, FilePath):
		FilePath = Path(FilePath)
		Stat = FilePath.stat()
		Identity = (Stat.st_dev, Stat.st_ino, Stat.st_size, Stat.st_mtime_ns, Stat.st_ctime_ns)
		Previous = self.Entries.get(str(FilePath))
		if(Previous and Previous[0] == Identity):
			return Previous[1]
		Digest = sha256_file(FilePath)
		After = FilePath.stat()
		if(Identity != (After.st_dev, After.st_ino, After.st_size, After.st_mtime_ns, After.st_ctime_ns)):
			raise OSError("artifact changed while hashing: " + str(FilePath))
		self.Entries[str(FilePath)] = (Identity, Digest)
		return Digest


def write_json(PathName, Data):
	PathName = Path(PathName)
	PathName.parent.mkdir(parents=True, exist_ok=True)
	Temporary = PathName.with_name(PathName.name + "." + uuid.uuid4().hex + ".tmp")
	try:
		Temporary.write_text(json.dumps(Data, ensure_ascii=False, indent="\t") + "\n", encoding="utf-8")
		os.replace(Temporary, PathName)
	finally:
		Temporary.unlink(missing_ok=True)


def host_path(PathName):
	Text = str(PathName)
	if(os.name != "nt" and re.match(r"^[a-zA-Z]:[\\/]", Text)):
		return Path("/mnt" / Path(Text[0].lower()) / Text[3:].replace("\\", "/"))
	return Path(Text)


def executable_path(Name):
	Found = shutil.which(Name)
	return str(Path(Found).absolute()) if Found else Name


def background_options(Platform=None):
	"""Native Windows background commands must not create console windows."""
	Platform = os.name if Platform is None else Platform
	return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if Platform == "nt" else {}


def windows_executable(Command):
	try:
		return Path(Command[0]).resolve().suffix.lower() == ".exe"
	except OSError:
		return str(Command[0]).lower().endswith(".exe")


def tool_path(PathName, Command):
	PathName = Path(PathName).resolve()
	if(os.name != "nt" and windows_executable(Command)):
		Result = subprocess.run(["wslpath", "-w", str(PathName)], capture_output=True, text=True, timeout=10)
		if(Result.returncode != 0):
			raise OSError(Result.stderr.strip())
		return Result.stdout.strip()
	return str(PathName)


def process_identity(ProcessId):
	if(os.name == "posix" and Path("/proc").is_dir()):
		try:
			Fields = (Path("/proc") / str(ProcessId) / "stat").read_text().rsplit(")", 1)[1].split()
			if(Fields[0] == "Z"):
				return None
			return "linux:" + Fields[19]
		except (OSError, IndexError):
			return None
	if(os.name == "nt"):
		import ctypes
		from ctypes import wintypes
		Kernel = ctypes.windll.kernel32
		Kernel.OpenProcess.restype = wintypes.HANDLE
		Handle = Kernel.OpenProcess(0x1000, False, ProcessId)
		if(not Handle):
			return None
		try:
			Times = [wintypes.FILETIME() for _ in range(4)]
			if(Kernel.GetProcessTimes(Handle, *(ctypes.byref(Item) for Item in Times))):
				return "windows:" + str((Times[0].dwHighDateTime << 32) | Times[0].dwLowDateTime)
		finally:
			Kernel.CloseHandle(Handle)
	return "unknown"


def mask_lean_source(Text):
	"""Preserve positions while masking nested comments and literal contents.
	This is a location aid, not an extensible Lean parser or axiom checker.
	"""
	Masked = list(Text)
	Index = 0
	Size = len(Text)
	while(Index < Size):
		End = Index
		if(Text.startswith("--", Index)):
			End = Text.find("\n", Index)
			End = Size if End < 0 else End
		elif(Text.startswith("/-", Index)):
			Depth = 1
			End = Index + 2
			while(End < Size and Depth):
				if(Text.startswith("/-", End)):
					Depth += 1
					End += 2
				elif(Text.startswith("-/", End)):
					Depth -= 1
					End += 2
				else:
					End += 1
		elif(Text[Index] == "«"):
			End = Text.find("»", Index + 1)
			End = Size if End < 0 else End + 1
		else:
			Raw = RAW_STRING_PREFIX_PATTERN.match(Text, Index) if Text[Index] == "r" else None
			if(Raw):
				Closing = '"' + (Raw.group(1) or "")
				End = Text.find(Closing, Index + len(Raw.group(0)))
				End = Size if End < 0 else End + len(Closing)
			elif(Text[Index] == '"'):
				End = Index + 1
				while(End < Size):
					if(Text[End] == "\\"):
						End += 2
					elif(Text[End] == '"'):
						End += 1
						break
					else:
						End += 1
		if(End > Index):
			for Position in range(Index, min(End, Size)):
				if(Masked[Position] not in "\r\n"):
					Masked[Position] = " "
			Index = End
		else:
			Index += 1
	return "".join(Masked)


def scan_file(PathName, Whitelist):
	Code = mask_lean_source(Path(PathName).read_text(encoding="utf-8-sig", errors="replace"))
	Hits = []
	for Match in re.finditer(r"\b(sorry|admit|axiom)\b", Code):
		Kind = Match.group(1)
		if(Kind in Whitelist):
			continue
		if(Kind == "axiom"):
			Name = re.match(r"\s+([\w.']+)", Code[Match.end():])
			if(Name and Name.group(1) in Whitelist):
				continue
		Hits.append({"file": str(PathName), "line": Code.count("\n", 0, Match.start()) + 1, "kind": Kind})
	return Hits


def source_snapshot(Root, Excluded=()):
	Root = Path(Root).resolve()
	Excluded = [Path(Item).resolve() for Item in Excluded]
	Files = {}
	for Directory, Subdirs, Names in os.walk(Root):
		Subdirs[:] = sorted(Name for Name in Subdirs if Name not in (".git", ".lake", ".lean-verify", "__pycache__") and not any((Path(Directory) / Name).resolve().is_relative_to(Item) for Item in Excluded))
		for Name in sorted(Names):
			if(Name.endswith(".lean") or Name in ("lean-toolchain", "lake-manifest.json", "lakefile.toml", "lakefile")):
				FilePath = Path(Directory) / Name
				Files[str(FilePath.relative_to(Root))] = sha256_file(FilePath)
	return Files


def bound_input_changes(Root, Contract):
	"""Optional exact-contract bindings for source prose and non-Lean target lists."""
	Bindings = Contract.get("input_file_hashes", {})
	if(not isinstance(Bindings, dict)):
		raise ValueError("contract input_file_hashes must map actual paths to SHA-256 values")
	Changed = []
	for Name, Digest in Bindings.items():
		if(not isinstance(Name, str) or not Name or not isinstance(Digest, str) or not re.fullmatch(r"[a-f0-9]{64}", Digest)):
			raise ValueError("invalid exact-contract input file binding")
		FilePath = (Path(Root) / Name).resolve()
		if(not FilePath.is_file() or sha256_file(FilePath) != Digest):
			Changed.append("contract_input:" + Name)
	return Changed


def result_status(Result):
	if(Result.get("status")):
		return Result["status"]
	Code = Result.get("exit_code")
	return "passed" if Code == 0 else "failed" if Code is not None else "unknown"


def aggregate_results(Results):
	Statuses = [result_status(Result) for Result in Results]
	if(not Statuses):
		return {"status": "not_run", "exit_code": None}
	if(all(Status == "passed" for Status in Statuses)):
		return {"status": "passed", "exit_code": 0}
	for Status in ("failed", "timeout", "unavailable", "missing", "stale", "conflict", "unknown", "not_run"):
		if(Status in Statuses):
			Codes = [Result.get("exit_code") for Result in Results if Result.get("exit_code") not in (None, 0)]
			return {"status": Status, "exit_code": Codes[0] if Codes else None}
	return {"status": "unknown", "exit_code": None}


def run(Command, Cwd, timeout=3600, log_dir=None, Env=None, InputText=None):
	Command = [str(Item) for Item in Command]
	JobId = uuid.uuid4().hex
	LogDir = Path(log_dir) if log_dir else Path(Cwd) / ".lean-verify" / "logs"
	LogDir.mkdir(parents=True, exist_ok=True)
	OutputPath = LogDir / (JobId + ".stdout.log")
	ErrorPath = LogDir / (JobId + ".stderr.log")
	JobPath = LogDir / (JobId + ".job.json")
	Result = {"job_id": JobId, "command": Command, "cwd": str(Cwd), "status": "running", "exit_code": None, "started_at": now_iso(), "stdout_log": str(OutputPath), "stderr_log": str(ErrorPath), "job_record": str(JobPath)}
	Started = time.monotonic()
	write_json(JobPath, Result)
	with OutputPath.open("wb") as Output, ErrorPath.open("wb") as Error:
		try:
			Process = subprocess.Popen(Command, cwd=str(Cwd), stdout=Output, stderr=Error, stdin=subprocess.PIPE if InputText is not None else subprocess.DEVNULL, env=Env, start_new_session=os.name == "posix", **background_options())
			Result.update({"pid": Process.pid, "process_identity": process_identity(Process.pid)})
			write_json(JobPath, Result)
			try:
				Process.communicate(InputText.encode() if InputText is not None else None, timeout=timeout)
				Result.update(status="passed" if Process.returncode == 0 else "failed", exit_code=Process.returncode)
			except subprocess.TimeoutExpired:
				Result.update(status="timeout", reason=f"timeout after {timeout}s")
				if(os.name == "posix"):
					try:
						os.killpg(Process.pid, signal.SIGKILL)
					except ProcessLookupError:
						pass
				elif(os.name == "nt"):
					subprocess.run(["taskkill", "/PID", str(Process.pid), "/T", "/F"], capture_output=True, timeout=10, **background_options())
				try:
					Process.wait(timeout=5)
					Result["cleanup"] = "unconfirmed_windows_children" if os.name != "nt" and windows_executable(Command) else "process_group_stopped"
				except subprocess.TimeoutExpired:
					Result["cleanup"] = "unconfirmed"
		except (OSError, ValueError) as Failure:
			Result.update(status="unavailable", reason=str(Failure))
			Error.write((str(Failure) + "\n").encode())
	Result.update({"finished_at": now_iso(), "elapsed_seconds": round(time.monotonic() - Started, 6)})
	for StreamName, FilePath in (("stdout", OutputPath), ("stderr", ErrorPath)):
		Data = FilePath.read_bytes()
		Result[StreamName] = Data[-8000:].decode("utf-8", errors="replace")
		Result[StreamName + "_bytes"] = len(Data)
		Result[StreamName + "_sha256"] = hash_bytes(Data)
	write_json(JobPath, Result)
	return Result


def full_output(Result, StreamName="stdout"):
	LogPath = Result.get(StreamName + "_log")
	return Path(LogPath).read_text(encoding="utf-8", errors="replace") if LogPath else Result.get(StreamName, "")


class LeanRuntime:
	def __init__(self, Root, LogDir, Lean="lean", Lake="lake", Direct=False, SearchPaths=()):
		self.Root = Path(Root).resolve()
		self.LogDir = Path(LogDir).resolve()
		self.Lean = executable_path(Lean)
		self.Lake = executable_path(Lake)
		self.Direct = Direct
		self.Command = [self.Lean] if Direct else [self.Lake, "env", "lean"]
		self.SearchPaths = [Path(Item).resolve() for Item in SearchPaths]
		self.Environment = None

	def environment(self, CheckDeadline=None):
		if(CheckDeadline):
			CheckDeadline()
		if(self.Environment is not None):
			return self.Environment
		Versions = {}
		for Name, Command in (("lean", self.Command), ("lake", [self.Lake])):
			Result = run(Command + ["--version"], self.Root, timeout=min(30, CheckDeadline()) if CheckDeadline else 30, log_dir=self.LogDir)
			if(CheckDeadline):
				CheckDeadline()
			Versions[Name + "_version"] = full_output(Result).strip() if result_status(Result) == "passed" else None
			Versions[Name + "_status"] = result_status(Result)
		Prefix = run(self.Command + ["--print-prefix"], self.Root, timeout=min(30, CheckDeadline()) if CheckDeadline else 30, log_dir=self.LogDir)
		if(CheckDeadline):
			CheckDeadline()
		PrefixPath = host_path(full_output(Prefix).strip()) if result_status(Prefix) == "passed" else None
		BinaryHashes = named_hashes(PrefixPath, RUNTIME_BINARY_NAMES) if PrefixPath and PrefixPath.is_dir() else {}
		if(CheckDeadline):
			CheckDeadline()
		Configuration = named_hashes(self.Root, CONFIGURATION_NAMES)
		if(CheckDeadline):
			CheckDeadline()
		Versions.update({"lean_toolchain": (self.Root / "lean-toolchain").read_text(encoding="utf-8-sig").strip() if (self.Root / "lean-toolchain").is_file() else None, "configuration_hashes": Configuration, "binary_hashes": BinaryHashes, "prefix": str(PrefixPath) if PrefixPath else None, "mode": "direct" if self.Direct else "lake", "inherited_lean_path": os.environ.get("LEAN_PATH", ""), "inherited_lean_src_path": os.environ.get("LEAN_SRC_PATH", "")})
		Versions["sha256"] = hash_json(Versions)
		if(CheckDeadline):
			CheckDeadline()
		self.Environment = Versions
		return Versions

	def command_env(self, ExtraPaths=()):
		Paths = [Path(Item).resolve() for Item in ExtraPaths] + self.SearchPaths
		if(self.Direct):
			Paths += [self.Root, self.Root / ".lake" / "build" / "lib" / "lean"]
			Paths += sorted((self.Root / ".lake" / "packages").glob("*/.lake/build/lib/lean"))
		Separator = ";" if windows_executable(self.Command) or os.name == "nt" else ":"
		Values = [tool_path(Item, self.Command) for Item in Paths if Item.is_dir()]
		if(os.environ.get("LEAN_PATH")):
			Values.append(os.environ["LEAN_PATH"])
		Environment = dict(os.environ, LEAN_PATH=Separator.join(Values))
		if(os.name != "nt" and windows_executable(self.Command)):
			Parts = [Item for Item in Environment.get("WSLENV", "").split(":") if Item and Item.split("/")[0] != "LEAN_PATH"]
			Environment["WSLENV"] = ":".join(Parts + ["LEAN_PATH"])
		return Environment

	def execute(self, Arguments, Timeout=3600, ExtraPaths=(), Cwd=None):
		return run(self.Command + [str(Item) for Item in Arguments], Cwd or self.Root, timeout=Timeout, log_dir=self.LogDir, Env=self.command_env(ExtraPaths))

	def source_dependencies(self, Source, WorkDir, Timeout=3600):
		Probe = WorkDir / "DiscoverImports.lean"
		Probe.write_text(HEADER_PROBE.expandtabs(2), encoding="utf-8")
		return self.execute(["--run", tool_path(Probe, self.Command), tool_path(Source, self.Command)], Timeout)


HEADER_PROBE = '''import Lean.Elab.Import
import Lean.Data.Json.FromToJson

def main (Arguments : List String) : IO UInt32 := do
	let [FileName] := Arguments | throw (IO.userError "expected one source path")
	let Source <- IO.FS.readFile FileName
	let (Header, _, Messages) <- Lean.Parser.parseHeader (Lean.Parser.mkInputContext Source FileName)
	if Messages.hasErrors then
		throw (IO.userError "Lean import header parse failed")
	let Imports := Lean.Elab.headerToImports Header
	let Records := Imports.map fun Item => Lean.Json.mkObj [
		("module", Lean.toJson Item.module.toString),
		("components", Lean.toJson (Item.module.components.map Lean.Name.getString!))]
	IO.println (Lean.Json.arr Records).compress
	return 0
'''
