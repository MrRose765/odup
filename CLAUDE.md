# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**odup** is a CLI tool for local Odoo database lifecycle management. It helps R&D engineers:
- Create fresh Odoo databases from any supported version
- Run database upgrades with test validation
- Start/debug Odoo instances
- Pull and update local git checkouts of odoo/enterprise/industry modules

The tool is built with **Typer** (CLI framework) and uses **psycopg2** for database operations. It's designed to work with the strict directory structure: `~/src/odoo/<version>/`, `~/src/enterprise/<version>/`, `~/src/industry/<version>/`.

## Architecture Overview

### Layered Design

**CLI Layer (`cli.py`)**
- Typer command definitions and argument parsing
- Uses `allow_extra_args` and `ignore_unknown_options` to forward arbitrary flags to `odoo-bin`
- All commands delegate to workflows; handles error routing and exit codes
- Custom logging with colored output (via `LevelColorFormatter`)

**Workflow Layer (`workflows.py`)**
- High-level orchestration of multi-step operations
- Workflows: `createdb`, `upgrade`, `start`, `clean`, `env_add`, `env_rem`, `env_pull`
- Returns `WorkflowOutcome` with exit code and optional error message
- Handles test marker tracking via `ir_module_module.latest_version` queries
- `env_pull_workflow` supports pulling upgrade repos alongside Odoo versions

**Infrastructure Modules**
- `environment.py`: Locates and validates Odoo installations (checks venv, odoo-bin, addon paths)
- `sources.py`: Iterates source/upgrade repositories on disk and drives `env pull` rebases
- `version_config.py`: Central config for source/upgrade repo names, per-version Python fallbacks, and pre/post pip installs
- `versioning.py`: Parses version strings into normalized forms (master, saas-X.Y, X.0)
- `database.py`: PostgreSQL operations (drop, clone, metadata markers)
- `git.py`: Git operations (pull, stash, branch detection) used by `env pull`
- `error.py`: Exception hierarchy rooted in `OdupError` for expected failures

### Workflow Model

Each workflow:
1. Validates environment (paths, versions, database state)
2. Runs Odoo via `run_odoo_command()` with appropriate arguments
3. Returns exit code and error details

**Key pattern**: The `upgrade-path` is dynamically constructed to include both `upgrade-util` and `upgrade` module folders. Test tags like `upgrade.test_prepare` and `upgrade.test_check` validate upgrade mechanics.

### Environment Assumptions

- **PostgreSQL user**: `odoo` (hardcoded in psycopg2 connections)
- **Odoo directory structure**:
  ```
  ~/src/odoo/<version>/
    ├── odoo-bin
    ├── addons/
    └── .venv/bin/python
  ```
- **Upgrade repositories** (flat structure, no versioning):
  ```
  ~/src/upgrade-util/
  ~/src/upgrade/
  ~/src/upgrade-specific/
  ```
- **Addon discovery order** (highest priority first): odoo → enterprise → industry
- **Version normalization**: "19.2" → "saas-19.2", "20" → "20.0", "master" → "master"

### Source Repository Model

The `environment.py` module manages two categories of repositories:

**Odoo Repositories** (version-specific): `odoo`, `enterprise`, `industry`
- Discovered under `~/src/<repo>/<version>/` (e.g., `~/src/odoo/16.0/`)
- Can be filtered by version (e.g., `odup env pull 16.0` pulls only 16.0 versions)
- Included by default in `odup env pull`

**Upgrade Repositories** (flat, no versioning): `upgrade-util`, `upgrade`, `upgrade-specific`
- Located at `~/src/<repo>/` directly (no version subdirectories)
- Always included in `odup env pull` unless `--upgrade-only` is used
- Can be pulled exclusively with `odup env pull --upgrade-only`
- Skipped when version filtering is applied (e.g., `odup env pull 16.0` pulls only 16.0 Odoo repos)

## Development Commands

```bash
# Install and sync dependencies
uv sync

# Run odup commands
uv run odup --help

# Create and manage databases
uv run odup createdb demo -v 17.0
uv run odup upgrade odup_demo 18.0 --tests
uv run odup start odup_demo --shell
uv run odup clean                       # Drop odup-managed databases
uv run odup clean --all                 # Drop all local databases

# Manage per-version environments (venv + requirements)
uv run odup env add 17.0
uv run odup env rem 17.0

# Pull source repositories
uv run odup env pull                    # Pull all (odoo, enterprise, industry + upgrade repos)
uv run odup env pull 16.0               # Pull only 16.0 versions (no upgrade repos)
uv run odup env pull --upgrade-only     # Pull only upgrade repos

# Run all tests
uv run pytest

# Run a specific test
uv run pytest tests/test_versioning.py::test_parse_version -v

# Lint with ruff
uv run ruff check src tests
uv run ruff format src tests  # Fix formatting
```

