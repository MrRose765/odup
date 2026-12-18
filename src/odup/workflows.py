from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from .database import (
    clone_database_from_template,
    drop_if_exists,
    is_module_installed,
    list_databases,
    try_enable_fk_bypass,
)
from .environment import (
    add_version_environment,
    find_odoo_environment,
    remove_version_environment,
)
from .error import OdupError
from .sources import pull_existing_sources
from .utils import run_odoo_command, SRC_ROOT
from .versioning import (
    build_upgrade_chain,
    get_major_number,
    infer_version,
    normalize_version,
    parse_version,
)

PREPARE_TESTS_TAG = "upgrade.test_prepare"
CHECK_TESTS_TAG = "upgrade.test_check"
logger = logging.getLogger(__name__)

# Matches databases created by `upgrade_workflow`: odup_<name>_<version>
_UPGRADED_DB_RE = re.compile(r"^odup_.+_(master|\d+\.\d+|saas-\d+\.\d+)$")
_ALL_ODUP_DB_RE = re.compile(r"^odup_")

_UPGRADE_PATH = (
    f"{SRC_ROOT / 'upgrade-util' / 'src'},{SRC_ROOT / 'upgrade' / 'migrations'}"
)


@dataclass
class WorkflowOutcome:
    exit_code: int = 0
    error_message: str | None = None


@dataclass(frozen=True)
class OdooEnv:
    venv: Path
    bin: Path
    addons_path: str | None


def _fail(exit_code, message):
    return WorkflowOutcome(
        exit_code=exit_code,
        error_message=f"{message} (exit code: {exit_code})",
    )


def _extend_addons_path(addons_path, extra_modules):
    if not extra_modules:
        return addons_path
    extras = []
    for path in extra_modules:
        if not path.exists():
            logger.warning("Extra modules path does not exist: %s", path)
        extras.append(str(path))
    combined = [addons_path] if addons_path else []
    combined.extend(extras)
    return ",".join(combined)


def _prepare_env(version, extra_modules=None, add_industry=True):
    venv_path, odoo_bin, addons_path = find_odoo_environment(
        version, add_industry=add_industry
    )
    addons_path = _extend_addons_path(addons_path, extra_modules)
    logger.debug("Using odoo-bin: %s", odoo_bin)
    logger.debug("Using virtual environment: %s", venv_path)
    if addons_path:
        logger.debug("Using addons path: %s", addons_path)
    return OdooEnv(venv=venv_path, bin=odoo_bin, addons_path=addons_path)


def createdb_workflow(
    db_name: str,
    version: str | None,
    init: str | None,
    debug: bool,
    extra_args: list[str] | None = None,
    extra_modules: list[Path] | None = None,
) -> WorkflowOutcome:
    db_name = f"odup_{db_name}"
    logger.info("Creating Odoo database '%s' for version %s", db_name, version)

    drop_if_exists(db_name)
    normalized_version = normalize_version(version or "master")
    logger.debug("Normalized Odoo version: %s", normalized_version)
    env = _prepare_env(normalized_version, extra_modules)

    args = ["-d", db_name]
    if init:
        args.extend(["-i", init])
        logger.info("Installing modules: %s", init)
    args.append("--stop-after-init")
    if extra_args:
        args.extend(extra_args)

    exit_code = run_odoo_command(env.venv, env.bin, args, env.addons_path, debug=debug)
    if exit_code != 0:
        return _fail(exit_code, f"Failed to create Odoo database '{db_name}'")

    logger.info("Successfully created Odoo database '%s'", db_name)
    return WorkflowOutcome()


def _run_prepare_tests(env, db_name, debug):
    args = [
        "-d",
        db_name,
        "--upgrade-path",
        _UPGRADE_PATH,
        "--test-enable",
        "--test-tags",
        PREPARE_TESTS_TAG,
        "--stop-after-init",
    ]
    logger.info("Running upgrade prepare tests: %s", PREPARE_TESTS_TAG)
    return run_odoo_command(env.venv, env.bin, args, env.addons_path, debug=debug)


def _run_upgrade_step(env, db_name, extra_args, debug):
    args = [
        "-d",
        db_name,
        "--upgrade-path",
        _UPGRADE_PATH,
        "-u",
        "all",
        "--stop-after-init",
    ]
    if extra_args:
        args.extend(extra_args)
    return run_odoo_command(env.venv, env.bin, args, env.addons_path, debug=debug)


