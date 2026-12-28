import hashlib
import gzip
import io
import json
import os
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

from release_validation import ReleaseError
REPOSITORY = "CMSgov/qpp-measures-data"
SHA = "a" * 40
TREE = "b" * 40
VERSION = "12.1.0"
PACK_PATHS = [
    "package.json", "dist/index.js", "dist/index.d.ts", "util/program-names/program-names.json",
    "measures/2026/measures-data.json", "benchmarks/2026.json", "mvp/2026/mvp.json",
    "clinical-clusters/2026/clinical-clusters.json",
]


def make_artifact(path, sha=SHA, *, edits=None, extra=None):
    package = {"name": "qpp-measures-data", "version": VERSION, "gitHead": sha}
    package.update(edits or {})
    with tarfile.open(path, "w:gz", format=tarfile.USTAR_FORMAT) as tar:
        for name in PACK_PATHS:
            data = json.dumps(package).encode() if name == "package.json" else f"fixture: {name}\n".encode()
            member = tarfile.TarInfo(f"package/{name}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
        if extra:
            tar.addfile(extra)


def protected_input(path, sha=SHA, tree=TREE, *, edits=None, extra=None, receipt=None):
    path.mkdir()
    archive = path / "package.tgz"
    make_artifact(archive, sha, edits=edits, extra=extra)
    content = archive.read_bytes()
    metadata = {"schema": 1, "producer": "stable-package-builder-v1", "producer_run_id": "test-run-42",
                "artifact_version_id": "immutable-store-version-5", "repository": REPOSITORY, "source_sha": sha,
                "source_tree": tree, "version": VERSION, "sha256": hashlib.sha256(content).hexdigest()}
    metadata.update(receipt or {})
    (path / "receipt.json").write_text(json.dumps(metadata))
    for child in path.iterdir():
        child.chmod(0o444)
    path.chmod(0o555)
    return content


@pytest.fixture
def read_only_mount(monkeypatch):
    monkeypatch.setattr(os, "fstatvfs", lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))


@pytest.fixture
def artifact_root(tmp_path):
    path = tmp_path / "input"
    yield path
    if path.is_dir() and not path.is_symlink():
        path.chmod(0o700)


@pytest.mark.parametrize("case", ["valid", "allowed-config", "missing", "wrong-producer", "wrong-repo", "wrong-sha",
                                 "wrong-tree", "wrong-digest", "wrong-version", "wrong-head", "top-tag", "bad-config",
                                 "duplicate", "symlink", "writable", "archive-symlink", "archive-link", "archive-outside"])
def test_protected_artifact_uses_verified_bytes(artifact_root, tmp_path, case, read_only_mount):
    from release_artifact import protected_tarball

    if case == "missing":
        with pytest.raises(ReleaseError, match="artifact"):
            protected_tarball(artifact_root, tmp_path / "snapshot.tgz", REPOSITORY, SHA, TREE, VERSION,
                              trusted_uid=artifact_root.parent.stat().st_uid)
        return
    receipt_fields = {"wrong-producer": {"producer": "candidate"}, "wrong-repo": {"repository": "fork/example"},
                      "wrong-sha": {"source_sha": "c" * 40}, "wrong-tree": {"source_tree": "c" * 40},
                      "wrong-digest": {"sha256": "c" * 64}}
    manifest_fields = {"allowed-config": {"publishConfig": {"access": "public", "tag": "latest"}},
                       "wrong-version": {"version": "12.2.0"}, "wrong-head": {"gitHead": "c" * 40},
                       "top-tag": {"tag": "beta"}, "bad-config": {"publishConfig": {"provenance-file": "/etc/hosts"}}}
    extra = None
    if case == "duplicate":
        extra = tarfile.TarInfo("package/package.json")
    if case in ("archive-link", "archive-symlink", "archive-outside"):
        extra = tarfile.TarInfo("package/../outside" if case == "archive-outside" else "package/linked")
        if case != "archive-outside":
            extra.type = tarfile.LNKTYPE if case == "archive-link" else tarfile.SYMTYPE
            extra.linkname = "../../outside"
    expected = protected_input(artifact_root, edits=manifest_fields.get(case), extra=extra,
                               receipt=receipt_fields.get(case))
    if case == "symlink":
        artifact_root.chmod(0o700)
        archive = artifact_root / "package.tgz"
        actual = tmp_path / "actual.tgz"
        archive.rename(actual)
        archive.symlink_to(actual)
        artifact_root.chmod(0o555)
    if case == "writable":
        (artifact_root / "package.tgz").chmod(0o644)
    snapshot = tmp_path / "snapshot.tgz"
    if case in ("valid", "allowed-config"):
        protected_tarball(artifact_root, snapshot, REPOSITORY, SHA, TREE, VERSION, trusted_uid=artifact_root.stat().st_uid)
        assert snapshot.read_bytes() == expected
    else:
        with pytest.raises(ReleaseError):
            protected_tarball(artifact_root, snapshot, REPOSITORY, SHA, TREE, VERSION, trusted_uid=artifact_root.stat().st_uid)


