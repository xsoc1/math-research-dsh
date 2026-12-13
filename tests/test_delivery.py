"""Offline reader delivery: proof boundaries, graph links and replay."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote


PLUGIN = Path(__file__).resolve().parents[1] / "skills/math-research-workflow"
sys.path.insert(0, str(PLUGIN / "scripts"))
import deliver


class DeliveryTests(unittest.TestCase):
	def setUp(self):
		Space = tempfile.TemporaryDirectory()
		self.addCleanup(Space.cleanup)
		self.Base = Path(Space.name)
		self.Project = self.Base / "研究 inputs"
		shutil.copytree(PLUGIN / "assets/handoff", self.Project)
		self.Brief = self.Project / "brief.json"
		self.Spec = json.loads(self.Brief.read_bytes())
		self.Out = self.Base / "reader"
		self.Facts = self.Spec["facts"]

	def build(self):
		self.Brief.write_text(json.dumps(self.Spec), encoding="utf-8")
		return deliver.deliver(self.Project, "brief.json", self.Out)

	def read(self, Name):
		return (self.Out / Name).read_text(encoding="utf-8")

	def test_offline_cli_replay_and_selected_files(self):
		(self.Project / "private.txt").write_text("not selected", encoding="utf-8")
		Args = [sys.executable, "-X", "utf8", str(PLUGIN / "scripts/deliver.py"),
			"--project", str(self.Project), "--brief", "brief.json", "--out", str(self.Out)]
		Result = subprocess.run(Args, encoding="utf-8", capture_output=True, check=True)
		self.assertNotIn("report.pdf", json.loads(Result.stdout)["files"])
		Evidence = self.Out / "evidence"
		self.assertFalse((Evidence / "private.txt").exists())
		for File in Evidence.iterdir():
			self.assertEqual(File.read_bytes(), (self.Project / File.name).read_bytes())
		for Page in ("README.md", "research_map.md"):
			for Link in re.findall(r"\]\(([^)]+)\)", self.read(Page)):
				self.assertTrue((self.Out / unquote(Link)).is_file(), Link)
		Replay = self.Base / "again"
		deliver.deliver(Evidence, "brief.json", Replay)
		for Name in ("README.md", "research_map.md", "paper.tex", "report.tex"):
			self.assertEqual((self.Out / Name).read_bytes(), (Replay / Name).read_bytes())
		Rows = subprocess.check_output([sys.executable, "example.py"], cwd=Evidence, text=True)
		self.assertEqual(Rows, (Evidence / "sample.csv").read_text(encoding="utf-8"))

	def test_partial_target_and_evidence_boundaries(self):
		self.build()
		Report, Paper = self.read("report.tex"), self.read("paper.tex")
		for Text in (Report, Paper):
			self.assertIn(self.read("evidence/question.tex").strip(), Text)
			self.assertIn(self.Spec["result"], Text)
			self.assertNotIn("brief.json", Text)
		self.assertIn(self.Facts[2]["body"], Report)
		self.assertIn(self.Facts[3]["statement"], Report)
		self.assertNotIn(self.Facts[3]["statement"], Paper)
		self.assertIn(self.read("evidence/upper.tex").strip(), Paper)
		self.assertIn(self.read("evidence/endpoint.tex").strip(), Paper)
		self.assertEqual(Paper.count(r"\begin{proof}"), 2)
		Map = self.read("research_map.md")
		self.assertEqual(Map.count("-.->"), 1)
		self.assertEqual(Map.count("-. 参考 .->"), 2)
		self.assertIn("非证明前提: L2", Map)

	def test_no_proof_no_paper(self):
		del self.Facts[:2]
		self.Facts[0]["needs"] = []
		self.Facts[0]["related"] = []
		self.Facts.pop()
		self.assertNotIn("paper.tex", self.build())
		self.assertNotIn("paper.", self.read("README.md"))

	def test_cited_axioms_are_distinct_from_internal_and_context_edges(self):
		for Fact in self.Facts[:2]:
			Fact["external_axioms"] = ["Outside.bound"]
		self.build()
		Map = self.read("research_map.md")
		self.assertEqual(Map.count('ext1(["引用公理 · Outside.bound"])'), 1)
		self.assertEqual(Map.count("ext1 --> n"), 2)
		self.assertEqual(Map.count("引用公理: Outside.bound"), 2)
		self.assertIn("仅供参考, 非证明前提", Map)

	def test_reject_malformed_citation_labels(self):
		for Names in (["a", "a"], ["a] --> n1"], "Outside.bound"):
			self.Facts[0]["external_axioms"] = Names
			with self.assertRaises(ValueError):
				self.build()

	def test_reuse_display_links_to_exact_step_not_an_extra_premise(self):
		self.build()
		Home, Report, Paper = self.read("README.md"), self.read("report.tex"), self.read("paper.tex")
		self.assertIn("正文 2", Home)
		self.assertIn("[endpoint.tex](evidence/endpoint.tex)", Home.split("## 复现")[0])
		for Value in self.Facts[1]["reuse"].values():
			self.assertIn(Value, Report)
			self.assertIn(Value, Home)
			self.assertNotIn(Value, Paper)
		self.assertIn("非证明前提: L2", self.read("research_map.md"))

	def test_reuse_optional_in_both_languages_with_diagnostic_status(self):
		self.Spec["lang"] = "en"
		del self.Facts[1]["reuse"]
		self.Facts[3]["reuse"] = dict(use="Test a cutoff", conditions="Finite samples only", source="Run A", example="n=100")
		self.build()
		self.assertIn("Observation / Brief](report.tex)", self.read("README.md"))
		self.assertIn("Source: Run A", self.read("report.tex"))
		self.assertNotIn("Test a cutoff", self.read("paper.tex"))
		del self.Facts[3]["reuse"]
		self.Out = self.Base / "plain"
		self.build()
		for Name in ("README.md", "report.tex"):
			self.assertNotIn("Reusable steps", self.read(Name))

	def test_reuse_refuses_open_targets_unknown_keys_and_missing_conditions(self):
		for I, Extra in [(2, dict(conditions="none")), (1, dict()), (1, dict(conditions="  ")),
				(1, dict(conditions="bounded", needs=["Q1"]))]:
			with self.subTest(i=I, fields=Extra), self.assertRaises(ValueError):
				self.Facts[I]["reuse"] = dict(use="apply", **Extra)
				self.build()
			self.Facts[I].pop("reuse")
			self.assertFalse(self.Out.exists())

	def test_selected_solution_excludes_diagnostics(self):
		deliver.deliver(self.Project, "solved.json", self.Out)
		self.assertEqual({P.name for P in (self.Out / "evidence").iterdir()},
			{"solved.json", "question.tex", "remainder.tex", "sharp.tex"})
		self.assertIn(self.read("evidence/sharp.tex").strip(), self.read("paper.tex"))
		self.assertNotIn("L2", self.read("research_map.md"))
		self.assertNotIn("N1", self.read("research_map.md"))

	def test_unavailable_compiler_leaves_no_half_delivery(self):
		with patch.object(shutil, "which", return_value=None):
			with self.assertRaisesRegex(ValueError, "XeLaTeX"):
				deliver.deliver(self.Project, "brief.json", self.Out, True)
		self.assertFalse(self.Out.exists())
		self.build()
		self.assertTrue((self.Out / "report.tex").is_file())

	def test_standalone_negative_answer_and_topological_order(self):
		self.Spec = dict(title="A question", goal="Q", lang="en", result="No.", idea="Test zero.",
			facts=[dict(id="Q", label="Failure", statement="Is every integer positive?",
				kind="disproof", needs=["L"], body="Zero is an integer, contradicting the assertion."),
				dict(id="L", label="Zero", kind="proof", statement="Zero is not positive.",
					body="Positive numbers strictly exceed zero.")])
		self.build()
		Paper = self.read("paper.tex")
		self.assertLess(Paper.index("Zero is not positive"), Paper.index("contradicting"))
		self.assertIn("Is every integer positive?", Paper)
		self.assertIn("Disproof draft", self.read("report.tex"))
		self.assertIn("n1 --> n2", self.read("research_map.md"))

	def test_diagnostic_not_used_as_a_premise(self):
		self.Facts[2]["related"] = ["L1"]
		with self.assertRaises(ValueError):
			self.build()
		self.Facts[2]["related"] = ["unknown"]
		with self.assertRaises(ValueError):
			self.build()

	def test_missing_cyclic_or_weaker_inputs(self):
		for Needs in (["missing"], ["L1"], ["Q1"], ["N1"]):
			with self.subTest(Needs=Needs), self.assertRaises(ValueError):
				self.Facts[0]["needs"] = Needs
				self.build()
			self.assertFalse(self.Out.exists())
		self.Facts[0]["needs"] = ["L2"]
		self.Facts[1]["kind"] = "conditional"
		with self.assertRaises(ValueError):
			self.build()
		self.Facts[0]["kind"] = "conditional"
		self.build()
		self.assertIn("条件结论", self.read("paper.tex"))

	def test_unsafe_path_missing_source_and_existing_delivery(self):
		for Name in ("../outside", "/etc/file", "missing.tex"):
			self.Facts[0]["body"] = "@" + Name
			with self.assertRaises((ValueError, FileNotFoundError)):
				self.build()
			self.assertFalse(self.Out.exists())
		self.Facts[0]["body"] = "@upper.tex"
		self.build()
		Old = self.read("report.tex")
		self.Spec["result"] = "replacement"
		with self.assertRaises(ValueError):
			self.build()
		self.assertEqual(Old, self.read("report.tex"))


if(__name__ == "__main__"):
	unittest.main()