def _run_check_tests(env, db_name, extra_args, debug):
    args = [
        "-d",
        db_name,
        "--upgrade-path",
        _UPGRADE_PATH,
        "--test-enable",
        "--test-tags",
        CHECK_TESTS_TAG,
        "--stop",
    ]
    if extra_args:
        args.extend(extra_args)
    logger.info("Running upgrade check tests: %s", CHECK_TESTS_TAG)
    return run_odoo_command(env.venv, env.bin, args, env.addons_path, debug=debug)


def upgrade_workflow(
    db_name: str,
    target_version: str,
    tests: bool,
    debug: bool,
    extra_args: list[str] | None = None,
    extra_modules: list[Path] | None = None,
) -> WorkflowOutcome:
    normalized_target_version = normalize_version(target_version)
    source_version = infer_version(db_name)
    chain = build_upgrade_chain(source_version, normalized_target_version)

    if not chain:
        return WorkflowOutcome(
            exit_code=1,
            error_message=f"Source and target versions are the same: {source_version}",
        )

    upgraded_db_name = f"{db_name}_{normalized_target_version}"
    logger.info("Source database: %s (%s)", db_name, source_version)
    logger.info("Upgraded database: %s", upgraded_db_name)
    logger.info("Upgrade chain: %s", " → ".join([source_version] + chain))

    drop_if_exists(upgraded_db_name)
    clone_database_from_template(upgraded_db_name, db_name)

    current_version = source_version
    for step_version in chain:
        env = _prepare_env(step_version, extra_modules, add_industry=False)

        if tests:
            # Prepare tests must run on the code matching the DB's current schema.
            prepare_env = _prepare_env(
                current_version, extra_modules, add_industry=False
            )
            code = _run_prepare_tests(prepare_env, upgraded_db_name, debug)
            if code != 0:
                return _fail(
                    code, f"Upgrade prepare tests failed before {step_version} upgrade"
                )

        logger.info("Upgrading %s to %s...", upgraded_db_name, step_version)
        code = _run_upgrade_step(env, upgraded_db_name, extra_args, debug)
        if code != 0:
            return _fail(code, f"Failed to upgrade to {step_version}")

        if tests:
            code = _run_check_tests(env, upgraded_db_name, extra_args, debug)
            if code != 0:
                return _fail(code, f"Upgrade check failed after {step_version} upgrade")

        current_version = step_version

    logger.info("Successfully upgraded database '%s'", upgraded_db_name)
    return WorkflowOutcome()


def _resolve_populate_modules(db_name, blueprint):
    modules = []
    if not is_module_installed(db_name, "populate"):
        modules.append("populate")

    if "." in blueprint:
        blueprint_module = blueprint.split(".", 1)[0]
        if blueprint_module != "populate" and not is_module_installed(
            db_name, blueprint_module
        ):
            modules.append(blueprint_module)
    return modules


def populate_workflow(
    db_name: str,
    blueprint: str,
    scale: str,
    seed: int | None,
    jobs: str,
    debug: bool,
    verbose: bool = False,
    extra_args: list[str] | None = None,
    extra_modules: list[Path] | None = None,
) -> WorkflowOutcome:
    version = infer_version(db_name)
    if parse_version(version) < parse_version("20.0"):
        raise OdupError(
            f"`odup populate` requires an Odoo database on 20.0 or later "
            f"(the blueprint-based populate addon landed in 20.0). "
            f"Database '{db_name}' is on {version}."
        )

    benchmarks_path = SRC_ROOT / "upgrade" / "benchmarks"
    env = _prepare_env(version, [benchmarks_path, *(extra_modules or [])])
    quiet = not verbose

    modules_to_install = _resolve_populate_modules(db_name, blueprint)

    populated_db = f"{db_name}_populated"
    logger.info("Cloning '%s' -> '%s'", db_name, populated_db)
    drop_if_exists(populated_db)
    clone_database_from_template(populated_db, db_name)

    if modules_to_install:
        logger.info(
            "Installing module(s) %s on '%s'",
            ", ".join(modules_to_install),
            populated_db,
        )
        code = run_odoo_command(
            env.venv,
            env.bin,
            [
                "-d",
                populated_db,
                "-i",
                ",".join(modules_to_install),
                "--stop-after-init",
            ],
            env.addons_path,
            quiet=quiet,
        )
        if code != 0:
            return _fail(
                code, f"Failed to install {modules_to_install} on '{populated_db}'"
            )

    logger.info(
        "Reloading 'populate' on '%s' to pick up blueprint changes", populated_db
    )
    code = run_odoo_command(
        env.venv,
        env.bin,
        ["-d", populated_db, "-u", "populate", "--stop-after-init"],
        env.addons_path,
        quiet=quiet,
    )
    if code != 0:
        return _fail(code, f"Failed to upgrade 'populate' on '{populated_db}'")

    logger.info(
        "Populating '%s' with blueprint '%s' (scale=%s)",
        populated_db,
        blueprint,
        scale,
    )
    args = [
        "populate",
        "-d",
        populated_db,
        "-b",
        blueprint,
        "--scale",
        scale,
        "-j",
        jobs,
    ]
    if seed is not None:
        args.extend(["--seed", str(seed)])
    if extra_args:
        args.extend(extra_args)

    code = run_odoo_command(env.venv, env.bin, args, env.addons_path, debug=debug)
    if code != 0:
        return _fail(code, f"Populate failed on '{populated_db}'")
    return WorkflowOutcome()