@pytest.mark.parametrize("channel", ["stable", "beta"])
@pytest.mark.parametrize("case", ["valid", "invalid-inventory", "duplicate-lock", "duplicate-manifest"])
def test_builder_creates_actual_tarball_and_stamps_immutable_source(tmp_path, monkeypatch, channel, case):
    from build_release_artifact import build_artifact

    version = VERSION if channel == "stable" else f"{VERSION}-beta.0"

    checkout = tmp_path / "checkout"
    checkout.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()

    git("init", "-q")
    manifest = {"name": "qpp-measures-data", "version": VERSION,
                "scripts": {"build": "node build.js"}}
    (checkout / "package.json").write_text(json.dumps(manifest))
    (checkout / "package-lock.json").write_text(json.dumps({"name": "qpp-measures-data", "version": VERSION,
                                                          "lockfileVersion": 3, "packages": {"": manifest}}))
    if case.startswith("duplicate-"):
        path = checkout / ("package.json" if case == "duplicate-manifest" else "package-lock.json")
        path.write_text('{"version":"1.0.0",' + path.read_text()[1:])
    if case == "invalid-inventory":
        npm_run = subprocess.run

        def corrupt_preview(args, **kwargs):
            result = npm_run(args, **kwargs)
            if args[:2] == ("npm", "pack") and "--dry-run" in args:
                preview = json.loads(result.stdout)
                preview[0]["files"] = []
                result.stdout = json.dumps(preview)
            return result

        monkeypatch.setattr("build_release_artifact.subprocess.run", corrupt_preview)
    (checkout / "build.js").write_text("if (process.env.NPM_TOKEN || process.env.GH_PAT) process.exit(1);\n"
                                       "require('node:fs').mkdirSync('dist', { recursive: true });\n"
                                       "for (const name of ['index.js', 'index.d.ts']) "
                                       "require('node:fs').writeFileSync(`dist/${name}`, 'fixture');\n")
    for name in PACK_PATHS[3:]:
        file = checkout / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("{}")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.test", "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture")
    sha, tree = git("rev-parse", "HEAD", "HEAD^{tree}").splitlines()
    output = tmp_path / "output"
    monkeypatch.setenv("NPM_TOKEN", "fake-leaked-npm-token")
    with pytest.raises(ReleaseError, match="credential"):
        build_artifact(checkout, output, sha, tree, VERSION)
    monkeypatch.delenv("NPM_TOKEN")
    monkeypatch.delenv("GH_PAT", raising=False)
    if case != "valid":
        expected = "missing runtime files" if case == "invalid-inventory" else "duplicate keys"
        with pytest.raises(ReleaseError, match=expected):
            build_artifact(checkout, output, sha, tree, version, channel=channel)
        assert not list(output.glob("*.tgz"))
        return
    artifact = build_artifact(checkout, output, sha, tree, version, channel=channel)
    assert artifact == output / "package.tgz"
    with tarfile.open(artifact, "r:gz") as tar:
        assert json.load(tar.extractfile("package/package.json"))["gitHead"] == sha
        assert tar.extractfile("package/dist/index.js").read() == b"fixture"
    assert json.loads((checkout / "package.json").read_text()) == manifest


@pytest.mark.parametrize("case", ["valid", "stable-producer", "missing-channel", "stable-channel", "latest-config"])
def test_beta_receipt_and_tarball_are_channel_bound(artifact_root, tmp_path, read_only_mount, case):
    from release_artifact import protected_tarball

    version = "12.1.0-beta.0"
    receipt = {"producer": "beta-package-builder-v1", "version": version}
    if case != "missing-channel":
        receipt["channel"] = "stable" if case == "stable-channel" else "beta"
    if case == "stable-producer":
        receipt["producer"] = "stable-package-builder-v1"
    edits = {"version": version, "publishConfig": {"tag": "latest" if case == "latest-config" else "beta"}}
    expected = protected_input(artifact_root, edits=edits, receipt=receipt)
    destination = tmp_path / "snapshot.tgz"
    args = (artifact_root, destination, REPOSITORY, SHA, TREE, version)
    options = {"channel": "beta", "trusted_uid": os.getuid()}
    if case == "valid":
        protected_tarball(*args, **options)
        assert destination.read_bytes() == expected
    else:
        with pytest.raises(ReleaseError):
            protected_tarball(*args, **options)


def test_tarball_limit_counts_hidden_tar_metadata(tmp_path, monkeypatch):
    import release_artifact as artifact

    path = tmp_path / "metadata.tgz"
    # PAX records are consumed by the parser before the member is yielded.
    with tarfile.open(path, "w:gz", pax_headers={"comment": "x" * 100_000}) as archive:
        for name in PACK_PATHS:
            data = (json.dumps({"name": "qpp-measures-data", "version": VERSION, "gitHead": SHA}).encode()
                    if name == "package.json" else b"fixture")
            member = tarfile.TarInfo(f"package/{name}")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    monkeypatch.setattr(artifact, "MAX_UNPACKED_BYTES", 32 * 1024)
    with pytest.raises(ReleaseError, match="regular USTAR"):
        artifact.validate_tarball(path, SHA, VERSION)


