"""Every change to the money paid on a school-fee bill happens here (owner rule R6).

``FeePayment`` rows are only ever added. A mistake is undone by a *reversal* row with a reason.
``FeeInvoice.amount_paid`` is a running total that only this module changes, while holding a lock
on the bill, so two payments at once both count and a repeated request counts once.

Money recorded before the payments list existed stays in that total. No history is invented
for it (``manage.py report_fee_records`` lists it).
"""
import uuid
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError

from .models import FeeInvoice, FeeInvoiceItem, FeePayment

CENT = Decimal('0.01')


class RequestReused(APIException):
    status_code = status.HTTP_409_CONFLICT
    default_detail = 'That request was already used for a different payment. Reload the page and try again.'
    default_code = 'request_reused'


def clean_amount(value):
    try:
        amount = Decimal(str(value).strip())
        if not amount.is_finite() or amount != amount.quantize(CENT):
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        raise ValidationError({'amount': 'Enter an amount in naira, with no more than two decimal places.'})
    if amount <= 0:
        raise ValidationError({'amount': 'The amount must be more than zero.'})
    return amount


def clean_key(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise ValidationError({'request_key': 'A request key is required, so a payment cannot count twice.'})


def status_for(amount_paid, amount_due):
    if amount_paid >= amount_due > 0:
        return 'paid'
    return 'partial' if amount_paid > 0 else 'unpaid'


def refresh(invoice):
    """Bring status, the latest payment details and the lines in step with the total."""
    invoice.status = status_for(invoice.amount_paid, invoice.amount_due)
    latest = (invoice.payments.filter(kind=FeePayment.PAYMENT, reversal__isnull=True)
              .order_by('-created_at').first())
    if latest is not None:
        invoice.payment_method, invoice.payment_ref = latest.method, latest.reference
        invoice.paid_at = latest.created_at
    elif invoice.amount_paid == 0:
        invoice.payment_method = invoice.payment_ref = invoice.paid_at = None
    invoice.save(update_fields=['amount_paid', 'status', 'payment_method', 'payment_ref', 'paid_at'])

    # The lines are filled in a fixed order, so together they always equal the total.
    left, changed = invoice.amount_paid, []
    for line in FeeInvoiceItem.objects.filter(invoice=invoice).order_by('pk'):
        share = max(min(left, line.amount_due), Decimal('0'))
        left -= share
        if line.amount_paid != share:
            line.amount_paid = share
            changed.append(line)
    FeeInvoiceItem.objects.bulk_update(changed, ['amount_paid'])


def _repeat(school_id, key, **same):
    """The row an identical earlier request made, if there is one."""
    row = FeePayment.objects.filter(school_id=school_id, request_key=key).first()
    if row is not None and any(getattr(row, name) != value for name, value in same.items()):
        raise RequestReused()
    return row


@transaction.atomic
def record_payment(invoice_id, amount, method, reference, user, request_key):
    """Add one payment. Returns (payment, created); created is False for a repeated request."""
    amount, key = clean_amount(amount), clean_key(request_key)
    method = str(method or '').strip()[:50]
    if not method:
        raise ValidationError({'method': 'Say how the money was paid.'})
    invoice = FeeInvoice.objects.select_for_update().get(pk=invoice_id)
    earlier = _repeat(invoice.school_id, key, invoice_id=invoice.pk, amount=amount, kind=FeePayment.PAYMENT)
    if earlier is not None:
        return earlier, False
    balance = invoice.amount_due - invoice.amount_paid
    if amount > balance:
        raise ValidationError({'amount': f'The balance on this bill is ₦{max(balance, 0):,.2f}. '
                                         'Overpayments are not accepted.'})
    payment = FeePayment.objects.create(
        school_id=invoice.school_id, invoice=invoice, kind=FeePayment.PAYMENT, amount=amount,
        method=method, reference=str(reference or '').strip()[:255] or None,
        recorded_by=user, request_key=key, created_at=timezone.now())
    invoice.amount_paid += amount
    refresh(invoice)
    return payment, True


@transaction.atomic
def reverse_payment(invoice_id, payment_id, reason, user, request_key):
    """Undo one payment by adding a reversal row. The original row is never touched."""
    key = clean_key(request_key)
    reason = str(reason or '').strip()[:500]
    if not reason:
        raise ValidationError({'reason': 'Say why this payment is being reversed.'})
    invoice = FeeInvoice.objects.select_for_update().get(pk=invoice_id)
    try:
        target = FeePayment.objects.filter(pk=uuid.UUID(str(payment_id)), invoice=invoice).first()
    except ValueError:
        target = None
    if target is None or target.kind != FeePayment.PAYMENT:
        raise ValidationError({'payment': 'Choose a payment on this bill.'})
    earlier = _repeat(invoice.school_id, key, invoice_id=invoice.pk, reverses_id=target.pk)
    if earlier is not None:
        return earlier, False
    if FeePayment.objects.filter(reverses=target).exists():
        raise ValidationError({'payment': 'That payment has already been reversed.'})
    reversal = FeePayment.objects.create(
        school_id=invoice.school_id, invoice=invoice, kind=FeePayment.REVERSAL, amount=target.amount,
        method=target.method, reason=reason, reverses=target, recorded_by=user, request_key=key,
        created_at=timezone.now())
    invoice.amount_paid -= target.amount
    refresh(invoice)
    return reversal, True


def has_money(invoice):
    """Money was ever recorded on this bill, even if it was later reversed."""
    return invoice.amount_paid > 0 or invoice.payments.exists() \
        or invoice.items.filter(amount_paid__gt=0).exists()
