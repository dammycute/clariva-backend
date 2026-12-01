"""P0-02: who may manage whom (owner rule R2). P0-05: inactive means no access (rule R3)."""
import io

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.guardian.models import GuardianStudent
from apps.schools.models import School
from apps.staff.models import StaffProfile, TeacherProfile
from apps.students.models import StudentProfile

PW = 'x-Strong-pass-1'


def user(name, role, school=None):
    return User.objects.create_user(username=name, email=f'{name}@x.test', password=PW, role=role, school=school)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Ranks', subdomain='ranks-a')
        self.platform = user('platform', 'super_admin')
        self.admin = user('admin', 'school_admin', self.school)
        self.admin2 = user('admin2', 'school_admin', self.school)
        self.officer = user('officer', 'admin_officer', self.school)
        self.principal = user('principal', 'principal', self.school)
        self.bursar = user('bursar', 'bursary', self.school)
        self.teacher = user('teacher', 'teacher', self.school)
        TeacherProfile.objects.create(user=self.teacher, school=self.school, status='active')
        for person in (self.admin, self.admin2, self.officer, self.principal, self.bursar):
            StaffProfile.objects.create(user=person, school=self.school, status='active')

    def api(self, who):
        client = APIClient()
        client.force_authenticate(who)
        return client

    def new_staff(self, who, role, email='new@x.test'):
        return self.api(who).post('/api/staff/', {'first_name': 'N', 'last_name': 'P', 'user_email': email,
                                                  'staff_role': role}, format='json')


