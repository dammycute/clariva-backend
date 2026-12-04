"""The inbox behind the bell: a person's own notices and the announcements meant for them, each with a read mark."""
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.comms.models import Announcement, AnnouncementRead, Notification
from apps.guardian.models import GuardianStudent
from apps.schools.models import School
from apps.students.models import StudentProfile

INBOX = '/api/portal/inbox/'


def person(email, role, school):
    return User.objects.create_user(username=email, email=email, password='x-Strong-pass-1', role=role, school=school)


class InboxTest(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='Inbox School', subdomain='inbox-a')
        self.other = School.objects.create(name='Other School', subdomain='inbox-b')
        self.admin = person('admin@i.test', 'school_admin', self.school)
        self.teacher = person('teacher@i.test', 'teacher', self.school)
        self.student = person('stu@i.test', 'student', self.school)
        self.student2 = person('stu2@i.test', 'student', self.school)
        self.parent = person('parent@i.test', 'parent', self.school)
        StudentProfile.objects.create(user=self.student, school=self.school, admission_no='I-1')
        GuardianStudent.objects.create(guardian=self.parent, student=self.student)
        self.api = APIClient()

    def news(self, title, audience='All', published=True, school=None):
        return Announcement.objects.create(school=school or self.school, title=title, body=f'{title} body', audience=audience,
                                           published_at=timezone.now() if published else None, created_by=self.admin)

    def notice(self, who, title='Attendance Recorded', **extra):
        return Notification.objects.create(school=self.school, recipient=who, notif_type='attendance', title=title,
                                           message='Your attendance was marked.', **extra)

    def inbox(self, who):
        self.api.force_authenticate(who)
        return self.api.get(INBOX).json()

    def post(self, who, path, body=None):
        self.api.force_authenticate(who)
        return self.api.post(path, body or {}, format='json')

    def test_a_person_sees_their_own_notices_and_the_announcements_meant_for_them(self):
        self.notice(self.student, link='/student/attendance')
        self.notice(self.student2, title='Not mine')
        self.news('For everyone')
        self.news('For students', 'Students Only')
        self.news('For teachers', 'Teachers Only')
        self.news('Not yet out', published=False)
        self.news('Another school', school=self.other)
        data = self.inbox(self.student)
        titles = sorted(i['title'] for i in data['items'])
        self.assertEqual(titles, ['Attendance Recorded', 'For everyone', 'For students'])
        self.assertEqual(data['unread'], 3)
        notice = next(i for i in data['items'] if i['kind'] == 'notification')
        self.assertEqual(notice['link'], '/student/attendance')

    def test_every_role_gets_the_announcements_for_it(self):
        self.news('All')
        self.news('Teachers', 'Teachers Only')
        self.news('Parents', 'Parents Only')
        self.assertEqual(sorted(i['title'] for i in self.inbox(self.teacher)['items']), ['All', 'Teachers'])
        self.assertEqual(sorted(i['title'] for i in self.inbox(self.parent)['items']), ['All', 'Parents'])
        self.assertEqual(sorted(i['title'] for i in self.inbox(self.admin)['items']), ['All', 'Teachers'])

    def test_the_admin_does_not_see_the_notices_made_for_students(self):
        self.notice(self.student)
        self.assertEqual(self.inbox(self.admin)['items'], [])

    def test_reading_a_notice_lowers_the_count_and_only_for_that_person(self):
        n = self.notice(self.student)
        self.assertEqual(self.post(self.student, f'{INBOX}read/', {'kind': 'notification', 'id': str(n.id)}).status_code, 200)
        self.assertEqual(self.inbox(self.student)['unread'], 0)
        self.assertTrue(self.inbox(self.student)['items'][0]['read'])

    def test_reading_an_announcement_is_the_same_mark_the_announcements_page_uses(self):
        a = self.news('Fees due')
        b = self.news('Sports day')
        self.assertEqual(self.inbox(self.student)['unread'], 2)
        self.assertEqual(self.post(self.student, f'{INBOX}read/', {'kind': 'announcement', 'id': str(a.id)}).status_code, 200)
        self.assertTrue(AnnouncementRead.objects.filter(announcement=a, user=self.student).exists())
        self.post(self.student, f'/api/portal/announcements/{b.id}/read/')                    # opened on the page instead
        data = self.inbox(self.student)
        self.assertEqual(data['unread'], 0)
        self.assertTrue(all(i['read'] for i in data['items']))
        self.assertEqual(self.inbox(self.teacher)['unread'], 2)                                 # the teacher's own marks are untouched

    def test_one_person_reading_does_not_read_it_for_another(self):
        a = self.news('For all')
        self.post(self.student, f'{INBOX}read/', {'kind': 'announcement', 'id': str(a.id)})
        self.assertEqual(self.inbox(self.parent)['unread'], 1)

    def test_a_notice_of_someone_else_or_a_made_up_id_is_not_found(self):
        n = self.notice(self.student2)
        self.assertEqual(self.post(self.student, f'{INBOX}read/', {'kind': 'notification', 'id': str(n.id)}).status_code, 404)
        n.refresh_from_db()
        self.assertFalse(n.read)
        self.assertEqual(self.post(self.student, f'{INBOX}read/', {'kind': 'notification', 'id': 'not-an-id'}).status_code, 404)
        hidden = self.news('Teachers', 'Teachers Only')
        self.assertEqual(self.post(self.student, f'{INBOX}read/', {'kind': 'announcement', 'id': str(hidden.id)}).status_code, 404)
        self.assertEqual(self.post(self.student, f'{INBOX}read/', {'kind': 'other', 'id': '1'}).status_code, 400)

    def test_mark_all_reads_everything_of_this_person_only(self):
        self.notice(self.student)
        mine2 = self.notice(self.student)
        theirs = self.notice(self.student2)
        self.news('One')
        self.news('Two')
        res = self.post(self.student, f'{INBOX}read_all/')
        self.assertEqual((res.status_code, res.json()['read']), (200, 4))
        self.assertEqual(self.inbox(self.student)['unread'], 0)
        theirs.refresh_from_db()
        self.assertFalse(theirs.read)
        self.assertEqual(self.inbox(self.parent)['unread'], 2)                                  # the parent still has the news
        mine2.refresh_from_db()
        self.assertTrue(mine2.read)

    def test_the_count_is_the_true_count_even_past_the_list_length(self):
        for n in range(25):
            self.notice(self.student, title=f'n{n}')
        data = self.inbox(self.student)
        self.assertEqual((data['unread'], len(data['items'])), (25, 20))

    def test_newest_first_and_a_long_announcement_is_cut_short(self):
        self.news('Older')
        a = self.news('Long one')
        Announcement.objects.filter(pk=a.pk).update(body='word ' * 100)
        self.notice(self.student, title='Newest')
        items = self.inbox(self.student)['items']
        self.assertEqual(items[0]['title'], 'Newest')
        long = next(i for i in items if i['title'] == 'Long one')
        self.assertLessEqual(len(long['message']), 140)
        self.assertTrue(long['message'].endswith('…'))

    def test_a_signed_out_visitor_gets_nothing(self):
        self.assertIn(APIClient().get(INBOX).status_code, (401, 403))
