#!/usr/bin/env python
"""Galaxy runner for SIRIUS 6 / CSI:FingerID / CANOPUS.

Authenticate through environment variables, run the analysis in a private
SIRIUS session and export native summary tables with write-summaries.
"""

import argparse
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PEAK_LIST_EXTENSIONS = {"ms", "mgf", "msp", "mat", "cef"}
LCMS_EXTENSIONS = {"mzml", "mzxml"}

# Must match the inject_as_env names in the <credentials> block in macros.xml.
# These names are passed to SIRIUS, not their values.
ENV_EMAIL = "SIRIUS_EMAIL"
ENV_PASSWORD = "SIRIUS_PASSWORD"

# Printed by SIRIUS when the account has never accepted the web-service Terms
# of Service. It then waits for a Y/N answer on stdin; a Galaxy job has none, so
# the JVM throws NoSuchElementException and the step fails.
TERMS_MARKER = "have not been Accepted"

TERMS_MESSAGE = (
    "SIRIUS step '%s' failed: your SIRIUS account has not accepted the SIRIUS "
    "web-service Terms of Service and Privacy Policy.\n"
    "Your email and password WERE accepted. SIRIUS asks for this agreement "
    "interactively, once per account, and a Galaxy job cannot answer that "
    "prompt, so it has to be done outside Galaxy:\n"
    "  * run `sirius login --user <email> -p` in a terminal and answer Y, or\n"
    "  * log in once in the SIRIUS desktop GUI and accept the terms there.\n"
    "Then rerun this job.\n"
    "Terms: https://bio.informatik.uni-jena.de/terms-of-service-fsu-csi-2021-07-05\n"
    "Privacy: https://bio.informatik.uni-jena.de/privacy-policy-fsu-csi-2021-07-05"
)


def run(cmd, env, step):
    """Run a SIRIUS step, failing loudly but without echoing secrets."""
    logging.info("Running: %s", " ".join(cmd))
    # stdin is closed so an interactive SIRIUS prompt fails at once rather than
    # hanging the job.
    result = subprocess.run(cmd, env=env, check=False,
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True)
    output = result.stdout or ""
    # Native diagnostics can contain account details or service tokens. Report
    # the step and known error conditions without publishing its raw output.
    if TERMS_MARKER in output:
        raise SystemExit(TERMS_MESSAGE % step)
    if result.returncode != 0:
        raise SystemExit(
            "SIRIUS step '%s' failed with exit code %d."
            % (step, result.returncode)
        )
    if "Please Login" in output or "Login ERROR" in output:
        raise SystemExit(
            "SIRIUS step '%s' refused to run: not logged in.\n"
            "This Galaxy tool requires a SIRIUS account even for formula-only runs. "
            "Select your SIRIUS account under Provide credentials on the tool form." % step
        )
    return output


def prepare_library(source, extension, workdir, env):
    """Register one private, writable spectral library in the job-local SIRIUS home."""
    database = workdir / "spectral-library.siriusdb"
    if extension == "binary":
        # Opening a native database can write to it, even during a search.
        shutil.copyfile(source, database)
        run(["sirius", "custom-db", "add", "--location", str(database)], env, "open spectral library")
    else:
        suffixes = {"sirius.ms": "ms", "mgf": "mgf", "msp": "msp"}
        if extension not in suffixes:
            raise SystemExit("Choose a SIRIUS .ms, MGF or MSP reference file, or upload a .siriusdb as binary.")
        spectra = workdir / ("reference." + suffixes[extension])
        spectra.symlink_to(Path(source).resolve())
        run(["sirius", "custom-db", "create", "--location", str(database), "--name", "reference"],
            env, "create spectral library")
        run(["sirius", "custom-db", "import", "--db", "reference", str(spectra)], env, "import reference spectra")

    # SIRIUS can exit successfully after a failed import. Its summary also
    # provides the internal identifier of an uploaded database, independent of its filename.
    info = run(["sirius", "custom-db", "show"], env, "check spectral library")
    for record in info.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in record.splitlines() if ": " in line)
        if fields.get("Location") == str(database) and int(fields.get("Number of Reference spectra", 0)) > 0:
            return fields["Name"]
    raise SystemExit("SIRIUS could not open a library containing reference spectra. "
                     "Supply a compatible spectral .siriusdb or MS/MS records annotated with structures.")