class RankTest(Base):
    def test_officer_and_principal_cannot_reset_higher_or_equal_accounts(self):
        for who in (self.officer, self.principal):
            for target in (self.admin, self.officer, self.principal):
                with self.subTest(who=who.role, target=target.role):
                    res = self.api(who).post(f'/api/staff/{target.id}/create_account/')
                    self.assertEqual(res.status_code, 403, res.content)
                    target.refresh_from_db()
                    self.assertTrue(target.check_password(PW), 'the password was changed')

    def test_a_school_admin_cannot_reset_another_school_admin(self):
        self.assertEqual(self.api(self.admin).post(f'/api/staff/{self.admin2.id}/create_account/').status_code, 403)

    def test_officer_and_principal_cannot_edit_or_delete_an_admin(self):
        for who in (self.officer, self.principal):
            res = self.api(who).patch(f'/api/staff/{self.admin.id}/', {'user_email': 'taken@x.test'}, format='json')
            self.assertEqual(res.status_code, 403, res.content)
            self.assertEqual(self.api(who).delete(f'/api/staff/{self.admin.id}/').status_code, 403)
        self.assertEqual(User.objects.get(pk=self.admin.pk).email, 'admin@x.test')

    def test_who_may_create_which_role(self):
        cases = [(self.officer, 'ADMIN', 403), (self.officer, 'Principal', 403), (self.officer, 'Admin Officer', 403),
                 (self.principal, 'ADMIN', 403), (self.admin, 'Admin', 403),
                 (self.admin, 'Principal', 201), (self.admin, 'Admin Officer', 201),
                 (self.officer, 'Teacher', 201), (self.principal, 'Bursar', 201),
                 (self.platform, 'Teacher', None)]
        for i, (who, role, expected) in enumerate(cases):
            if expected is None:
                continue
            with self.subTest(who=who.role, role=role):
                res = self.new_staff(who, role, email=f'c{i}@x.test')
                self.assertEqual(res.status_code, expected, res.content)

    def test_an_unknown_role_is_refused_not_made_a_teacher(self):
        res = self.new_staff(self.admin, 'Headmaster Supreme')
        self.assertEqual(res.status_code, 400, res.content)
        self.assertFalse(User.objects.filter(email='new@x.test').exists())

    def test_the_roles_the_website_offers_are_still_accepted(self):
        for i, role in enumerate(['Teacher', 'Vice Principal', 'Head of Department', 'Accountant', 'Nurse', 'Cleaner']):
            with self.subTest(role=role):
                self.assertEqual(self.new_staff(self.admin, role, email=f'w{i}@x.test').status_code, 201)

    def test_import_obeys_the_same_rule(self):
        csv = ('first_name,last_name,email,role\nA,One,i1@x.test,ADMIN\nB,Two,i2@x.test,Teacher\n'
               'C,Three,i3@x.test,Wizard\n')
        res = self.api(self.officer).post('/api/staff/import_csv/', {'csv': csv}, format='json')
        # the two refused rows stop the whole file: nothing is made until it is fixed
        self.assertEqual(res.json()['created'], 0, res.content)
        self.assertEqual(len(res.json()['errors']), 2)
        self.assertFalse(User.objects.filter(email__startswith='i').exists())

    def test_a_staff_password_reset_forces_a_new_password(self):
        res = self.api(self.admin).post(f'/api/staff/{self.teacher.id}/create_account/')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(User.objects.get(pk=self.teacher.pk).must_change_password)

    def test_generic_user_creation_cannot_leave_the_school_or_climb(self):
        other = School.objects.create(name='Elsewhere', subdomain='ranks-b')
        body = {'email': 'made@x.test', 'password': PW, 'first_name': 'M', 'last_name': 'D', 'role': 'teacher'}
        res = self.api(self.admin).post('/api/auth/admin/create-user/', body, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(User.objects.get(email='made@x.test').school_id, self.school.id)
        bad = self.api(self.admin).post('/api/auth/admin/create-user/',
                                        {**body, 'email': 'm2@x.test', 'school': str(other.id)}, format='json')
        self.assertEqual(bad.status_code, 400, bad.content)
        for role in ('school_admin', 'super_admin'):
            res = self.api(self.admin).post('/api/auth/admin/create-user/',
                                            {**body, 'email': f'{role}@x.test', 'role': role}, format='json')
            self.assertEqual(res.status_code, 400, res.content)

    def test_the_platform_admin_cannot_remove_the_last_school_admin(self):
        self.assertEqual(self.api(self.platform).delete(f'/api/staff/{self.admin2.id}/').status_code, 204)
        res = self.api(self.platform).patch(f'/api/staff/{self.admin.id}/', {'status': 'inactive'}, format='json')
        self.assertEqual(res.status_code, 403, res.content)
        self.assertTrue(User.objects.get(pk=self.admin.pk).is_active)
        self.assertEqual(self.api(self.platform).delete(f'/api/staff/{self.admin.id}/').status_code, 403)


class InactiveMeansNoAccessTest(Base):
    def setUp(self):
        super().setUp()
        self.cls = Class.objects.create(school=self.school, name='S1', year_group='SS1')
        self.student = user('pupil', 'student', self.school)
        StudentProfile.objects.create(user=self.student, school=self.school, admission_no='R-1', class_group=self.cls)
        self.parent = user('parent', 'parent', self.school)
        GuardianStudent.objects.create(guardian=self.parent, student=self.student)

    def tokens(self, who):
        cache.clear()
        res = APIClient().post('/api/auth/login/', {'email': who.email, 'password': PW}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def can_sign_in(self, who):
        cache.clear()
        return APIClient().post('/api/auth/login/', {'email': who.email, 'password': PW},
                                format='json').status_code == 200

    def assert_locked_out(self, who, tokens):
        self.assertFalse(self.can_sign_in(who), 'new sign-in worked')
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {tokens["access"]}')
        self.assertEqual(client.get('/api/auth/me/').status_code, 401, 'the old token still works')
        again = APIClient().post('/api/auth/refresh/', {'refresh': tokens['refresh']}, format='json')
        self.assertEqual(again.status_code, 401, f'refresh still works: {again.content}')

    def set_staff(self, status):
        res = self.api(self.admin).patch(f'/api/staff/{self.teacher.id}/', {'status': status}, format='json')
        self.assertEqual(res.status_code, 200, res.content)

    def set_student(self, status):
        res = self.api(self.admin).patch(f'/api/students/{self.student.id}/', {'student_status': status}, format='json')
        self.assertEqual(res.status_code, 200, res.content)

    def test_inactive_staff_lose_every_way_in(self):
        tokens = self.tokens(self.teacher)
        self.set_staff('inactive')
        self.assert_locked_out(self.teacher, tokens)

    def test_making_staff_active_again_restores_access(self):
        self.set_staff('inactive')
        self.set_staff('active')
        self.assertTrue(self.can_sign_in(self.teacher))

    def test_each_blocked_student_status(self):
        for status in ('inactive', 'withdrawn', 'transferred', 'graduated', 'suspended'):
            with self.subTest(status=status):
                self.set_student('active')
                tokens = self.tokens(self.student)
                self.set_student(status)
                self.assert_locked_out(self.student, tokens)

    def test_the_parent_is_blocked_with_the_child_except_when_suspended(self):
        self.set_student('suspended')
        self.assertTrue(self.can_sign_in(self.parent))
        tokens = self.tokens(self.parent)
        self.set_student('withdrawn')
        self.assert_locked_out(self.parent, tokens)
        self.set_student('active')
        self.assertTrue(self.can_sign_in(self.parent))

    def test_a_parent_with_another_child_in_school_keeps_access(self):
        sister = user('sister', 'student', self.school)
        StudentProfile.objects.create(user=sister, school=self.school, admission_no='R-2', class_group=self.cls)
        GuardianStudent.objects.create(guardian=self.parent, student=sister)
        self.set_student('withdrawn')
        self.assertTrue(self.can_sign_in(self.parent))

    def test_a_new_parent_login_for_a_withdrawn_child_does_not_open_a_door(self):
        self.set_student('withdrawn')
        late = user('late-parent', 'parent', self.school)
        GuardianStudent.objects.create(guardian=late, student=self.student)
        self.assertFalse(self.can_sign_in(late))

    def test_an_unrelated_edit_does_not_switch_an_account_back_on(self):
        User.objects.filter(pk=self.teacher.pk).update(is_active=False)     # turned off by the platform
        self.api(self.admin).patch(f'/api/staff/{self.teacher.id}/', {'qualification': 'BSc'}, format='json')
        self.assertFalse(User.objects.get(pk=self.teacher.pk).is_active)

    def test_the_report_counts_old_records_and_changes_nothing(self):
        TeacherProfile.objects.filter(user=self.teacher).update(status='inactive')   # saved before this rule
        out = io.StringIO()
        call_command('report_blocked_accounts', stdout=out)
        self.assertIn('staff marked inactive who can still sign in: 1', out.getvalue())
        self.assertTrue(User.objects.get(pk=self.teacher.pk).is_active)
