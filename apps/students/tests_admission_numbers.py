"""A school keeps its own admission numbers (plan S9, decision D7). Two schools may use the same
number; sign-in then needs the school. Logins can be made new for students who already exist."""
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class
from apps.schools.models import School
from apps.students.models import StudentProfile
from apps.students.serializers import next_admission_no, parent_login

PASSWORD = 'Strong-pass-123'


def make_student(school, admission, name='Ada', cls=None, password=PASSWORD):
    user = User.objects.create_user(
        username=f'stu-{school.subdomain}-{admission}'.lower(), email=f'{school.subdomain}-{admission}@x.test',
        password=password, role='student', school=school, first_name=name, last_name='Obi')
    StudentProfile.objects.create(user=user, school=school, admission_no=admission, class_group=cls)
    return user


class Base(TestCase):

    def setUp(self):
        cache.clear()
        self.a = School.objects.create(name='Alpha School', subdomain='alpha-adm')
        self.b = School.objects.create(name='Beta School', subdomain='beta-adm')
        self.cls_a = Class.objects.create(school=self.a, name='JSS1A', year_group='JSS1')
        self.cls_b = Class.objects.create(school=self.b, name='JSS1A', year_group='JSS1')
        self.admin_a = User.objects.create_user(username='adm-a', email='adm@a.test', password=PASSWORD,
                                                role='school_admin', school=self.a)
        self.form_a = User.objects.create_user(username='form-a', email='form@a.test', password=PASSWORD,
                                               role='teacher', school=self.a)
        self.cls_a.form_teacher = self.form_a
        self.cls_a.save()
        self.api = APIClient()

    def student_login(self, number, password=PASSWORD, school=None):
        body = {'student_id': number, 'password': password}
        if school:
            body['school'] = school
        return APIClient().post('/api/auth/student-login/', body, format='json')


class OwnNumbersTest(Base):

    def test_two_schools_can_use_the_same_number(self):
        make_student(self.a, '2024/001')
        make_student(self.b, '2024/001')
        self.assertEqual(StudentProfile.objects.filter(admission_no='2024/001').count(), 2)

    def test_one_school_cannot_use_a_number_twice(self):
        make_student(self.a, '2024/001')
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_student(self.a, '2024/001', name='Bayo')

    def test_students_without_a_number_are_not_in_the_way(self):
        for i in range(2):
            user = User.objects.create_user(username=f'nn{i}', email=f'nn{i}@x.test', password=PASSWORD,
                                            role='student', school=self.a)
            StudentProfile.objects.create(user=user, school=self.a, admission_no=None)
        self.assertEqual(StudentProfile.objects.filter(school=self.a, admission_no=None).count(), 2)

    def test_the_next_generated_number_ignores_another_schools_numbers(self):
        number = next_admission_no(self.a)
        make_student(self.b, number)                  # another school already uses that exact text
        self.assertEqual(next_admission_no(self.a), number)
        make_student(self.a, number)
        self.assertNotEqual(next_admission_no(self.a), number)


