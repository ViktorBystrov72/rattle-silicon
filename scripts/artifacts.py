#!/usr/bin/env python3
"""Connect the local Cargo binary to AnTT and remove only known build products."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

from bootstrap import LINKS, directory, require, verify_installation

ROOT = Path(__file__).resolve().parents[1]
CLI = "bin/rattle-silicon"
TARGET = "../../target/release/rattle-silicon"


def guard(root):
    """Reject redirected Cargo output before any build or cleanup."""
    target = root / "target"
    if not os.path.lexists(target):
        return
    directory(target)
    for folder, dirs, files in os.walk(target, onerror=raise_error):
        for name in dirs:
            directory(Path(folder) / name)
        for name in files:
            entry = Path(folder) / name
            require(not entry.is_symlink() and entry.is_file(), "Unsafe Cargo output path")


def raise_error(error):
    raise error


def ready(root):
    guard(root)
    verify_installation(root)


def check_link(link):
    if os.path.lexists(link):
        require(link.is_symlink() and os.readlink(link) == TARGET,
                f"Refusing to replace an unrelated path: {link}")
        return True
    return False


def install(root):
    verify_installation(root)
    program = root / "target/release/rattle-silicon"
    directory(root / "target")
    directory(program.parent)
    require(not program.is_symlink() and program.is_file() and os.access(program, os.X_OK),
            "Missing executable from cargo build")
    arch = subprocess.check_output(["/usr/bin/lipo", "-archs", program])
    require(arch.strip() == b"arm64", "Expected a native arm64 compiler")
    link = root / ".build" / CLI
    if not check_link(link):
        link.symlink_to(TARGET)


def clean(root):
    guard(root)
    target = root / "target"
    if target.exists() and any(target.iterdir()):
        require(set(os.listdir(target)) <= {"CACHEDIR.TAG", ".rustc_info.json", "debug", "release"}
                and (target / "CACHEDIR.TAG").read_bytes().startswith(
                    b"Signature: 8a477f597d28d172789f06886806bc55\n"),
                "Refusing to clean an unrecognized Cargo directory")
    base = root / ".build"
    if not os.path.lexists(base):
        return
    directory(base)
    bin_dir = base / "bin"
    if os.path.lexists(bin_dir):
        directory(bin_dir)
    cli = base / CLI
    linked = check_link(cli)
    installed = any(os.path.lexists(base / name) for name in (".antt", *LINKS))
    if installed:
        verify_installation(root)
        for name in LINKS:
            (base / name).unlink()
        shutil.rmtree(base / ".antt")
    if linked:
        cli.unlink()
    for folder in (bin_dir, base):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


if __name__ == "__main__":
    actions = {"guard": guard, "ready": ready, "install": install, "clean": clean}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        sys.exit("usage: artifacts.py guard|ready|install|clean")
    try:
        actions[sys.argv[1]](ROOT)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(f"artifacts: {error}")
