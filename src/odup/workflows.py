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


@dataclass
class WorkflowOutcome:
    exit_code: int = 0
    error_message: str | None = None


_UPGRADE_PATH = (
    f"{SRC_ROOT / 'upgrade-util' / 'src'},{SRC_ROOT / 'upgrade' / 'migrations'}"
)


def _log_environment_context(
    venv_path: Path, odoo_bin: Path, addons_path: str | None
) -> None:
    logger.debug("Using odoo-bin: %s", odoo_bin)
    logger.debug("Using virtual environment: %s", venv_path)
    if addons_path:
        logger.debug("Using addons path: %s", addons_path)


def _extend_addons_path(
    addons_path: str | None, extra_modules: list[Path] | None
) -> str | None:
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
    venv_path, odoo_bin, addons_path = find_odoo_environment(normalized_version)
    addons_path = _extend_addons_path(addons_path, extra_modules)
    _log_environment_context(venv_path, odoo_bin, addons_path)

    args = ["-d", db_name]
    if init:
        args.extend(["-i", init])
        logger.info("Installing modules: %s", init)
    args.extend(["--stop-after-init"])
    if extra_args:
        args.extend(extra_args)

    exit_code = run_odoo_command(venv_path, odoo_bin, args, addons_path, debug=debug)
    if exit_code != 0:
        return WorkflowOutcome(
            exit_code=exit_code,
            error_message=f"Failed to create Odoo database '{db_name}' (exit code: {exit_code})",
        )

    logger.info("Successfully created Odoo database '%s'", db_name)
    return WorkflowOutcome()


def _run_prepare_tests(db_name: str, debug: bool) -> int:
    source_version = infer_version(db_name)
    venv_path, odoo_bin, addons_path = find_odoo_environment(source_version)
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
    return run_odoo_command(venv_path, odoo_bin, args, addons_path, debug=debug)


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

    for step_version in chain:
        venv_path, odoo_bin, addons_path = find_odoo_environment(
            step_version, add_industry=False
        )
        addons_path = _extend_addons_path(addons_path, extra_modules)
        _log_environment_context(venv_path, odoo_bin, addons_path)

        if tests:
            prepare_exit_code = _run_prepare_tests(upgraded_db_name, debug)
            if prepare_exit_code != 0:
                return WorkflowOutcome(
                    exit_code=prepare_exit_code,
                    error_message=f"Upgrade prepare tests failed before {step_version} upgrade (exit code: {prepare_exit_code})",
                )

        logger.info("Upgrading %s to %s...", upgraded_db_name, step_version)
        args = [
            "-d",
            upgraded_db_name,
            "--upgrade-path",
            _UPGRADE_PATH,
            "-u",
            "all",
            "--stop-after-init",
        ]
        if extra_args:
            args.extend(extra_args)
        exit_code = run_odoo_command(
            venv_path, odoo_bin, args, addons_path, debug=debug
        )
        if exit_code != 0:
            return WorkflowOutcome(
                exit_code=exit_code,
                error_message=f"Failed to upgrade to {step_version} (exit code: {exit_code})",
            )

        if tests:
            check_args = [
                "-d",
                upgraded_db_name,
                "--upgrade-path",
                _UPGRADE_PATH,
                "--test-enable",
                "--test-tags",
                CHECK_TESTS_TAG,
                "--stop",
            ]
            if extra_args:
                check_args.extend(extra_args)
            logger.info("Running upgrade check tests: %s", CHECK_TESTS_TAG)
            check_exit_code = run_odoo_command(
                venv_path, odoo_bin, check_args, addons_path, debug=debug
            )
            if check_exit_code != 0:
                return WorkflowOutcome(
                    exit_code=check_exit_code,
                    error_message=f"Upgrade check failed after {step_version} upgrade (exit code: {check_exit_code})",
                )

    logger.info("Successfully upgraded database '%s'", upgraded_db_name)
    return WorkflowOutcome()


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

    venv_path, odoo_bin, addons_path = find_odoo_environment(version)
    benchmarks_path = SRC_ROOT / "upgrade" / "benchmarks"
    addons_path = _extend_addons_path(
        addons_path, [benchmarks_path, *(extra_modules or [])]
    )
    _log_environment_context(venv_path, odoo_bin, addons_path)

    quiet = not verbose

    modules_to_install = []
    if not is_module_installed(db_name, "populate"):
        modules_to_install.append("populate")

    if "." in blueprint:
        blueprint_module = blueprint.split(".", 1)[0]
        if blueprint_module != "populate" and not is_module_installed(
            db_name, blueprint_module
        ):
            modules_to_install.append(blueprint_module)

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
        install_code = run_odoo_command(
            venv_path,
            odoo_bin,
            [
                "-d",
                populated_db,
                "-i",
                ",".join(modules_to_install),
                "--stop-after-init",
            ],
            addons_path,
            quiet=quiet,
        )
        if install_code != 0:
            return WorkflowOutcome(
                exit_code=install_code,
                error_message=f"Failed to install {modules_to_install} on '{populated_db}' (exit code: {install_code})",
            )

    logger.info(
        "Reloading 'populate' on '%s' to pick up blueprint changes", populated_db
    )
    upgrade_code = run_odoo_command(
        venv_path,
        odoo_bin,
        ["-d", populated_db, "-u", "populate", "--stop-after-init"],
        addons_path,
        quiet=quiet,
    )
    if upgrade_code != 0:
        return WorkflowOutcome(
            exit_code=upgrade_code,
            error_message=f"Failed to upgrade 'populate' on '{populated_db}' (exit code: {upgrade_code})",
        )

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

    exit_code = run_odoo_command(venv_path, odoo_bin, args, addons_path, debug=debug)
    if exit_code != 0:
        return WorkflowOutcome(
            exit_code=exit_code,
            error_message=f"Populate failed on '{populated_db}' (exit code: {exit_code})",
        )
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
    venv_path, odoo_bin, addons_path = find_odoo_environment(version)
    addons_path = _extend_addons_path(addons_path, extra_modules)

    logger.info("Inferred Odoo version: %s", version)
    _log_environment_context(venv_path, odoo_bin, addons_path)

    args = ["shell", "-d", db_name] if shell else ["-d", db_name]
    if extra_args:
        args.extend(extra_args)
    exit_code = run_odoo_command(venv_path, odoo_bin, args, addons_path, debug=debug)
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
