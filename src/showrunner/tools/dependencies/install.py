"""Downloading a program from its official source and putting it into the app's tools folder.

Everything happens in a staging folder beside the target; the program's folder is swapped in only once
every file is downloaded, verified and unpacked, so a failed or cancelled install leaves the previous state.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import sysconfig
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

from showrunner.tools.dependencies.http import Http, InsecureUrlError, require_https, worth_retrying
from showrunner.tools.dependencies.specs import (
    Archive,
    DependencySpec,
    GitHubRelease,
    IndexedRelease,
    PinnedFiles,
    Variant,
)
from showrunner.tools.process import ProcessError, run

_CHUNK = 1 << 20
_INDEX_LIMIT = 8 << 20
INSTALLERS = ".installers"  # in the tools folder
STAGING_PREFIX = ".install-"  # of the folder a download is unpacked in, beside the programs
_SAFE_NAME = re.compile(r"[\w.\-]+")
# What a bundle was installed for and from, written last into its folder.
BUNDLE_RECORD = "bundle.json"
# The reason of a bundle made for another Python or system, followed by the tag it was made for.
OTHER_SYSTEM = "other-system"

# Bytes done so far and the total, when the source announces sizes.
type Progress = Callable[[int, int | None], None]
# Beside a file `download_file` is still fetching: the part so far, which the next download goes on from.
PART_SUFFIX = ".part"
# A server that sent the asked range answers 206.
_PARTIAL = 206
# The waits between tries of `download_file` after a dropped connection, growing; it gives up after one more try than
# there are waits in a row that brought no new bytes.
RETRY_WAITS = (2.0, 5.0, 15.0, 30.0, 60.0)
# How often a wait between tries looks whether the download was stopped.
_STOP_POLL_SECONDS = 0.1


class InstallError(Exception):
    """A download or install failed; the tools folder is as it was before."""


class InstallCancelledError(InstallError):
    pass


class ConnectionDroppedError(InstallError):
    """The connection failed, broke off or ended early, or the server was busy: a later try may get the rest."""


class DigestMismatchError(InstallError):
    """The downloaded file is not the one the source published."""


class UnsafeArchiveError(InstallError):
    """An archive entry would land outside the folder it is unpacked into."""


class NoDownloadError(InstallError):
    """A bundle has no files for this Python and system."""

    def __init__(self, tag: str) -> None:
        super().__init__(f"no download for this system ({tag})")
        self.tag = tag


@dataclass(frozen=True, slots=True)
class Asset:
    url: str
    name: str
    size: int | None
    sha256: str | None


@dataclass(frozen=True, slots=True)
class DownloadPlan:
    spec_id: str
    variant: Variant
    version: str
    assets: tuple[Asset, ...]

    @property
    def total_size(self) -> int | None:
        sizes = [asset.size for asset in self.assets]
        return None if None in sizes else sum(s for s in sizes if s is not None)


def find_variant(spec: DependencySpec, variant_id: str | None = None) -> Variant:
    variants = spec.source.variants
    if variant_id is None:
        return variants[0]
    for variant in variants:
        if variant.id == variant_id:
            return variant
    raise InstallError(f"{spec.id} has no build {variant_id!r}")


def system_tag() -> str:
    """The Python and system a wheel must be built for, as `cp314-win_amd64` or `cp312-manylinux_2_28_x86_64`; a
    free-threaded Python adds `t` to its version."""
    threads = "t" if sysconfig.get_config_var("Py_GIL_DISABLED") else ""
    python = f"cp{sys.version_info.major}{sys.version_info.minor}{threads}"
    machine = platform.machine().lower()
    if sys.platform == "win32" and machine in ("amd64", "x86_64"):
        system = "win_amd64"
    elif sys.platform == "linux" and machine == "x86_64":
        system = "manylinux_2_28_x86_64"
    else:
        system = f"{sys.platform}_{machine}"
    return f"{python}-{system}"


def resolve(spec: DependencySpec, variant: Variant, http: Http) -> DownloadPlan:
    """The newest files of `variant` with their sizes and checksums, as the source publishes them; for pinned files,
    the ones of this system, read from the spec without asking the network."""
    if isinstance(spec.source, PinnedFiles):
        return _resolve_pinned(spec, spec.source, variant)
    try:
        if isinstance(spec.source, GitHubRelease):
            return _resolve_github(spec, spec.source, variant, http)
        return _resolve_indexed(spec, spec.source, variant, http)
    except InstallError:
        raise
    except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
        raise InstallError(f"could not read the release list: {error}") from error


def _resolve_github(spec: DependencySpec, source: GitHubRelease, variant: Variant, client: Http) -> DownloadPlan:
    url = f"https://api.github.com/repos/{source.repo}/releases?per_page=30"
    releases: list[dict[str, Any]] = json.loads(client.fetch(url, _INDEX_LIMIT))
    allowed_prefix = f"https://github.com/{source.repo}/releases/download/"
    # The list is newest first; the first release that has every file of the variant wins.
    for release in releases:
        if release.get("draft") or (release.get("prerelease") and not source.prerelease):
            continue
        assets: list[Asset] = []
        for pattern in variant.patterns:
            entry = next((a for a in release.get("assets", []) if re.fullmatch(pattern, str(a.get("name")))), None)
            if entry is None:
                break
            download_url = str(entry["browser_download_url"])
            if not download_url.startswith(allowed_prefix):
                raise InstallError(f"{download_url} is not a release file of {source.repo}")
            digest = entry.get("digest")
            sha256 = (
                digest.removeprefix("sha256:") if isinstance(digest, str) and digest.startswith("sha256:") else None
            )
            assets.append(Asset(download_url, str(entry["name"]), int(entry["size"]), sha256))
        else:
            return DownloadPlan(spec.id, variant, str(release["tag_name"]), tuple(assets))
    raise InstallError(f"no release of {source.repo} has the files of build {variant.id!r}")


def _resolve_pinned(spec: DependencySpec, source: PinnedFiles, variant: Variant) -> DownloadPlan:
    tag = system_tag()
    files = dict(source.files).get(tag)
    if files is None:
        raise NoDownloadError(tag)
    assets = tuple(Asset(file.url, file.name, file.size, file.sha256) for file in files)
    return DownloadPlan(spec.id, variant, source.version, assets)


def bundle_problem(spec: DependencySpec, folder: Path) -> str | None:
    """Why the bundle in `folder` is not the one `spec` pins for this system: none where its record names this
    system's files; else the reason, for the row of a bundle that does not run."""
    source = spec.source
    if not isinstance(source, PinnedFiles):
        return None
    try:
        record = json.loads((folder / BUNDLE_RECORD).read_text(encoding="utf-8"))
        tag, files = str(record["tag"]), record["files"]
    except (OSError, ValueError, KeyError, TypeError):
        return f"{BUNDLE_RECORD} is missing or unreadable"
    if tag != system_tag():
        return f"{OTHER_SYSTEM}: {tag}"
    pinned = {file.name: file.sha256 for file in dict(source.files).get(tag, ())}
    return None if files == pinned else "made from other files than this version pins"


