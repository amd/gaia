# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Download a native GAIA agent program from this GAIA release.

Each release attaches one bare ``gaiacpp`` per platform and
``gaiacpp-SHA256SUMS.txt``. The binary is streamed with byte progress, checked
against that list, asked for its version, and only then moved into GAIA's bin
dir, where :func:`gaia.daemon.sidecars.fetch.native_flagship` finds it.

``gaiacode`` comes the same way, as an archive: the program needs its bundled
skills beside it, so it is unpacked into a folder of its own (``bin/gaiacode``)
where gaiacpp never reads them.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote, urlsplit

from gaia.daemon.sidecars import fetch
from gaia.daemon.sidecars import platform as plat
from gaia.daemon.sidecars.errors import (
    KIND_NO_RELEASE,
    IntegrityError,
    PlatformError,
)
from gaia.logger import get_logger

logger = get_logger(__name__)

RELEASES_DOWNLOAD_URL = "https://github.com/amd/gaia/releases/download"
#: Overrides ``RELEASES_DOWNLOAD_URL/<tag>``: the directory holding the assets.
ASSETS_URL_ENV = "GAIA_GAIACPP_ASSETS_URL"
SUMS_NAME = "gaiacpp-SHA256SUMS.txt"
INSTALL_RECORD_NAME = fetch.NATIVE_INSTALL_RECORD_NAME

#: Platform key -> the bare binary a release attaches for it.
ASSETS = {
    "win32-x64": "gaiacpp-windows-x64.exe",
    "linux-x64": "gaiacpp-linux-x64",
    "darwin-arm64": "gaiacpp-darwin-arm64",
}

_FINAL_RE = re.compile(r"^(?P<base>\d+\.\d+\.\d+)$")
_RC_RE = re.compile(r"^(?P<base>\d+\.\d+\.\d+)rc(?P<rc>\d+)$")
_SUM_LINE_RE = re.compile(r"^(?P<sha>[0-9a-f]{64})\s+\*?(?P<name>\S+)$")
_TIMEOUT = (10, 60)
_CHUNK = 1 << 16


def _part_prefix(name: str) -> str:
    """What *name*'s unfinished download files start with.

    One per program: each download clears its own leftovers, and two programs
    downloading at once must not clear each other's.
    """
    return f"{name}-part-"


#: The most an unpacked program may weigh: a larger archive is not one of ours.
_MAX_UNPACKED_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True)
class Program:
    """A native agent program a release carries, and how it is installed."""

    name: str
    sums_name: str
    #: Platform key -> the file a release attaches for it.
    assets: dict
    #: The file is an archive holding the program and what it needs beside it.
    archive: bool
    #: Overrides where its files are fetched from.
    assets_url_env: str


PROGRAMS = {
    "gaiacpp": Program("gaiacpp", SUMS_NAME, ASSETS, False, ASSETS_URL_ENV),
    "gaiacode": Program(
        "gaiacode",
        "gaiacode-SHA256SUMS.txt",
        {
            "win32-x64": "gaiacode-windows-x64.zip",
            "linux-x64": "gaiacode-linux-x64.tar.gz",
            "darwin-arm64": "gaiacode-darwin-arm64.tar.gz",
        },
        True,
        "GAIA_GAIACODE_ASSETS_URL",
    ),
}


def program(name: str = fetch.NATIVE_FLAGSHIP) -> Program:
    if name not in PROGRAMS:
        raise PlatformError(
            f"{name} is not a program GAIA downloads. It downloads "
            f"{', '.join(sorted(PROGRAMS))}."
        )
    return PROGRAMS[name]


def _stamp(binary: Path, name: str) -> str:
    if name == fetch.NATIVE_FLAGSHIP:
        return fetch.native_flagship_stamp(binary)
    return fetch.native_flagship_stamp(binary, name)


def _record(binary: Path, name: str) -> Optional[dict]:
    if name == fetch.NATIVE_FLAGSHIP:
        return fetch.native_install_record(binary)
    return fetch.native_install_record(binary, name)


Progress = Callable[[int, Optional[int]], None]


@dataclass(frozen=True)
class NativeDownload:
    """One platform's copy of a native agent program in a release."""

    tag: str
    url: str
    sha256: str
    size: Optional[int]
    version: str


