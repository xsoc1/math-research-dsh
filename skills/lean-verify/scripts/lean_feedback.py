#!/usr/bin/env python3
"""Persistent JSON-lines Lean LSP feedback, with explicit CLI fallback and no proof verdict."""

from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from lean_runtime import DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE, ArtifactHashCache, LOADED_RUNTIME_CODE_SHA256, LOADED_RUNTIME_PATH, LOADED_RUNTIME_SHA256, LeanRuntime, background_options, current_python_code_hash, full_output, hash_bytes, hash_json, host_path, now_iso, process_identity, python_code_identity, result_status, sha256_file, source_snapshot, tool_path, windows_executable, write_json


SCRIPT_DIR = Path(__file__).resolve().parent
LOADED_FEEDBACK_SHA256 = sha256_file(__file__)
LOADED_FEEDBACK_PATH = str(Path(__file__).resolve())
LOADED_FEEDBACK_CODE_SHA256 = hash_json(python_code_identity(sys._getframe().f_code))
IMPORT_METADATA_BATCH_SIZE = 128
DEVELOPMENT_METADATA_SESSION_REQUEST_LIMIT = 16

from lean_runtime import DevelopmentMetadataTransport as _CanonicalDevelopmentMetadataTransport
from lean_runtime import require_bound_python_sources
require_bound_python_sources()


class ProtocolFailure(RuntimeError):
	pass


def import_name_expression(Value):
	if(not isinstance(Value, list) or not Value):
		raise ProtocolFailure("invalid compiled import Name metadata")
	if(Value == ["anonymous"]):
		return "Name.anonymous"
	if(len(Value) == 3 and Value[0] == "str" and isinstance(Value[2], str)):
		return "(Name.str " + import_name_expression(Value[1]) + " " + json.dumps(Value[2], ensure_ascii=False) + ")"
	if(len(Value) == 3 and Value[0] == "num" and type(Value[2]) is int and Value[2] >= 0):
		return "(Name.num " + import_name_expression(Value[1]) + " " + str(Value[2]) + ")"
	raise ProtocolFailure("invalid compiled import Name constructor")


def import_name_key(Value):
	import_name_expression(Value)
	return hash_json(Value)


def validate_metadata_graph(Modules, Roots):
	Nodes = {}
	for Module in Modules:
		Key = import_name_key(Module["name"])
		if(Key in Nodes):
			raise ProtocolFailure("duplicate compiled import metadata module")
		Kinds = Module["import_kinds"]
		if(not isinstance(Kinds, list) or len(Kinds) != len(Module["imports"])):
			raise ProtocolFailure("incomplete compiled import kind metadata")
		for Dependency, Kind in zip(Module["imports"], Kinds):
			if(not isinstance(Kind, dict) or Kind.get("name") != Dependency
				or any(type(Kind.get(Field)) is not bool for Field in ("import_all", "is_exported", "is_meta"))):
				raise ProtocolFailure("invalid compiled import kind metadata")
		Nodes[Key] = Module
	RootKeys = [import_name_key(Value) for Value in Roots]
	Visiting, Completed = set(), set()
	Stack = [(Key, False) for Key in RootKeys]
	while(Stack):
		Key, Exiting = Stack.pop()
		if(Exiting):
			Visiting.remove(Key)
			Completed.add(Key)
			continue
		if(Key in Completed):
			continue
		if(Key in Visiting):
			raise ProtocolFailure("cyclic compiled import metadata")
		if(Key not in Nodes):
			raise ProtocolFailure("missing compiled import metadata closure member")
		Visiting.add(Key)
		Stack.append((Key, True))
		Stack.extend((import_name_key(Value), False) for Value in Nodes[Key]["imports"])
	if(Completed != set(Nodes)):
		raise ProtocolFailure("unexpected compiled import metadata closure member")


def metadata_reachable(Modules, Roots):
	Nodes = {import_name_key(Module["name"]): Module for Module in Modules}
	Pending, Seen = [import_name_key(Value) for Value in Roots], set()
	while(Pending):
		Key = Pending.pop()
		if(Key in Seen):
			continue
		if(Key not in Nodes):
			raise ProtocolFailure("missing compiled import metadata closure member")
		Seen.add(Key)
		Pending.extend(import_name_key(Value) for Value in Nodes[Key]["imports"])
	return Seen


def document_uri(FilePath, Command):
	if(windows_executable(Command)):
		return "file:///" + quote(tool_path(FilePath, Command).replace("\\", "/"), safe="/:")
	return Path(FilePath).resolve().as_uri()


class LeanLsp:
	def __init__(self, Runtime, Timeout=60):
		self.Runtime = Runtime
		self.Timeout = Timeout
		self.SessionId = uuid.uuid4().hex
		self.Messages = queue.Queue()
		self.Diagnostics = {}
		self.Documents = {}
		self.Counter = 0
		self.Closed = False
		self.LogDir = Runtime.LogDir / self.SessionId
		self.LogDir.mkdir(parents=True, exist_ok=True)
		self.ProtocolLog = (self.LogDir / "protocol.jsonl").open("a", encoding="utf-8")
		self.LogLock = threading.Lock()
		self.ErrorLog = (self.LogDir / "stderr.log").open("wb")
		self.Process = subprocess.Popen(Runtime.Command + ["--server"], cwd=Runtime.Root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.ErrorLog, env=Runtime.command_env(), **background_options())
		self.Reader = threading.Thread(target=self.read_messages, daemon=True)
		self.Reader.start()
		self.Identity = {"session_id": self.SessionId, "pid": self.Process.pid, "process_identity": process_identity(self.Process.pid), "protocol_log": str(self.LogDir / "protocol.jsonl"), "stderr_log": str(self.LogDir / "stderr.log")}
		try:
			Initialized = self.request("initialize", {"processId": None, "rootUri": document_uri(Runtime.Root, Runtime.Command), "capabilities": {"textDocument": {"publishDiagnostics": {"versionSupport": True}}, "general": {"positionEncodings": ["utf-16"]}}, "initializationOptions": {"hasWidgets": False}})
			write_json(self.LogDir / "session.json", {**self.Identity, "server_capabilities": Initialized.get("capabilities", {})})
			self.notify("initialized", {})
		except Exception:
			self.close()
			raise

	def log_message(self, Direction, Message):
		with self.LogLock:
			if(not self.ProtocolLog.closed):
				self.ProtocolLog.write(json.dumps({"at": now_iso(), "direction": Direction, "message": Message}, ensure_ascii=False) + "\n")
				self.ProtocolLog.flush()

	def read_messages(self):
		try:
			while(True):
				Headers = {}
				while(True):
					Line = self.Process.stdout.readline()
					if(not Line):
						raise EOFError("Lean language server closed stdout")
					if(Line in (b"\r\n", b"\n")):
						break
					Key, Value = Line.decode("ascii").split(":", 1)
					Headers[Key.lower()] = Value.strip()
				Length = int(Headers["content-length"])
				Body = self.Process.stdout.read(Length)
				if(len(Body) != Length):
					raise EOFError("incomplete Lean protocol frame")
				Message = json.loads(Body.decode("utf-8"))
				self.log_message("received", Message)
				self.Messages.put(Message)
		except (OSError, ValueError, EOFError, KeyError) as Failure:
			self.Messages.put(ProtocolFailure(str(Failure)))

	def send(self, Message):
		if(self.Closed or self.Process.poll() is not None):
			raise ProtocolFailure("Lean session is unavailable")
		self.log_message("sent", Message)
		Data = json.dumps(Message, ensure_ascii=False).encode("utf-8")
		self.Process.stdin.write(f"Content-Length: {len(Data)}\r\n\r\n".encode("ascii") + Data)
		self.Process.stdin.flush()

	def notify(self, Method, Parameters):
		self.send({"jsonrpc": "2.0", "method": Method, "params": Parameters})

	def request(self, Method, Parameters):
		self.Counter += 1
		RequestId = self.Counter
		self.send({"jsonrpc": "2.0", "id": RequestId, "method": Method, "params": Parameters})
		Deadline = time.monotonic() + self.Timeout
		while(True):
			try:
				Message = self.Messages.get(timeout=max(0.001, Deadline - time.monotonic()))
			except queue.Empty:
				self.notify("$/cancelRequest", {"id": RequestId})
				raise ProtocolFailure(f"Lean request timed out: {Method}")
			if(isinstance(Message, Exception)):
				raise Message
			if(Message.get("id") == RequestId and "method" not in Message):
				if("error" in Message):
					raise ProtocolFailure(json.dumps(Message["error"]))
				return Message.get("result")
			if(Message.get("method") == "textDocument/publishDiagnostics"):
				Parameters = Message["params"]
				self.Diagnostics[(Parameters["uri"], Parameters.get("version"))] = Parameters.get("diagnostics", [])
			elif("method" in Message and "id" in Message):
				self.send({"jsonrpc": "2.0", "id": Message["id"], "error": {"code": -32601, "message": "client request unsupported"}})
			if(time.monotonic() >= Deadline):
				raise ProtocolFailure(f"Lean request timed out: {Method}")

	def open_document(self, FilePath, Text):
		Uri = document_uri(FilePath, self.Runtime.Command)
		Digest = hash_bytes(Text.encode())
		Previous = self.Documents.get(Uri)
		Version = 1 if Previous is None else Previous["version"] + (Previous["sha256"] != Digest)
		if(Previous is None):
			self.notify("textDocument/didOpen", {"textDocument": {"uri": Uri, "languageId": "lean4", "version": Version, "text": Text}})
		elif(Previous["sha256"] != Digest):
			self.notify("textDocument/didChange", {"textDocument": {"uri": Uri, "version": Version}, "contentChanges": [{"text": Text}]})
		self.Documents[Uri] = {"version": Version, "sha256": Digest, "path": str(FilePath)}
		return Uri, Version, Digest

	def feedback(self, FilePath, Text, Action="diagnostics", Line=0, Character=0, Query=""):
		Uri, Version, Digest = self.open_document(FilePath, Text)
		self.request("textDocument/waitForDiagnostics", {"uri": Uri, "version": Version})
		Diagnostics = self.Diagnostics.get((Uri, Version))
		if(Diagnostics is None and (Uri, None) in self.Diagnostics):
			raise ProtocolFailure("server diagnostics have no document version; using CLI fallback")
		Parameters = {"textDocument": {"uri": Uri}, "position": {"line": Line, "character": Character}}
		Result = {"status": "complete", "backend": "lsp", "file": str(FilePath), "version": Version, "source_sha256": Digest, "diagnostics": Diagnostics or [], "exact_root_passed": False, "scope": "editor feedback, not root verification", **self.Identity}
		if(Action == "goals"):
			Result["goals"] = self.request("$/lean/plainGoal", Parameters)
			Result["term_goal"] = self.request("$/lean/plainTermGoal", Parameters)
		elif(Action == "hover"):
			Result["hover"] = self.request("textDocument/hover", Parameters)
		elif(Action == "definition"):
			Result["definition"] = self.request("textDocument/definition", Parameters)
		elif(Action == "symbols"):
			Symbols = self.request("textDocument/documentSymbol", {"textDocument": {"uri": Uri}})
			Result["symbols"] = [Item for Item in Symbols or [] if Query.lower() in Item.get("name", "").lower()]
		return Result

	def close(self):
		if(self.Closed):
			return
		try:
			if(self.Process.poll() is None):
				self.notify("exit", {})
				self.Process.wait(timeout=3)
		except (OSError, subprocess.TimeoutExpired, ProtocolFailure):
			self.Process.kill()
			try:
				self.Process.wait(timeout=3)
			except subprocess.TimeoutExpired:
				pass
		finally:
			self.Closed = True
			self.Reader.join(timeout=1)
			self.Process.stdin.close()
			self.Process.stdout.close()
			self.ProtocolLog.close()
			self.ErrorLog.close()


