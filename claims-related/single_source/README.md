# Single Source

## Overview

The single source file contains configuration for running the claims to quality (C2Q)
measures. There are really multiple "single source" files varying in file
format and contents.  Mathematica Policy Research (MPR) provides an Excel
version to SemanticBits.  The sheet containing the various codes used in
C2Q is written to a CSV file and stored in this repository at the following path:
qpp-measures-data/claims-related/data. **Note:** *The Excel file may have some
special characters and/or lines that need to be removed before writing the
CSV.*  A JSON format of the single source is also contained in the same directory - this version structures
the original data in a format to be consumed by C2Q.  The fourth and final
version of the single source file resides in the claims-to-quality-analyzer
repository in claims_to_quality/lib/assets.  This fourth version is also JSON
but contains additional data compared to the JSON in this repo - it is the
"enriched single source file".

## Steps for creating enriched file
* Download Mathematica's Excel Single Source file
* Export to CSV format removing any special characters and/or lines
* Create the json file (use Makefile docker-run-csv-to-json)
* Enrich the json file


## Makefile
### Build Docker Image
```makefile
make docker-rebuild
```

### Create the JSON format from the CSV file
```makefile
make docker-run-csv-to-json
```

### Compare two single source JSON files

From `claims-related`, run:

```sh
.venv/bin/python -m single_source.compare --json-1 data/qpp-single-source-2025.json --json-2 data/qpp-single-source-2026.json --output-path comparison-report.html
```

Open the report in a browser to see separate lists of added and removed measure
IDs (relative to the second file), followed by side-by-side changed JSON lines.
Performance options are sorted before comparison,
as in the measure-by-measure tests; other arrays retain their original order.
The output defaults to `comparison-report.html`. Pass `--overwrite` to replace an
existing report. The Python `compare_two_jsons` function also writes the report
and returns `True` if the normalized inputs match.

## Single Source Enrichment
See `CONTRIBUTING.md` in the root of the repo for instructions on software installation and enriching
the single source file.
