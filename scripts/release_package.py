"""Validate the npm pack manifest before staging this package."""

import re

from release_validation import NPM_PACKAGE, ReleaseError


_REQUIRED = {
    "package.json",
    "dist/index.js",
    "dist/index.d.ts",
    "util/program-names/program-names.json",
    "measures/2026/measures-data.json",
    "benchmarks/2026.json",
    "mvp/2026/mvp.json",
    "clinical-clusters/2026/clinical-clusters.json",
}
_INTERNAL_ROOTS = {
    ".github", ".superpowers", ".npm", ".scannerwork", ".actrc", ".actrc.template",
    "buildspec", "docs", "graphify-out", "lcov.info", "test",
}
_LOCAL_COMPONENTS = {
    ".aws", ".cache", ".npmrc", ".pytest_cache", ".ruff_cache", ".ssh", ".venv", "__pycache__",
    "coverage", "venv", ".nyc_output", "secrets", "credentials.json",
}
_PRIVATE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".pyc", ".pyo", ".pyd", ".spec.ts")
_PACKAGE_PATH = re.compile(r"[ -~]+", re.ASCII)


def _excluded(path: str) -> bool:
    parts = path.lower().split("/")
    root = parts[0]
    return (
        root in _INTERNAL_ROOTS or root.startswith(("spike-extract", "qppa-11854"))
        or parts[:2] in (["scripts", "tests"], ["claims-related", "tests"])
        or (root == "scripts" and len(parts) == 2 and parts[-1].endswith(".py"))
        or bool(_LOCAL_COMPONENTS.intersection(parts))
        or any(part == ".env" or part.startswith(".env.") for part in parts)
        or parts[-1].endswith(_PRIVATE_SUFFIXES)
    )


def check_package_path(path: object) -> str:
    """Return a relative file name that pinned npm extracts without rewriting."""
    if not isinstance(path, str) or not _PACKAGE_PATH.fullmatch(path) or "\\" in path or ":" in path:
        raise ReleaseError("Release artifact contains an invalid package path.")
    parts = path.split("/")
    # Empty and dot components change under POSIX resolve. Pacote also renames
    # .gitignore files to .npmignore in its tarball extraction filter.
    if any(part in ("", ".", "..") for part in parts) or parts[-1] == ".gitignore":
        raise ReleaseError("Release artifact contains an invalid package path.")
    return path


def verify_package_inventory(paths: set[str]) -> None:
    """Check required and excluded files after path identity is established."""
    missing = sorted(_REQUIRED - paths)
    if missing:
        raise ReleaseError(f"npm pack is missing runtime files: {', '.join(missing)}.")
    excluded = sorted(path for path in paths if _excluded(path))
    if excluded:
        raise ReleaseError(f"npm pack contains excluded files: {', '.join(excluded)}.")


def verify_pack(pack: list[dict], version: str) -> None:
    """Check identity, runtime files and exclusions in one npm pack JSON record."""
    if not isinstance(pack, list) or len(pack) != 1 or not isinstance(pack[0], dict):
        raise ReleaseError("Expected npm pack JSON for exactly one package.")
    (package,) = pack
    if package.get("name") != NPM_PACKAGE or package.get("version") != version:
        raise ReleaseError(f"Expected npm pack for {NPM_PACKAGE}@{version}.")
    files = package.get("files")
    if not isinstance(files, list):
        raise ReleaseError("npm pack manifest is missing its files list.")
    paths = set()
    for entry in files:
        path = check_package_path(entry.get("path") if isinstance(entry, dict) else None)
        if path in paths:
            raise ReleaseError("npm pack manifest contains a duplicate path.")
        paths.add(path)
    verify_package_inventory(paths)
