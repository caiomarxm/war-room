# `wr` — War Room CLI

Local SQLite + FTS5 war-room CLI for AI agent workflows. Built with SQLModel, Pydantic v2, and stdlib `argparse`.

## Install

### Editable install onto PATH (recommended)

```bash
uv tool install --force -e /path/to/repos/war-room
command -v wr
wr --help
```

### Home Repo shim

```bash
# bin/wr
exec uv run --project /path/to/repos/war-room python -m wr.cli.app "$@"
```

## Quick start

```bash
wr init my-project --destination "Ship v1"
wr phase set -r my-project --phase design --goal "Lock architecture"
wr ticket add -r my-project --title "Research storage" --type research --question "SQLite WAL or JSONL?"
wr ready -r my-project
wr resume -r my-project --json
```

Run `wr --help` or `wr <command> --help` for full usage and examples.

## Development

```bash
make install
make format
make check
make coverage
```
