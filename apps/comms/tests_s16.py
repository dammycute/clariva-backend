"""Plan S16: announcements reach the people they are for, with unread marks."""
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.comms.models import Announcement, AnnouncementRead
from apps.guardian.models import GuardianStudent
from apps.messaging import send as sending
from apps.schools.models import School
from apps.students.models import StudentProfile


def person(email, role, school):
    return User.objects.create_user(username=email, email=email, password='x-Strong-pass-1', role=role, school=school)


class Base(TestCase):
    def setUp(self):
        sending.OUTBOX.clear()
        self.school = School.objects.create(name='News School', subdomain='news-a')
        self.other = School.objects.create(name='Other School', subdomain='news-b')
        self.admin = person('admin@n.test', 'school_admin', self.school)
        self.principal = person('principal@n.test', 'principal', self.school)
        self.teacher = person('teacher@n.test', 'teacher', self.school)
        self.bursar = person('bursar@n.test', 'bursary', self.school)
        self.student = person('stu@n.test', 'student', self.school)
        self.parent = person('parent@n.test', 'parent', self.school)
        StudentProfile.objects.create(user=self.student, school=self.school, admission_no='N-1', guardian_email='mum@gmail.com')
        GuardianStudent.objects.create(guardian=self.parent, student=self.student)
        self.api = APIClient()

    def news(self, title, audience='All', published=True, school=None):
        return Announcement.objects.create(school=school or self.school, title=title, body=f'{title} body', audience=audience,
                                           published_at=timezone.now() if published else None, created_by=self.admin)

    def get(self, who, path='/api/portal/announcements/'):
        self.api.force_authenticate(who)
        return self.api.get(path)

    def titles(self, who):
        return [i['title'] for i in self.get(who).json()['items']]


class WhoReadsWhatTest(Base):
    def test_each_role_reads_only_the_audiences_it_belongs_to(self):
        self.news('For all'); self.news('For teachers', 'Teachers Only'); self.news('For students', 'Students Only'); self.news('For parents', 'Parents Only')
        self.assertEqual(sorted(self.titles(self.student)), ['For all', 'For students'])
        self.assertEqual(sorted(self.titles(self.parent)), ['For all', 'For parents'])
        for staff in (self.teacher, self.principal, self.bursar, self.admin):
            self.assertEqual(sorted(self.titles(staff)), ['For all', 'For teachers'], staff.role)

    def test_drafts_and_other_schools_never_appear(self):
        self.news('Draft', published=False); self.news('Elsewhere', school=self.other); self.news('Mine')
        self.assertEqual(self.titles(self.parent), ['Mine'])

    def test_a_blank_audience_on_an_old_row_means_everyone(self):
        Announcement.objects.create(school=self.school, title='Old', body='b', audience=None, published_at=timezone.now())
        self.assertEqual(self.titles(self.student), ['Old'])

    def test_newest_first(self):
        old = self.news('First'); Announcement.objects.filter(pk=old.pk).update(published_at=timezone.now() - timezone.timedelta(days=2))
        self.news('Second')
        self.assertEqual(self.titles(self.parent), ['Second', 'First'])

    def test_a_signed_out_request_is_refused(self):
        self.assertIn(APIClient().get('/api/portal/announcements/').status_code, (401, 403))


class UnreadMarksTest(Base):
    def test_everything_is_unread_until_opened_and_reading_is_per_person(self):
        a = self.news('One'); self.news('Two')
        self.assertEqual(self.get(self.parent).json()['unread'], 2)
        self.api.force_authenticate(self.parent)
        self.assertEqual(self.api.post(f'/api/portal/announcements/{a.id}/read/').status_code, 200)
        body = self.get(self.parent).json()
        self.assertEqual(body['unread'], 1)
        self.assertEqual([i['read'] for i in body['items']].count(True), 1)
        self.assertEqual(self.get(self.student).json()['unread'], 2)             # another person is unaffected

    def test_marking_twice_is_harmless(self):
        a = self.news('One')
        self.api.force_authenticate(self.parent)
        for _ in range(2):
            self.assertEqual(self.api.post(f'/api/portal/announcements/{a.id}/read/').status_code, 200)
        self.assertEqual(AnnouncementRead.objects.count(), 1)

    def test_a_person_cannot_mark_what_they_cannot_read(self):
        secret = self.news('Staff only', 'Teachers Only')
        elsewhere = self.news('Elsewhere', school=self.other)
        draft = self.news('Draft', published=False)
        self.api.force_authenticate(self.parent)
        for item in (secret, elsewhere, draft):
            self.assertEqual(self.api.post(f'/api/portal/announcements/{item.id}/read/').status_code, 404)
        self.assertFalse(AnnouncementRead.objects.exists())

    def test_read_all_marks_only_what_they_can_read(self):
        self.news('One'); self.news('Two'); self.news('Staff only', 'Teachers Only')
        self.api.force_authenticate(self.parent)
        self.assertEqual(self.api.post('/api/portal/announcements/read_all/').json()['read'], 2)
        self.assertEqual(self.get(self.parent).json()['unread'], 0)
        self.assertEqual(AnnouncementRead.objects.count(), 2)

    def test_a_parent_token_reaches_the_announcements_but_not_the_staff_address(self):
        from rest_framework_simplejwt.tokens import RefreshToken
        self.news('For all')
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(self.parent).access_token}')
        self.assertEqual(client.get('/api/portal/announcements/').status_code, 200)
        self.assertEqual(client.get('/api/comms/').status_code, 403)
        self.assertEqual(client.get('/api/comms/notifications/').status_code, 403)


