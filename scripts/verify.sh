#!/usr/bin/env bash
# The one gate: Python lint, format, types and tests, then web lint, typecheck, unit tests and build.
# Runs on macOS and Linux. Exits non-zero on the first failure. CI job `verify` runs exactly this.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$PWD"

step() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }

step "python: sync"
uv sync --frozen --quiet

step "python: ruff check"
uv run --frozen ruff check .

step "python: ruff format --check"
uv run --frozen ruff format --check .

step "python: pyright"
uv run --frozen pyright

step "python: pytest"
uv run --frozen pytest

cd "$ROOT/web"

step "web: install"
pnpm install --frozen-lockfile --silent

step "web: lint (biome)"
pnpm run --silent lint

step "web: typecheck"
pnpm run --silent typecheck

step "web: unit tests (vitest)"
pnpm run --silent test

step "web: build"
pnpm run --silent build

printf '\n\033[1;32mverify: all checks passed\033[0m\n'
