//! CLI for compiling a small, explicitly unproved subset of Rattle.
mod driver;
mod lower;

use std::env;
use std::ffi::OsString;
use std::path::Path;
use std::process::ExitCode;

const USAGE: &str = "\
Usage: rattle-silicon build INPUT.rt -o OUTPUT
       rattle-silicon --help | --version

Build a native macOS arm64 executable with AnTT and Apple Clang.
Only use trusted sources. This experimental compiler does not check proofs.";

fn run(args: &[OsString]) -> Result<(), String> {
    match args {
        [op] if op == "--help" || op == "-h" => println!("{USAGE}"),
        [op] if op == "--version" => println!("rattle-silicon {}", env!("CARGO_PKG_VERSION")),
        [op, input, output_flag, output] if op == "build" && output_flag == "-o" => {
            if !cfg!(all(target_os = "macos", target_arch = "aarch64")) {
                return Err("a native Apple silicon host is required".into());
            }
            // Both .build/bin/ and target/{release,debug}/ live two levels below
            // the project. A built tree can move without embedding its source path.
            let exe = env::current_exe().map_err(|e| format!("cannot locate compiler: {e}"))?;
            let root = exe.ancestors().nth(3).ok_or("cannot locate project root")?;
            driver::build(root, Path::new(input), Path::new(output))?;
        }
        _ => return Err(USAGE.into()),
    }
    Ok(())
}

fn main() -> ExitCode {
    match run(&env::args_os().skip(1).collect::<Vec<_>>()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("rattle-silicon: {error}");
            ExitCode::FAILURE
        }
    }
}
