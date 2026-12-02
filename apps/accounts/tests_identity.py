"""Phone confirmation and phone sign-in (D18), forgotten-password codes, email confirmation, and the
single-use set-password link. Texts and emails go to in-memory lists; nothing is sent."""
import re
from datetime import timedelta

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken

from apps.accounts.models import User
from apps.messaging import codes, sms
from apps.messaging import send as sending
from apps.messaging.links import create_set_password_token
from apps.messaging.models import MessageLog, OneTimeCode, SetPasswordToken
from apps.messaging.phone import normalize_phone, phone_fingerprint
from apps.schools.models import School

PASSWORD = 'Strong-pass-123'
PHONE = '08031234567'
E164 = '+2348031234567'


def make(email, role, school=None, **extra):
    return User.objects.create_user(username=email, email=email, password=PASSWORD, role=role, school=school, **extra)


class Base(TestCase):

    def setUp(self):
        cache.clear()
        sending.OUTBOX.clear()
        sms.SMS_OUTBOX.clear()
        self.school = School.objects.create(name='Queens College', subdomain='queens-id')
        self.teacher = make('teacher@gmail.com', 'teacher', self.school, first_name='Ada')
        self.admin = make('admin@gmail.com', 'school_admin', self.school)
        self.student = make('stu@queens-id.clarriva.com', 'student', self.school)
        self.api = APIClient()

    def as_user(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def code_from_sms(self):
        return re.search(r'\b(\d{6})\b', sms.SMS_OUTBOX[-1]['text']).group(1)

    def code_from_email(self):
        return re.search(r'\b(\d{6})\b', sending.OUTBOX[-1]['text']).group(1)

    def confirm_phone(self, user=None, phone=PHONE):
        user = user or self.teacher
        client = self.as_user(user)
        client.post('/api/auth/phone/send-code/', {'phone': phone}, format='json')
        res = client.post('/api/auth/phone/verify/', {'phone': phone, 'code': self.code_from_sms()}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        user.refresh_from_db()
        return user


class PhoneNumberTest(TestCase):

    def test_many_ways_of_writing_one_number(self):
        for raw in ('08031234567', '8031234567', '+234 803 123 4567', '2348031234567', '0803-123-4567'):
            self.assertEqual(normalize_phone(raw), E164, raw)

    def test_numbers_that_cannot_get_a_text_are_refused(self):
        for raw in ('', '12345', '01234567890', '0121234567', '+44 7911 123456', None, 'abc'):
            self.assertIsNone(normalize_phone(raw), raw)

    def test_the_fingerprint_is_stable_and_keyed(self):
        self.assertEqual(phone_fingerprint(E164), phone_fingerprint(normalize_phone(PHONE)))
        self.assertNotIn('803', phone_fingerprint(E164))


class CodesTest(Base):

    def test_a_code_works_once_for_the_right_value_only(self):
        code, why = codes.issue_code('verify_phone', E164, self.teacher)
        self.assertEqual((len(code), why), (6, ''))
        self.assertTrue(codes.check_code('verify_phone', E164, code))
        self.assertFalse(codes.check_code('verify_phone', E164, code))               # used

    def test_the_code_is_never_stored_as_typed(self):
        code, _ = codes.issue_code('verify_phone', E164, self.teacher)
        row = OneTimeCode.objects.get()
        self.assertNotIn(code, row.code_hash)
        self.assertNotIn(code, str(row.__dict__))

    def test_a_code_for_one_purpose_or_number_does_not_work_for_another(self):
        code, _ = codes.issue_code('verify_phone', E164, self.teacher)
        self.assertFalse(codes.check_code('login_phone', E164, code))
        self.assertFalse(codes.check_code('verify_phone', '+2348051234567', code))
        self.assertTrue(codes.check_code('verify_phone', E164, code))

    def test_five_wrong_tries_lock_even_the_right_code(self):
        code, _ = codes.issue_code('login_phone', E164, self.teacher)
        wrong = '000000' if code != '000000' else '111111'
        for _ in range(codes.MAX_TRIES):
            self.assertFalse(codes.check_code('login_phone', E164, wrong))
        self.assertFalse(codes.check_code('login_phone', E164, code))

    def test_a_code_expires(self):
        code, _ = codes.issue_code('login_phone', E164, self.teacher)
        OneTimeCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertFalse(codes.check_code('login_phone', E164, code))

    def test_a_new_code_cancels_the_old_one_and_a_resend_has_to_wait(self):
        first, _ = codes.issue_code('login_phone', E164, self.teacher)
        self.assertEqual(codes.issue_code('login_phone', E164, self.teacher), ('', 'wait'))
        OneTimeCode.objects.update(created_at=timezone.now() - timedelta(seconds=120))
        second, why = codes.issue_code('login_phone', E164, self.teacher)
        self.assertEqual(why, '')
        if first != second:
            self.assertFalse(codes.check_code('login_phone', E164, first))
        self.assertTrue(codes.check_code('login_phone', E164, second))

    def test_only_a_few_codes_an_hour_for_one_number(self):
        for _ in range(codes.PER_TARGET_PER_HOUR):
            code, why = codes.issue_code('login_phone', E164, None)
            self.assertEqual(why, '')
            OneTimeCode.objects.update(created_at=timezone.now() - timedelta(seconds=120))
        self.assertEqual(codes.issue_code('login_phone', E164, None), ('', 'limit'))

    def test_non_numbers_are_refused_without_using_a_try(self):
        code, _ = codes.issue_code('login_phone', E164, self.teacher)
        self.assertFalse(codes.check_code('login_phone', E164, 'abcdef'))
        self.assertFalse(codes.check_code('login_phone', E164, '12'))
        self.assertEqual(OneTimeCode.objects.get().tries, 0)
        self.assertTrue(codes.check_code('login_phone', E164, code))


class ConfirmPhoneTest(Base):

    def test_a_confirmed_number_is_stored_in_one_format_with_a_fingerprint(self):
        user = self.confirm_phone()
        self.assertEqual(user.phone, E164)
        self.assertEqual(user.phone_hash, phone_fingerprint(E164))
        self.assertIsNotNone(user.phone_verified_at)

    def test_the_code_arrives_as_a_short_text_with_no_link_and_the_number_is_masked_in_the_answer(self):
        res = self.as_user(self.teacher).post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn('+234803***4567', res.json()['detail'])
        text = sms.SMS_OUTBOX[-1]['text']
        self.assertIn('Clarriva', text)
        self.assertNotIn('http', text)
        self.assertLess(len(text), 160)
        self.assertEqual(sms.SMS_OUTBOX[-1]['to'], E164)

    def test_the_text_log_never_holds_the_code_or_the_whole_number(self):
        self.as_user(self.teacher).post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json')
        row = MessageLog.objects.get(channel='sms')
        self.assertEqual(row.kind, 'code')
        self.assertNotIn(self.code_from_sms(), str(row.__dict__))
        self.assertNotIn('8031234567', str(row.__dict__))

    def test_a_bad_number_is_refused_plainly(self):
        res = self.as_user(self.teacher).post('/api/auth/phone/send-code/', {'phone': '123'}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertIn('Nigerian mobile number', res.json()['detail'])
        self.assertEqual(sms.SMS_OUTBOX, [])

    def test_only_staff_and_only_signed_in_people_can_ask(self):
        self.assertEqual(self.as_user(self.student).post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json').status_code, 403)
        self.assertEqual(self.api.post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json').status_code, 401)

    def test_a_wrong_or_reused_code_does_not_confirm(self):
        client = self.as_user(self.teacher)
        client.post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json')
        code = self.code_from_sms()
        wrong = '000000' if code != '000000' else '111111'
        self.assertEqual(client.post('/api/auth/phone/verify/', {'phone': PHONE, 'code': wrong}, format='json').status_code, 400)
        self.assertEqual(client.post('/api/auth/phone/verify/', {'phone': PHONE, 'code': code}, format='json').status_code, 200)
        self.assertEqual(client.post('/api/auth/phone/verify/', {'phone': PHONE, 'code': code}, format='json').status_code, 400)

    def test_a_code_for_one_number_does_not_confirm_another(self):
        client = self.as_user(self.teacher)
        client.post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json')
        res = client.post('/api/auth/phone/verify/', {'phone': '08051234567', 'code': self.code_from_sms()}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_a_number_already_confirmed_by_someone_else_gets_no_text_and_the_same_answer(self):
        self.confirm_phone(self.teacher)
        sms.SMS_OUTBOX.clear()
        res = self.as_user(self.admin).post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(sms.SMS_OUTBOX, [])

    def test_two_accounts_can_never_both_hold_a_confirmed_number(self):
        self.confirm_phone(self.teacher)
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.filter(pk=self.admin.pk).update(phone_hash=phone_fingerprint(E164), phone_verified_at=timezone.now())

    def test_the_email_on_file_is_told_when_a_number_is_confirmed(self):
        self.confirm_phone()
        mail = [m for m in sending.OUTBOX if m['to'] == 'teacher@gmail.com'][-1]
        self.assertIn('phone number', mail['subject'])
        self.assertIn('+234803***4567', mail['text'])
        self.assertNotIn('8031234567', mail['text'])

    def test_editing_the_phone_by_any_route_removes_the_confirmed_mark(self):
        user = self.confirm_phone()
        self.as_user(user).patch('/api/auth/me/', {'phone': '08057654321'}, format='json')
        user.refresh_from_db()
        self.assertIsNone(user.phone_verified_at)
        self.assertEqual(user.phone_hash, '')

    def test_saving_something_else_keeps_the_number_confirmed(self):
        user = self.confirm_phone()
        user.first_name = 'Ada Grace'
        user.save()
        user.refresh_from_db()
        self.assertIsNotNone(user.phone_verified_at)

    @override_settings(MESSAGING_BACKEND='resend', TERMII_API_KEY='')
    def test_when_text_messages_are_not_set_up_the_person_is_told(self):
        res = self.as_user(self.teacher).post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json')
        self.assertEqual(res.status_code, 503)
        self.assertIn('not switched on', res.json()['detail'])

    @override_settings(TERMII_DAILY_CAP=1, PLATFORM_ALERT_EMAIL='team@clarriva.com')
    def test_the_daily_cap_stops_texts_and_tells_the_team_once(self):
        first = self.as_user(self.teacher).post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json')
        self.assertEqual(first.status_code, 200)
        other = make('t2@gmail.com', 'teacher', self.school)
        second = self.as_user(other).post('/api/auth/phone/send-code/', {'phone': '08051234567'}, format='json')
        self.assertEqual(second.status_code, 503)
        self.assertIn('limit', second.json()['detail'])
        self.assertEqual(len([m for m in sending.OUTBOX if m['to'] == 'team@clarriva.com']), 1)
        third = make('t3@gmail.com', 'teacher', self.school)
        self.as_user(third).post('/api/auth/phone/send-code/', {'phone': '08061234567'}, format='json')
        self.assertEqual(len([m for m in sending.OUTBOX if m['to'] == 'team@clarriva.com']), 1)

    def test_asking_again_too_soon_is_a_plain_wait(self):
        client = self.as_user(self.teacher)
        client.post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json')
        res = client.post('/api/auth/phone/send-code/', {'phone': PHONE}, format='json')
        self.assertEqual(res.status_code, 429)
        self.assertIn('wait', res.json()['detail'])


class PhoneSignInTest(Base):

    def setUp(self):
        super().setUp()
        self.confirm_phone(self.teacher)
        sms.SMS_OUTBOX.clear()
        cache.clear()

    def ask(self, phone=PHONE):
        return self.api.post('/api/auth/phone-login/send-code/', {'phone': phone}, format='json')

    def sign_in(self, code, phone=PHONE):
        return APIClient().post('/api/auth/phone-login/verify/', {'phone': phone, 'code': code}, format='json')

    def test_a_staff_member_signs_in_with_a_code_sent_to_their_confirmed_phone(self):
        self.assertEqual(self.ask().status_code, 200)
        res = self.sign_in(self.code_from_sms())
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual((body['role'], body['school_id']), ('teacher', str(self.school.id)))
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer ' + body['access'])
        me = client.get('/api/auth/me/')
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()['email'], 'teacher@gmail.com')

    def test_the_code_works_once(self):
        self.ask()
        code = self.code_from_sms()
        self.assertEqual(self.sign_in(code).status_code, 200)
        self.assertEqual(self.sign_in(code).status_code, 400)

    def test_every_number_gets_the_same_answer_and_only_a_known_one_gets_a_text(self):
        known = self.ask()
        self.assertEqual(len(sms.SMS_OUTBOX), 1)
        sms.SMS_OUTBOX.clear()
        stranger = self.ask('08099999999')
        self.assertEqual((known.status_code, known.json()), (stranger.status_code, stranger.json()))
        self.assertEqual(sms.SMS_OUTBOX, [])

    def test_an_unconfirmed_number_gets_nothing(self):
        make('new@gmail.com', 'teacher', self.school, phone='08051234567')
        self.ask('08051234567')
        self.assertEqual(sms.SMS_OUTBOX, [])

    def test_students_parents_and_platform_admins_cannot_sign_in_by_phone(self):
        for role, email in (('student', 's2@queens-id.clarriva.com'), ('parent', 'p2@queens-id.clarriva.com'), ('super_admin', 'root@clarriva.com')):
            user = make(email, role, None if role == 'super_admin' else self.school)
            User.objects.filter(pk=user.pk).update(phone_hash=phone_fingerprint('+2348061234567'), phone_verified_at=timezone.now())
            self.ask('08061234567')
            self.assertEqual(sms.SMS_OUTBOX, [], role)
            User.objects.filter(pk=user.pk).update(phone_hash='', phone_verified_at=None)
            cache.clear()

    def test_a_switched_off_account_cannot_sign_in(self):
        User.objects.filter(pk=self.teacher.pk).update(is_active=False)
        self.ask()
        self.assertEqual(sms.SMS_OUTBOX, [])
        code, _ = codes.issue_code('login_phone', E164, self.teacher)
        self.assertEqual(self.sign_in(code).status_code, 400)

    def test_a_wrong_code_and_an_unknown_number_fail_with_the_same_words(self):
        self.ask()
        right = self.code_from_sms()
        wrong = self.sign_in('000000' if right != '000000' else '111111')
        unknown = self.sign_in('123456', phone='08099999999')
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(wrong.json(), unknown.json())

    def test_a_code_made_for_confirming_a_number_cannot_sign_in(self):
        code, _ = codes.issue_code('verify_phone', E164, self.teacher)
        self.assertEqual(self.sign_in(code).status_code, 400)

    def test_a_code_is_only_good_for_the_number_it_was_sent_to(self):
        other = make('o@gmail.com', 'teacher', self.school)
        self.confirm_phone(other, '08051234567')
        sms.SMS_OUTBOX.clear()
        cache.clear()
        self.ask('08051234567')
        code = self.code_from_sms()
        self.assertEqual(self.sign_in(code, phone=PHONE).status_code, 400)

    def test_asking_for_codes_is_limited_per_number(self):
        statuses = []
        for _ in range(8):
            statuses.append(self.ask().status_code)
            OneTimeCode.objects.update(created_at=timezone.now() - timedelta(seconds=120))
        self.assertIn(429, statuses)
        self.assertLess(len(sms.SMS_OUTBOX), 8)

    def test_guessing_codes_is_limited_from_one_place(self):
        self.ask()
        got = [self.sign_in('000000').status_code for _ in range(25)]
        self.assertIn(429, got)

    def test_signing_in_this_way_is_a_real_session(self):
        self.ask()
        body = self.sign_in(self.code_from_sms()).json()
        refresh = APIClient().post('/api/auth/refresh/', {'refresh': body['refresh']}, format='json')
        self.assertEqual(refresh.status_code, 200, refresh.content)


class PasswordResetTest(Base):

    def request(self, email='teacher@gmail.com'):
        return self.api.post('/api/auth/password-reset/request/', {'email': email}, format='json')

    def confirm(self, code, password='A-brand-new-pass-77', email='teacher@gmail.com'):
        return APIClient().post('/api/auth/password-reset/confirm/', {'email': email, 'code': code, 'password': password}, format='json')

    def login(self, password):
        return APIClient().post('/api/auth/login/', {'email': 'teacher@gmail.com', 'password': password}, format='json')

    def test_a_code_goes_to_a_staff_members_real_email(self):
        self.assertEqual(self.request().status_code, 200)
        mail = sending.OUTBOX[-1]
        self.assertEqual(mail['to'], 'teacher@gmail.com')
        self.assertIn('reset code', mail['subject'])
        self.assertRegex(mail['text'], r'\b\d{6}\b')
        self.assertNotIn('Password:', mail['text'])

    def test_every_address_gets_the_same_answer_and_unknown_or_made_up_ones_get_no_mail(self):
        known = self.request()
        sending.OUTBOX.clear()
        cache.clear()
        for address in ('nobody@gmail.com', 'stu@queens-id.clarriva.com', 'not-an-email', ''):
            res = self.request(address)
            self.assertEqual((res.status_code, res.json()), (known.status_code, known.json()), address)
        self.assertEqual(sending.OUTBOX, [])

    def test_students_and_parents_cannot_reset_this_way(self):
        make('realparent@gmail.com', 'parent', self.school)
        self.request('realparent@gmail.com')
        self.assertEqual(sending.OUTBOX, [])

    def test_the_right_code_sets_a_new_password_ends_old_sign_ins_and_tells_the_owner(self):
        old = self.login(PASSWORD).json()
        self.request()
        res = self.confirm(self.code_from_email())
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.login(PASSWORD).status_code, 401)
        self.assertEqual(self.login('A-brand-new-pass-77').status_code, 200)
        self.assertEqual(APIClient().post('/api/auth/refresh/', {'refresh': old['refresh']}, format='json').status_code, 401)
        self.assertTrue(BlacklistedToken.objects.filter(token__user=self.teacher).exists())
        self.assertIn('was changed', sending.OUTBOX[-1]['subject'])

    def test_a_wrong_code_changes_nothing(self):
        self.request()
        code = self.code_from_email()
        res = self.confirm('000000' if code != '000000' else '111111')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.login(PASSWORD).status_code, 200)

    def test_a_weak_password_is_refused_and_the_code_still_works(self):
        self.request()
        code = self.code_from_email()
        weak = self.confirm(code, password='12345678')
        self.assertEqual(weak.status_code, 400)
        self.assertEqual(weak.json()['field'], 'password')
        self.assertEqual(self.confirm(code).status_code, 200)

    def test_a_code_cannot_be_used_twice(self):
        self.request()
        code = self.code_from_email()
        self.assertEqual(self.confirm(code).status_code, 200)
        self.assertEqual(self.confirm(code, password='Another-pass-88').status_code, 400)

    def test_the_address_may_be_typed_in_capitals(self):
        self.request('Teacher@Gmail.com')
        self.assertEqual(self.confirm(self.code_from_email(), email='TEACHER@gmail.com').status_code, 200)

    def test_asking_again_at_once_sends_no_second_code(self):
        self.request()
        self.request()
        self.assertEqual(len(sending.OUTBOX), 1)


class ConfirmEmailTest(Base):

    def test_the_owner_confirms_an_email_with_a_code(self):
        client = self.as_user(self.admin)
        client.post('/api/auth/email/send-code/', {}, format='json')
        self.assertIn('code', sending.OUTBOX[-1]['subject'])
        res = client.post('/api/auth/email/verify/', {'code': self.code_from_email()}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.admin.refresh_from_db()
        self.assertIsNotNone(self.admin.email_verified_at)

    def test_a_wrong_code_does_not_confirm(self):
        client = self.as_user(self.admin)
        client.post('/api/auth/email/send-code/', {}, format='json')
        self.assertEqual(client.post('/api/auth/email/verify/', {'code': '000000'}, format='json').status_code, 400)

    def test_a_made_up_address_gets_no_code(self):
        self.as_user(self.student).post('/api/auth/email/send-code/', {}, format='json')
        self.assertEqual(sending.OUTBOX, [])

    def test_changing_the_email_removes_the_mark_and_tells_the_old_and_new_address(self):
        User.objects.filter(pk=self.admin.pk).update(email_verified_at=timezone.now())
        self.admin.refresh_from_db()
        self.admin.email = 'newadmin@gmail.com'
        self.admin.save()
        self.admin.refresh_from_db()
        self.assertIsNone(self.admin.email_verified_at)
        self.assertEqual(sorted(m['to'] for m in sending.OUTBOX), ['admin@gmail.com', 'newadmin@gmail.com'])
        self.assertTrue(all('email address' in m['subject'] for m in sending.OUTBOX))
        self.assertNotIn('newadmin@gmail.com', sending.OUTBOX[0]['text'])           # shown masked

    def test_a_made_up_email_is_never_written_to_when_it_changes(self):
        self.student.email = 'other@queens-id.clarriva.com'
        self.student.save()
        self.assertEqual(sending.OUTBOX, [])


class SetPasswordLinkTest(Base):

    def link_token(self, purpose='invite'):
        return create_set_password_token(self.teacher, purpose)

    def test_the_link_lets_a_person_choose_their_own_password_once(self):
        token = self.link_token()
        check = self.api.post('/api/auth/set-password/check/', {'token': token}, format='json')
        self.assertEqual((check.status_code, check.json()['valid'], check.json()['first_name']), (200, True, 'Ada'))
        res = self.api.post('/api/auth/set-password/', {'token': token, 'password': 'My-own-password-55'}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        login = APIClient().post('/api/auth/login/', {'email': 'teacher@gmail.com', 'password': 'My-own-password-55'}, format='json')
        self.assertEqual(login.status_code, 200)
        again = self.api.post('/api/auth/set-password/', {'token': token, 'password': 'Another-pass-66'}, format='json')
        self.assertEqual(again.status_code, 400)

    def test_a_weak_password_is_refused_and_the_link_still_works(self):
        token = self.link_token()
        weak = self.api.post('/api/auth/set-password/', {'token': token, 'password': 'abc'}, format='json')
        self.assertEqual(weak.status_code, 400)
        good = self.api.post('/api/auth/set-password/', {'token': token, 'password': 'Good-password-12'}, format='json')
        self.assertEqual(good.status_code, 200)

    def test_an_expired_link_and_a_made_up_one_do_not_work(self):
        token = self.link_token()
        SetPasswordToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.api.post('/api/auth/set-password/', {'token': token, 'password': 'Good-password-12'}, format='json').status_code, 400)
        self.assertEqual(self.api.post('/api/auth/set-password/check/', {'token': 'nonsense'}, format='json').status_code, 400)

    def test_a_newer_link_cancels_the_older_one(self):
        first = self.link_token()
        second = self.link_token()
        self.assertEqual(self.api.post('/api/auth/set-password/check/', {'token': first}, format='json').status_code, 400)
        self.assertEqual(self.api.post('/api/auth/set-password/check/', {'token': second}, format='json').status_code, 200)

    def test_only_a_fingerprint_of_the_link_is_kept(self):
        token = self.link_token()
        self.assertNotIn(token, SetPasswordToken.objects.get().token_hash)

    def test_choosing_a_password_clears_the_must_change_flag_and_ends_old_sign_ins(self):
        User.objects.filter(pk=self.teacher.pk).update(must_change_password=True)
        old = APIClient().post('/api/auth/login/', {'email': 'teacher@gmail.com', 'password': PASSWORD}, format='json').json()
        token = self.link_token()
        self.api.post('/api/auth/set-password/', {'token': token, 'password': 'Good-password-12'}, format='json')
        self.teacher.refresh_from_db()
        self.assertFalse(self.teacher.must_change_password)
        self.assertEqual(APIClient().post('/api/auth/refresh/', {'refresh': old['refresh']}, format='json').status_code, 401)

    def test_a_reset_link_also_tells_the_owner_but_an_invitation_does_not(self):
        self.api.post('/api/auth/set-password/', {'token': self.link_token('invite'), 'password': 'Good-password-12'}, format='json')
        self.assertEqual(sending.OUTBOX, [])
        self.api.post('/api/auth/set-password/', {'token': self.link_token('reset'), 'password': 'Another-good-pass-13'}, format='json')
        self.assertIn('was changed', sending.OUTBOX[-1]['subject'])
