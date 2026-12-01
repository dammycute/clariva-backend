from django.db import models
from fernet_fields import EncryptedCharField

from apps.base.models import BaseUUIDModel

class FeeItem(BaseUUIDModel):
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    class_group = models.ForeignKey('classes.Class', on_delete=models.SET_NULL, null=True, blank=True)
    year_group = models.CharField(max_length=20, null=True, blank=True, help_text='e.g. JSS1 — applies to all students in this year group regardless of arm')
    arm = models.CharField(max_length=10, null=True, blank=True, help_text='e.g. A — combine with year_group for arm-specific fees (e.g. SS A classes)')
    pricing_tiers = models.JSONField(null=True, blank=True, help_text='{"JSS1": 45000, "JSS2": 50000} — overrides amount per year_group')
    term = models.CharField(max_length=50, null=True, blank=True)
    academic_year = models.CharField(max_length=20, null=True, blank=True)
    is_mandatory = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

class FeeInvoice(BaseUUIDModel):
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    student = models.ForeignKey('accounts.User', on_delete=models.CASCADE)
    fee_item = models.ForeignKey(FeeItem, null=True, blank=True, on_delete=models.SET_NULL)
    amount_due = models.DecimalField(max_digits=12, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    status = models.CharField(max_length=20, default='unpaid')
    due_date = models.DateField(null=True, blank=True)
    payment_method = models.CharField(max_length=50, null=True, blank=True)
    payment_ref = EncryptedCharField(max_length=255, null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.student.get_full_name()} — Invoice #{self.pk}'

class FeeInvoiceItem(BaseUUIDModel):
    invoice = models.ForeignKey(FeeInvoice, on_delete=models.CASCADE, related_name='items')
    fee_item = models.ForeignKey(FeeItem, null=True, blank=True, on_delete=models.SET_NULL)
    amount_due = models.DecimalField(max_digits=12, decimal_places=2)
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    def __str__(self):
        return f'{self.fee_item.name if self.fee_item else "Deleted"}'


class FeePayment(BaseUUIDModel):
    """One payment, or the reversal of one. Rows are added and never edited or deleted.
    Only ``apps.fees.payments`` creates them."""

    PAYMENT, REVERSAL = 'payment', 'reversal'

    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    # RESTRICT: a bill with history cannot be deleted, directly or along with its student.
    invoice = models.ForeignKey(FeeInvoice, on_delete=models.RESTRICT, related_name='payments')
    kind = models.CharField(max_length=10, choices=[(PAYMENT, 'Payment'), (REVERSAL, 'Reversal')])
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    method = models.CharField(max_length=50)
    reference = EncryptedCharField(max_length=255, null=True, blank=True)
    reason = models.CharField(max_length=500, blank=True, default='')
    reverses = models.OneToOneField('self', null=True, blank=True, on_delete=models.RESTRICT,
                                    related_name='reversal')
    # Sent by the screen, so pressing twice or retrying cannot record money twice.
    request_key = models.UUIDField()
    recorded_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='recorded_fee_payments')
    created_at = models.DateTimeField()

    class Meta:
        ordering = ('created_at',)
        constraints = [
            models.UniqueConstraint(fields=['school', 'request_key'], name='one_fee_payment_per_request'),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='fee_payment_amount_above_zero'),
        ]

    def __str__(self):
        return f'{self.kind} ₦{self.amount}'
