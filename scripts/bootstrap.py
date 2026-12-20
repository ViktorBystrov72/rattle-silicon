#!/usr/bin/env python3
"""Build the pinned AnTT on native Apple Silicon with an existing Rust nightly.

Use --archive PATH for a local copy of the official codeload tarball. Cargo
may still need its locked dependencies on the first build. A repeat run
verifies the private installation and smoke-tests it without downloading.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

REVISION = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
SHA256 = "4e5d430bc3da0ac290af65d97899923e08cb2941e95258d198666c8b752446f0"
URL = "https://codeload.github.com/anthropics/rattle/tar.gz/" + REVISION
NIGHTLY = "nightly-2026-08-15"
MAX_ARCHIVE = 160 * 1024 * 1024
RUST = ["rustup", "run", NIGHTLY]
LINKS = {"bin/antt": "../.antt/antt", "upstream": ".antt/upstream"}
PROJECT = "rattle/reference/antt-project.json"
GRAMMAR = "rattle/reference/mounts/syntax/src/Grammar.antt"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def preflight():
    require(platform.system() == "Darwin" and platform.machine() == "arm64",
            "AnTT requires native macOS arm64")
    require(output("/usr/sbin/sysctl", "-n", "sysctl.proc_translated") == "0",
            "Rosetta is not supported")
    for tool in ("clang", "ar", "ld"):
        output("xcrun", "--find", tool)
    output("xcrun", "--sdk", "macosx", "--show-sdk-path")
    output("file", "--version")
    # rustup run without --install never installs a missing toolchain.
    version = output(*RUST, "rustc", "-vV")
    require("host: aarch64-apple-darwin" in version.splitlines()
            and "-nightly" in version, "Expected native Rust " + NIGHTLY)
    output(*RUST, "cargo", "--version")


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def extract(work, archive):
    # Verify the private snapshot, not a pathname that may change before use.
    snapshot = work / "source.tar.gz"
    stream = archive.open("rb") if archive is not None else urllib.request.urlopen(URL, timeout=60)
    with stream, snapshot.open("xb") as dst:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            require(dst.tell() + len(block) <= MAX_ARCHIVE, "Rattle archive too large")
            dst.write(block)
    require(digest(snapshot) == SHA256, "Unexpected Rattle archive SHA-256")

    source = work / "source"
    source.mkdir()
    links = []
    with tarfile.open(snapshot, "r|gz") as tar:
        for member in tar:
            path = Path(member.name)
            require(path.parts and path.parts[0] == "rattle-" + REVISION
                    and ".." not in path.parts, "Unexpected archive path")
            name = Path(*path.parts[1:])
            if member.isdir() or not str(name).startswith((
                "LICENSE", "NOTICE", "antt/Cargo.", "antt/rust-toolchain.toml",
                "antt/LICENSE", "antt/NOTICE", "antt/crates/", "antt/kernels/",
                "antt/tools/agda2antt/", "antt/lib/", "antt/third_party/",
                "rattle/LICENSE", "rattle/NOTICE", "rattle/antt/lib",
                "rattle/reference/antt-project.json", "rattle/reference/mounts/",
                "rattle/compiler/base/specs/", "rattle/compiler/body/specs/",
                "rattle/compiler/syntax/specs/", "rattle/compiler/lemmas/src/",
                "rattle/compiler/lemmas/std/specs/", "rattle/library/core/specs/",
                "rattle/logic/triples/src/", "rattle/logic/semantics/",
                "rattle/logic/guarantees/typecheck/",
                "rattle/third_party/",
            )):
                continue
            dest = source / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if member.issym():
                target = Path(member.linkname)
                require(not target.is_absolute()
                        and (dest.parent / target).resolve().is_relative_to(source),
                        "Unsafe archive symlink")
                links.append((dest, target))
            else:
                require(member.isfile(), "Unsupported archive entry")
                with tar.extractfile(member) as data, dest.open("xb") as dst:
                    shutil.copyfileobj(data, dst)
    # No archive write can traverse a symlink.
    for dest, target in links:
        dest.symlink_to(target)
    for dest, _ in links:
        require(dest.resolve().is_relative_to(source), "Escaping archive link")
    return source


def runtime(source, upstream):
    """Keep the reference mounts and their link targets, not the build tree."""
    def include(path):
        dest = upstream / path.relative_to(source)
        if dest.is_symlink() or dest.exists():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink():
            target = path.readlink()
            dest.symlink_to(target)
            include(Path(os.path.normpath(path.parent / target)))
        elif path.is_dir():
            dest.mkdir()
            for child in path.iterdir():
                if child.is_dir() or child.suffix == ".antt" or child.name == "antt-project.json":
                    include(child)
        else:
            shutil.copyfile(path, dest)

    for name in ("LICENSE", "NOTICE", "antt/LICENSE", "antt/NOTICE.md",
                 "rattle/LICENSE", "rattle/NOTICE", PROJECT):
        include(source / name)
    lib = source / "rattle/antt/lib"
    (upstream / "rattle/antt").mkdir()
    (upstream / "rattle/antt/lib").symlink_to(lib.readlink())
    pending = [source / PROJECT]
    seen = set()
    while pending:
        project = pending.pop()
        if project in seen:
            continue
        seen.add(project)
        include(project)
        for mount in json.loads(project.read_text()).get("mounts", {}).values():
            path = (project.parent / mount).resolve(strict=True)
            require(path.is_relative_to(source), "Invalid project mount")
            include(path / "src")
            pending.append(path / "antt-project.json")
    # AnTT also links code from its third_party tree into the executable.
    packages = [p for p in (source / "antt/third_party").glob("*") if p.is_dir()]
    packages.extend(source / p.relative_to(upstream)
                    for p in (upstream / "rattle/third_party").glob("*"))
    for package in packages:
        for path in package.iterdir():
            if path.name.startswith(("LICENSE", "COPYING", "NOTICE", "COPYRIGHT", "AUTHORS")):
                include(path)
    require((upstream / GRAMMAR).is_file(), "Missing Rattle grammar")


def build(source, work):
    target = work / "target"
    env = dict(os.environ, CARGO_TARGET_DIR=str(target),
               CARGO_PROFILE_RELEASE_LTO="false",
               CARGO_PROFILE_RELEASE_CODEGEN_UNITS="16",
               CARGO_PROFILE_RELEASE_OVERFLOW_CHECKS="true")
    subprocess.run([*RUST, "cargo", "build", "--locked", "-p", "antt", "--release"],
                   cwd=source / "antt", env=env, check=True)
    return target / "release/antt"


def smoke(binary, work):
    require(output("file", "-b", binary).startswith("Mach-O 64-bit executable arm64"),
            "Expected a native arm64 Mach-O executable")
    (work / "antt-project.json").write_text('{"name":"Smoke"}')
    src = work / "src"
    src.mkdir()
    for expected, body in [(0, "data Unit : Type 0 where\n  unit : Unit\n"),
                           (1, "bad : UnknownType\nbad = missing\n")]:
        (src / "Lib.antt").write_text(body)
        result = subprocess.run([binary, "check", "--no-cache", "src"], cwd=work, timeout=60,
                                env={"PATH": "/usr/bin:/bin", "HOME": str(work),
                                     "TMPDIR": str(work)},
                                capture_output=True, text=True)
        require(result.returncode == expected,
                f"AnTT smoke test failed (exit {result.returncode}): {result.stderr}")


def directory(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o022, f"Unsafe directory: {path}")


def manifest(install):
    directory(install)
    require(not install.stat().st_mode & 0o077, "AnTT installation must be private")
    require(set(os.listdir(install)) <= {"antt", "upstream", "manifest.json"},
            "Unexpected entry in AnTT installation")
    binary = install / "antt"
    require(stat.S_ISREG(binary.lstat().st_mode) and os.access(binary, os.X_OK),
            "Missing AnTT executable")
    upstream = install / "upstream"
    directory(upstream)
    files = {}

    def scan(folder, prefix):
        with os.scandir(folder) as entries:
            for entry in entries:
                name = prefix + entry.name
                if entry.is_symlink():
                    files[name] = "link:" + os.readlink(entry.path)
                elif entry.is_dir(follow_symlinks=False):
                    files[name] = "directory"
                    scan(entry.path, name + "/")
                else:
                    require(entry.is_file(follow_symlinks=False), "Invalid upstream file")
                    files[name] = digest(Path(entry.path))

    scan(upstream, "")
    require(PROJECT in files and GRAMMAR in files, "Incomplete Rattle installation")
    return {"revision": REVISION, "archive": SHA256, "toolchain": NIGHTLY,
            "antt": digest(binary), "upstream": files}


def verify_installation(root):
    """Check both public paths and all installed bytes without running tools."""
    build_dir = root / ".build"
    install = build_dir / ".antt"
    try:
        directory(build_dir)
        directory(build_dir / "bin")
        for name, target in LINKS.items():
            require(os.readlink(build_dir / name) == target, "Unexpected AnTT link")
        actual = manifest(install)
        record = install / "manifest.json"
        require(stat.S_ISREG(record.lstat().st_mode)
                and record.read_text() == json.dumps(actual, sort_keys=True),
                "AnTT installation failed integrity verification")
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Cannot verify AnTT installation: {exc}") from exc


def bootstrap(root, archive=None):
    preflight()
    base = root / ".build"
    base.mkdir(mode=0o700, exist_ok=True)
    directory(base)
    install = base / ".antt"
    if os.path.lexists(base / "bin"):
        directory(base / "bin")
    if any(os.path.lexists(base / name) for name in (".antt", *LINKS)):
        verify_installation(root)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            smoke(install / "antt", Path(tmp))
        return

    with tempfile.TemporaryDirectory(dir=base) as tmp:
        work = Path(tmp)
        source = extract(work, archive)
        candidate = work / "install"
        candidate.mkdir(mode=0o700)
        runtime(source, candidate / "upstream")
        binary = candidate / "antt"
        shutil.copy(build(source, work), binary)
        record = manifest(candidate)
        smoke(binary, work)
        require(record == manifest(candidate), "AnTT installation changed during smoke test")
        (candidate / "manifest.json").write_text(json.dumps(record, sort_keys=True))
        (base / "bin").mkdir(mode=0o700, exist_ok=True)
        directory(base / "bin")
        # Both links become live at the same rename. Never replace existing paths.
        created = []
        try:
            for name, target in LINKS.items():
                link = base / name
                link.symlink_to(target)
                created.append(link)
            require(not os.path.lexists(install), "AnTT installation already exists")
            candidate.rename(install)
        except BaseException:
            for link in created:
                link.unlink()
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="local pinned Rattle tar.gz")
    try:
        bootstrap(Path(__file__).resolve().parents[1], parser.parse_args().archive)
    except (RuntimeError, OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        sys.exit(f"bootstrap: {error}")