class PublishingTest(Base):
    def make(self, **extra):
        self.api.force_authenticate(self.admin)
        return self.api.post('/api/comms/', {'title': 'Mid-term break', 'body': 'School closes at noon.', 'audience': 'All', **extra}, format='json')

    def test_publish_and_unpublish_move_it_in_and_out_of_what_people_read(self):
        item = self.make().json()
        self.assertEqual(self.titles(self.parent), [])
        self.api.force_authenticate(self.admin)
        self.assertEqual(self.api.post(f'/api/comms/{item["id"]}/publish/').status_code, 200)
        self.assertEqual(self.titles(self.parent), ['Mid-term break'])
        self.api.force_authenticate(self.admin)
        self.assertEqual(self.api.post(f'/api/comms/{item["id"]}/unpublish/').status_code, 200)
        self.assertEqual(self.titles(self.parent), [])

    def test_withdrawn_students_are_not_emailed(self):
        gone = person('gone@n.test', 'student', self.school)
        StudentProfile.objects.create(user=gone, school=self.school, admission_no='N-2', student_status='withdrawn')
        from unittest import mock
        with mock.patch('apps.comms.views.events.announcement') as told:
            item = self.news('Break', published=False)
            self.api.force_authenticate(self.admin)
            self.api.post(f'/api/comms/{item.id}/publish/')
        sent_to = [u.pk for u in told.call_args[0][3]]
        self.assertIn(self.student.pk, sent_to)
        self.assertNotIn(gone.pk, sent_to)

    def test_only_managers_can_publish(self):
        item = self.news('Draft', published=False)
        self.api.force_authenticate(self.teacher)
        self.assertEqual(self.api.post(f'/api/comms/{item.id}/publish/').status_code, 403)
        item.refresh_from_db()
        self.assertIsNone(item.published_at)

    def test_another_schools_admin_cannot_publish_it(self):
        item = self.news('Draft', published=False)
        stranger = person('a@o.test', 'school_admin', self.other)
        self.api.force_authenticate(stranger)
        self.assertEqual(self.api.post(f'/api/comms/{item.id}/publish/').status_code, 404)

    def test_families_are_emailed_once_on_publishing_and_only_if_the_school_allows_it(self):
        item = self.make().json()
        self.api.post(f'/api/comms/{item["id"]}/publish/')
        self.assertEqual(sending.OUTBOX, [])                                      # school mail is off by default
        self.school.message_settings = {'school_life': True}; self.school.save()
        again = self.make(title='Sports day').json()
        self.api.force_authenticate(self.admin)
        self.api.post(f'/api/comms/{again["id"]}/publish/')
        self.api.post(f'/api/comms/{again["id"]}/publish/')                       # a second press sends nothing more
        mails = [m for m in sending.OUTBOX if m['to'] == 'mum@gmail.com']
        self.assertEqual(len(mails), 1)
        self.assertIn('Sports day', mails[0]['subject'])

    def test_a_staff_only_announcement_is_not_emailed_to_families(self):
        self.school.message_settings = {'school_life': True}; self.school.save()
        item = self.make(audience='Teachers Only').json()
        self.api.post(f'/api/comms/{item["id"]}/publish/')
        self.assertEqual(sending.OUTBOX, [])

    def test_a_mail_failure_does_not_stop_publishing(self):
        from unittest import mock
        self.school.message_settings = {'school_life': True}; self.school.save()
        item = self.make().json()
        with mock.patch('apps.messaging.send._deliver', side_effect=RuntimeError('down')):
            self.assertEqual(self.api.post(f'/api/comms/{item["id"]}/publish/').status_code, 200)
        self.assertEqual(self.titles(self.parent), ['Mid-term break'])
