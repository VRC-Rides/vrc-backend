"""
Private file storage for identity, ownership, insurance, sale paperwork and trip
photos, upload checks, and photo cleaning.

Private files are only returned by authenticated download views after a permission
check: streamed from PRIVATE_MEDIA_ROOT in development, or answered with a
short-lived signed link to the private, encrypted S3 bucket (STORAGE_BACKEND=s3).
See vrcrides/storage_config.py.
"""

import io
import os
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, Storage, storages
from django.http import FileResponse, HttpResponseRedirect
from django.utils.deconstruct import deconstructible

from .storage_config import build_storages  # noqa: F401 - re-exported for settings/tests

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


class LocalPrivateStorage(FileSystemStorage):
    """Development: files under PRIVATE_MEDIA_ROOT, never under MEDIA_ROOT, no URL."""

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


@deconstructible
class PrivateStorage(Storage):
    """The storage that private FileFields name in their migrations. It forwards every call to
    STORAGES["private"] (local disk or the private S3 bucket), chosen at run time."""

    @property
    def backend(self):
        return storages['private']

    def open(self, name, mode='rb'):
        return self.backend.open(name, mode)

    def save(self, name, content, max_length=None):
        return self.backend.save(name, content, max_length=max_length)

    def delete(self, name):
        return self.backend.delete(name)

    def exists(self, name):
        return self.backend.exists(name)

    def listdir(self, path):
        return self.backend.listdir(path)

    def size(self, name):
        return self.backend.size(name)

    def path(self, name):
        return self.backend.path(name)

    def url(self, name, **kwargs):
        if not is_signed_url_storage(self.backend):
            raise ValueError('Private files have no public URL.')
        return self.backend.url(name, **kwargs)

    def generate_filename(self, filename):
        return self.backend.generate_filename(filename)

    def get_available_name(self, name, max_length=None):
        return self.backend.get_available_name(name, max_length=max_length)

    def get_valid_name(self, name):
        return self.backend.get_valid_name(name)

    def get_modified_time(self, name):
        return self.backend.get_modified_time(name)

    def get_created_time(self, name):
        return self.backend.get_created_time(name)

    def get_accessed_time(self, name):
        return self.backend.get_accessed_time(name)


def is_signed_url_storage(backend) -> bool:
    return bool(getattr(backend, 'querystring_auth', False))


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
    """Serve a private file (call only after the permission check).

    Local disk: streamed with a type taken from its bytes, sandboxed, never as HTML.
    Files stored before upload checks were tightened may have any extension, so the
    stored name is not trusted: unknown content is sent as an octet-stream download.

    S3: a 302 to a signed link that expires after S3_SIGNED_URL_SECONDS, on the bucket's
    own domain (never ours), with the type and download behaviour fixed by the link."""
    if not field_file:
        from django.http import Http404

        raise Http404('No file.')
    backend = getattr(field_file.storage, 'backend', field_file.storage)
    if is_signed_url_storage(backend):
        content_type = TYPE_FOR_EXTENSION.get(safe_extension(field_file.name), 'application/octet-stream')
        inline = content_type in ALLOWED_PHOTO_TYPES
        ext = EXTENSION_FOR_TYPE.get(content_type, '')
        disposition = f'{"inline" if inline else "attachment"}; filename="document{ext}"'
        url = backend.url(field_file.name, parameters={
            'ResponseContentType': content_type, 'ResponseContentDisposition': disposition,
            'ResponseCacheControl': 'private, no-store',
        })
        response = HttpResponseRedirect(url)
        response['Cache-Control'] = 'private, no-store'
        response['Referrer-Policy'] = 'no-referrer'
        return response
    handle = field_file.open('rb')
    content_type = sniff_type(handle) or 'application/octet-stream'
    inline = content_type in ALLOWED_PHOTO_TYPES
    ext = EXTENSION_FOR_TYPE.get(content_type, '')
    response = FileResponse(handle, as_attachment=not inline, filename=f'document{ext}', content_type=content_type)
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "sandbox; default-src 'none'; img-src 'self'"
    return response


# ---- photo cleaning -------------------------------------------------------------

PUBLIC_PHOTO_MAX_SIDE = 2048  # car and sale photos
PRIVATE_PHOTO_MAX_SIDE = 2048  # trip and claim photos
DOCUMENT_PHOTO_MAX_SIDE = 3000  # licence, ID, insurance: keep small print legible
MAX_PHOTO_PIXELS = 80_000_000  # refuse decompression bombs before decoding


def clean_photo(file, *, max_side: int = 2048, name: str = 'photo') -> ContentFile:
    """Decode an uploaded photo, apply the camera rotation, shrink it so the longest side is at
    most `max_side`, and re-encode it without any metadata (EXIF, GPS location, ICC, XMP).

    PNG stays PNG and WebP stays WebP; JPEG and HEIC (iPhone) become JPEG."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except ImportError:  # pragma: no cover - HEIC then fails as an unreadable image
        pass
    try:
        file.seek(0)
    except (AttributeError, OSError):
        pass
    try:
        with Image.open(file) as source:
            source_format = (source.format or '').upper()
            if source.width * source.height > MAX_PHOTO_PIXELS:
                raise ValidationError('This photo is too large to process. Upload a smaller photo.')
            image = ImageOps.exif_transpose(source)
            image.load()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ValidationError('This file is not a readable photo.') from exc
    has_alpha = image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info)
    if max(image.size) > max_side:
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    if source_format == 'PNG':
        image.convert('RGBA' if has_alpha else 'RGB').save(out, 'PNG', optimize=True)
        ext = '.png'
    elif source_format == 'WEBP':
        image.convert('RGBA' if has_alpha else 'RGB').save(out, 'WEBP', quality=85)
        ext = '.webp'
    else:
        image.convert('RGB').save(out, 'JPEG', quality=85, optimize=True, progressive=True)
        ext = '.jpg'
    return ContentFile(out.getvalue(), name=f'{name}{ext}')
