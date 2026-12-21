"""The hub installer offered to school admins. The file stays private in the R2 bucket; each look makes one link that
stops working after a few minutes. Nothing about the bucket or the keys is sent to the browser.

When there is no link, the answer says why in plain words (safe for an admin to read: no keys, no addresses), and the
server log holds the detail needed to tell the causes apart (bucket, file path, storage error code; never the keys)."""
import logging
from urllib.parse import urlparse

from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings

log = logging.getLogger(__name__)

LINK_SECONDS = 300
FILENAME = 'Clarriva Hub Setup.exe'
R2_HOST_SUFFIX = '.r2.cloudflarestorage.com'

# reason -> what the admin is told
MESSAGES = {
    'hub_laptop': 'The hub installer is not available.',
    'no_path': 'The hub installer is not set up on the server yet (its file path is missing).',
    'no_bucket': 'The hub installer is not set up on the server yet (its storage bucket is missing).',
    'bucket_not_r2_address': 'The installer bucket must be set to its R2 storage address '
                             '(https://<account>.r2.cloudflarestorage.com/<bucket>), not a custom domain.',
    'r2_access_denied': 'The server could not open the installer file: the storage refused its keys.',
    'r2_file_not_found': 'The server could not open the installer file: it was not found at the file path that is set.',
    'r2_bad_request': 'The server could not open the installer file: the storage rejected the request '
                      '(check the keys and the bucket address for stray characters).',
    'r2_unreachable': 'The server could not reach the installer storage. Try again in a minute.',
    'r2_error': 'The server could not open the installer file (the storage returned an error).',
}
R2_CODES = {'403': 'r2_access_denied', '401': 'r2_access_denied', 'AccessDenied': 'r2_access_denied',
            'InvalidAccessKeyId': 'r2_access_denied', 'SignatureDoesNotMatch': 'r2_access_denied',
            '404': 'r2_file_not_found', 'NoSuchKey': 'r2_file_not_found', 'NoSuchBucket': 'r2_file_not_found',
            '400': 'r2_bad_request'}


def _text(name):
    """A setting without the spaces and new lines that a pasted value often carries."""
    return (getattr(settings, name, '') or '').strip()


def _key():
    return _text('HUB_INSTALLER_KEY').lstrip('/')


def _bucket():
    """(bucket name, endpoint address or ''): the setting may be a plain name or the bucket's full address."""
    value = _text('HUB_INSTALLER_BUCKET')
    if '://' not in value:
        return value, ''
    parsed = urlparse(value)
    return parsed.path.strip('/').split('/')[0], f'{parsed.scheme}://{parsed.netloc}'


def r2_client():
    """The installer bucket's own key pair when it has one (kept apart from the pictures bucket), else the shared one."""
    _, endpoint = _bucket()
    key_id, secret = _text('HUB_INSTALLER_KEY_ID'), _text('HUB_R2_SECRET_ACCESS_KEY')
    if key_id and secret and endpoint:
        import boto3
        return boto3.client('s3', endpoint_url=endpoint, aws_access_key_id=key_id,
                            aws_secret_access_key=secret, region_name='auto')
    from apps.liveclass.livekit import _r2
    return _r2()


def _refusal(reason, bucket, key, detail=''):
    log.warning('hub installer unavailable: %s bucket=%r key=%r %s', reason, bucket, key, detail)
    return None, reason


def _reason_for(error):
    if isinstance(error, ClientError):
        code = str(error.response.get('Error', {}).get('Code', ''))
        return R2_CODES.get(code, 'r2_error'), f'storage_code={code}'
    return ('r2_unreachable' if isinstance(error, BotoCoreError) else 'r2_error'), f'error={type(error).__name__}'


def installer_status():
    """(offer, reason): the offer {version, size, sha256, filename, url, expires_in} with reason '', or None and why."""
    key, (bucket, endpoint) = _key(), _bucket()
    if getattr(settings, 'HUB_MODE', False):
        return None, 'hub_laptop'                     # a hub laptop never serves it
    if not key:
        return _refusal('no_path', bucket, key)
    if not bucket:
        return _refusal('no_bucket', bucket, key)
    if endpoint and not (urlparse(endpoint).hostname or '').endswith(R2_HOST_SUFFIX):
        # a custom domain serves public reads only; it cannot answer the signed storage calls
        return _refusal('bucket_not_r2_address', bucket, key, f'host={urlparse(endpoint).hostname}')
    if not endpoint:
        log.warning('hub installer: bucket_plain_name bucket=%r: the installer key pair needs the full R2 address, '
                    'so the shared client is used', bucket)
    client = r2_client()
    try:
        size = client.head_object(Bucket=bucket, Key=key)['ContentLength']
        url = client.generate_presigned_url(
            'get_object', ExpiresIn=LINK_SECONDS,
            Params={'Bucket': bucket, 'Key': key, 'ResponseContentDisposition': f'attachment; filename="{FILENAME}"'})
    except (ClientError, BotoCoreError) as error:
        reason, detail = _reason_for(error)
        return _refusal(reason, bucket, key, detail)
    return {'version': _text('HUB_INSTALLER_VERSION'), 'size': size, 'sha256': _text('HUB_INSTALLER_SHA256'),
            'filename': FILENAME, 'url': url, 'expires_in': LINK_SECONDS}, ''


def installer_offer():
    """The offer, or None when there is nothing to download."""
    return installer_status()[0]
