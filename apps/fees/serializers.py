from rest_framework import serializers
from . import payments
from .models import FeeItem, FeeInvoice, FeeInvoiceItem, FeePayment


class FeeItemSerializer(serializers.ModelSerializer):
    class_name = serializers.SerializerMethodField()

    class Meta:
        model = FeeItem
        fields = '__all__'
        read_only_fields = ('school',)

    def validate(self, attrs):
        if attrs.get('class_group') and (attrs.get('year_group') or attrs.get('arm')):
            raise serializers.ValidationError('Cannot set both a specific class and a year group/arm.')
        return attrs

    def get_class_name(self, obj):
        if obj.year_group and obj.arm:
            return f'{obj.year_group} {obj.arm} Arms (All Classes)'
        if obj.arm:
            return f'Arm {obj.arm} (All Year Groups)'
        if obj.year_group:
            has_tiers = obj.pricing_tiers and any(k.startswith(obj.year_group) for k in obj.pricing_tiers)
            if has_tiers:
                return f'{obj.year_group} (Tiered)'
            label = 'All Classes' if len(obj.year_group) <= 3 else 'All Arms'
            return f'{obj.year_group} ({label})'
        if obj.class_group:
            return obj.class_group.name if obj.class_group else 'All Classes'
        if obj.pricing_tiers:
            return 'Tiered (All Classes)'
        return 'All Classes'


class FeeInvoiceItemSerializer(serializers.ModelSerializer):
    fee_name = serializers.SerializerMethodField()

    class Meta:
        model = FeeInvoiceItem
        fields = ['id', 'fee_item', 'fee_name', 'amount_due', 'amount_paid']
        read_only_fields = ('amount_paid',)

    def get_fee_name(self, obj):
        return obj.fee_item.name if obj.fee_item else None


MONEY_FIELDS = ('amount_paid', 'status', 'payment_method', 'payment_ref', 'paid_at')
# What a brand new bill looks like; sending these on creation is harmless.
NEW_BILL = {'amount_paid': (0, '0', '0.00', None, ''), 'status': ('unpaid', None, '')}


class FeePaymentSerializer(serializers.ModelSerializer):
    recorded_by_name = serializers.SerializerMethodField()
    reversed = serializers.SerializerMethodField()

    class Meta:
        model = FeePayment
        fields = ['id', 'kind', 'amount', 'method', 'reference', 'reason', 'reverses', 'reversed',
                  'recorded_by_name', 'created_at']

    def get_recorded_by_name(self, obj):
        return obj.recorded_by.get_full_name() if obj.recorded_by else None

    def get_reversed(self, obj):
        return obj.kind == FeePayment.PAYMENT and hasattr(obj, 'reversal')


class FeeInvoiceSerializer(serializers.ModelSerializer):
    student_name = serializers.SerializerMethodField()
    fee_name = serializers.SerializerMethodField()
    class_group = serializers.SerializerMethodField()
    class_name = serializers.SerializerMethodField()
    admission_no = serializers.SerializerMethodField()
    items = FeeInvoiceItemSerializer(many=True, required=False)

    class Meta:
        model = FeeInvoice
        fields = '__all__'
        # Money paid is changed only by recording or reversing a payment (apps.fees.payments).
        read_only_fields = ('school',) + MONEY_FIELDS

    def validate(self, attrs):
        self._refuse_money_changes()
        self._check_amount_owed(attrs)
        fee_item = attrs.get('fee_item')
        if fee_item and fee_item.term:
            term = attrs.get('term')
            if term and term != fee_item.term:
                raise serializers.ValidationError(
                    f'Term "{term}" does not match fee item\'s term "{fee_item.term}".'
                )
        return attrs

    def _refuse_money_changes(self):
        """Say no out loud. Silently ignoring these would look like a recorded payment."""
        sent = self.initial_data if isinstance(getattr(self, 'initial_data', None), dict) else {}
        if self.instance is None:
            bad = [f for f in MONEY_FIELDS if f in sent and sent[f] not in NEW_BILL.get(f, (None, ''))]
            lines = sent.get('items') or []
            if any(isinstance(line, dict) and str(line.get('amount_paid') or '0') not in ('0', '0.00')
                   for line in (lines if isinstance(lines, list) else [])):
                bad.append('items')
        else:
            bad = [f for f in MONEY_FIELDS + ('items',) if f in sent]
        if bad:
            raise serializers.ValidationError(
                {f: 'This cannot be typed in. Use Record payment or Reverse.' for f in bad})

    def _check_amount_owed(self, attrs):
        due = attrs.get('amount_due')
        if due is not None and due <= 0:
            raise serializers.ValidationError({'amount_due': 'The amount owed must be more than zero.'})
        if self.instance is None:
            return
        if due is not None and due < self.instance.amount_paid:
            raise serializers.ValidationError(
                {'amount_due': f'₦{self.instance.amount_paid:,.2f} is already paid. The amount owed cannot be less.'})
        student = attrs.get('student')
        if student is not None and student != self.instance.student and payments.has_money(self.instance):
            raise serializers.ValidationError(
                {'student': 'Money has been recorded on this bill, so it cannot move to another student.'})

    def update(self, instance, validated_data):
        instance = super().update(instance, validated_data)
        if 'amount_due' in validated_data:
            payments.refresh(instance)
        return instance

    def get_student_name(self, obj):
        return obj.student.get_full_name() if obj.student else None

    def get_fee_name(self, obj):
        return obj.fee_item.name if obj.fee_item else None

    def _class(self, obj):
        profile = getattr(obj.student, 'student_profile', None) if obj.student else None
        return profile.class_group if profile else None

    def get_class_group(self, obj):
        cls = self._class(obj)
        return str(cls.pk) if cls else None

    def get_class_name(self, obj):
        cls = self._class(obj)
        return cls.name if cls else None

    def get_admission_no(self, obj):
        profile = getattr(obj.student, 'student_profile', None) if obj.student else None
        return profile.admission_no if profile else None

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        invoice = FeeInvoice.objects.create(**validated_data)
        for item_data in items_data:
            FeeInvoiceItem.objects.create(invoice=invoice, **item_data)
        return invoice

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        # Always include items in output
        items = instance.items.all()
        rep['items'] = FeeInvoiceItemSerializer(items, many=True).data
        return rep
