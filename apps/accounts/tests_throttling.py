"""Sign-in, sign-up and public-page limits.

Two opposite failures must both be caught here:

* guessing: repeated wrong passwords must be stopped;
* a school computer lab: many real students behind one internet address must get in.

The old ``AuthRateThrottle`` allowed everything, because ``ScopedRateThrottle`` reads
``view.throttle_scope`` and ignores the class's own ``scope``.
"""
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle

from apps.accounts.models import User
from apps.schools.models import School
from apps.students.models import StudentProfile

PW = 'Probe-Passw0rd!x'
LAB_IP = '102.0.0.50'
OTHER_IP = '102.0.0.9'

FAST_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
LOCMEM_ONLY = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                           'LOCATION': 'throttle-tests'}}


def make_school(tag):
    return School.objects.create(name=f'Throttle {tag}', subdomain=f'throttle-{tag}', status='active')


def make_student(school, tag, admission_no):
    user = User.objects.create_user(username=tag, email=f'{tag}@probe.test', password=PW,
                                    role='student', school=school)
    StudentProfile.objects.create(user=user, school=school, admission_no=admission_no)
    return user


@override_settings(PASSWORD_HASHERS=FAST_HASHERS, CACHES=LOCMEM_ONLY)
class SignInLimitTests(TestCase):

    def setUp(self):
        cache.clear()
        self.school = make_school('main')
        self.student = make_student(self.school, 'pupil', 'PA-1')

    # --- helpers -----------------------------------------------------------
    def post(self, path, body, ip=LAB_IP, xff=None):
        client = APIClient()
        extra = {'HTTP_X_FORWARDED_FOR': xff} if xff is not None else {}
        return client.post(path, body, format='json', REMOTE_ADDR=ip, **extra)

    def codes(self, path, body_for, n, ip=LAB_IP):
        return [self.post(path, body_for(i), ip=ip).status_code for i in range(n)]

    # --- guessing must stop ------------------------------------------------
    def test_staff_wrong_password_is_limited(self):
        codes = self.codes('/api/auth/login/',
                           lambda i: {'email': 'admin@probe.test', 'password': f'wrong-{i}'}, n=10)
        self.assertIn(429, codes, f'no 429 after 10 wrong staff passwords: {codes}')

    def test_student_wrong_password_is_limited(self):
        codes = self.codes('/api/auth/student-login/',
                           lambda i: {'student_id': 'PA-1', 'password': f'wrong-{i}'}, n=10)
        self.assertIn(429, codes, f'no 429 after 10 wrong student passwords: {codes}')

    def test_signup_spam_is_limited(self):
        codes = self.codes('/api/auth/onboard/', lambda i: {}, n=10)
        self.assertIn(429, codes, f'no 429 after 10 sign-up attempts: {codes}')

    def test_the_reply_does_not_reveal_whether_the_account_exists(self):
        for email in ('pupil@probe.test', 'nobody@probe.test'):
            body = self.codes('/api/auth/login/',
                              lambda i, e=email: {'email': e, 'password': f'wrong-{i}'}, n=6)[-1]
            self.assertEqual(body, 429)

    # --- one attacker must not lock a real person out ----------------------
    def real_user_elsewhere(self):
        return self.post('/api/auth/login/', {'email': 'pupil@probe.test', 'password': PW}, ip=OTHER_IP)

    def test_a_burst_from_one_address_does_not_lock_the_account(self):
        # Blocked tries must not use up the account-wide allowance.
        self.codes('/api/auth/login/',
                   lambda i: {'email': 'pupil@probe.test', 'password': f'wrong-{i}'}, n=40)
        self.assertEqual(self.real_user_elsewhere().status_code, 200,
                         '40 quick wrong tries from one address locked the real user out')

    def test_a_patient_attacker_at_one_address_cannot_lock_the_account(self):
        # One try every 15 seconds for an hour stays under the per-minute limit.
        clock = [1_000_000.0]
        with patch.object(SimpleRateThrottle, 'timer', staticmethod(lambda: clock[0])):
            for i in range(230):
                self.post('/api/auth/login/', {'email': 'pupil@probe.test', 'password': f'wrong-{i}'})
                clock[0] += 15
            self.assertEqual(self.real_user_elsewhere().status_code, 200,
                             'one patient address locked the real user out')

    def test_guesses_spread_over_many_addresses_are_still_stopped(self):
        codes = [self.post('/api/auth/login/', {'email': 'pupil@probe.test', 'password': f'wrong-{i}'},
                           ip=f'102.1.{i}.1').status_code for i in range(40)]
        self.assertIn(429, codes, f'spread-out guessing was never stopped: {codes}')

    # --- a school lab must still get in ------------------------------------
    def test_40_students_behind_one_address_can_sign_in(self):
        for i in range(40):
            make_student(self.school, f'lab{i}', f'LAB-{i}')
        codes = self.codes('/api/auth/student-login/',
                           lambda i: {'student_id': f'LAB-{i}', 'password': PW}, n=40)
        self.assertEqual(codes.count(200), 40, f'blocked a real lab: {codes}')

    def test_another_address_is_not_punished(self):
        self.codes('/api/auth/login/',
                   lambda i: {'email': 'pupil@probe.test', 'password': f'wrong-{i}'}, n=10)
        res = self.post('/api/auth/login/', {'email': 'pupil@probe.test', 'password': PW}, ip=OTHER_IP)
        self.assertEqual(res.status_code, 200, 'a correct user elsewhere was blocked')

    def test_public_pages_allow_a_lab(self):
        codes = [APIClient().get('/api/schools/by-domain/?host=throttle-main.example.com',
                                 REMOTE_ADDR=LAB_IP).status_code for _ in range(40)]
        self.assertNotIn(429, codes, f'a lab opening the sign-in page was blocked: {codes}')

    # --- a forged address must not reset the limit -------------------------
    def test_forged_forwarded_for_does_not_reset_with_no_proxy(self):
        codes = [self.post('/api/auth/login/',
                           {'email': 'admin@probe.test', 'password': 'wrong'},
                           ip=LAB_IP, xff=f'1.2.3.{i}').status_code for i in range(10)]
        self.assertIn(429, codes, 'a forged X-Forwarded-For reset the limit')

    @override_settings(REST_FRAMEWORK={**settings.REST_FRAMEWORK, 'NUM_PROXIES': 1})
    def test_forged_forwarded_for_does_not_reset_behind_one_proxy(self):
        # The proxy appends the real address, so the last entry stays the same.
        codes = [self.post('/api/auth/login/',
                           {'email': 'admin@probe.test', 'password': 'wrong'},
                           ip='10.0.0.1', xff=f'1.2.3.{i}, {LAB_IP}').status_code for i in range(10)]
        self.assertIn(429, codes, 'a forged prefix reset the limit behind a proxy')

    # --- no personal data in the cache ------------------------------------
    def test_cache_keys_hold_no_email_or_admission_number(self):
        self.post('/api/auth/login/', {'email': 'secret.name@probe.test', 'password': 'wrong'})
        self.post('/api/auth/student-login/', {'student_id': 'PA-1', 'password': 'wrong'})
        keys = ' '.join(getattr(cache, '_cache', {}).keys())
        for secret in ('secret.name', 'probe.test', 'PA-1'):
            self.assertNotIn(secret, keys, f'{secret} is visible in a throttle cache key')
