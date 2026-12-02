from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import typer

from .error import OdupError
from .workflows import (
    clean_workflow,
    createdb_workflow,
    duplicate_workflow,
    env_add_workflow,
    env_pull_workflow,
    env_rem_workflow,
    populate_workflow,
    start_workflow,
    upgrade_workflow,
)

app = typer.Typer(
    help="Local helpers for prototyping Odoo upgrade workflows.",
    pretty_exceptions_enable=True,
    pretty_exceptions_show_locals=False,
    pretty_exceptions_short=True,
)
env_app = typer.Typer(help="Manage local Odoo checkouts and virtual environments.")
app.add_typer(env_app, name="env")
logger = logging.getLogger(__name__)
ODOO_COMMAND_CONTEXT = {
    "allow_extra_args": True,
    "ignore_unknown_options": True,
}

DebugOption = typer.Option(
    False,
    "--debug",
    help="Run odoo-bin with debugpy and wait for debugger attach on localhost:5678.",
)
ExtraModulesOption = typer.Option(
    None,
    "--extra-modules",
    envvar="ODUP_EXTRA_MODULES",
    help="Extra addons directory to append to addons-path. Repeatable.",
)


class LevelColorFormatter(logging.Formatter):
    RESET = "\033[0m"
    COLORS = {
        logging.INFO: "\033[32m",  # green
        logging.WARNING: "\033[38;5;214m",  # orange
        logging.ERROR: "\033[31m",  # red
        logging.CRITICAL: "\033[31m",  # red
    }

    def __init__(self, fmt: str, datefmt: str | None = None, use_colors: bool = True):
        super().__init__(fmt=fmt, datefmt=datefmt)
        self.use_colors = use_colors

    def format(self, record: logging.LogRecord) -> str:
        original_levelname = record.levelname
        if self.use_colors:
            color = self.COLORS.get(record.levelno)
            if color:
                record.levelname = f"{color}{record.levelname}{self.RESET}"
        try:
            return super().format(record)
        finally:
            record.levelname = original_levelname


@app.callback()
def _configure_logging(
    ctx: typer.Context,
    verbose: int = typer.Option(
        0,
        "-v",
        "--verbose",
        count=True,
        help="Enable debug logging. Use -vv to also show git output in env pull.",
    ),
) -> None:
    ctx.ensure_object(dict)
    ctx.obj["verbosity"] = verbose

    use_colors = sys.stderr.isatty() and "NO_COLOR" not in os.environ
    formatter = LevelColorFormatter(
        fmt="%(asctime)s %(levelname)s ? [%(name)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        use_colors=use_colors,
    )
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    root_logger.handlers.clear()
    root_logger.addHandler(handler)


def _run_workflow(workflow, *args, **kwargs) -> None:
    try:
        outcome = workflow(*args, **kwargs)
    except OdupError as exc:
        logger.error(exc)
        raise typer.Exit(1)
    if outcome.exit_code != 0:
        if outcome.error_message:
            logger.error(outcome.error_message)
        raise typer.Exit(outcome.exit_code)


##############################################################
#
#                       MAIN APP COMMANDS
#
##############################################################


@app.command()
def clean(
    all_dbs: bool = typer.Option(
        False,
        "--all",
        help="Delete all odup-managed databases, including originals.",
    ),
) -> None:
    """Delete odup-managed databases. By default removes only upgraded databases (odup_<name>_<version>)."""
    _run_workflow(clean_workflow, all_dbs=all_dbs)


@app.command(context_settings=ODOO_COMMAND_CONTEXT)
def createdb(
    ctx: typer.Context,
    db_name: str = typer.Argument(
        ..., help="Odoo database name to create. (Will be prefixed with 'odup_')"
    ),
    version: str | None = typer.Option(
        "master",
        "-v",
        "--version",
        help="Odoo version to bootstrap (default: master).",
    ),
    init: str | None = typer.Option(
        None,
        "-i",
        "--init",
        help="Comma-separated list of modules to install.",
    ),
    debug: bool = DebugOption,
    extra_modules: list[Path] | None = ExtraModulesOption,
) -> None:
    """Create a fresh Odoo database for the requested version."""
    _run_workflow(
        createdb_workflow,
        extra_args=list(ctx.args),
        db_name=db_name,
        version=version,
        init=init,
        debug=debug,
        extra_modules=extra_modules,
    )


@app.command(context_settings=ODOO_COMMAND_CONTEXT)
def upgrade(
    ctx: typer.Context,
    db_name: str = typer.Argument(..., help="Source Odoo database name."),
    target_version: str = typer.Argument(..., help="Target version to upgrade to."),
    tests: bool = typer.Option(
        False,
        "--tests",
        help="Run upgrade check tests (upgrade.test_check) after upgrade.",
    ),
    debug: bool = DebugOption,
    extra_modules: list[Path] | None = ExtraModulesOption,
) -> None:
    """Clone and upgrade a database on a target Odoo version."""
    _run_workflow(
        upgrade_workflow,
        extra_args=list(ctx.args),
        db_name=db_name,
        target_version=target_version,
        tests=tests,
        debug=debug,
        extra_modules=extra_modules,
    )


