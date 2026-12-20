"""Native syntax tests. Optionally pass policy.rt and both harness files."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().with_name("check-syntax.py")
BUILD = SCRIPT.parents[1] / ".build"
CHECKER = runpy.run_path(str(SCRIPT))
GOOD = b"fn main() -> u8 { 42 }"
BAD = b"fn last() { if true { while false { let x = ; } } }"


class SyntaxTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(dir=BUILD)
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)

    def invoke(self, data, name="main.rt"):
        source = self.work / name
        source.write_bytes(data)
        result = subprocess.run(
            ["/usr/bin/python3", "-E", "-s", "-B", SCRIPT, source],
            cwd=self.work, capture_output=True, timeout=CHECKER["TIMEOUT"] + 30,
            env={"PATH": "/usr/bin:/bin", "ANTT_CACHE_DIR": str(self.work / "foreign")},
        )
        self.assertFalse((self.work / "foreign").exists())
        self.assertEqual(source.read_bytes(), data)
        self.assertEqual(result.stdout, b"")
        return result

    def accepted(self, data):
        result = self.invoke(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")

    def rejected(self, data, reason):
        result = self.invoke(data)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)

    def test_program(self):
        self.accepted(GOOD)

    def test_grammar(self):
        self.rejected(b"fn main( -> u8 { 42 }", b"invalid file")
        self.rejected(b"fn main() { let x = ; }", b"invalid body")
        self.rejected(GOOD + BAD, b"invalid body")
        self.rejected(BAD + GOOD, b"invalid body")
        self.rejected(b"fn main() { { fn f() { let x = ; } } }", b"invalid body")

    def test_source_limits(self):
        self.accepted((GOOD + b" //").ljust(256 * 1024, b"x"))
        self.rejected(b"\xff", b"utf-8")
        self.rejected(b"//\0", b"NUL")
        self.rejected(b" " * (256 * 1024 + 1), b"256 KiB")

    def test_isolation(self):
        prefix = b'// "] value = verdict []\r\nfn f() { let s = "/* } */"; }\n'
        with ThreadPoolExecutor(max_workers=2) as pool:
            good = pool.submit(self.invoke, prefix + GOOD, "one ' file.rt")
            bad = pool.submit(self.invoke, prefix + BAD, 'two " file.rt')
            self.assertEqual(good.result().returncode, 0, good.result().stderr)
            self.assertNotEqual(bad.result().returncode, 0)
            self.assertIn(b"invalid body", bad.result().stderr)

    def test_missing_installation(self):
        with self.assertRaises(RuntimeError):
            CHECKER["verify_installation"](self.work)

    def test_empty_response(self):
        with self.assertRaisesRegex(RuntimeError, "unexpected response"):
            CHECKER["evaluate"](Path("/usr/bin/true"), self.work)

    def test_unexpected_normal_form(self):
        CHECKER["verify_installation"](BUILD.parent)
        CHECKER["prepare"](self.work, BUILD / "upstream/rattle/reference", GOOD)
        (self.work / "src/Syntax.antt").write_text(
            'from Prim.Native.String use String\nabbrev value : String\n'
            'value = "syntax accepted!"\n', encoding="utf-8",
        )
        with self.assertRaisesRegex(RuntimeError, "unexpected response"):
            CHECKER["evaluate"](BUILD / "bin/antt", self.work)

    def test_timeout(self):
        CHECKER["verify_installation"](BUILD.parent)
        CHECKER["prepare"](self.work, BUILD / "upstream/rattle/reference", GOOD)
        with self.assertRaises(subprocess.TimeoutExpired):
            CHECKER["evaluate"](BUILD / "bin/antt", self.work, timeout=0)

    def test_last_body_in_each_input(self):
        for path in self.inputs:
            with self.subTest(source=path):
                data = path.read_bytes()
                self.accepted(data)
                before, brace, after = data.rpartition(b"}")
                self.assertTrue(brace)
                self.rejected(before + b"{ let x = ; }" + brace + after, b"invalid body")

    inputs = tuple(SCRIPT.parents[1] / "examples" / name
                   for name in ("answer.rt", "changed.rt"))


if __name__ == "__main__":
    if len(sys.argv) == 4 and all(arg.endswith(".rt") for arg in sys.argv[1:]):
        SyntaxTests.inputs = tuple(map(Path, sys.argv[1:]))
        del sys.argv[1:]
    unittest.main()
