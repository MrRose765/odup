from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import cursor as PgCursor

from .error import DatabaseOperationError

logger = logging.getLogger(__name__)


@contextmanager
def _pg_cursor(
    dbname: str = "postgres",
    autocommit: bool = False,
    user: str = "odoo",
    password: str | None = None,
    host: str | None = None,
) -> Iterator[PgCursor]:
    conn = psycopg2.connect(dbname=dbname, user=user, password=password, host=host)
    try:
        conn.autocommit = autocommit
        cr = conn.cursor()
        try:
            yield cr
        finally:
            cr.close()
    finally:
        conn.close()


def list_databases() -> list[str]:
    try:
        with _pg_cursor() as cr:
            cr.execute("SELECT datname FROM pg_database WHERE datistemplate = false")
            return [row[0] for row in cr.fetchall()]
    except psycopg2.Error as exc:
        raise DatabaseOperationError(f"Could not list databases: {exc}") from exc


def drop_if_exists(dbname: str) -> None:
    try:
        with _pg_cursor(autocommit=True) as cr:
            cr.execute(
                sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(dbname))
            )
    except psycopg2.Error as exc:
        raise DatabaseOperationError(
            f"Could not drop database '{dbname}': {exc}"
        ) from exc


def clone_database_from_template(dbname: str, template_db: str) -> None:
    try:
        with _pg_cursor(autocommit=True) as cr:
            cr.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                    sql.Identifier(dbname),
                    sql.Identifier(template_db),
                )
            )
    except psycopg2.Error as exc:
        raise DatabaseOperationError(
            f"Could not clone database '{template_db}' to '{dbname}': {exc}"
        ) from exc


def is_module_installed(dbname: str, module: str) -> bool:
    try:
        with _pg_cursor(dbname=dbname) as cr:
            cr.execute("SELECT state FROM ir_module_module WHERE name=%s", (module,))
            result = cr.fetchone()
            return bool(result) and result[0] == "installed"
    except psycopg2.Error as exc:
        raise DatabaseOperationError(
            f"Could not query module '{module}' state on '{dbname}': {exc}"
        ) from exc


_CREATE_ROLE_HINT = (
    "odoo_super role unavailable - duplicate will run without FK bypass (slow).\n"
    "To enable the fast path, run once as a PG superuser:\n"
    "    CREATE ROLE odoo_super WITH LOGIN SUPERUSER PASSWORD 'odoo_super';\n"
    "Or, if the role already exists:\n"
    "    ALTER ROLE odoo_super WITH LOGIN SUPERUSER PASSWORD 'odoo_super';"
)
_ALTER_ROLE_HINT = (
    "odoo_super exists but is not a superuser - duplicate will run without FK bypass (slow).\n"
    "Fix it as a PG superuser:\n"
    "    ALTER ROLE odoo_super SUPERUSER;"
)


def try_enable_fk_bypass(dbname: str) -> bool:
    """Set `session_replication_role = replica` as the DB-level default on `dbname`.

    Uses the `odoo_super` PG superuser (password `odoo_super`). This lets Odoo's
    non-super session inherit replica mode at connect time, so FK triggers are
    disabled for the whole session even though Odoo's own `SET` call raises
    `InsufficientPrivilege` (cosmetic warning in odoo-bin's log).

    Returns True if the bypass was enabled, False otherwise. Never raises.
    """
    try:
        with _pg_cursor(
            dbname=dbname,
            autocommit=True,
            user="odoo_super",
            password="odoo_super",
            host="localhost",
        ) as cr:
            cr.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = CURRENT_USER AND rolsuper"
            )
            if not cr.rowcount:
                logger.warning(_ALTER_ROLE_HINT)
                return False
            cr.execute(
                sql.SQL(
                    "ALTER DATABASE {} SET session_replication_role = 'replica'"
                ).format(sql.Identifier(dbname))
            )
    except psycopg2.OperationalError as exc:
        logger.warning(
            "%s\n(connection error: %s)", _CREATE_ROLE_HINT, str(exc).strip()
        )
        return False
    except psycopg2.Error as exc:
        logger.warning("Could not enable FK bypass on '%s': %s", dbname, exc)
        return False
    logger.info("FK bypass enabled on '%s' (odoo_super)", dbname)
    return True


def query_version(dbname: str) -> str:
    try:
        with _pg_cursor(dbname=dbname) as cr:
            cr.execute("SELECT latest_version FROM ir_module_module WHERE name='base';")
            result = cr.fetchone()
            return result[0] if result else ""
    except psycopg2.Error as exc:
        raise DatabaseOperationError(
            f"Could not query database '{dbname}' for Odoo version: {exc}"
        ) from exc
