import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sirius_runner as runner  # noqa: E402


def write_results(command, env, step):
    if "write-summaries" in command:
        target = Path(command[command.index("--output") + 1])
        (target / "formula_identifications.tsv").write_text("formulaRank\n1\n")
        (target / "spectral_matches.tsv").write_text("referenceName\nKaempferol\n")


class ProjectTests(unittest.TestCase):
    def test_formula_summary_without_annotations(self):
        with tempfile.TemporaryDirectory() as directory:
            table = Path(directory) / "formula_identifications.tsv"
            for contents in (None, "", "formulaRank\tmolecularFormula\n"):
                with self.subTest(contents=contents):
                    if contents is not None:
                        table.write_text(contents)
                    if contents:
                        runner.validate_formula_summary(table, saved_project=False)
                    else:
                        with self.assertRaisesRegex(SystemExit, "did not export formula_identifications"):
                            runner.validate_formula_summary(table, saved_project=False)
                    with self.assertRaisesRegex(SystemExit, "No formula annotations"):
                        runner.validate_formula_summary(table, saved_project=True)

    def test_recompute_is_limited_to_the_structure_search(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            source = work / "input.sirius"
            source.write_bytes(b"original project")
            args = SimpleNamespace(input=source, input_ext="binary", summary_dir=work / "summaries",
                                   spectral_library=None, run_structures="true", run_denovo="true",
                                   recompute=True, database="kegg", expansive_search="OFF",
                                   feature_quality_summary=False, top_k_summary=0)

            with patch.object(runner, "run", side_effect=write_results) as native:
                runner.analyze(args, work, {})
            project = str(work / "sirius_project.sirius")
            predict, search, export = [call.args[0] for call in native.call_args_list]
            self.assertEqual(predict, ["sirius", "--project", project, "fingerprints", "classes", "denovo-structures"])
            self.assertEqual(search, ["sirius", "--project", project, "--recompute", "structures",
                                      "--database", "kegg", "--exp", "OFF"])
            self.assertNotIn("--recompute", export)

    def test_project_library_search_without_structure_prediction(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            source = work / "input.sirius"
            source.touch()
            args = SimpleNamespace(input=source, input_ext="binary", summary_dir=work / "summaries",
                                   spectral_library="library.ms", library_ext="sirius.ms", analogue_search=False,
                                   ppm_max_precursor=20, min_peaks=3, min_similarity=0.5, max_hits=50,
                                   run_structures="false", feature_quality_summary=False, top_k_summary=0)
            with patch.object(runner, "prepare_library", return_value="reference"), \
                 patch.object(runner, "run", side_effect=write_results) as native:
                runner.analyze(args, work, {})

            search, export = [call.args[0] for call in native.call_args_list]
            self.assertEqual(search[:5], ["sirius", "--project", str(work / "sirius_project.sirius"),
                                          "spectra-search", "--db=reference"])
            self.assertNotIn("formulas", search)
            self.assertIn("write-summaries", export)
            self.assertIn("Kaempferol", (args.summary_dir / "spectral_matches.tsv").read_text())
