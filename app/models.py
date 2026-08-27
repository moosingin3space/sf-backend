from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, LargeBinary, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Contact(Base):
    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    first_name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False, unique=True, index=True)
    phone: Mapped[str | None] = mapped_column(String(40))

    company: Mapped[str | None] = mapped_column(String(200))
    job_title: Mapped[str | None] = mapped_column(String(200))

    address: Mapped[str | None] = mapped_column(String(300))
    city: Mapped[str | None] = mapped_column(String(120))
    state: Mapped[str | None] = mapped_column(String(120))
    postal_code: Mapped[str | None] = mapped_column(String(20))
    country: Mapped[str | None] = mapped_column(String(120))

    notes: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
        nullable=False,
    )

    # One optional profile photo, stored in its own table so the blob never
    # rides along on a contact SELECT. `passive_deletes` lets the database's
    # ON DELETE CASCADE do the work instead of loading the row to delete it.
    photo: Mapped["ContactPhoto | None"] = relationship(
        back_populates="contact",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def has_photo(self) -> bool:
        """Whether a profile photo has been uploaded for this contact."""
        return self.photo is not None

    @property
    def photo_updated_at(self) -> datetime | None:
        """When the profile photo was last replaced, or `None` if there is none."""
        return self.photo.updated_at if self.photo is not None else None

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Contact id={self.id} email={self.email!r}>"


class ContactPhoto(Base):
    """
    A contact's profile photo: the raw bytes plus what is needed to serve them.

    Kept out of `contacts` on purpose. Listing contacts must never drag megabytes
    of image data through the database, so the blob lives in a separate row *and*
    its `data` column is deferred — even loading a `ContactPhoto` leaves the bytes
    behind until something actually reads them.
    """

    __tablename__ = "contact_photos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    contact_id: Mapped[int] = mapped_column(
        ForeignKey("contacts.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )

    # The *sniffed* type, never the one the client declared.
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    # sha256 hex digest of `data`, served as the ETag.
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)

    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, deferred=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
        nullable=False,
    )

    contact: Mapped["Contact"] = relationship(back_populates="photo")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<ContactPhoto contact_id={self.contact_id} type={self.content_type!r} bytes={self.byte_size}>"
