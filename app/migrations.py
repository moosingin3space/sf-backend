"""Small, versioned data migrations for deployments created before Alembic."""

from collections.abc import Callable

from sqlalchemy import Connection, Engine, inspect, text

Migration = Callable[[Connection], None]


def _backfill_contact_addresses(connection: Connection) -> None:
    """Preserve the former scalar address fields as one `other` address."""
    columns = {column["name"] for column in inspect(connection).get_columns("contacts")}
    legacy_columns = {"address", "city", "state", "postal_code", "country"}
    if not legacy_columns.issubset(columns):
        return

    connection.execute(
        text(
            """
            INSERT INTO contact_addresses
                (contact_id, type, address, city, state, postal_code, country)
            SELECT
                id,
                'other',
                COALESCE(address, ''),
                city,
                state,
                postal_code,
                country
            FROM contacts
            WHERE
                NULLIF(TRIM(address), '') IS NOT NULL
                OR NULLIF(TRIM(city), '') IS NOT NULL
                OR NULLIF(TRIM(state), '') IS NOT NULL
                OR NULLIF(TRIM(postal_code), '') IS NOT NULL
                OR NULLIF(TRIM(country), '') IS NOT NULL
            """
        )
    )


MIGRATIONS: tuple[tuple[int, Migration], ...] = ((1, _backfill_contact_addresses),)


def run_migrations(engine: Engine) -> None:
    """Apply each pending migration once under a database-level writer lock."""
    with engine.connect() as connection:
        if engine.dialect.name == "sqlite":
            # Acquiring the write lock before reading versions prevents two
            # processes from both deciding the same migration is pending.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            connection.begin()
            if engine.dialect.name == "postgresql":
                # Transaction-scoped and automatically released on commit or
                # rollback. The stable key is private to this application.
                connection.execute(text("SELECT pg_advisory_xact_lock(1936221297)"))

        try:
            _run_pending_migrations(connection)
        except Exception:
            connection.rollback()
            raise
        else:
            connection.commit()


def _run_pending_migrations(connection: Connection) -> None:
    """Run pending versions using a connection whose migration lock is held."""
    connection.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
    )
    applied = set(connection.execute(text("SELECT version FROM schema_migrations")).scalars())
    for version, migration in MIGRATIONS:
        if version in applied:
            continue
        migration(connection)
        connection.execute(
            text("INSERT INTO schema_migrations (version) VALUES (:version)"),
            {"version": version},
        )
