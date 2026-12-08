"""The small part of LiveKit we use, without its SDK: join passes, the recording API and signed webhooks.

LiveKit passes are JWTs signed with our API secret (HS256). The keys stay on the server.
"""
import base64
import hashlib
import json
import time
import urllib.request

import jwt
from django.conf import settings

PASS_SECONDS = 4 * 60 * 60          # a pass lets someone in for a few hours; it is not a login


def configured():
    return bool(settings.LIVEKIT_URL and settings.LIVEKIT_API_KEY and settings.LIVEKIT_API_SECRET)


def _sign(claims):
    return jwt.encode(claims, settings.LIVEKIT_API_SECRET, algorithm='HS256')


def join_pass(room, identity, name, tutor):
    """A short-lived pass into one room. Tutors may share camera, microphone and screen and run the room;
    students may only use their microphone (to ask a question) and send chat and raised hands."""
    now = int(time.time())
    video = {'room': room, 'roomJoin': True, 'canSubscribe': True, 'canPublishData': True,
             'canPublish': True}
    if tutor:
        video['roomAdmin'] = True
    else:
        video['canPublishSources'] = ['microphone']
    return _sign({'iss': settings.LIVEKIT_API_KEY, 'sub': identity, 'name': name, 'jti': f'{identity}-{now}',
                  'nbf': now - 10, 'exp': now + PASS_SECONDS, 'video': video,
                  'metadata': json.dumps({'tutor': tutor})})


def _api(method, body):
    """Call LiveKit's server API (Twirp over HTTPS) with a pass that may record rooms."""
    now = int(time.time())
    token = _sign({'iss': settings.LIVEKIT_API_KEY, 'nbf': now - 10, 'exp': now + 600,
                   'video': {'roomRecord': True, 'roomAdmin': True}})
    host = settings.LIVEKIT_URL.replace('wss://', 'https://').replace('ws://', 'http://').rstrip('/')
    req = urllib.request.Request(f'{host}/twirp/livekit.Egress/{method}', data=json.dumps(body).encode(),
                                 headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=15) as res:
        return json.loads(res.read() or b'{}')


def recording_ready():
    return configured() and all((settings.R2_ACCOUNT_ID, settings.R2_ACCESS_KEY_ID,
                                 settings.R2_SECRET_ACCESS_KEY, settings.R2_BUCKET))


def recording_key(room):
    return f'liveclass/{room}.mp4'


def start_recording(room):
    """Ask LiveKit to record the room into our R2 bucket. Returns the recording job id."""
    info = _api('StartRoomCompositeEgress', {
        'room_name': room, 'layout': 'speaker',
        'file_outputs': [{'file_type': 'MP4', 'filepath': recording_key(room), 's3': {
            'access_key': settings.R2_ACCESS_KEY_ID, 'secret': settings.R2_SECRET_ACCESS_KEY, 'region': 'auto',
            'endpoint': f'https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com',
            'bucket': settings.R2_BUCKET, 'force_path_style': True}}],
    })
    return info.get('egress_id') or info.get('egressId') or ''


def stop_recording(egress_id):
    _api('StopEgress', {'egress_id': egress_id})


def _r2():
    import boto3
    return boto3.client('s3', endpoint_url=f'https://{settings.R2_ACCOUNT_ID}.r2.cloudflarestorage.com',
                        aws_access_key_id=settings.R2_ACCESS_KEY_ID,
                        aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY, region_name='auto')


def recording_link(key, seconds=3600):
    """A link to watch a recording that stops working after an hour. The bucket itself stays private."""
    return _r2().generate_presigned_url('get_object', Params={'Bucket': settings.R2_BUCKET, 'Key': key},
                                        ExpiresIn=seconds)


def delete_recording(key):
    _r2().delete_object(Bucket=settings.R2_BUCKET, Key=key)


def read_webhook(body: bytes, authorization: str):
    """Check a LiveKit webhook really came from LiveKit and return the event, else None.

    LiveKit signs a JWT with our secret whose `sha256` claim is the base64 SHA-256 of the body."""
    if not configured() or not authorization:
        return None
    token = authorization.split(' ', 1)[1] if authorization.lower().startswith('bearer ') else authorization
    try:
        claims = jwt.decode(token, settings.LIVEKIT_API_SECRET, algorithms=['HS256'],
                            options={'verify_aud': False}, leeway=60)
    except jwt.PyJWTError:
        return None
    if claims.get('iss') != settings.LIVEKIT_API_KEY:
        return None
    digest = base64.b64encode(hashlib.sha256(body).digest()).decode()
    if claims.get('sha256') != digest:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return None
