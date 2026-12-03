export UV_PROJECT_ENVIRONMENT := env_var("HOME") + "/.cache/uv-venvs/session-recovery"
default:
    @just --list
dev:
    uv run session-recovery status
run:
    uv run session-recovery backup
test:
    uv run pytest
check:
    uv run ruff check .
    uv run ruff format --check .
fmt:
    uv run ruff format .
    uv run ruff check --fix .
build:
    nix build
