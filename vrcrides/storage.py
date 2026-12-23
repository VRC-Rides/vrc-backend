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
        ext = os.path.splitext(filename)[1].lower()[:10]
        owner = getattr(instance, 'user_id', None) or getattr(instance, 'booking_id', None) or 'x'
        return f'{self.prefix}/{owner}/{uuid.uuid4().hex}{ext}'

    def __eq__(self, other):
        return isinstance(other, PrivateUploadTo) and other.prefix == self.prefix


def private_upload_to(prefix: str) -> PrivateUploadTo:
    return PrivateUploadTo(prefix)


def validate_private_upload(file, *, photos_only: bool = False) -> None:
    if file is None:
        return
    allowed = ALLOWED_PHOTO_TYPES if photos_only else ALLOWED_DOC_TYPES
    content_type = getattr(file, 'content_type', '') or ''
    if content_type and content_type not in allowed:
        raise ValidationError(f'Unsupported file type "{content_type}". Allowed: {", ".join(sorted(allowed))}.')
    size = getattr(file, 'size', 0) or 0
    if size > settings.PRIVATE_UPLOAD_MAX_BYTES:
        raise ValidationError(f'File is too large (max {settings.PRIVATE_UPLOAD_MAX_BYTES // (1024 * 1024)} MB).')


def private_file_response(field_file):
    if not field_file:
        from django.http import Http404

        raise Http404('No file.')
    response = FileResponse(field_file.open('rb'), as_attachment=False)
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response