def sirius_login(auth_home):
    """Authenticate in a job-local home; only variable NAMES reach argv."""
    if not os.environ.get(ENV_EMAIL) or not os.environ.get(ENV_PASSWORD):
        raise SystemExit(
            "Galaxy did not inject SIRIUS credentials. Create a SIRIUS account "
            "credential group ON THE TOOL FORM (the preferences page only "
            "manages groups that already exist), then select it as the "
            "current group. Requires a Galaxy 25.1+ server with the vault "
            "configured."
        )

    env = os.environ.copy()
    # SIRIUS stores a long-lived refresh token under the user's home directory.
    # Pointing both HOME and the JVM's user.home at the job working directory
    # keeps that token job-local, so one user's session cannot leak into the
    # next job scheduled on the same node.
    env["HOME"] = str(auth_home)
    env["_JAVA_OPTIONS"] = "-Duser.home=%s" % auth_home

    logging.info("Authenticating via %s/%s (job-local home: %s)",
                 ENV_EMAIL, ENV_PASSWORD, auth_home)
    # Output is CAPTURED, NOT ECHOED: a successful `sirius login` response can
    # contain a refresh token, and this runs in a Galaxy job whose log the user
    # can read. Only our own verdict is printed.
    result = subprocess.run(
        ["sirius", "login", "--user-env", ENV_EMAIL, "--password-env", ENV_PASSWORD],
        check=False,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    output = result.stdout or ""

    # `sirius login` EXITS 0 WHEN AUTHENTICATION IS REJECTED, so the return
    # code cannot be trusted. DETECT SUCCESS POSITIVELY: "Login successful!".
    # Do not pattern-match for failure: "No valid refresh token Available"
    # also appears in a normal pre-login startup warning, and matching it
    # rejected valid credentials while blaming the user's password.
    login_ok = "Login successful!" in output

    if result.returncode != 0 or not login_ok:
        if TERMS_MARKER in output:
            raise SystemExit(TERMS_MESSAGE % "login")
        raise SystemExit(
            "SIRIUS rejected the credentials supplied by Galaxy.\n"
            "The credential group WAS found and passed to SIRIUS -- this is not "
            "a missing-configuration problem. SIRIUS refused it, which means one "
            "of:\n"
            "  * the account email or password is wrong;\n"
            "  * the account has no active SIRIUS subscription/licence;\n"
            "  * the SIRIUS web service is unreachable from this host.\n"
            "Check them by running `sirius login --user <email> -p` and then "
            "`sirius login --show` outside Galaxy.\n"
            "(SIRIUS exits 0 on a rejected login, which is why this is checked "
            "explicitly rather than trusted.)"
        )
    del env[ENV_EMAIL], env[ENV_PASSWORD]
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--input-ext", required=True,
                        help="Galaxy datatype extension of the input")
    parser.add_argument("--summary-dir", required=True)
    parser.add_argument("--profile",
                        choices=["orbitrap", "qtof", "fticr", "default"],
                        default="orbitrap")
    parser.add_argument("--ppm-max", type=float, default=10.0)
    parser.add_argument("--spectral-library")
    parser.add_argument("--library-ext", choices=["binary", "sirius.ms", "mgf", "msp"])
    parser.add_argument("--analogue-search", action="store_true")
    parser.add_argument("--ppm-max-precursor", type=float, default=20)
    parser.add_argument("--min-peaks", type=int, default=3)
    parser.add_argument("--min-similarity", type=float, default=0.5)
    parser.add_argument("--max-hits", type=int, default=50)
    parser.add_argument("--min-peaks-analogue", type=int, default=6)
    parser.add_argument("--min-similarity-analogue", type=float, default=0.33)
    parser.add_argument("--max-hits-analogue", type=int, default=50)

    # --- formula computation -------------------------------------------------
    parser.add_argument("--ignore-formula", action="store_true")
    formula_source = parser.add_mutually_exclusive_group()
    formula_source.add_argument("--formulas")
    formula_source.add_argument("--formula-database")
    parser.add_argument("--candidates", type=int, default=10)
    parser.add_argument("--ppm-max-ms2", type=float, default=None)
    parser.add_argument("--elements-enforced", default="")
    parser.add_argument("--elements-considered", default="")
    parser.add_argument("--elements-extended-organic", default="false")
    parser.add_argument("--candidates-per-ionization", type=int, default=1)
    parser.add_argument("--bottom-up-search", default="CUSTOM",
                        choices=["CUSTOM", "BOTTOM_UP_ONLY", "DISABLED"])
    parser.add_argument("--no-isotope-filter", default="false")
    parser.add_argument("--no-isotope-score", default="false")
    parser.add_argument("--no-recalibration", default="false")
    parser.add_argument("--elgordo", default="true")
    parser.add_argument("--tree-timeout", type=int, default=0)
    parser.add_argument("--compound-timeout", type=int, default=300)

    # --- adducts -------------------------------------------------------------
    parser.add_argument("--adducts-considered", default="")
    parser.add_argument("--adducts-enforced", default="")
    parser.add_argument("--adducts-fallback", default="")
    parser.add_argument("--custom-adducts-file", default="")
    parser.add_argument("--custom-adducts-target", default="fallback",
                        choices=["fallback", "considered", "enforced"])

    # --- ZODIAC --------------------------------------------------------------
    parser.add_argument("--run-zodiac", default="true")
    parser.add_argument("--zodiac-iterations", type=int, default=20000)
    parser.add_argument("--zodiac-burn-in", type=int, default=2000)
    parser.add_argument("--zodiac-candidates-300", type=int, default=10)
    parser.add_argument("--zodiac-candidates-800", type=int, default=50)
    parser.add_argument("--zodiac-ignore-quality", default="false")

    # --- structures / classes ------------------------------------------------
    parser.add_argument("--run-structures", default="true",
                        help="Run the web-service-backed CSI:FingerID/CANOPUS steps")
    parser.add_argument("--recompute", action="store_true")
    parser.add_argument("--database", default="bio")
    parser.add_argument("--expansive-search", default="OFF",
                        choices=["OFF", "EXACT", "APPROXIMATE"])
    parser.add_argument("--run-denovo", default="false",
                        help="Also generate structures de novo (MSNovelist)")

    # --- summaries -----------------------------------------------------------
    parser.add_argument("--feature-quality-summary", action="store_true")
    parser.add_argument("--top-k-summary", type=int, default=0,
                        help="0 leaves SIRIUS's default (top hits only)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s",
                        handlers=[logging.StreamHandler(sys.stderr)])

    workdir = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="sirius-home-", dir=workdir) as auth_home:
        env = sirius_login(Path(auth_home))
        return analyze(args, workdir, env)


