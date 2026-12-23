"""
Private file storage for identity, ownership, insurance, sale paperwork and trip
photos. Files live under PRIVATE_MEDIA_ROOT (outside MEDIA_ROOT), have no public
URL, and are only returned by authenticated download views after a permission
check. In production, point PRIVATE_MEDIA_ROOT at an encrypted volume or swap
this class for a private object-storage bucket (see GO_LIVE_READINESS.md).
"""

import os
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.http import FileResponse
from django.utils.deconstruct import deconstructible

ALLOWED_DOC_TYPES = {'image/jpeg', 'image/png', 'image/webp', 'image/heic', 'application/pdf'}
ALLOWED_PHOTO_TYPES = {'image/jpeg', 'image/png', 'image/webp', 'image/heic'}
EXTENSION_FOR_TYPE = {
    'image/jpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp', 'image/heic': '.heic',
    'application/pdf': '.pdf',
}
TYPE_FOR_EXTENSION = {ext: t for t, ext in EXTENSION_FOR_TYPE.items()} | {'.jpeg': 'image/jpeg'}


def sniff_type(file) -> str | None:
    """The file's real type from its first bytes (never the name or the browser's claim)."""
    try:
        pos = file.tell()
    except (AttributeError, OSError):
        pos = None
    try:
        file.seek(0)
        head = file.read(16)
    finally:
        if pos is not None:
            file.seek(pos)
    if isinstance(head, str):
        head = head.encode('latin-1')
    if head.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'image/webp'
    if head[4:8] == b'ftyp' and head[8:12] in (b'heic', b'heix', b'hevc', b'heim', b'heis', b'mif1', b'msf1'):
        return 'image/heic'
    if head.startswith(b'%PDF-'):
        return 'application/pdf'
    return None


def safe_extension(filename: str) -> str:
    """Keep an extension only if it is one of the allowed types (never .html, .svg, ...)."""
    ext = os.path.splitext(filename or '')[1].lower()
    return ext if ext in TYPE_FOR_EXTENSION else ''


def validate_image_upload(file, *, max_bytes: int) -> str:
    """Public car / sale photos: the bytes must be an image. Returns the real type."""
    detected = sniff_type(file)
    if detected not in ALLOWED_PHOTO_TYPES:
        raise ValidationError(f'Upload a photo ({", ".join(sorted(ALLOWED_PHOTO_TYPES))}).')
    size = getattr(file, 'size', 0) or 0
    if size > max_bytes:
        raise ValidationError(f'Image is too large ({size} bytes). Maximum allowed is {max_bytes} bytes.')
    return detected


@deconstructible
class PrivateStorage(FileSystemStorage):
    def __init__(self, **kwargs):
        super().__init__(location=None, base_url=None, **kwargs)

    @property
    def base_location(self):
        return str(settings.PRIVATE_MEDIA_ROOT)

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def url(self, name):  # never expose a URL
        raise ValueError('Private files have no public URL.')


private_storage = PrivateStorage()


@deconstructible
class PrivateUploadTo:
    """upload_to with random file names: the original name (which may contain PII) is not kept."""

    def __init__(self, prefix: str):
        self.prefix = prefix

    def __call__(self, instance, filename):
        ext = safe_extension(filename)
        owner = getattr(instance, 'user_id', None) or getattr(instance, 'booking_id', None) or 'x'
        return f'{self.prefix}/{owner}/{uuid.uuid4().hex}{ext}'

    def __eq__(self, other):
        return isinstance(other, PrivateUploadTo) and other.prefix == self.prefix


def private_upload_to(prefix: str) -> PrivateUploadTo:
    return PrivateUploadTo(prefix)


def validate_private_upload(file, *, photos_only: bool = False) -> None:
    """Accept only allowed types, judged by the file's bytes; the claimed type must not contradict them."""
    if file is None:
        return
    allowed = ALLOWED_PHOTO_TYPES if photos_only else ALLOWED_DOC_TYPES
    detected = sniff_type(file)
    if detected not in allowed:
        raise ValidationError(f'Unsupported file. Allowed: {", ".join(sorted(allowed))}.')
    claimed = getattr(file, 'content_type', '') or ''
    if claimed and claimed not in allowed:
        raise ValidationError(f'Unsupported file type "{claimed}". Allowed: {", ".join(sorted(allowed))}.')
    size = getattr(file, 'size', 0) or 0
    if size > settings.PRIVATE_UPLOAD_MAX_BYTES:
        raise ValidationError(f'File is too large (max {settings.PRIVATE_UPLOAD_MAX_BYTES // (1024 * 1024)} MB).')


def private_file_response(field_file):
    """Serve a private file with a type taken from its bytes, sandboxed, never as HTML.

    Files stored before upload checks were tightened may have any extension, so the
    stored name is not trusted: unknown content is sent as an octet-stream download."""
    if not field_file:
        from django.http import Http404

        raise Http404('No file.')
    handle = field_file.open('rb')
    content_type = sniff_type(handle) or 'application/octet-stream'
    inline = content_type in ALLOWED_PHOTO_TYPES
    ext = EXTENSION_FOR_TYPE.get(content_type, '')
    response = FileResponse(handle, as_attachment=not inline, filename=f'document{ext}', content_type=content_type)
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "sandbox; default-src 'none'; img-src 'self'"
    return response
