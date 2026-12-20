# Rattle Silicon

[![Native tests](https://github.com/ViktorBystrov72/rattle-silicon/actions/workflows/ci.yml/badge.svg)](https://github.com/ViktorBystrov72/rattle-silicon/actions/workflows/ci.yml)
[![Tested on Apple M3 Pro and M5 Max](https://img.shields.io/badge/tested_on-M3_Pro_%C2%B7_M5_Max-2563eb)](#native-tests)

Compile a single `.rt` file into a native macOS arm64 executable. This
experimental compiler supports a small subset of the Rust dialect of
[Anthropic's Rattle](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle).
It builds AnTT from source on your Mac and uses Apple Clang to generate
machine code.

This is an independent project. It does not check proofs or provide the
safety guarantees of the verified Rattle backend. Use trusted inputs only.

## Build and run

Use an Apple silicon Mac, a native arm64 shell and a regular user account.
Install Apple's Command Line Tools (`xcode-select --install`) and
[rustup](https://rustup.rs/). The build uses Make and `/usr/bin/python3`
(Python 3.9 or later).

```sh
git clone https://github.com/ViktorBystrov72/rattle-silicon.git
cd rattle-silicon
rustup toolchain install nightly-2026-08-15 --profile minimal
make bootstrap
.build/bin/rattle-silicon build examples/answer.rt -o .build/answer
.build/answer
echo $?
```

The [example](examples/answer.rt) returns **42** as the process exit status.
It prints nothing. Try [changed.rt](examples/changed.rt) for an exit status of 73.
In a shell with `set -e`, use `.build/answer || echo $?` instead.

The first build downloads the pinned upstream source archive and locked
Cargo dependencies. [The bootstrap script](scripts/bootstrap.py) checks the
archive's SHA-256 before extraction. To supply the same archive locally, run
`RATTLE_ARCHIVE=/absolute/path/to/rattle.tar.gz make bootstrap`.

Keep the checkout and its build directories together. You can invoke the
compiler by absolute path from another directory without Cargo or network
access. The generated executable runs independently. Choose a dedicated
output path. A successful build replaces an existing regular file there.

## What compiles

- A single UTF-8 file of up to 256 KiB, optionally beginning with
  `#![dialect(Rust)]`. Define `fn main()` or `fn main() -> u8`.
- Functions with tail expressions, calls, `let`, `let mut`, assignment,
  blocks and `if` expressions.
- `u8`, `u64`, `bool`, static strings and `(&'static str, bool)` pairs.
  Unsuffixed integers default to `u64` without a numeric context.
- Comparisons, `!`, short-circuit `&&` and `||`. Unsigned addition traps
  on overflow.
- `while i < LIMIT` with a fresh mutable integer counter initialized by a
  literal, a literal bound and a single final update `i = i + 1;`.
- `println!("literal")` and `println!("{} {}", text, flag)`.

The compiler checks a snapshot of the input against the upstream file and
function body grammars using [AnTT](antt/Syntax.antt). It then parses the
same bytes with `syn`, checks the subset's types and emits [LLVM IR](src/lower.rs).
Apple Clang and the system linker produce a thin arm64 Mach-O executable.
A failed check or link leaves the previous output in place.

The project does not implement the full standard library, contracts,
borrowing, general Rust macros, self-hosting or iOS targets. The local
manifest detects changes to the installed AnTT binary and grammar.
It assumes a trusted checkout and user account.

## Native tests

```sh
make test
rustup component add --toolchain nightly-2026-08-15 rustfmt clippy
make lint
```

For the policy comparison, install native Go 1.25 or later with cgo
and use a trusted [agent-cleanup](https://github.com/ViktorBystrov72/agent-cleanup)
checkout. The following commands reproduce the tested revision.

```sh
git clone https://github.com/ViktorBystrov72/agent-cleanup.git ../agent-cleanup
git -C ../agent-cleanup checkout --detach 4477858bd8e85021c08a49a4cdbdd0e4d8efb26c
AGENT_CLEANUP="$(cd ../agent-cleanup && pwd -P)" make verify
```

[The verifier](scripts/verify.py) runs the compiled programs under
`sandbox-exec`. It compares the unchanged policy with Go on 352 boundary
cases and all 3,232 normalized inputs. It also checks the protocol version
and policy digest. A skipped comparison fails the run. Verification uses
a temporary home and never runs a cleanup.

| Mac | macOS | Example exits | Boundary cases | Normalized inputs |
| --- | --- | --- | --- | --- |
| M3 Pro | 27.0.1 | 42, 73 | 352/352 | 3,232/3,232 |
| M5 Max | 26.6.2 | 42, 73 | 352/352 | 3,232/3,232 |

Each Mac built AnTT and the compiler from source, then compiled and ran
both examples and both policy programs locally without Rosetta.
These results cover the listed configurations and inputs.

## Cleanup

`make clean` removes the local AnTT installation, compiler link and Cargo
build products. Keep personal files outside `target/`. Remove any output
programs you created separately, such as `.build/answer`. Shared Cargo
and rustup caches stay in place.

## License

[Apache-2.0](LICENSE). See [NOTICE](NOTICE) for upstream attribution.
