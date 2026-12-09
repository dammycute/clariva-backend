from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.attendance.models import Attendance
from apps.exams.models import ExamSession
from apps.fees.models import FeeInvoice
from .models import Notification
from .push import push_to


@receiver(post_save, sender=Attendance)
def attendance_notification(sender, instance, created, update_fields=None, **kwargs):
    corrected = not created and (update_fields is None or 'status' in update_fields)
    if not (created or corrected) or not instance.student:
        return
    Notification.objects.create(
        school=instance.school,
        recipient=instance.student,
        notif_type='attendance',
        title='Attendance Corrected' if corrected else 'Attendance Recorded',
        message=(f'Your attendance for {instance.date} was changed to {instance.status}.' if corrected
                 else f'Your attendance for {instance.date} was marked as {instance.status}.'),
        link='/student/attendance',
    )


@receiver(post_save, sender=ExamSession)
def exam_notification(sender, instance, created, **kwargs):
    if not instance.student or not created:
        return
    if instance.status == 'submitted':
        Notification.objects.create(
            school=instance.school,
            recipient=instance.student,
            notif_type='exam',
            title='Exam Submitted',
            # No score here: results may be held until the teacher releases them.
        message=f'Your exam "{instance.exam.title}" has been submitted.',
            link=f'/student/exams',
        )


@receiver(post_save, sender=FeeInvoice)
def fee_notification(sender, instance, created, **kwargs):
    if not instance.student:
        return
    action = 'created' if created else 'updated'
    Notification.objects.create(
        school=instance.school,
        recipient=instance.student,
        notif_type='fee',
        title=f'Fee Invoice {action.title()}',
        message=f'Invoice for {instance.fee_item.name if instance.fee_item else "fee"} — ₦{instance.amount_due:,.2f}',
        link='/student',                      # there is no student fees page yet, so this opens the student's home
    )


@receiver(post_save, sender=Notification)
def push_notification(sender, instance, created, **kwargs):
    """Every in-app notice also goes to the person's phone, if they turned alerts on."""
    if created and instance.recipient_id:
        push_to([instance.recipient_id], instance.title, instance.message, instance.link or '/')