@app.command(context_settings=ODOO_COMMAND_CONTEXT)
def populate(
    ctx: typer.Context,
    db_name: str = typer.Argument(
        ..., help="Odoo database to populate (must be 20.0+)."
    ),
    blueprint: str = typer.Option(
        ...,
        "-b",
        "--blueprint",
        help="Blueprint xmlid or name to execute.",
    ),
    scale: str = typer.Option(
        "1",
        "--scale",
        help="Factor to scale the blueprint counts by.",
    ),
    seed: int | None = typer.Option(
        None,
        "--seed",
        help="Seed for the random number generator.",
    ),
    jobs: str = typer.Option(
        "1",
        "-j",
        "--jobs",
        help="Number of parallel workers (int or 'auto').",
    ),
    debug: bool = DebugOption,
    extra_modules: list[Path] | None = ExtraModulesOption,
) -> None:
    """Populate an existing Odoo database using a blueprint (20.0+ only)."""
    _run_workflow(
        populate_workflow,
        extra_args=list(ctx.args),
        db_name=db_name,
        blueprint=blueprint,
        scale=scale,
        seed=seed,
        jobs=jobs,
        debug=debug,
        verbose=ctx.obj.get("verbosity", 0) > 0,
        extra_modules=extra_modules,
    )


@app.command(context_settings=ODOO_COMMAND_CONTEXT)
def duplicate(
    ctx: typer.Context,
    db_name: str = typer.Argument(
        ..., help="Odoo database to duplicate records in (must be 18.0+)."
    ),
    models: str = typer.Option(
        ...,
        "--models",
        help="Comma-separated list of models to duplicate.",
    ),
    factors: str = typer.Option(
        ...,
        "--factors",
        help="Comma-separated duplication factors (last value reused for missing).",
    ),
    sep: str | None = typer.Option(
        None,
        "--sep",
        help="Separator used to generate record names.",
    ),
    debug: bool = DebugOption,
    extra_modules: list[Path] | None = ExtraModulesOption,
) -> None:
    """Duplicate existing records in an Odoo database (18.0+; uses `odoo-bin duplicate` on 20.0+, `odoo-bin populate` on 18.0-19.x)."""
    _run_workflow(
        duplicate_workflow,
        extra_args=list(ctx.args),
        db_name=db_name,
        models=models,
        factors=factors,
        sep=sep,
        debug=debug,
        extra_modules=extra_modules,
    )


@app.command(context_settings=ODOO_COMMAND_CONTEXT)
def start(
    ctx: typer.Context,
    db_name: str = typer.Argument(..., help="Odoo database name to start."),
    shell: bool = typer.Option(
        False,
        "--shell",
        help="Start the database in Odoo shell mode.",
    ),
    debug: bool = DebugOption,
    extra_modules: list[Path] | None = ExtraModulesOption,
) -> None:
    """Start an existing Odoo database using its inferred version."""
    _run_workflow(
        start_workflow,
        extra_args=list(ctx.args),
        db_name=db_name,
        shell=shell,
        debug=debug,
        extra_modules=extra_modules,
    )


#####################################################################
#
#                       ENV APP COMMANDS
#
#####################################################################


@env_app.command("pull")
def env_pull(
    ctx: typer.Context,
    target: str | None = typer.Argument(
        None,
        help="Optional version or upgrade repo to pull (e.g. 16.0, saas-16.3, master, upgrade-specific). If omitted, pulls every local checkout.",
    ),
    upgrade_only: bool = typer.Option(
        False,
        "--upgrade-only",
        help="Pull only upgrade-related repositories (upgrade-util, upgrade, upgrade-specific).",
    ),
) -> None:
    """Pull existing local Odoo source checkouts."""
    verbosity = ctx.find_root().obj.get("verbosity", 0)
    _run_workflow(
        env_pull_workflow,
        target=target,
        verbosity=verbosity,
        upgrade_only=upgrade_only,
    )


@env_app.command("add")
def env_add(
    version: str = typer.Argument(
        ..., help="Odoo version to add (e.g. 17.0, saas-16.3, master)."
    ),
) -> None:
    """Add a new Odoo version: create worktrees for odoo and enterprise, set up venv, and install dependencies."""
    _run_workflow(env_add_workflow, version=version)


@env_app.command("rem")
def env_rem(
    version: str = typer.Argument(
        ..., help="Odoo version to remove (e.g. 17.0, saas-16.3)."
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Force removal even if the worktree has uncommitted changes.",
    ),
    venv_only: bool = typer.Option(
        False,
        "--venv-only",
        help="Only delete the .venv folder, leaving the worktrees intact.",
    ),
) -> None:
    """Remove an Odoo version: delete worktrees for odoo, enterprise, and industry."""
    _run_workflow(env_rem_workflow, version=version, force=force, venv_only=venv_only)


def main() -> None:
    """Run the Typer application."""
    app()


if __name__ == "__main__":
    main()
