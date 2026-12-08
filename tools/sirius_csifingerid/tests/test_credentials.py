import io
import logging
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sirius_runner as runner  # noqa: E402


class CredentialHandlingTests(unittest.TestCase):
    def test_job_credentials_and_logs(self):
        email = "unit-account@example.invalid"
        password = "unit-only-password"
        token = "unit-only-refresh-token"
        diagnostic = f"{email} {password} {token}"
        for failure in (None, "login", "analysis", "write-summaries"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                summary = work / "summaries"
                stages = []
                homes = set()

                def native_command(command, *, env, **kwargs):
                    home = Path(env["HOME"])
                    homes.add(home)
                    self.assertEqual(home.parent, work)
                    self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
                    self.assertEqual(env["_JAVA_OPTIONS"], f"-Duser.home={home}")
                    for value in (email, password, token):
                        self.assertNotIn(value, " ".join(command))
                    if command[1] == "login":
                        stage = "login"
                        self.assertEqual(env[runner.ENV_EMAIL], email)
                        self.assertEqual(env[runner.ENV_PASSWORD], password)
                        (home / "session").write_text(token)
                    else:
                        self.assertNotIn(runner.ENV_EMAIL, env)
                        self.assertNotIn(runner.ENV_PASSWORD, env)
                        self.assertEqual((home / "session").read_text(), token)
                        stage = "write-summaries" if "write-summaries" in command else "analysis"
                        if stage == "analysis":
                            (work / "sirius_project.sirius").touch()
                        elif stage != failure:
                            export_dir = Path(command[command.index("--output") + 1])
                            (export_dir / "formula_identifications.tsv").write_text("header\nrow\n")
                    stages.append(stage)
                    output = diagnostic
                    if stage == "login" and stage != failure:
                        output += "\nLogin successful!"
                    # SIRIUS can return zero for a rejected login.
                    return subprocess.CompletedProcess(command, int(stage == failure and stage != "login"), output)

                argv = ["runner", "--input", str(work / "query.mgf"), "--input-ext", "mgf",
                        "--summary-dir", str(summary)]
                log = io.StringIO()
                env = {runner.ENV_EMAIL: email, runner.ENV_PASSWORD: password}
                with patch.dict(os.environ, env), patch.object(sys, "argv", argv), \
                     patch.object(Path, "cwd", return_value=work), \
                     patch.object(subprocess, "run", side_effect=native_command), \
                     patch.object(logging.getLogger(), "handlers", []), redirect_stderr(log), redirect_stdout(log):
                    if failure is None:
                        self.assertEqual(runner.main(), 0)
                    else:
                        with self.assertRaises(SystemExit) as error:
                            runner.main()
                        log.write(str(error.exception))
                self.assertEqual(len(homes), 1)
                self.assertFalse(next(iter(homes)).exists())
                self.assertEqual(stages[-1], failure or "write-summaries")
                for value in (email, password, token):
                    self.assertNotIn(value, log.getvalue())