@pytest.mark.parametrize("kind", [tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.GNUTYPE_LONGNAME,
                                 tarfile.GNUTYPE_LONGLINK, tarfile.GNUTYPE_SPARSE, tarfile.DIRTYPE,
                                 tarfile.AREGTYPE, b"V"])
def test_tarball_rejects_raw_header_types_before_processing_metadata(tmp_path, kind):
    from release_artifact import validate_tarball

    path = tmp_path / "metadata.tgz"
    make_artifact(path)
    ordinary = gzip.decompress(path.read_bytes())
    header = tarfile.TarInfo("package/metadata-fixture")
    header.type = kind
    # A header-only record: no extension body, path override or alternative manifest.
    path.write_bytes(gzip.compress(header.tobuf(tarfile.USTAR_FORMAT) + ordinary))
    with pytest.raises(ReleaseError, match="regular USTAR"):
        validate_tarball(path, SHA, VERSION)


@pytest.mark.parametrize("case", ["regular", "over-limit", "missing-end-block", "nonzero-padding", "bad-name-padding",
                                  "bad-prefix-padding", "unsupported-prefix", "bad-size", "bad-checksum", "bad-magic"])
def test_tarball_accepts_only_bounded_plain_ustar(tmp_path, monkeypatch, case):
    import release_artifact as artifact

    path = tmp_path / "ordinary.tgz"
    prefix = "package/" + ("a" * 60) + "/" + ("b" * 60)
    long_name = tarfile.TarInfo(prefix + "/ordinary.txt")
    make_artifact(path, extra=long_name)
    raw = bytearray(gzip.decompress(path.read_bytes()))
    if case == "over-limit":
        monkeypatch.setattr(artifact, "MAX_UNPACKED_BYTES", len(raw) - 1)
    else:
        monkeypatch.setattr(artifact, "MAX_UNPACKED_BYTES", len(raw))
    if case == "missing-end-block":
        raw = raw[:9 * 512 + 8 * 512]
    if case == "nonzero-padding":
        with tarfile.open(path) as archive:
            manifest = archive.getmember("package/package.json")
        raw[manifest.offset_data + manifest.size] = ord("a")
    if case in ("bad-name-padding", "bad-prefix-padding", "unsupported-prefix", "bad-size", "bad-magic"):
        with tarfile.open(path) as archive:
            offset = archive.getmember(long_name.name).offset
        header = raw[offset:offset + 512]
        if case == "bad-name-padding":
            header[75] = ord("z")
        if case == "bad-prefix-padding":
            header[479] = ord("z")
        if case == "unsupported-prefix":
            header[345:485] = b"package/" + (b"x" * 132)
        if case == "bad-size":
            header[124:136] = b"00000000000x"
        if case == "bad-magic":
            header[257:265] = b"\0" * 8
        header[148:156] = b" " * 8
        header[148:156] = f"{sum(header):06o}\0 ".encode()
        raw[offset:offset + 512] = header
    if case == "bad-checksum":
        raw[148:156] = b"000000\0 "
    path.write_bytes(gzip.compress(raw))
    if case == "regular":
        artifact.validate_tarball(path, SHA, VERSION)
    else:
        with pytest.raises(ReleaseError):
            artifact.validate_tarball(path, SHA, VERSION)


def test_production_contract_rejects_writable_filesystem(artifact_root, tmp_path):
    from release_artifact import protected_tarball

    protected_input(artifact_root)
    with pytest.raises(ReleaseError, match="read-only filesystem"):
        protected_tarball(artifact_root, tmp_path / "snapshot.tgz", REPOSITORY, SHA, TREE, VERSION,
                          trusted_uid=artifact_root.stat().st_uid)


@pytest.mark.parametrize("name", ["C:fixture.txt", "C:/fixture.txt", "data/label:fixture.txt", "data/.gitignore",
                                  "data//fixture.txt", "data/./fixture.txt", "data/../fixture.txt", "data\\fixture.txt"])
def test_archive_validates_relative_path_before_reading_member(tmp_path, name):
    from release_artifact import validate_tarball

    path = tmp_path / "paths.tgz"
    make_artifact(path)
    entry = tarfile.TarInfo(f"package/{name}")
    entry.size = 1  # Header only: verify rejection before reading any member payload.
    path.write_bytes(gzip.compress(entry.tobuf(tarfile.USTAR_FORMAT) + gzip.decompress(path.read_bytes())))
    with pytest.raises(ReleaseError, match="invalid package path"):
        validate_tarball(path, SHA, VERSION)


def test_archive_accepts_literal_spaces_and_punctuation(tmp_path):
    from release_artifact import validate_tarball

    path = tmp_path / "paths.tgz"
    make_artifact(path, extra=tarfile.TarInfo("package/data/Reference (2026).txt"))
    validate_tarball(path, SHA, VERSION)
