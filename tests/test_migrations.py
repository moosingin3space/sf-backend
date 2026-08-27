from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import create_engine, text

from app.database import Base
from app.migrations import run_migrations


def test_legacy_addresses_are_backfilled_once():
    legacy_engine = create_engine("sqlite+pysqlite:///:memory:")
    with legacy_engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE contacts (
                    id INTEGER PRIMARY KEY,
                    first_name VARCHAR(100) NOT NULL,
                    last_name VARCHAR(100) NOT NULL,
                    email VARCHAR(320) NOT NULL,
                    address VARCHAR(300),
                    city VARCHAR(120),
                    state VARCHAR(120),
                    postal_code VARCHAR(20),
                    country VARCHAR(120)
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO contacts
                    (id, first_name, last_name, email, city, state, country)
                VALUES
                    (1, 'Ada', 'Lovelace', 'ada@example.com',
                     '  San Francisco  ', ' CA ', 'USA')
                """
            )
        )

    Base.metadata.create_all(legacy_engine)
    run_migrations(legacy_engine)
    run_migrations(legacy_engine)

    with legacy_engine.connect() as connection:
        rows = connection.execute(
            text(
                """
                SELECT contact_id, type, address, city, state, country
                FROM contact_addresses
                """
            )
        ).mappings().all()
        versions = connection.execute(text("SELECT version FROM schema_migrations")).scalars().all()

    assert rows == [
        {
            "contact_id": 1,
            "type": "other",
            "address": "",
            "city": "  San Francisco  ",
            "state": " CA ",
            "country": "USA",
        }
    ]
    assert versions == [1]


def test_concurrent_migration_starters_are_serialized(tmp_path):
    database = tmp_path / "legacy.db"
    legacy_engine = create_engine(f"sqlite+pysqlite:///{database}")
    with legacy_engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE contacts (
                    id INTEGER PRIMARY KEY,
                    address VARCHAR(300), city VARCHAR(120),
                    state VARCHAR(120), postal_code VARCHAR(20), country VARCHAR(120)
                )
                """
            )
        )
        connection.execute(
            text("INSERT INTO contacts (id, address) VALUES (1, '1 Main St')")
        )
    Base.metadata.create_all(legacy_engine)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda _: run_migrations(legacy_engine), range(2)))

    with legacy_engine.connect() as connection:
        address_count = connection.execute(
            text("SELECT COUNT(*) FROM contact_addresses")
        ).scalar_one()
        migration_count = connection.execute(
            text("SELECT COUNT(*) FROM schema_migrations")
        ).scalar_one()

    assert address_count == 1
    assert migration_count == 1
