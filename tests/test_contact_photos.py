"""Profile-photo upload, download, caching, validation, and cascade behaviour."""

from datetime import timedelta
from io import BytesIO

import pytest
from sqlalchemy import func, select

from app.database import SessionLocal
from app.models import ContactPhoto
from app.photos import (
    MAX_PHOTO_BYTES,
    PhotoTooLargeError,
    photo_checksum,
    read_within_limit,
    sniff_image_type,
)

BASE = "/api/v1/contacts"


def photo_url(contact_id: int) -> str:
    return f"{BASE}/{contact_id}/photo"


def upload(client, contact_id: int, data: bytes, *, filename="photo.png", content_type="image/png"):
    return client.put(photo_url(contact_id), files={"file": (filename, data, content_type)})


def stored_photo_count() -> int:
    with SessionLocal() as db:
        return db.execute(select(func.count()).select_from(ContactPhoto)).scalar_one()


def backdate_photo(contact_id: int, *, seconds: int = 3600) -> None:
    """
    Push a stored photo's `updated_at` into the past.

    `photo_url`'s cache-buster has one-second resolution, so two uploads inside the
    same second would otherwise produce the same `?v=`. Rewinding the clock between
    them tests the "URL changes when the photo changes" contract without a sleep.
    """
    with SessionLocal() as db:
        photo = db.execute(
            select(ContactPhoto).where(ContactPhoto.contact_id == contact_id)
        ).scalar_one()
        photo.updated_at = photo.updated_at - timedelta(seconds=seconds)
        db.commit()


# --- upload -----------------------------------------------------------------


def test_upload_photo_returns_contact_with_photo_fields(client, contact_id, tiny_png):
    response = upload(client, contact_id, tiny_png)
    assert response.status_code == 200

    body = response.json()
    assert body["id"] == contact_id
    assert body["photo_updated_at"] is not None
    assert body["photo_url"] is not None
    assert body["photo_url"].startswith(f"{BASE}/{contact_id}/photo?v=")


def test_upload_is_visible_on_subsequent_reads(client, contact_id, tiny_png):
    uploaded = upload(client, contact_id, tiny_png).json()
    fetched = client.get(f"{BASE}/{contact_id}").json()
    assert fetched["photo_url"] == uploaded["photo_url"]
    assert fetched["photo_updated_at"] == uploaded["photo_updated_at"]


def test_upload_requires_a_file(client, contact_id):
    assert client.put(photo_url(contact_id)).status_code == 422


def test_upload_to_unknown_contact_returns_404(client, tiny_png):
    assert upload(client, 9999, tiny_png).status_code == 404


# --- download ---------------------------------------------------------------


def test_get_photo_serves_the_uploaded_bytes(client, contact_id, tiny_png):
    upload(client, contact_id, tiny_png)

    response = client.get(photo_url(contact_id))
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == tiny_png
    assert response.headers["content-length"] == str(len(tiny_png))
    assert response.headers["etag"] == f'"{photo_checksum(tiny_png)}"'
    assert response.headers["cache-control"] == "private, max-age=0, must-revalidate"


def test_conditional_get_returns_304_with_no_body(client, contact_id, tiny_png):
    upload(client, contact_id, tiny_png)
    etag = client.get(photo_url(contact_id)).headers["etag"]

    response = client.get(photo_url(contact_id), headers={"If-None-Match": etag})
    assert response.status_code == 304
    assert response.content == b""


def test_conditional_get_with_stale_etag_returns_the_body(client, contact_id, tiny_png):
    upload(client, contact_id, tiny_png)
    response = client.get(photo_url(contact_id), headers={"If-None-Match": '"not-the-current-etag"'})
    assert response.status_code == 200
    assert response.content == tiny_png


def test_get_photo_when_contact_has_none_returns_404(client, contact_id):
    assert client.get(photo_url(contact_id)).status_code == 404


def test_get_photo_for_unknown_contact_returns_404(client):
    assert client.get(photo_url(9999)).status_code == 404


# --- replacing --------------------------------------------------------------


