"""Runtime path policy for the single-user Windows Collective Edition.

Development mode continues to use the project-local schema-204 database.
A frozen PyInstaller build stores all mutable customer data under
%LOCALAPPDATA%\\MSPS and keeps its bundled database template read-only.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

DATABASE_FILENAME = "shop_collective_candidate_v204.db"
TEMPLATE_FILENAME = "shop_collective_template_v204.db"
EXPECTED_SCHEMA_VERSION = 204
PUBLIC_TEMPLATE_BACKUP_PATH = "NOT_INCLUDED_IN_PUBLIC_INSTALLER"

# These tables contain schema/migration metadata, not customer business data.
_ALLOWED_TEMPLATE_ROWS = {
    "collective_migration_metadata",
    "collective_migration_reconciliation",
    "collective_sync_state",
    "schema_migrations",
    "sync_state",
}


class RuntimePathError(RuntimeError):
    """The application cannot safely resolve or initialize its runtime paths."""


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_root() -> Path:
    """Return the read-only resource root (PyInstaller _internal in one-dir mode)."""
    if is_frozen():
        root = getattr(sys, "_MEIPASS", None)
        if root:
            return Path(root).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def user_data_dir() -> Path:
    """Return the per-Windows-user data directory, independent of install location."""
    local = os.environ.get("LOCALAPPDATA")
    if local and Path(local).is_absolute():
        return Path(local) / "MSPS"
    if os.name == "nt":
        return Path.home() / "AppData" / "Local" / "MSPS"
    return Path.home() / ".local" / "share" / "MSPS"


def active_collective_database_path() -> Path:
    """Resolve the live database; frozen builds never write into the install folder."""
    if is_frozen():
        return user_data_dir() / DATABASE_FILENAME
    return bundle_root() / "database" / DATABASE_FILENAME


def template_database_path() -> Path:
    """Resolve the sanitized, bundled first-run database template."""
    return bundle_root() / "database" / TEMPLATE_FILENAME


def data_transfer_directory() -> Path:
    return user_data_dir() / "DataTransfer"


def invoices_directory() -> Path:
    if is_frozen():
        return user_data_dir() / "Invoices"
    return bundle_root() / "reports" / "invoices"


def configuration_directory() -> Path:
    return user_data_dir() / "Configuration"


def _validate_clean_template(path: Path) -> None:
    """Reject an invalid or populated template before copying it to a new user."""
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=10)
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version != EXPECTED_SCHEMA_VERSION:
                raise RuntimePathError(
                    f"The bundled database template has schema {version}; "
                    f"schema {EXPECTED_SCHEMA_VERSION} is required."
                )
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise RuntimePathError(
                    f"The bundled database template failed SQLite integrity_check: {integrity}"
                )
            fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_errors:
                raise RuntimePathError(
                    f"The bundled database template has {len(fk_errors)} foreign-key violation(s)."
                )

            tables = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            required = {
                "shop_user",
                "products",
                "sales",
                "customers",
                "distributors",
                "company_settings",
                "collective_migration_reconciliation",
            }
            missing = sorted(required - tables)
            if missing:
                raise RuntimePathError(
                    "The bundled database template is missing required tables: "
                    + ", ".join(missing)
                )

            populated = []
            for table in sorted(tables - _ALLOWED_TEMPLATE_ROWS):
                quoted = '"' + table.replace('"', '""') + '"'
                count = int(conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
                if count:
                    populated.append(f"{table}={count}")
            if populated:
                raise RuntimePathError(
                    "The bundled database is not blank; populated business tables: "
                    + ", ".join(populated)
                )

            reconciliation = conn.execute(
                "SELECT COUNT(*), "
                "COALESCE(SUM(CASE WHEN passed=0 THEN 1 ELSE 0 END),0) "
                "FROM collective_migration_reconciliation"
            ).fetchone()
            if tuple(reconciliation) != (28, 0):
                raise RuntimePathError(
                    "The bundled database migration reconciliation is not 28/28 clean."
                )

            migration = conn.execute(
                "SELECT source_backup_path FROM collective_migration_metadata WHERE id=1"
            ).fetchone()
            if migration is None or migration[0] != PUBLIC_TEMPLATE_BACKUP_PATH:
                raise RuntimePathError(
                    "The packaged database template contains a build-machine backup path. "
                    "Regenerate it with Prepare_MSPS_Packaging_Template.py."
                )
        finally:
            conn.close()
    except RuntimePathError:
        raise
    except (OSError, sqlite3.Error) as exc:
        raise RuntimePathError(
            f"Could not validate the bundled database template: {exc}"
        ) from exc


def ensure_collective_database() -> Path:
    """Create the user's database from the clean template on first frozen launch.

    An existing database is never replaced, reset, migrated or deleted here.
    Development mode deliberately keeps using the existing project database.
    """
    target = active_collective_database_path()
    if target.is_file():
        return target

    if not is_frozen():
        raise RuntimePathError(
            f"Development database not found: {target}. "
            "The development launcher will not create or replace databases."
        )

    template = template_database_path()
    if not template.is_file():
        raise RuntimePathError(
            f"The clean database template is missing from the application package: {template}"
        )

    _validate_clean_template(template)
    target.parent.mkdir(parents=True, exist_ok=True)

    fd, temporary_name = tempfile.mkstemp(
        prefix=".msps_initial_database_",
        suffix=".tmp",
        dir=str(target.parent),
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        shutil.copyfile(template, temporary)
        _validate_clean_template(temporary)

        # On Windows, os.rename fails rather than replacing an existing target.
        # This protects a database created by a second simultaneous launch.
        try:
            os.rename(temporary, target)
        except FileExistsError:
            pass

        if not target.is_file():
            raise RuntimePathError(
                "The first-run database could not be installed in the user data directory."
            )
        return target
    except RuntimePathError:
        raise
    except OSError as exc:
        # If another launch won the first-run race, use its database.
        if target.is_file():
            return target
        raise RuntimePathError(
            f"Could not create the first-run business database: {exc}"
        ) from exc
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