def install_target(name: str = fetch.NATIVE_FLAGSHIP) -> Path:
    """Where a download is installed: GAIA's bin dir, or a folder of its own there."""
    from gaia.home import gaia_home

    exe = fetch.native_flagship_executable_name(name)
    if program(name).archive:
        return gaia_home() / "bin" / name / exe
    return gaia_home() / "bin" / exe


#: ``(path, mtime_ns, size)`` -> the version that file printed, or the
#: :class:`PlatformError` it failed with, so a listing runs it once.
_printed_versions: dict = {}


def _is_own_build(binary: Path, name: str = fetch.NATIVE_FLAGSHIP) -> bool:
    """True when *binary* is the build the program's path variable names."""
    explicit = os.environ.get(fetch.NATIVE_HARNESS_PATH_ENV[name], "").strip()
    return bool(explicit) and Path(explicit) == binary


def installed_version(binary: Path, name: str = fetch.NATIVE_FLAGSHIP) -> str:
    """The version of the program at *binary*: its download record's, else what it prints.

    Raises:
        PlatformError: it has no record and does not print a version.
        IntegrityError: its record cannot be read.
    """
    record = _record(binary, name)
    if record:
        return record["version"]
    stat_result = binary.stat()
    key = (str(binary), stat_result.st_mtime_ns, stat_result.st_size)
    if key not in _printed_versions:
        try:
            _printed_versions[key] = _stamp(binary, name)
        except PlatformError as e:
            _printed_versions[key] = e
    printed = _printed_versions[key]
    if isinstance(printed, PlatformError):
        raise printed.with_traceback(None)
    return printed


def release_version() -> Optional[str]:
    """The version this GAIA release's gaiacpp prints; ``None`` on a development build."""
    try:
        return stamped_version(release_tag())
    except PlatformError:
        return None


def update_available(binary: Path, name: str = fetch.NATIVE_FLAGSHIP) -> bool:
    """True when *binary* is from another GAIA release than this one.

    A copy an older installer left on PATH has no download record, so it is
    asked for its version. A development build of GAIA has no release to
    compare with, and a build named by ``GAIA_GAIACPP_PATH`` is the user's own:
    neither is ever out of date.
    """
    expected = release_version()
    if expected is None or _is_own_build(binary, name):
        return False
    try:
        return installed_version(binary, name) != expected
    except (PlatformError, IntegrityError, OSError) as e:
        # A copy that can't say its version fails loudly when it is started.
        logger.warning("%s: could not read the version of %s: %s", name, binary, e)
        return False


def release_tag(core_version: Optional[str] = None) -> str:
    """``0.26.1`` -> ``v0.26.1``; ``0.26.0rc3`` -> ``v0.26.0-rc3``."""
    from gaia.version import __version__

    version = core_version or __version__
    m = _RC_RE.match(version)
    if m:
        return f"v{m.group('base')}-rc{m.group('rc')}"
    if _FINAL_RE.match(version):
        return f"v{version}"
    raise PlatformError(
        f"GAIA {version} is a development build, so there is no release to "
        f"download gaiacpp from. Build it from cpp/ and put it on PATH, or set "
        f"{ASSETS_URL_ENV} to a folder holding a release's gaiacpp files."
    )


def _release_tag_for(name: str, core_version: Optional[str]) -> str:
    """:func:`release_tag`, with its refusal worded for *name*."""
    try:
        return release_tag(core_version)
    except PlatformError as e:
        if name == fetch.NATIVE_FLAGSHIP:
            raise
        text = str(e).replace(ASSETS_URL_ENV, program(name).assets_url_env)
        raise PlatformError(text.replace("gaiacpp", name), kind=e.kind) from e


def stamped_version(tag: str) -> str:
    """The version a release's gaiacpp prints: ``v0.26.0-rc3`` -> ``0.26.0-rc.3``."""
    return re.sub(r"-rc(\d+)$", r"-rc.\1", tag[1:])


def asset_name(
    platform_key: Optional[str] = None, name: str = fetch.NATIVE_FLAGSHIP
) -> str:
    key = platform_key or plat.current_platform_key()
    assets = program(name).assets
    if key not in assets:
        raise PlatformError(
            f"{name} is not built for this kind of PC ({key}); it is built for "
            f"{', '.join(sorted(assets))}. Use the Python agent here."
        )
    return assets[key]