def test_replacing_photo_changes_cache_buster_and_etag(client, contact_id, tiny_png, tiny_gif):
    upload(client, contact_id, tiny_png)
    backdate_photo(contact_id)

    before = client.get(f"{BASE}/{contact_id}").json()["photo_url"]
    before_etag = client.get(photo_url(contact_id)).headers["etag"]

    after = upload(client, contact_id, tiny_gif, filename="photo.gif", content_type="image/gif").json()
    after_etag = client.get(photo_url(contact_id)).headers["etag"]

    assert after["photo_url"] != before
    assert after_etag != before_etag
    assert after_etag == f'"{photo_checksum(tiny_gif)}"'
    assert client.get(photo_url(contact_id)).content == tiny_gif


def test_replacing_photo_does_not_create_a_second_row(client, contact_id, tiny_png, tiny_gif):
    upload(client, contact_id, tiny_png)
    upload(client, contact_id, tiny_gif, filename="photo.gif", content_type="image/gif")
    assert stored_photo_count() == 1


# --- validation -------------------------------------------------------------


def test_sniffing_beats_the_declared_content_type(client, contact_id, tiny_gif):
    """GIF bytes uploaded as `image/png` are stored and served as `image/gif`."""
    assert upload(client, contact_id, tiny_gif, filename="lies.png", content_type="image/png").status_code == 200
    assert client.get(photo_url(contact_id)).headers["content-type"] == "image/gif"


def test_non_image_payload_is_rejected(client, contact_id):
    response = upload(client, contact_id, b"not an image")
    assert response.status_code == 415
    assert response.json()["detail"]
    assert stored_photo_count() == 0


def test_empty_upload_is_rejected(client, contact_id):
    assert upload(client, contact_id, b"").status_code == 415


def test_oversized_upload_is_rejected(client, contact_id, tiny_png):
    # A genuine PNG header followed by filler, so this exercises the size guard
    # rather than tripping over the magic-byte check first.
    oversized = tiny_png + b"\x00" * (MAX_PHOTO_BYTES - len(tiny_png) + 1)
    assert len(oversized) > MAX_PHOTO_BYTES

    response = upload(client, contact_id, oversized)
    assert response.status_code == 413
    assert stored_photo_count() == 0


def test_photo_at_the_size_limit_is_accepted(client, contact_id, tiny_png):
    at_limit = tiny_png + b"\x00" * (MAX_PHOTO_BYTES - len(tiny_png))
    assert len(at_limit) == MAX_PHOTO_BYTES
    assert upload(client, contact_id, at_limit).status_code == 200


# --- deletion ---------------------------------------------------------------


def test_delete_photo_clears_the_fields(client, contact_id, tiny_png):
    upload(client, contact_id, tiny_png)

    assert client.delete(photo_url(contact_id)).status_code == 204

    body = client.get(f"{BASE}/{contact_id}").json()
    assert body["photo_url"] is None
    assert body["photo_updated_at"] is None
    assert client.get(photo_url(contact_id)).status_code == 404
    assert stored_photo_count() == 0


def test_delete_photo_is_not_idempotent(client, contact_id, tiny_png):
    upload(client, contact_id, tiny_png)
    assert client.delete(photo_url(contact_id)).status_code == 204
    assert client.delete(photo_url(contact_id)).status_code == 404


def test_delete_photo_when_contact_has_none_returns_404(client, contact_id):
    assert client.delete(photo_url(contact_id)).status_code == 404


def test_delete_photo_for_unknown_contact_returns_404(client):
    assert client.delete(photo_url(9999)).status_code == 404


def test_deleting_the_contact_cascades_to_its_photo(client, contact_id, tiny_png):
    upload(client, contact_id, tiny_png)
    assert stored_photo_count() == 1

    assert client.delete(f"{BASE}/{contact_id}").status_code == 204

    assert stored_photo_count() == 0
    listing = client.get(BASE)
    assert listing.status_code == 200
    assert listing.json()["total"] == 0


# --- serialization ----------------------------------------------------------


def test_contact_without_photo_serializes_nulls(client, contact_id):
    body = client.get(f"{BASE}/{contact_id}").json()
    assert body["photo_url"] is None
    assert body["photo_updated_at"] is None


def test_list_includes_photo_fields(client, payload, tiny_png):
    with_photo = client.post(BASE, json=payload).json()["id"]
    without_photo = client.post(BASE, json={**payload, "email": "grace@example.com"}).json()["id"]
    upload(client, with_photo, tiny_png)

    items = {item["id"]: item for item in client.get(BASE).json()["items"]}
    assert items[with_photo]["photo_url"].startswith(f"{BASE}/{with_photo}/photo?v=")
    assert items[with_photo]["photo_updated_at"] is not None
    assert items[without_photo]["photo_url"] is None
    assert items[without_photo]["photo_updated_at"] is None


