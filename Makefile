# SPDX-License-Identifier: GPL-3.0-or-later
# Written by `make adopt` of llm_vibecoding_standard. Bare `make` prints help.
.DEFAULT_GOAL := help
# The standard's settings (prose width, a fork's skip list, ...) live in standard.toml.
include standard.mk

.PHONY: help test test-nogui guard cites compile sinktap
help: ## list targets (default; builds nothing)
	@grep -hE '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | \
		awk '{ printf "  %-12s %s\n", substr($$0, 1, index($$0, ":") - 1), substr($$0, index($$0, " ## ") + 4) }'

test: guard compile ## the whole suite, the headless-sway test included (needs sway, wev, xkbcli)
	python -I -m unittest discover -s tests -t . -v

test-nogui: guard compile ## the suite without the headless-sway test
	BENCH_KIT_NO_GUI=1 python -I -m unittest discover -s tests -t . -v

guard: cites ## fail on any kill by name (pkill, killall, kill $(pgrep ...)) in code
	python -I tools/no_kill_by_name.py bench_kit tools tests

cites: ## every verdict in the journal names its file, quoted lines are in it (C-12; also part of docs-check)
	@python -I tools/cites.py

docs-check: cites

compile: ## every module compiles
	python -I -m compileall -q bench_kit tools tests

sinktap: ## build the sinktap probe (cargo, offline, its own Cargo.lock; D-012)
	cargo build --release --offline --manifest-path bench_kit/probes/sinktap/Cargo.toml
