"""Count fee bills whose money looks wrong. It never changes anything."""
from django.core.management.base import BaseCommand
from django.db.models import F, Sum

from apps.fees.models import FeeInvoice, FeePayment
from apps.fees.payments import status_for


class Command(BaseCommand):
    help = 'Count odd fee records. Reads only.'

    def handle(self, *args, **options):
        net = {}
        for row in FeePayment.objects.values('invoice_id', 'kind').annotate(total=Sum('amount')):
            sign = 1 if row['kind'] == FeePayment.PAYMENT else -1
            net[row['invoice_id']] = net.get(row['invoice_id'], 0) + sign * row['total']
        mismatched = unlisted = 0
        for pk, paid, due, status in FeeInvoice.objects.values_list(
                'pk', 'amount_paid', 'amount_due', 'status').iterator():
            mismatched += status != status_for(paid, due)
            unlisted += paid != net.get(pk, 0)
        self.stdout.write(f'bills with a negative amount paid: {FeeInvoice.objects.filter(amount_paid__lt=0).count()}')
        self.stdout.write(f'paid more than owed: {FeeInvoice.objects.filter(amount_paid__gt=F("amount_due")).count()}')
        self.stdout.write(f'status does not match the money: {mismatched}')
        self.stdout.write(f'money recorded before the payments list: {unlisted}')
        self.stdout.write('Nothing was changed. Payment history is never invented.')
