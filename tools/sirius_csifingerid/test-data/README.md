# Sources

| File | Source | What the test checks |
| --- | --- | --- |
| `Laudanosine.mgf` | [SIRIUS 6.5.4 CLI self-test spectrum][laudanosine] | Laudanosine, positive Orbitrap. [C₂₁H₂₇NO₄][self-test] must rank first as `[M+H]+`. |
| `Bicuculline.ms` | [SIRIUS 6.5.4 quick-start data][demo] | Bicuculline. With the embedded formula ignored, C₂₀H₁₇NO₆ must rank first of two candidates. |
| `Kaempferol.ms` | [SIRIUS 6.5.4 SDK test data][kaempferol] | Kaempferol (C₁₅H₁₀O₆). Matching the spectrum to itself must give similarity 1.0. |
| `Challenge-001.ms` | [CASMI 2016, negative mode][casmi] | 5-Aminonaphthalene-2-sulfonic acid, negative Q-TOF. C₁₀H₉NO₃S must rank first as `[M-H]-`. |
| `Challenge-184.ms` | [CASMI 2016, positive mode][casmi] | Medroxyprogesterone (C₂₂H₃₂O₃). One analog hit and a header-only identity table. |
| `SM874903.msp` | [MoNA record SM874903][mona] | Medroxyprogesterone acetate (C₂₄H₃₄O₄). The analog match requires similarity ≥0.8 and ≥6 shared peaks. |
| `multi.mgf` | Measured peaks from `Laudanosine.mgf` and `Challenge-001.ms` | Mixed polarity. The top two ranks retain each feature ID (`laudanosine` and `casmi_001`). |
| [`mspurity-mona.msp`](mspurity-mona.msp) | MoNA-format export of `averageFragSpectra_compact.RData` using [msPurity 1.36.0 `createMSP`][mspurity] | MSP input without `PEAKID`. The two group IDs (11 and 29) appear in `mappingFeatureId`. |

The [CASMI spectra][credits] are by Martin Krauss, Emma L. Schymanski, Cindy Weidauer and Hubert Schupke (UFZ and Eawag). CASMI and the UFZ/Eawag MoNA record use CC BY. The [SIRIUS CLI licence][cli-licence] is AGPL-3.0-or-later with additional permissions. The [SDK licence][sdk-licence] is LGPL 3.0.

## Running the tests

The [runner tests](../tests/) and [missing-credentials test](../tests.xml) run without a SIRIUS login. Run these commands from the tool directory.

```sh
python -m unittest discover -s tests
planemo test sirius_csifingerid.xml
```

For the [authenticated tests](authenticated_tests.xml) and [saved-project workflow](resume-project.gxwf.yml), use a temporary copy of the tool directory. Point `GALAXY_CONFIG_OVERRIDE_ENVIRONMENT_SETUP_FILE` to a private Bash file that exports `SIRIUS_EMAIL` and `SIRIUS_PASSWORD`.

```sh
cp test-data/authenticated_tests.xml tests.xml
planemo test --extra_tools sirius_csifingerid.xml test-data/resume-project.gxwf.yml sirius_csifingerid.xml
```

The [SIRIUS integration workflow](../../../.github/workflows/sirius-integration.yaml) validates PRs to `main` that change the tool or this workflow. Tool changes on `main` run authenticated tests. For manual runs from `main`, leave both fields blank for that branch. For an open PR targeting `main`, enter its number and the full 40-character head commit ID you reviewed.

[laudanosine]: https://github.com/sirius-ms/sirius/blob/v6.5.4/sirius_cli/src/main/resources/de.unijena.bioinf.ms.frontend.subtools.selftest/Laudanosine.mgf
[self-test]: https://github.com/sirius-ms/sirius/blob/v6.5.4/sirius_cli/src/main/java/de/unijena/bioinf/ms/frontend/subtools/selftest/SelfTestWorkflow.java
[demo]: https://github.com/sirius-ms/sirius/blob/v6.5.4/data/demo-data.zip
[kaempferol]: https://github.com/sirius-ms/sirius/blob/v6.5.4/sirius-sdk/sirius-sdk.openapi/src/test/resources/data/Kaempferol.ms
[casmi]: https://bio.informatik.uni-jena.de/wp-content/uploads/2018/09/casmi2016.zip
[mona]: https://mona.fiehnlab.ucdavis.edu/spectra/display/SM874903
[mspurity]: https://github.com/bioc/msPurity/blob/98f4ee55ed4e29a169af207272d2032ed04b036b/man/createMSP-purityA-method.Rd
[credits]: https://bio.informatik.uni-jena.de/data/
[cli-licence]: https://github.com/sirius-ms/sirius/blob/v6.5.4/COPYING.txt
[sdk-licence]: https://github.com/sirius-ms/sirius/blob/v6.5.4/sirius-sdk/build.gradle