def _resolve_indexed(spec: DependencySpec, source: IndexedRelease, variant: Variant, client: Http) -> DownloadPlan:
    index: Any = json.loads(client.fetch(source.index_url, _INDEX_LIMIT))
    for key in source.version_keys:
        index = index[key]
    version = str(index)
    # The version becomes part of a URL, so only a plain version number is accepted.
    if not re.fullmatch(r"\d+(\.\d+)*", version):
        raise InstallError(f"unexpected version {version!r} in {source.index_url}")
    url = source.url_template.format(version=version)
    name = url.rsplit("/", 1)[1]
    if not any(re.fullmatch(pattern, name) for pattern in variant.patterns):
        raise InstallError(f"{name} does not match build {variant.id!r}")
    sums = client.fetch(source.sums_template.format(version=version), _INDEX_LIMIT).decode("utf-8", "replace")
    sha256 = next((line.split()[0] for line in sums.splitlines() if line.split()[1:] == [name]), None)
    if sha256 is None:
        raise InstallError(f"{name} is not listed in the published checksums")
    return DownloadPlan(spec.id, variant, version, (Asset(url, name, None, sha256),))


def install(
    spec: DependencySpec,
    plan: DownloadPlan,
    tools_dir: Path,
    http: Http,
    progress: Progress,
    cancel: threading.Event,
) -> Path:
    """Download, verify and unpack `plan` into `<tools_dir>/<spec id>`, replacing what was there."""
    if plan.variant.archive is Archive.INSTALLER:
        raise InstallError(f"{spec.id} ships as an installer")
    with _staging(tools_dir, spec.id) as staging:
        files = _download_all(plan, staging / "downloads", http, progress, cancel)
        content = staging / "content"
        content.mkdir()
        for index, file in enumerate(files):
            if plan.variant.archive is Archive.BUNDLE and file.suffix != ".whl":
                os.replace(file, content / file.name)
                continue
            unpacked = staging / f"unpacked{index}"
            kind = Archive.ZIP if plan.variant.archive is Archive.BUNDLE else plan.variant.archive
            _extract(file, kind, unpacked, cancel)
            # A wheel's top level is its package and its metadata, both kept.
            _merge(unpacked if plan.variant.archive is Archive.BUNDLE else _content_root(unpacked), content)
        if plan.variant.archive is Archive.BUNDLE:
            record = {"tag": system_tag(), "version": plan.version, "files": {a.name: a.sha256 for a in plan.assets}}
            (content / BUNDLE_RECORD).write_text(json.dumps(record), encoding="utf-8")
        target = tools_dir / spec.id
        previous = staging / "previous"
        try:
            if target.exists():
                os.replace(target, previous)
            try:
                os.replace(content, target)
            except OSError:
                if previous.exists():
                    os.replace(previous, target)
                raise
        except OSError as error:
            raise InstallError(f"could not replace {target}; is the program running? ({error})") from error
        return target


