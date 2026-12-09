import base64

from cryptography.hazmat.primitives import serialization
from django.core.management.base import BaseCommand
from py_vapid import Vapid01


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


class Command(BaseCommand):
    help = 'Make a VAPID key pair for web push. Put the two lines in the environment and keep the private one secret.'

    def handle(self, *args, **options):
        vapid = Vapid01()
        vapid.generate_keys()
        private = _b64(vapid.private_key.private_numbers().private_value.to_bytes(32, 'big'))
        public = _b64(vapid.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
        self.stdout.write(f'VAPID_PUBLIC_KEY={public}')
        self.stdout.write(f'VAPID_PRIVATE_KEY={private}')
