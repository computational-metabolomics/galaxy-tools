import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from catalogue.build import build_catalogue
from catalogue.documentation import render_document
from lxml import html


ROOT = Path(__file__).parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
# Unmodified dist/cdn.min.js of @alpinejs/csp 3.17.4, from
# https://cdn.jsdelivr.net/npm/@alpinejs/csp@3.17.4/dist/cdn.min.js; update it with the runtime.
ALPINE_CSP_SHA256 = "0d18d7f8d7910e2e0212f0f056b12f50bebc3abb7d88d2f7c7cb4c336fe4519a"


class FrontendRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary_directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary_directory.cleanup)
        root = Path(cls.temporary_directory.name)
        repository = root / "repository"
        shutil.copytree(FIXTURES / "catalogue", repository)
        shutil.copytree(FIXTURES / "catalogue-ui" / "tools", repository / "tools", dirs_exist_ok=True)
        cls.site = root / "site"
        cls.sections = build_catalogue(cls.site, repository / "tools", offline=True)
        cls.pages = {path: html.parse(str(path)) for path in cls.site.rglob("index.html")}
        cls.index = cls.pages[cls.site / "index.html"]

    def test_search_payload_contains_all_search_fields_once(self):
        payload, = self.index.xpath("//script[@type='application/json']/text()")
        entries = json.loads(payload)
        self.assertEqual(len(entries), len(self.sections))
        for entry, section in zip(entries, self.sections):
            self.assertEqual(set(entry), {"slug", "kind", "search"})
            self.assertEqual(entry["slug"], section["slug"])
            self.assertEqual(entry["kind"], section["filter_type"])
            terms = [section["title"], section["description"]]
            if section["main_dependency"]:
                terms.append(section["main_dependency"]["name"])
            terms.extend(wrapper["name"] for wrapper in section["wrappers"])
            terms.extend(requirement["name"] for wrapper in section["wrappers"]
                         for requirement in wrapper["requirements"])
            for term in filter(None, terms):
                self.assertIn(term.lower(), entry["search"])
        self.assertFalse(self.index.xpath("//*[@data-search or @data-kind or @data-slug]"))

    def test_payload_escapes_script_end_tags_and_quotes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entry = root / "tools" / "unsafe_name"
            entry.mkdir(parents=True)
            name = '</script><script x-init="attack">& "quote" \'single\''
            (entry / "README.md").write_text("# Fixture\n\nSafe content.\n")
            (entry / ".shed.yml").write_text(json.dumps({"description": name}))
            build_catalogue(root / "site", root / "tools", offline=True)
            document = html.parse(str(root / "site" / "index.html"))
            payload, = document.xpath("//script[@type='application/json']/text()")
            self.assertNotIn("<", payload)
            self.assertIn(name.lower(), json.loads(payload)[0]["search"])
            self.assertFalse(document.xpath("//*[@x-init='attack']"))

    def test_every_page_loads_local_runtime_after_components(self):
        for path, page in self.pages.items():
            with self.subTest(page=path.relative_to(self.site)):
                scripts = page.xpath("//script[@src]")
                sources = [urlsplit(script.get("src")) for script in scripts]
                self.assertEqual([Path(src.path).name for src in sources], ["app.js", "cdn.min.js"])
                self.assertTrue(sources[-1].path.endswith("/vendor/alpine-csp/cdn.min.js"))
                for script, src in zip(scripts, sources):
                    self.assertIn("defer", script.attrib)
                    self.assertFalse(src.scheme or src.netloc)
                    self.assertTrue((path.parent / src.path).is_file())
        runtime = self.site / "static" / "vendor" / "alpine-csp" / "cdn.min.js"
        self.assertEqual(hashlib.sha256(runtime.read_bytes()).hexdigest(), ALPINE_CSP_SHA256)
        self.assertIn("MIT", runtime.with_name("LICENSE.md").read_text())

    def test_static_catalogue_retains_navigation_without_scripts(self):
        rows = self.index.xpath("//tr[td[@class='cell-tool']]")
        self.assertEqual(len(rows), len(self.sections))
        for row, section in zip(rows, self.sections):
            self.assertNotIn("hidden", row.attrib)
            url = f"{section['slug']}/index.html"
            self.assertEqual(row.xpath("td[@class='cell-tool']/a/@href"), [url])
            self.assertEqual(self.pages[self.site / url].xpath("//details/@id"),
                             [wrapper["anchor"] for wrapper in section["wrappers"]])
            controls = row.xpath("td[@class='cell-tool']/button")
            if section["count"] > 1:
                arrow, toggle = controls
                self.assertEqual((arrow.get("tabindex"), arrow.get("aria-hidden")), ("-1", "true"))
                self.assertNotIn("aria-expanded", arrow.attrib)
                self.assertEqual((toggle.get("type"), toggle.get("aria-expanded")), ("button", "false"))
                self.assertIsNone(toggle.get("tabindex"))
            else:
                self.assertFalse(controls)
        for row in self.index.xpath("//tr[td[@class='cell-wrapper']]"):
            self.assertIn("hidden", row.attrib)

    def check_in_chromium(self, page, suffix, checks, *, start_page=None):
        chrome = os.environ.get("CHROME_BIN") or shutil.which("google-chrome") or shutil.which("chromium")
        if not chrome:
            self.skipTest("Chromium is required for the browser check")
        probe = """<script>
        window.addEventListener("load", async () => {
            function check(condition, message) { if (!condition) throw new Error(message); }
            try {
                %s
                document.body.dataset.testResult = "passed";
            } catch (error) {
                document.body.dataset.testResult = error.message;
            }
        });
        </script>""" % checks
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            site = root / "site"
            shutil.copytree(self.site, site)
            destination = site / page
            destination.write_text(destination.read_text().replace("</body>", probe + "</body>"))
            url = (site / (start_page or page)).as_uri() + suffix
            result = subprocess.run(
                [chrome, "--headless", "--disable-gpu", "--disable-background-networking", "--dump-dom",
                 "--virtual-time-budget=3000", "--user-data-dir=" + str(root / "profile"), url],
                capture_output=True, text=True, timeout=30, check=True,
            )
        self.assertEqual(html.fromstring(result.stdout).xpath("string(//body/@data-test-result)"), "passed")

    def test_chromium_opens_help_bookmarks_on_load_and_hash_change(self):
        self.check_in_chromium("example-analysis/index.html", "#tool-help", """
            const heading = document.getElementById("tool-help");
            const panel = heading.closest("details");
            function checkHelp() {
                const box = heading.getBoundingClientRect();
                check(panel.open && heading.textContent === "Galaxy tool help" &&
                      box.height > 0 && box.top >= -1 && box.bottom <= innerHeight, "Help heading is not visible");
            }
            checkHelp();
            history.replaceState(null, "", "#galaxy-tools");
            panel.open = false;
            const changed = new Promise(resolve => window.addEventListener("hashchange", resolve, {once: true}));
            location.hash = "tool-help";
            await changed;
            checkHelp();
            panel.open = false;
            const sectionChanged = new Promise(resolve => window.addEventListener("hashchange", resolve, {once: true}));
            location.hash = "using-the-example";
            await sectionChanged;
            const section = panel.querySelector("[id$='-help-using-the-example']");
            check(panel.open && section && section.getBoundingClientRect().height > 0, "Help section is hidden");
        """)

    def test_chromium_follows_legacy_suite_wrapper_bookmark(self):
        self.check_in_chromium("spectrum-workshop/index.html", "?sort=name#help-filter-settings", """
            check(location.search === "?sort=name", "Query was lost");
            check(location.hash === "#fixture_mass_filter-help-filter-settings", "Wrong help bookmark");
            const heading = document.getElementById(location.hash.slice(1));
            check(heading.closest("details").open && heading.textContent.trim() === "Filter settings",
                  "Redirect did not open the expected wrapper help");
        """, start_page="spectrum-workshop/wrappers/mass_filter.html")

    def test_chromium_narrows_legacy_tool_filter(self):
        self.check_in_chromium("index.html", "?type=tool", """
            const single = document.querySelector(".chip-filter--single-tool");
            const suite = document.querySelector(".chip-filter--suite");
            check(single.getAttribute("aria-pressed") === "true" && suite.getAttribute("aria-pressed") === "true",
                  "Legacy Tools bookmark did not select single tools and suites");
            single.click();
            await Promise.resolve();
            const links = document.querySelectorAll("tr.tool-row:not([hidden]) .cell-tool > a");
            check(links.length === 1 && links[0].getAttribute("href") === "spectrum-workshop/index.html" &&
                  location.search === "?type=suite", "Narrowing the legacy bookmark should show the suite");
        """)

    def test_chromium_filters_searches_and_expands_suites(self):
        self.check_in_chromium("index.html", "?type=suite&type=data-manager#browse-heading", """
            const button = kind => document.querySelector(".chip-filter--" + kind);
            const toggle = document.querySelector(".wrap-count");
            const wrapperRows = [...document.querySelectorAll(".wrapper-row")];
            const all = ["example-analysis", "example-data-manager", "example-project", "spectrum-workshop"];
            function entries(...expected) {
                const links = document.querySelectorAll("tr.tool-row:not([hidden]) .cell-tool > a");
                const visible = [...links].map(a => a.getAttribute("href").split("/")[0]);
                check(visible.join() === expected.join(), "Visible entries: " + visible);
                check(Number(document.getElementById("tool-count").textContent) === expected.length, "Wrong count");
            }
            function expanded(open) {
                check(wrapperRows.length === 2 && wrapperRows.every(row => row.hidden !== open) &&
                      toggle.getAttribute("aria-expanded") === String(open), "Incorrect suite expansion");
            }
            async function click(element) { element.click(); await Promise.resolve(); }
            async function search(query) {
                const input = document.getElementById("tool-search");
                input.value = query;
                input.dispatchEvent(new Event("input", {bubbles: true}));
                await Promise.resolve();
            }
            entries("example-data-manager", "spectrum-workshop");
            check(["suite", "data-manager"].every(k => button(k).getAttribute("aria-pressed") === "true"),
                  "Bookmarked type filters are not selected");
            await click(button("single-tool"));
            entries("example-analysis", "example-data-manager", "spectrum-workshop");
            check(new URL(location.href).searchParams.getAll("type").sort().join() === "data-manager,single-tool,suite",
                  "Combined types missing from URL");
            await click(button("single-tool"));
            expanded(false);
            await click(toggle);
            expanded(true);
            await click(button("suite"));
            entries("example-data-manager");
            expanded(false);
            await click(button("data-manager"));
            entries(...all);
            check(!new URL(location.href).searchParams.has("type") && location.hash === "#browse-heading",
                  "Clearing filters did not preserve the bookmark");
            expanded(true);
            await click(document.querySelector(".row-toggle"));
            expanded(false);
            await search("annotation-helper");
            entries("spectrum-workshop");
            expanded(true);
            await search("no-matching-fixture");
            entries();
            check(!document.getElementById("empty-msg").hidden, "Missing empty state");
            await search("");
            entries(...all);
            expanded(false);
        """)

    def test_readme_and_help_are_outside_alpine_processing(self):
        for path, page in self.pages.items():
            with self.subTest(page=path.relative_to(self.site)):
                for node in page.xpath("//*[@id='README'] | //section[contains(@class, 'wrapper-help')]"):
                    self.assertIn("x-ignore", node.attrib)
                self.assertFalse(page.xpath("//*[@x-html]"))
                self.assertNotIn("compromised", path.read_text(encoding="utf8"))
        suite = self.pages[self.site / "spectrum-workshop/index.html"]
        self.assertIn("Documentation must remain inert.", suite.xpath("string(//*[@id='README'])"))
        self.assertIn("Help must remain inert.", suite.xpath("string(//section[@id='fixture_mass_filter-help'])"))

    def test_documentation_strips_alpine_shorthands_and_event_handlers(self):
        text = (
            '<span x-data="attack" x-init="attack" x-text="attack" '
            '@click="attack" :class="attack" onclick="attack">Inert text</span>'
        )
        rendered = str(render_document(text, "markdown", Path("README.md")))
        self.assertIn("Inert text", rendered)
        for attribute in ("x-data", "x-init", "x-text", "@click", ":class", "onclick"):
            self.assertNotIn(attribute, rendered)


if __name__ == "__main__":
    unittest.main()
