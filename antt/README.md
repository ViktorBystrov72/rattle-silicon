# Rattle syntax check

After bootstrap, run `/usr/bin/python3 -E -s -B scripts/check-syntax.py FILE.rt`.
Use a private, regular UTF-8 file of at most 256 KiB with no NUL bytes.
Success is silent. A nonzero exit with diagnostics on stderr must stop the build.

The checker verifies the installation, then creates a private AnTT project
using the reference project's mounts and native extensions. It passes the
original bytes as lists of decimal numbers. AnTT joins the lists, runs
`Grammar.file`, and checks each function with `Grammar.body`. This parses
nested blocks too. Nested function definitions are unsupported
because the grammar leaves their text unparsed. Macro arguments remain
token groups. The checker does not expand macros or check types.

Each invocation runs `antt nf --no-cache` with a 180-second timeout.
The pinned AnTT build cannot identify its executable through `/proc/self/exe`
on macOS. No shared cache or interface files are used. Only exit status zero
and the exact normal form `"syntax accepted"` followed by one LF pass.

Run `/usr/bin/python3 -E -s -B scripts/test_syntax.py` for local tests.
Append the paths to `policy.rt` and both generated `main.rt` files to test
the external cases and their variants with invalid nested blocks.
