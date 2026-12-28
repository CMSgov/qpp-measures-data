"""Validate the protected package receipt and the exact bytes handed to npm."""

import gzip
import hashlib
import json
import os
import re
import stat
import zlib
from pathlib import Path

from release_json import decode_json
from release_package import check_package_path, verify_package_inventory
from release_validation import BETA_VERSION, NPM_PACKAGE, STABLE_VERSION, ReleaseError


PROTECTED_INPUT = Path("/opt/qpp-measures-data-publish-input")
PRODUCER = "stable-package-builder-v1"
BETA_PRODUCER = "beta-package-builder-v1"
REGISTRY = "https://registry.npmjs.org"
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_UNPACKED_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_FILES = 10_000
_TAR_BLOCK = 512
_ZERO_BLOCK = bytes(_TAR_BLOCK)


def artifact_tag(channel):
    if channel == "stable":
        return "latest"
    if channel == "beta":
        return "beta"
    raise ReleaseError("Expected a stable or beta artifact channel.")


def check_manifest(manifest, sha, version, *, channel="stable"):
    tag = artifact_tag(channel)
    pattern = STABLE_VERSION if channel == "stable" else BETA_VERSION
    if not pattern.fullmatch(version):
        raise ReleaseError(f"Artifact version must match the {channel} channel.")
    if (not isinstance(manifest, dict) or manifest.get("name") != NPM_PACKAGE
            or manifest.get("version") != version or manifest.get("gitHead") != sha):
        raise ReleaseError("Tarball manifest must identify the exact package, version and source gitHead.")
    # libnpmpublish uses manifest.tag before the CLI's defaultTag. Pacote may
    # chmod bin paths while loading a file manifest; this package needs no bins.
    if (manifest.get("private", False) is not False
            or {"tag", "bin", "directories", "workspaces"}.intersection(manifest)):
        raise ReleaseError("Tarball contains unexpected package-level publish or executable metadata.")
    permitted = {"registry": REGISTRY, "access": "public", "tag": tag}
    config = manifest.get("publishConfig", {})
    if not isinstance(config, dict) or any(key not in permitted or value != permitted[key]
                                           for key, value in config.items()):
        raise ReleaseError(f"Tarball contains unsupported publishConfig; only the fixed public {tag} settings are allowed.")


def validate_tarball(path, sha, version, *, channel="stable"):
    """Inspect the actual archive without extracting it or executing npm."""
    paths = set()
    package = None
    try:
        with gzip.open(path, "rb") as stream:
            archive = _BoundedReader(stream)
            while (header := archive.read_exact(_TAR_BLOCK)) != _ZERO_BLOCK:
                name, size = _read_ustar_header(header)
                if not name.startswith("package/"):
                    raise ReleaseError("Tarball entry is outside the package directory.")
                name = check_package_path(name.removeprefix("package/"))
                if name in paths or len(paths) >= MAX_FILES:
                    raise ReleaseError("Tarball has an unexpected or duplicate package entry.")
                paths.add(name)
                if name == "package.json":
                    if size > MAX_MANIFEST_BYTES:
                        raise ReleaseError("Tarball package.json exceeds the manifest size limit.")
                    package = decode_json(archive.read_exact(size))
                else:
                    while size > 64 * 1024:
                        archive.read_exact(64 * 1024)
                        size -= 64 * 1024
                    archive.read_exact(size)
                # The chunk size above is a multiple of a tar block, so the
                # remaining byte count also gives the original entry padding.
                if archive.read_exact(-size % _TAR_BLOCK).strip(b"\0"):
                    raise ReleaseError("Tarball file padding is not zero-filled.")

            if archive.read_exact(_TAR_BLOCK) != _ZERO_BLOCK:
                raise ReleaseError("Tarball requires two zero end-of-archive blocks.")
            trailer = archive.read(16 * 1024)
            if len(trailer) % _TAR_BLOCK or trailer.strip(b"\0") or archive.read(1):
                raise ReleaseError("Tarball has unexpected data or padding after the archive.")
    except (OSError, EOFError, ValueError, zlib.error) as error:
        if isinstance(error, ReleaseError):
            raise
        raise ReleaseError("Unable to validate the release tarball.") from error

    for name in paths:
        parent = name.rpartition("/")[0]
        while parent:
            if parent in paths:
                raise ReleaseError("Tarball contains a file where a parent directory is required.")
            parent = parent.rpartition("/")[0]
    check_manifest(package, sha, version, channel=channel)
    verify_package_inventory(paths)


def _ustar_text(field):
    text, _, padding = field.partition(b"\0")
    if padding.strip(b"\0") or not re.fullmatch(rb"[ -~]*", text):
        raise ReleaseError("USTAR text fields must be printable ASCII with zero padding.")
    return text.decode("ascii")


def _ustar_octal(field, *, allow_empty=False):
    if allow_empty and not field.strip(b"\0"):
        return 0
    # POSIX writers use NUL or space termination. Reject base-256, signs and
    # other forms for which octal parsers can disagree about the value.
    if not re.fullmatch(rb" *[0-7]+[ \0]+", field):
        raise ReleaseError("USTAR numeric fields must be plain terminated octal.")
    return int(field.strip(b" \0"), 8)


