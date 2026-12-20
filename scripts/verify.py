#!/usr/bin/env python3
"""Run native acceptance against a trusted, external agent-cleanup checkout.

Usage: python3 scripts/verify.py /absolute/path/to/agent-cleanup
Requires a built tree, Xcode command line tools and native Go with cgo.
Set ANTT_BUILT_ON to the known build chip when reporting a transferred tool.
Only the Go harness and its activation command decide policy parity.
"""

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".build"
COMPILER = BUILD / "bin/rattle-silicon"
WRAPPER = ROOT / "scripts/mac-wrapper.sh"
SYSTEM_PATH = "/usr/bin:/bin"
MATCH = b"Rattle enabled: 3232 decisions matched\n"
PROFILE = """(version 1)
(deny default)
(deny network*)
(deny file-write*)
(allow process-exec (literal (param "EXE")))
(allow file-read* file-map-executable
    (literal (param "EXE"))
    (subpath "/usr/lib")
    (subpath "/System/Library/Frameworks")
    (subpath "/System/Library/PrivateFrameworks"))
(allow file-read* (literal "/") (literal "/dev/null") (literal "/dev/urandom"))
(allow sysctl-read (sysctl-name-prefix "hw."))"""


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(args, cwd, env, timeout=30, status=0, limit=1024 * 1024, quiet=False):
    """Bound both pipes and stop the process group on timeout or excess output."""
    with subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=True) as child, selectors.DefaultSelector() as sel:
        output, errors = bytearray(), bytearray()
        sel.register(child.stdout, selectors.EVENT_READ, output)
        sel.register(child.stderr, selectors.EVENT_READ, errors)
        end = time.monotonic() + timeout
        tool = Path(args[0]).name
        try:
            while sel.get_map():
                events = sel.select(max(0, end - time.monotonic()))
                require(events and time.monotonic() < end, f"{tool} timed out")
                for key, _ in events:
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        sel.unregister(key.fd)
                    key.data.extend(chunk)
                    require(len(output) + len(errors) <= limit, f"{tool} exceeded output limit")
            child.wait(timeout=max(0, end - time.monotonic()))
        except BaseException:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                # Darwin can report EPERM for a group containing only zombies.
                if child.poll() is None:
                    child.kill()
            raise
        if child.returncode != status or (quiet and errors):
            detail = (errors or output)[-1500:].decode("utf-8", "replace").strip()
            raise RuntimeError(f"{tool} exited {child.returncode}, expected {status}: {detail}")
        return bytes(output)


def host():
    require(sys.platform == "darwin" and os.geteuid() != 0, "requires unprivileged macOS")
    def read(*args):
        return run(args, ROOT, {"PATH": SYSTEM_PATH}).decode().strip()

    arch = read("/usr/bin/uname", "-m")
    translated = read("/usr/sbin/sysctl", "-n", "sysctl.proc_translated")
    require(arch == platform.machine() == "arm64" and translated == "0",
            "requires native arm64 without Rosetta")
    chip = read("/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string")
    version = read("/usr/bin/sw_vers", "-productVersion")
    origin = os.environ.get("ANTT_BUILT_ON", "unspecified")
    require(origin == "unspecified" or re.fullmatch(r"Apple M[0-9]+(?: Pro| Max| Ultra)?", origin),
            "ANTT_BUILT_ON must be an Apple chip name")
    print(f"macOS {version}, {arch}, translated={translated}, host={chip}, "
          f"AnTT built on {origin}", flush=True)
    return chip


def private_env(work):
    return {"HOME": str(work), "TMPDIR": str(work), "PATH": SYSTEM_PATH}


def build(src, work):
    exe = work / "program"
    env = private_env(work)
    run([COMPILER, "build", src, "-o", exe], work, env, timeout=240)
    kind = run(["/usr/bin/file", "-b", exe], work, env)
    arch = run(["/usr/bin/lipo", "-archs", exe], work, env).strip()
    require(b"Mach-O 64-bit executable arm64" in kind and arch == b"arm64",
            "expected a thin arm64 Mach-O executable")
    return exe


def execute(exe, status=0):
    return run(["/usr/bin/sandbox-exec", "-D", f"EXE={exe}", "-p", PROFILE, exe],
               exe.parent, {}, timeout=5, status=status, limit=128 * 1024, quiet=True)


