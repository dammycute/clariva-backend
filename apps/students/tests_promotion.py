"""Promotion: preview, confirm, all or nothing, safe to repeat, recorded and undoable
(review finding P1-05)."""
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.accounts.models import User
from apps.attendance.models import Attendance
from apps.classes.models import Class
from apps.exams.models import Subject
from apps.fees.models import FeeInvoice, FeeItem, FeePayment
from apps.grades.models import Grade
from apps.schools.models import School
from apps.students.models import PromotionBatch, StudentProfile


class PromotionTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(
            name='Promo', subdomain='promo', status='active',
            current_term='1st Term', current_academic_year='2025/2026')
        self.admin = self._user('boss', 'school_admin')
        self.old = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1')
        self.new = Class.objects.create(school=self.school, name='JSS2A', year_group='JSS2')
        self.a = self._student('ada')
        self.b = self._student('bola')
        self.gone = self._student('gone', status='withdrawn')

    def _user(self, name, role):
        return User.objects.create_user(
            username=name, email=f'{name}@promo.test', password='Long-enough-1', role=role,
            school=self.school, first_name=name)

    def _student(self, name, status='active'):
        user = self._user(name, 'student')
        StudentProfile.objects.create(user=user, school=self.school, admission_no=name,
                                      class_group=self.old, student_status=status)
        return user

    def _post(self, action, body, who=None):
        self.client.force_authenticate(who or self.admin)
        return self.client.post(f'/api/students/{action}/', body, format='json')

    def _body(self, *students, target=None):
        return {'student_ids': [str(s.id) for s in (students or (self.a, self.b, self.gone))],
                'target_class_id': str((target or self.new).id)}

    def _class_of(self, user):
        return StudentProfile.objects.get(user=user).class_group_id

    def test_preview_says_who_moves_and_changes_nothing(self):
        FeeItem.objects.create(school=self.school, name='JSS2 levy', amount=500, class_group=self.new,
                               is_mandatory=True)
        reply = self._post('promote_preview', self._body())
        self.assertEqual(reply.status_code, 200, reply.data)
        self.assertEqual(sorted(s['name'] for s in reply.data['moving']), ['ada', 'bola'])
        self.assertEqual([(s['name'], s['reason']) for s in reply.data['staying']],
                         [('gone', 'Not active (withdrawn).')])
        self.assertEqual([f['name'] for f in reply.data['new_class_fees']], ['JSS2 levy'])
        self.assertEqual(self._class_of(self.a), self.old.id)
        self.assertFalse(PromotionBatch.objects.exists())
        self.assertFalse(FeeInvoice.objects.exists())

    def test_only_active_students_move_and_it_is_recorded(self):
        reply = self._post('promote', self._body())
        self.assertEqual(reply.data['promoted'], 2, reply.data)
        self.assertEqual(self._class_of(self.a), self.new.id)
        self.assertEqual(self._class_of(self.gone), self.old.id)
        batch = PromotionBatch.objects.get()
        self.assertEqual(str(batch.pk), reply.data['batch'])
        self.assertEqual(batch.created_by, self.admin)
        self.assertEqual({(m['student'], m['from_class']) for m in batch.moves},
                         {(str(self.a.id), str(self.old.id)), (str(self.b.id), str(self.old.id))})

    def test_pressing_twice_moves_and_records_once(self):
        self._post('promote', self._body())
        again = self._post('promote', self._body())
        self.assertEqual((again.status_code, again.data['promoted'], again.data['batch']), (200, 0, None))
        self.assertEqual(PromotionBatch.objects.count(), 1)

    def test_undo_puts_everyone_back_once(self):
        batch = self._post('promote', self._body()).data['batch']
        reply = self._post('undo_promotion', {'batch': batch})
        self.assertEqual(reply.status_code, 200, reply.data)
        self.assertEqual(self._class_of(self.a), self.old.id)
        self.assertEqual(self._class_of(self.b), self.old.id)
        self.assertEqual(self._post('undo_promotion', {'batch': batch}).status_code, 400)

    def test_undo_is_refused_after_new_records_and_nobody_moves(self):
        def moved_again():
            profile = StudentProfile.objects.get(user=self.a)
            profile.class_group = self.old
            profile.save()

        def new_mark():
            subject = Subject.objects.create(school=self.school, name='Maths', year_group='JSS2')
            Grade.objects.create(school=self.school, student=self.a, subject=subject,
                                 term='1st Term', academic_year='2026/2027', ca1=5)

        def attendance():
            Attendance.objects.create(school=self.school, student=self.a, class_group=self.new,
                                      date=timezone.localdate(), status='present')

        def payment():
            bill = FeeInvoice.objects.create(school=self.school, student=self.a, amount_due=100)
            FeePayment.objects.create(
                school=self.school, invoice=bill, kind='payment', amount=10, method='Cash',
                request_key='11111111-1111-4111-8111-111111111111',
                created_at=timezone.now() + timedelta(seconds=1))

        for happening in (moved_again, new_mark, attendance, payment):
            with self.subTest(happening.__name__):
                from django.db import transaction
                with transaction.atomic():
                    batch = self._post('promote', self._body()).data['batch']
                    happening()
                    reply = self._post('undo_promotion', {'batch': batch})
                    self.assertEqual(reply.status_code, 409, reply.data)
                    self.assertEqual(self._class_of(self.b), self.new.id)
                    transaction.set_rollback(True)

    def test_the_list_shows_recent_promotions(self):
        self._post('promote', self._body())
        self.client.force_authenticate(self.admin)
        rows = self.client.get('/api/students/promotions/').data
        self.assertEqual([(r['target_class'], r['count'], r['undone']) for r in rows], [('JSS2A', 2, False)])

    def test_who_may_and_other_schools(self):
        batch = self._post('promote', self._body()).data['batch']
        for role in ('teacher', 'bursary', 'student', 'parent'):
            who = self._user(f'x{role}', role)
            for action, body in (('promote_preview', self._body()), ('promote', self._body()),
                                 ('undo_promotion', {'batch': batch})):
                self.assertEqual(self._post(action, body, who).status_code, 403, (role, action))
            self.client.force_authenticate(who)
            self.assertIn(self.client.get('/api/students/promotions/').status_code, (403, 404), role)
        other = School.objects.create(name='Else', subdomain='promo-else', status='active')
        outsider = User.objects.create_user(username='out', email='out@promo.test', password='Long-enough-1',
                                            role='school_admin', school=other)
        self.assertEqual(self._post('undo_promotion', {'batch': batch}, outsider).status_code, 400)
        self.assertEqual(self._post('promote_preview', self._body(), outsider).status_code, 400)
        self.client.force_authenticate(outsider)
        self.assertEqual(self.client.get('/api/students/promotions/').data, [])
        self.assertEqual(self._class_of(self.a), self.new.id)
        self.assertEqual(self._post('undo_promotion', {'batch': 'nonsense'}).status_code, 400)
