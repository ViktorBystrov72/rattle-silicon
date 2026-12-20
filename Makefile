SHELL := /bin/sh
PYTHON := /usr/bin/python3 -E -s -B
RUST := rustup run nightly-2026-08-15
CARGO := $(RUST) cargo

.PHONY: help bootstrap compiler test verify clean lint

help:
	@printf '%s\n' 'make bootstrap   Build AnTT and the compiler on Apple silicon' \
	  'make test        Run compiler, bootstrap and syntax tests' \
	  'make verify      Compare both policy programs (set AGENT_CLEANUP)' \
	  'make clean       Remove local build products'

bootstrap:
	$(PYTHON) scripts/artifacts.py guard
	@set -eu; if [ -n "$${RATTLE_ARCHIVE:-}" ]; then \
	    $(PYTHON) scripts/bootstrap.py --archive "$$RATTLE_ARCHIVE"; \
	else \
	    $(PYTHON) scripts/bootstrap.py; \
	fi
	$(MAKE) compiler

compiler:
	$(PYTHON) scripts/artifacts.py ready
	$(CARGO) build --locked --release --target-dir target
	$(PYTHON) scripts/artifacts.py install

test: compiler
	$(CARGO) test --locked --target-dir target
	$(PYTHON) scripts/test_bootstrap.py
	$(PYTHON) scripts/test_artifacts.py
	$(PYTHON) scripts/test_syntax.py
	$(PYTHON) tests/acceptance_test.py
	$(PYTHON) tests/compiler_test.py

lint:
	$(PYTHON) scripts/artifacts.py guard
	$(CARGO) fmt --check
	$(CARGO) clippy --locked --target-dir target --all-targets -- -D warnings

verify: compiler
	@test -n "$$AGENT_CLEANUP" || { echo "Set AGENT_CLEANUP to the agent-cleanup checkout" >&2; exit 2; }
	$(PYTHON) scripts/verify.py "$$AGENT_CLEANUP"

clean:
	$(PYTHON) scripts/artifacts.py clean
	$(CARGO) clean --target-dir target