def wrapper(src):
    require(src.is_absolute() and src == Path.cwd() / "main.rt" and not src.is_symlink(),
            "expected main.rt in the harness directory")
    with tempfile.TemporaryDirectory(dir=src.parent) as tmp:
        out = execute(build(src, Path(tmp)))
        require(out.count(b"\n") == 352 and out.endswith(b"\n"), "expected 352 complete lines")
        sys.stdout.buffer.write(out)


def check_harness(log):
    # A skipped subtest and even a missing test can yield exit status zero.
    events = [json.loads(line) for line in log.splitlines()]
    require(not any(e.get("Action") in ("skip", "fail") for e in events),
            "Go harness skipped or failed")
    case = [e for e in events if e.get("Test") == "TestDecide/Rattle"]
    require([e["Action"] for e in case if e["Action"] in ("run", "pass")] == ["run", "pass"]
            and any(re.search(r"\bmatched 352 Go decisions\s*$", e.get("Output", ""))
                    for e in case), "missing Go confirmation of 352 decisions")


def go_environment(work):
    go = shutil.which("go")
    require(go is not None, "go is required on PATH")
    env = private_env(work)
    env.update(PATH=f"{Path(go).resolve().parent}:{SYSTEM_PATH}:/usr/sbin:/sbin",
               GOENV="off", GOWORK="off", GOTOOLCHAIN="local", CGO_ENABLED="1",
               GOFLAGS="-mod=readonly -modcacherw -buildvcs=false",
               GOCACHE=str(work / "cache"), GOPATH=str(work / "go"),
               RATTLE_MAC_WRAPPER=str(WRAPPER))
    # Use the module download cache as a read-only file proxy. The writable
    # module cache and the CLI's registry are both inside the temporary home.
    cache = Path(os.environ.get("GOMODCACHE", Path.home() / "go/pkg/mod"))
    proxy = cache / "cache/download"
    if proxy.is_absolute() and proxy.is_dir():
        env["GOPROXY"] = proxy.as_uri() + ",https://proxy.golang.org"
    return env


def check_policy(repo, work):
    policy_path = repo / "rattle/policy.rt"
    policy = policy_path.read_bytes()
    require(policy, "empty policy")
    env = go_environment(work)
    target = run(["go", "env", "GOOS", "GOARCH", "CGO_ENABLED"], repo, env)
    require(target.splitlines() == [b"darwin", b"arm64", b"1"], "requires native Go with cgo")
    log = run(["go", "test", "-json", "-count=1", "-timeout=5m",
               "-run", "^(TestDecide|TestCompareResults|TestOutputCheck)$", "./internal/policy"], repo, env, timeout=420)
    check_harness(log)
    cli = work / "agent-cleanup"
    run(["go", "build", "-o", cli, "./cmd/agent-cleanup"], repo, env, timeout=300)
    home = work / "profile"
    home.mkdir(mode=0o700)
    env = private_env(home)
    src = work / "policy.rt"
    source = run([cli, "rattle-source"], home, env, quiet=True)
    require(source.startswith(policy), "Go generated a different policy")
    src.write_bytes(source)
    exe = build(src, work)
    output = execute(exe)
    header = b"agent-cleanup/rattle/v1 " + hashlib.sha256(policy).hexdigest().encode() + b"\n"
    require(output.startswith(header) and output.count(b"\n") == 3233 and output.endswith(b"\n"),
            "wrong protocol, policy digest or decision count")
    run([cli, "init"], home, env)
    verdict = run([cli, "enable-rattle", exe], home, env, quiet=True)
    require(verdict == MATCH, "missing Go confirmation of 3232 decisions")
    require(policy_path.read_bytes() == policy, "policy changed during verification")


def verify(repo):
    require(repo.is_absolute() and (repo / "go.mod").is_file(), "expected absolute Go project path")
    require(os.access(COMPILER, os.X_OK), "build rattle-silicon first")
    chip = host()
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="verify-") as tmp:
        work = Path(tmp)
        for name, status in [("answer", 42), ("changed", 73)]:
            folder = work / name
            folder.mkdir()
            exe = build(ROOT / f"examples/{name}.rt", folder)
            require(execute(exe, status) == b"", f"unexpected output from {name}")
        check_policy(repo, work)
    print(f"PASS: .rt compiled on {chip}, native exits 42 and 73, "
          "352/352 and 3232/3232 Go decisions, v1 SHA-256 verified")


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--wrapper":
            wrapper(Path(sys.argv[2]))
        elif len(sys.argv) == 2:
            verify(Path(sys.argv[1]))
        else:
            sys.exit("usage: verify.py /absolute/path/to/agent-cleanup")
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"verification failed: {exc}")
