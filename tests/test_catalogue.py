import gzip
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from catalogue import (
    build as catalogue_build,
    dependencies,
    metadata as catalogue_metadata,
    rendering,
    REPO_URL,
    sections as catalogue_sections,
    tools as catalogue_tools,
)
from catalogue.documentation import render_document, validate_site_links
from lxml import html as lxml_html


ROOT = Path(__file__).parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "catalogue"


class VersionComparisonTests(unittest.TestCase):
    def test_candidate_with_more_components_is_compared(self):
        self.assertTrue(dependencies._newer_than("1.0", "1.0.1"))

    def test_candidate_with_fewer_components_is_compared(self):
        self.assertFalse(dependencies._newer_than("1.1.1", "1.1"))

    def test_unparseable_versions_are_unknown(self):
        self.assertIsNone(dependencies._newer_than("release", "next"))


class ReleaseTagTests(unittest.TestCase):
    def test_version_follows_the_name_even_when_the_name_has_digits(self):
        for tag, version in (
            ("v6.3.1", "6.3.1"),
            ("tool-6.3.1", "6.3.1"),
            ("PROJECT_4.4.10", "4.4.10"),
            ("ms2query-1.5.0", "1.5.0"),
            ("py3-v1.2", "1.2"),
            ("release3", "3"),
            ("release3rc1", "3rc1"),
            ("V4.3.0", "4.3.0"),
            ("Release3.1.0", "3.1.0"),
            ("r1.2.3", "1.2.3"),
            ("version2.10.1", "2.10.1"),
            ("V2.0", "2.0"),
        ):
            with self.subTest(tag=tag):
                self.assertEqual(dependencies._clean_tag(tag), version)

    def test_best_version_compares_whole_versions(self):
        self.assertEqual(dependencies._best_version(["V1.9", "V2.0", "V10.1"]), "10.1")

    def test_platform_suffixes_never_become_release_versions(self):
        ambiguous = [
            "v1.2.3-linux-64", "v1.2.3-linux-x86_64", "v1.2.3-cuda12",
            "v1-linux-64", "tool-1-linux-64.1", "nightly",
        ]
        for tag in ambiguous:
            with self.subTest(tag=tag):
                self.assertIsNone(dependencies._clean_tag(tag))
        self.assertEqual(dependencies._best_version([*ambiguous, "v1.2.2"]), "1.2.2")
        for tag in ("1.2.3rc1", "1.2.3.post1", "1.2.3+linux.64", "1!2.3", "msbuddy_data_v0.3.0"):
            with self.subTest(tag=tag):
                self.assertEqual(dependencies._clean_tag(tag), "0.3.0" if tag.startswith("msbuddy") else tag)


class BioconductorSourceTests(unittest.TestCase):
    def test_package_index_is_parsed(self):
        content = gzip.compress(
            b"Package: ExamplePackage\nVersion: 1.38.0\n\n"
            b"Package: OtherPackage\nVersion: 4.8.0\n"
        )

        self.assertEqual(
            dependencies._parse_bioconductor_index(content),
            {"ExamplePackage": "1.38.0", "OtherPackage": "4.8.0"},
        )

    @patch("catalogue.dependencies.bioconductor_latest", return_value="1.38.0")
    def test_bioconductor_source_is_resolved(self, latest):
        source = dependencies.resolve_upstream(
            {
                "url": "https://bioconductor.org/packages/ExamplePackage/",
                "project": "ExamplePackage",
            }
        )

        self.assertEqual(source["provider"], "bioconductor")
        self.assertEqual(source["label"], "Bioconductor")
        self.assertEqual(source["version"], "1.38.0")
        latest.assert_called_once_with("ExamplePackage")


class UpstreamSourceTests(unittest.TestCase):
    @patch("catalogue.dependencies.github_latest", return_value="2.1.0")
    def test_github_source_is_resolved(self, latest):
        source = dependencies.resolve_upstream(
            "https://github.com/example/project"
        )

        self.assertEqual(source["provider"], "github")
        self.assertEqual(source["label"], "GitHub")
        self.assertEqual(source["version"], "2.1.0")
        latest.assert_called_once_with("example", "project")

    @patch("catalogue.dependencies.bitbucket_latest", return_value="3.4.0")
    def test_bitbucket_source_is_resolved(self, latest):
        source = dependencies.resolve_upstream(
            "https://bitbucket.org/example/project"
        )

        self.assertEqual(source["provider"], "bitbucket")
        self.assertEqual(source["label"], "Bitbucket")
        self.assertEqual(source["version"], "3.4.0")
        latest.assert_called_once_with("example", "project")

    @patch("catalogue.dependencies.pypi_latest", return_value="4.5.0")
    def test_pypi_source_is_resolved(self, latest):
        source = dependencies.resolve_upstream(
            "https://pypi.org/project/example-package/"
        )

        self.assertEqual(source["provider"], "pypi")
        self.assertEqual(source["label"], "PyPI")
        self.assertEqual(source["version"], "4.5.0")
        latest.assert_called_once_with("example-package")


