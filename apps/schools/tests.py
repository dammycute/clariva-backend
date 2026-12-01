import json
import uuid
from decimal import Decimal
from django.test import TestCase
from rest_framework.test import APIClient
from rest_framework import status

from apps.accounts.models import User
from apps.schools.models import School, GradingConfig
from apps.audit.models import ActivityLog
from apps.audit.signals import _thread_local
from apps.staff.permissions import IsSchoolAdminRole

ADMIN_ROLES = ('super_admin', 'school_admin', 'principal', 'admin_officer')


def _make_user(role, school=None, **kwargs):
    return User.objects.create_user(
        username=f'{role}_{uuid.uuid4().hex[:8]}',
        email=f'{role}_{uuid.uuid4().hex[:8]}@test.com',
        password='testpass123',
        role=role,
        school=school,
        **kwargs,
    )


class SchoolViewSetTenantScopingTests(TestCase):
    """Verify SchoolViewSet.get_queryset scopes by user.school."""

    def setUp(self):
        _thread_local.request = None
        self.school_a = School.objects.create(name='School A', subdomain=f'a-{uuid.uuid4().hex[:6]}')
        self.school_b = School.objects.create(name='School B', subdomain=f'b-{uuid.uuid4().hex[:6]}')
        self.client = APIClient()

    def test_school_admin_lists_only_own_school(self):
        user = _make_user('school_admin', self.school_a)
        self.client.force_authenticate(user)
        resp = self.client.get('/api/schools/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = [s['id'] for s in resp.data.get('results', resp.data)]
        self.assertEqual(ids, [str(self.school_a.id)])

    def test_teacher_lists_only_own_school(self):
        user = _make_user('teacher', self.school_b)
        self.client.force_authenticate(user)
        resp = self.client.get('/api/schools/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = [s['id'] for s in resp.data.get('results', resp.data)]
        self.assertEqual(ids, [str(self.school_b.id)])

    def test_super_admin_with_school_lists_only_own(self):
        user = _make_user('super_admin', self.school_a)
        self.client.force_authenticate(user)
        resp = self.client.get('/api/schools/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = [s['id'] for s in resp.data.get('results', resp.data)]
        self.assertEqual(ids, [str(self.school_a.id)])

    def test_super_admin_without_school_lists_all(self):
        user = _make_user('super_admin', school=None)
        self.client.force_authenticate(user)
        resp = self.client.get('/api/schools/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        ids = [s['id'] for s in resp.data.get('results', resp.data)]
        self.assertCountEqual(ids, [str(self.school_a.id), str(self.school_b.id)])

    def test_user_without_school_gets_permission_denied(self):
        user = _make_user('teacher', school=None)
        self.client.force_authenticate(user)
        resp = self.client.get('/api/schools/')
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_suspended_school_raises_permission_denied(self):
        self.school_a.status = 'suspended'
        self.school_a.save()
        user = _make_user('school_admin', self.school_a)
        self.client.force_authenticate(user)
        resp = self.client.get('/api/schools/')
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)


class BackupExportTests(TestCase):
    """P0-04 rebuild: an encrypted, allow-listed export of one school only.

    The old endpoint was empty and, if fixed by field name alone, would have leaked
    password hashes. These tests prove the file opens only with the passphrase and
    holds no passwords, payment references or platform billing.
    """

    PASSPHRASE = 'a-long-backup-pass'

    def setUp(self):
        _thread_local.request = None
        self.school = School.objects.create(name='Backup School', subdomain=f'b-{uuid.uuid4().hex[:6]}')
        self.other = School.objects.create(name='Other School', subdomain=f'o-{uuid.uuid4().hex[:6]}')
        self.admin = _make_user('school_admin', self.school)
        self.super = _make_user('super_admin')

        from apps.classes.models import Class
        from apps.exams.models import Subject
        from apps.fees.models import FeeInvoice, FeeInvoiceItem, FeeItem
        from apps.grades.models import Grade
        from apps.students.models import StudentProfile

        self.cls = Class.objects.create(school=self.school, name='JSS1A')
        Class.objects.create(school=self.other, name='OTHER-CLASS')
        self.student = _make_user('student', self.school, first_name='Ada', last_name='Obi')
        StudentProfile.objects.create(user=self.student, school=self.school,
                                      admission_no='B-1', class_group=self.cls)
        self.subject = Subject.objects.create(school=self.school, name='Maths', code='MTH')
        Grade.objects.create(school=self.school, student=self.student, subject=self.subject,
                             term='1st Term', academic_year='2026/2027', ca1=10)
        self.fee = FeeItem.objects.create(school=self.school, name='Tuition', amount=Decimal('5000'))
        self.invoice = FeeInvoice.objects.create(
            school=self.school, student=self.student, fee_item=self.fee,
            amount_due=Decimal('5000'), payment_ref='SECRET-PAYMENT-REF')
        FeeInvoiceItem.objects.create(invoice=self.invoice, fee_item=self.fee, amount_due=Decimal('5000'))

    def download(self, user, passphrase=PASSPHRASE, **body):
        client = APIClient()
        client.force_authenticate(user)
        return client.post('/api/schools/backup/', {'passphrase': passphrase, **body}, format='json')

    def test_school_admin_gets_an_encrypted_file(self):
        res = self.download(self.admin)
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.content)
        self.assertIn('attachment', res['Content-Disposition'])
        body = res.json()
        self.assertEqual((body['format'], body['version']), ('clarriva-backup', '2.0'))
        text = json.dumps(body)
        # The content is encrypted. A space never appears in the encrypted block, so this can
        # only match readable content (three letters such as a first name can match by chance).
        self.assertNotIn('Backup School', text)
        self.assertNotIn('SECRET-PAYMENT-REF', text)
        self.assertNotIn(self.student.password, text)

    def test_the_owner_can_open_it_with_the_passphrase(self):
        from apps.schools.backup import collect, decrypt
        payload = decrypt(self.download(self.admin).json(), self.PASSPHRASE)
        self.assertEqual(payload['school_id'], str(self.school.id))
        self.assertEqual(payload['records']['classes'][0]['name'], 'JSS1A')
        self.assertEqual(payload['counts'], collect(self.school.id)['counts'])
        self.assertGreater(payload['counts']['students'], 0)
        self.assertGreater(payload['counts']['grades'], 0)
        self.assertGreater(payload['counts']['fee_invoices'], 0)

    def test_a_wrong_passphrase_does_not_open_it(self):
        from cryptography.fernet import InvalidToken
        from apps.schools.backup import decrypt
        with self.assertRaises(InvalidToken):
            decrypt(self.download(self.admin).json(), 'the-wrong-passphrase')

    def test_it_holds_no_passwords_or_payment_references(self):
        from apps.schools.backup import decrypt
        payload = decrypt(self.download(self.admin).json(), self.PASSPHRASE)
        users = payload['records']['users']
        self.assertTrue(users)
        for forbidden in ('password', 'is_superuser', 'is_staff', 'last_login'):
            for row in users:
                self.assertNotIn(forbidden, row)
        for invoice in payload['records']['fee_invoices']:
            self.assertNotIn('payment_ref', invoice)
        school = payload['records']['school'][0]
        for forbidden in ('proprietor_phone', 'proprietor_name', 'paid_blocks', 'access_until'):
            self.assertNotIn(forbidden, school)
        self.assertNotIn(self.student.password, json.dumps(payload))

    def test_another_school_is_not_in_the_file(self):
        from apps.schools.backup import decrypt
        payload = decrypt(self.download(self.admin).json(), self.PASSPHRASE)
        names = [row['name'] for row in payload['records']['classes']]
        self.assertIn('JSS1A', names)
        self.assertNotIn('OTHER-CLASS', names)

    def test_school_admin_cannot_ask_for_another_school(self):
        from apps.schools.backup import decrypt
        payload = decrypt(self.download(self.admin, school_id=str(self.other.id)).json(),
                          self.PASSPHRASE)
        self.assertEqual(payload['school_id'], str(self.school.id))

    def test_only_school_and_platform_admins_may_download(self):
        for role in ('principal', 'admin_officer', 'teacher', 'student', 'bursar', 'parent'):
            with self.subTest(role=role):
                self.assertEqual(self.download(_make_user(role, self.school)).status_code,
                                 status.HTTP_403_FORBIDDEN)

    def test_platform_admin_must_name_a_school(self):
        from apps.schools.backup import decrypt
        self.assertEqual(self.download(self.super).status_code, status.HTTP_400_BAD_REQUEST)
        res = self.download(self.super, school_id=str(self.school.id))
        self.assertEqual(res.status_code, status.HTTP_200_OK, res.content)
        self.assertEqual(decrypt(res.json(), self.PASSPHRASE)['school_id'], str(self.school.id))
        bad = self.download(self.super, school_id='00000000-0000-0000-0000-000000000000')
        self.assertEqual(bad.status_code, status.HTTP_404_NOT_FOUND)
        malformed = self.download(self.super, school_id='not-a-uuid')
        self.assertEqual(malformed.status_code, status.HTTP_404_NOT_FOUND)

    def test_short_passphrase_is_refused(self):
        res = self.download(self.admin, passphrase='short')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(ActivityLog.objects.filter(action='exported').exists())

    def test_get_is_not_allowed(self):
        client = APIClient()
        client.force_authenticate(self.admin)
        self.assertEqual(client.get('/api/schools/backup/').status_code,
                         status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_a_download_is_logged(self):
        self.download(self.admin)
        self.assertTrue(ActivityLog.objects.filter(
            school=self.school, user=self.admin, action='exported').exists())

    def test_suspended_school_cannot_download(self):
        self.school.status = 'suspended'
        self.school.save(update_fields=['status'])
        self.assertEqual(self.download(self.admin).status_code, status.HTTP_403_FORBIDDEN)



class GradingAuthorizationTests(TestCase):
    """Verify grading endpoint: GET readable by any auth; PUT/PATCH gated to IsSchoolAdminRole."""

    def setUp(self):
        _thread_local.request = None
        self.school = School.objects.create(name='Test School', subdomain=f'g-{uuid.uuid4().hex[:6]}')
        self.client = APIClient()
        self.admin = _make_user('school_admin', self.school)
        self.teacher = _make_user('teacher', self.school)
        self.super_no_school = _make_user('super_admin', school=None)

    def test_grading_get_authed_200(self):
        self.client.force_authenticate(self.teacher)
        resp = self.client.get(f'/api/schools/{self.school.id}/grading/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('components', resp.json())

    def test_grading_put_teacher_403(self):
        self.client.force_authenticate(self.teacher)
        resp = self.client.put(
            f'/api/schools/{self.school.id}/grading/',
            {'components': [], 'grade_boundaries': []},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_grading_put_admin_200(self):
        self.client.force_authenticate(self.admin)
        payload = {
            'components': [{'key': 'exam', 'label': 'Exam', 'max': 100, 'enabled': True}],
            'grade_boundaries': [{'name': 'A', 'min_pct': 70}],
        }
        resp = self.client.put(f'/api/schools/{self.school.id}/grading/', payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_grading_patch_admin_200(self):
        GradingConfig.objects.get_or_create(
            school=self.school,
            defaults={'components': [{'key': 'exam', 'max': 100, 'enabled': True}],
                      'grade_boundaries': [{'name': 'A', 'min_pct': 70}]},
        )
        self.client.force_authenticate(self.admin)
        resp = self.client.patch(
            f'/api/schools/{self.school.id}/grading/',
            {'grade_boundaries': [{'name': 'B', 'min_pct': 60}]},
            format='json',
        )
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_grading_get_creates_default_config(self):
        self.client.force_authenticate(self.admin)
        self.client.get(f'/api/schools/{self.school.id}/grading/')
        gc = GradingConfig.objects.get(school=self.school)
        self.assertEqual(len(gc.components), 4)
        self.assertEqual(len(gc.grade_boundaries), 9)


class RestoreIsOffTests(TestCase):
    """P0-03: restore is refused for every role and changes nothing.

    This endpoint used to let a school admin create a platform admin account from a
    pasted file. The tests now prove the server refuses every role and that a refused
    request leaves the database exactly as it was.
    """

    def setUp(self):
        _thread_local.request = None
        self.school = School.objects.create(name='Test School', subdomain=f'r-{uuid.uuid4().hex[:6]}')
        self.other = School.objects.create(name='Other', subdomain=f'o-{uuid.uuid4().hex[:6]}')
        self.client = APIClient()
        self.users = {
            'school_admin': _make_user('school_admin', self.school),
            'principal': _make_user('principal', self.school),
            'admin_officer': _make_user('admin_officer', self.school),
            'teacher': _make_user('teacher', self.school),
            'student': _make_user('student', self.school),
            'super_admin_with_school': _make_user('super_admin', self.school),
            'super_admin_no_school': _make_user('super_admin'),
        }

    def snapshot(self):
        from apps.classes.models import Class
        from apps.fees.models import FeeItem
        return (Class.objects.count(), User.objects.count(), FeeItem.objects.count())

    def refused(self, role, payload):
        client = APIClient()
        client.force_authenticate(self.users[role])
        before = self.snapshot()
        resp = client.post('/api/schools/restore/', payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN,
                         f'{role} was not refused: {resp.status_code} {resp.content}')
        self.assertIn('switched off', resp.json()['error'].lower())
        self.assertEqual(self.snapshot(), before, f'{role} changed data through restore')

    def test_every_role_is_refused(self):
        payload = {'confirm': True, 'data': [
            {'model': 'classes.Class', 'fields': {'name': 'JSS1A'}},
            {'model': 'fees.FeeItem', 'fields': {'name': 'Tuition', 'amount': '5000'}},
        ]}
        for role in self.users:
            with self.subTest(role=role):
                self.refused(role, payload)

    def test_a_planted_platform_admin_is_not_created(self):
        payload = {'confirm': True, 'data': [
            {'model': 'accounts.User', 'fields': {
                'email': 'planted@probe.test', 'username': 'planted',
                'role': 'super_admin', 'is_active': True,
            }},
        ]}
        before = User.objects.count()
        self.refused('school_admin', payload)
        self.assertEqual(User.objects.count(), before)
        self.assertFalse(User.objects.filter(email='planted@probe.test').exists())

    def test_refusal_does_not_need_confirm_or_valid_data(self):
        # Even a well-formed request that used to succeed is refused.
        self.refused('super_admin_with_school', {'confirm': True, 'data': []})
        self.refused('school_admin', {'data': []})

