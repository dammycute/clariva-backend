"""Where finished backup files are kept: a Cloudflare R2 bucket (it speaks the S3 protocol).

The file is already locked with the admin's passphrase before it gets here. The bucket is private; the only way
to a file is a signed link that works for a few minutes. Without R2 settings, `configured()` is False and the
Backup button keeps downloading straight from the request, as before.

Tests (and anyone without a bucket) can set `BACKUP_STORE = 'memory'`.
"""
from django.conf import settings

LINK_SECONDS = 15 * 60
KEEP_DAYS = 7

_MEMORY = {}                 # key -> bytes, for BACKUP_STORE = 'memory'


def configured():
    if getattr(settings, 'BACKUP_STORE', '') == 'memory':
        return True
    return all(getattr(settings, name, '') for name in ('R2_ACCOUNT_ID', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_BUCKET'))


def _client():
    import boto3
    from botocore.config import Config
    return boto3.client(
        's3',
        endpoint_url=f'https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com',
        aws_access_key_id=settings.R2_ACCESS_KEY_ID,
        aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
        region_name='auto',
        config=Config(signature_version='s3v4', retries={'max_attempts': 3}),
    )


def put(key, data):
    if getattr(settings, 'BACKUP_STORE', '') == 'memory':
        _MEMORY[key] = data
        return
    _client().put_object(Bucket=settings.R2_BUCKET, Key=key, Body=data, ContentType='application/json')


def link(key, filename):
    """A signed download link that stops working after fifteen minutes."""
    if getattr(settings, 'BACKUP_STORE', '') == 'memory':
        return f'memory://{key}'
    return _client().generate_presigned_url(
        'get_object', ExpiresIn=LINK_SECONDS,
        Params={'Bucket': settings.R2_BUCKET, 'Key': key,
                'ResponseContentDisposition': f'attachment; filename="{filename}"'})


def remove(key):
    if getattr(settings, 'BACKUP_STORE', '') == 'memory':
        _MEMORY.pop(key, None)
        return
    _client().delete_object(Bucket=settings.R2_BUCKET, Key=key)