def prepare_msp_query(source, destination):
    """Carry msPurity group IDs into SIRIUS's native PEAKID field."""
    group_id = b""
    has_peak_id = False
    with open(source, "rb") as spectra, destination.open("wb") as query:
        for line in spectra:
            key, _, value = line.partition(b":")
            key = key.strip().lower()
            if key == b"pk$num_peak":
                raise SystemExit("Unsupported peak-list format. Export the spectra as MSP with a 'Num Peaks:' field, "
                                 "or supply an MGF file.")
            if key == b"name":
                group_id = b""
                has_peak_id = False
            elif key == b"xcms groupid (grpid)":
                group_id = value.strip()
            elif key == b"peakid" and value.strip():
                has_peak_id = True
            elif key in {b"comment", b"comments"} and re.search(rb"\bPEAKID\s*=", value, re.I):
                has_peak_id = True
            elif key == b"num peaks":
                if group_id and not has_peak_id:
                    query.write(b"PEAKID: " + group_id + b"\n")
                group_id = b""
                has_peak_id = False
            query.write(line)


def add_library_search(cmd, args, workdir, env, summary_types):
    if args.spectral_library:
        summary_types.add("spectral_matches")
        library = prepare_library(args.spectral_library, args.library_ext, workdir, env)
        cmd += ["spectra-search", "--db=" + library, "--ppm-max-precursor", f"{args.ppm_max_precursor} ppm",
                "--min-peaks", str(args.min_peaks), "--min-similarity", str(args.min_similarity),
                "--max-hits", str(args.max_hits)]
        if args.analogue_search:
            summary_types.add("spectral_matches_analog")
            cmd += ["--analogue-search", "--min-peaks-analogue", str(args.min_peaks_analogue),
                    "--min-similarity-analogue", str(args.min_similarity_analogue),
                    "--max-hits-analogue", str(args.max_hits_analogue)]