## Key Patterns & Conventions

### Typer Command Definition

Commands use `ODOO_COMMAND_CONTEXT` to pass through arbitrary `odoo-bin` arguments after `--`:

```python
@app.command(context_settings=ODOO_COMMAND_CONTEXT)
def my_command(
    extra_args: Optional[list[str]] = typer.Argument(None),
) -> None:
    # extra_args contains everything after --
    _run_workflow(my_workflow, ..., extra_args=extra_args)
```

### Error Handling

All user-facing errors subclass `OdupError`. The CLI catches these and logs them:

```python
try:
    outcome = workflow(...)
except OdupError as exc:
    logger.error(exc)
    raise typer.Exit(1)
```

Unexpected exceptions bubble up so Typer renders them with rich tracebacks.


### Logging

- Root logger configured once in `_configure_logging()` callback
- Use module-level loggers: `logger = logging.getLogger(__name__)`
- Log level: INFO by default. DEBUG when relevent

### Populate & Benchmarks

`odup populate` runs the `populate` CLI (20.0+) against a database.

- Auto-installs the `populate` module if missing.
- If `-b` is a fully qualified xmlid (`module.xmlid`), auto-installs the owning
  module too. If `populate` was already installed, follows up with `-u populate`
  so the new blueprint is loaded.
- Always adds `~/src/upgrade/benchmarks/` to the addons path. Each child
  directory is treated as a module by Odoo, so it must contain **both**
  `__init__.py` (can be empty) and `__manifest__.py` — otherwise Odoo logs
  `invalid addons directory ... skipped` and the benchmark is invisible.

Benchmark module convention (consumed by the `/populate-bench` skill):

```
~/src/upgrade/benchmarks/bench_<src_module>_<target>_<slug>/
├── __init__.py           # empty
├── __manifest__.py       # name = folder name, depends on source-version modules
└── populate/
    └── blueprint.xml     # <record id="main" model="populate.blueprint">
```

- Folder name = module tech name = globally unique (prefix `bench_`).
- Target version lives in manifest `version` (dots aren't legal in folder
  names, so encode as `20_1` in the folder and `20.1.1.0.0` in the manifest).
- Full blueprint xmlid passed to `-b` is `<module_name>.main`.

### Duplicate

`odup duplicate <db> --models … --factors … [--sep …]` clones `<db>` to
`<db>_duplicated` and invokes the Odoo CLI that copies existing records by the
given factor. Dispatches by source version: `odoo-bin duplicate` on 20.0+,
`odoo-bin populate` on 18.0-19.x (same flags). Raises below 18.0. Extra args
after `--` are forwarded verbatim.

To make duplicate run at full speed, create a PostgreSQL superuser named
`odoo_super` with password `odoo_super`:

```sql
CREATE ROLE odoo_super WITH LOGIN SUPERUSER PASSWORD 'odoo_super';
-- or, if the role already exists:
ALTER ROLE odoo_super WITH LOGIN SUPERUSER PASSWORD 'odoo_super';
```

When present, odup sets `session_replication_role = 'replica'` as the cloned
database's default before invoking odoo-bin, disabling FK triggers for the
whole session. Without it, odup logs a warning with the command above and
duplicate still works but is substantially slower. Even with the fast path
enabled, odoo-bin still logs an `InsufficientPrivilege` warning from its own
`SET` attempt — ignore it; FKs are already off at the session default.


## File Structure

```
src/odup/
├── cli.py              # Typer command definitions
├── workflows.py        # Workflow orchestration
├── environment.py      # Odoo path detection
├── sources.py          # Repository iteration and env-pull driver
├── version_config.py   # Repo lists + per-version Python and pip install config
├── versioning.py       # Version parsing and normalization
├── database.py         # PostgreSQL operations
├── git.py              # Git wrapper
├── error.py            # Exception classes
└── utils.py            # Subprocess utilities

tests/
├── test_versioning.py  # Version parsing tests
├── test_environment.py # Environment discovery tests
└── test_sources.py     # Source repository iteration tests
```

## Code Style Guidelines

- **Type hints**: Required (Python 3.10+). Use `from __future__ import annotations` for forward references.
- **Comments**: Only explain *why*, not *what*. Avoid comments for obvious code.
- **Path operations**: Always use `pathlib.Path`, never string concatenation.
- **Subprocess**: Always handle errors explicitly; never ignore exit codes.
- **Testing**: Mock at the workflow layer; test CLI argument parsing separately from logic.
