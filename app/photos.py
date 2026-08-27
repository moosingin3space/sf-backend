"""
Profile-photo rules: size limits, allowed formats, and magic-byte sniffing.

Everything here is deliberately framework-free — plain functions over `bytes`
and file-like objects — so the rules can be unit-tested without an HTTP client
and reused outside the router (seeding, imports, a future CLI).
"""

import hashlib
from typing import IO

# 5 MiB. Large enough for a phone photo, small enough to keep in one row.
MAX_PHOTO_BYTES = 5 * 1024 * 1024

# Uploads are consumed in chunks so a hostile body can never be materialised
# in full before the limit is noticed.
CHUNK_SIZE = 64 * 1024

# Every signature this module recognises fits in the first 12 bytes.
SNIFF_BYTES = 12

# The only content types the API will ever store or serve back.
ALLOWED_CONTENT_TYPES: tuple[str, ...] = ("image/jpeg", "image/png", "image/webp", "image/gif")

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_GIF_MAGICS = (b"GIF87a", b"GIF89a")
_RIFF_MAGIC = b"RIFF"
_WEBP_MAGIC = b"WEBP"


class PhotoTooLargeError(Exception):
    """Raised when an upload exceeds the byte limit. The router maps this to `413`."""

    def __init__(self, limit: int = MAX_PHOTO_BYTES) -> None:
        super().__init__(f"Photo exceeds the {limit} byte limit")
        self.limit = limit


def sniff_image_type(data: bytes) -> str | None:
    """
    Return the image content type implied by `data`'s leading bytes.

    The client's declared `Content-Type` is never consulted: a browser (or an
    attacker) can claim anything, and serving a mislabelled blob back to other
    users is how content-sniffing bugs turn into stored XSS. Only the four
    formats in `ALLOWED_CONTENT_TYPES` are recognised; anything else — including
    empty input — returns `None`, which the router turns into `415`.
    """
    if data.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    if data.startswith(_GIF_MAGICS):
        return "image/gif"
    # WEBP is a RIFF container: "RIFF" <4-byte length> "WEBP".
    if data[0:4] == _RIFF_MAGIC and data[8:12] == _WEBP_MAGIC:
        return "image/webp"
    return None


def photo_checksum(data: bytes) -> str:
    """Return the sha256 hex digest used as the photo's ETag."""
    return hashlib.sha256(data).hexdigest()


def read_within_limit(
    stream: IO[bytes],
    *,
    limit: int = MAX_PHOTO_BYTES,
    chunk_size: int = CHUNK_SIZE,
) -> bytes:
    """
    Read `stream` to the end, raising `PhotoTooLargeError` once `limit` is passed.

    Reading proceeds a chunk at a time and stops at the first chunk that pushes
    the running total over the limit, so an oversized upload is rejected without
    ever being accumulated in full.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise PhotoTooLargeError(limit)
        chunks.append(chunk)
    return b"".join(chunks)
