import json
from pathlib import Path
import subprocess

import pytest

from release_validation import ReleaseError


ROOT = Path(__file__).resolve().parents[2]
RUNTIME_FILES = [
    "package.json",
    "dist/index.js",
    "dist/index.d.ts",
    "util/program-names/program-names.json",
    "measures/2026/measures-data.json",
    "benchmarks/2026.json",
    "mvp/2026/mvp.json",
    "clinical-clusters/2026/clinical-clusters.json",
    "scripts/clinical-clusters/clinical-cluster.types.ts",
]


def test_pack_runtime_data():
    result = subprocess.run(
        ["npm", "pack", "--dry-run", "--json", "--ignore-scripts", "--foreground-scripts=false"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )
    pack = json.loads(result.stdout)
    paths = {entry["path"] for entry in pack[0]["files"]}
    # The shared PR suite runs before npm ci/build. Check the checked-in data here;
    # verify_pack separately requires the compiled artifacts in a release build.
    assert {path for path in RUNTIME_FILES if not path.startswith("dist/")} <= paths
    assert not sorted(path for path in paths if path.startswith((
        "buildspec/", "docs/", ".github/", ".superpowers/", "scripts/tests/", "test/", "claims-related/tests/",
        "QPPA-11854", "spike-extract",
    )))
    assert not {"scripts/check_pr_labels.py", "scripts/release_package.py", "scripts/release_deployment.py"} & paths


def manifest(**changes):
    return [{"name": "qpp-measures-data", "version": "12.1.0", "files": [{"path": path} for path in RUNTIME_FILES],
             **changes}]


@pytest.mark.parametrize("extra_path", [
    "buildspec/buildspec-publish.yml", "scripts/tests/test_release_deployment.py", "scripts/release_package.py",
    "scripts/check_pr_labels.py", "scripts/prepare_release.py", "scripts/publish_beta.py",
    "docs/ticket.md", "graphify-out/graph.json", ".superpowers/report.md", ".github/workflows/publish.yml",
    "spike-extract/page.txt", "util/.pytest_cache/README.md", "scripts/__pycache__/release_package.pyc",
    "util/.env.production", "secrets/token.txt", "util/deploy.pem", "config/credentials.json",
    "test/benchmarks/test-benchmarks.csv", "claims-related/tests/example.py",
])
def test_verify_pack_rejects_internal_files(extra_path):
    from release_package import verify_pack

    pack = manifest()
    pack[0]["files"].append({"path": extra_path})
    with pytest.raises(ReleaseError, match="excluded"):
        verify_pack(pack, "12.1.0")


@pytest.mark.parametrize("pack", [
    [], {}, manifest() * 2, manifest(name="another-package"), manifest(version="v12.1.0"),
    manifest(files=[]), manifest(files=[{}]), manifest(files=[{"path": "../secret"}]),
    manifest(files=[{"path": path} for path in RUNTIME_FILES + ["package.json"]]),
])
def test_verify_pack_rejects_wrong_or_incomplete_manifest(pack):
    from release_package import verify_pack

    with pytest.raises(ReleaseError):
        verify_pack(pack, "12.1.0")


@pytest.mark.parametrize("path", ["C:fixture.txt", "C:/fixture.txt", "data/label:fixture.txt",
                                  "data/.gitignore", "data/line\tbreak.txt", "data/café.txt"])
def test_verify_pack_rejects_noncanonical_paths(path):
    from release_package import verify_pack

    pack = manifest()
    pack[0]["files"].append({"path": path})
    with pytest.raises(ReleaseError, match="invalid package path"):
        verify_pack(pack, "12.1.0")


def test_verify_pack_accepts_literal_spaces_and_punctuation():
    from release_package import verify_pack

    pack = manifest()
    pack[0]["files"].append({"path": "data/Reference (2026).txt"})
    verify_pack(pack, "12.1.0")


@pytest.mark.parametrize("path", RUNTIME_FILES[:8])
def test_verify_pack_requires_each_public_artifact(path):
    from release_package import verify_pack

    files = [{"path": entry} for entry in RUNTIME_FILES if entry != path]
    with pytest.raises(ReleaseError, match="missing"):
        verify_pack(manifest(files=files), "12.1.0")