# --- app.photos unit tests --------------------------------------------------


def test_sniff_recognises_png(tiny_png):
    assert sniff_image_type(tiny_png) == "image/png"


def test_sniff_recognises_gif(tiny_gif):
    assert sniff_image_type(tiny_gif) == "image/gif"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01", "image/jpeg"),
        (b"GIF87a\x01\x00\x01\x00", "image/gif"),
        (b"GIF89a\x01\x00\x01\x00", "image/gif"),
        (b"RIFF\x24\x00\x00\x00WEBPVP8 ", "image/webp"),
    ],
)
def test_sniff_recognises_every_allowed_signature(data, expected):
    assert sniff_image_type(data) == expected


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not an image",
        b"\x89PNG",  # truncated PNG signature
        b"RIFF\x24\x00\x00\x00WAVEfmt ",  # a RIFF container, but not WEBP
        b"%PDF-1.7",
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",  # SVG is deliberately unsupported
    ],
)
def test_sniff_rejects_everything_else(data):
    assert sniff_image_type(data) is None


def test_photo_checksum_is_sha256_hex(tiny_png):
    digest = photo_checksum(tiny_png)
    assert len(digest) == 64
    assert digest == photo_checksum(tiny_png)
    assert digest != photo_checksum(tiny_png + b"\x00")


def test_read_within_limit_returns_the_whole_stream(tiny_png):
    assert read_within_limit(BytesIO(tiny_png), limit=MAX_PHOTO_BYTES, chunk_size=8) == tiny_png


def test_read_within_limit_raises_past_the_limit():
    with pytest.raises(PhotoTooLargeError):
        read_within_limit(BytesIO(b"x" * 101), limit=100, chunk_size=8)


def test_read_within_limit_accepts_exactly_the_limit():
    assert read_within_limit(BytesIO(b"x" * 100), limit=100, chunk_size=8) == b"x" * 100


# --- regressions ------------------------------------------------------------


def executed_statements(action):
    """Run `action`, returning every SQL statement it issued."""
    from sqlalchemy import event

    from app.database import engine

    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        action()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return statements


def test_conditional_get_does_not_read_the_blob(client, contact_id, tiny_png):
    """
    A 304 must not pay for the bytes it is telling the client not to re-download.

    The checksum behind the ETag is a plain column, so answering a conditional
    request should touch `contact_photos.data` not at all.
    """
    etag = upload(client, contact_id, tiny_png) and client.get(photo_url(contact_id)).headers["etag"]

    statements = executed_statements(
        lambda: client.get(photo_url(contact_id), headers={"If-None-Match": etag})
    )

    assert not any("contact_photos.data" in s for s in statements), statements


def test_serving_the_body_does_read_the_blob(client, contact_id, tiny_png):
    """The counterpart: an unconditional GET must still load the bytes."""
    upload(client, contact_id, tiny_png)

    statements = executed_statements(lambda: client.get(photo_url(contact_id)))

    assert any("contact_photos.data" in s for s in statements), statements


def test_first_upload_losing_a_race_replaces_instead_of_500(client, contact_id, tiny_png, tiny_gif):
    """
    Two requests uploading a contact's first photo can both see no photo and both
    insert. The unique constraint on `contact_id` fails the loser's commit, which
    must be recovered from rather than surfacing as a 500.

    The race is reproduced deterministically: a session reads the contact (seeing
    no photo), a second session inserts a photo behind its back, and only then does
    the first session commit.
    """
    from app import crud

    with SessionLocal() as slow:
        contact = crud.get_contact(slow, contact_id)
        assert contact.photo is None  # the read that goes stale

        # Another request wins the race and stores its photo first.
        assert upload(client, contact_id, tiny_gif).status_code == 200

        # The loser must still succeed, ending as the stored photo.
        crud.set_photo(slow, contact, data=tiny_png, content_type="image/png")

    assert stored_photo_count() == 1

    served = client.get(photo_url(contact_id))
    assert served.status_code == 200
    assert served.content == tiny_png
    assert served.headers["content-type"] == "image/png"
