"""Smaller copies of public car and sale photos, so a phone gets a card-sized picture and not the
full original. Three WebP widths are written next to the original (name_480.webp and so on) and
listed in the image row's `versions`. Only widths smaller than the original are made; when none
fits, the original is the only picture. Originals and private files are never touched."""

import io
import os

from django.core.files.base import ContentFile

WIDTHS = (480, 960, 1600)
QUALITY = 78


def version_name(original_name: str, width: int) -> str:
    stem, _ = os.path.splitext(original_name)
    return f'{stem}_{width}.webp'


def build_versions(image_field, *, widths=WIDTHS) -> dict[str, str]:
    """Write the missing smaller copies of an image file and return {"480": name, ...}.

    Safe to run again: a copy that already exists is kept. Returns what exists afterwards."""
    from PIL import Image, ImageOps

    storage, name = image_field.storage, image_field.name
    out: dict[str, str] = {}
    if not name or not storage.exists(name):
        return out
    wanted = {}
    for width in widths:
        derived = version_name(name, width)
        wanted[width] = derived
        if storage.exists(derived):
            out[str(width)] = derived
    missing = [w for w in widths if str(w) not in out]
    if not missing:
        return out
    try:
        with storage.open(name, 'rb') as handle, Image.open(handle) as source:
            image = ImageOps.exif_transpose(source)
            image.load()
    except (OSError, SyntaxError, ValueError):
        return out
    has_alpha = image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info)
    image = image.convert('RGBA' if has_alpha else 'RGB')
    for width in missing:
        if width >= image.width:
            continue
        height = max(1, round(image.height * width / image.width))
        buffer = io.BytesIO()
        image.resize((width, height), Image.Resampling.LANCZOS).save(buffer, 'WEBP', quality=QUALITY, method=4)
        out[str(width)] = storage.save(wanted[width], ContentFile(buffer.getvalue()))
    return out


def delete_versions(image_field) -> None:
    storage = image_field.storage
    names = [version_name(image_field.name, width) for width in WIDTHS] if image_field.name else []
    names += [email_name(image_field.name, size) for size in EMAIL_SIZES] if image_field.name else []
    for derived in names:
        if storage.exists(derived):
            storage.delete(derived)


# Email copies: JPEG (older mail apps do not show WebP) in one fixed 3:2 shape. The whole photo is fitted inside
# (never cropped), so a car is never cut off; any spare edge is filled with a quiet neutral colour.
EMAIL_SIZES = {'large': (1120, 746), 'thumb': (240, 160)}
EMAIL_FILL = (239, 234, 228)


def email_name(original_name: str, size: str) -> str:
    stem, _ = os.path.splitext(original_name)
    return f'{stem}_email_{size}.jpg'


def email_jpeg(image_field, size: str = 'large') -> str:
    """The stored name of the email copy of an image, made on first use. '' when the file cannot be read."""
    from PIL import Image, ImageOps

    storage, name = image_field.storage, image_field.name
    if not name:
        return ''
    derived = email_name(name, size)
    if storage.exists(derived):
        return derived
    try:
        with storage.open(name, 'rb') as handle, Image.open(handle) as source:
            image = ImageOps.exif_transpose(source)
            image.load()
    except (OSError, SyntaxError, ValueError):
        return ''
    box = EMAIL_SIZES[size]
    image = image.convert('RGB')
    image.thumbnail(box, Image.Resampling.LANCZOS)
    canvas = Image.new('RGB', box, EMAIL_FILL)
    canvas.paste(image, ((box[0] - image.width) // 2, (box[1] - image.height) // 2))
    buffer = io.BytesIO()
    canvas.save(buffer, 'JPEG', quality=82, optimize=True, progressive=True)
    return storage.save(derived, ContentFile(buffer.getvalue()))


def image_urls(image_field, versions, build_url) -> dict:
    """The URLs the API returns: url (original), thumb, medium, large and a srcset string.

    `build_url(name)` turns a stored name into an absolute URL. A size with no copy falls back to the
    next larger copy, then to the original."""
    versions = versions or {}
    original = build_url(image_field.name)
    ordered = [(w, versions[str(w)]) for w in WIDTHS if str(w) in versions]

    def pick(width):
        for w, stored in ordered:
            if w >= width:
                return build_url(stored)
        return original

    return {
        'url': original,
        'thumb': pick(480),
        'medium': pick(960),
        'large': pick(1600),
        'srcset': ', '.join(f'{build_url(stored)} {w}w' for w, stored in ordered),
    }
