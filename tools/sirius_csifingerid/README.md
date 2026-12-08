# SIRIUS CSI:FingerID

## Overview

SIRIUS ranks candidate molecular formulas from isotope patterns and fragmentation trees.
ZODIAC can re-rank formulas across related features. For structure annotation, CSI:FingerID
predicts molecular fingerprints and ranks candidates from a structure database. CANOPUS
predicts compound classes, COSMIC assesses confidence in the top database hit, and
MSNovelist can generate candidate structures de novo. [SIRIUS methods](https://v6.docs.sirius-ms.io/methods-background/#workflows)

SIRIUS returns TSV summaries for the analyses you select. Save the `.sirius` project to continue annotation in Galaxy or open it in SIRIUS Desktop.

This Galaxy wrapper for SIRIUS 6 succeeds the [SIRIUS 4 Galaxy wrappers](https://github.com/computational-metabolomics/sirius-csifingerid-galaxy).

Main dependency: sirius-csifingerid

Conda channel: bioconda

Upstream source: [SIRIUS](https://github.com/sirius-ms/sirius)

## Installation and configuration

Saved projects work with the standard `binary` datatype. Registering `sirius` is optional.
To offer it in the upload menu and keep the `.sirius` extension on downloads,
add this entry to `<registration>` in `datatypes_conf.xml` and reload Galaxy.

```xml
<datatype extension="sirius" type="galaxy.datatypes.binary:Binary" subclass="true"
          mimetype="application/octet-stream" display_in_upload="true"/>
```

- The tool needs Galaxy 25.1 or later with the credentials vault configured.
- This wrapper requires a licensed SIRIUS account even for formula-only runs. Before the
  first run, accept the web-service terms in SIRIUS Desktop or with `sirius login --user <email> -p`.
  Eligible academic users can request a free licence. [SIRIUS accounts and licences](https://v6.docs.sirius-ms.io/account-and-license/)

## Testing

See the [test cases and spectrum sources](test-data/README.md) for credential handling,
annotation in both ion modes, and spectral library matching.

## Citations

- Dührkop, K., Fleischauer, M., Ludwig, M., et al. (2019).
  [SIRIUS 4: a rapid tool for turning tandem mass spectra into metabolite structure information](https://doi.org/10.1038/s41592-019-0344-8).
  Nature Methods, 16(4), 299–302.
- Dührkop, K., Shen, H., Meusel, M., et al. (2015).
  [Searching molecular structure databases with tandem mass spectrometry using CSI:FingerID](https://doi.org/10.1073/pnas.1509788112).
  Proceedings of the National Academy of Sciences, 112(41), 12580–12585.
- Dührkop, K., Nothias, L.-F., Fleischauer, M., et al. (2021).
  [Systematic classification of unknown metabolites using high-resolution fragmentation mass spectra](https://doi.org/10.1038/s41587-020-0740-8).
  Nature Biotechnology, 39(4), 462–471.

## Contributors

**SIRIUS 6 Galaxy wrapper**

- **Ralf J. M. Weber** — University of Birmingham, UK · [ORCID](https://orcid.org/0000-0002-8796-4771)
- **Neil Butcher** — University of Birmingham, UK · [ORCID](https://orcid.org/0009-0009-7140-4129)

**SIRIUS 4 Galaxy wrapper**

- **Jordi Capellades** — Universitat Rovira i Virgili, Tarragona, Spain
- **Tom Lawson** — University of Birmingham, UK
- **Simon Bray** — University of Freiburg, Germany
- **Ralf J. M. Weber** — University of Birmingham, UK
- **Julien Saint-Vanne** — ABiMS, Roscoff, France · [Wrapper contribution](https://github.com/computational-metabolomics/sirius-csifingerid-galaxy/commit/3c2458ab43112dfde55e38839c55cd3f20658bc3) · [Affiliation](https://github.com/computational-metabolomics/metfrag-galaxy#developers--contributors)

## Changelog

**6.5.4+galaxy0:**

- First version of this Galaxy wrapper for SIRIUS 6.

**SIRIUS 4:**

- [SIRIUS 4 wrapper changelog](https://github.com/computational-metabolomics/sirius-csifingerid-galaxy#changes)

## Sources and licence

- [SIRIUS documentation](https://v6.docs.sirius-ms.io/)
- [SIRIUS source and releases](https://github.com/sirius-ms/sirius)
- [SIRIUS web-service terms of service](https://bio.informatik.uni-jena.de/terms-of-service-fsu-csi-2021-07-05)

The wrapper is licensed under MIT. SIRIUS 6.5.4 is distributed under AGPL-3.0-or-later
with additional permissions. The CSI:FingerID and CANOPUS web services are covered by
the SIRIUS terms of service. [SIRIUS licence notice](https://github.com/sirius-ms/sirius/blob/v6.5.4/COPYING.txt)
