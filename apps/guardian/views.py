from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status, permissions
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from .models import GuardianStudent


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def portal_children(request):
    user = request.user
    if user.role != 'parent':
        return Response({'error': 'Not a parent account'}, status=status.HTTP_403_FORBIDDEN)

    links = GuardianStudent.objects.filter(guardian=user).select_related(
        'student', 'student__student_profile__class_group'
    )

    from apps.fees.models import FeeInvoice
    from apps.exams.models import ReportCard
    from apps.attendance.models import Attendance

    result = []
    for link in links:
        student = link.student
        invoices = FeeInvoice.objects.filter(student=student)
        total_due = sum(float(i.amount_due) for i in invoices)
        total_paid = sum(float(i.amount_paid) for i in invoices)

        # Only what the school has released. A newer, unreleased card is not "latest" to a family.
        latest_rc = (ReportCard.objects.filter(student=student, is_released=True)
                     .order_by('-released_at', '-generated_at').first())

        total_attendance = Attendance.objects.filter(student=student).count()
        present_count = Attendance.objects.filter(student=student, status='present').count()
        attendance_rate = round(present_count / total_attendance * 100, 1) if total_attendance > 0 else None

        from apps.comms.models import Notification
        recent_notifs = []
        notifs = Notification.objects.filter(recipient=student)[:5]
        recent_notifs = [{
            'id': str(n.id),
            'type': n.notif_type,
            'title': n.title,
            'message': n.message,
            'read': n.read,
            'created_at': n.created_at.isoformat(),
        } for n in notifs]

        sp = getattr(student, 'student_profile', None)
        result.append({
            'id': student.id,
            'full_name': student.get_full_name(),
            'admission_no': sp.admission_no if sp else None,
            'class_name': sp.class_group.name if sp and sp.class_group else None,
            'status': sp.student_status if sp else None,
            'gender': student.gender,
            'recent_notifications': recent_notifs,
            'fee_summary': {
                'total_due': total_due,
                'total_paid': total_paid,
                'balance': total_due - total_paid,
            },
            'latest_report_card': {
                'term': latest_rc.term if latest_rc else None,
                'academic_year': latest_rc.academic_year if latest_rc else None,
                'average': float(latest_rc.average) if latest_rc and latest_rc.average else None,
            } if latest_rc else None,
            'attendance_rate': attendance_rate,
        })

    return Response(result)


def _child_for(request):
    """The student whose records are being asked for. A parent may ask only for a child linked to them;
    a student only for themselves. Anything else is "not found", so nothing is confirmed about other people."""
    user = request.user
    if user.role == 'student':
        return user
    if user.role != 'parent':
        return None
    child_id = request.query_params.get('child')
    if not child_id:
        links = list(GuardianStudent.objects.filter(guardian=user).select_related('student')[:2])
        return links[0].student if len(links) == 1 else None
    try:
        link = GuardianStudent.objects.filter(guardian=user, student_id=child_id).select_related('student').first()
    except (ValueError, TypeError, DjangoValidationError):
        return None
    return link.student if link else None


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def portal_report_cards(request):
    """Report cards the school has released, for the signed-in student or for one of a parent's children.
    Unreleased cards are never included."""
    from apps.exams.models import ReportCard
    child = _child_for(request)
    if child is None:
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
    sp = getattr(child, 'student_profile', None)
    cards = (ReportCard.objects.filter(student=child, school_id=child.school_id, is_released=True)
             .order_by('-academic_year', '-term'))
    return Response({
        'student': {'id': str(child.id), 'full_name': child.get_full_name(),
                    'admission_no': sp.admission_no if sp else None,
                    'class_name': sp.class_group.name if sp and sp.class_group else None},
        'school': child.school.name if child.school else '',
        'cards': [{
            'id': str(c.id), 'term': c.term, 'academic_year': c.academic_year, 'grades': c.grades,
            'total_score': float(c.total_score) if c.total_score is not None else None,
            'total_possible': float(c.total_possible) if c.total_possible is not None else None,
            'average': float(c.average) if c.average is not None else None,
            'class_rank': c.class_rank, 'grading_key': c.grading_key,
            'released_at': c.released_at.isoformat() if c.released_at else None,
        } for c in cards],
    })


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def portal_payments(request):
    """A parent's view of one child's bills and what was paid, with what a receipt needs. Parents only."""
    if request.user.role != 'parent':
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
    child = _child_for(request)
    if child is None:
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
    from apps.fees.models import FeeInvoice
    sp = getattr(child, 'student_profile', None)
    invoices = (FeeInvoice.objects.filter(student=child, school_id=child.school_id)
                .prefetch_related('items__fee_item', 'payments').select_related('fee_item').order_by('-created_at'))
    out = []
    for inv in invoices:
        items = [{'name': i.fee_item.name if i.fee_item else 'Fee', 'amount_due': float(i.amount_due)} for i in inv.items.all()]
        if not items:
            items = [{'name': inv.fee_item.name if inv.fee_item else 'Fee', 'amount_due': float(inv.amount_due)}]
        out.append({
            'id': str(inv.id), 'items': items, 'amount_due': float(inv.amount_due), 'amount_paid': float(inv.amount_paid),
            'balance': float(inv.amount_due - inv.amount_paid), 'status': inv.status,
            'due_date': inv.due_date.isoformat() if inv.due_date else None,
            'payments': [{
                'id': str(p.id), 'kind': p.kind, 'amount': float(p.amount), 'method': p.method,
                'reference': p.reference or None, 'date': p.created_at.isoformat(),
                'reversed': p.kind == 'payment' and hasattr(p, 'reversal'),
            } for p in inv.payments.all()],
        })
    return Response({
        'student': {'id': str(child.id), 'full_name': child.get_full_name(), 'admission_no': sp.admission_no if sp else None},
        'school': child.school.name if child.school else '',
        'invoices': out,
    })