class SignInTest(Base):

    def setUp(self):
        super().setUp()
        self.ada = make_student(self.a, 'S-100', 'Ada')
        self.bayo = make_student(self.b, 'S-100', 'Bayo')           # same number, other school
        self.unique = make_student(self.a, 'ONLY-A', 'Chi')

    def test_a_unique_number_still_signs_in_without_a_school(self):
        self.assertEqual(self.student_login('ONLY-A').status_code, 200)

    def test_a_shared_number_needs_the_school(self):
        res = self.student_login('S-100')
        self.assertEqual(res.status_code, 400)

    def test_a_shared_number_with_the_right_school_signs_in_the_right_student(self):
        res = self.student_login('S-100', school='alpha-adm')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['student_name'], 'Ada Obi')
        res = self.student_login('S-100', school='beta-adm')
        self.assertEqual(res.json()['student_name'], 'Bayo Obi')

    def test_the_wrong_school_does_not_sign_in_and_says_nothing_new(self):
        wrong = self.student_login('ONLY-A', school='beta-adm')
        bad_password = self.student_login('ONLY-A', password='nope')
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(wrong.json(), bad_password.json())

    def test_the_school_is_matched_without_regard_to_case(self):
        self.assertEqual(self.student_login('S-100', school='ALPHA-ADM').status_code, 200)

    def test_a_parent_signs_in_with_the_childs_number_and_the_school(self):
        parent_password_a = parent_login(self.ada)
        parent_login(self.bayo)
        res = APIClient().post('/api/auth/login/', {'email': 'S-100', 'password': parent_password_a,
                                                    'school': 'alpha-adm'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['role'], 'parent')

    def test_a_parent_with_a_shared_number_and_no_school_does_not_sign_in(self):
        password = parent_login(self.ada)
        parent_login(self.bayo)
        res = APIClient().post('/api/auth/login/', {'email': 'S-100', 'password': password}, format='json')
        self.assertEqual(res.status_code, 401)


class RegenerateLoginsTest(Base):

    def setUp(self):
        super().setUp()
        self.ada = make_student(self.a, 'R-1', 'Ada', self.cls_a)
        self.bayo = make_student(self.a, 'R-2', 'Bayo', self.cls_a)
        self.other = make_student(self.b, 'R-1', 'Chi', self.cls_b)

    def regenerate(self, user, **body):
        self.api.force_authenticate(user)
        return self.api.post('/api/students/regenerate_logins/', body, format='json')

    def test_admin_makes_new_passwords_for_a_whole_class(self):
        res = self.regenerate(self.admin_a, class_id=str(self.cls_a.id))
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertEqual(data['school_code'], 'alpha-adm')
        self.assertEqual({r['admission_no'] for r in data['logins']}, {'R-1', 'R-2'})
        new = {r['admission_no']: r['password'] for r in data['logins']}
        self.assertEqual(self.student_login('R-1', password=new['R-1'], school='alpha-adm').status_code, 200)
        self.assertEqual(self.student_login('R-1', school='alpha-adm').status_code, 400)       # the old one is dead

    def test_a_list_of_students_can_be_chosen_instead_of_a_class(self):
        res = self.regenerate(self.admin_a, students=[str(self.ada.id)])
        self.assertEqual([r['admission_no'] for r in res.json()['logins']], ['R-1'])
        self.ada.refresh_from_db(); self.bayo.refresh_from_db()
        self.assertFalse(self.ada.check_password(PASSWORD))
        self.assertTrue(self.bayo.check_password(PASSWORD))

    def test_parent_passwords_are_made_when_asked(self):
        res = self.regenerate(self.admin_a, class_id=str(self.cls_a.id), include_parents=True)
        row = next(r for r in res.json()['logins'] if r['admission_no'] == 'R-1')
        self.assertTrue(row['parent_password'])
        parent = APIClient().post('/api/auth/login/', {'email': 'R-1', 'password': row['parent_password'],
                                                       'school': 'alpha-adm'}, format='json')
        self.assertEqual(parent.status_code, 200, parent.content)

    def test_without_parents_no_parent_password_is_made(self):
        res = self.regenerate(self.admin_a, class_id=str(self.cls_a.id))
        self.assertTrue(all(r['parent_password'] == '' for r in res.json()['logins']))

    def test_the_form_teacher_does_their_own_class_only(self):
        self.assertEqual(self.regenerate(self.form_a, class_id=str(self.cls_a.id)).status_code, 200)
        other_cls = Class.objects.create(school=self.a, name='JSS1B', year_group='JSS1')
        self.assertEqual(self.regenerate(self.form_a, class_id=str(other_cls.id)).status_code, 403)

    def test_a_teacher_cannot_pick_loose_students_outside_their_class(self):
        outsider = make_student(self.a, 'R-9', 'Dayo', None)
        res = self.regenerate(self.form_a, students=[str(outsider.id)])
        self.assertEqual(res.status_code, 403)

    def test_another_schools_students_are_refused(self):
        res = self.regenerate(self.admin_a, students=[str(self.other.id)])
        self.assertEqual(res.status_code, 400)
        self.other.refresh_from_db()
        self.assertTrue(self.other.check_password(PASSWORD))

    def test_a_class_of_another_school_is_refused(self):
        res = self.regenerate(self.admin_a, class_id=str(self.cls_b.id))
        self.assertIn(res.status_code, (400, 403, 404))

    def test_a_student_cannot_regenerate(self):
        self.assertEqual(self.regenerate(self.ada, class_id=str(self.cls_a.id)).status_code, 403)

    def test_old_sessions_end(self):
        old = self.student_login('R-1', school='alpha-adm').json()
        self.regenerate(self.admin_a, students=[str(self.ada.id)])
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION='Bearer ' + old['access'])
        self.assertEqual(api.get('/api/auth/me/').status_code, 401)

    def test_nothing_is_asked_for_means_an_error(self):
        self.assertEqual(self.regenerate(self.admin_a).status_code, 400)


class LinkSiblingsTest(Base):
    """Brothers and sisters on one parent login, only when an admin says so (decision D9)."""

    def setUp(self):
        super().setUp()
        self.ada = make_student(self.a, 'L-1', 'Ada', self.cls_a)
        self.chi = make_student(self.a, 'L-2', 'Chi', self.cls_a)
        self.pass_ada = parent_login(self.ada)
        self.pass_chi = parent_login(self.chi)

    def link(self, user, ids):
        self.api.force_authenticate(user)
        return self.api.post('/api/students/link_siblings/', {'students': [str(i) for i in ids]}, format='json')

    def parent_signin(self, number, password):
        return APIClient().post('/api/auth/login/', {'email': number, 'password': password, 'school': 'alpha-adm'},
                                format='json')

    def test_the_second_child_joins_the_first_childs_parent(self):
        res = self.link(self.admin_a, [self.ada.id, self.chi.id])
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['separate_logins_removed'], 1)
        self.assertEqual(self.parent_signin('L-1', self.pass_ada).status_code, 200)
        self.assertEqual(self.parent_signin('L-2', self.pass_ada).status_code, 200)       # same login, other child
        self.assertEqual(self.parent_signin('L-2', self.pass_chi).status_code, 401)       # the old one is gone
        parents = User.objects.filter(school=self.a, role='parent')
        self.assertEqual(parents.count(), 1)
        self.assertEqual(parents.first().ward_links.count(), 2)

    def test_the_order_chosen_decides_whose_login_is_kept(self):
        self.link(self.admin_a, [self.chi.id, self.ada.id])
        self.assertEqual(self.parent_signin('L-1', self.pass_chi).status_code, 200)

    def test_two_students_need_to_be_named(self):
        self.assertEqual(self.link(self.admin_a, [self.ada.id]).status_code, 400)

    def test_only_admins_can_join_students(self):
        self.assertEqual(self.link(self.form_a, [self.ada.id, self.chi.id]).status_code, 403)
        self.assertEqual(User.objects.filter(school=self.a, role='parent').count(), 2)

    def test_students_of_another_school_are_refused(self):
        stranger = make_student(self.b, 'L-1', 'Dayo')
        self.assertEqual(self.link(self.admin_a, [self.ada.id, stranger.id]).status_code, 400)

    def test_nothing_changes_when_nobody_has_a_parent_login(self):
        User.objects.filter(role='parent').delete()
        self.assertEqual(self.link(self.admin_a, [self.ada.id, self.chi.id]).status_code, 400)
