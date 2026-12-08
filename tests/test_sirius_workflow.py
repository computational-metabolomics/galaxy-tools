import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/sirius-integration.yaml"
REPO = "computational-metabolomics/galaxy-tools"
TOOL = "tools/sirius_csifingerid"
MAIN_SHA = "b7" * 20
HEAD_SHA = "a8" * 20

# Apply the workflow's actual gh --jq filter to the fixture.
MOCK_GH = """
gh() {
    [[ "$1" == api && "$2" == "repos/$GITHUB_REPOSITORY/pulls/123" && "$3" == --jq ]] || return 1
    jq -r "$4" <<< "$PR_RESPONSE"
}
"""


class SiriusWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
        cls.jobs = cls.workflow["jobs"]

    def run_step(self, script, cwd=None, **env):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "outputs"
            output.touch()
            result = subprocess.run(
                ["bash", "-e", "-o", "pipefail", "-c", script],
                env={"PATH": os.environ["PATH"], "GITHUB_SHA": MAIN_SHA, "GITHUB_REPOSITORY": REPO,
                     "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(Path(directory) / "summary"), **env},
                cwd=cwd, capture_output=True, text=True,
            )
            return result, dict(line.split("=", 1) for line in output.read_text().splitlines())

    def test_authenticated_job_uses_the_selected_commit_and_planemo_managed_conda(self):
        self.assertEqual(set(self.workflow["on"]), {"pull_request", "workflow_dispatch", "workflow_call"})
        self.assertEqual(self.jobs["validate"]["if"], "github.event_name == 'pull_request'")
        trusted = self.jobs["select"]["if"]
        self.assertIn(f"github.repository == '{REPO}'", trusted)
        self.assertIn("github.ref == 'refs/heads/main'", trusted)
        self.assertIn("github.event_name == 'workflow_dispatch'", trusted)
        self.assertIn("github.event_name == 'push'", trusted)
        job = self.jobs["test"]
        self.assertEqual(job["needs"], "select")
        self.assertIn("needs.select.outputs.required == 'true'", job["if"])
        checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
        self.assertEqual(checkout["with"]["ref"], "${{ needs.select.outputs.sha }}")
        self.assertEqual(checkout["with"]["persist-credentials"], "false")
        steps = [step for job in self.jobs.values() for step in job["steps"] if "secrets." in json.dumps(step)]
        self.assertEqual(len(steps), 1)
        self.assertIn("planemo test", steps[0]["run"])
        self.assertIn("--conda_auto_init", steps[0]["run"])
        self.assertIn("--conda_auto_install", steps[0]["run"])
        self.assertNotIn("$CONDA", steps[0]["run"])
        for key in ("SIRIUS_EMAIL", "SIRIUS_PASSWORD"):
            self.assertEqual(steps[0]["env"][key], "${{ secrets." + key + " }}")
            self.assertEqual(json.dumps(self.workflow).count(f"secrets.{key}"), 1)

    def test_dispatch_requires_the_current_head_of_an_open_pr_to_main(self):
        script = self.jobs["select"]["steps"][0]["run"]
        cases = [
            ("", "", "open", REPO, "main", HEAD_SHA, MAIN_SHA),
            ("123", HEAD_SHA, "open", REPO, "main", HEAD_SHA, HEAD_SHA),
            ("123", HEAD_SHA, "open", REPO, "main", MAIN_SHA, None),
            ("123", HEAD_SHA, "closed", REPO, "main", HEAD_SHA, None),
            ("123", HEAD_SHA, "open", "other/repo", "main", HEAD_SHA, None),
            ("123", HEAD_SHA, "open", REPO, "other", HEAD_SHA, None),
            ("", HEAD_SHA, "open", REPO, "main", HEAD_SHA, None),
            ("123", "", "open", REPO, "main", HEAD_SHA, None),
            ("123", "abcdef0", "open", REPO, "main", "abcdef0", None),
        ]
        for number, reviewed, state, repo, base, head, expected in cases:
            with self.subTest(number=number, reviewed=reviewed, state=state, repo=repo, base=base, head=head):
                response = {"state": state, "base": {"repo": {"full_name": repo}, "ref": base}, "head": {"sha": head}}
                result, outputs = self.run_step(
                    MOCK_GH + script, GITHUB_EVENT_NAME="workflow_dispatch", PR_NUMBER=number, REVIEWED_SHA=reviewed,
                    PR_RESPONSE=json.dumps(response), REPOSITORIES="",
                )
                if expected:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(outputs, {"required": "true", "sha": expected})
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("sha", outputs)

    def test_release_selection_uses_whole_repository_paths(self):
        script = self.jobs["select"]["steps"][0]["run"]
        for paths, required in [(TOOL, True), (f"tools/other\n{TOOL}\ndata_managers/reference", True),
                                (f"{TOOL}_other", False), ("", False)]:
            with self.subTest(paths=paths):
                result, outputs = self.run_step(script, GITHUB_EVENT_NAME="push", REPOSITORIES=paths,
                                                PR_NUMBER="", REVIEWED_SHA="")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(outputs, {"required": "true", "sha": MAIN_SHA} if required else {"required": "false"})

    def test_only_a_complete_passing_planemo_report_records_the_commit(self):
        script = next(step["run"] for step in self.jobs["test"]["steps"] if step.get("id") == "results")
        git = 'git() { [[ "$*" == "rev-parse HEAD" ]] && echo "$GITHUB_SHA"; }\n'
        tool = {"id": "sirius_csifingerid-0", "data": {"status": "success"}}
        workflow = {"id": "resume-project.gxwf.yml_0", "data": {"status": "success"}}
        skipped = {**tool, "data": {"status": "skip"}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "test-data").mkdir()
            (root / "test-data/resume-project.gxwf-tests.yml").write_text("- job: {}\n")
            (root / "tests.xml").write_text("<macros><xml><test/></xml></macros>")
            for tests, passed in [([workflow, tool], True), ([workflow], False), ([workflow, skipped], False)]:
                with self.subTest(tests=tests):
                    (root / "sirius-results.json").write_text(json.dumps({"tests": tests}))
                    # The runner invokes Python as "python"; use this test suite's interpreter.
                    result, outputs = self.run_step('python() { "$PYTHON" "$@"; }\n' + git + script, cwd=root,
                                                    RUNNER_TEMP=directory, PYTHON=sys.executable)
                    self.assertEqual(result.returncode == 0, passed, result.stderr)
                    self.assertEqual(outputs, {"tested_sha": MAIN_SHA} if passed else {})

    def test_release_requires_a_successful_test_of_the_merged_commit(self):
        script = self.jobs["release_result"]["steps"][0]["run"]
        cases = [
            ("success", "false", "skipped", "", True),
            ("success", "true", "success", MAIN_SHA, True),
            ("success", "true", "success", HEAD_SHA, False),
            ("success", "true", "success", "", False),
            ("success", "true", "skipped", "", False),
            ("success", "true", "cancelled", "", False),
            ("success", "true", "failure", "", False),
            ("failure", "", "skipped", "", False),
        ]
        for selection, required, tested, sha, allowed in cases:
            with self.subTest(selection=selection, required=required, tested=tested, sha=sha):
                result, _ = self.run_step(script, SELECT_RESULT=selection, REQUIRED=required, TEST_RESULT=tested,
                                          TESTED_SHA=sha)
                self.assertEqual(result.returncode == 0, allowed, result.stderr)
