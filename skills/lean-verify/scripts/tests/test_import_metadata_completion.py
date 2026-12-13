#!/usr/bin/env python3
"""Pure protocol controls for whole-action completion, consumed parts and literals."""

import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import lean_feedback
from lean_feedback import FeedbackSession, ProtocolFailure


class CompletionControls(unittest.TestCase):
	def setUp(self):
		self.Temporary = tempfile.TemporaryDirectory(prefix='import-completion-', dir=os.environ.get('LEAN_VERIFY_TEST_TMPDIR'))
		self.Directory = pathlib.Path(self.Temporary.name)
		self.Clock = types.SimpleNamespace(value=0.0)
		self.Mode = 'baseline'
		self.Names = ['Root', 'Init']
		self.Codes = []
		self.Runtime = types.SimpleNamespace(LogDir=self.Directory, Command=['lean.exe' if os.name == 'nt' else 'lean'], execute=self.execute)
		self.Session = object.__new__(FeedbackSession)
		self.Session.Runtime = self.Runtime
		self.Session.Timeout = 1
		self.Timer = patch.object(lean_feedback, 'time', types.SimpleNamespace(monotonic=lambda: self.Clock.value))
		self.Timer.start()
		self.addCleanup(self.Timer.stop)
		self.addCleanup(self.Temporary.cleanup)

	def execute(self, Arguments, Timeout):
		Source = pathlib.Path(Arguments[0])
		self.Codes.append(Source.read_text(encoding='utf-8'))
		Artifacts = self.Directory / 'artifacts'
		Artifacts.mkdir(exist_ok=True)
		Rows = []
		for Name in self.Names:
			Olean = Artifacts / (Name + '.olean')
			Suffixes = ('',) if self.Mode == 'legacy' else ('', '.server', '.private')
			Parts = []
			for Suffix in Suffixes:
				Part = pathlib.Path(str(Olean) + Suffix)
				Part.write_bytes(b'pure protocol fixture; not Lean bytecode')
				Parts.append(str(Part))
			Interpreter = Olean.with_suffix('.ir')
			if(self.Mode != 'legacy'):
				Interpreter.write_bytes(b'pure protocol fixture; not Lean bytecode')
			Rows.append({'module': Name, 'olean': str(Olean), 'imports': [], 'parts': Parts, 'is_module': self.Mode != 'legacy', 'ir_required': self.Mode != 'legacy', 'ir': None if self.Mode == 'legacy' else str(Interpreter)})
		if(self.Mode == 'malformed-consumed-parts'):
			Rows[0]['parts'] = Rows[0]['parts'][:1]
		(Source.parent / 'imports.json').write_text(json.dumps(Rows), encoding='utf-8')
		if(self.Mode.startswith('missing-')):
			Suffix = {'missing-main': '.olean', 'missing-server': '.olean.server', 'missing-private': '.olean.private', 'missing-ir': '.ir'}[self.Mode]
			(Artifacts / ('Root' + Suffix)).unlink()
		if(self.Mode == 'late-execute'):
			self.Clock.value = 2
		return {'status': 'passed', 'exit_code': 0}

	def assert_failure(self, Mode, Text):
		self.Mode = Mode
		with self.assertRaisesRegex(ProtocolFailure, Text):
			self.Session.inventory('import Root')
		self.assertEqual(list(self.Directory.glob('imports-*/imports.json')), [])

	def test_completed_consumed_parts(self):
		Result = self.Session.inventory('import Root')
		self.assertEqual(len(Result), 6)
		self.assertIn('Root.private', Result)
		self.assertEqual(len(list(self.Directory.glob('imports-*/imports.json'))), 1)

	def test_legacy_without_optional_parts(self):
		self.Mode = 'legacy'
		self.assertEqual(len(self.Session.inventory('import Root')), 2)

	def test_late_execute_never_returns_or_publishes_complete(self):
		self.assert_failure('late-execute', 'action timeout')

	def test_late_path_conversion_never_returns_or_publishes_complete(self):
		def delayed(Value):
			self.Clock.value = 2
			return pathlib.Path(Value)
		with patch.object(lean_feedback, 'host_path', delayed):
			self.assert_failure('baseline', 'action timeout')

	def test_late_serialization_never_returns_or_publishes_complete(self):
		Original = lean_feedback.write_json
		def delayed(Path, Value):
			Original(Path, Value)
			self.Clock.value = 2
		with patch.object(lean_feedback, 'write_json', delayed):
			self.assert_failure('baseline', 'action timeout')

	def test_late_atomic_publish_moves_complete_to_timeout_record(self):
		Original = lean_feedback.os.replace
		def delayed(Source, Target):
			Original(Source, Target)
			if(pathlib.Path(Target).name == 'imports.json'):
				self.Clock.value = 2
		with patch.object(lean_feedback.os, 'replace', delayed):
			self.assert_failure('baseline', 'action timeout')
		self.assertEqual(len(list(self.Directory.glob('imports-*/imports.timeout.json'))), 1)

	def test_late_missing_main_fails_without_complete_manifest(self):
		self.assert_failure('missing-main', 'artifact is missing')

	def test_late_missing_consumed_server_fails_without_complete_manifest(self):
		self.assert_failure('missing-server', 'artifact is missing')

	def test_late_missing_consumed_private_fails_without_complete_manifest(self):
		self.assert_failure('missing-private', 'artifact is missing')

	def test_late_missing_consumed_ir_fails_without_complete_manifest(self):
		self.assert_failure('missing-ir', 'artifact is missing')

	def test_module_metadata_cannot_omit_required_consumed_side(self):
		self.assert_failure('malformed-consumed-parts', 'consumed import artifact metadata')

	def test_marker_names_and_output_paths_preserve_literal_values(self):
		self.Names = ['OUTPUT_FILE', 'NAME_ARRAY', 'Init']
		self.Runtime.LogDir = self.Directory / 'OUTPUT_FILE-NAME_ARRAY'
		self.Session.inventory('import OUTPUT_FILE NAME_ARRAY')
		Line = next(Line for Line in self.Codes[0].splitlines() if 'let DirectNames' in Line)
		self.assertIn('(Name.str Name.anonymous "OUTPUT_FILE")', Line)
		self.assertIn('(Name.str Name.anonymous "NAME_ARRAY")', Line)
		OutputLine = next(Line for Line in self.Codes[0].splitlines() if 'IO.FS.writeFile' in Line)
		self.assertIn('OUTPUT_FILE-NAME_ARRAY', OutputLine)
		self.assertNotIn('#[', OutputLine)


if(__name__ == '__main__'):
	unittest.main()