def _read_ustar_header(header):
    # Inspect the raw type before reading or interpreting any entry data.
    if header[156:157] != b"0" or header[257:265] != b"ustar\x0000":
        raise ReleaseError("Tarball entries must have regular USTAR headers; extension headers are not allowed.")
    checksum = sum(header[:148]) + 8 * ord(" ") + sum(header[156:])
    if _ustar_octal(header[148:156]) != checksum:
        raise ReleaseError("USTAR header checksum mismatch.")
    # npm's tar parser also recognizes an atime/ctime extension in the last
    # 25 prefix bytes. Stay in its unambiguous 130-byte prefix subset.
    if header[157:257].strip(b"\0") or header[475:].strip(b"\0"):
        raise ReleaseError("USTAR link, extended prefix and reserved bytes must be zero-filled.")
    name = _ustar_text(header[:100])
    prefix = _ustar_text(header[345:475])
    if not name:
        raise ReleaseError("USTAR requires a nonempty name.")
    _ustar_text(header[265:297])
    _ustar_text(header[297:329])
    for field in (header[100:108], header[108:116], header[116:124], header[136:148],
                  header[329:337], header[337:345]):
        _ustar_octal(field, allow_empty=True)
    return f"{prefix}/{name}" if prefix else name, _ustar_octal(header[124:136])


class _BoundedReader:
    def __init__(self, stream):
        self.stream = stream
        self.remaining = MAX_UNPACKED_BYTES

    def read(self, size):
        chunk = self.stream.read(min(size, self.remaining + 1))
        self.remaining -= len(chunk)
        if self.remaining < 0:
            raise ReleaseError("Tarball exceeds the unpacked package size limit.")
        return chunk

    def read_exact(self, size):
        chunk = self.read(size)
        if len(chunk) != size:
            raise ReleaseError("Truncated USTAR archive.")
        return chunk


def _open_protected_file(directory, name, trusted_uid, max_size):
    # Anchor both files to the opened directory; don't follow symlinks or block on a FIFO.
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    stream = os.fdopen(fd, "rb")
    details = os.fstat(stream.fileno())
    if (not stat.S_ISREG(details.st_mode) or details.st_uid != trusted_uid or details.st_mode & 0o222
            or details.st_nlink != 1 or not 0 < details.st_size <= max_size):
        stream.close()
        raise ReleaseError(f"Protected artifact file {name} is not an immutable regular file of the expected size.")
    return stream


def protected_tarball(root, snapshot, repository, sha, tree, version, *, channel="stable", trusted_uid=0):
    """Copy from the trusted delivery mount and hash/validate the private staging copy."""
    try:
        directory = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
        try:
            details = os.fstat(directory)
            if not os.fstatvfs(directory).f_flag & os.ST_RDONLY:
                raise ReleaseError("The protected artifact input must be mounted on a read-only filesystem.")
            if details.st_uid != trusted_uid or details.st_mode & 0o222:
                raise ReleaseError("The protected artifact input directory must be trusted and read-only.")
            with _open_protected_file(directory, "receipt.json", trusted_uid, 16 * 1024) as source:
                receipt = decode_json(source.read(16 * 1024 + 1))
            expected = {"schema": 1, "producer": PRODUCER, "repository": repository,
                        "source_sha": sha, "source_tree": tree, "version": version}
            if channel == "beta":
                expected.update(producer=BETA_PRODUCER, channel="beta")
            elif isinstance(receipt, dict) and "channel" in receipt:
                expected["channel"] = "stable"
            if (not isinstance(receipt, dict) or type(receipt.get("schema")) is not int
                    or any(receipt.get(key) != value for key, value in expected.items())
                    or any(not isinstance(receipt.get(key), str) or not re.fullmatch(r"[!-~]{1,256}", receipt[key])
                           for key in ("producer_run_id", "artifact_version_id"))
                    or not isinstance(receipt.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", receipt["sha256"])):
                raise ReleaseError("Protected artifact receipt does not identify the verified producer, source, and immutable object.")
            with _open_protected_file(directory, "package.tgz", trusted_uid, MAX_ARCHIVE_BYTES) as source:
                with snapshot.open("xb") as target:
                    digest = hashlib.sha256()
                    size = 0
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        size += len(block)
                        if size > MAX_ARCHIVE_BYTES:
                            raise ReleaseError("Protected artifact exceeds the compressed package size limit.")
                        digest.update(block)
                        target.write(block)
        finally:
            os.close(directory)
    except (OSError, ValueError) as error:
        if isinstance(error, ReleaseError):
            raise
        raise ReleaseError("Protected release artifact or producer receipt is absent or unreadable.") from error
    if digest.hexdigest() != receipt["sha256"]:
        raise ReleaseError("The release artifact SHA-256 differs from the trusted receipt.")
    snapshot.chmod(0o400)
    validate_tarball(snapshot, sha, version, channel=channel)
