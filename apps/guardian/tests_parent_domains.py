"""Old phone-number parent accounts have made-up addresses. The domain was once spelled with one r; accounts
made then keep that address, so both spellings must still be recognised."""
from django.test import TestCase

from apps.accounts.models import User
from apps.messaging.send import made_up_address
from apps.schools.models import School

from .models import GuardianStudent
from .services import generated_parent, generated_parents


class OldParentDomainTest(TestCase):

    def setUp(self):
        self.school = School.objects.create(name='Queens', subdomain='queens-pd')
        self.child = User.objects.create_user(username='kid', role='student', school=self.school)

    def parent(self, username, email):
        user = User.objects.create_user(username=username, email=email, role='parent', school=self.school)
        GuardianStudent.objects.create(guardian=user, student=self.child)
        return user

    def test_both_spellings_count_as_old_phone_accounts(self):
        self.parent('old1', '08011112222@parent.clariva.ng')
        self.parent('old2', '08033334444@PARENT.CLARRIVA.NG')
        login = self.parent('login', '')
        self.assertEqual(generated_parent(student=self.child), login)
        self.assertEqual(generated_parents([self.child]), {self.child.pk: login})

    def test_no_email_is_ever_sent_to_either_spelling(self):
        self.assertTrue(made_up_address('x@parent.clariva.ng'))
        self.assertTrue(made_up_address('x@parent.clarriva.ng'))
        self.assertFalse(made_up_address('ada@gmail.com'))