def download_installer(
    spec: DependencySpec,
    plan: DownloadPlan,
    tools_dir: Path,
    http: Http,
    progress: Progress,
    cancel: threading.Event,
) -> Path:
    """Download and verify an installer. Starting it is left to the caller, after the user agrees."""
    if plan.variant.archive is not Archive.INSTALLER or len(plan.assets) != 1:
        raise InstallError(f"{spec.id} does not ship as a single installer")
    folder = tools_dir / INSTALLERS
    folder.mkdir(parents=True, exist_ok=True)
    # Earlier installers are of no further use; one still running cannot be deleted and is skipped.
    for old in folder.iterdir():
        try:
            old.unlink()
        except OSError:
            continue
    with _staging(tools_dir, spec.id) as staging:
        (file,) = _download_all(plan, staging, http, progress, cancel)
        target = folder / file.name
        os.replace(file, target)
        return target


@contextlib.contextmanager
def _staging(tools_dir: Path, spec_id: str) -> Iterator[Path]:
    """A fresh folder beside the target, removed with everything in it on the way out."""
    tools_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{STAGING_PREFIX}{spec_id}-"
    # A staging folder left by a crash or a power cut is cleared before the next attempt.
    for leftover in tools_dir.glob(prefix + "*"):
        shutil.rmtree(leftover, ignore_errors=True)
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=tools_dir))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _download_all(
    plan: DownloadPlan, folder: Path, client: Http, progress: Progress, cancel: threading.Event
) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    total = plan.total_size
    done = 0

    def advance(count: int) -> None:
        nonlocal done
        done += count
        progress(done, total)

    progress(0, total)
    return [_download(asset, folder, client, advance, cancel) for asset in plan.assets]


def _download(
    asset: Asset, folder: Path, client: Http, advance: Callable[[int], None], cancel: threading.Event
) -> Path:
    target = folder / asset.name
    done = 0

    def reached(received: int) -> None:
        nonlocal done
        advance(received - done)
        done = received

    _fetch(asset, target, client, reached, cancel, resume=False)
    return target


