"""Exercise the installer without Rust, network access or a real build."""

import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import artifacts

if __package__:
    from . import bootstrap as b
else:
    import bootstrap as b


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parents[1] / ".build"
        base.mkdir(mode=0o700, exist_ok=True)
        b.directory(base)
        tmp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.base = self.root / ".build"
        self.archive = self.root / "fixture.tar.gz"
        self.grammar = self.base / "upstream" / b.GRAMMAR
        self.binary = self.base / "bin/antt"
        self.fixture()
        self.preflight = self.mock("preflight")
        self.download = self.mock("urllib.request.urlopen", side_effect=AssertionError)
        self.compile = self.mock("build", side_effect=self.fake_build)
        self.check = self.mock("smoke")

    def mock(self, name, **kwargs):
        item = patch(".".join([b.__name__, name]), **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def fixture(self, extra=None):
        files = dict.fromkeys(["LICENSE", "NOTICE", "antt/LICENSE", "antt/NOTICE.md",
                               "rattle/LICENSE", "rattle/NOTICE"], "notice")
        files.update({
            b.PROJECT: '{"mounts":{"syntax":"mounts/syntax","std":"../antt/lib"}}',
            "rattle/reference/mounts/syntax/antt-project.json": '{"mounts":{"extra":"../extra"}}',
            "rattle/reference/mounts/extra/antt-project.json": "{}",
            "rattle/reference/mounts/extra/src/Lib.antt": "extra",
            b.GRAMMAR: Path("../../../../compiler/syntax/specs/Grammar.antt"),
            "rattle/compiler/syntax/specs/Grammar.antt": "grammar",
            "rattle/antt/lib": Path("../../antt/lib"),
            "antt/lib/antt-project.json": "{}",
            "antt/lib/src/Lib.antt": "lib",
            "antt/crates/sample/src/main.rs": "build only",
        })
        files.update(extra or {})
        with tarfile.open(self.archive, "w:gz") as tar:
            for name, data in files.items():
                entry = tarfile.TarInfo(f"rattle-{b.REVISION}/{name}")
                if isinstance(data, Path):
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = str(data)
                    tar.addfile(entry)
                else:
                    entry.size = len(data)
                    tar.addfile(entry, io.BytesIO(data.encode()))
        checksum = patch.object(b, "SHA256", b.digest(self.archive))
        checksum.start()
        self.addCleanup(checksum.stop)

    @staticmethod
    def fake_build(source, work):
        binary = work / "binary"
        binary.write_bytes(b"fake binary")
        binary.chmod(0o700)
        return binary

    def install(self):
        b.bootstrap(self.root, self.archive)

    def test_local_archive_and_offline_reuse(self):
        before = self.archive.read_bytes()
        self.install()
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertTrue(self.grammar.is_symlink())
        self.assertEqual(self.grammar.read_text(), "grammar")
        upstream = self.base / "upstream"
        self.assertTrue((upstream / "rattle/reference/mounts/extra/src/Lib.antt").is_file())
        self.assertTrue((upstream / "rattle/antt/lib/src/Lib.antt").is_file())
        self.assertFalse((upstream / "antt/crates").exists())
        self.assertEqual(set(os.listdir(self.base)), {".antt", "upstream", "bin"})
        with patch.object(subprocess, "run", side_effect=AssertionError):
            b.verify_installation(self.root)
        b.bootstrap(self.root)
        self.compile.assert_called_once()
        self.assertEqual(self.check.call_count, 2)
        self.download.assert_not_called()

    def test_download_is_pinned(self):
        self.download.side_effect = None
        self.download.return_value = io.BytesIO(self.archive.read_bytes())
        b.bootstrap(self.root)
        self.assertEqual(self.download.call_args.args[0], b.URL)
        b.verify_installation(self.root)

    def test_late_collision_rolls_back_only_our_links(self):
        def collision(binary, work):
            (self.base / "upstream").write_text("keep")

        self.check.side_effect = collision
        with self.assertRaises(FileExistsError):
            self.install()
        self.assertEqual((self.base / "upstream").read_text(), "keep")
        self.assertFalse(os.path.lexists(self.binary))
        self.assertFalse((self.base / ".antt").exists())

    def test_bad_digest(self):
        self.archive.write_bytes(b"wrong")
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            self.install()
        self.compile.assert_not_called()
        self.assertEqual(os.listdir(self.base), [])

    def test_archive_size_limit(self):
        with patch.object(b, "MAX_ARCHIVE", 8), self.assertRaisesRegex(RuntimeError, "too large"):
            self.install()
        self.compile.assert_not_called()
        self.assertEqual(os.listdir(self.base), [])

    def test_unknown_installation_file_blocks_cleanup(self):
        self.install()
        extra = self.base / ".antt/other.txt"
        extra.write_text("keep")
        self.reject_modified()
        with self.assertRaisesRegex(RuntimeError, "Unexpected entry"):
            artifacts.clean(self.root)
        self.assertEqual(extra.read_text(), "keep")
        self.assertTrue(self.binary.exists())

    def test_escaping_archive(self):
        for name, data in [("../outside", "bad"), ("antt/lib/link", Path("../../../../outside"))]:
            with self.subTest(name=name):
                self.fixture({name: data})
                with self.assertRaises(RuntimeError):
                    self.install()
                self.assertEqual(os.listdir(self.base), [])
        self.compile.assert_not_called()

    def test_build_or_smoke_failure_does_not_publish(self):
        self.check.side_effect = RuntimeError("smoke failed")
        with self.assertRaisesRegex(RuntimeError, "smoke failed"):
            self.install()
        self.compile.side_effect = RuntimeError("build failed")
        with self.assertRaisesRegex(RuntimeError, "build failed"):
            self.install()
        self.assertEqual(os.listdir(self.base), [])

    def test_refuse_existing_directory(self):
        path = self.base / "upstream"
        path.mkdir(parents=True)
        (path / "mine").write_text("keep")
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertEqual((path / "mine").read_text(), "keep")
        self.compile.assert_not_called()

    def test_refuse_redirected_bin(self):
        self.base.mkdir()
        (self.base / "bin").symlink_to(self.root)
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertFalse(os.path.lexists(self.root / "antt"))
        self.compile.assert_not_called()

    def reject_modified(self):
        self.check.reset_mock()
        with self.assertRaises(RuntimeError):
            b.verify_installation(self.root)
        with self.assertRaises(RuntimeError):
            b.bootstrap(self.root)
        self.check.assert_not_called()
        self.compile.assert_called_once()
        self.download.assert_not_called()

    def test_modified_executable(self):
        self.install()
        self.binary.write_bytes(b"modified")
        self.reject_modified()
        self.assertEqual(self.binary.read_bytes(), b"modified")

    def test_modified_grammar(self):
        self.install()
        self.grammar.write_text("modified")
        self.reject_modified()
        self.assertEqual(self.grammar.read_text(), "modified")

    def test_retargeted_link(self):
        self.install()
        target = self.grammar.resolve()
        self.grammar.unlink()
        self.grammar.symlink_to(target)
        self.reject_modified()

    def test_wrong_version(self):
        self.install()
        record = self.base / ".antt/manifest.json"
        data = json.loads(record.read_text())
        data["revision"] = "old"
        record.write_text(json.dumps(data, sort_keys=True))
        self.reject_modified()


class ToolTests(unittest.TestCase):
    @patch.object(b.platform, "system", return_value="Darwin")
    @patch.object(b.platform, "machine", return_value="arm64")
    @patch.object(b, "output")
    @patch.object(b.urllib.request, "urlopen", side_effect=AssertionError)
    def test_preflight(self, download, output, machine, system):
        machine.return_value = "x86_64"
        with self.assertRaisesRegex(RuntimeError, "arm64"):
            b.bootstrap(None)
        output.assert_not_called()
        machine.return_value = "arm64"
        output.return_value = "1"
        with self.assertRaisesRegex(RuntimeError, "Rosetta"):
            b.bootstrap(None)
        output.side_effect = ["0", FileNotFoundError("xcrun")]
        with self.assertRaisesRegex(FileNotFoundError, "xcrun"):
            b.bootstrap(None)
        output.side_effect = None
        output.return_value = "0"
        with self.assertRaisesRegex(RuntimeError, "nightly"):
            b.bootstrap(None)
        download.assert_not_called()
        output.side_effect = lambda *args: (
            "release: 1.99.0-nightly\nhost: aarch64-apple-darwin" if "rustc" in args else "0")
        b.preflight()
        output.assert_any_call("rustup", "run", "nightly-2026-08-15", "rustc", "-vV")
        output.assert_any_call("rustup", "run", "nightly-2026-08-15", "cargo", "--version")

    @patch.object(subprocess, "run")
    def test_locked_release(self, run):
        work = Path("work")
        self.assertEqual(b.build(work / "source", work), work / "target/release/antt")
        self.assertEqual(run.call_args.args[0], [
            "rustup", "run", "nightly-2026-08-15", "cargo", "build",
            "--locked", "-p", "antt", "--release"])
        self.assertEqual(run.call_args.kwargs["cwd"], work / "source/antt")
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["CARGO_PROFILE_RELEASE_LTO"], "false")
        self.assertEqual(env["CARGO_PROFILE_RELEASE_CODEGEN_UNITS"], "16")
        self.assertEqual(env["CARGO_PROFILE_RELEASE_OVERFLOW_CHECKS"], "true")

    @patch.object(b, "output", return_value="Mach-O 64-bit executable x86_64")
    @patch.object(subprocess, "run")
    def test_wrong_architecture_never_runs(self, run, output):
        with self.assertRaisesRegex(RuntimeError, "Mach-O"):
            b.smoke(Path("antt"), None)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
