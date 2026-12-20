"""Run with python3 -B tests/acceptance_test.py on native macOS."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify


class AcceptanceTests(unittest.TestCase):
    def test_requires_completed_go_subtest_and_exact_count(self):
        def report(action, message):
            return b"\n".join(json.dumps({
                "Test": "TestDecide/Rattle", "Action": kind, "Output": text
            }).encode() for kind, text in [
                ("run", ""), ("output", message), (action, "")
            ])

        matched = "    policy_test.go:113: matched 352 Go decisions\n"
        verify.check_harness(report("pass", matched))
        for log in (b"", report("skip", matched), report("fail", matched),
                    report("pass", "matched 351 Go decisions"),
                    report("pass", "unmatched 352 Go decisions"),
                    report("pass", "vector 7: Rattle false, Go true")):
            with self.subTest(log=log), self.assertRaises(RuntimeError):
                verify.check_harness(log)

    def test_wrong_host(self):
        with mock.patch.object(verify.sys, "platform", "other"), self.assertRaises(RuntimeError):
            verify.host()

    def test_wrapper_rejects_relative_paths_with_minimal_environment(self):
        result = subprocess.run([verify.WRAPPER, "main.rt"], env={"PATH": "/usr/bin:/bin"},
                                capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")

    def test_private_go_environment(self):
        with mock.patch.dict(os.environ, {"GOFLAGS": "-exec=other", "GH_TOKEN": "unused"}), \
                mock.patch.object(verify.shutil, "which", return_value="/bin/go"):
            env = verify.go_environment(verify.BUILD)
        self.assertEqual(env["HOME"], str(verify.BUILD))
        self.assertEqual(env["GOTOOLCHAIN"], "local")
        self.assertNotIn("GH_TOKEN", env)
        self.assertNotIn("-exec", env["GOFLAGS"])

    def sandbox(self, exe, *args, **options):
        return verify.run(["/usr/bin/sandbox-exec", "-D", f"EXE={exe}",
                           "-p", verify.PROFILE, exe, *args], verify.ROOT, {}, **options)

    def test_timeout_status_and_output_limits(self):
        self.assertEqual(self.sandbox("/bin/echo", "probe"), b"probe\n")
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self.sandbox("/bin/sleep", "3", timeout=0.2)
        with self.assertRaisesRegex(RuntimeError, "output limit"):
            self.sandbox("/bin/echo", "too much", limit=3)
        with self.assertRaisesRegex(RuntimeError, "expected 42"):
            self.sandbox("/bin/echo", status=42)

    def test_sandbox_denies_read_and_write(self):
        verify.BUILD.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=verify.BUILD) as tmp:
            path = Path(tmp) / "fixture"
            path.write_bytes(b"private")
            with self.assertRaises(RuntimeError):
                self.sandbox("/bin/cat", path)
            with self.assertRaises(RuntimeError):
                self.sandbox("/usr/bin/touch", path.with_name("new"))
            self.assertFalse(path.with_name("new").exists())


if __name__ == "__main__":
    unittest.main()
