import os
from collections.abc import Iterator

# Tests get their own empty in-memory database — no seed rows.
os.environ["CONTACTS_DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["CONTACTS_SEED_DATA"] = "false"

import pytest
from fastapi.testclient import TestClient

from app.database import Base, engine
from app.main import app


@pytest.fixture
def client() -> Iterator[TestClient]:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with TestClient(app) as test_client:
        yield test_client


# Real, decodable images — hard-coded rather than generated, so the tests need no
# imaging library and the exact bytes on the wire are visible in the source.

# A 1x1 opaque-red PNG: signature, IHDR, a zlib-compressed IDAT, IEND.
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)

# A 1x1 GIF89a: header, logical screen descriptor, graphic control extension,
# image descriptor, one LZW-coded pixel, trailer.
TINY_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
    b"!\xf9\x04\x01\x00\x00\x00\x00"
    b",\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)


@pytest.fixture
def tiny_png() -> bytes:
    """A valid 1x1 PNG."""
    return TINY_PNG


@pytest.fixture
def tiny_gif() -> bytes:
    """A valid 1x1 GIF."""
    return TINY_GIF


@pytest.fixture
def payload() -> dict:
    return {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "phone": "+1-415-555-0101",
        "company": "Analytical Engines",
        "job_title": "Mathematician",
        "city": "San Francisco",
        "state": "CA",
        "postal_code": "94105",
        "country": "USA",
        "notes": "First programmer.",
    }


@pytest.fixture
def contact_id(client, payload) -> int:
    """Id of a freshly created contact, for tests that only care about its photo."""
    return client.post("/api/v1/contacts", json=payload).json()["id"]
