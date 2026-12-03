"""Keep "verified" honest, and tell people when their contact details change.

A phone number or email counts as confirmed only for the exact value that was confirmed. Changing it by
any route (the settings page, an admin editing a staff member, the Django admin) removes the mark, and
the old address is told (A4), so a quiet takeover is noticed."""
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

from apps.accounts.models import User

from .phone import mask_phone, normalize_phone
from .send import can_receive_email, mask, send_message


@receiver(pre_save, sender=User)
def remember_old_contact(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or instance._state.adding:
        return
    if update_fields is not None and not {'email', 'phone'} & set(update_fields):
        return          # a save that names its fields and leaves the contact alone (a password reset) needs no look
    old = sender.objects.filter(pk=instance.pk).values('email', 'phone').first()
    instance._old_contact = old


@receiver(post_save, sender=User)
def react_to_contact_change(sender, instance, created, raw=False, **kwargs):
    old = getattr(instance, '_old_contact', None)
    if raw or created or not old:
        return
    instance._old_contact = None
    updates = {}
    old_phone, new_phone = normalize_phone(old.get('phone')), normalize_phone(instance.phone)
    phone_changed = (old_phone or old.get('phone') or '') != (new_phone or instance.phone or '')
    if phone_changed and (instance.phone_verified_at or instance.phone_hash):
        updates.update(phone_hash='', phone_verified_at=None)
    email_changed = str(old.get('email') or '').lower() != str(instance.email or '').lower()
    if email_changed and instance.email_verified_at:
        updates['email_verified_at'] = None
    if updates:
        sender.objects.filter(pk=instance.pk).update(**updates)
        for name, value in updates.items():
            setattr(instance, name, value)
    when = timezone.localdate().strftime('%d %b %Y')
    school = instance.school if instance.school_id else None
    if email_changed:
        shown = mask(instance.email)
        for address in {str(old.get('email') or '').lower(), str(instance.email or '').lower()}:
            if address and can_receive_email(address):
                send_message('A4', address, {'what': 'email address', 'changed_to': shown, 'date': when,
                                             'first_name': instance.first_name}, school=school)
    if phone_changed and (old_phone or new_phone):
        shown = mask_phone(new_phone) if new_phone else 'a number we could not read'
        if instance.email and can_receive_email(instance.email):
            send_message('A4', instance.email, {'what': 'phone number', 'changed_to': shown, 'date': when,
                                                'first_name': instance.first_name}, school=school)


@receiver(post_save, sender='students.StudentProfile')
def warn_when_places_run_low(sender, instance, created, raw=False, **kwargs):
    """B10 / B10F: tell the school's billing admins when student places are nearly or fully used. Looks at
    most once every ten minutes for a school, so adding a thousand students does not do a thousand checks."""
    if raw or not created or not instance.school_id:
        return
    from django.core.cache import cache
    if not cache.add(f'places-check:{instance.school_id}', 1, 600):
        return
    from apps.billing.services import capacity
    from . import events
    school = instance.school
    if not school.paid_blocks:
        return
    room = capacity(school)
    limit, students, remaining = room['limit'], room['students'], room['remaining']
    if remaining <= max(3, limit // 10):
        events.safely(events.places_warning, school, students, limit)