class SuiteMainDependencyTests(unittest.TestCase):
    def write_suite(self, root, hints):
        suite = root / "tools" / "suite"
        suite.mkdir(parents=True)
        (suite / "README.md").write_text("# Suite\n\n" + hints)
        (suite / ".shed.yml").write_text("name: suite\n")
        for name, package, version in (("a_convert", "python", "3.9"), ("b_predict", "toolpkg", "1.0")):
            (suite / f"{name}.xml").write_text(
                f'<tool id="{name}" name="{name}" version="1.0+galaxy0"><requirements>'
                f'<requirement type="package" version="{version}">{package}</requirement>'
                "</requirements><help>Help.</help></tool>"
            )

    def test_main_dependency_that_no_wrapper_requires_fails_the_build(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            self.write_suite(root, "Main dependency: tool-pkg\n")
            with self.assertRaisesRegex(ValueError, "'tool-pkg' is not a package requirement of any wrapper"):
                catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)

    def test_main_dependency_with_no_package_requirements_fails_but_readme_only_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_suite(root, "Main dependency: toolpkg\n\nConda channel: bioconda\n")
            suite = root / "tools" / "suite"
            for path in suite.glob("*.xml"):
                path.write_text(f'<tool id="{path.stem}" name="{path.stem}" version="1"><help>Help.</help></tool>')
            with self.assertRaisesRegex(ValueError, "'toolpkg' is not a package requirement"):
                catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
            for path in suite.glob("*.xml"):
                path.unlink()
            sections = catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
            self.assertEqual(sections[0]["count"], 0)
            self.assertEqual(sections[0]["main_dependency"]["sources"][0]["url"],
                             "https://anaconda.org/bioconda/toolpkg")

    def test_suite_badge_includes_non_main_packages(self):
        def conda_info(name, version, **kwargs):
            info = dependencies._empty_conda_info(name, "conda-forge")
            return {**info, "latest_version": "9.9", "out_of_date": name == "python"}

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            self.write_suite(root, "Main dependency: toolpkg\n")
            with patch("catalogue.dependencies._conda_info", side_effect=conda_info):
                section, = catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
        self.assertIs(section["requirement_out_of_date"], True)

    def test_declared_main_dependency_is_used_and_fallbacks_get_no_upstream(self):
        from catalogue.version_report import write_version_report

        upstream = {"label": "GitHub", "url": "https://github.com/example/toolpkg", "version": "3.10"}
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            # The helper wrapper sorts first and does not use the main package.
            self.write_suite(
                root, "Main dependency: toolpkg\n\nUpstream source: https://github.com/example/toolpkg\n"
            )
            with patch("catalogue.dependencies._resolve_upstream_cached", return_value=upstream):
                section, = catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
            report = root / "versions.md"
            write_version_report([section], report)
            upstream_rows = report.read_text().split("### Upstream releases/tags")[1]

        self.assertEqual(section["main_dependency"]["name"], "toolpkg")
        self.assertEqual(
            {
                wrapper["id"]: [source["label"] for source in wrapper["main_dependency"]["sources"]]
                for wrapper in section["wrappers"]
            },
            {"a_convert": [], "b_predict": ["GitHub"]},
        )
        self.assertNotIn("| python |", upstream_rows)
        self.assertIn("| toolpkg | 1.0 | GitHub | 3.10 | Newer available |", upstream_rows)

    def test_inference_requires_unique_package_or_exact_id_and_suite_agreement(self):
        def data(identity, names):
            return {"id": identity, "requirements": [{"name": name, "version": "1"} for name in names]}

        cases = (
            ([data("wrapper", ["pkg"])], "pkg"),
            ([data("pkg", ["python", "pkg"])], "pkg"),
            ([data("Pkg", ["python", "pkg"])], None),
            ([data("pkg_predict", ["python", "pkg"])], None),
            ([data("a", ["pkg"]), data("b", [])], "pkg"),
            ([data("a", ["pkg"]), data("b", ["python"])], None),
            ([data("a", ["pkg"]), data("b", ["pkg", "python"])], None),
        )
        for wrappers, expected in cases:
            files = [(Path(f"{index}.xml"), wrapper) for index, wrapper in enumerate(wrappers)]
            with self.subTest(wrappers=wrappers):
                self.assertEqual(catalogue_sections.resolve_main_dependency(Path("suite"), {}, files), expected)
        for states, expected in (([], None), ([False, None], None), ([None, True], True), ([False, False], False)):
            with self.subTest(states=states):
                self.assertIs(dependencies.dependency_status(states), expected)

    def test_mixed_pins_are_compared_individually_and_channel_is_scoped(self):
        from catalogue.version_report import write_version_report

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_suite(root, "Main dependency: toolpkg\n\nConda channel: bioconda\n\n"
                             "Upstream source: https://github.com/example/toolpkg\n")
            suite = root / "tools/suite"
            predictor = suite / "b_predict.xml"
            (suite / "c_predict.xml").write_text(
                predictor.read_text().replace("b_predict", "c_predict").replace('version="1.0"', 'version="2.0"')
            )
            upstream = {"label": "GitHub", "url": "https://github.com/example/toolpkg", "version": "1.5"}
            with patch("catalogue.dependencies._resolve_upstream_cached", return_value=upstream), patch(
                "catalogue.dependencies._conda_info", wraps=dependencies._conda_info,
            ) as lookup, patch("catalogue.dependencies.requests.get", side_effect=AssertionError("network")):
                section, = catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
            self.assertEqual(section["main_dependency"]["version"], "multiple")
            self.assertTrue(section["main_dependency"]["sources"][-1]["newer"])
            for call in lookup.call_args_list:
                self.assertEqual(call.kwargs["preferred_channel"], "bioconda" if call.args[0] == "toolpkg" else None)
            report = root / "versions.md"
            write_version_report([section], report)
            self.assertIn("| toolpkg | 1.0 | GitHub | 1.5 | Newer available |", report.read_text())
            self.assertIn("| toolpkg | 2.0 | GitHub | 1.5 | No newer version found |", report.read_text())

    def test_invalid_entry_settings_preserve_output_and_do_not_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_suite(root, "")
            suite = root / "tools/suite"
            site = root / "site"
            site.mkdir()
            marker = site / "existing.txt"
            marker.write_text("Previous site")
            for hints, shed in (
                ("Main dependency: missing\n", True),
                ("Conda channel: bioconda\n", True),
                ("Upstream source: https://github.com/example/tool\n", True),
                ("", False),
            ):
                with self.subTest(hints=hints, shed=shed):
                    (suite / "README.md").write_text("# Suite\n\n" + hints)
                    if not shed:
                        (suite / ".shed.yml").unlink()
                    with patch("catalogue.dependencies.requests.get", side_effect=AssertionError("network")):
                        with self.assertRaisesRegex(ValueError, "Main dependency|main_dependency|.shed.yml"):
                            catalogue_build.build_catalogue(site, root / "tools")
                    self.assertEqual(marker.read_text(), "Previous site")

    def test_manager_homepage_is_not_a_python_release_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(FIXTURES, root, dirs_exist_ok=True)
            manager = root / "data_managers/example"
            with (manager / ".shed.yml").open("a") as handle:
                handle.write("homepage_url: https://github.com/example/models\n")
            with patch("catalogue.dependencies.requests.get", side_effect=AssertionError("network")):
                sections = catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
            section = next(section for section in sections if section["kind"] == "data-manager")
            self.assertEqual(section["main_dependency"]["name"], "python")
            self.assertEqual(section["main_dependency"]["sources"], [])
            page = (root / "site" / section["slug"] / "index.html").read_text()
            self.assertIn('href="https://github.com/example/models"', page)


class ManagerCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.root = Path(self.temporary_directory.name)
        shutil.copytree(FIXTURES, self.root, dirs_exist_ok=True)
        self.manager = self.root / "data_managers/example"
        self.manifest = self.manager / "data_manager/assets.json"
        self.site = self.root / "site"

    def build(self):
        sections = catalogue_build.build_catalogue(self.site, self.root / "tools", offline=True)
        return next(section for section in sections if section["kind"] == "data-manager")

    def test_summary_uses_tool_versions_and_details_keep_declared_compatibility(self):
        self.manifest.write_text(json.dumps({
            "current_release": "models-2026",
            "releases": {
                "models-2025": {"software_compatibility": "example-package >=1,<2"},
                "models-2026": {"software_compatibility": "example-package >=2,<3"},
            },
        }))
        section = self.build()
        self.assertEqual(section["version_tool"], "7.0.0")
        self.assertEqual(section["software_compatibility"][0]["release"], "models-2026")
        self.assertIn("example-package >=2,<3", section["search_text"])
        index = lxml_html.parse(str(self.site / "index.html"))
        row, = index.xpath("//tr[td/a[@href='example-data-manager/index.html']]")
        software_cell = row.find("td[@class='cell-dep']")
        self.assertIn("example-package", software_cell.text_content())
        self.assertIn("1.0.0", software_cell.text_content())
        self.assertNotIn("models-2026", software_cell.text_content())
        self.assertNotIn(">=2,<3", software_cell.text_content())
        self.assertNotIn("Used by:", software_cell.text_content())
        self.assertNotIn("example-analysis/index.html#example_analysis", software_cell.xpath(".//a/@href"))
        self.assertEqual(section["tool_software"][0]["version"], "1.0.0")
        self.assertNotIn("python", row.text_content())
        page = self.site / section["slug"] / "index.html"
        document = lxml_html.parse(str(page))
        summary, = document.xpath("//main//section[contains(@class, 'entry-software')]")
        self.assertIn("example-package >=2,<3", summary.text_content())
        self.assertIn("example-package >=1,<2", summary.text_content())
        self.assertIn("Related software", summary.text_content())
        self.assertNotIn("· current", summary.text_content())
        self.assertTrue(summary.xpath(".//a[contains(@href, '/data_manager/assets.json')]"))
        self.assertNotIn("Installer dependencies", document.getroot().text_content())
        self.assertNotIn("python", document.getroot().text_content())

    def test_asset_links_only_supplement_the_readme_and_wrapper_help(self):
        readme = self.manager / "README.md"
        original = readme.read_text()
        for links, expected in (
            ("", {"Asset catalogue", "Model card: example/reference-models"}),
            ("[Releases](data_manager/assets.json)", {"Model card: example/reference-models"}),
            ("[Releases](data_manager/assets.json)\n\n"
             "[Model card](https://huggingface.co/example/reference-models/)", set()),
        ):
            with self.subTest(links=links):
                readme.write_text(original + "\n\n## Reference data\n\n" + links)
                section = self.build()
                document = lxml_html.parse(str(self.site / section["slug"] / "index.html"))
                self.assertEqual(set(document.xpath("//section[@id='reference-assets']//a/text()")), expected)
                self.assertEqual(bool(document.xpath("//section[@id='reference-assets']")), bool(expected))
        source = self.manager / "data_manager/example.xml"
        source.write_text(source.read_text().replace(
            "## Example reference data", "## Example reference data\n\n"
            "[Releases](assets.json)\n\n[Model card](https://huggingface.co/example/reference-models)",
        ))
        self.build()
        document = lxml_html.parse(str(self.site / section['slug'] / 'index.html'))
        self.assertFalse(document.xpath("//section[@id='reference-assets']"))
        self.assertEqual(len(document.xpath(
            "//section[contains(@class, 'wrapper-help')]//a[contains(@href, 'assets.json') or contains(@href, 'huggingface.co')]"
        )), 2)

    def test_manager_dependency_tables_keep_other_packages(self):
        source = self.manager / "data_manager/example.xml"
        xml = source.read_text().replace(
            "</requirements>", '<requirement type="package" version="1.0">other-package</requirement></requirements>',
        )
        source.write_text(xml)
        for multiple in (False, True):
            with self.subTest(multiple=multiple):
                if multiple:
                    (source.parent / "other.xml").write_text(
                        xml.replace('id="data_manager_example"', 'id="data_manager_other"'),
                    )
                section = self.build()
                document = lxml_html.parse(str(self.site / section["slug"] / "index.html"))
                tables = document.xpath("//section[contains(@class, 'entry-software')]//table")
                self.assertEqual(len(tables), len(section["wrappers"]))
                for table in tables:
                    self.assertIn("other-package", table.text_content())
                    self.assertNotIn("python", table.text_content())
                self.assertIn("python", [r["name"] for r in section["wrappers"][0]["requirements"]])

    def test_missing_compatibility_is_not_inferred_from_manager_or_python_version(self):
        for has_manifest in (True, False):
            with self.subTest(has_manifest=has_manifest):
                if not has_manifest:
                    self.manifest.unlink()
                section = self.build()
                document = lxml_html.parse(str(self.site / section["slug"] / "index.html"))
                compatibility, = document.xpath("//h4[.='Data compatibility']/following-sibling::div[1]")
                self.assertIn("Compatibility not specified", compatibility.text_content())
                self.assertNotIn("python", compatibility.text_content())
                self.assertNotIn("3.12", compatibility.text_content())
                self.assertNotIn("7.0.0", compatibility.text_content())

    def test_planned_entries_keep_the_requirements_bookmark(self):
        manager = self.root / "data_managers/planned"
        manager.mkdir()
        (manager / "README.md").write_text("# Planned manager\n")
        (manager / "assets.json").write_text(json.dumps({
            "releases": {"models": {"software_compatibility": "toolpkg >=2"}},
        }))
        catalogue_build.build_catalogue(self.site, self.root / "tools", offline=True)
        for slug, text in (("example-project", "example-project"), ("planned-manager", "toolpkg >=2")):
            with self.subTest(entry=slug):
                page = lxml_html.parse(str(self.site / slug / "index.html"))
                section, = page.xpath("//section[@id='dependencies']")
                self.assertEqual(section.xpath("h2/text()"), ["Requirements"])
                self.assertIn(text, section.text_content())

    def test_unmatched_managers_fall_back_to_declared_compatibility(self):
        source = self.root / "tools/example_analysis/example.xml"
        source.write_text(source.read_text().replace('from_data_table="example_models"', 'from_data_table="other"'))
        self.manifest.write_text(json.dumps({
            "releases": {"models-2026": {"software_compatibility": "example-package >=2,<3"}},
        }))
        section = self.build()
        self.assertEqual(section["tool_software"], [])
        index = lxml_html.parse(str(self.site / "index.html"))
        row, = index.xpath("//tr[td/a[@href='example-data-manager/index.html']]")
        self.assertIn("example-package >=2,<3", row.text_content())
        self.assertNotIn("python", row.text_content())
        self.assertEqual(row[-1].text_content().strip(), "—")

    def test_related_software_keeps_distinct_versions_and_omits_python(self):
        original = (self.root / "tools/example_analysis/example.xml").read_text()
        for name, package, version in (
            ("same", "example-package", "1.0.0"),
            ("newer", "example-package", "2.0.0"),
            ("runtime", "python", "3.12"),
        ):
            folder = self.root / "tools" / name
            folder.mkdir()
            (folder / "README.md").write_text(f"# {name}\n")
            (folder / ".shed.yml").write_text(f"name: {name}\nowner: example\ndescription: {name}\n")
            (folder / "tool.xml").write_text(
                original.replace('id="example_analysis"', f'id="{name}"')
                .replace('name="Example analysis"', f'name="{name}"')
                .replace('version="1.0.0">example-package', f'version="{version}">{package}'),
            )
        section = self.build()
        packages = {(p["name"], p["version"]): p for p in section["tool_software"]}
        self.assertEqual(set(packages), {("example-package", "1.0.0"), ("example-package", "2.0.0")})
        self.assertEqual(len(packages[("example-package", "1.0.0")]["tools"]), 2)
        self.assertEqual(section["main_dependency"]["name"], "python")
        self.assertEqual(section["wrappers"][0]["tool_software"], section["tool_software"])

    def test_consumer_only_licence_reaches_manager_requirements(self):
        def lookup(name, version, **kwargs):
            return {**dependencies._empty_conda_info(name, "bioconda"), "license": "MIT"}

        with patch("catalogue.dependencies._conda_info", side_effect=lookup):
            section = self.build()
        index = lxml_html.parse(str(self.site / "index.html"))
        self.assertEqual(index.xpath("//thead/tr/th[last()]/text()"), ["Software licence"])
        for slug in ("example-analysis", section["slug"]):
            row, = index.xpath("//tr[td/a[@href=$entry]]", entry=f"{slug}/index.html")
            self.assertEqual(row[-1].text_content().strip(), "MIT")
        page = lxml_html.parse(str(self.site / section["slug"] / "index.html"))
        row, = page.xpath("//details//section[contains(@class,'entry-software')]//tbody/tr")
        self.assertEqual([cell.text_content().strip() for cell in row[1::2]], ["1.0.0", "MIT"])
        self.assertIn("Related software", row[0].text_content())

    def test_manager_renders_licences_from_the_matching_consumer_pin(self):
        source = self.manager / "data_manager/example.xml"
        source.write_text(source.read_text().replace(
            "</requirements>", '<requirement type="package" version="1.0.0">example-package</requirement></requirements>',
        ))
        consumer = self.root / "tools/example_analysis/example.xml"
        (consumer.parent / "other.xml").write_text(consumer.read_text().replace(
            'id="example_analysis"', 'id="other"',
        ).replace('version="1.0.0">example-package', 'version="2.0.0">example-package'))

        for installer, channel, expected in (
            (None, "bioconda", "MIT"), ("BSD-2-Clause", "bioconda", "BSD-2-Clause"),
            (None, "conda-forge", "—"),
        ):
            def conda_info(name, version, offline, preferred_channel):
                consuming = preferred_channel == "bioconda"
                licence = ("MIT" if version == "1.0.0" else None) if consuming else installer
                return {**dependencies._empty_conda_info(name, "bioconda" if consuming else channel), "license": licence}

            with self.subTest(installer=installer, channel=channel), patch(
                "catalogue.dependencies._conda_info", side_effect=conda_info,
            ):
                section = self.build()
                index = lxml_html.parse(str(self.site / "index.html"))
                manager, = index.xpath("//tr[td/a[@href=$entry]]", entry=f"{section['slug']}/index.html")
                self.assertCountEqual(manager[-1].xpath("div/text()"), [
                    "example-package 1.0.0 · MIT", "example-package 2.0.0 · —",
                ])
                suite, = index.xpath("//tr[contains(@class,'is-suite')]")
                self.assertEqual(suite[-1].text_content().strip(), "—")
                members = index.xpath("//tr[@class='wrapper-row']")
                self.assertEqual({r[-2].xpath("string(.//span[@class='dep-ver'])"): r[-1].text_content().strip()
                                  for r in members}, {"1.0.0": "MIT", "2.0.0": "—"})
                page = lxml_html.parse(str(self.site / section["slug"] / "index.html"))
                rows = page.xpath("//details//section[contains(@class,'entry-software')]//tbody/tr")
                self.assertEqual({row[1].text: row[-1].text for row in rows}, {"1.0.0": expected, "2.0.0": "—"})
                self.assertIn("Installer dependency", next(row for row in rows if row[1].text == "1.0.0")[0].text_content())
                self.assertIn("Related software", next(row for row in rows if row[1].text == "2.0.0")[0].text_content())

    def test_every_release_file_needs_an_https_url_and_both_checksums(self):
        asset = {
            "filename": "reference.tsv",
            "url": "https://example.org/reference.tsv",
            "md5": "d41d8cd98f00b204e9800998ecf8427e",
            "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        }
        # A release that is not published may have an unknown licence, but its files are pinned.
        self.manifest.write_text(json.dumps({"license": "unknown", "releases": {"1": {"assets": {"data": asset}}}}))
        self.build()
        for field, value, message in (
            ("md5", None, "release 1: missing or invalid md5 for reference.tsv"),
            ("sha256", "abc123", "release 1: missing or invalid sha256 for reference.tsv"),
            ("url", "http://example.org/reference.tsv", "release 1: reference.tsv needs an https url"),
            ("filename", " ", "release 1: asset data needs a filename"),
        ):
            with self.subTest(field=field):
                broken = {name: content for name, content in asset.items() if name != field}
                if value is not None:
                    broken[field] = value
                self.manifest.write_text(json.dumps({"releases": {"1": {"assets": {"data": broken}}}}))
                with self.assertRaisesRegex(ValueError, message):
                    self.build()

    def test_multiple_managers_keep_their_own_software_compatibility(self):
        self.manifest.write_text(json.dumps({
            "galaxy_data_manager": "data_manager_example",
            "releases": {"1": {"software_compatibility": "first-package ==1.0"}},
        }))
        xml = (self.manager / "data_manager/example.xml").read_text()
        (self.manager / "data_manager/other.xml").write_text(
            xml.replace('id="data_manager_example"', 'id="data_manager_other"')
        )
        other = self.manager / "other"
        other.mkdir()
        (other / "assets.json").write_text(json.dumps({
            "galaxy_data_manager": "data_manager_other",
            "releases": {"2": {"software_compatibility": "second-package ==2.0"}},
        }))
        section = self.build()
        for wrapper in section["wrappers"]:
            expected, absent = (
                ("first-package", "second-package") if wrapper["id"] == "data_manager_example"
                else ("second-package", "first-package")
            )
            document = lxml_html.parse(str(self.site / section["slug"] / "index.html"))
            summary, = document.xpath("//section[@id=$target]", target=wrapper["anchor"] + "-requirements")
            self.assertIn(expected, summary.text_content())
            self.assertNotIn(absent, summary.text_content())


class MarkdownSecurityTests(unittest.TestCase):
    def test_markdown_html_is_sanitized(self):
        source = """# Notes

## Safe heading

<script>alert("unsafe")</script>
<a href="javascript:alert(1)" onclick="alert(2)">unsafe link</a>
<img src="https://example.org/image.png" onerror="alert(3)">
"""
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "README.md"
            path.write_text(source, encoding="utf8")
            rendered = str(rendering.render_readme(path))

        self.assertIn('<h2 id="readme-safe-heading">Safe heading</h2>', rendered)
        self.assertNotIn("<script", rendered)
        self.assertNotIn("javascript:", rendered)
        self.assertNotIn("onclick", rendered)
        self.assertNotIn("onerror", rendered)

    def test_package_homepages_link_only_http_urls(self):
        template = rendering.env.from_string(
            "{% import '_macros.html' as ui %}"
            "{{ ui.requirements_table(r) }}"
        )
        for home, linked in (("https://example.org/pkg", True), ("http://example.org/pkg", True), ("javascript:alert(1)", False), (None, False)):
            with self.subTest(home=home):
                html = template.render(r=[{"name": "pkg", "version": "1", "home": home, "sources": []}])
                package_links = lxml_html.fromstring(html).xpath("//td[@class='cell-tool']/a/@href")
                self.assertEqual(package_links, [home] if linked else [])


class MetadataTests(unittest.TestCase):
    def test_missing_readme_is_rejected_with_its_path(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            folder = Path(temporary_directory) / "example"
            folder.mkdir()
            with self.assertRaisesRegex(
                ValueError,
                str(folder / "README.md"),
            ):
                catalogue_metadata.load_metadata(folder)

    def test_readme_names_have_wrapper_and_folder_fallbacks(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            folder = Path(temporary_directory) / "example"
            folder.mkdir()
            readme = folder / "README.md"
            readme.write_text("# Example suite\n\nDocumentation.\n")
            tool_files = [(folder / "tool.xml", {"name": "Example wrapper"})]
            self.assertEqual(catalogue_sections.section_name(
                folder, catalogue_metadata.load_metadata(folder), tool_files,
            ), "Example suite")
            readme.write_text("Documentation without a heading.\n")
            self.assertEqual(catalogue_sections.section_name(folder, {}, tool_files), "Example wrapper")
            self.assertEqual(catalogue_sections.section_name(folder, {}, []), "example")


class WrapperDocumentationTests(unittest.TestCase):
    def test_macro_expansion_nested_pages_and_source_links(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            folder = root / "tools" / "example"
            folder.mkdir(parents=True)
            (folder / "README.md").write_text(
                "# Example\n\n[First tool](first/tool.xml) and [source](runner.py).\n\n"
                "![Figure](figure.png)\n"
            )
            (folder / ".shed.yml").write_text("name: example\n")
            (folder / "figure.png").write_bytes(b"test image bytes")
            (folder / "runner.py").write_text("# Source link target\n")
            (folder / "tokens.xml").write_text(
                '<macros><token name="@VERSION@">1.2.3</token></macros>'
            )
            (folder / "macros.xml").write_text('''<macros>
<import>../tokens.xml</import>
<xml name="requirements"><requirements>
<requirement type="package" version="@VERSION@">example</requirement>
</requirements></xml>
<xml name="help"><help><![CDATA[
Example @VERSION@
=================

See Details_.

Details
-------

.. image:: ../figure.png

.. image:: $PATH_TO_IMAGES/standard.png

.. image:: ${PATH_TO_IMAGES}/standard.png

`Other wrapper <../second/tool.xml>`_
]]></help></xml>
</macros>''')
            for name in ("first", "second"):
                subfolder = folder / name
                subfolder.mkdir()
                images_folder = subfolder / "static" / "images"
                images_folder.mkdir(parents=True)
                (images_folder / "standard.png").write_bytes(b"standard Galaxy image")
                (subfolder / "tool.xml").write_text(f'''<tool id="{name}" name="{name}" version="@VERSION@+galaxy0">
<macros><import>../macros.xml</import></macros>
<expand macro="requirements"/>
<command>touch must-not-exist</command>
<expand macro="help"/>
</tool>''')
            site = root / "site"
            section = catalogue_build.build_catalogue(site, root / "tools", offline=True)[0]
            self.assertEqual([w["file"] for w in section["wrappers"]], ["first/tool.xml", "second/tool.xml"])
            self.assertEqual(len({w["page_url"] for w in section["wrappers"]}), 2)
            page = site / "example/index.html"
            document = lxml_html.parse(str(page))
            for wrapper in section["wrappers"]:
                self.assertEqual(wrapper["version_tool"], "1.2.3")
                self.assertEqual(wrapper["requirements"][0]["version"], "1.2.3")
                self.assertIn(wrapper["file"], wrapper["source_url"])
                panel, = document.xpath("//details[@id=$id]", id=wrapper["id"])
                self.assertIn("Example 1.2.3", panel.text_content())
                self.assertIn("#second", panel.xpath(".//a/@href"))
                anchor = wrapper["id"] + "-help-details"
                self.assertIn(anchor, panel.xpath(".//@id"))
                self.assertIn("#" + anchor, panel.xpath(".//a/@href"))
                images = [(page.parent / src).read_bytes() for src in panel.xpath(".//img/@src")]
                self.assertCountEqual(images, [b"test image bytes", b"standard Galaxy image", b"standard Galaxy image"])
            self.assertTrue(document.xpath("//a[@href=$url]", url=f"{REPO_URL}/blob/main/tools/example/runner.py"))
            self.assertFalse((folder / "must-not-exist").exists())

    def test_invalid_xml_missing_macros_and_missing_help_identify_source(self):
        sources_to_reject = (
            '<tool>',
            '<tool><macros><import>missing.xml</import></macros><help>Notes</help></tool>',
            '<tool><expand macro="missing"/><help>Notes</help></tool>',
            '<tool><command>echo test</command></tool>',
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "broken.xml"
            for source in sources_to_reject:
                with self.subTest(source=source):
                    path.write_text(source)
                    with self.assertRaisesRegex(ValueError, "broken.xml"):
                        catalogue_tools.parse_tool(path)

    def test_non_tool_xml_is_skipped_but_broken_tools_still_fail(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            shutil.copytree(FIXTURES, root, dirs_exist_ok=True)
            test_data = root / "tools" / "example_analysis" / "test-data"
            test_data.mkdir()
            (test_data / "input.xml").write_text("<deliberately-invalid-fixture>")
            sections = catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
            self.assertEqual(len(sections), 3)
            (test_data / "broken.xml").write_text('<tool id="broken" name="Broken"')
            with self.assertRaisesRegex(ValueError, "broken.xml"):
                catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)

    def test_rst_tables_math_and_external_links_render(self):
        source = """Heading
-------

===== =====
Input Value
===== =====
one   two
===== =====

.. math::

   x^2 = \\frac{a}{b}

`Documentation <https://example.org/docs>`_
"""
        html = str(render_document(source, "restructuredtext", Path("tool.xml"), heading_offset=2))
        self.assertIn("<h3>Heading</h3>", html)
        self.assertIn("<table", html)
        self.assertIn("<math", html)
        self.assertIn("<mfrac>", html)
        self.assertIn('href="https://example.org/docs"', html)

    def test_admonitions_keep_their_classes_but_other_classes_are_removed(self):
        html = str(render_document(".. warning::\n\n   Check the input.\n", "restructuredtext", Path("tool.xml")))
        self.assertIn('<aside class="admonition warning">', html)
        self.assertIn('<p class="admonition-title">Warning</p>', html)
        html = str(render_document(
            '<p class="banner">Text</p>\n\n<aside class="banner">Aside</aside>\n', "markdown", Path("README.md"),
        ))
        self.assertNotIn("banner", html)

    def test_readme_anchors_do_not_clash_with_page_ids(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            shutil.copytree(FIXTURES, root, dirs_exist_ok=True)
            (root / "tools" / "example_project" / "README.md").write_text(
                "# Example Project\n\n## Galaxy tool\n\nSee [the plan](#galaxy-tool).\n"
            )
            catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
            document = lxml_html.parse(str(root / "site" / "example-project" / "index.html"))
        self.assertTrue(document.xpath("//section[@id='galaxy-tool']"))
        self.assertTrue(document.xpath("//h2[@id='readme-galaxy-tool']"))
        self.assertTrue(document.xpath("//a[@href='#readme-galaxy-tool']"))

    def test_readme_title_and_named_anchors_resolve_like_github(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            shutil.copytree(FIXTURES, root, dirs_exist_ok=True)
            analysis = root / "tools" / "example_analysis"
            (analysis / "README.md").write_text(
                '# Example Analysis\n\n## Example Analysis\n\n<a name="install"></a>\nInstall it.\n\n'
                "[Back to top](#example-analysis) [repeat](#example-analysis-1) [install](#install) "
                "[help](example.xml)\n"
            )
            wrapper = analysis / "example.xml"
            wrapper.write_text(wrapper.read_text().replace(
                "Select an installed reference entry.",
                "See [the overview](README.md#example-analysis) and [installation](README.md#install).",
            ))
            catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
            page = root / "site" / "example-analysis" / "index.html"
            document = lxml_html.parse(str(page))
        # The page heading shows the title; the README keeps only its anchor.
        self.assertEqual(document.xpath("//h1/text()"), ["Example Analysis"])
        self.assertTrue(document.xpath("//span[@id='readme-example-analysis']"))
        self.assertEqual(document.xpath("//h2[@id='readme-example-analysis-1']/text()"), ["Example Analysis"])
        self.assertTrue(document.xpath("//a[@name='readme-install']"))
        self.assertLessEqual(
            {"#readme-example-analysis", "#readme-example-analysis-1", "#readme-install"},
            set(document.xpath("//section[@id='README']//a/@href")),
        )
        self.assertLessEqual(
            {"#readme-example-analysis", "#readme-install"}, set(document.xpath("//details//a/@href")),
        )

    def test_restructuredtext_contents_backlinks_to_the_top_resolve(self):
        html = str(render_document(
            ".. contents::\n   :backlinks: top\n\nInputs\n======\n\nText.\n",
            "restructuredtext", Path("tool.xml"), id_prefix="help-",
        ))
        self.assertIn('id="help-contents"', html)
        self.assertIn('href="#help-contents"', html)

    def test_heading_anchors_match_github_and_missing_ones_fail(self):
        html = str(render_document(
            "## Inputs & outputs\n\n## Notes\n\n## Notes\n\n## Übersicht\n\n"
            "[io](#inputs--outputs) [n](#notes-1) [u](#übersicht) [top](#top) [back](#)"
            " [encoded](#%C3%BCbersicht)\n",
            "markdown", Path("README.md"), id_prefix="readme-",
        ))
        document = lxml_html.fragment_fromstring(html, create_parent="div")
        self.assertEqual(
            document.xpath(".//@id"), ["readme-inputs--outputs", "readme-notes", "readme-notes-1", "readme-übersicht"]
        )
        self.assertEqual(
            document.xpath(".//a/@href"),
            ["#readme-inputs--outputs", "#readme-notes-1", "#readme-übersicht", "#top", "#", "#readme-%C3%BCbersicht"],
        )
        with self.assertRaisesRegex(ValueError, "missing headings or anchors: #installation"):
            render_document("## Setup\n\nSee [install](#installation).\n", "markdown", Path("README.md"))

    def test_root_links_separate_images_and_unreadable_paths(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            shutil.copytree(FIXTURES, root, dirs_exist_ok=True)
            (root / "CONTRIBUTING.md").write_text("# Contributing\n")
            for kind in ("tools", "data_managers"):
                entry = root / kind / "shared_name"
                (entry / "docs").mkdir(parents=True)
                (entry / "docs" / "overview.png").write_bytes(kind.encode())
                (entry / "README.md").write_text(
                    f"# Shared {kind}\n\n![overview](docs/overview.png) [guide](/CONTRIBUTING.md)\n"
                )
            test_data = root / "tools" / "example_analysis" / "test-data"
            test_data.mkdir()
            (test_data / "missing-link.xml").symlink_to(root / "missing.xml")
            (test_data / "folder.xml").mkdir()
            site = root / "site"
            catalogue_build.build_catalogue(site, root / "tools", offline=True)
            for kind in ("tools", "data_managers"):
                image = site / "assets" / kind / "shared_name" / "docs" / "overview.png"
                self.assertEqual(image.read_bytes(), kind.encode())
            self.assertIn("/blob/main/CONTRIBUTING.md", (site / "shared-tools" / "index.html").read_text())

    def test_images_must_resolve_to_supported_image_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entry = root / "tools/example_analysis"
            shutil.copytree(FIXTURES / "tools/example_analysis", entry)
            (entry / "page.html").write_text("<p>Documentation</p>")
            for filename in ("page.html", "README.md", "example.xml"):
                with self.subTest(filename=filename):
                    (entry / "README.md").write_text(f"# Entry\n\n![Diagram]({filename})\n")
                    with self.assertRaisesRegex(ValueError, "GIF, JPEG, PNG, SVG or WebP"):
                        catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)

    def test_unsupported_formats_invalid_rst_and_includes_fail_clearly(self):
        for source, format in (
            ("help", "html"),
            (".. missing-directive::\n", "restructuredtext"),
            (".. include:: /etc/passwd\n", "restructuredtext"),
            (".. raw:: html\n\n   <script>alert(1)</script>\n", "restructuredtext"),
        ):
            with self.subTest(format=format, source=source):
                with self.assertRaisesRegex(ValueError, "unsafe.xml"):
                    render_document(source, format, Path("unsafe.xml"))


class CatalogueRegressionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(FIXTURES, self.root, dirs_exist_ok=True)
        self.entry = self.root / "tools" / "example_analysis"
        self.site = self.root / "site"

    def build(self):
        return catalogue_build.build_catalogue(self.site, self.root / "tools", offline=True)

    def test_svg_xml_encodings_entities_and_active_content(self):
        (self.entry / "README.md").write_text("# Example Analysis\n\n![image](image.svg)\n")
        svg = '<svg xmlns="http://www.w3.org/2000/svg">{}</svg>'
        unsafe = [svg.format(body) for body in (
            '<script>/* marker */</script>',
            '<s:script xmlns:s="http://www.w3.org/2000/svg"/>',
            '<g onload="marker()"/>',
            '<a href="java&#x73;cript:marker()"/>',
            '<a href="java&#x09;script:marker()"/>',
            '<foreignObject><p>HTML</p></foreignObject>',
            '<set attributeName="href" to="https://example.org"/>',
        )]
        unsafe.append('<svg xmlns="http://www.w3.org/2000/svg" onload="marker()"/>')
        for encoding in ("utf-8", "utf-16"):
            safe = f'<?xml version="1.0" encoding="{encoding}"?>' + svg.format('<text>only = 3</text>')
            (self.entry / "image.svg").write_bytes(safe.encode(encoding))
            self.build()
            self.assertEqual((self.site / "assets/tools/example_analysis/image.svg").read_bytes(), safe.encode(encoding))
            for content in unsafe:
                with self.subTest(encoding=encoding, svg=content):
                    image = f'<?xml version="1.0" encoding="{encoding}"?>' + content
                    (self.entry / "image.svg").write_bytes(image.encode(encoding))
                    with self.assertRaisesRegex(ValueError, "must not contain scripts"):
                        self.build()
                    self.assertEqual((self.site / "assets/tools/example_analysis/image.svg").read_bytes(), safe.encode(encoding))
        (self.entry / "image.svg").write_bytes(b"not XML")
        with self.assertRaisesRegex(ValueError, "invalid SVG image"):
            self.build()
        for prolog in (
            '<!DOCTYPE svg [<!ENTITY text "marker">]>',
            '<!DOCTYPE svg SYSTEM "https://example.invalid/external.dtd">',
            '<?xml-stylesheet type="text/xsl" href="https://example.invalid/style.xsl"?>',
        ):
            (self.entry / "image.svg").write_text(prolog + svg.format(""))
            with self.subTest(prolog=prolog), self.assertRaisesRegex(ValueError, "active content"):
                self.build()

    def test_cross_page_links_validate_both_directions_after_rendering(self):
        (self.entry / "README.md").write_text(
            "# Example Analysis\n\n## Übersicht\n\n[help](example.xml#using-the-example) [top](example.xml#top)\n"
        )
        wrapper = self.entry / "example.xml"
        wrapper.write_text(wrapper.read_text().replace(
            "## Using the example", "[overview](README.md#%C3%BCbersicht)\n\n## Using the example"
        ))
        self.build()
        page = self.site / "example-analysis" / "index.html"
        self.assertIn("#example_analysis-help-using-the-example", page.read_text())
        for target in ("example.xml#missing", "README.md#missing"):
            published = page.read_bytes()
            (self.entry / "README.md").write_text(f"# Example Analysis\n\n## Übersicht\n\n[broken]({target})\n")
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, r"example-analysis/index.html:.*missing"):
                self.build()
            self.assertEqual(page.read_bytes(), published)
        (self.entry / "README.md").write_text("# Example Analysis\n\n## Übersicht\n")
        wrapper.write_text(wrapper.read_text().replace("README.md#%C3%BCbersicht", "README.md#missing"))
        with self.assertRaisesRegex(ValueError, r"example-analysis/index.html:.*missing"):
            self.build()

    def test_relative_links_to_another_entry_stay_in_the_catalogue(self):
        with (self.entry / "README.md").open("a") as readme:
            readme.write("\n[Manager](../../data_managers/example/README.md)\n"
                         "\n[Manager folder](../../data_managers/example/)\n")
        self.build()
        page = lxml_html.parse(str(self.site / "example-analysis/index.html"))
        for label in ("Manager", "Manager folder"):
            self.assertEqual(page.xpath("//a[text()=$label]/@href", label=label),
                             ["../example-data-manager/index.html"])

    def test_wrapper_licence_links_use_the_entry_file_or_default(self):
        for own_file, label, expected in (
            (False, "MIT", "/blob/main/LICENSE"),
            (True, "Entry licence", "/blob/main/tools/example_analysis/LICENSE"),
        ):
            with self.subTest(own_file=own_file):
                license_file = self.entry / "LICENSE"
                if own_file:
                    license_file.write_text("GPL-3.0\n")
                else:
                    license_file.unlink(missing_ok=True)
                self.build()
                document = lxml_html.parse(str(self.site / "example-analysis/index.html"))
                licence, = document.xpath("//main//a[starts-with(., 'Wrapper licence:')]")
                self.assertEqual(licence.text_content(), f"Wrapper licence: {label}")
                self.assertEqual(licence.get("href"), f"{REPO_URL}{expected}")


class EmptyCatalogueTests(unittest.TestCase):
    def test_empty_roots_and_nested_fixtures_are_not_catalogue_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site = root / "site"
            shutil.copytree(FIXTURES, root / "tests" / "fixtures" / "catalogue")
            for readmes in (False, True):
                if readmes:
                    for name in ("tools", "data_managers"):
                        folder = root / name
                        folder.mkdir()
                        (folder / "README.md").write_text("# Contribution instructions\n")
                with self.subTest(contribution_readmes=readmes):
                    sections = catalogue_build.build_catalogue(site, root / "tools", offline=True)
                    self.assertEqual(sections, [])
                    self.assertEqual(list(site.rglob("*.html")), [site / "index.html"])
                    document = lxml_html.parse(str(site / "index.html"))
                    self.assertEqual(document.xpath("//*[@id='empty-catalogue']/p/text()"), ["No catalogue entries found."])
                    self.assertFalse(document.xpath("//*[@id='tool-search']"))
                    self.assertIn(REPO_URL, document.xpath("//a/@href"))


class RepositoryLinkTests(unittest.TestCase):
    def test_custom_repository_and_revision_reach_every_source_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repository, site = root / "repository", root / "site"
            shutil.copytree(FIXTURES, repository)
            entry = repository / "tools/example_analysis"
            (entry / "LICENSE").write_text("Example licence\n")
            (entry / "README.md").write_text(
                (entry / "README.md").read_text()
                + "\n[Licence](LICENSE) · [Files](test-data)\n"
            )
            (entry / "test-data").mkdir()
            repo_url = "https://github.com/contributor/catalogue-fork"
            for source_ref, encoded_ref in (("abc123", "abc123"), ("trial/msbuddy", "trial%2Fmsbuddy")):
                with self.subTest(source_ref=source_ref):
                    catalogue_build.build_catalogue(
                        site, repository / "tools", offline=True,
                        repo_url=repo_url + "/", source_ref=source_ref,
                    )
                    references = set()
                    for page in site.rglob("index.html"):
                        html = page.read_text()
                        self.assertIn("contributor / catalogue-fork", html)
                        self.assertNotIn(REPO_URL, html)
                        references.update(lxml_html.fromstring(html).xpath("//a/@href"))
                    expected = (
                        "blob/{ref}/LICENSE",
                        "blob/{ref}/tools/example_analysis/LICENSE",
                        "blob/{ref}/tools/example_analysis/README.md",
                        "tree/{ref}/tools/example_analysis/",
                        "tree/{ref}/tools/example_analysis/test-data",
                        "blob/{ref}/tools/example_analysis/example.xml",
                        "blob/{ref}/data_managers/example/data_manager/example.xml",
                        "blob/{ref}/data_managers/example/data_manager/assets.json",
                    )
                    self.assertIn(repo_url, references)
                    for path in expected:
                        self.assertIn(repo_url + "/" + path.format(ref=encoded_ref), references)
                    self.assertIn("https://github.com/example/analysis", references)
                    self.assertIn("https://huggingface.co/example/reference-models", references)

    def test_invalid_source_settings_do_not_remove_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory) / "site"
            site.mkdir()
            marker = site / "existing.txt"
            marker.write_text("Keep existing output")
            for settings in ({"repo_url": "javascript:alert(1)"}, {"source_ref": " "}):
                with self.subTest(settings=settings), self.assertRaises(ValueError):
                    catalogue_build.build_catalogue(site, offline=True, **settings)
                self.assertTrue(marker.exists())


class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary_directory = tempfile.TemporaryDirectory()
        temporary_root = Path(cls.temporary_directory.name)
        cls.repository = temporary_root / "repository"
        shutil.copytree(FIXTURES, cls.repository)
        cls.site = temporary_root / "site"
        cls.sections = catalogue_build.build_catalogue(
            site_dir=cls.site,
            docs_dir=cls.repository / "tools",
            offline=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.temporary_directory.cleanup()

    def test_complete_offline_render_has_expected_files(self):
        entry_count = sum(
            len(list((self.repository / folder).glob("*/README.md")))
            for folder in ("tools", "data_managers")
        )
        self.assertEqual(len(self.sections), entry_count)
        self.assertEqual(
            len(list(self.site.rglob("*.html"))), entry_count + 1 + sum(section["count"] for section in self.sections)
        )
        self.assertEqual(
            [section["title"] for section in self.sections],
            sorted((section["title"] for section in self.sections), key=str.casefold),
        )
        self.assertEqual(
            {section["slug"] for section in self.sections},
            {"example-analysis", "example-project", "example-data-manager"},
        )
        self.assertTrue((self.site / ".nojekyll").exists())
        self.assertTrue((self.site / "static" / "style.css").exists())
        self.assertTrue((self.site / "static" / "app.js").exists())
        font_dir = self.site / "static" / "vendor" / "mona-sans"
        self.assertTrue((font_dir / "MonaSansVF.woff2").is_file())
        self.assertTrue((font_dir / "OFL.txt").is_file())

    def test_offline_build_labels_every_page(self):
        for path in self.site.rglob("index.html"):
            with self.subTest(page=path):
                self.assertEqual(path.read_text().count("Offline build:"), 1)

    def test_live_build_labels_available_prereleases_without_offline_notice(self):
        def conda_info(name, version, **kwargs):
            return {
                **dependencies._empty_conda_info(name, "bioconda"),
                "latest_version": "999.0rc1",
                "out_of_date": True,
            }

        upstream = {
            "label": "GitHub",
            "url": "https://github.com/example/project",
            "version": "999.0rc1",
        }
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory) / "site"
            with patch("catalogue.dependencies._conda_info", side_effect=conda_info), patch(
                "catalogue.dependencies._resolve_upstream_cached", return_value=upstream,
            ), patch("catalogue.toolshed.repository_links", return_value=[]):
                catalogue_build.build_catalogue(site_dir=site, docs_dir=self.repository / "tools")
            for path in site.rglob("index.html"):
                with self.subTest(page=path):
                    html = path.read_text()
                    self.assertNotIn("Offline build:", html)
                    self.assertIn("999.0rc1 (pre-release)", html)
                    self.assertNotIn("999.0rc1", html.replace("999.0rc1 (pre-release)", ""))

    def test_index_lists_supported_dependency_sources(self):
        index_html = (self.site / "index.html").read_text(encoding="utf8")
        self.assertIn(
            "https://anaconda.org/bioconda/example-package",
            index_html,
        )
        self.assertIn(
            "https://github.com/example/analysis",
            index_html,
        )

    def test_toolshed_links_distinguish_published_missing_and_unchecked_destinations(self):
        names = ("suite_example", "first", "second")
        for states, selected, label in (
            (("published", "published", "published"), ["suite_example"], "View in Tool Shed"),
            (("missing", "published", "published"), ["first", "second"], "first"),
            (("missing", "missing", "missing"), [], "Not listed in Tool Shed"),
            (("missing", "unknown", "missing"), [], "Tool Shed availability not checked"),
        ):
            with self.subTest(states=states), tempfile.TemporaryDirectory() as directory:
                repositories = [{
                    "owner": "example", "name": name, "kind": "suite" if name == names[0] else "repository",
                    "status": status, "url": f"https://toolshed.g2.bx.psu.edu/view/example/{name}",
                } for name, status in zip(names, states)]
                site = Path(directory) / "site"
                with patch("catalogue.toolshed.repository_links", return_value=repositories):
                    catalogue_build.build_catalogue(site, self.repository / "tools", offline=True)
                page = lxml_html.parse(str(site / "example-analysis/index.html"))
                for group in ("//div[@class='detail-title']", "//*[@id='tool-shed']"):
                    links = page.xpath(group + "//a[@class='shed-action']")
                    self.assertEqual([link.get("href").rsplit("/", 1)[1] for link in links], selected)
                    for link in links:
                        self.assertEqual(link.get("target"), "_blank")
                        self.assertIn("noopener", link.get("rel"))
                self.assertIn(label, page.xpath("//*[@id='tool-shed']")[0].text_content())

    def test_readme_hints_feed_metadata_without_repeating_in_the_body(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "README.md"
            source.write_text(
                "# Example\n\n## Overview\n\nScientific overview.\n\n"
                "Main dependency: example-package\n\nConda channel: bioconda\n\n"
                "Upstream source: [Project](https://github.com/example/project)\n\n"
                "## Usage\n\n- Main dependency: list-example\n\n"
                "```text\nConda channel: code-example\n```\n"
            )
            metadata = catalogue_metadata.load_metadata(source.parent)
            self.assertEqual(metadata["main_dependency"], "example-package")
            self.assertEqual(metadata["upstream_sources"], ["https://github.com/example/project"])
            document = lxml_html.fragment_fromstring(str(rendering.render_readme(source)), create_parent="div")
            self.assertEqual(document.xpath("./h2/text()"), ["Overview", "Usage"])
            self.assertEqual(document.xpath("./p/text()"), ["Scientific overview."])
            self.assertIn("Main dependency: list-example", document.xpath(".//li")[0].text_content())
            self.assertIn("Conda channel: code-example", document.xpath(".//pre")[0].text_content())

    def test_readme_overview_replaces_the_entry_lead_and_retains_links(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory) / "repository"
            shutil.copytree(FIXTURES, repository)
            readme = repository / "tools/example_analysis/README.md"
            readme.write_text(
                "# Example Analysis\n\n## Overview\n\nA **scientific** introduction.\n\n"
                "## Usage\n\nRead the [overview](#overview), [title](#example-analysis) "
                "and [wrapper help](example.xml).\n\n"
                "### Running the example\n\nReturn to [usage](#usage) or "
                "[this step](#running-the-example).\n"
            )
            manager_readme = repository / "data_managers/example/README.md"
            manager_readme.write_text("# Example Data Manager\n\n## Usage\n\nSynthetic provider instructions.\n")
            site = Path(directory) / "site"
            catalogue_build.build_catalogue(site, repository / "tools", offline=True)
            document = lxml_html.parse(str(site / "example-analysis/index.html"))
            intro, = document.xpath("//section[@aria-label='Overview']")
            self.assertIn("A scientific introduction.", intro.text_content())
            self.assertTrue(intro.xpath("./p/strong"))
            self.assertFalse(document.xpath("//p[@class='lead']"))
            for anchor in ("overview", "example-analysis", "usage", "running-the-example"):
                self.assertEqual(len(document.xpath(f"//*[@id='readme-{anchor}']")), 1)
            usage, = document.xpath("//section[contains(@class, 'entry-usage')]")
            self.assertIn("x-ignore", usage.attrib)
            self.assertEqual(usage.xpath("./h2/text()"), ["Usage"])
            self.assertEqual(usage.xpath("./h3/text()"), ["Running the example"])
            self.assertEqual(len(document.xpath("//h2[.='Usage']")), 1)
            self.assertEqual(usage.xpath(".//a/@href"), [
                "#readme-overview", "#readme-example-analysis", "#example_analysis",
                "#readme-usage", "#readme-running-the-example",
            ])
            following = intro.xpath("following-sibling::*")
            self.assertEqual(following[0], usage)
            self.assertEqual([section.xpath("./h2/text() | ./div[@class='tool-list-heading']/h2/text()")
                              for section in following[1:4]], [
                ["Galaxy tool(s)"], ["Reference data"], ["Sources and licence"],
            ])
            self.assertEqual(document.xpath("//section[@id='README']/h2/text()"), ["Sources and licence"])
            fallback = lxml_html.parse(str(site / "example-data-manager/index.html"))
            self.assertTrue(fallback.xpath("//p[@class='lead']"))
            self.assertFalse(fallback.xpath("//section[contains(@class, 'entry-usage')]"))
            self.assertEqual(fallback.xpath("//section[@id='README']/h2/text()"), ["Usage", "Sources and licence"])
            self.assertIn("Synthetic provider", fallback.xpath("//section[@id='README']")[0].text_content())
            readme.write_text(
                '# Example Analysis\n\n## Overview <a id="summary"></a>\n\nIntroduction.\n\n'
                '## Usage\n\nRead the [summary](#summary).\n'
            )
            rendered = rendering.render_readme(readme)
            overview, body = rendering._split_readme_overview(rendered)
            self.assertFalse(overview)
            self.assertEqual(body, rendered)
            self.assertIn('id="readme-summary"', body)

    def test_readme_usage_extraction_preserves_custom_headings_and_ignores_nonleading_sections(self):
        for rendered in (
            "<h2>Installation</h2><p>Install it.</p>",
            "<h2>Usage</h2><h2>Notes</h2><p>Later.</p>",
            "<p>Introduction.</p><h2>Usage</h2><p>Run it.</p>",
            "<h2>Installation</h2><p>Install it.</p><h2>Usage</h2><p>Run it.</p>",
        ):
            with self.subTest(rendered=rendered):
                self.assertEqual(rendering._split_readme_usage(rendered), ("", rendered))
        rendered = (
            '<span id="title"></span><h2 id="usage">Usage <a id="custom"></a></h2>'
            '<p><a href="wrappers/example.html">Wrapper help</a></p>'
            '<h3 id="step">Step</h3><p>Run it.</p><h2 id="notes">Notes</h2><p>Later.</p>'
        )
        usage, body = rendering._split_readme_usage(rendered)
        usage = lxml_html.fragment_fromstring(str(usage), create_parent="div")
        body = lxml_html.fragment_fromstring(str(body), create_parent="div")
        self.assertEqual(usage.xpath(".//*[@id]/@id"), ["title", "usage", "custom", "step"])
        self.assertEqual(usage.xpath(".//a/@href"), ["wrappers/example.html"])
        self.assertEqual(usage.xpath("./h2/@id"), ["usage"])
        self.assertEqual(body.xpath(".//*[@id]/@id"), ["notes"])
        self.assertEqual(body.xpath("./p/text()"), ["Later."])

    def test_wrapper_citations_reuse_readme_references_and_keep_missing_doi_links(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory) / "repository"
            shutil.copytree(FIXTURES, repository)
            folder = repository / "tools/example_analysis"
            readme = folder / "README.md"
            readme.write_text(readme.read_text() + (
                "\n## Acknowledgements\n\n"
                "- Example, A. (2024). [An example paper](https://doi.org/10.1234/example). "
                "*Example Journal*, 4(2), 12–15.\n"
            ))
            xml = folder / "example.xml"
            xml.write_text(xml.read_text().replace("</tool>", (
                '<citations><citation type="doi">10.1234/Example</citation>'
                '<citation type="doi">10.1234/missing</citation></citations></tool>'
            )))
            site = Path(directory) / "site"
            catalogue_build.build_catalogue(site, repository / "tools", offline=True)
            document = lxml_html.parse(str(site / "example-analysis/index.html"))
            matched, fallback = document.xpath("//section[@id='example_analysis-citations']/ul/li")
            link, = matched.xpath("./a")
            self.assertEqual(link.text, "An example paper")
            full, = document.xpath("//*[@id=$anchor]", anchor=link.get("href")[1:])
            self.assertIn("Example, A. (2024).", full.text_content())
            self.assertIn("4(2), 12–15.", full.text_content())
            self.assertEqual(full.xpath("./em/text()"), ["Example Journal"])
            link, = full.xpath("./a")
            self.assertEqual(link.text, "An example paper")
            self.assertEqual(link.get("href"), "https://doi.org/10.1234/example")
            self.assertEqual(link.get("target"), "_blank")
            self.assertIn("noopener", link.get("rel"))
            self.assertEqual(fallback.text_content().strip(), "10.1234/missing")
            self.assertEqual(fallback.xpath("./a/@href"), ["https://doi.org/10.1234/missing"])

    def test_readme_citations_preserve_existing_anchors_and_exclude_other_sections(self):
        rendered = (
            '<h2>Usage</h2><ul><li><a href="https://doi.org/10.1234/usage">Usage example</a></li></ul>'
            '<h2>Acknowledgements</h2><ul>'
            '<li>Author. <a href="https://doi.org/10.1234/paper">Paper title</a>.</li>'
            '<li><a href="https://doi.org/10.1234/relative">Paper</a> <a href="#notes">Notes</a></li>'
            '<li id="local-credit"><a href="https://doi.org/10.1234/local">Paper</a></li>'
            '</ul><h2>Wrapper contributors</h2><ul>'
            '<li><a href="https://doi.org/10.1234/contributor">Contributor</a></li></ul>'
        )
        document = lxml_html.fragment_fromstring(rendered, create_parent="div")
        matches = rendering._readme_references(document)
        self.assertEqual(set(matches), {"10.1234/paper", "10.1234/relative", "10.1234/local"})
        self.assertEqual(matches["10.1234/local"]["anchor"], "local-credit")

    def test_source_badges_identify_newer_versions_on_index_and_entry_pages(self):
        url = "https://github.com/example/analysis"
        for candidate, newer in (("1.1.0", True), ("1.0.0", False), ("0.9.0", False), (None, False)):
            upstream = {"label": "GitHub", "url": url, "version": candidate}
            with self.subTest(candidate=candidate), tempfile.TemporaryDirectory() as directory:
                site = Path(directory) / "site"
                with patch("catalogue.dependencies._resolve_upstream_cached", return_value=upstream):
                    catalogue_build.build_catalogue(site, self.repository / "tools", offline=True)

                index = lxml_html.parse(str(site / "index.html"))
                for slug in ("example-analysis", "example-data-manager"):
                    row, = index.xpath("//tr[td/a[@href=$entry]]", entry=f"{slug}/index.html")
                    page = lxml_html.parse(str(site / slug / "index.html"))
                    requirements, = page.xpath("//details/section[contains(@class, 'entry-software')]")
                    for container in (row, requirements):
                        badge, = container.xpath(".//a[contains(@class, 'src-chip') and @href=$url]", url=url)
                        self.assertEqual("src-chip--newer" in badge.classes, newer)
                        self.assertEqual(badge.xpath("./span[@class='src-chip__ver']/text()"), [candidate] if candidate else [])
                        self.assertEqual(badge.get("title"), "Newer than the pinned version" if newer else None)
                        self.assertEqual("↑" in badge.text_content(), newer)
                        self.assertFalse(container.xpath(".//*[contains(@class, 'software-status')]"))

    def test_offline_index_uses_plain_badges_for_unavailable_versions(self):
        document = lxml_html.parse(str(self.site / "index.html"))
        badges = document.xpath("//a[contains(concat(' ', @class, ' '), ' src-chip ')]")
        self.assertTrue(badges)
        for badge in badges:
            self.assertNotIn("src-chip--newer", badge.classes)
            self.assertFalse(badge.xpath("./span[@class='src-chip__ver']"))

    def test_link_validation_rejects_duplicate_bookmarks(self):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory)
            (site / "index.html").write_text('<h2 id="requirements">A</h2><h3 id="requirements">B</h3>')
            with self.assertRaisesRegex(ValueError, "duplicate IDs: requirements"):
                validate_site_links(site)

    def test_single_wrapper_help_bookmark_and_legacy_page(self):
        for section in self.sections:
            for wrapper in section["wrappers"]:
                with self.subTest(wrapper=wrapper["page_url"]):
                    directory = self.site / section["slug"]
                    page = lxml_html.parse(str(directory / "index.html"))
                    heading, = page.xpath("//details/section[@id=$anchor]//h3[@id='tool-help']",
                                          anchor=wrapper["anchor"] + "-help")
                    label = "Galaxy data manager help" if wrapper["is_data_manager"] else "Galaxy tool help"
                    self.assertEqual(heading.text, label)
                    self.assertEqual(page.xpath("//details//a[text()='View wrapper XML']/@href"), [wrapper["source_url"]])
                    self.assertEqual(page.xpath("//h3[@id='dependencies']/text()"), ["Requirements"])
                    old = directory / "wrappers" / Path(wrapper["file"]).with_suffix(".html")
                    redirect = lxml_html.parse(str(old))
                    link, = redirect.xpath("//link[@rel='canonical']/@href")
                    path, fragment = link.split("#")
                    self.assertEqual((old.parent / path).resolve(), (directory / "index.html").resolve())
                    self.assertEqual(fragment, wrapper["anchor"])

    def test_suite_help_bookmark_and_per_wrapper_requirements(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / "tests/fixtures/catalogue-ui/tools", root / "tools")
            suite, = catalogue_build.build_catalogue(root / "site", root / "tools", offline=True)
            document = lxml_html.parse(str(root / "site" / suite["slug"] / "index.html"))
            self.assertEqual(document.xpath("//section[@id='galaxy-tools']//h2[@id='tool-help']/text()"), ["Galaxy tool(s)"])
            self.assertFalse(document.xpath("//main//span[contains(@class, 'entry-kind--')]"))
            panels = document.xpath("//details")
            self.assertEqual(len(panels), len(suite["wrappers"]))
            for panel, wrapper in zip(panels, suite["wrappers"]):
                self.assertEqual(panel.get("id"), wrapper["anchor"])
                self.assertEqual(panel.xpath("./summary//span[@class='wrapper-name']/text()"), [wrapper["name"]])
                rows = panel.xpath("./section[contains(@class, 'entry-software')]//tbody/tr")
                self.assertCountEqual([(r[0].text_content().strip(), r[1].text_content().strip()) for r in rows],
                                      [(r["name"], r["version"]) for r in wrapper["requirements"]])
                self.assertEqual(panel.xpath(".//a[.='View wrapper XML']/@href"), [wrapper["source_url"]])

    def test_data_managers_and_consumers_have_bidirectional_table_links(self):
        manager = lxml_html.parse(str(self.site / "example-data-manager/index.html"))
        consumer = lxml_html.parse(str(self.site / "example-analysis/index.html"))
        tables = "//section[@id='reference-data']"
        self.assertEqual(manager.xpath(tables + "/h2/text()"), ["Supplied data tables"])
        self.assertEqual(consumer.xpath(tables + "/h2/text()"), ["Reference data"])
        links = tables + "//tr[normalize-space(td[1])='example_models']/td[2]/a/@href"
        self.assertEqual(manager.xpath(links), ["../example-analysis/index.html#example_analysis"])
        self.assertEqual(consumer.xpath(links), ["../example-data-manager/index.html#data_manager_example"])
        unused, = manager.xpath(tables + "//tr[normalize-space(td[1])='unused_models']/td[2]")
        self.assertEqual(unused.text_content().strip(), "No consuming wrapper in this repository yet.")
        self.assertEqual(manager.xpath("//summary//span[@class='member-version']/text()"), ["7.0.0+galaxy2"])

    def test_manager_version_report_uses_installer_packages_not_model_versions(self):
        from catalogue.version_report import write_version_report

        managers = [section for section in self.sections if section["kind"] == "data-manager"]
        path = self.site / "manager-versions.md"
        write_version_report(managers, path)
        report = path.read_text()
        self.assertEqual(report.count("| python | 3.12 |"), 1)
        self.assertIn("not model/data releases", report)
        self.assertIn("No lookups configured", report.split("### Upstream releases/tags")[1])
        manager, = managers
        self.assertEqual(manager["version_tool"], "7.0.0")
        self.assertNotIn("| python | 7.0.0 |", report)


if __name__ == "__main__":
    unittest.main()
