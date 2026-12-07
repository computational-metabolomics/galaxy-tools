import gzip
import shutil
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from catalogue import dependencies
from catalogue.builder import build_catalogue
from catalogue.source_cache import build_cache
from catalogue.version_report import write_version_report


class DependencyCacheTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(build_cache())

    def test_conda_reuses_lookups_but_returns_independent_results(self):
        info = {**dependencies._empty_conda_info("example", "bioconda"), "latest_version": "2.0"}
        with patch.object(dependencies, "check_conda_package", return_value=info) as lookup:
            first = dependencies._conda_info("example", "1.0", preferred_channel="bioconda")
            first["latest_version"] = "changed"
            second = dependencies._conda_info("example", "1.0", preferred_channel="bioconda")
            self.assertEqual(second["latest_version"], "2.0")
            lookup.assert_called_once_with(
                "example", "1.0", channels=("bioconda", "conda-forge", "defaults"),
            )
            dependencies._conda_info("example", "1.1", preferred_channel="bioconda")
            dependencies._conda_info("example", "1.0", preferred_channel="conda-forge")
            self.assertEqual(lookup.call_count, 3)

    def test_conda_failure_is_cached_and_offline_ignores_live_cache(self):
        for channel in ("bioconda", "conda-forge"):
            with self.subTest(channel=channel):
                with patch.object(dependencies, "check_conda_package", side_effect=requests.Timeout("unavailable")) as lookup:
                    for _ in range(2):
                        info = dependencies._conda_info("example", "1.0", preferred_channel=channel)
                        self.assertIsNone(info["latest_version"])
                        self.assertEqual(info["channel"], channel)
                        self.assertEqual(info["channel_url"], f"https://anaconda.org/{channel}/example")
                        self.assertIsNone(info["out_of_date"])
                    lookup.assert_called_once()
                with patch.object(dependencies, "check_conda_package", side_effect=AssertionError("network")):
                    info = dependencies._conda_info("example", "1.0", offline=True, preferred_channel=channel)
                self.assertIsNone(info["latest_version"])
                self.assertEqual(info["channel"], channel)
                self.assertEqual(info["channel_url"], f"https://anaconda.org/{channel}/example")
                self.assertIsNone(info["out_of_date"])

    def test_unexpected_lookup_errors_reach_the_caller(self):
        for function, lookup, args in (
            (dependencies._conda_info, "check_conda_package", ("example", "1")),
            (dependencies._resolve_upstream_cached, "resolve_upstream", ("https://github.com/example/project",)),
        ):
            with patch.object(dependencies, lookup, side_effect=RuntimeError("internal error")):
                with self.assertRaisesRegex(RuntimeError, "internal error"):
                    function(*args)

    def test_provider_requires_a_matching_hostname(self):
        with patch.object(dependencies.requests, "get", side_effect=AssertionError("unexpected network access")):
            for provider in ("github.com", "bitbucket.org", "pypi.org", "bioconductor.org"):
                for host in ("unrelated-" + provider, provider + ".example.org"):
                    with self.subTest(host=host):
                        source = dependencies.resolve_upstream(f"https://{host}/example/project")
                        self.assertEqual(source["provider"], "web")

    def test_upstream_mapping_order_reuses_cached_lookup(self):
        entry = {"url": "https://github.com/example/project", "label": "Project"}
        with patch.object(dependencies, "resolve_upstream", return_value={"version": "2.0"}) as lookup:
            first = dependencies._resolve_upstream_cached(entry)
            second = dependencies._resolve_upstream_cached(dict(reversed(list(entry.items()))))
        self.assertEqual(first, second)
        lookup.assert_called_once_with(entry)

    def test_upstream_failure_is_cached_and_offline_keeps_only_explicit_version(self):
        entry = {"url": "https://github.com/example/project", "version": "1.0"}
        with patch.object(dependencies, "resolve_upstream", side_effect=requests.Timeout("unavailable")) as lookup:
            self.assertIsNone(dependencies._resolve_upstream_cached(entry))
            self.assertIsNone(dependencies._resolve_upstream_cached(entry))
            lookup.assert_called_once()
        with patch.object(dependencies.requests, "get", side_effect=AssertionError("network")):
            info = dependencies._resolve_upstream_cached(entry, offline=True)
            unknown = dependencies._resolve_upstream_cached(entry["url"], offline=True)
        self.assertEqual(info["version"], "1.0")
        self.assertIsNone(unknown["version"])


class BuildLookupTests(unittest.TestCase):
    def test_later_build_retries_all_metadata_providers(self):
        calls = Counter()

        def respond(url, **kwargs):
            calls[url] += 1
            if state == "unavailable":
                raise requests.Timeout()
            response = Mock(status_code=200)
            if url.endswith("/example-package") or url.endswith("/python"):
                response.json.return_value = {
                    "name": url.rsplit("/", 1)[-1],
                    "latest_version": ["9.0"] if state == "malformed" else "9.0",
                    "license": ["MIT"] if state == "malformed" else "MIT",
                }
            elif url == "https://pypi.org/pypi/example-package/json":
                response.json.return_value = {"info": {"version": {"release": "6.0"} if state == "malformed" else "6.0"}}
            elif url.endswith("/releases/latest"):
                response.json.return_value = {"tag_name": "v8.0"}
            elif url.endswith("/api/repositories"):
                response.json.return_value = [{"owner": "example", "name": "example_analysis"}]
            elif url.endswith("/PACKAGES.gz"):
                response.content = gzip.compress(b"Package: Example\nVersion: 7.0\n")
            else:
                self.fail(f"Unexpected lookup: {url}")
            return response

        with tempfile.TemporaryDirectory() as directory, patch("requests.get", side_effect=respond):
            root = Path(directory)
            shutil.copytree(Path(__file__).parent / "fixtures/catalogue", root, dirs_exist_ok=True)
            readme = root / "tools/example_analysis/README.md"
            with readme.open("a") as handle:
                handle.write("\nUpstream source: https://bioconductor.org/packages/Example/\n")
                handle.write("\nUpstream source: https://pypi.org/project/example-package/\n")
            for state in ("unavailable", "malformed", "valid"):
                calls.clear()
                sections = build_catalogue(root / "site", root / "tools")
                report = root / "versions.md"
                write_version_report(sections, report)
                report_version = "6.0 | Newer available" if state == "valid" else "Unknown | Unknown"
                self.assertIn(f"| PyPI | {report_version} |", report.read_text())
                entry = next(s for s in sections if s["slug"] == "example-analysis")
                main = entry["main_dependency"]
                remote = {s["label"]: s["version"] for s in main["sources"]}
                self.assertEqual(main["latest"], "9.0" if state == "valid" else None)
                requirement, = entry["wrappers"][0]["requirements"]
                self.assertEqual(requirement["license"], "MIT" if state == "valid" else None)
                self.assertEqual(remote["PyPI"], "6.0" if state == "valid" else None)
                self.assertEqual(remote["GitHub"], "8.0" if state != "unavailable" else None)
                self.assertEqual(remote["Bioconductor"], "7.0" if state != "unavailable" else None)
                self.assertEqual(entry["toolshed_repositories"][0]["status"], "published" if state != "unavailable" else "unknown")
                self.assertTrue(calls)
                self.assertTrue(all(count == 1 for count in calls.values()), calls)


if __name__ == "__main__":
    unittest.main()