def download_file(
    asset: Asset,
    target: Path,
    client: Http,
    progress: Progress,
    cancel: threading.Event,
    pause: threading.Event,
    waits: tuple[float, ...] = RETRY_WAITS,
) -> Path:
    """Download one file to `target`, going on from the part an earlier download left beside it.

    The file takes its name only once its size and SHA-256 match. `cancel` deletes the part; `pause` (the window
    closing) and a broken connection keep it for the next download. A part that turns out wrong is deleted.

    A dropped connection is tried again from the part after each of `waits` in turn; a try that brought new bytes
    starts the waits over, so a long download on a weak line is not given up after a fixed number of drops."""
    part = target.with_name(target.name + PART_SUFFIX)
    target.parent.mkdir(parents=True, exist_ok=True)
    stop = _Either(cancel, pause)
    misses = 0
    try:
        while True:
            held = part_size(target)
            try:
                _fetch(asset, part, client, lambda received: progress(received, asset.size), stop, resume=True)
                break
            except ConnectionDroppedError:
                misses = (misses if part_size(target) <= held else 0) + 1
                if misses > len(waits):
                    raise
                if stop.wait(waits[misses - 1]):
                    raise InstallCancelledError("cancelled") from None
    except InstallCancelledError:
        if cancel.is_set():
            part.unlink(missing_ok=True)
        raise
    except DigestMismatchError:
        part.unlink(missing_ok=True)
        raise
    os.replace(part, target)
    return target


def part_size(target: Path) -> int:
    """The bytes an earlier download of `target` left to go on from."""
    try:
        return target.with_name(target.name + PART_SUFFIX).stat().st_size
    except OSError:
        return 0


class _Either:
    """Set while either event is: a stop for any reason, read where a download looks for one."""

    def __init__(self, *events: threading.Event) -> None:
        self._events = events

    def is_set(self) -> bool:
        return any(event.is_set() for event in self._events)

    def wait(self, seconds: float) -> bool:
        """Until either event is set or `seconds` have passed; whether one is set."""
        deadline = time.monotonic() + seconds
        while not self.is_set() and (left := deadline - time.monotonic()) > 0:
            self._events[0].wait(min(left, _STOP_POLL_SECONDS))
        return self.is_set()


def _fetch(
    asset: Asset,
    target: Path,
    client: Http,
    reached: Callable[[int], None],
    cancel: threading.Event | _Either,
    *,
    resume: bool,
) -> None:
    """`asset` into `target`, checked against its size and SHA-256; `reached` gets the bytes held so far. With
    `resume`, the bytes already in `target` are read into the digest and the rest is asked for as a range; a server
    that sends the whole file instead starts it over. Connection trouble raises `ConnectionDroppedError`; a local disk
    error does not, since trying again would not help."""
    if not _SAFE_NAME.fullmatch(asset.name):
        raise InstallError(f"unexpected file name {asset.name!r}")
    digest = hashlib.sha256()
    start = target.stat().st_size if resume and target.is_file() else 0
    if asset.size is not None and start > asset.size:
        start = 0  # more than the whole file: not a part of this one
    if start:
        _hash_into(digest, target, start, cancel)
    received = start
    reached(received)
    if asset.size is not None and start == asset.size:
        # Whole already (the window closed between the last byte and the rename): only the check is left.
        if asset.sha256 is not None and digest.hexdigest() != asset.sha256.lower():
            raise DigestMismatchError(f"{asset.name} does not match its published SHA-256")
        return
    try:
        require_https(asset.url)
        with client.stream(asset.url, start) if start else client.stream(asset.url) as response:
            require_https(response.url)
            if start and response.status != _PARTIAL:
                digest, received = hashlib.sha256(), 0
                reached(received)
            whole = None if response.length is None else received + response.length
            expected = asset.size if asset.size is not None else whole
            try:
                out = target.open("ab" if received else "wb")
            except OSError as error:
                raise _disk_error(target, error) from error
            with out:
                while chunk := response.read(_CHUNK):
                    if cancel.is_set():
                        raise InstallCancelledError("cancelled")
                    received += len(chunk)
                    if expected is not None and received > expected:
                        raise InstallError(f"{asset.name} is larger than the announced {expected} bytes")
                    try:
                        out.write(chunk)
                        out.flush()  # with each block, so a full drive shows here and not as the file closes
                    except OSError as error:
                        raise _disk_error(target, error) from error
                    digest.update(chunk)
                    reached(received)
    except InsecureUrlError as error:
        raise InstallError(f"refused a download that is not HTTPS: {error}") from error
    except HTTPException as error:
        raise ConnectionDroppedError(f"download of {asset.name} failed: {error}") from error
    except OSError as error:
        kind = ConnectionDroppedError if worth_retrying(error) else InstallError
        raise kind(f"download of {asset.name} failed: {error}") from error
    if cancel.is_set():
        raise InstallCancelledError("cancelled")
    if expected is not None and received != expected:
        raise ConnectionDroppedError(f"download of {asset.name} stopped after {received} of {expected} bytes")
    if asset.sha256 is not None and digest.hexdigest() != asset.sha256.lower():
        raise DigestMismatchError(f"{asset.name} does not match its published SHA-256")