class _InventoryArtifactIO:
	def __init__(self):
		from concurrent.futures import ThreadPoolExecutor
		self.OwnerThread = threading.get_ident()
		self.CheckDeadline = None
		self.DeadlineLock = threading.Lock()
		self.Closing = False
		self.Closed = False
		self.Pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="lean-inventory-artifact")

	def bind(self, CheckDeadline):
		if(threading.get_ident() != self.OwnerThread or self.Closing or self.Closed
			or self.CheckDeadline is not None or type(CheckDeadline) is not type(lambda: None)):
			raise ProtocolFailure("invalid inventory artifact IO scope binding")
		self.CheckDeadline = CheckDeadline
		CheckDeadline._lean_inventory_artifact_io = self

	def require_owner(self, CheckDeadline):
		if(threading.get_ident() != self.OwnerThread or self.Closing or self.Closed
			or self.CheckDeadline is not CheckDeadline):
			raise ProtocolFailure("inactive or foreign inventory artifact IO scope")

	def close(self):
		if(threading.get_ident() != self.OwnerThread):
			raise ProtocolFailure("foreign inventory artifact IO scope cleanup")
		if(not self.Closed):
			self.Closing = True
			self.Pool.shutdown(wait=True, cancel_futures=True)
			self.Closed = True


def _metadata_source_bindings(CheckDeadline, SourceAudit):
	"""Use the current inventory's bounded pool; never reuse an audit result."""
	Scope = dict.get(vars(CheckDeadline), "_lean_inventory_artifact_io") if type(CheckDeadline) is type(lambda: None) else None
	if(Scope is None):
		return SourceAudit()
	if(type(Scope) is not _InventoryArtifactIO):
		raise ProtocolFailure("invalid inventory source audit IO scope marker")
	if(threading.get_ident() != Scope.OwnerThread or Scope.CheckDeadline is not CheckDeadline):
		raise ProtocolFailure("inactive or foreign inventory artifact IO scope")
	# The original inventory closes this pool before the final producer/context
	# check. Preserve that barrier and perform that last audit serially.
	if(Scope.Closed):
		return SourceAudit()
	Scope.require_owner(CheckDeadline)
	return SourceAudit(Scope.Pool)


