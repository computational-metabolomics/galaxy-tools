import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent


ROOT = Path(__file__).resolve().parent.parent


class CatalogueEntryPointTests(unittest.TestCase):
    def test_direct_script_and_module_commands_build_and_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "repository"
            shutil.copytree(
                ROOT / "catalogue", root / "catalogue",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            fixtures = ROOT / "tests/fixtures/catalogue"
            for name in ("tools", "data_managers"):
                shutil.copytree(fixtures / name, root / name)
            report = root / "versions.md"
            commands = (
                ([str(root / "catalogue/build.py")], Path(directory)),
                (["-m", "catalogue.build"], root),
                (["-m", "catalogue.cli"], root),
            )
            for command, cwd in commands:
                with self.subTest(command=command):
                    # Each command must write its own site and report.
                    report.unlink(missing_ok=True)
                    shutil.rmtree(root / "site", ignore_errors=True)
                    result = subprocess.run(
                        [sys.executable, *command, "--offline", "--repo-url",
                         "https://github.com/example/catalogue", "--source-ref", "refactor/test",
                         "--version-report", str(report)],
                        cwd=cwd, capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), "Catalogue generated.")
                    self.assertEqual(result.stderr, "")
                    index = (root / "site/index.html").read_text()
                    self.assertIn("example / catalogue", index)
                    self.assertIn("/blob/refactor%2Ftest/LICENSE", index)
                    self.assertIn("Example Analysis", index)
                    self.assertIn("Example Analysis", report.read_text())

    def test_section_assembly_does_not_load_the_page_renderer(self):
        script = dedent("""
            import sys
            from pathlib import Path

            sys.modules["catalogue.rendering"] = None
            from catalogue import REPO_URL, metadata, sections, tools

            entry = Path("tests/fixtures/catalogue/tools/example_analysis").resolve()
            sections.build_section(entry, metadata.load_metadata(entry), list(tools.discover_tools(entry)),
                                   {}, offline=True, repo_url=REPO_URL, source_ref="main")
        """)
        result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