def _disk_error(target: Path, error: OSError) -> InstallError:
    """A disk error (a full drive, no permission), told apart from the network's: trying again would not help."""
    return InstallError(f"could not write {target.name}: {error}")


def _hash_into(digest: Any, path: Path, size: int, cancel: threading.Event | _Either) -> None:
    """The first `size` bytes of `path` into `digest`, so the finished file is checked whole."""
    with path.open("rb") as part:
        left = size
        while left and (chunk := part.read(min(_CHUNK, left))):
            if cancel.is_set():
                raise InstallCancelledError("cancelled")
            digest.update(chunk)
            left -= len(chunk)


def _checked_target(dest: Path, name: str) -> Path:
    """The path an archive entry unpacks to; an entry that would leave `dest` rejects the whole archive."""
    root = dest.resolve()
    target = (root / name).resolve()
    if not target.is_relative_to(root):
        raise UnsafeArchiveError(f"archive entry {name!r} points outside the folder")
    return target


def _extract(archive: Path, kind: Archive, dest: Path, cancel: threading.Event) -> None:
    dest.mkdir(parents=True)
    if kind is Archive.ZIP:
        _extract_zip(archive, dest, cancel)
    elif kind is Archive.SEVEN_ZIP:
        _extract_7z(archive, dest, cancel)
    else:
        raise InstallError(f"{archive.name} is not an archive")


def _extract_zip(archive: Path, dest: Path, cancel: threading.Event) -> None:
    try:
        with zipfile.ZipFile(archive) as zf:
            members = zf.infolist()
            for member in members:
                _checked_target(dest, member.filename)
            for member in members:
                if cancel.is_set():
                    raise InstallCancelledError("cancelled")
                zf.extract(member, dest)
    except zipfile.BadZipFile as error:
        raise InstallError(f"{archive.name} is not a valid zip archive: {error}") from error


def tar_program() -> Path:
    """The tar that ships with Windows, built on libarchive, which also reads 7z archives."""
    return Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "tar.exe"


def _extract_7z(archive: Path, dest: Path, cancel: threading.Event) -> None:
    tar = tar_program()
    try:
        listing = run([tar, "-tf", archive], cancel=cancel, check=True)
        for name in listing.stdout.splitlines():
            if name:
                _checked_target(dest, name)
        run([tar, "-xf", archive, "-C", dest], cancel=cancel, check=True)
    except ProcessError as error:
        if cancel.is_set():
            raise InstallCancelledError("cancelled") from error
        raise InstallError(f"could not unpack {archive.name}: {error}") from error
    # Links are not part of any program this app installs, and one could point anywhere.
    for path in dest.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise UnsafeArchiveError(f"archive entry {path.name!r} is a link")


def _content_root(folder: Path) -> Path:
    """Most archives wrap everything in one top folder named after the release; that folder is dropped."""
    entries = list(folder.iterdir())
    return entries[0] if len(entries) == 1 and entries[0].is_dir() else folder


def _merge(source: Path, target: Path) -> None:
    target.mkdir(exist_ok=True)
    for child in source.iterdir():
        destination = target / child.name
        if child.is_dir() and destination.is_dir():
            _merge(child, destination)
        else:
            os.replace(child, destination)
