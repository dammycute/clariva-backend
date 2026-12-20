"""Hub side: talk to the cloud. Pairing, then signed requests.

Runs only on a laptop in hub mode (settings.HUB_MODE). The private key never leaves this machine.
"""
import json
from email.utils import parsedate_to_datetime

import requests
from django.conf import settings
from django.db import transaction
from django.utils.dateparse import parse_datetime

from .models import HubIdentity
from .signing import new_key_pair, sign_headers

TIMEOUT = 30


class CloudError(Exception):
    """The cloud refused, or could not be reached. The message is fit to show the school."""


def _require_hub_mode():
    if not getattr(settings, 'HUB_MODE', False):
        raise CloudError('This only runs on a hub laptop (HUB_MODE=true).')


def _detail(response):
    try:
        return response.json().get('detail') or response.text[:200]
    except ValueError:
        return response.text[:200] or f'The cloud answered {response.status_code}.'


def identity():
    return HubIdentity.objects.first()


def pair(cloud_url: str, code: str) -> HubIdentity:
    """Make this laptop's key, send the public half with the code, and remember who we are."""
    _require_hub_mode()
    if identity():
        raise CloudError('This laptop is already paired. Unpair it first to pair again.')
    cloud_url = cloud_url.rstrip('/')
    private, public = new_key_pair()
    try:
        response = requests.post(f'{cloud_url}/api/hub/pair/', json={'code': code, 'public_key': public},
                                 timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise CloudError(f'Could not reach Clarriva at {cloud_url}. Check the internet connection. ({exc.__class__.__name__})')
    if response.status_code != 200:
        raise CloudError(_detail(response))
    data = response.json()
    with transaction.atomic():
        HubIdentity.objects.all().delete()
        return HubIdentity.objects.create(hub_id=data['hub_id'], cloud_url=cloud_url, private_key=private,
                                          school_id=data['school']['id'], school_name=data['school']['name'],
                                          results_public_key=data.get('results_key', ''))


def call(method: str, path: str, payload=None):
    """One signed request to the cloud. Returns the JSON reply."""
    _require_hub_mode()
    me = identity()
    if me is None:
        raise CloudError('This laptop is not paired yet. Enter the pairing code from the school dashboard.')
    body = json.dumps(payload).encode() if payload is not None else b''
    headers = sign_headers(me.hub_id, me.private_key, method, path, body)
    if body:
        headers['Content-Type'] = 'application/json'
    try:
        response = requests.request(method, me.cloud_url + path, data=body or None, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise CloudError(f'Could not reach Clarriva. Check the internet connection. ({exc.__class__.__name__})')
    if response.status_code >= 400:
        raise CloudError(_detail(response))
    return response.json()


def cloud_time():
    """What time Clarriva says it is, asked without signing.

    A signed call is refused when this laptop's clock is more than five minutes off, which is exactly when the
    clock needs checking, so this one is open. An older Clarriva without the endpoint still answers with a Date
    header, which is used instead."""
    _require_hub_mode()
    me = identity()
    if me is None:
        raise CloudError('This laptop is not paired yet. Enter the pairing code from the school dashboard.')
    try:
        response = requests.get(me.cloud_url + '/api/hub/time/', timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise CloudError(f'Could not reach Clarriva. Check the internet connection. ({exc.__class__.__name__})')
    when = None
    if response.status_code == 200:
        try:
            when = parse_datetime(str(response.json().get('server_time') or ''))
        except ValueError:
            when = None
    if when is None:                                  # an older Clarriva, or a reply that is not ours
        try:
            when = parsedate_to_datetime(response.headers.get('Date', ''))
        except (TypeError, ValueError):
            when = None
    if when is None:
        raise CloudError('Clarriva did not say its time.')
    return when