class FeedbackSession:
	def __init__(self, Runtime, Timeout=60, Backend="auto"):
		self.Runtime = Runtime
		self.Timeout = Timeout
		self.Backend = Backend
		self.Server = None
		self.DependencyKey = None
		self.OpenFiles = set()
		self.ImportInventory = {}
		self.ImportHeader = None
		self.HashCache = ArtifactHashCache()
		self.Environment = Runtime.environment()
		self.DevelopmentMetadataCache = None
		self.DevelopmentProducerBinding = None
		self.DevelopmentLoadedToolHashes = None
		self.DevelopmentLoadedCodeHashes = None
		self.DevelopmentProducerPaths = None
		self.MetadataCacheLastSummary = None

	def enable_development_metadata_cache(self, LoadedTools, LoadedCodes=None, SourceDirectory=None):
		if(not isinstance(LoadedTools, dict)
			or LoadedTools.get("lean_feedback.py") != LOADED_FEEDBACK_SHA256
			or LoadedTools.get("lean_runtime.py") != LOADED_RUNTIME_SHA256):
			raise ProtocolFailure("development import metadata producer does not match actually loaded Python code")
		OwnCodes = {"lean_feedback.py": LOADED_FEEDBACK_CODE_SHA256, "lean_runtime.py": LOADED_RUNTIME_CODE_SHA256}
		if(LoadedCodes is None):
			LoadedCodes = OwnCodes
		if(not isinstance(LoadedCodes, dict) or any(LoadedCodes.get(Name) != Digest for Name, Digest in OwnCodes.items())
			or ("lean_develop.py" in LoadedTools and "lean_develop.py" not in LoadedCodes)):
			raise ProtocolFailure("development consumer lacks actually loaded Python code identity")
		SourceDirectory = Path(SourceDirectory or Path(LOADED_FEEDBACK_PATH).parent).resolve()
		ProducerPaths = {"lean_feedback.py": LOADED_FEEDBACK_PATH, "lean_runtime.py": LOADED_RUNTIME_PATH}
		if(any(os.path.normcase(str(Path(File).resolve())) != os.path.normcase(str(SourceDirectory / Name)) for Name, File in ProducerPaths.items())):
			raise ProtocolFailure("development Python import shadow does not match the selected source directory")
		if("lean_develop.py" in LoadedCodes):
			ProducerPaths["lean_develop.py"] = str(SourceDirectory / "lean_develop.py")
		self.DevelopmentLoadedToolHashes = dict(LoadedTools)
		self.DevelopmentLoadedCodeHashes = dict(LoadedCodes)
		self.DevelopmentProducerPaths = ProducerPaths
		self.DevelopmentMetadataCache = {}
		self.DevelopmentProducerBinding = None
		self.require_metadata_tools()

	def require_metadata_tools(self, CheckDeadline=None):
		from lean_runtime import require_bound_python_sources
		try:
			_metadata_source_bindings(CheckDeadline, require_bound_python_sources)
		except ValueError as Failure:
			raise ProtocolFailure(str(Failure)) from Failure
		Tools = self.DevelopmentLoadedToolHashes
		if(not Tools or any(not (SCRIPT_DIR / Name).is_file() or sha256_file(SCRIPT_DIR / Name) != Digest for Name, Digest in Tools.items())):
			raise ProtocolFailure("development code changed since process load; start a new Python process")
		if(Tools.get("lean_feedback.py") != LOADED_FEEDBACK_SHA256 or Tools.get("lean_runtime.py") != LOADED_RUNTIME_SHA256):
			raise ProtocolFailure("development import metadata producer code identity changed")
		if(any(Name not in Tools or current_python_code_hash(SCRIPT_DIR / Name) != Digest for Name, Digest in self.DevelopmentLoadedCodeHashes.items())):
			raise ProtocolFailure("actually loaded Python code differs from current source; start a new Python process")

	def metadata_context(self, CheckDeadline=None):
		if(CheckDeadline):
			CheckDeadline()
		self.require_metadata_tools(CheckDeadline)
		if(CheckDeadline):
			CheckDeadline()
		self.Runtime.Environment = None
		Environment = self.Runtime.environment(CheckDeadline=CheckDeadline) if isinstance(self.Runtime, LeanRuntime) else self.Runtime.environment()
		if(CheckDeadline):
			CheckDeadline()
		BinaryHashes = Environment.get("binary_hashes")
		if(not isinstance(Environment.get("sha256"), str) or Environment.get("lean_status") != "passed"
			or not isinstance(Environment.get("prefix"), str) or not Environment["prefix"]
			or not isinstance(BinaryHashes, dict) or not any(Name in BinaryHashes for Name in ("bin/lean", "bin/lean.exe"))
			or any(not isinstance(Digest, str) or len(Digest) != 64 or not set(Digest).issubset(set("0123456789abcdef")) for Digest in BinaryHashes.values())):
			raise ProtocolFailure("development import metadata environment could not be freshly identified")
		Transport = getattr(self, "DevelopmentMetadataTransport", None)
		if(Transport is not None):
			from lean_runtime import DEVELOPMENT_METADATA_PRODUCER_HEADER, DEVELOPMENT_METADATA_SESSION
			ProducerHeader = DEVELOPMENT_METADATA_PRODUCER_HEADER
			Expected = DEVELOPMENT_METADATA_SESSION.replace("SESSION_TOKEN", json.dumps(Transport.Token)).encode("utf-8")
			if(Transport.ScriptBytes != Expected or not Expected.startswith(ProducerHeader.encode("utf-8"))):
				raise ProtocolFailure("metadata session producer does not match the actual bound source template")
			Producer = {"backend": "development-persistent-metadata", "header": ProducerHeader,
				"header_sha256": hash_bytes(ProducerHeader.encode("utf-8")), "template_sha256": hash_bytes(DEVELOPMENT_METADATA_SESSION.encode("utf-8"))}
		else:
			Producer = {"backend": "fresh-per-probe", "header": "import Lean\n", "header_sha256": hash_bytes(b"import Lean\n"), "template_sha256": None}
		return {"sources": source_snapshot(self.Runtime.Root, [self.Runtime.LogDir]),
			"environment_sha256": Environment["sha256"], "command": list(self.Runtime.Command),
			"search_paths": [str(Path(Value).resolve()) for Value in self.Runtime.SearchPaths],
			"command_environment_sha256": hash_json(self.Runtime.command_env()),
			"loaded_tool_hashes": dict(self.DevelopmentLoadedToolHashes),
			"loaded_python_code_hashes": dict(self.DevelopmentLoadedCodeHashes), "loaded_producer_paths": dict(self.DevelopmentProducerPaths),
			"python_version": sys.version, "python_optimization": sys.flags.optimize, "metadata_producer": Producer,
			"source_bound_python": _metadata_source_bindings(CheckDeadline, require_bound_python_sources)}

	def metadata_probe(self, Directory, Code, Names, CheckDeadline):
		Directory.mkdir(parents=True, exist_ok=True)
		FilePath, Output = Directory / "ResolveImports.lean", Directory / "imports.json"
		if(Code.count("OUTPUT_FILE") != 1 or Code.count("NAME_ARRAY") != 1):
			raise ProtocolFailure("invalid development metadata resolver template")
		Code = Code.replace("IO.FS.writeFile OUTPUT_FILE ", "IO.FS.writeFile " + json.dumps(tool_path(Output, self.Runtime.Command)) + " ", 1)
		Code = Code.replace("let DirectNames : Array Name := NAME_ARRAY", "let DirectNames : Array Name := #[" + ", ".join(import_name_expression(Value) for Value in Names) + "]", 1)
		FilePath.write_text(Code, encoding="utf-8")
		Transport = getattr(self, "DevelopmentMetadataTransport", None)
		if(Transport is not None):
			Result = self.metadata_session_request("resolution", {"names": Names}, Output, FilePath, CheckDeadline)
		else:
			Result = self.Runtime.execute([tool_path(FilePath, self.Runtime.Command)], CheckDeadline())
		CheckDeadline()
		if(result_status(Result) != "passed" or not Output.is_file()):
			raise ProtocolFailure("current import resolution did not complete: " + full_output(Result)[-1000:])
		Rows = json.loads(Output.read_text(encoding="utf-8"))
		CheckDeadline()
		if(not isinstance(Rows, list) or len(Rows) != len(Names)):
			raise ProtocolFailure("incomplete current import resolution")
		for Row, Name in zip(Rows, Names):
			if(not isinstance(Row, dict) or Row.get("name") != Name or not isinstance(Row.get("module"), str)):
				raise ProtocolFailure("current import resolution Name identity mismatch")
		return Rows, Result

	def metadata_roots(self, Header, Directory, CheckDeadline):
		Directory.mkdir(parents=True, exist_ok=True)
		FilePath, Output = Directory / "ParseImportHeader.lean", Directory / "imports.json"
		Code = '''import Lean
open Lean Elab Command

private def lean_verify_import_name_json : Name → Json
  | .anonymous => Json.arr #[toJson "anonymous"]
  | .str Parent Value => Json.arr #[toJson "str", lean_verify_import_name_json Parent, toJson Value]
  | .num Parent Value => Json.arr #[toJson "num", lean_verify_import_name_json Parent, toJson Value]

run_cmd do
  let Source : String := HEADER_TEXT
  let (Header, _, Messages) ← Parser.parseHeader (Parser.mkInputContext Source "development-import-header")
  if Messages.hasErrors then
    throwError "Lean import header parse failed"
  let Records := (Elab.headerToImports Header).map fun Dependency => Json.mkObj [
    ("module", toJson Dependency.module.toString), ("name", lean_verify_import_name_json Dependency.module),
    ("import_all", toJson Dependency.importAll), ("is_exported", toJson Dependency.isExported),
    ("is_meta", toJson Dependency.isMeta)]
  IO.FS.writeFile OUTPUT_FILE (Json.arr Records |>.compress)
'''
		Code = Code.replace("IO.FS.writeFile OUTPUT_FILE ", "IO.FS.writeFile " + json.dumps(tool_path(Output, self.Runtime.Command)) + " ", 1)
		Code = Code.replace("let Source : String := HEADER_TEXT", "let Source : String := " + json.dumps(Header, ensure_ascii=False), 1)
		FilePath.write_text(Code, encoding="utf-8")
		Transport = getattr(self, "DevelopmentMetadataTransport", None)
		if(Transport is not None):
			Result = self.metadata_session_request("header", {"header": Header}, Output, FilePath, CheckDeadline)
		else:
			Result = self.Runtime.execute([tool_path(FilePath, self.Runtime.Command)], CheckDeadline())
		CheckDeadline()
		if(result_status(Result) != "passed" or not Output.is_file()):
			raise ProtocolFailure("actual development import header parsing did not complete: " + full_output(Result)[-1000:])
		Rows = json.loads(Output.read_text(encoding="utf-8"))
		if(not isinstance(Rows, list) or not Rows):
			raise ProtocolFailure("actual development import header returned no providers")
		for Row in Rows:
			if(not isinstance(Row, dict) or not isinstance(Row.get("module"), str)
				or any(type(Row.get(Field)) is not bool for Field in ("import_all", "is_exported", "is_meta"))):
				raise ProtocolFailure("invalid actual development import header metadata")
			import_name_key(Row.get("name"))
		CheckDeadline()
		return Rows, Result

	def resolve_metadata_names(self, Names, Directory, CheckDeadline):
		Code = '''import Lean
open Lean Elab Command

private def lean_verify_import_name_json : Name → Json
  | .anonymous => Json.arr #[toJson "anonymous"]
  | .str Parent Value => Json.arr #[toJson "str", lean_verify_import_name_json Parent, toJson Value]
  | .num Parent Value => Json.arr #[toJson "num", lean_verify_import_name_json Parent, toJson Value]

run_cmd do
  let DirectNames : Array Name := NAME_ARRAY
  let mut Modules : Array Json := #[]
  for Name in DirectNames do
    let File ← findOLean Name
    let mut Artifacts : Array Json := #[]
    for Path in #[File, System.FilePath.mk (File.toString ++ ".server"),
        System.FilePath.mk (File.toString ++ ".private"), File.withExtension "ir"] do
      let Exists ← Path.pathExists
      Artifacts := Artifacts.push (Json.mkObj [("path", toJson Path.toString), ("exists", toJson Exists)])
    Modules := Modules.push (Json.mkObj [("module", toJson Name.toString),
      ("name", lean_verify_import_name_json Name), ("olean", toJson File.toString),
      ("artifacts", Json.arr Artifacts)])
  IO.FS.writeFile OUTPUT_FILE (Json.arr Modules |>.compress)
'''
		Rows, Result = self.metadata_probe(Directory, Code, Names, CheckDeadline)
		for Row in Rows:
			Olean, Artifacts = Row.get("olean"), Row.get("artifacts")
			if(not isinstance(Olean, str) or not isinstance(Artifacts, list) or len(Artifacts) != 4):
				raise ProtocolFailure("invalid current import provider artifact metadata")
			Expected = [Olean, Olean + ".server", Olean + ".private", str(Path(Olean).with_suffix(".ir"))]
			for Artifact, PathValue in zip(Artifacts, Expected):
				if(not isinstance(Artifact, dict) or Artifact.get("path") != PathValue or type(Artifact.get("exists")) is not bool):
					raise ProtocolFailure("current import provider artifact identity mismatch")
		return Rows, Result

	def metadata_artifact_binding(self, Resolution, CheckDeadline):
		Scope = dict.get(vars(CheckDeadline), "_lean_inventory_artifact_io") if type(CheckDeadline) is type(lambda: None) else None
		if(Scope is None):
			Binding = []
			for Artifact in Resolution["artifacts"]:
				CheckDeadline()
				FilePath = host_path(Artifact["path"])
				ExpectedExists = Artifact["exists"]
				Exists = FilePath.is_file() if ExpectedExists is True else FilePath.exists()
				if(Exists != ExpectedExists or (Exists and ExpectedExists is not True and not FilePath.is_file())):
					raise ProtocolFailure("current import artifact presence changed or is not a file")
				Digest = sha256_file(FilePath) if Exists else None
				CheckDeadline()
				Binding.append({"path": str(FilePath.resolve()), "sha256": Digest})
			if(Binding[0]["sha256"] is None):
				raise ProtocolFailure("imported artifact is missing: " + Binding[0]["path"])
			return Binding
		if(not isinstance(Scope, _InventoryArtifactIO)):
			raise ProtocolFailure("invalid inventory artifact IO scope marker")
		Scope.require_owner(CheckDeadline)
		try:
			def read_artifact(Artifact):
				with Scope.DeadlineLock:
					CheckDeadline()
				FilePath = host_path(Artifact["path"])
				ExpectedExists = Artifact["exists"]
				Exists = FilePath.is_file() if ExpectedExists is True else FilePath.exists()
				if(Exists != ExpectedExists or (Exists and ExpectedExists is not True and not FilePath.is_file())):
					raise ProtocolFailure("current import artifact presence changed or is not a file")
				Digest = sha256_file(FilePath) if Exists else None
				with Scope.DeadlineLock:
					CheckDeadline()
				return {"path": str(FilePath.resolve()), "sha256": Digest}

			Futures = [Scope.Pool.submit(read_artifact, Artifact) for Artifact in Resolution["artifacts"]]
			Binding = [Future.result() for Future in Futures]
			CheckDeadline()
			if(Binding[0]["sha256"] is None):
				raise ProtocolFailure("imported artifact is missing: " + Binding[0]["path"])
			return Binding
		except BaseException:
			Scope.close()
			raise

	_metadata_artifact_binding_canonical = metadata_artifact_binding

	def metadata_artifact_bindings(self, Resolutions, CheckDeadline):
		Scope = dict.get(vars(CheckDeadline), "_lean_inventory_artifact_io") if type(CheckDeadline) is type(lambda: None) else None
		if(Scope is None or getattr(self, "DevelopmentMetadataCache", None) is None):
			return [self.metadata_artifact_binding(Row, CheckDeadline) for Row in Resolutions]
		if(not isinstance(Scope, _InventoryArtifactIO)):
			raise ProtocolFailure("invalid inventory artifact IO scope marker")
		Scope.require_owner(CheckDeadline)
		try:
			Canonical = FeedbackSession._metadata_artifact_binding_canonical
			Single = self.metadata_artifact_binding
			if(type(Single) is not type(Canonical.__get__(self, type(self)))
				or Single.__func__ is not Canonical or Single.__self__ is not self):
				# Preserve instance/subclass fixture and extension semantics.
				return [self.metadata_artifact_binding(Row, CheckDeadline) for Row in Resolutions]
			if(len(Resolutions) > DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE):
				raise ProtocolFailure("unbounded inventory artifact binding batch")
			Counts = [len(Row["artifacts"]) for Row in Resolutions]
			Work = [Artifact for Row in Resolutions for Artifact in Row["artifacts"]]

			def read_chunk(Artifacts):
				Records = []
				for Artifact in Artifacts:
					with Scope.DeadlineLock:
						CheckDeadline()
					FilePath = host_path(Artifact["path"])
					ExpectedExists = Artifact["exists"]
					Exists = FilePath.is_file() if ExpectedExists is True else FilePath.exists()
					if(Exists != ExpectedExists or (Exists and ExpectedExists is not True and not FilePath.is_file())):
						raise ProtocolFailure("current import artifact presence changed or is not a file")
					Digest = sha256_file(FilePath) if Exists else None
					with Scope.DeadlineLock:
						CheckDeadline()
					Records.append({"path": str(FilePath.resolve()), "sha256": Digest})
				return Records

			ChunkSize = max(1, (len(Work) + 3) // 4)
			Futures = [Scope.Pool.submit(read_chunk, Work[Start:Start + ChunkSize]) for Start in range(0, len(Work), ChunkSize)]
			Records = [Record for Future in Futures for Record in Future.result()]
			Bindings, Offset = [], 0
			for Count in Counts:
				Binding = Records[Offset:Offset + Count]
				Offset += Count
				CheckDeadline()
				if(Binding[0]["sha256"] is None):
					raise ProtocolFailure("imported artifact is missing: " + Binding[0]["path"])
				Bindings.append(Binding)
			return Bindings
		except BaseException:
			Scope.close()
			raise

	def validate_resolved_metadata(self, Module, Resolution):
		if(Module.get("name") != Resolution["name"] or Module.get("module") != Resolution["module"] or Module.get("olean") != Resolution["olean"]):
			raise ProtocolFailure("compiled import metadata disagrees with current provider resolution")
		Artifacts = Resolution["artifacts"]
		Parts = [Artifacts[0]["path"]]
		if(Artifacts[1]["exists"]):
			Parts.append(Artifacts[1]["path"])
			if(Artifacts[2]["exists"]):
				Parts.append(Artifacts[2]["path"])
		ExpectedIr = Artifacts[3]["path"] if Artifacts[3]["exists"] else None
		if(Module.get("parts") != Parts or Module.get("ir") != ExpectedIr):
			raise ProtocolFailure("compiled import consumed paths disagree with current presence")

	def producer_binding_epoch(self, Roots, Context, Directory, CheckDeadline):
		Previous = self.DevelopmentProducerBinding
		if(Previous is None):
			return None, []
		if(not isinstance(Previous, dict) or Previous.get("sha256") != hash_json(Previous.get("payload"))):
			raise ProtocolFailure("invalid development metadata producer binding")
		Payload = Previous["payload"]
		if(Payload.get("roots") != Roots or Payload.get("context") != Context):
			return None, []
		Modules, Bindings = Payload["modules"], Payload["bindings"]
		validate_metadata_graph(Modules, Roots)
		if(len(Modules) != len(Bindings)):
			raise ProtocolFailure("incomplete development metadata producer bindings")
		Executions = []
		for Start in range(0, len(Modules), DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE):
			Group = Modules[Start:Start + DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE]
			Rows, Execution = self.resolve_metadata_names([Module["name"] for Module in Group], Directory / str(Start), CheckDeadline)
			Executions.append(Execution)
			CurrentBindings = self.metadata_artifact_bindings(Rows, CheckDeadline)
			for Module, Row, Bound, Binding in zip(Group, Rows, Bindings[Start:Start + DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE], CurrentBindings):
				Current = {"name": Row["name"], "resolution": Row, "artifacts": Binding}
				if(Current != Bound):
					return None, Executions
				self.validate_resolved_metadata(Module, Row)
		return Previous["sha256"], Executions

	def import_header(self, Text):
		if(getattr(self, "DevelopmentMetadataCache", None) is not None):
			# Lean parses the current original source header, including quoted names
			# and modifiers. The proof body is only a string, never elaborated here.
			return Text
		# Lean parses this copied header itself. No proof body is added to the inventory query.
		from lean_runtime import mask_lean_source
		Lines = mask_lean_source(Text).splitlines()
		Header = []
		Reading = False
		for Line in Lines:
			Stripped = Line.strip()
			if(not Stripped or Stripped in ("module", "prelude")):
				continue
			if(Stripped.startswith(("import ", "public import ", "private import "))):
				Header.append(Stripped.replace("public import ", "import ").replace("private import ", "import ").replace("import all ", "import "))
				Reading = True
			elif(Reading and Line[:1].isspace()):
				Header.append(Line)
			else:
				break
		return "\n".join(Header)

	def metadata_session_request(self, Kind, Payload, Output, Probe, CheckDeadline):
		try:
			Transport = self.DevelopmentMetadataTransport
			Scope = dict.get(vars(CheckDeadline), "_lean_inventory_artifact_io") if type(CheckDeadline) is type(lambda: None) else None
			SourcePathExecutor = None
			if(Scope is not None):
				if(not isinstance(Scope, _InventoryArtifactIO)):
					raise ProtocolFailure("invalid inventory artifact IO scope marker")
				Scope.require_owner(CheckDeadline)
				from lean_runtime import DevelopmentMetadataTransport
				if(type(Transport) is DevelopmentMetadataTransport):
					SourcePathExecutor = Scope.Pool
			if(SourcePathExecutor is None):
				Rows, Result = Transport.request(Kind, Payload, CheckDeadline)
			else:
				Rows, Result = Transport.request(Kind, Payload, CheckDeadline, SourcePathExecutor=SourcePathExecutor)
			write_json(Output, Rows)
			CheckDeadline()
			Result.update(emitted_reference_probe=str(Probe), emitted_reference_probe_sha256=sha256_file(Probe), emitted_reference_probe_executed=False)
			# Close and drain the completed canonical session before rotating.
			# Keep the existing inventory deadline; this creates no new time budget.
			if(type(Transport) is _CanonicalDevelopmentMetadataTransport and Kind != "close"
				and Transport.Counter >= DEVELOPMENT_METADATA_SESSION_REQUEST_LIMIT):
				self.finish_metadata_transport(CheckDeadline, Restart=True)
			return Result
		except (OSError, ValueError) as Failure:
			raise ProtocolFailure(str(Failure)) from Failure

	def finish_metadata_transport(self, CheckDeadline, Restart=False):
		Transport = getattr(self, "DevelopmentMetadataTransport", None)
		if(Transport is None):
			return
		try:
			Transport.finish(CheckDeadline)
			if(Restart):
				from lean_runtime import DevelopmentMetadataTransport
				self.DevelopmentMetadataTransport = DevelopmentMetadataTransport(self.Runtime, self.Runtime.LogDir / ("metadata-session-" + uuid.uuid4().hex))
				self.MetadataTransportRecords.append(self.DevelopmentMetadataTransport.Record)
			CheckDeadline()
		except (OSError, ValueError, subprocess.TimeoutExpired) as Failure:
			raise ProtocolFailure(str(Failure)) from Failure

	def inventory(self, Header):
		Deadline = time.monotonic() + self.Timeout
		self.DevelopmentMetadataTransport = None
		self.MetadataTransportRecords = []
		try:
			if(getattr(self, "DevelopmentMetadataCache", None) is not None and isinstance(self.Runtime, LeanRuntime)):
				from lean_runtime import DevelopmentMetadataTransport
				self.DevelopmentMetadataTransport = DevelopmentMetadataTransport(self.Runtime, self.Runtime.LogDir / ("metadata-session-" + uuid.uuid4().hex))
				self.MetadataTransportRecords.append(self.DevelopmentMetadataTransport.Record)
			return self.inventory_impl(Header, Deadline)
		finally:
			if(self.DevelopmentMetadataTransport is not None):
				self.DevelopmentMetadataTransport.abort()
				self.DevelopmentMetadataTransport = None

	def inventory_many(self, Headers, CheckSources, Deadline, CheckProjections, Phase="final-forest-completion"):
		"""One explicitly phased window; projections are not independent producer runs."""
		if(type(Phase) is not str or Phase not in ("final-forest-completion", "same-action-forest-recheck")):
			raise ProtocolFailure("invalid forest inventory batch phase")
		self.MetadataCacheLastSummary = None
		Now = time.monotonic()
		if(type(Deadline) not in (int, float) or not Now < Deadline <= Now + self.Timeout):
			raise ProtocolFailure("invalid final forest inventory action deadline")
		if(getattr(self, "DevelopmentMetadataCache", None) is None or not callable(CheckSources) or not callable(CheckProjections)
			or not isinstance(Headers, list) or not Headers):
			raise ProtocolFailure("final forest inventory requires development headers and source guards")
		Keys = set()
		for Row in Headers:
			if(not isinstance(Row, dict) or set(Row) != {"key", "text"} or not isinstance(Row["key"], str)
				or not Row["key"] or Row["key"] in Keys or not isinstance(Row["text"], str)):
				raise ProtocolFailure("invalid or duplicate final forest source header")
			Keys.add(Row["key"])
		Headers = json.loads(json.dumps(Headers, ensure_ascii=False))
		self.DevelopmentMetadataTransport = None
		self.MetadataTransportRecords = []
		try:
			if(isinstance(self.Runtime, LeanRuntime)):
				from lean_runtime import DevelopmentMetadataTransport
				self.DevelopmentMetadataTransport = DevelopmentMetadataTransport(self.Runtime, self.Runtime.LogDir / ("metadata-session-" + uuid.uuid4().hex))
				self.MetadataTransportRecords.append(self.DevelopmentMetadataTransport.Record)
			if(Phase == "final-forest-completion"):
				return self.inventory_impl("", Deadline, Headers, CheckSources, CheckProjections)
			return self.inventory_impl("", Deadline, Headers, CheckSources, CheckProjections, ManyPhase=Phase)
		finally:
			if(self.DevelopmentMetadataTransport is not None):
				self.DevelopmentMetadataTransport.abort()
				self.DevelopmentMetadataTransport = None

	def project_inventory(self, Modules, ObservedBindings, RootRows, ProducerRoots, CheckDeadline):
		"""Pure exact-closure projection of a single freshly observed union graph."""
		if(len(Modules) != len(ObservedBindings) or not isinstance(RootRows, list) or not RootRows):
			raise ProtocolFailure("incomplete final forest projection input")
		CandidateRoots = []
		for Row in RootRows:
			CheckDeadline()
			if(not isinstance(Row, dict) or not isinstance(Row.get("module"), str)
				or any(type(Row.get(Field)) is not bool for Field in ("import_all", "is_exported", "is_meta"))):
				raise ProtocolFailure("invalid final forest original root row")
			import_name_key(Row.get("name"))
			CandidateRoots.append(Row["name"])
		CandidateKeys = metadata_reachable(Modules, CandidateRoots)
		ProducerKeys = metadata_reachable(Modules, ProducerRoots)
		Keys = CandidateKeys | ProducerKeys
		Projected, Bindings, Paths, Seen = [], [], {}, set()
		for Module, (Resolution, Binding) in zip(Modules, ObservedBindings):
			CheckDeadline()
			Key = import_name_key(Module["name"])
			if(Key in Seen or Module["name"] != Resolution.get("name") or len(Binding) != 4):
				raise ProtocolFailure("invalid final forest aligned Name/provider bindings")
			Seen.add(Key)
			self.validate_resolved_metadata(Module, Resolution)
			if(Key not in Keys):
				continue
			Copied = json.loads(json.dumps(Module, ensure_ascii=False))
			Copied["provider_scopes"] = (["candidate"] if Key in CandidateKeys else []) + (["metadata-producer"] if Key in ProducerKeys else [])
			Projected.append(Copied)
			Bindings.append(json.loads(json.dumps((Resolution, Binding), ensure_ascii=False)))
			Prefix = "metadata-producer:" if Key not in CandidateKeys else ""
			for Index, Part in enumerate(Copied["parts"]):
				CheckDeadline()
				ArtifactKey = Prefix + Copied["module"] + ("", ".server", ".private")[Index]
				if(ArtifactKey in Paths and Paths[ArtifactKey] != str(host_path(Part))):
					raise ProtocolFailure("ambiguous final forest projection artifact key")
				Paths[ArtifactKey] = str(host_path(Part))
				if(Copied["ir"] is not None):
					IrKey = Prefix + Copied["module"] + ".ir"
					if(IrKey in Paths and Paths[IrKey] != str(host_path(Copied["ir"]))):
						raise ProtocolFailure("ambiguous final forest projection interpreter key")
					Paths[IrKey] = str(host_path(Copied["ir"]))
		validate_metadata_graph(Projected, CandidateRoots + ProducerRoots)
		if({import_name_key(Module["name"]) for Module in Projected} != Keys):
			raise ProtocolFailure("inexact final forest source closure projection")
		CheckDeadline()
		return {"modules": Projected, "inventory": Paths, "bindings": Bindings,
			"candidate_provider_count": len(CandidateKeys), "metadata_producer_provider_count": len(ProducerKeys)}

	def producer_schedule_names(self, Roots, Context, Directory, CheckDeadline):
		# SDK .ilean files are untrusted scheduling hints, never metadata evidence.
		# Nothing is staged until the original resolver has checked every hint.
		if(getattr(self, "DevelopmentMetadataTransport", None) is None):
			return None, []
		Environment = self.Runtime.environment(CheckDeadline=CheckDeadline)
		if(not isinstance(Environment, dict) or Environment.get("sha256") != Context["environment_sha256"]
			or not isinstance(Environment.get("prefix"), str) or not Environment["prefix"]):
			return None, []
		SdkPath = host_path(Environment["prefix"]) / "lib" / "lean"
		CheckDeadline()
		Sdk = SdkPath.resolve()
		if(not Sdk.is_dir()):
			return None, []

		def name_parts(Name):
			Parts = []
			while(isinstance(Name, list) and len(Name) == 3 and Name[0] == "str"):
				Part = Name[2]
				if(not isinstance(Part, str) or not Part.isascii() or not Part.isidentifier() or len(Parts) >= 64):
					return None
				Parts.append(Part)
				Name = Name[1]
			return list(reversed(Parts)) if Name == ["anonymous"] and Parts else None

		def hint_name(Text):
			if(not isinstance(Text, str) or len(Text) > 4096):
				return None
			Name = ["anonymous"]
			for Part in Text.split("."):
				Name = ["str", Name, Part]
			return Name if name_parts(Name) is not None else None

		def unique_object(Pairs):
			Result = {}
			for Key, Value in Pairs:
				if(Key in Result):
					raise ValueError("duplicate untrusted hint key")
				Result[Key] = Value
			return Result

		def invalid_constant(Value):
			raise ValueError("non-JSON untrusted hint constant")

		Pending, Hints, PublicPaths, TotalBytes, Scheduled = [], {}, {}, 0, set()
		for Name in Roots:
			if(name_parts(Name) is None):
				return None, []
			Key = import_name_key(Name)
			if(Key not in Scheduled):
				if(len(Scheduled) >= 4096):
					return None, []
				Scheduled.add(Key)
				Pending.append(Name)
		while(Pending):
			CheckDeadline()
			Name = Pending.pop()
			Parts = name_parts(Name)
			if(Parts is None):
				return None, []
			Key = import_name_key(Name)
			if(Key in Hints):
				continue
			if(len(Hints) >= 4096 or SdkPath.resolve() != Sdk):
				return None, []
			Logical = SdkPath.joinpath(*Parts)
			Ilean, Public = Logical.with_suffix(".ilean").resolve(), Logical.with_suffix(".olean").resolve()
			if(not Ilean.is_relative_to(Sdk) or not Public.is_relative_to(Sdk) or not Ilean.is_file() or not Public.is_file()):
				return None, []
			try:
				with Ilean.open("rb") as Stream:
					Raw = Stream.read((4 << 20) + 1)
			except FileNotFoundError:
				return None, []
			CheckDeadline()
			TotalBytes += len(Raw)
			if(len(Raw) > 4 << 20 or TotalBytes > 64 << 20):
				return None, []
			try:
				Hint = json.loads(Raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_constant)
			except (ValueError, UnicodeError, RecursionError):
				return None, []
			CheckDeadline()
			if(not isinstance(Hint, dict) or Hint.get("module") != ".".join(Parts)
				or type(Hint.get("version")) is not int or Hint["version"] != 5
				or not isinstance(Hint.get("directImports"), list)):
				return None, []
			Imports = []
			for Row in Hint["directImports"]:
				CheckDeadline()
				if(not isinstance(Row, list) or len(Row) != 4 or any(type(Flag) is not bool for Flag in Row[1:])):
					return None, []
				Imported = hint_name(Row[0])
				if(Imported is None):
					return None, []
				ImportedKey = import_name_key(Imported)
				if(ImportedKey not in Scheduled):
					if(len(Scheduled) >= 4096):
						return None, []
					Scheduled.add(ImportedKey)
					Imports.append(Imported)
			if(SdkPath.resolve() != Sdk or Logical.with_suffix(".ilean").resolve() != Ilean
				or Logical.with_suffix(".olean").resolve() != Public):
				return None, []
			Hints[Key], PublicPaths[Key] = Name, Public
			Pending.extend(Imports)
		Names = [Hints[Key] for Key in sorted(Hints)]
		CheckDeadline()
		Executions = []
		for Start in range(0, len(Names), IMPORT_METADATA_BATCH_SIZE):
			Group = Names[Start:Start + IMPORT_METADATA_BATCH_SIZE]
			Rows, Execution = self.resolve_metadata_names(Group, Directory / str(Start), CheckDeadline)
			Executions.append(Execution)
			# Original source/frame/protocol/permission/deadline failures propagate.
			# A valid resolver choosing another physical provider discards all hints.
			Mismatch = SdkPath.resolve() != Sdk
			for Name, Row in zip(Group, Rows):
				CheckDeadline()
				Parts = name_parts(Name)
				Expected = SdkPath.joinpath(*Parts).with_suffix(".olean").resolve()
				Actual = host_path(Row["olean"]).resolve()
				if(Row["module"] != ".".join(Parts)):
					raise ProtocolFailure("current SDK scheduling provider spelling identity mismatch")
				Mismatch = Mismatch or Expected != PublicPaths[import_name_key(Name)]
				Mismatch = Mismatch or not Expected.is_relative_to(Sdk) or Actual != Expected
			CheckDeadline()
			if(Mismatch or SdkPath.resolve() != Sdk):
				# No metadata/cache rows exist yet. Close/drain failures are fatal.
				self.finish_metadata_transport(CheckDeadline, Restart=True)
				return None, Executions
		CheckDeadline()
		return Names, Executions

	def inventory_impl(self, Header, Deadline, ManyHeaders=None, CheckSources=None, CheckProjections=None, ManyPhase=None):
		if(getattr(self, "DevelopmentMetadataCache", None) is None):
			if(ManyPhase is None):
				return self._inventory_impl_with_artifact_io(Header, Deadline, ManyHeaders, CheckSources, CheckProjections)
			return self._inventory_impl_with_artifact_io(Header, Deadline, ManyHeaders, CheckSources, CheckProjections, ManyPhase=ManyPhase)
		Scope = _InventoryArtifactIO()
		try:
			if(ManyPhase is None):
				return self._inventory_impl_with_artifact_io(Header, Deadline, ManyHeaders, CheckSources, CheckProjections, Scope)
			return self._inventory_impl_with_artifact_io(Header, Deadline, ManyHeaders, CheckSources, CheckProjections, Scope, ManyPhase=ManyPhase)
		finally:
			Scope.close()

	def _inventory_impl_with_artifact_io(self, Header, Deadline, ManyHeaders=None, CheckSources=None, CheckProjections=None, _ArtifactIO=None, ManyPhase=None):
		Directory = self.Runtime.LogDir / ("imports-" + uuid.uuid4().hex)
		Directory.mkdir(parents=True)
		from verify_lean_project import valid_name
		Development = getattr(self, "DevelopmentMetadataCache", None) is not None
		self.MetadataCacheLastSummary = None
		ProjectionSummaries, ProjectionInventories = {}, {}
		ConsumedProjections = None
		PendingProjections, PublishedProjectionPaths, ProjectionEvidenceBindings = [], [], []
		if(ManyHeaders is not None and ManyPhase is None):
			ManyPhase = "final-forest-completion"
		if((ManyHeaders is None and ManyPhase is not None)
			or (ManyHeaders is not None and (type(ManyPhase) is not str
				or ManyPhase not in ("final-forest-completion", "same-action-forest-recheck")
				or not Development or not callable(CheckSources) or not callable(CheckProjections) or Header != ""))):
			raise ProtocolFailure("multi-source inventory requires explicit forest development mode")

		def check_deadline():
			Remaining = Deadline - time.monotonic()
			if(Remaining <= 0):
				raise ProtocolFailure("compiled import inventory exceeded its action timeout")
			return Remaining

		if(_ArtifactIO is not None):
			_ArtifactIO.bind(check_deadline)

		def require_projection_evidence(Published=False):
			for Pending, Complete, Digest in ProjectionEvidenceBindings:
				check_deadline()
				File = Complete if Published else Pending
				if(not File.is_file() or sha256_file(File) != Digest):
					raise ProtocolFailure("final forest consumed metadata evidence bytes changed")
				check_deadline()

		def initial_name(Name):
			Value = ["anonymous"]
			for Part in Name.split("."):
				Value = ["str", Value, Part]
			return Value

		def name_expression(Value):
			if(not isinstance(Value, list) or not Value):
				raise ProtocolFailure("invalid compiled import Name metadata")
			if(Value == ["anonymous"]):
				return "Name.anonymous"
			if(len(Value) == 3 and Value[0] == "str" and isinstance(Value[2], str)):
				return "(Name.str " + name_expression(Value[1]) + " " + json.dumps(Value[2], ensure_ascii=False) + ")"
			if(len(Value) == 3 and Value[0] == "num" and type(Value[2]) is int and Value[2] >= 0):
				return "(Name.num " + name_expression(Value[1]) + " " + str(Value[2]) + ")"
			raise ProtocolFailure("invalid compiled import Name constructor")

		BundleMode, ResolutionHints = False, {}
		if(Development):
			Context = self.metadata_context(check_deadline)
			if(ManyHeaders is not None):
				CheckSources(check_deadline)
			check_deadline()
			ProducerRows, ProducerHeaderExecution = self.metadata_roots(Context["metadata_producer"]["header"], Directory / "producer-header", check_deadline)
			ProducerRoots = [Row["name"] for Row in ProducerRows]
			Transport = getattr(self, "DevelopmentMetadataTransport", None)
			BundleMode = (type(Transport) is _CanonicalDevelopmentMetadataTransport
				and getattr(Transport, "InventoryBundleVersion", None) == "v1")
			CacheContext = {Key: Value for Key, Value in Context.items() if Key != "sources"}
			ProducerEpoch, ProducerExecutions = self.producer_binding_epoch(ProducerRoots, CacheContext, Directory / "producer-recheck", check_deadline)
			EligibleEpoch = ProducerEpoch
			if(BundleMode and ProducerEpoch is not None):
				# Locations only. Every selected provider is freshly hashed below;
				# the bound compiler compares its own fresh resolution before reading.
				ResolutionHints.update((import_name_key(Row["name"]), Row["resolution"])
					for Row in self.DevelopmentProducerBinding["payload"]["bindings"])
			ProducerStage = "discovery" if ProducerEpoch is None else "candidate"
			DiscoveryBinding = None
			CandidateRoots = []
			StagedCache, ObservedBindings = {}, []
			Summary = {"schema": "development-import-metadata-cache/v1", "scope": "development-only metadata reuse; reused metadata is not a new kernel check of imports or an exact-root acceptance", "exact_root_passed": False,
				"header_sha256": hash_bytes(Header.encode("utf-8")), "root_imports": [], "producer_imports": ProducerRows, "source_epoch_sha256": hash_json(Context["sources"]),
				"producer": CacheContext, "cache_hits": 0, "metadata_reads": 0, "batch_limit": IMPORT_METADATA_BATCH_SIZE,
				"resolution_batch_limit": DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE,
				"header_execution": None, "producer_header_execution": ProducerHeaderExecution,
				"producer_preconsumption_sha256": ProducerEpoch, "producer_discovery": None, "producer_validation": None,
				"producer_recheck_executions": ProducerExecutions, "resolution_executions": [], "metadata_executions": []}
			if(BundleMode):
				Summary["inventory_bundle"] = {"schema": "lean-development-inventory-bundle/v1",
					"provider_limit": 512, "region_chunk_provider_limit": 128,
					"scalar_session_request_limit": DEVELOPMENT_METADATA_SESSION_REQUEST_LIMIT,
					"scope": "one actual wire request and response; prefetch is location-only, never metadata/hash authority"}
			if(ManyHeaders is not None):
				Summary.update(schema="development-import-metadata-multi-cache/v1", phase=ManyPhase,
					header_sha256=hash_json(ManyHeaders), consumer_projections=[], source_headers=[],
					summary_manifest=str(Directory / "development-metadata-cache.json"))

			def producer_binding_for(CheckedModules, CheckedBindings):
				ProducerKeys = metadata_reachable(CheckedModules, ProducerRoots)
				ProducerModules = [{Key: Value for Key, Value in Module.items() if Key != "provider_scopes"}
					for Module in CheckedModules if import_name_key(Module["name"]) in ProducerKeys]
				ProducerBindings = [{"name": Row["name"], "resolution": Row, "artifacts": Binding}
					for Row, Binding in CheckedBindings if import_name_key(Row["name"]) in ProducerKeys]
				ProducerModules.sort(key=lambda Module: import_name_key(Module["name"]))
				ProducerBindings.sort(key=lambda Binding: import_name_key(Binding["name"]))
				if(len(ProducerModules) != len(ProducerBindings)):
					raise ProtocolFailure("incomplete pre-consumption metadata producer bindings")
				Payload = {"context": CacheContext, "roots": ProducerRoots, "modules": ProducerModules, "bindings": ProducerBindings}
				return {"payload": Payload, "sha256": hash_json(Payload)}

			def require_current_rows(CheckedModules, CheckedBindings, Label, FinishTransport=False):
				for Start in range(0, len(CheckedBindings), DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE):
					GroupBindings = CheckedBindings[Start:Start + DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE]
					CurrentBindings = self.metadata_artifact_bindings([Row for Row, _ in GroupBindings], check_deadline)
					for Current, (_, Binding) in zip(CurrentBindings, GroupBindings):
						if(Current != Binding):
							raise ProtocolFailure("import artifact bytes changed during full inventory completion")
				Executions = []
				for Start in range(0, len(CheckedModules), DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE):
					Group = CheckedModules[Start:Start + DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE]
					FinalRows, FinalExecution = self.resolve_metadata_names([Module["name"] for Module in Group], Directory / (Label + "-" + str(Start)), check_deadline)
					Executions.append(FinalExecution)
					CurrentBindings = self.metadata_artifact_bindings(FinalRows, check_deadline)
					for Module, Resolution, (_, Binding), Current in zip(Group, FinalRows, CheckedBindings[Start:Start + DEVELOPMENT_METADATA_RESOLUTION_BATCH_SIZE], CurrentBindings):
						self.validate_resolved_metadata(Module, Resolution)
						if(Current != Binding):
							raise ProtocolFailure("import provider path or bytes changed during full inventory completion")
				if(FinishTransport and type(getattr(self, "DevelopmentMetadataTransport", None))
					is _CanonicalDevelopmentMetadataTransport):
					# Drain the canonical producer before slow fresh-context work.
					# Custom/subclass transports retain their original final finish.
					self.finish_metadata_transport(check_deadline)
				if(self.metadata_context(check_deadline) != Context):
					raise ProtocolFailure("source, environment, paths or loaded tools changed during compiled import inventory")
				check_deadline()
				return Executions

			def candidate_header():
				if(ManyHeaders is None):
					RootRows, HeaderExecution = self.metadata_roots(Header, Directory / "header", check_deadline)
					Summary["root_imports"] = RootRows
					Summary["header_execution"] = HeaderExecution
					return [Row["name"] for Row in RootRows]
				Roots, HeaderInventories = [], []
				for Index, SourceHeader in enumerate(ManyHeaders):
					CheckSources(check_deadline)
					RootRows, HeaderExecution = self.metadata_roots(SourceHeader["text"], Directory / ("header-" + str(Index)), check_deadline)
					CheckSources(check_deadline)
					HeaderInventories.append({"key": SourceHeader["key"], "header_sha256": hash_bytes(SourceHeader["text"].encode("utf-8")),
						"root_imports": RootRows, "header_execution": HeaderExecution})
					Roots.extend(Row["name"] for Row in RootRows)
				Summary["source_headers"] = HeaderInventories
				Summary["root_imports"] = [Row for Inventory in HeaderInventories for Row in Inventory["root_imports"]]
				return Roots
			if(ProducerStage == "candidate"):
				CandidateRoots = candidate_header()
				Roots = CandidateRoots + ProducerRoots
			else:
				Roots = ProducerRoots
		else:
			ModuleNames = ["Init"] + [valid_name(Name) for Name in Header.replace("import ", "").split()]
			Roots = [initial_name(Name) for Name in ModuleNames]
		Schedule = None
		# A/B route: keep the existing original-roots traversal. Optional SDK
		# scheduling hints are not consumed; all fresh metadata checks remain.
		Pending = list(Roots if Schedule is None else Schedule)
		if(BundleMode and EligibleEpoch is not None):
			# The original producer_binding_epoch has just rechecked this whole graph.
			# Seed only its Names; original current lookup, fresh hashes, graph and
			# complete producer equality still decide every row, including cache hits.
			Pending = [Module["name"] for Module in self.DevelopmentProducerBinding["payload"]["modules"]] + Pending
		Seen = set()
		Modules = []
		BatchIndex = 0
		while(Pending or (Development and ProducerStage != "candidate")):
			check_deadline()
			if(not Pending):
				validate_metadata_graph(Modules, ProducerRoots)
				Executions = require_current_rows(Modules, ObservedBindings, "producer-" + ProducerStage + "-completion")
				StageBinding = producer_binding_for(Modules, ObservedBindings)
				if(ProducerStage == "discovery"):
					# Discovery identifies every provider but its early rows are not yet
					# proven to come from that complete epoch. Reobserve them all fresh.
					DiscoveryBinding = StageBinding
					if(BundleMode):
						ResolutionHints.update((import_name_key(Row["name"]), Row) for Row, _ in ObservedBindings)
					ProducerEpoch = StageBinding["sha256"]
					Summary["producer_discovery"] = {"module_count": len(Modules), "metadata_reads": Summary["metadata_reads"], "cache_hits": 0,
						"provisional_sha256": ProducerEpoch, "completion_executions": Executions}
					# Discard the discovery producer process as well as its early rows.
					# Validation starts a fresh producer under the now complete epoch.
					self.finish_metadata_transport(check_deadline, Restart=True)
					ProducerStage = "validation"
					Pending, Seen, Modules, ObservedBindings, StagedCache = [Module["name"] for Module in DiscoveryBinding["payload"]["modules"]], set(), [], [], {}
					BatchIndex = 0
					continue
				if(StageBinding != DiscoveryBinding):
					raise ProtocolFailure("metadata producer epoch changed during discovery validation; retry without consuming discovery rows")
				Summary["producer_validation"] = {"module_count": len(Modules),
					"metadata_reads": Summary["metadata_reads"] - Summary["producer_discovery"]["metadata_reads"], "cache_hits": 0,
					"sha256": ProducerEpoch, "completion_executions": Executions}
				Summary["producer_preconsumption_sha256"] = ProducerEpoch
				# Only rows freshly read against the full discovery seal survive.
				# Keep their bindings and recheck all of them again at final completion.
				ProducerStage = "candidate"
				CandidateRoots = candidate_header()
				Roots = CandidateRoots + ProducerRoots
				Pending = list(Roots)
				BatchIndex = 0
				continue
			Names = []
			NameValues = []
			while(Pending and len(Names) < (512 if BundleMode else IMPORT_METADATA_BATCH_SIZE)):
				Name = Pending.pop()
				Key = json.dumps(Name, ensure_ascii=False, separators=(",", ":"))
				if(Key in Seen):
					continue
				Expression = name_expression(Name)
				Seen.add(Key)
				Names.append(Expression)
				NameValues.append(Name)
			if(not Names):
				continue
			BatchName = "producer-" + ProducerStage + "-batch-" if Development and ProducerStage != "candidate" else "batch-"
			Batch = Directory / (BatchName + str(BatchIndex))
			Batch.mkdir()
			BatchIndex += 1
			ReadNames = list(Names)
			if(Development):
				if(BundleMode):
					Unknown = [Name for Name in NameValues if import_name_key(Name) not in ResolutionHints]
					if(Unknown):
						FreshRows, ResolutionExecution = self.resolve_metadata_names(Unknown, Batch / "resolution", check_deadline)
						Summary["resolution_executions"].append(ResolutionExecution)
						ResolutionHints.update((import_name_key(Row["name"]), Row) for Row in FreshRows)
					Resolved = [ResolutionHints[import_name_key(Name)] for Name in NameValues]
				else:
					Resolved, ResolutionExecution = self.resolve_metadata_names(NameValues, Batch / "resolution", check_deadline)
					Summary["resolution_executions"].append(ResolutionExecution)
				# This full fresh prehash is never replaced by a prefetch or cache.
				Bindings = self.metadata_artifact_bindings(Resolved, check_deadline)
				CacheBindings = [{"context": CacheContext, "name": Name, "resolution": Row, "artifacts": Binding}
					for Name, Row, Binding in zip(NameValues, Resolved, Bindings)]
				CacheKeys = [hash_json({"producer_epoch": ProducerEpoch, "binding": Binding}) for Binding in CacheBindings]
				CachedRows, MissingIndices = {}, []
				for Index, CacheKey in enumerate(CacheKeys):
					Cached = self.DevelopmentMetadataCache.get(CacheKey) if EligibleEpoch is not None and ProducerStage == "candidate" else None
					if(Cached is None):
						MissingIndices.append(Index)
						continue
					if(not isinstance(Cached, dict) or Cached.get("cache_key") != CacheKey
						or Cached.get("metadata_sha256") != hash_json(Cached.get("metadata"))):
						raise ProtocolFailure("invalid development compiled metadata cache entry")
					CachedRows[Index] = json.loads(json.dumps(Cached["metadata"], ensure_ascii=False))
				ReadNames = [Names[Index] for Index in MissingIndices]
				Summary["cache_hits"] += len(CachedRows)
				Summary["metadata_reads"] += len(ReadNames)
			FilePath = Batch / "Inventory.lean"
			Output = Batch / "imports.json"
			# A process retains all regions until exit. Constructor JSON copies the
			# complete values; consumed artifact paths remain explicit for final checks.
			Code = '''import Lean
open Lean Elab Command

private def lean_verify_import_name_json : Name → Json
  | .anonymous => Json.arr #[toJson "anonymous"]
  | .str Parent Value => Json.arr #[toJson "str", lean_verify_import_name_json Parent, toJson Value]
  | .num Parent Value => Json.arr #[toJson "num", lean_verify_import_name_json Parent, toJson Value]

run_cmd do
  let DirectNames : Array Name := NAME_ARRAY
  let mut Regions : Array CompactedRegion := #[]
  let mut Modules : Array Json := #[]
  for Name in DirectNames do
    let File ← findOLean Name
    let mut Parts := #[File]
    let Server := System.FilePath.mk (File.toString ++ ".server")
    if ← Server.pathExists then
      Parts := Parts.push Server
      let Private := System.FilePath.mk (File.toString ++ ".private")
      if ← Private.pathExists then
        Parts := Parts.push Private
    let Loaded ← readModuleDataParts Parts
    let some (PublicData, _) := Loaded[0]? | throwError "missing data file for module {Name}"
    let MainIndex := if PublicData.isModule then 2 else 0
    let some (Data, _) := Loaded[MainIndex]? | throwError "missing data file for module {Name}"
    for (_, Region) in Loaded do
      Regions := Regions.push Region
    let Interpreter := File.withExtension "ir"
    let HasInterpreter ← Interpreter.pathExists
    if HasInterpreter then
      let (_, Region) ← readModuleData Interpreter
      Regions := Regions.push Region
    else if Data.isModule then
      throwError "missing IR data file for module {Name}"
    let Imports := Data.imports.map fun Dependency => lean_verify_import_name_json Dependency.module
    Modules := Modules.push (Json.mkObj [("module", toJson Name.toString),
      ("olean", toJson File.toString), ("imports", Json.arr Imports),
      ("parts", toJson (Parts.map fun Part => Part.toString)),
      ("is_module", toJson PublicData.isModule), ("ir_required", toJson Data.isModule),
      ("ir", if HasInterpreter then toJson Interpreter.toString else Json.null)])
  IO.FS.writeFile OUTPUT_FILE (Json.arr Modules |>.compress)
  IO.println ("LEAN_IMPORT_METADATA_BATCH_REGIONS " ++ toString Regions.size)
'''
			if(Development):
				Code = Code.replace('    Modules := Modules.push (Json.mkObj [("module", toJson Name.toString),', '''    let Kinds := Data.imports.map fun Dependency => Json.mkObj [
      ("name", lean_verify_import_name_json Dependency.module), ("import_all", toJson Dependency.importAll),
      ("is_exported", toJson Dependency.isExported), ("is_meta", toJson Dependency.isMeta)]
    Modules := Modules.push (Json.mkObj [("module", toJson Name.toString),
      ("name", lean_verify_import_name_json Name), ("import_kinds", Json.arr Kinds),''', 1)
			assert Code.count("OUTPUT_FILE") == Code.count("NAME_ARRAY") == 1
			# Substitute the output first and each literal site once. Imported names
			# and output paths may themselves contain either marker without expansion.
			Code = Code.replace("IO.FS.writeFile OUTPUT_FILE ", "IO.FS.writeFile " + json.dumps(tool_path(Output, self.Runtime.Command)) + " ", 1)
			Code = Code.replace("let DirectNames : Array Name := NAME_ARRAY", "let DirectNames : Array Name := #[" + ", ".join(ReadNames) + "]", 1)
			Loaded = []
			if(BundleMode):
				from lean_runtime import metadata_bundle_response
				FilePath.write_text(Code, encoding="utf-8")
				Epoch = hash_json({"context": CacheContext, "producer_epoch": ProducerEpoch, "stage": ProducerStage})
				Payload = {"names": NameValues, "read_names": [NameValues[Index] for Index in MissingIndices],
					"expected": Resolved, "epoch": Epoch}
				# request() performs fresh compiler resolution before any metadata,
				# rejects a path/presence mismatch, and resolves every provider again.
				Result = self.metadata_session_request("inventory_bundle", Payload, Output, FilePath, check_deadline)
				check_deadline()
				BundleRows = json.loads(Output.read_text(encoding="utf-8"))
				Bundle = metadata_bundle_response(Payload, BundleRows, Result["regions"])
				Summary["resolution_executions"].append(Result)
				if(ReadNames):
					Summary["metadata_executions"].append(Result)
				Loaded = Bundle["metadata"]
				ResolutionHints.update((import_name_key(Row["name"]), Row) for Row in Bundle["after"] + Bundle["prefetch"])
				check_deadline()
			elif(ReadNames):
				FilePath.write_text(Code, encoding="utf-8")
				if(Development and getattr(self, "DevelopmentMetadataTransport", None) is not None):
					Result = self.metadata_session_request("metadata", {"names": [NameValues[Index] for Index in MissingIndices]}, Output, FilePath, check_deadline)
				else:
					Result = self.Runtime.execute([tool_path(FilePath, self.Runtime.Command)], check_deadline())
				check_deadline()
				if(result_status(Result) != "passed" or not Output.is_file()):
					raise ProtocolFailure("cannot bind imported artifacts: " + full_output(Result)[-1000:])
				Loaded = json.loads(Output.read_text(encoding="utf-8"))
				check_deadline()
				if(not isinstance(Loaded, list) or len(Loaded) != len(ReadNames)):
					raise ProtocolFailure("incomplete compiled import metadata batch")
				if(Development):
					Summary["metadata_executions"].append(Result)
			if(Development):
				NewRows = dict(zip(MissingIndices, Loaded))
				Loaded = [CachedRows[Index] if Index in CachedRows else NewRows[Index] for Index in range(len(Names))]
			AfterBindings = self.metadata_artifact_bindings(Resolved, check_deadline) if Development else None
			for Index, Module in enumerate(Loaded):
				check_deadline()
				if(not isinstance(Module, dict) or not isinstance(Module.get("module"), str)
					or not isinstance(Module.get("olean"), str) or not isinstance(Module.get("imports"), list)
					or not isinstance(Module.get("parts"), list) or type(Module.get("is_module")) is not bool
					or type(Module.get("ir_required")) is not bool or not (Module.get("ir") is None or isinstance(Module.get("ir"), str))):
					raise ProtocolFailure("invalid compiled import artifact metadata")
				Parts = Module["parts"]
				ExpectedParts = [Module["olean"] + Suffix for Suffix in ("", ".server", ".private")]
				if(not Parts or Parts != ExpectedParts[:len(Parts)] or len(Parts) > 3
					or (Module["is_module"] and len(Parts) != 3) or (Module["ir_required"] and Module["ir"] is None)):
					raise ProtocolFailure("incomplete consumed import artifact metadata")
				if(Development):
					self.validate_resolved_metadata(Module, Resolved[Index])
					After = AfterBindings[Index]
					if(After != Bindings[Index]):
						raise ProtocolFailure("import artifact bytes changed during metadata observation")
					ObservedBindings.append((Resolved[Index], After))
					Copied = json.loads(json.dumps(Module, ensure_ascii=False))
					StagedCache[CacheKeys[Index]] = {"binding": CacheBindings[Index], "metadata_sha256": hash_json(Copied), "metadata": Copied}
				Pending.extend(Module["imports"])
				Keys = ("module", "olean", "parts", "is_module", "ir_required", "ir", "name", "imports", "import_kinds") if Development else ("module", "olean", "parts", "is_module", "ir_required", "ir")
				try:
					Modules.append({Key: Module[Key] for Key in Keys})
				except KeyError as Failure:
					raise ProtocolFailure("incomplete compiled import Name/kind metadata") from Failure
		if(Development):
			validate_metadata_graph(Modules, Roots)
			# Producer discovery and candidate traversal can visit shared providers
			# in different orders. Bind/output the same exact Name order in both.
			Ordered = sorted(zip(Modules, ObservedBindings), key=lambda Pair: import_name_key(Pair[0]["name"]))
			Modules, ObservedBindings = [Pair[0] for Pair in Ordered], [Pair[1] for Pair in Ordered]
			CandidateKeys = metadata_reachable(Modules, CandidateRoots)
			ProducerKeys = metadata_reachable(Modules, ProducerRoots)
			for Module in Modules:
				Module["provider_scopes"] = (["candidate"] if import_name_key(Module["name"]) in CandidateKeys else []) + (["metadata-producer"] if import_name_key(Module["name"]) in ProducerKeys else [])
			# End the active traversal producer before Python-side staging.
			# Later resolution-after requests start the replacement lazily.
			Transport = getattr(self, "DevelopmentMetadataTransport", None)
			if(getattr(Transport, "Process", None) is not None):
				self.finish_metadata_transport(check_deadline, Restart=True)
		PendingOutput = Directory / "imports.pending.json"
		CompleteOutput = Directory / "imports.json"
		check_deadline()
		write_json(PendingOutput, Modules)
		check_deadline()
		Inventory = {}
		for Module in Modules:
			Prefix = "metadata-producer:" if Development and "candidate" not in Module["provider_scopes"] else ""
			for Index, Part in enumerate(Module["parts"]):
				check_deadline()
				FilePath = host_path(Part)
				if(not FilePath.is_file()):
					raise ProtocolFailure("imported artifact is missing: " + str(FilePath))
				check_deadline()
				ArtifactKey = Prefix + Module["module"] + ("", ".server", ".private")[Index]
				if(Development and ArtifactKey in Inventory and Inventory[ArtifactKey] != str(FilePath)):
					raise ProtocolFailure("ambiguous compiled import artifact inventory key")
				Inventory[ArtifactKey] = str(FilePath)
			if(Module["ir"] is not None):
				check_deadline()
				Interpreter = host_path(Module["ir"])
				if(not Interpreter.is_file()):
					raise ProtocolFailure("imported artifact is missing: " + str(Interpreter))
				check_deadline()
				if(Development):
					ArtifactKey = Prefix + Module["module"] + ".ir"
					if(ArtifactKey in Inventory and Inventory[ArtifactKey] != str(Interpreter)):
						raise ProtocolFailure("ambiguous compiled import artifact inventory key")
					Inventory[ArtifactKey] = str(Interpreter)
		if(Development and ManyHeaders is not None):
			CheckSources(check_deadline)
			BatchManifestHash = sha256_file(PendingOutput)
			Summary["manifest_sha256"] = BatchManifestHash
			Summary["manifest"] = str(CompleteOutput)
			ProjectionEvidenceBindings.append((PendingOutput, CompleteOutput, BatchManifestHash))
			for Index, HeaderInventory in enumerate(Summary["source_headers"]):
				check_deadline()
				Key = HeaderInventory["key"]
				Projection = self.project_inventory(Modules, ObservedBindings, HeaderInventory["root_imports"], ProducerRoots, check_deadline)
				Manifest = Directory / ("consumer-" + str(Index) + ".imports.json")
				ProjectionSummaryPath = Directory / ("consumer-" + str(Index) + ".summary.json")
				PendingManifest = Manifest.with_name(Manifest.stem + ".pending.json")
				PendingSummary = ProjectionSummaryPath.with_name(ProjectionSummaryPath.stem + ".pending.json")
				write_json(PendingManifest, Projection["modules"])
				check_deadline()
				ProjectionSummary = {"schema": "development-import-metadata-projection/v1", "phase": ManyPhase,
					"scope": "exact per-source projection of one completed union inventory; not a separate producer or kernel execution",
					"exact_root_passed": False, "consumer": Key, "header_sha256": HeaderInventory["header_sha256"],
					"root_imports": HeaderInventory["root_imports"], "header_execution": HeaderInventory["header_execution"],
					"producer_imports": Summary["producer_imports"], "producer_preconsumption_sha256": ProducerEpoch,
					"source_epoch_sha256": Summary["source_epoch_sha256"], "module_count": len(Projection["modules"]),
					"candidate_provider_count": Projection["candidate_provider_count"], "metadata_producer_provider_count": Projection["metadata_producer_provider_count"],
					"artifact_bindings_sha256": hash_json(Projection["bindings"]), "manifest": str(Manifest),
					"manifest_sha256": sha256_file(PendingManifest), "summary": str(ProjectionSummaryPath),
					"batch_manifest": str(CompleteOutput), "batch_manifest_sha256": BatchManifestHash,
					"batch_summary": str(Directory / "development-metadata-cache.json")}
				write_json(PendingSummary, ProjectionSummary)
				check_deadline()
				ProjectionSummaries[Key] = ProjectionSummary
				ProjectionInventories[Key] = Projection["inventory"]
				PendingProjections.extend([(PendingManifest, Manifest), (PendingSummary, ProjectionSummaryPath)])
				PublishedProjectionPaths.extend([Manifest, ProjectionSummaryPath])
				SummaryHash = sha256_file(PendingSummary)
				ProjectionEvidenceBindings.extend([(PendingManifest, Manifest, ProjectionSummary["manifest_sha256"]),
					(PendingSummary, ProjectionSummaryPath, SummaryHash)])
				Summary["consumer_projections"].append({"consumer": Key, "manifest": str(Manifest), "manifest_sha256": ProjectionSummary["manifest_sha256"],
					"summary": str(ProjectionSummaryPath), "summary_sha256": SummaryHash})
			CheckSources(check_deadline)
			ReadPaths = {str(Complete.resolve()): str(Pending.resolve()) for Pending, Complete in PendingProjections}
			ReadPaths[str(CompleteOutput.resolve())] = str(PendingOutput.resolve())
			ConsumedProjections = CheckProjections({"inventories": ProjectionInventories, "projections": ProjectionSummaries, "batch_summary": Summary}, ReadPaths, check_deadline)
			ExpectedConsumers = [Row["key"] for Row in ManyHeaders]
			if(not isinstance(ConsumedProjections, dict) or set(ConsumedProjections) != {"inputs", "consumers"}
				or not isinstance(ConsumedProjections["inputs"], dict) or list(ConsumedProjections["inputs"]) != ExpectedConsumers
				or not isinstance(ConsumedProjections["consumers"], dict) or list(ConsumedProjections["consumers"]) != ExpectedConsumers):
				raise ProtocolFailure("incomplete final forest independent consumer checks")
			ConsumedProjections = json.loads(json.dumps(ConsumedProjections, ensure_ascii=False))
			require_projection_evidence()
			CheckSources(check_deadline)
		if(Development):
			Summary["resolution_after_executions"] = require_current_rows(Modules, ObservedBindings, "resolution-after", FinishTransport=True)
			if(_ArtifactIO is not None):
				_ArtifactIO.close()
				check_deadline()
			Summary["module_count"] = len(Modules)
			Summary["candidate_provider_count"] = len(CandidateKeys)
			Summary["metadata_producer_provider_count"] = len(ProducerKeys)
			ProducerBinding = producer_binding_for(Modules, ObservedBindings)
			if(ProducerEpoch is None or ProducerBinding["sha256"] != ProducerEpoch):
				raise ProtocolFailure("metadata producer epoch changed after cache eligibility; retry against the current producer without rebinding cached rows")
			Transport = getattr(self, "DevelopmentMetadataTransport", None)
			self.finish_metadata_transport(check_deadline)
			if(type(Transport) is _CanonicalDevelopmentMetadataTransport):
				# A successful closed-session finish only checks its deadline. Retain
				# the original post-context disk-source/current-root validation too.
				try:
					Transport.require_current()
					check_deadline()
				except (OSError, ValueError) as Failure:
					raise ProtocolFailure(str(Failure)) from Failure
			# Completion and cleanup are part of the same action deadline and source
			# epoch. Never publish complete evidence while a producer is still alive.
			if(self.metadata_context(check_deadline) != Context):
				raise ProtocolFailure("source, environment, paths or loaded tools changed during metadata session completion")
			if(ManyHeaders is not None):
				CheckSources(check_deadline)
				require_projection_evidence()
			if(self.MetadataTransportRecords):
				Summary["metadata_transport"] = {"scope": "development-only bounded metadata IO; no new per-request kernel execution", "sessions": self.MetadataTransportRecords}
			FinalCache = {}
			for Entry in StagedCache.values():
				check_deadline()
				CacheKey = hash_json({"producer_epoch": ProducerBinding["sha256"], "binding": Entry.pop("binding")})
				Entry["cache_key"] = CacheKey
				FinalCache[CacheKey] = Entry
			Summary["metadata_producer_artifacts_sha256"] = ProducerBinding["sha256"]
			Summary["metadata_producer_binding"] = str(Directory / "development-producer-binding.json")
			write_json(Directory / "development-producer-binding.pending.json", ProducerBinding)
			Summary["artifact_bindings_sha256"] = hash_json(ObservedBindings)
			Summary["manifest"] = str(CompleteOutput)
			write_json(Directory / "development-metadata-cache.pending.json", Summary)
			if(ManyHeaders is not None):
				for Name in ("development-producer-binding", "development-metadata-cache"):
					check_deadline()
					Pending = Directory / (Name + ".pending.json")
					ProjectionEvidenceBindings.append((Pending, Directory / (Name + ".json"), sha256_file(Pending)))
				require_projection_evidence()
		check_deadline()
		try:
			if(Development):
				for Pending, Complete in PendingProjections:
					check_deadline()
					os.replace(Pending, Complete)
					check_deadline()
				os.replace(Directory / "development-producer-binding.pending.json", Directory / "development-producer-binding.json")
				check_deadline()
				os.replace(Directory / "development-metadata-cache.pending.json", Directory / "development-metadata-cache.json")
				check_deadline()
			# The inventory name is the final completion marker, after all sidecars.
			os.replace(PendingOutput, CompleteOutput)
			check_deadline()
			if(ManyHeaders is not None):
				CheckSources(check_deadline)
				require_projection_evidence(Published=True)
			check_deadline()
		except BaseException as Failure:
			# A rename can finish before its caller reports failure. Inspect every
			# action-local complete path, including the failed publication target.
			Suffix = ".timeout.json" if isinstance(Failure, ProtocolFailure) else ".publication-failed.json"
			PublishedPaths = [CompleteOutput, *PublishedProjectionPaths]
			if(Development):
				PublishedPaths.extend(Directory / Name for Name in ("development-metadata-cache.json", "development-producer-binding.json"))
			for Published in PublishedPaths:
				if(Published.is_file()):
					try:
						os.replace(Published, Published.with_name(Published.stem + Suffix))
					except OSError:
						# If renaming is unavailable, remove only this generated marker.
						# Failure to remove propagates; it never commits the cache.
						Published.unlink(missing_ok=True)
			raise
		if(Development):
			self.DevelopmentMetadataCache = FinalCache
			self.DevelopmentProducerBinding = ProducerBinding
			self.MetadataCacheLastSummary = Summary
		if(ManyHeaders is not None):
			return {"inventories": ProjectionInventories, "projections": ProjectionSummaries, "batch_summary": Summary, "consumed": ConsumedProjections}
		return Inventory


	def dependency_key(self, FilePath, Text):
		Header = self.import_header(Text)
		if(Header != self.ImportHeader):
			self.ImportInventory.update(self.inventory(Header))
			self.ImportHeader = Header
		Digest = sha256_file if getattr(self, "DevelopmentMetadataCache", None) is not None else self.HashCache.digest
		Imports = {Name: Digest(File) if Path(File).is_file() else None for Name, File in self.ImportInventory.items()}
		Inputs = source_snapshot(self.Runtime.Root, [self.Runtime.LogDir])
		self.OpenFiles.add(str(FilePath.relative_to(self.Runtime.Root)))
		Dependencies = {Name: Digest for Name, Digest in Inputs.items() if Name != str(FilePath.relative_to(self.Runtime.Root))}
		self.Runtime.Environment = None
		self.Environment = self.Runtime.environment()
		return hash_json({"environment": self.Environment["sha256"], "imports": Imports, "inputs": Dependencies})

	def cli_feedback(self, FilePath, Text, Action, Reason=None):
		from lean_runtime import run
		Result = run(self.Runtime.Command + ["--json", "--stdin", tool_path(FilePath, self.Runtime.Command)], self.Runtime.Root, self.Timeout, self.Runtime.LogDir, self.Runtime.command_env(), Text)
		Diagnostics = []
		Unparsed = []
		for Line in full_output(Result).splitlines():
			try:
				Value = json.loads(Line)
				Diagnostics.append(Value)
			except ValueError:
				Unparsed.append(Line)
		return {"status": result_status(Result), "backend": "cli", "source_sha256": hash_bytes(Text.encode()), "file": str(FilePath), "diagnostics": Diagnostics, "unparsed_output": Unparsed[-20:], "execution": Result, "fallback_reason": Reason, "requested_action": Action, "unsupported": [] if Action == "diagnostics" else [Action], "exact_root_passed": False, "scope": "current buffer compilation; semantic and root closure unexamined"}

	def query(self, Request):
		Action = Request.get("action", "diagnostics")
		if(Action == "close"):
			self.close()
			return {"status": "closed"}
		if(Action == "restart"):
			self.close()
			self.ImportHeader = None
			self.ImportInventory = {}
			self.DependencyKey = None
			self.HashCache = ArtifactHashCache()
			if(getattr(self, "DevelopmentMetadataCache", None) is not None):
				self.DevelopmentMetadataCache = {}
				self.DevelopmentProducerBinding = None
			self.MetadataCacheLastSummary = None
			return {"status": "restarted", "cache": "discarded"}
		if(Action not in ("diagnostics", "goals", "hover", "definition", "symbols")):
			raise ValueError("unknown feedback action")
		FilePath = (self.Runtime.Root / Request["file"]).resolve()
		if(not FilePath.is_relative_to(self.Runtime.Root)):
			raise ValueError("feedback file must be inside the project")
		Text = Request.get("text")
		if(Text is None):
			Text = FilePath.read_text(encoding="utf-8-sig")
		InitialDiskHash = sha256_file(FilePath) if FilePath.is_file() else None
		InitialInputs = source_snapshot(self.Runtime.Root, [self.Runtime.LogDir])
		self.Runtime.Environment = None
		self.Environment = self.Runtime.environment()
		if(self.Backend == "cli"):
			Result = self.cli_feedback(FilePath, Text, Action)
		else:
			MetadataPhase = False
			try:
				MetadataPhase = True
				Key = self.dependency_key(FilePath, Text)
				MetadataPhase = False
				if(self.Server and Key != self.DependencyKey):
					self.close()
				self.DependencyKey = Key
				if(self.Server is None):
					self.Server = LeanLsp(self.Runtime, self.Timeout)
				Result = self.Server.feedback(FilePath, Text, Action, Request.get("line", 0), Request.get("character", 0), Request.get("query", ""))
				Result["dependency_sha256"] = Key
				MetadataPhase = True
				FinalKey = self.dependency_key(FilePath, Text)
				MetadataPhase = False
				if(Key != FinalKey):
					Result.update(status="stale", reason="dependencies changed while computing feedback")
					self.close()
			except (OSError, ProtocolFailure, ValueError) as Failure:
				self.close()
				if(MetadataPhase and getattr(self, "DevelopmentMetadataCache", None) is not None):
					Result = {"status": "unavailable", "backend": "metadata", "reason": str(Failure), "metadata_failure": True, "exact_root_passed": False}
				elif(self.Backend == "lsp"):
					return {"status": "unavailable", "backend": "lsp", "reason": str(Failure), "exact_root_passed": False}
				else:
					Result = self.cli_feedback(FilePath, Text, Action, str(Failure))
		FinalDiskHash = sha256_file(FilePath) if FilePath.is_file() else None
		if(InitialDiskHash != FinalDiskHash or InitialInputs != source_snapshot(self.Runtime.Root, [self.Runtime.LogDir])):
			Result.update(status="stale", reason="source or configuration changed while computing feedback")
		Result["buffer_is_saved"] = FinalDiskHash == hash_bytes(Text.encode())
		Result["environment_sha256"] = self.Environment["sha256"]
		return Result

	def close(self):
		if(self.Server):
			self.Server.close()
			self.Server = None


def main():
	Parser = argparse.ArgumentParser(description=__doc__)
	Parser.add_argument("--project", required=True)
	Parser.add_argument("--output", required=True)
	Parser.add_argument("--lean", default="lean")
	Parser.add_argument("--lake", default="lake")
	Parser.add_argument("--direct", action="store_true")
	Parser.add_argument("--backend", choices=("auto", "lsp", "cli"), default="auto")
	Parser.add_argument("--timeout", type=float, default=60)
	Parser.add_argument("--request", help="one JSON object; omit to serve JSON lines on stdin")
	Arguments = Parser.parse_args()
	Runtime = LeanRuntime(Arguments.project, Arguments.output, Arguments.lean, Arguments.lake, Arguments.direct)
	Session = FeedbackSession(Runtime, Arguments.timeout, Arguments.backend)
	try:
		Requests = [Arguments.request] if Arguments.request else sys.stdin
		for Line in Requests:
			try:
				Result = Session.query(json.loads(Line))
			except (OSError, ValueError, KeyError) as Failure:
				Result = {"status": "unavailable", "reason": str(Failure), "exact_root_passed": False}
			print(json.dumps(Result, ensure_ascii=False), flush=True)
	finally:
		Session.close()
	return 0


if(__name__ == "__main__"):
	sys.exit(main())
