"""The hub installer offered to school admins. The file stays private in the R2 bucket; each look makes one link that
stops working after a few minutes. Nothing about the bucket or the keys is sent to the browser."""
from urllib.parse import urlparse

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings

LINK_SECONDS = 300
FILENAME = 'Clarriva Hub Setup.exe'


def _bucket():
    """(bucket name, endpoint address or ''): the setting may be a plain name or the bucket's full address."""
    value = (settings.HUB_INSTALLER_BUCKET or '').strip()
    if '://' not in value:
        return value, ''
    parsed = urlparse(value)
    return parsed.path.strip('/').split('/')[0], f'{parsed.scheme}://{parsed.netloc}'


def r2_client():
    """The installer bucket's own key pair when it has one (kept apart from the pictures bucket), else the shared one."""
    _, endpoint = _bucket()
    if settings.HUB_INSTALLER_KEY_ID and settings.HUB_R2_SECRET_ACCESS_KEY and endpoint:
        import boto3
        return boto3.client('s3', endpoint_url=endpoint, aws_access_key_id=settings.HUB_INSTALLER_KEY_ID,
                            aws_secret_access_key=settings.HUB_R2_SECRET_ACCESS_KEY, region_name='auto')
    from apps.liveclass.livekit import _r2
    return _r2()


def installer_offer():
    """{version, size, sha256, filename, url, expires_in}, or None when there is nothing to download."""
    key, (bucket, _) = settings.HUB_INSTALLER_KEY, _bucket()
    if getattr(settings, 'HUB_MODE', False) or not key or not bucket:
        return None                                   # a hub laptop never serves it; nor does an unset-up Clarriva
    client = r2_client()
    try:
        size = client.head_object(Bucket=bucket, Key=key)['ContentLength']
        url = client.generate_presigned_url(
            'get_object', ExpiresIn=LINK_SECONDS,
            Params={'Bucket': bucket, 'Key': key, 'ResponseContentDisposition': f'attachment; filename="{FILENAME}"'})
    except (ClientError, BotoCoreError):
        return None
    return {'version': settings.HUB_INSTALLER_VERSION, 'size': size, 'sha256': settings.HUB_INSTALLER_SHA256,
            'filename': FILENAME, 'url': url, 'expires_in': LINK_SECONDS}
