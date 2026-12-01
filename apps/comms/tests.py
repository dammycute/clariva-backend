"""Announcements: who may manage them, and which ones each role may read."""
from django.test import TestCase
from django.urls import resolve
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.comms.models import Announcement
from apps.schools.models import School


class NotificationRoutingTests(TestCase):
    def test_notifications_list_resolves_to_notification_viewset(self):
        match = resolve('/api/comms/notifications/')
        self.assertEqual(match.url_name, 'notification-list')

    def test_announcements_list_still_resolves(self):
        match = resolve('/api/comms/')
        self.assertEqual(match.url_name, 'announcement-list')


def make_user(email, role, school=None):
    return User.objects.create_user(
        username=email, email=email, password='x-Strong-pass-1', role=role, school=school
    )


class AnnouncementAccessTest(TestCase):
    def setUp(self):
        self.school = School.objects.create(name='School A', subdomain='comms-a')
        self.other = School.objects.create(name='School B', subdomain='comms-b')

        self.admin = make_user('admin@a.test', 'school_admin', self.school)
        self.officer = make_user('officer@a.test', 'admin_officer', self.school)
        self.principal = make_user('principal@a.test', 'principal', self.school)
        self.teacher = make_user('teacher@a.test', 'teacher', self.school)
        self.student = make_user('student@a.test', 'student', self.school)
        self.bursar = make_user('bursar@a.test', 'bursary', self.school)

        self.draft = Announcement.objects.create(
            school=self.school, title='Draft', body='not yet',
        )
        self.to_all = Announcement.objects.create(
            school=self.school, title='For everyone', body='hello', audience='All',
            published_at='2026-11-30T10:00:00Z',
        )
        self.to_teachers = Announcement.objects.create(
            school=self.school, title='Staff meeting', body='hello', audience='Teachers Only',
            published_at='2026-11-30T10:00:00Z',
        )
        self.to_students = Announcement.objects.create(
            school=self.school, title='Exam timetable', body='hello', audience='Students Only',
            published_at='2026-11-30T10:00:00Z',
        )
        self.to_parents = Announcement.objects.create(
            school=self.school, title='PTC', body='hello', audience='Parents Only',
            published_at='2026-11-30T10:00:00Z',
        )
        Announcement.objects.create(
            school=self.other, title='Other school', body='hello', audience='All',
            published_at='2026-11-30T10:00:00Z',
        )

        self.client = APIClient()

    def as_user(self, user):
        self.client.force_authenticate(user=user)
        return self.client

    def titles(self, user):
        body = self.as_user(user).get('/api/comms/').json()
        rows = body if isinstance(body, list) else body.get('results', [])
        return sorted(r['title'] for r in rows)

    def test_a_school_admin_manages_announcements_and_sees_drafts(self):
        self.assertEqual(self.as_user(self.admin).post(
            '/api/comms/', {'title': 'New', 'body': 'B', 'audience': 'All'},
            format='json').status_code, 201)
        self.assertIn('Draft', self.titles(self.admin))

    def test_an_admin_officer_and_a_principal_can_manage_announcements(self):
        for user in (self.officer, self.principal):
            res = self.as_user(user).post('/api/comms/',
                                          {'title': 'T', 'body': 'B', 'audience': 'All'},
                                          format='json')
            self.assertEqual(res.status_code, 201, f'{user.role}: {res.content}')

    def test_a_teacher_cannot_create_edit_or_delete(self):
        self.assertEqual(self.as_user(self.teacher).post(
            '/api/comms/', {'title': 'T', 'body': 'B'}, format='json').status_code, 403)
        self.assertEqual(self.as_user(self.teacher).patch(
            f'/api/comms/{self.to_all.id}/', {'title': 'changed'}, format='json').status_code, 403)
        self.assertEqual(self.as_user(self.teacher).delete(
            f'/api/comms/{self.to_all.id}/').status_code, 403)
        self.assertTrue(Announcement.objects.filter(pk=self.to_all.pk).exists())

    def test_a_student_cannot_create_edit_or_delete(self):
        self.assertEqual(self.as_user(self.student).post(
            '/api/comms/', {'title': 'T', 'body': 'B'}, format='json').status_code, 403)
        self.assertEqual(self.as_user(self.student).delete(
            f'/api/comms/{self.to_all.id}/').status_code, 403)

    def test_a_teacher_sees_only_published_announcements_for_teachers(self):
        self.assertEqual(self.titles(self.teacher), ['For everyone', 'Staff meeting'])

    def test_a_student_sees_only_published_announcements_for_students(self):
        self.assertEqual(self.titles(self.student), ['Exam timetable', 'For everyone'])

    def test_another_role_sees_only_what_is_for_everyone(self):
        self.assertEqual(self.titles(self.bursar), ['For everyone'])

    def test_another_schools_announcements_stay_out(self):
        self.assertNotIn('Other school', self.titles(self.teacher))

    def test_an_unknown_audience_is_refused(self):
        res = self.as_user(self.admin).post(
            '/api/comms/', {'title': 'T', 'body': 'B', 'audience': 'Everybody'}, format='json')
        self.assertEqual(res.status_code, 400, res.content)

    def test_a_blank_audience_means_everyone(self):
        res = self.as_user(self.admin).post('/api/comms/', {'title': 'T', 'body': 'B'},
                                            format='json')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()['audience'], 'All')

    def test_editing_a_title_keeps_its_audience(self):
        res = self.as_user(self.admin).patch(f'/api/comms/{self.to_teachers.id}/',
                                            {'title': 'Staff meeting (moved)'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.to_teachers.refresh_from_db()
        self.assertEqual(self.to_teachers.audience, 'Teachers Only')

    def test_publishing_keeps_the_audience(self):
        draft = Announcement.objects.create(
            school=self.school, title='Staff only', body='b', audience='Teachers Only',
        )
        res = self.as_user(self.admin).patch(f'/api/comms/{draft.id}/',
                                            {'published_at': '2026-11-30T12:00:00Z'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()['audience'], 'Teachers Only')
        self.assertIn('Staff only', self.titles(self.teacher))
        self.assertNotIn('Staff only', self.titles(self.student))

    def test_an_older_announcement_with_no_audience_is_shown_to_everyone(self):
        old = Announcement.objects.create(
            school=self.school, title='Old notice', body='hello', audience=None,
            published_at='2026-11-29T10:00:00Z',
        )
        self.assertIn('Old notice', self.titles(self.student))
        self.assertIn(old.title, self.titles(self.teacher))