def assets_base_url(tag: str, name: str = fetch.NATIVE_FLAGSHIP) -> str:
    env = program(name).assets_url_env
    override = os.environ.get(env, "").strip().rstrip("/")
    if not override:
        return f"{RELEASES_DOWNLOAD_URL}/{tag}"
    if not override.startswith(("https://", "file://")):
        raise PlatformError(
            f"{env}={override!r} must be an https:// or file:// URL; "
            "over plain http the binary and its checksums could both be swapped "
            f"in transit. Fix or unset {env}."
        )
    return override


def _local_path(url: str) -> Path:
    parts = urlsplit(url)
    path = unquote(parts.path)
    # file:///C:/x arrives as /C:/x; file://C:/x carries the drive as the host.
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    elif re.match(r"^[A-Za-z]:$", parts.netloc):
        path = parts.netloc + path
    elif parts.netloc:
        path = f"//{parts.netloc}{path}"
    return Path(path)


def _no_gaiacpp(url: str) -> PlatformError:
    # The address stays in the log: this message is shown in Settings.
    name = next((n for n in PROGRAMS if f"/{n}-" in url), fetch.NATIVE_FLAGSHIP)
    logger.warning("%s: %s is not there", name, url)
    return PlatformError(
        f"this GAIA release has no {name} to download. Use the Python "
        "agent, or update GAIA.",
        kind=KIND_NO_RELEASE,
    )


def _read_text(url: str, session) -> str:
    if url.startswith("file://"):
        try:
            return _local_path(url).read_text(encoding="utf-8")
        except FileNotFoundError as e:
            raise _no_gaiacpp(url) from e
        except OSError as e:
            raise PlatformError(f"could not read {url}: {e}") from e
    import requests

    try:
        resp = (session or requests).get(url, timeout=_TIMEOUT)
    except requests.RequestException as e:
        raise RuntimeError(f"could not reach {url}: {e}") from e
    if resp.status_code == 404:
        raise _no_gaiacpp(url)
    if resp.status_code != 200:
        raise RuntimeError(f"{url} answered HTTP {resp.status_code}")
    return resp.text


def _size(url: str, session) -> Optional[int]:
    """The asset's size in bytes, or ``None`` when the server does not say."""
    if url.startswith("file://"):
        try:
            return _local_path(url).stat().st_size
        except OSError:
            return None
    import requests

    try:
        resp = (session or requests).head(url, timeout=_TIMEOUT, allow_redirects=True)
    except requests.RequestException as e:
        logger.warning("could not read the size of %s: %s", url, e)
        return None
    length = resp.headers.get("Content-Length") if resp.status_code == 200 else None
    return int(length) if length and length.isdigit() else None


def checksum_for(sums_text: str, name: str, source: str) -> str:
    """The one SHA-256 the list gives for *name*."""
    found = []
    for line in sums_text.splitlines():
        m = _SUM_LINE_RE.match(line.strip())
        if m and m.group("name") == name:
            found.append(m.group("sha"))
    if len(found) != 1:
        raise IntegrityError(
            f"{source} lists {len(found)} checksums for {name}; exactly one is "
            "needed to verify the download. Refusing to install it."
        )
    return found[0]


def download_info(
    session=None,
    *,
    core_version: Optional[str] = None,
    name: str = fetch.NATIVE_FLAGSHIP,
) -> NativeDownload:
    """What this release offers for this PC: URL, checksum and size."""
    return program_download_info(name, session, core_version=core_version)


def program_download_info(
    name: str, session=None, *, core_version: Optional[str] = None
) -> NativeDownload:
    """:func:`download_info` for the program called *name*."""
    tag = _release_tag_for(name, core_version)
    asset = asset_name(name=name)
    base = assets_base_url(tag, name)
    sums_url = f"{base}/{program(name).sums_name}"
    sha = checksum_for(_read_text(sums_url, session), asset, sums_url)
    url = f"{base}/{asset}"
    return NativeDownload(tag, url, sha, _size(url, session), stamped_version(tag))


