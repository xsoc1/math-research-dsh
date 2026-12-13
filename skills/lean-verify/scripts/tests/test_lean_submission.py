#!/usr/bin/env python3
"""Submission policy controls. Stand-ins here are not verification receipts."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

Plugins = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Plugins / "lean-verify/scripts"))
sys.path.insert(0, str(Plugins / "manage-math-research-program/scripts"))
import lean_submission as gate
from verify_lean_project import expression_constants
import research_review as review


class SubmissionTests(unittest.TestCase):
	def setUp(self):
		Space = tempfile.TemporaryDirectory()
		self.addCleanup(Space.cleanup)
		self.Root = Path(Space.name).resolve()
		(self.Root / "stage").mkdir()
		self.Fact = dict(id="T", kind="proof", statement="Claim", external_axioms=["Ext"])
		self.Brief = dict(goal="T", facts=[self.Fact])
		self.Cite = dict(manifest="cite", citation="Source", locator="p.3", confirmation="source",
			search="lookup", library_result="no_callable_match")
		self.Plan = dict(stage="stage", brief="brief.json", roots={"T": "result"},
			author_ids=["author"], citations={"Ext": self.Cite})
		for Name in ("result", "cite", "source", "lookup", "Main.lean", "input-snapshot.json"):
			(self.Root / Name).write_text(Name)

	def prepare(self):
		(self.Root / "plan").write_text(json.dumps(self.Plan))
		(self.Root / "stage/brief.json").write_text(json.dumps(self.Brief))
		return gate.prepare_inputs(self.Root, "plan", review)

	def test_projection_conventions_for_tree_and_dag(self):
		C = ["const", ["x", []]]
		for Value in (["projection", "Prod", 0, C], {"nodes": [C, ["projection", "Prod", 0, 0]]}):
			self.assertEqual(expression_constants(Value), {"x"})
			self.assertEqual(expression_constants(Value, True), {"Prod", "x"})

	def test_all_facts_and_only_those_facts(self):
		for Roots in ({}, {"T": "result", "hidden": "result"}):
			with self.assertRaises(ValueError):
				gate.inventory(self.Brief, Roots)
		for Fields in (dict(kind="open"), dict(needs=["T"]), dict(related=["missing"]), dict(statement="")):
			with self.assertRaises(ValueError):
				gate.inventory(dict(self.Brief, facts=[dict(self.Fact, **Fields)]), self.Plan["roots"])
		self.Brief["facts"].append(self.Fact)
		with self.assertRaises(ValueError):
			self.prepare()

	def test_missing_fragments_and_unstaged_evidence(self):
		for Fields in (dict(body="@missing.tex"), dict(evidence=["../source"])):
			with self.assertRaises(ValueError):
				gate.check_material(dict(facts=[Fields]), {}, Path("."))

	def target(self, Extra, Kind="theorem", Status="matched", Stale=False):
		Raw = json.dumps(dict(project_root=str(self.Root), environment=dict(lean_version="test"),
			run_id="x", machine_verification_passed=True, input_hashes={"Main.lean":"digest"},
			target=dict(declaration="Ext" if Kind == "axiom" else "Result", kind=Kind,
				unexpected_axioms=Extra, comparison=dict(status=Status), identity_mismatches=[],
				unsafe_dependencies=[], unknown_dependencies=[], expected_statement=dict(axioms=[]),
				imported_modules={}, actual_type="True", universes=[], axioms=Extra,
				semantic_sha256="s", environment_sha256="e", type_sha256="t", module="Main",
				file="Main.lean", expected_type="True"),
			root_closure=dict(status="open", unproved_or_untrusted_leaves=Extra),
			evidence=dict(input_sha256="input", snapshot_sha256="snapshot", run_directory=str(self.Root)))).encode()
		Manifest = self.Root / "run"
		Manifest.write_bytes(Raw)
		Check = dict(manifest_sha256=gate.hash_bytes(Raw), exact_root_passed=not Extra,
			reasons=["root_not_closed"] if Extra else [])
		with patch.object(gate, "recheck_manifest", return_value=Check), \
			patch.object(gate, "current_module_resolution", return_value=["stale"] if Stale else []):
			return gate.checked_target(Manifest, False)[2]

	def test_relative_proof_never_upgrades_strict_closure(self):
		self.assertTrue(self.target([])["exact_root_passed"])
		self.assertFalse(self.target(["Ext"])["exact_root_passed"])

	def test_open_does_not_hide_mismatch_or_stale_imports(self):
		for Kw in (dict(Kind="axiom"), dict(Status="mismatched"), dict(Stale=True)):
			with self.assertRaises(ValueError):
				self.target(["Ext"], **Kw)
		for Hole in ("sorryAx", "Lean.trustCompiler", "Lean.ofReduceBool", "LeanVerifyV2.expected_statement"):
			with self.assertRaises(ValueError):
				self.target([Hole])

	def stub(self, File, Citation):
		Name = "Ext" if Citation else "Result"
		Source = self.Root / "Main.lean"
		Digest = gate.hash_bytes(Source.read_bytes())
		Record = dict(declaration=Name, external_axioms=["Ext"], source_sha256=Digest,
			input_snapshot_sha256=gate.hash_bytes((self.Root / "input-snapshot.json").read_bytes()))
		return dict(declaration=Name), (self.Root, "snapshot"), Record, Source, {"Main.lean":Digest}, self.Root

	def test_both_evidence_requirements_and_exact_inventory(self):
		with patch.object(gate, "checked_target", side_effect=self.stub):
			Blind, Claims, _, _, Summary, *_ = self.prepare()
			self.assertEqual(Summary["status"], "LEAN_WITH_EXTERNAL_AXIOMS")
			self.assertEqual([C["id"] for C in Claims], ["fact:T", "citation:Ext", "coverage"])
			self.assertEqual([I["role"] for I in Blind["inputs"]], ["formal-statement"])
			for Values in (dict(library_result="available"), dict(search="source"), dict(locator=" ")):
				with patch.dict(self.Cite, Values), self.assertRaises(ValueError):
					self.prepare()
			with patch.dict(self.Fact, external_axioms=[]), self.assertRaises(ValueError):
				self.prepare()
			with patch.dict(self.Plan, citations={}), self.assertRaises(ValueError):
				self.prepare()
			(self.Root / "stage/extra.lean").write_text("theorem omitted : True := by sorry")
			with self.assertRaises(ValueError):
				self.prepare()

	def test_unsigned_approval_file_does_not_count(self):
		(self.Root / "stage/report.json").write_text('{"verdict":"APPROVED"}')
		with self.assertRaises((OSError, ValueError)):
			gate.approved(self.Root, review, {}, "stage")


if(__name__ == "__main__"):
	unittest.main()
