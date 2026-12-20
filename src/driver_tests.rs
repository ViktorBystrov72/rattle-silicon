use super::*;
use std::os::unix::fs::symlink;

const SAMPLE: &str = "fn main() -> u8 { 42 }";

#[test]
fn syntax_failure_precedes_codegen_and_preserves_output() {
    let dir = tempfile::tempdir().unwrap();
    let src = dir.path().join("sample with spaces.rt");
    let out = dir.path().join("prior output");
    fs::write(&src, SAMPLE).unwrap();
    fs::write(&out, "old").unwrap();
    let result = compile(
        &src,
        &out,
        |tmp| {
            assert_eq!(fs::metadata(tmp).unwrap().mode() & 0o777, 0o700);
            let file = tmp.join("source.rt");
            assert_eq!(fs::read_to_string(&file).unwrap(), SAMPLE);
            assert_eq!(fs::metadata(file).unwrap().mode() & 0o777, 0o400);
            Err("refused by AnTT".into())
        },
        |_| panic!("lowering ran on rejected input"),
        |_| panic!("linker ran on rejected input"),
    );
    assert_eq!(result.unwrap_err(), "refused by AnTT");
    assert_eq!(fs::read_to_string(out).unwrap(), "old");
    assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 2);
}

#[test]
fn only_checked_source_is_lowered_and_only_valid_output_is_published() {
    let dir = tempfile::tempdir().unwrap();
    let src = dir.path().join("input.rt");
    let out = dir.path().join("out");
    fs::write(&out, "old").unwrap();
    for stage in ["lower", "link", "missing", "malformed", "symlink"] {
        fs::write(&src, SAMPLE).unwrap();
        let result = compile(
            &src,
            &out,
            |tmp| {
                assert_eq!(fs::read_to_string(tmp.join("source.rt")).unwrap(), SAMPLE);
                fs::write(&src, "substituted").unwrap();
                Ok(())
            },
            |text| {
                assert_eq!(text, SAMPLE);
                if stage == "lower" {
                    return Err("lowering failed".into());
                }
                Ok("module".into())
            },
            |tmp| {
                assert_ne!(stage, "lower");
                assert_eq!(
                    fs::read_to_string(tmp.join("program.ll")).unwrap(),
                    "module"
                );
                match stage {
                    "link" => return Err("link failed".into()),
                    "symlink" => symlink(&src, tmp.join("linked")).unwrap(),
                    "malformed" => fs::write(tmp.join("linked"), [0; 128]).unwrap(),
                    "missing" => {}
                    _ => unreachable!(),
                }
                Ok(())
            },
        );
        assert!(result.is_err(), "accepted {stage}");
        assert_eq!(fs::read_to_string(&out).unwrap(), "old");
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 2);
    }
}

#[test]
fn reject_aliases_and_invalid_paths_before_running_tools() {
    let dir = tempfile::tempdir().unwrap();
    let src = dir.path().join("in");
    let hard = dir.path().join("hard");
    let link = dir.path().join("soft");
    let out = dir.path().join("out");
    fs::write(&src, SAMPLE).unwrap();
    fs::hard_link(&src, &hard).unwrap();
    symlink(&src, &link).unwrap();
    let reject = |src: &Path, out: &Path| {
        let result = compile(
            src,
            out,
            |_| panic!("ran parser"),
            |_| panic!("ran lowering"),
            |_| panic!("ran linker"),
        );
        assert!(result.is_err());
    };
    for bad in [
        src.as_path(),
        &link,
        &hard,
        dir.path(),
        &dir.path().join("out/"),
    ] {
        reject(&src, bad);
    }
    reject(&link, &out);
    reject(dir.path(), &out);
    assert_eq!(fs::read_to_string(&src).unwrap(), SAMPLE);
    for text in [
        Vec::new(),
        vec![0xff],
        vec![0],
        vec![b'x'; MAX_SOURCE as usize + 1],
    ] {
        fs::write(&src, text).unwrap();
        reject(&src, &out);
    }
    assert!(!out.exists());
}

#[test]
fn check_the_arm64_header_and_executable_mode() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("linked");
    let fields = [0xfeed_facfu32, 0x0100_000c, 0, 2, 1, 8, 0, 0, 0, 8];
    let bytes: Vec<u8> = fields.iter().flat_map(|word| word.to_le_bytes()).collect();
    fs::write(&file, &bytes).unwrap();
    assert!(check_executable(&file).is_err());
    fs::set_permissions(&file, Permissions::from_mode(0o700)).unwrap();
    check_executable(&file).unwrap();
    for (offset, wrong) in [(0, 0), (4, 7), (8, 2), (12, 1), (16, 0), (20, 16)] {
        let mut bad = bytes.clone();
        bad[offset] = wrong;
        fs::write(&file, bad).unwrap();
        assert!(check_executable(&file).is_err());
    }
}