def _stream(url: str, session):
    """``(total or None, iterator of byte chunks)`` for *url*."""
    if url.startswith("file://"):
        path = _local_path(url)
        try:
            total = path.stat().st_size
            handle = open(path, "rb")
        except OSError as e:
            raise RuntimeError(f"could not read {url}: {e}") from e

        def chunks():
            with handle:
                yield from iter(lambda: handle.read(_CHUNK), b"")

        return total, chunks()
    import requests

    try:
        resp = (session or requests).get(url, timeout=_TIMEOUT, stream=True)
    except requests.RequestException as e:
        raise RuntimeError(f"could not reach {url}: {e}") from e
    if resp.status_code != 200:
        raise RuntimeError(f"{url} answered HTTP {resp.status_code}")
    length = resp.headers.get("Content-Length")
    total = int(length) if length and length.isdigit() else None

    def body():
        try:
            yield from resp.iter_content(_CHUNK)
        finally:
            resp.close()

    return total, body()


#: Names Windows gives to devices, whatever folder or extension they carry.
_WINDOWS_DEVICES = frozenset(
    ["con", "prn", "aux", "nul"]
    + [f"com{i}" for i in range(1, 10)]
    + [f"lpt{i}" for i in range(1, 10)]
)


def _safe_member(name: str) -> Path:
    """*name* as a path inside the unpack folder, refusing one that leaves it.

    Judged for Windows and POSIX alike, whichever this PC is. Every part is
    checked, not only the first: on Windows a later ``D:`` takes over the whole
    path when the parts are joined, and ``a:b`` names another stream of ``a``.
    """
    from pathlib import PurePosixPath

    text = name.replace("\\", "/")
    parts = PurePosixPath(text).parts
    leaves = not parts or text.startswith("/")
    for part in parts:
        leaves = leaves or (
            part in ("..", "/")
            or ":" in part
            or part != part.rstrip(". ")
            or part.split(".", 1)[0].lower() in _WINDOWS_DEVICES
        )
    if leaves:
        raise IntegrityError(
            f"the archive holds {name!r}, which would be written outside its own "
            "folder. Refusing to install it."
        )
    return Path(*parts)


def _member_path(dest: Path, name: str) -> Path:
    """Where the archive member *name* is written, always inside *dest*."""
    out = dest / _safe_member(name)
    if not out.resolve().is_relative_to(dest.resolve()):
        raise IntegrityError(
            f"the archive holds {name!r}, which would be written outside its own "
            "folder. Refusing to install it."
        )
    return out


