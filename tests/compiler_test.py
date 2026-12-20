"""Black-box tests for the native driver, independent of Cargo and the caller's cwd."""

import os
from pathlib import Path
import resource
import signal
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify


class CompilerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rattle test ")
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        self.src = self.work / "example input.rt"
        self.out = self.work / "native output"

    def compile(self, text, success=True):
        source = text.encode("utf-8")
        self.src.write_bytes(source)
        # Neither the Cargo tree nor a user's PATH or network is needed here.
        verify.run([
            "/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)",
            verify.COMPILER, "build", self.src.name, "-o", self.out.name,
        ], self.work, {"PATH": verify.SYSTEM_PATH}, timeout=240, status=0 if success else 1)
        self.assertEqual(self.src.read_bytes(), source)
        self.assertEqual(list(self.work.glob(".rattle-*")), [])

    def test_native_control_flow(self):
        self.compile(r'''
            #![dialect(Rust)]
            fn noisy() -> bool { println!("rhs"); true }
            fn main() -> u8 {
                let a = false && noisy();
                let b = true || noisy();
                let high = 18446744073709551615u64;
                let mut i = 253u8;
                while i < 255u8 {
                    let p = if i == 253 { ("first", !a) } else { ("second", !b) };
                    println!("{} {}", p.0, p.1);
                    i = i + 1;
                }
                println!("%s %n \"\\ {{}}");
                if high > 9223372036854775807u64 && b && noisy() { i } else { 0 }
            }
        ''')
        self.assertEqual(verify.execute(self.out, 255),
                         b'first true\nsecond false\n%s %n "\\ {}\nrhs\n')

    def test_changed_program_replaces_output_only_on_success(self):
        self.compile("fn main() -> u8 { 38 + 4 }")
        self.assertEqual(verify.execute(self.out, 42), b"")
        old = self.out.read_bytes()
        for invalid in ("fn main() { let x = ; }", "fn main() -> u8 { true }",
                        "fn main() { while true {} }", 'fn main() { println!("hi"invalid); }'):
            with self.subTest(invalid=invalid):
                self.compile(invalid, success=False)
                self.assertEqual(self.out.read_bytes(), old)
        self.compile("fn main() -> u8 { 38 + 35 }")
        self.assertEqual(verify.execute(self.out, 73), b"")

    def test_checked_addition_traps(self):
        _, hard = resource.getrlimit(resource.RLIMIT_CORE)
        resource.setrlimit(resource.RLIMIT_CORE, (0, hard))
        for number in ("255u8", "18446744073709551615u64"):
            with self.subTest(number=number):
                self.compile(f"fn main() {{ let x = {number} + 1; }}")
                self.assertEqual(verify.execute(self.out, -signal.SIGTRAP), b"")

    def test_reject_aliases(self):
        source = b"fn main() -> u8 { 1 }"
        self.src.write_bytes(source)
        for link in (os.link, os.symlink):
            with self.subTest(kind=link.__name__):
                link(self.src, self.out)
                self.compile(source.decode(), success=False)
                self.assertTrue(self.out.samefile(self.src))
                self.out.unlink()


if __name__ == "__main__":
    unittest.main()
