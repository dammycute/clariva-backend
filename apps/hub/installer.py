"""The hub installer offered to school admins. The file stays private in the R2 bucket; each look makes one link that
stops working after a few minutes. Nothing about the bucket or the keys is sent to the browser."""
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings

LINK_SECONDS = 300
FILENAME = 'Clarriva Hub Setup.exe'


def r2_client():
    from apps.liveclass.livekit import _r2
    return _r2()


def installer_offer():
    """{version, size, sha256, filename, url, expires_in}, or None when there is nothing to download."""
    key, bucket = settings.HUB_INSTALLER_KEY, settings.HUB_INSTALLER_BUCKET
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