def _unpack(archive: Path, dest: Path) -> None:
    """Unpack a release archive into *dest*: plain files and folders only."""
    total = 0

    def room(size: int) -> None:
        nonlocal total
        total += size
        if total > _MAX_UNPACKED_BYTES:
            raise IntegrityError(
                f"{archive.name} unpacks to more than "
                f"{_MAX_UNPACKED_BYTES // (1024 * 1024)} MB. Refusing to install it."
            )

    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as z:
                for info in z.infolist():
                    out = _member_path(dest, info.filename)
                    if info.is_dir():
                        out.mkdir(parents=True, exist_ok=True)
                        continue
                    room(info.file_size)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info) as src, open(out, "wb") as dst:
                        shutil.copyfileobj(src, dst)
        else:
            with tarfile.open(archive, "r:gz") as t:
                for member in t.getmembers():
                    out = _member_path(dest, member.name)
                    if member.isdir():
                        out.mkdir(parents=True, exist_ok=True)
                        continue
                    if not member.isfile():
                        raise IntegrityError(
                            f"the archive holds {member.name!r}, which is a link or "
                            "a device, not a file. Refusing to install it."
                        )
                    room(member.size)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    src = t.extractfile(member)
                    with src, open(out, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    if member.mode & 0o111 and os.name != "nt":
                        out.chmod(out.stat().st_mode | 0o755)
    except (zipfile.BadZipFile, tarfile.TarError, OSError) as e:
        raise IntegrityError(
            f"{archive.name} could not be unpacked: {e}. Refusing to install it."
        ) from e


def _fetch_verified(
    info: NativeDownload,
    tmp: Path,
    fd: int,
    name: str,
    progress: Optional[Progress],
    session,
    cancelled: Optional[Callable[[], bool]],
) -> None:
    """Stream *info* into *tmp* and check it against the release's checksum."""
    import requests

    digest = hashlib.sha256()
    done = 0
    try:
        total, chunks = _stream(info.url, session)
    except BaseException:
        os.close(fd)
        raise
    total = total or info.size
    if progress:
        progress(0, total)
    try:
        with os.fdopen(fd, "wb") as out:
            for chunk in chunks:
                if cancelled and cancelled():
                    raise RuntimeError(f"the {name} download was cancelled")
                if not chunk:
                    continue
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except requests.RequestException as e:
        raise RuntimeError(
            f"the {name} download stopped after {done} bytes: {e}"
        ) from e
    actual = digest.hexdigest()
    if actual != info.sha256:
        raise IntegrityError(
            f"SHA-256 mismatch for {info.url}:\n"
            f"  expected {info.sha256}\n  actual   {actual}\n"
            "Refusing to install it. The download may be corrupt or tampered "
            "with; try again."
        )


def _check_stamp(binary: Path, info: NativeDownload, name: str) -> None:
    if os.name != "nt":
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    reported = _stamp(binary, name)
    if reported != info.version:
        raise PlatformError(
            f"the {name} on {info.tag} reports version {reported}, not "
            f"{info.version}. Refusing to install it; report this at "
            "https://github.com/amd/gaia/issues."
        )


def _restore_record(record_path: Path, previous: Optional[bytes], name: str) -> None:
    """Put back the record the copy in use had; a failure leaves it failing its check."""
    try:
        if previous is None:
            record_path.unlink(missing_ok=True)
        else:
            restore_tmp = (
                record_path.parent / f"{_part_prefix(name)}record-restore.json"
            )
            restore_tmp.write_bytes(previous)
            os.replace(restore_tmp, record_path)
    except OSError as e:
        logger.warning(
            "%s: could not restore the download record at %s: %s; the copy "
            "there will fail its check until %s is downloaded again",
            name,
            record_path,
            e,
            name,
        )


def _kept_aside(folder: Path) -> Path:
    """Where the copy in use waits while a new one is swapped in.

    Not a ``-part-`` name: the sweep of unfinished downloads must never take it.
    """
    return folder.with_name(folder.name + ".old")


def _remove(path: Path) -> None:
    """Delete *path*, a folder or a file (a build put there by hand)."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _restore_interrupted(folder: Path) -> None:
    """Put back a copy an update moved aside and never finished replacing."""
    aside = _kept_aside(folder)
    if not aside.exists():
        return
    if folder.exists():
        _remove(aside)  # the update finished; only its cleanup did not
    else:
        os.replace(aside, folder)


def _install_unpacked(
    info: NativeDownload, archive: Path, target: Path, name: str
) -> None:
    """Unpack a verified archive beside *target*'s folder and swap it in whole."""
    folder = target.parent
    staged = Path(tempfile.mkdtemp(prefix=_part_prefix(name), dir=folder.parent))
    aside = _kept_aside(folder)
    try:
        _unpack(archive, staged)
        binary = staged / target.name
        if not binary.is_file():
            raise IntegrityError(
                f"the {name} archive on {info.tag} holds no {target.name} at its "
                "root. Refusing to install it."
            )
        _check_stamp(binary, info, name)
        record = {
            "version": info.version,
            # What the daemon checks before each start: the program itself.
            "sha256": fetch.file_sha256(binary),
            "archive_sha256": info.sha256,
            "tag": info.tag,
        }
        (staged / fetch.native_install_record_name(name)).write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
        in_use = (
            f"If GAIA is using {name}, stop the answer in progress, or close the "
            "terminal UI that runs it, and try again."
        )
        moved = False
        try:
            if folder.exists():
                os.replace(folder, aside)
                moved = True
            os.replace(staged, folder)
        except OSError as e:
            if moved and not folder.exists():
                try:
                    os.replace(aside, folder)  # put the copy in use back
                except OSError as back:
                    raise RuntimeError(
                        f"could not put {name} at {folder}: {e}, and the copy that "
                        f"was there could not be put back ({back}). It is kept at "
                        f"{aside}; the next download puts it back. {in_use}"
                    ) from e
            raise RuntimeError(
                f"could not put {name} at {folder}: {e}. {in_use}"
            ) from e
        try:
            _remove(aside)
        except OSError as e:
            # The new copy is in place; the old one is cleared by the next download.
            logger.warning(
                "%s: could not remove the replaced copy %s: %s", name, aside, e
            )
    finally:
        shutil.rmtree(staged, ignore_errors=True)


@contextlib.contextmanager
def _one_download(workdir: Path, name: str):
    """Hold *name*'s download for this process: a second one would clear its files."""
    from gaia.daemon.lock import try_lock, unlock

    path = workdir / f"{name}-download.lock"
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    if not try_lock(fd):
        os.close(fd)
        raise RuntimeError(
            f"{name} is already being downloaded by another GAIA window. Wait for "
            "that download to finish, then choose it again."
        )
    try:
        yield
    finally:
        unlock(fd)
        os.close(fd)
        try:
            path.unlink()
        except OSError:
            # Another download took the lock the moment it was freed: it is theirs now.
            logger.debug("%s: the download lock at %s is in use again", name, path)


def download(
    progress: Optional[Progress] = None,
    *,
    session=None,
    core_version: Optional[str] = None,
    cancelled: Optional[Callable[[], bool]] = None,
    name: str = fetch.NATIVE_FLAGSHIP,
) -> Path:
    """Download, verify and install this release's copy of *name*; return its path.

    Raises:
        PlatformError: no release, no build for this PC, or the binary does not
            report this release's version.
        IntegrityError: the checksum does not match, or an archive is not one of ours.
        RuntimeError: the download failed or was cancelled.
    """
    if name == fetch.NATIVE_FLAGSHIP:
        info = download_info(session, core_version=core_version)
    else:
        info = program_download_info(name, session, core_version=core_version)
    target = install_target(name)
    archive = program(name).archive
    # An archive is staged beside the program's own folder, never inside it.
    workdir = target.parent.parent if archive else target.parent
    workdir.mkdir(parents=True, exist_ok=True)
    with _one_download(workdir, name):
        # Left by a download the app was closed in the middle of.
        if archive:
            _restore_interrupted(target.parent)
        part = _part_prefix(name)
        for stale in workdir.glob(f"{part}*"):
            if stale.is_dir():
                shutil.rmtree(stale, ignore_errors=True)
            else:
                stale.unlink(missing_ok=True)
        # Ends in the real suffix: Windows only runs it for the version check as an .exe.
        suffix = (
            "".join(Path(urlsplit(info.url).path).suffixes[-2:])
            if archive
            else target.suffix
        )
        fd, tmp_name = tempfile.mkstemp(prefix=part, suffix=suffix, dir=workdir)
        tmp = Path(tmp_name)
        try:
            _fetch_verified(info, tmp, fd, name, progress, session, cancelled)
            if archive:
                _install_unpacked(info, tmp, target, name)
            else:
                _check_stamp(tmp, info, name)
                record = {
                    "version": info.version,
                    "sha256": info.sha256,
                    "tag": info.tag,
                }
                record_path = target.parent / fetch.native_install_record_name(name)
                record_tmp = target.parent / f"{part}record.json"
                try:
                    previous_record = record_path.read_bytes()
                except FileNotFoundError:
                    previous_record = None
                record_tmp.write_text(
                    json.dumps(record, indent=2) + "\n", encoding="utf-8"
                )
                try:
                    # The record first: a program installed without one would run unchecked.
                    os.replace(record_tmp, record_path)
                except OSError as e:
                    record_tmp.unlink(missing_ok=True)
                    raise RuntimeError(
                        f"could not write the {name} download record to {record_path}: "
                        f"{e}. Nothing was installed; try the download again."
                    ) from e
                try:
                    os.replace(tmp, target)
                except OSError as e:
                    _restore_record(record_path, previous_record, name)
                    raise RuntimeError(
                        f"could not put {name} at {target}: {e}. If GAIA is using it, "
                        "stop the answer in progress and try again."
                    ) from e
        finally:
            tmp.unlink(missing_ok=True)
    logger.info("%s %s installed at %s", name, info.version, target)
    return target
