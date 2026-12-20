"""Local build management must leave unrelated files alone."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import artifacts


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.base = self.root / ".build"
        self.cli = self.base / artifacts.CLI
        self.cli.parent.mkdir(parents=True, mode=0o700)
        self.program = self.root / "target/release/rattle-silicon"
        self.program.parent.mkdir(parents=True)
        (self.root / "target/CACHEDIR.TAG").write_bytes(
            b"Signature: 8a477f597d28d172789f06886806bc55\n")
        self.program.write_text("example")
        self.program.chmod(0o700)

    @patch.object(artifacts, "verify_installation")
    @patch("subprocess.check_output", return_value=b"arm64\n")
    def test_install_and_remove(self, lipo, verify):
        artifacts.install(self.root)
        artifacts.install(self.root)
        self.assertTrue(self.cli.samefile(self.program))
        self.assertEqual(verify.call_count, 2)
        extra = self.base / "unrelated"
        extra.write_text("keep")
        artifacts.clean(self.root)
        artifacts.clean(self.root)
        self.assertFalse(self.cli.is_symlink())
        self.assertEqual(extra.read_text(), "keep")

    @patch.object(artifacts, "verify_installation")
    @patch("subprocess.check_output", return_value=b"x86_64\n")
    def test_foreign_architecture(self, lipo, verify):
        with self.assertRaises(RuntimeError):
            artifacts.install(self.root)
        self.assertFalse(self.cli.is_symlink())

    def test_unrelated_file(self):
        self.cli.write_text("original")
        with self.assertRaises(RuntimeError):
            artifacts.clean(self.root)
        self.assertEqual(self.cli.read_text(), "original")

    def test_abort_on_incomplete_installation(self):
        self.cli.symlink_to(artifacts.TARGET)
        (self.base / "upstream").symlink_to(self.root)
        with self.assertRaises(RuntimeError):
            artifacts.clean(self.root)
        self.assertTrue(self.cli.is_symlink())
        self.assertTrue(self.program.is_file())

    def test_redirected_target(self):
        for name in ("target", "target/release", "target/release/rattle-silicon"):
            with self.subTest(redirect=name):
                path = self.root / name
                saved = self.root / "saved"
                path.rename(saved)
                path.symlink_to(saved)
                with self.assertRaises(RuntimeError):
                    artifacts.guard(self.root)
                with self.assertRaises(RuntimeError):
                    artifacts.clean(self.root)
                path.unlink()
                saved.rename(path)
                self.assertEqual(self.program.read_text(), "example")

    def test_unrecognized_cargo_directory(self):
        extra = self.root / "target/other"
        extra.write_text("keep")
        with self.assertRaises(RuntimeError):
            artifacts.clean(self.root)
        self.assertEqual(extra.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
