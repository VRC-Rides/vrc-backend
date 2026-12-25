"""Which storage backs public and private files, from environment settings.

- local (default, development): public files under MEDIA_ROOT, private files under
  PRIVATE_MEDIA_ROOT (outside MEDIA_ROOT, streamed by the API after a permission check).
- s3: any S3-compatible service (AWS S3, Cloudflare R2, MinIO, ...). Car and sale photos
  go to a public-read bucket; identity, insurance, claim, trip and sale paperwork go to a
  private bucket with server-side encryption, downloaded through short-lived signed links
  that the API hands out only after its permission check.
"""

from django.core.exceptions import ImproperlyConfigured

STATIC = {'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage'}


def build_storages(*, STORAGE_BACKEND='local', S3_PUBLIC_BUCKET='', S3_PRIVATE_BUCKET='', S3_REGION='',
                   S3_ENDPOINT_URL='', S3_PUBLIC_CUSTOM_DOMAIN='', S3_SIGNED_URL_SECONDS=300,
                   S3_PRIVATE_KMS_KEY_ID='', S3_ADDRESSING_STYLE='', **_ignored) -> dict:
    backend = (STORAGE_BACKEND or 'local').strip().lower()
    if backend == 'local':
        return {
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'private': {'BACKEND': 'vrcrides.storage.LocalPrivateStorage'},
            'staticfiles': STATIC,
        }
    if backend != 's3':
        raise ImproperlyConfigured(f'STORAGE_BACKEND must be "local" or "s3", not {STORAGE_BACKEND!r}.')
    if not S3_PUBLIC_BUCKET or not S3_PRIVATE_BUCKET:
        raise ImproperlyConfigured('STORAGE_BACKEND=s3 needs S3_PUBLIC_BUCKET and S3_PRIVATE_BUCKET.')
    if S3_PUBLIC_BUCKET == S3_PRIVATE_BUCKET:
        raise ImproperlyConfigured('Use two different buckets: one public, one private.')
    common = {'region_name': S3_REGION or None, 'file_overwrite': False, 'default_acl': None,
              'signature_version': 's3v4'}
    if S3_ENDPOINT_URL:
        common['endpoint_url'] = S3_ENDPOINT_URL
    if S3_ADDRESSING_STYLE:
        common['addressing_style'] = S3_ADDRESSING_STYLE
    encryption = ({'ServerSideEncryption': 'aws:kms', 'SSEKMSKeyId': S3_PRIVATE_KMS_KEY_ID}
                  if S3_PRIVATE_KMS_KEY_ID else {'ServerSideEncryption': 'AES256'})
    public = {**common, 'bucket_name': S3_PUBLIC_BUCKET, 'querystring_auth': False,
              'object_parameters': {'CacheControl': 'public, max-age=31536000, immutable'}}
    if S3_PUBLIC_CUSTOM_DOMAIN:
        public['custom_domain'] = S3_PUBLIC_CUSTOM_DOMAIN
    private = {**common, 'bucket_name': S3_PRIVATE_BUCKET, 'querystring_auth': True,
               'querystring_expire': int(S3_SIGNED_URL_SECONDS or 300), 'custom_domain': None,
               'object_parameters': {**encryption, 'CacheControl': 'private, no-store'}}
    return {
        'default': {'BACKEND': 'storages.backends.s3.S3Storage', 'OPTIONS': public},
        'private': {'BACKEND': 'storages.backends.s3.S3Storage', 'OPTIONS': private},
        'staticfiles': STATIC,
    }