def spectrum_command(args, workdir, env, project, summary_types):
    ext = args.input_ext.lower()
    if ext == "sirius.ms":
        ext = "ms"

    # GALAXY NAMES EVERY DATASET .dat AND SIRIUS INFERS FORMAT FROM THE
    # EXTENSION. Given the .dat path it parses nothing, logs "Computed 0
    # instances", writes no summaries and EXITS 0. Same defect the FIDDLE and
    # 3DMolMS wrappers guard against. A symlink suffices and avoids copying a
    # large mzML; the extension arrives as --input-ext.
    if ext == "msp":
        typed_input = Path(env["HOME"]) / "query.msp"
        prepare_msp_query(args.input, typed_input)
    else:
        typed_input = workdir / ("input." + ext)
        if not typed_input.exists():
            typed_input.symlink_to(Path(args.input).resolve())
    logging.info("Presenting input to SIRIUS as %s (Galaxy path: %s)",
                 typed_input.name, args.input)

    cmd = ["sirius", "--input", str(typed_input), "--project", str(project)]

    if args.ignore_formula and ext in {"mgf", "ms", "msp"}:
        cmd.append("--ignore-formula")

    # AdductSettings.fallback is only settable through the `config` subcommand,
    # which must precede the tool chain; detectable/enforced are available on
    # `formulas` directly. It takes a BRACKETED LIST OF BRACKETED ADDUCTS
    # ([[M+H]+,[M+Na]+]); the outer brackets are added here because the doubled
    # bracket is a notorious silent misconfiguration. Custom lines are validated:
    # SIRIUS ignores malformed adducts without a trace.
    adduct_re = re.compile(r"^\[[0-9]*M[A-Za-z0-9+.\-]*\][0-9]*[+\-]$")
    extra = []
    if args.custom_adducts_file:
        with open(args.custom_adducts_file) as handle:
            for lineno, raw in enumerate(handle, 1):
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if not adduct_re.match(line):
                    raise SystemExit(
                        "Adduct list line %d is not valid SIRIUS adduct "
                        "notation: %r\n"
                        "Expected bracketed notation with a charge, for example "
                        "[M+H]+, [M-H]-, [2M+Na]+ or [M+H-H2O]+.\n"
                        "This fails rather than skipping the line, because "
                        "SIRIUS ignores adducts it cannot parse without "
                        "reporting anything." % (lineno, line)
                    )
                extra.append(line)
        if not extra:
            raise SystemExit(
                "The supplied adduct list contains no adducts (only blank or "
                "commented lines)."
            )
        logging.info("Read %d custom adduct(s) to add to the %s list: %s",
                     len(extra), args.custom_adducts_target, ",".join(extra))

    def merged(selected, target):
        """Combine the selected adducts with any custom ones for this target."""
        vals = [v for v in selected.replace(",", " ").split() if v and v != "None"]
        if args.custom_adducts_target == target:
            vals += [e for e in extra if e not in vals]
        return ",".join(vals)

    args.adducts_considered = merged(args.adducts_considered, "considered")
    args.adducts_enforced = merged(args.adducts_enforced, "enforced")
    args.adducts_fallback = merged(args.adducts_fallback, "fallback")

    if args.adducts_fallback.strip():
        fb = args.adducts_fallback.strip()
        if not fb.startswith("[["):
            fb = "[" + fb + "]"
        cmd += ["config", "--AdductSettings.fallback=" + fb]
        logging.info("Restricting adduct fallback to %s", fb)

    if ext in LCMS_EXTENSIONS:
        # Centroided LC-MS runs need feature alignment before formulas.
        logging.info("LC-MS input detected (%s); running lcms-align first", ext)
        cmd += ["lcms-align"]
    elif ext not in PEAK_LIST_EXTENSIONS:
        raise SystemExit(
            "Unsupported input extension '%s'. Expected a peak list (%s) or a "
            "centroided LC-MS run (%s)."
            % (ext, ", ".join(sorted(PEAK_LIST_EXTENSIONS)),
               ", ".join(sorted(LCMS_EXTENSIONS)))
        )

    def on(v):
        return str(v).lower() == "true"

    add_library_search(cmd, args, workdir, env, summary_types)

    # SIRIUS chains subcommands in a strict order: the dataset-wide ZODIAC
    # re-ranking must follow per-compound formula computation, and the
    # web-service steps follow that. Options bind to the subcommand they
    # follow, so ordering here is load-bearing, not cosmetic.
    cmd += ["formulas",
            "--ppm-max", str(args.ppm_max),
            "--profile", args.profile,
            "--candidates", str(args.candidates)]

    # MS/MS TOLERANCE IS ALWAYS PASSED EXPLICITLY, defaulting to the MS1 value.
    # SIRIUS's help contradicts itself about inheriting MS1; measured, it does
    # NOT: with --ppm-max 5.0, leaving MS2 unset scored 14/20 against the
    # reference and passing --ppm-max-ms2 5.0 scored 20/20.
    ppm_ms2 = args.ppm_max_ms2 if args.ppm_max_ms2 is not None else args.ppm_max
    if args.ppm_max_ms2 is None:
        logging.info("MS/MS tolerance not set; matching the MS1 value (%s ppm)",
                     ppm_ms2)
    cmd += ["--ppm-max-ms2", str(ppm_ms2)]
    if args.elements_enforced.strip():
        cmd += ["--elements-enforced", args.elements_enforced.strip()]
        # The enforced element set constrains DE NOVO generation only: with
        # bottom-up search active candidates come from a database this does not
        # filter, so excluded elements still appear (CHNO returned C21H27N7O14P2 for
        # NAD). Warn, do not refuse: it is legitimate, just not a hard filter.
        if not (args.formulas or args.formula_database) and args.bottom_up_search != "DISABLED":
            logging.warning(
                "Enforced elements (%s) constrain de novo formula generation "
                "only. Bottom-up search is %s, and its database candidates are "
                "NOT filtered by this setting, so results may contain other "
                "elements. Set bottom-up search to DISABLED for a hard "
                "restriction (and expect a much longer run).",
                args.elements_enforced.strip(), args.bottom_up_search,
            )
    if args.elements_considered.strip():
        cmd += ["--elements-considered", args.elements_considered.strip()]
    if on(args.elements_extended_organic):
        cmd += ["--elements-extended-organic"]
    if args.candidates_per_ionization != 1:
        cmd += ["--candidates-per-ionization", str(args.candidates_per_ionization)]
    if args.formulas:
        cmd += ["--formulas", args.formulas.replace(" ", "")]
    if args.formula_database:
        cmd += ["--database", args.formula_database]
    elif args.bottom_up_search != "CUSTOM":
        cmd += ["--bottom-up-search", args.bottom_up_search]
    if on(args.no_isotope_filter):
        cmd += ["--no-isotope-filter"]
    if on(args.no_isotope_score):
        cmd += ["--no-isotope-score"]
    if on(args.no_recalibration):
        cmd += ["--no-recalibration"]
    if not on(args.elgordo):
        # -l/--elgordo takes a value rather than being a bare flag.
        cmd += ["--elgordo", "false"]
    if args.tree_timeout:
        cmd += ["--tree-timeout", str(args.tree_timeout)]
    if args.compound_timeout != 300:
        cmd += ["--compound-timeout", str(args.compound_timeout)]
    if args.adducts_considered.strip():
        cmd += ["--adducts-considered", args.adducts_considered.strip()]
    if args.adducts_enforced.strip():
        cmd += ["--adducts-enforced", args.adducts_enforced.strip()]

    if on(args.run_zodiac):
        cmd += ["zodiac",
                "--iterations", str(args.zodiac_iterations),
                "--burn-in", str(args.zodiac_burn_in),
                "--considered-candidates-at-300", str(args.zodiac_candidates_300),
                "--considered-candidates-at-800", str(args.zodiac_candidates_800)]
        if on(args.zodiac_ignore_quality):
            cmd += ["--ignore-spectra-quality"]

    return cmd