def duplicate_workflow(
    db_name: str,
    models: str,
    factors: str,
    sep: str | None,
    debug: bool,
    extra_args: list[str] | None = None,
    extra_modules: list[Path] | None = None,
) -> WorkflowOutcome:
    version = infer_version(db_name)
    major = get_major_number(version)
    if major < 18:
        raise OdupError(
            f"`odup duplicate` requires an Odoo database on 18.0 or later. "
            f"Database '{db_name}' is on {version}."
        )
    cli_name = "duplicate" if major >= 20 else "populate"

    env = _prepare_env(version, extra_modules or [])

    duplicated_db = f"{db_name}_duplicated"
    logger.info("Cloning '%s' -> '%s'", db_name, duplicated_db)
    drop_if_exists(duplicated_db)
    clone_database_from_template(duplicated_db, db_name)
    try_enable_fk_bypass(duplicated_db)

    args = [
        cli_name,
        "-d",
        duplicated_db,
        "--models",
        models,
        "--factors",
        factors,
    ]
    if sep is not None:
        args.extend(["--sep", sep])
    if extra_args:
        args.extend(extra_args)

    logger.info(
        "Duplicating on '%s' via `odoo-bin %s` (models=%s, factors=%s)",
        duplicated_db,
        cli_name,
        models,
        factors,
    )
    code = run_odoo_command(env.venv, env.bin, args, env.addons_path, debug=debug)
    if code != 0:
        return _fail(code, f"Duplicate failed on '{duplicated_db}'")
    return WorkflowOutcome()


def start_workflow(
    db_name: str,
    shell: bool,
    debug: bool,
    extra_args: list[str] | None = None,
    extra_modules: list[Path] | None = None,
) -> WorkflowOutcome:
    logger.info("Starting Odoo database '%s'", db_name)

    version = infer_version(db_name)
    logger.info("Inferred Odoo version: %s", version)
    env = _prepare_env(version, extra_modules)

    args = ["shell", "-d", db_name] if shell else ["-d", db_name]
    if extra_args:
        args.extend(extra_args)
    exit_code = run_odoo_command(env.venv, env.bin, args, env.addons_path, debug=debug)
    return WorkflowOutcome(exit_code=exit_code)


def clean_workflow(all_dbs: bool) -> WorkflowOutcome:
    pattern = _ALL_ODUP_DB_RE if all_dbs else _UPGRADED_DB_RE
    to_delete = sorted(db for db in list_databases() if pattern.match(db))

    if not to_delete:
        logger.info("No matching databases found.")
        return WorkflowOutcome()

    for db in to_delete:
        logger.info("Dropping '%s'", db)
        drop_if_exists(db)

    logger.info("Dropped %d database(s).", len(to_delete))
    return WorkflowOutcome()


def env_add_workflow(version: str) -> WorkflowOutcome:
    normalized_version = normalize_version(version)
    logger.info("Setting up environment for Odoo %s", normalized_version)
    add_version_environment(normalized_version)
    return WorkflowOutcome()


def env_rem_workflow(
    version: str, force: bool = False, venv_only: bool = False
) -> WorkflowOutcome:
    normalized_version = normalize_version(version)
    logger.info("Removing environment for Odoo %s", normalized_version)
    remove_version_environment(normalized_version, force=force, venv_only=venv_only)
    return WorkflowOutcome()


def env_pull_workflow(
    target: str | None = None, verbosity: int = 0, upgrade_only: bool = False
) -> WorkflowOutcome:
    from .version_config import UPGRADE_REPOSITORIES

    if target and target not in UPGRADE_REPOSITORIES:
        # Specific version to pull
        normalized_version = normalize_version(target)
    else:
        normalized_version = target

    failures = pull_existing_sources(
        version=normalized_version, verbosity=verbosity, upgrade_only=upgrade_only
    )
    if failures:
        report = "\n".join(f"- {failure}" for failure in failures)
        logger.error("Pull report:\n%s", report)
        return WorkflowOutcome(exit_code=1)
    return WorkflowOutcome()
