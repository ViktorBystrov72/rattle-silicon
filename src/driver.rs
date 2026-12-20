//! Compile one snapshot. Publish only after the system linker succeeds.
use std::fs::{self, File, Metadata, OpenOptions, Permissions};
use std::io::{self, Read};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

type Result<T> = std::result::Result<T, String>;
const MAX_SOURCE: u64 = 256 * 1024;

fn open_regular(path: &Path) -> io::Result<(File, Metadata)> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let meta = file.metadata()?;
    if !meta.is_file() {
        return Err(io::Error::other("expected a regular file"));
    }
    Ok((file, meta))
}

fn read_source(input: &Path) -> Result<(String, Metadata)> {
    let (file, meta) = open_regular(input).map_err(|e| format!("cannot open input: {e}"))?;
    let mut source = String::new();
    file.take(MAX_SOURCE + 1)
        .read_to_string(&mut source)
        .map_err(|e| format!("cannot read UTF-8 input: {e}"))?;
    if source.len() as u64 > MAX_SOURCE || source.is_empty() || source.contains('\0') {
        return Err("expected 1 to 262144 bytes of UTF-8 source without NUL".into());
    }
    Ok((source, meta))
}

fn output_path(path: &Path) -> Result<PathBuf> {
    let name = path.file_name().ok_or("expected an output filename")?;
    // Path::file_name strips trailing slashes and dots. Never turn an
    // invalid directory-like argument into permission to replace a file.
    if !path
        .as_os_str()
        .as_encoded_bytes()
        .ends_with(name.as_encoded_bytes())
    {
        return Err("output must end in a file name".into());
    }
    let parent = path.parent().ok_or("missing output directory")?;
    let parent = if parent.as_os_str().is_empty() {
        Path::new(".")
    } else {
        parent
    };
    let dir = parent
        .canonicalize()
        .map_err(|e| format!("cannot resolve output directory: {e}"))?;
    Ok(dir.join(name))
}

fn destination(path: &Path, input: &Metadata) -> Result<Option<(u64, u64)>> {
    match fs::symlink_metadata(path) {
        Ok(info) => {
            if !info.is_file() {
                return Err("output must be a regular file or a new path".into());
            }
            let id = (info.dev(), info.ino());
            if id == (input.dev(), input.ino()) {
                return Err("input and output refer to the same file".into());
            }
            Ok(Some(id))
        }
        Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(err) => Err(format!("cannot inspect output: {err}")),
    }
}

// Confirm a thin, generic ARM64 executable, with a load command table inside
// the file. The operating system remains responsible for executable loading.
fn check_executable(path: &Path) -> Result<()> {
    let (mut file, meta) = open_regular(path).map_err(|e| format!("missing linker output: {e}"))?;
    let mut header = [0u8; 32];
    file.read_exact(&mut header)
        .map_err(|_| "truncated Mach-O header")?;
    let field = |i: usize| u32::from_le_bytes(header[i..i + 4].try_into().unwrap());
    if field(0) != 0xfeed_facf
        || field(4) != 0x0100_000c
        || field(8) & 0x00ff_ffff != 0
        || field(12) != 2
        || field(16) == 0
        || field(16) > field(20) / 8
        || u64::from(field(20)) + 32 > meta.len()
        || meta.mode() & 0o100 == 0
    {
        return Err("expected a native arm64 Mach-O executable".into());
    }
    Ok(())
}

fn tool(command: &mut Command, stage: &str, dir: &Path) -> Result<()> {
    let status = command
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("HOME", dir)
        .env("TMPDIR", dir)
        .current_dir(dir)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .status()
        .map_err(|e| format!("cannot run {stage}: {e}"))?;
    if !status.success() {
        return Err(format!("{stage} failed ({status})"));
    }
    Ok(())
}

pub fn build(root: &Path, input: &Path, output: &Path) -> Result<()> {
    compile(
        input,
        output,
        |dir| {
            tool(
                Command::new("/usr/bin/python3")
                    .args(["-E", "-s", "-B"])
                    .arg(root.join("scripts/check-syntax.py"))
                    .arg(dir.join("source.rt")),
                "AnTT syntax check",
                dir,
            )
        },
        crate::lower::lower,
        |dir| {
            tool(
                Command::new("/usr/bin/xcrun").args([
                    "clang",
                    "-arch",
                    "arm64",
                    "-x",
                    "ir",
                    "-Wno-override-module",
                    "program.ll",
                    "-o",
                    "linked",
                ]),
                "Apple Clang",
                dir,
            )
        },
    )
}

fn compile(
    input: &Path,
    output: &Path,
    check: impl FnOnce(&Path) -> Result<()>,
    lower: impl FnOnce(&str) -> Result<String>,
    link: impl FnOnce(&Path) -> Result<()>,
) -> Result<()> {
    let (source, meta) = read_source(input)?;
    let output = output_path(output)?;
    let previous = destination(&output, &meta)?;
    let scratch = tempfile::Builder::new()
        .prefix(".rattle-")
        .permissions(Permissions::from_mode(0o700))
        .tempdir_in(output.parent().ok_or("missing output directory")?)
        .map_err(|e| format!("cannot create private build directory: {e}"))?;
    let dir = scratch.path();
    let snapshot = dir.join("source.rt");
    fs::write(&snapshot, &source)
        .and_then(|_| fs::set_permissions(&snapshot, Permissions::from_mode(0o400)))
        .map_err(|e| format!("cannot snapshot input: {e}"))?;
    check(dir)?;
    let ir = lower(&source)?;
    fs::write(dir.join("program.ll"), ir).map_err(|e| format!("cannot write LLVM IR: {e}"))?;
    link(dir)?;
    let linked = dir.join("linked");
    check_executable(&linked)?;
    if previous != destination(&output, &meta)? {
        return Err("output changed during compilation".into());
    }
    fs::rename(linked, output).map_err(|e| format!("cannot publish executable: {e}"))
}

#[cfg(test)]
#[path = "driver_tests.rs"]
mod tests;
