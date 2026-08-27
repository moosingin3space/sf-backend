from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import Contact, ContactPhoto
from app.photos import photo_checksum
from app.schemas import ContactCreate, ContactReplace, ContactUpdate

SORTABLE_FIELDS = ("id", "first_name", "last_name", "email", "company", "created_at", "updated_at")


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def get_contact(db: Session, contact_id: int) -> Contact | None:
    # Fetch the photo row in the same round trip — every ContactRead reads
    # `photo_updated_at`, so a lazy load here would be a guaranteed second query.
    # `data` stays deferred, so this costs metadata only, never the blob.
    return db.get(Contact, contact_id, options=[selectinload(Contact.photo)])


def get_contact_by_email(db: Session, email: str) -> Contact | None:
    stmt = select(Contact).where(func.lower(Contact.email) == _normalize_email(email))
    return db.execute(stmt).scalar_one_or_none()


def count_contacts(db: Session) -> int:
    return db.execute(select(func.count()).select_from(Contact)).scalar_one()


def list_contacts(
    db: Session,
    *,
    search: str | None = None,
    limit: int = 50,
    offset: int = 0,
    sort_by: str = "id",
    order: str = "asc",
) -> tuple[list[Contact], int]:
    """Return (page of contacts, total matching count)."""
    # `selectinload` turns what would be one photo query per row into a single
    # extra query for the whole page. The blob column is deferred, so the photos
    # come back as metadata only — listing contacts never reads image bytes.
    stmt = select(Contact).options(selectinload(Contact.photo))

    if search:
        pattern = f"%{search.strip().lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Contact.first_name).like(pattern),
                func.lower(Contact.last_name).like(pattern),
                func.lower(Contact.email).like(pattern),
                func.lower(func.coalesce(Contact.company, "")).like(pattern),
                func.lower(func.coalesce(Contact.phone, "")).like(pattern),
            )
        )

    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()

    if sort_by not in SORTABLE_FIELDS:
        sort_by = "id"
    column = getattr(Contact, sort_by)
    stmt = stmt.order_by(column.desc() if order == "desc" else column.asc())

    items = db.execute(stmt.limit(limit).offset(offset)).scalars().all()
    return list(items), total


def create_contact(db: Session, payload: ContactCreate) -> Contact:
    data = payload.model_dump()
    data["email"] = _normalize_email(data["email"])
    contact = Contact(**data)
    db.add(contact)
    db.commit()
    db.refresh(contact)
    return contact


def replace_contact(db: Session, contact: Contact, payload: ContactReplace) -> Contact:
    for field, value in payload.model_dump().items():
        setattr(contact, field, _normalize_email(value) if field == "email" else value)
    db.commit()
    db.refresh(contact)
    return contact


def update_contact(db: Session, contact: Contact, payload: ContactUpdate) -> Contact:
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(contact, field, _normalize_email(value) if field == "email" else value)
    db.commit()
    db.refresh(contact)
    return contact


def delete_contact(db: Session, contact: Contact) -> None:
    # Any contact_photos row goes with it, via ON DELETE CASCADE.
    db.delete(contact)
    db.commit()


def get_photo(db: Session, contact_id: int) -> ContactPhoto | None:
    """
    Return a contact's photo row, or `None` if it has none.

    The blob column stays deferred: callers get the metadata (type, size, checksum,
    timestamps) for free and reach for `load_photo_data` only when they are about
    to write the bytes into a response.
    """
    stmt = select(ContactPhoto).where(ContactPhoto.contact_id == contact_id)
    return db.execute(stmt).scalar_one_or_none()


def load_photo_data(db: Session, photo: ContactPhoto) -> bytes:
    """
    Load the deferred blob for a photo that was fetched as metadata only.

    Kept separate from `get_photo` so the bytes are read at the point a response
    body is actually going to be written — a conditional request that answers
    `304` must never pay for them.
    """
    db.refresh(photo, ["data"])
    return photo.data


def _apply_photo(photo: ContactPhoto, data: bytes, content_type: str) -> None:
    photo.content_type = content_type
    photo.byte_size = len(data)
    photo.checksum = photo_checksum(data)
    photo.data = data


def set_photo(db: Session, contact: Contact, *, data: bytes, content_type: str) -> Contact:
    """
    Attach `data` to `contact` as its profile photo, replacing any existing one.

    An upsert rather than a create: a contact has at most one photo, so re-uploading
    overwrites in place and bumps `updated_at` — which is what moves the `?v=`
    cache-buster in `photo_url` and the ETag served by `GET .../photo`.

    Two requests uploading a first photo for the same contact can both see no photo
    and both try to insert one. The unique constraint on `contact_id` is what makes
    that safe: the loser's commit fails, and rather than surfacing an `IntegrityError`
    as a `500` it re-reads the row that won and replaces it, which is the same result
    the two uploads would have produced had they arrived in sequence.
    """
    photo = contact.photo
    if photo is None:
        photo = ContactPhoto(contact_id=contact.id)
        contact.photo = photo
        db.add(photo)

    _apply_photo(photo, data, content_type)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = get_photo(db, contact.id)
        if winner is None:
            # The conflict was not the one described above; do not swallow it.
            raise
        _apply_photo(winner, data, content_type)
        db.commit()

    db.refresh(contact)
    return contact


def delete_photo(db: Session, photo: ContactPhoto) -> None:
    db.delete(photo)
    db.commit()
