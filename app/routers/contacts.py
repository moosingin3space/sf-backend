from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Path,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.orm import Session

from app import crud
from app.database import get_db
from app.models import Contact, ContactPhoto
from app.photos import (
    ALLOWED_CONTENT_TYPES,
    MAX_PHOTO_BYTES,
    PhotoTooLargeError,
    read_within_limit,
    sniff_image_type,
)
from app.schemas import (
    ContactCreate,
    ContactPage,
    ContactRead,
    ContactReplace,
    ContactUpdate,
    ErrorResponse,
)

router = APIRouter(prefix="/api/v1/contacts", tags=["contacts"])

CONTACT_ID = Path(description="Identifier returned when the contact was created.", examples=[1], ge=1)

NOT_FOUND = {
    "model": ErrorResponse,
    "description": "No contact exists with that id.",
    "content": {"application/json": {"example": {"detail": "Contact 42 not found"}}},
}
EMAIL_CONFLICT = {
    "model": ErrorResponse,
    "description": "Another contact already uses that email address.",
    "content": {"application/json": {"example": {"detail": "Email ada@example.com is already in use"}}},
}
PHOTO_NOT_FOUND = {
    "model": ErrorResponse,
    "description": "No contact exists with that id, or the contact has no photo.",
    "content": {
        "application/json": {
            "examples": {
                "unknown_contact": {
                    "summary": "No such contact",
                    "value": {"detail": "Contact 42 not found"},
                },
                "no_photo": {
                    "summary": "Contact exists but has no photo",
                    "value": {"detail": "Contact 42 has no photo"},
                },
            }
        }
    },
}
PHOTO_TOO_LARGE = {
    "model": ErrorResponse,
    "description": f"The uploaded file is larger than the {MAX_PHOTO_BYTES} byte limit.",
    "content": {
        "application/json": {"example": {"detail": f"Photo exceeds the {MAX_PHOTO_BYTES} byte limit"}}
    },
}
UNSUPPORTED_PHOTO = {
    "model": ErrorResponse,
    "description": (
        "The uploaded bytes are not one of the supported image formats. The declared "
        "`Content-Type` is ignored — this is decided by inspecting the file itself."
    ),
    "content": {
        "application/json": {
            "example": {"detail": f"Unsupported image format; expected one of: {', '.join(ALLOWED_CONTENT_TYPES)}"}
        }
    },
}
PHOTO_BYTES = {
    "description": "The stored image, served with its sniffed content type and an ETag.",
    "content": {"image/*": {}},
}
PHOTO_NOT_MODIFIED = {
    "description": "The client's `If-None-Match` matches the current ETag; no body is sent.",
}

PHOTO_CACHE_CONTROL = "private, max-age=0, must-revalidate"

IF_NONE_MATCH = Header(
    default=None,
    alias="If-None-Match",
    description="ETag previously served for this photo. A match returns `304` with no body.",
    examples=['"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"'],
)


def _get_or_404(db: Session, contact_id: int) -> Contact:
    contact = crud.get_contact(db, contact_id)
    if contact is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Contact {contact_id} not found")
    return contact


def _reject_duplicate_email(db: Session, email: str, *, exclude_id: int | None = None) -> None:
    existing = crud.get_contact_by_email(db, email)
    if existing is not None and existing.id != exclude_id:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Email {email} is already in use")