def validate_formula_summary(table, *, saved_project):
    """New searches may return no hits. Reopened projects must contain saved formulas."""
    if table.is_file():
        with table.open() as stream:
            if stream.readline().strip() and (not saved_project or any(row.strip() for row in stream)):
                return
    if saved_project:
        raise SystemExit(
            "No formula annotations could be read from the project. "
            "Choose a compatible .sirius project with saved formula results. "
            "Use Reference spectral library for a .siriusdb file."
        )
    raise SystemExit("SIRIUS did not export formula_identifications.tsv with a header.")


def analyze(args, workdir, env):
    project = workdir / "sirius_project.sirius"
    summary_dir = Path(args.summary_dir)
    summary_dir.mkdir(parents=True, exist_ok=True)
    summary_types = {"formula_identifications"}
    saved_project = args.input_ext.lower() in {"sirius", "binary"}
    if saved_project:
        # SIRIUS writes to the project it opens. Keep the input history dataset intact.
        shutil.copyfile(args.input, project)
        cmd = ["sirius", "--project", str(project)]
        add_library_search(cmd, args, workdir, env, summary_types)
    else:
        cmd = spectrum_command(args, workdir, env, project, summary_types)

    structures = args.run_structures == "true"
    repeat_search = saved_project and structures and args.recompute
    if structures:
        summary_types.update(("structure_identifications", "canopus_formula_summary", "canopus_structure_summary"))
        cmd += ["fingerprints", "classes"]
        search = ["structures", "--database", args.database, "--exp", args.expansive_search]
        if not repeat_search:
            cmd += search
        if args.run_denovo == "true":
            summary_types.add("denovo_structure_identifications")
            cmd += ["denovo-structures"]

    if structures or args.spectral_library or not saved_project:
        run(cmd, env, "continue SIRIUS project" if saved_project else "analysis")

    if repeat_search:
        # Scope --recompute to structures, after filling any missing predictions.
        run(["sirius", "--project", str(project), "--recompute", *search], env, "repeat structure search")

    # Do not trust a clean exit: verify the project space actually exists before
    # attempting to export from it.
    if not project.exists():
        raise SystemExit(
            "SIRIUS reported success but produced no project space at %s. "
            "Check the job log for a login or licence problem." % project
        )

    summary_cmd = ["sirius", "--project", str(project), "write-summaries"]
    if args.feature_quality_summary:
        summary_cmd.append("--feature-quality-summary")
        summary_types.add("feature_quality")
    if args.top_k_summary and args.top_k_summary > 1:
        summary_cmd += ["--top-k-summary", str(args.top_k_summary)]
        if structures:
            # SIRIUS 6.5.4 omits "_top" from the ranked CANOPUS filename.
            summary_types.add(f"canopus_formula_summary-{args.top_k_summary}")
    # SIRIUS also writes header-only tables for skipped steps. Select by step
    # so that a search which ran and found no hits still has a result table.
    with tempfile.TemporaryDirectory(dir=summary_dir) as native_dir:
        run(summary_cmd + ["--format", "tsv", "--output", native_dir], env, "write-summaries")
        export_dir = Path(native_dir)
        validate_formula_summary(export_dir / "formula_identifications.tsv", saved_project=saved_project)
        for table in export_dir.glob("*.tsv"):
            if table.stem.partition("_top-")[0] in summary_types:
                table.replace(summary_dir / table.name)

    produced = sorted(p.name for p in summary_dir.glob("*.tsv"))
    logging.info("Exported summaries: %s", ", ".join(produced) or "(none)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
