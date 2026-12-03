"""Say whether email is set up, and why messages failed. Nothing secret is printed.

    manage.py email_check                 the settings, and the last failures
    manage.py email_check --to me@x.org   also sends ONE test message to that address
"""
from django.conf import settings
from django.core.management.base import BaseCommand

from apps.base.mail import send_email_detailed
from apps.messaging.models import MessageLog


class Command(BaseCommand):
    help = 'Check that email is set up, and show why recent messages failed.'

    def add_arguments(self, parser):
        parser.add_argument('--to', help='Send one test message to this address.')

    def handle(self, *args, to=None, **options):
        out = self.stdout.write
        sender = (getattr(settings, 'BILLING_FROM_EMAIL', '') or getattr(settings, 'DEMO_FROM_EMAIL', '')
                  or 'Clarriva <onboarding@resend.dev>')
        out(f'Messaging backend : {getattr(settings, "MESSAGING_BACKEND", "resend")}')
        out(f'Resend key set    : {"yes" if getattr(settings, "RESEND_API_KEY", "") else "NO - nothing can be sent"}')
        out(f'Sender            : {sender}')
        if 'resend.dev' in sender:
            out('  WARNING: resend.dev is Resend\'s test sender. It only delivers to the email address of the Resend '
                'account owner. Set BILLING_FROM_EMAIL to an address on a domain verified in Resend.')
        out(f'Platform domain   : {getattr(settings, "PLATFORM_DOMAIN", "")}')
        out('')
        out('Last messages by result:')
        for status in ('sent', 'failed', 'skipped'):
            out(f'  {status:8} {MessageLog.objects.filter(channel="email", status=status).count()}')
        failures = MessageLog.objects.filter(channel='email', status='failed').order_by('-created_at')[:10]
        if failures:
            out('')
            out('Recent failures (kind, to, why):')
            for f in failures:
                out(f'  {f.created_at:%d %b %H:%M}  {f.kind:6} {f.to_masked:28} {f.reason or "unknown"}')
        skipped = MessageLog.objects.filter(channel='email', status='skipped').order_by('-created_at')[:5]
        if skipped:
            out('')
            out('Recent skips (by design: made-up addresses, opted out, switched off):')
            for f in skipped:
                out(f'  {f.created_at:%d %b %H:%M}  {f.kind:6} {f.to_masked:28} {f.reason}')
        if to:
            sent, why = send_email_detailed(to, 'Clarriva email check', 'If you can read this, email works.')
            out('')
            out(f'Test message to {to}: {"SENT" if sent else "FAILED - " + why}')