def _get_photo_or_404(db: Session, contact_id: int) -> ContactPhoto:
    # Check the contact first so "no such contact" and "no photo yet" produce
    # distinguishable messages, even though both are 404s to the client.
    _get_or_404(db, contact_id)
    photo = crud.get_photo(db, contact_id)
    if photo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Contact {contact_id} has no photo")
    return photo


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Whether an `If-None-Match` header covers `etag` (an already-quoted value)."""
    if not if_none_match:
        return False
    for candidate in if_none_match.split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == etag:
            return True
    return False


@router.post(
    "",
    response_model=ContactRead,
    status_code=status.HTTP_201_CREATED,
    operation_id="createContact",
    summary="Create a contact",
    response_description="The stored contact, including its new id and timestamps.",
    responses={status.HTTP_409_CONFLICT: EMAIL_CONFLICT},
)
def create_contact(payload: ContactCreate, db: Session = Depends(get_db)) -> Contact:
    """
    Store a new contact.

    `first_name`, `last_name`, and `email` are required; every other field is
    optional. The email must be unique — a duplicate (compared case-insensitively)
    is rejected with `409 Conflict` rather than creating a second record.
    """
    _reject_duplicate_email(db, payload.email)
    return crud.create_contact(db, payload)


@router.get(
    "",
    response_model=ContactPage,
    operation_id="listContacts",
    summary="List contacts",
    response_description="A page of contacts plus the total number of matches.",
)
def list_contacts(
    db: Session = Depends(get_db),
    search: str | None = Query(
        default=None,
        description=(
            "Case-insensitive substring match against first name, last name, "
            "email, company, and phone. Omit to return everything."
        ),
        examples=["lovelace"],
    ),
    limit: int = Query(default=50, ge=1, le=200, description="Maximum contacts to return (1–200)."),
    offset: int = Query(default=0, ge=0, description="Number of contacts to skip, for paging."),
    sort_by: str = Query(
        default="id",
        pattern=f"^({'|'.join(crud.SORTABLE_FIELDS)})$",
        description=f"Field to sort on. One of: {', '.join(crud.SORTABLE_FIELDS)}.",
    ),
    order: str = Query(default="asc", pattern="^(asc|desc)$", description="Sort direction: `asc` or `desc`."),
) -> ContactPage:
    """
    List contacts with optional search, sorting, and pagination.

    Results are wrapped in an object rather than returned as a bare array, so
    `total` tells you how many contacts match regardless of `limit`/`offset`.
    An unrecognised `sort_by` is rejected with `422` — sort fields are validated
    against an allow-list, never interpolated into SQL.
    """
    items, total = crud.list_contacts(
        db, search=search, limit=limit, offset=offset, sort_by=sort_by, order=order
    )
    return ContactPage(
        items=[ContactRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{contact_id}",
    response_model=ContactRead,
    operation_id="getContact",
    summary="Get a contact",
    response_description="The requested contact.",
    responses={status.HTTP_404_NOT_FOUND: NOT_FOUND},
)
def get_contact(contact_id: int = CONTACT_ID, db: Session = Depends(get_db)) -> Contact:
    """Fetch a single contact by its id."""
    return _get_or_404(db, contact_id)


@router.put(
    "/{contact_id}",
    response_model=ContactRead,
    operation_id="replaceContact",
    summary="Replace a contact",
    response_description="The contact after replacement.",
    responses={status.HTTP_404_NOT_FOUND: NOT_FOUND, status.HTTP_409_CONFLICT: EMAIL_CONFLICT},
)
def replace_contact(
    payload: ContactReplace,
    contact_id: int = CONTACT_ID,
    db: Session = Depends(get_db),
) -> Contact:
    """
    Replace every field of an existing contact.

    This is a true `PUT`: optional fields you leave out of the body are cleared
    to `null`. To change a subset of fields, use `PATCH` instead.
    """
    contact = _get_or_404(db, contact_id)
    _reject_duplicate_email(db, payload.email, exclude_id=contact_id)
    return crud.replace_contact(db, contact, payload)


@router.patch(
    "/{contact_id}",
    response_model=ContactRead,
    operation_id="updateContact",
    summary="Partially update a contact",
    response_description="The contact after the update.",
    responses={status.HTTP_404_NOT_FOUND: NOT_FOUND, status.HTTP_409_CONFLICT: EMAIL_CONFLICT},
)
def update_contact(
    payload: ContactUpdate,
    contact_id: int = CONTACT_ID,
    db: Session = Depends(get_db),
) -> Contact:
    """
    Update only the fields present in the request body.

    Fields you omit keep their current value. Re-sending a contact's own email
    address is allowed; using an email that belongs to a different contact
    returns `409 Conflict`.
    """
    contact = _get_or_404(db, contact_id)
    if payload.email is not None:
        _reject_duplicate_email(db, payload.email, exclude_id=contact_id)
    return crud.update_contact(db, contact, payload)


@router.delete(
    "/{contact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteContact",
    summary="Delete a contact",
    response_description="Deleted; the response has no body.",
    responses={
        status.HTTP_204_NO_CONTENT: {"description": "Deleted; the response has no body."},
        status.HTTP_404_NOT_FOUND: NOT_FOUND,
    },
)
def delete_contact(contact_id: int = CONTACT_ID, db: Session = Depends(get_db)) -> Response:
    """
    Permanently delete a contact.

    Deletion is not idempotent here: a second call for the same id returns `404`.
    """
    contact = _get_or_404(db, contact_id)
    crud.delete_contact(db, contact)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/{contact_id}/photo",
    response_model=ContactRead,
    operation_id="setContactPhoto",
    summary="Upload or replace a contact's photo",
    response_description="The contact, now carrying a `photo_url` and `photo_updated_at`.",
    responses={
        status.HTTP_404_NOT_FOUND: NOT_FOUND,
        status.HTTP_413_CONTENT_TOO_LARGE: PHOTO_TOO_LARGE,
        status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: UNSUPPORTED_PHOTO,
    },
)
def set_contact_photo(
    file: UploadFile = File(
        ...,
        description=(
            f"The image to store, as `multipart/form-data`. At most {MAX_PHOTO_BYTES} bytes; "
            f"must really be one of {', '.join(ALLOWED_CONTENT_TYPES)}."
        ),
    ),
    contact_id: int = CONTACT_ID,
    db: Session = Depends(get_db),
) -> Contact:
    """
    Upload the contact's profile photo, replacing any photo already stored.

    This is an upsert, so it is safe to call repeatedly — there is no separate
    "create photo" endpoint and no `409` for a contact that already has one.

    The file is read in chunks and abandoned as soon as it passes
    the size limit, so an oversized upload is never accumulated in full.

    **The declared `Content-Type` is ignored.** The stored type is derived from the
    file's magic bytes, so a GIF uploaded as `image/png` is stored — and later
    served — as `image/gif`. Bytes matching no supported signature (including an
    empty file) are rejected with `415`.

    Uploading does not touch the contact's own `updated_at`; watch
    `photo_updated_at` instead.
    """
    contact = _get_or_404(db, contact_id)

    try:
        data = read_within_limit(file.file)
    except PhotoTooLargeError as exc:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(exc)) from exc

    content_type = sniff_image_type(data)
    if content_type is None:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            f"Unsupported image format; expected one of: {', '.join(ALLOWED_CONTENT_TYPES)}",
        )

    return crud.set_photo(db, contact, data=data, content_type=content_type)


@router.get(
    "/{contact_id}/photo",
    response_class=Response,
    operation_id="getContactPhoto",
    summary="Download a contact's photo",
    response_description="The stored image bytes.",
    responses={
        status.HTTP_200_OK: PHOTO_BYTES,
        status.HTTP_304_NOT_MODIFIED: PHOTO_NOT_MODIFIED,
        status.HTTP_404_NOT_FOUND: PHOTO_NOT_FOUND,
    },
)
def get_contact_photo(
    contact_id: int = CONTACT_ID,
    if_none_match: str | None = IF_NONE_MATCH,
    db: Session = Depends(get_db),
) -> Response:
    """
    Serve the contact's photo as raw image bytes.

    Unlike every other endpoint here the response is **not** JSON: the body is the
    image itself, with `Content-Type` set to the format sniffed at upload time.

    The `ETag` is the sha256 of the stored bytes, and `Cache-Control` asks clients
    to revalidate on every use. Send the ETag back as `If-None-Match` and an
    unchanged photo answers `304 Not Modified` with no body.

    A contact that exists but has never had a photo uploaded returns `404`, the
    same as an unknown id.
    """
    # Metadata only so far. The checksum that answers a conditional request is a
    # plain column, so a 304 never has to read the blob it is telling the client
    # not to re-download.
    photo = _get_photo_or_404(db, contact_id)
    etag = f'"{photo.checksum}"'

    if _etag_matches(if_none_match, etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={"ETag": etag, "Cache-Control": PHOTO_CACHE_CONTROL},
        )

    return Response(
        content=crud.load_photo_data(db, photo),
        media_type=photo.content_type,
        headers={
            "Content-Length": str(photo.byte_size),
            "ETag": etag,
            "Cache-Control": PHOTO_CACHE_CONTROL,
        },
    )


@router.delete(
    "/{contact_id}/photo",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteContactPhoto",
    summary="Delete a contact's photo",
    response_description="Deleted; the response has no body.",
    responses={
        status.HTTP_204_NO_CONTENT: {"description": "Deleted; the response has no body."},
        status.HTTP_404_NOT_FOUND: PHOTO_NOT_FOUND,
    },
)
def delete_contact_photo(contact_id: int = CONTACT_ID, db: Session = Depends(get_db)) -> Response:
    """
    Remove the contact's photo, leaving the contact itself untouched.

    Afterwards `photo_url` and `photo_updated_at` read back as `null` and
    `GET .../photo` returns `404`. Like deleting a contact this is not idempotent:
    a second call returns `404`.
    """
    photo = _get_photo_or_404(db, contact_id)
    crud.delete_photo(db, photo)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
