#!/usr/bin/env python3
"""Check one Rattle source with the pinned AnTT grammar. No type checking."""

import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from bootstrap import REVISION, verify_installation

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 256 * 1024
TIMEOUT = 180


def read_source(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise RuntimeError("expected a regular source file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise RuntimeError("source exceeds 256 KiB")
    if b"\0" in data:
        raise RuntimeError("NUL byte in source")
    data.decode("utf-8")
    return data


def byte_list(data):
    # Bound list nesting like Rattle's stage 0. Only decimal bytes enter AnTT.
    chunks = [
        "[ " + ", ".join(map(str, data[i:i + 64])) + " ]"
        for i in range(0, len(data), 64)
    ]
    return "[ " + ",\n  ".join(chunks) + " ]" if chunks else "[]"


def prepare(work, reference, data):
    project = json.loads((reference / "antt-project.json").read_text(encoding="utf-8"))
    project["name"] = "SyntaxCheck"
    project["mounts"] = {
        name: str(reference / path) for name, path in project["mounts"].items()
    }
    (work / "antt-project.json").write_text(json.dumps(project), encoding="utf-8")
    src = work / "src"
    src.mkdir()
    (src / "Lib.antt").write_text("pub mod Syntax\n", encoding="utf-8")
    template = (ROOT / "antt/Syntax.antt").read_text(encoding="utf-8")
    (src / "Syntax.antt").write_text(
        template + "\nabbrev value : String\nvalue = verdict " + byte_list(data) + "\n",
        encoding="utf-8",
    )


def evaluate(binary, work, timeout=TIMEOUT):
    result = subprocess.run(
        [binary, "nf", "--no-cache", "--step-limit", "10000000000", "--memory-limit", "12GiB",
         "src/Syntax.antt", "value"],
        cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
        env={"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work),
             "ANTT_CACHE_DIR": str(work / ("cache-" + REVISION))},
    )
    if result.returncode:
        detail = result.stderr[:2048].decode("utf-8", "replace").strip()
        raise RuntimeError(f"AnTT failed (exit {result.returncode}) {detail}")
    if result.stdout in (b'"invalid file"\n', b'"invalid body or unsupported syntax"\n'):
        raise RuntimeError(result.stdout.decode().strip())
    if result.stdout != b'"syntax accepted"\n':
        raise RuntimeError("unexpected response from AnTT")


def check(path):
    data = read_source(path)
    verify_installation(ROOT)
    build = ROOT / ".build"
    # The driver supplies a private TMPDIR. The installation can be read-only.
    with tempfile.TemporaryDirectory(prefix="syntax-") as folder:
        work = Path(folder)
        prepare(work, build / "upstream/rattle/reference", data)
        evaluate(build / "bin/antt", work)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: check-syntax.py FILE.rt")
    try:
        check(Path(sys.argv[1]))
    except subprocess.TimeoutExpired:
        sys.exit(f"syntax check timed out after {TIMEOUT} seconds")
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        sys.exit(f"syntax check failed: {error}")
