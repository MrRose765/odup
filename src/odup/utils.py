from __future__ import annotations

import logging
import shlex
import subprocess
import sys
from pathlib import Path

from .error import OdooCommandError, OdupError

logger = logging.getLogger(__name__)

SRC_ROOT = Path.home() / "src"


def run_odoo_command(
    venv_path: Path,
    odoo_bin: Path,
    args: list[str],
    addons_path: str | None = None,
    debug: bool = False,
    quiet: bool = False,
) -> int:
    python_exe = venv_path / "bin" / "python"
    cmd = [str(python_exe)]
    if debug:
        logger.info(
            "Running odoo-bin in debug mode, waiting for debugger to attach on localhost:5678..."
        )
        cmd.extend(["-m", "debugpy", "--listen", "localhost:5678", "--wait-for-client"])
    cmd.append(str(odoo_bin))

    if addons_path:
        cmd.extend(["--addons-path=" + addons_path])

    cmd.extend(args)
    if not quiet:
        logger.info("Running odoo-bin")
    logger.debug("Command: %s", shlex.join(cmd))

    # `-v` bumps the root logger to DEBUG; in that case always stream live
    # so users can watch Odoo's own output.
    capture = quiet and not logger.isEnabledFor(logging.DEBUG)
    try:
        if capture:
            result = subprocess.run(
                cmd,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            if result.returncode != 0 and result.stdout:
                sys.stderr.write(result.stdout)
                sys.stderr.flush()
            return result.returncode
        result = subprocess.run(cmd, check=False)
        return result.returncode
    except OSError as exc:
        raise OdooCommandError(f"Failed to run odoo-bin: {exc}") from exc


def run_uv(args: list[str], cwd: Path) -> None:
    result = subprocess.run(["uv", *args], cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise OdupError(f"Command failed: uv {' '.join(args)}\n{result.stderr.strip()}")
