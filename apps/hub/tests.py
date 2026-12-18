"""Hub Lite pairing: one-time codes, who may make them, and signed hub requests."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.schools.models import School

from .client import CloudError, pair
from .models import Hub
from .signing import H_ID, H_NONCE, H_SIG, H_TIME, clean_code, new_key_pair, sign_headers

User = get_user_model()
WHOAMI = '/api/hub/whoami/'


def meta(headers):
    """Request headers as the test client takes them."""
    return {'HTTP_' + k.upper().replace('-', '_'): v for k, v in headers.items()}


class HubTestBase(TestCase):
    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Queens', subdomain='queens-hub')
        self.other = School.objects.create(name='Kings', subdomain='kings-hub')
        self.admin = self._user('admin', 'school_admin', self.school)
        self.teacher = self._user('teacher', 'teacher', self.school)
        self.other_admin = self._user('otheradmin', 'school_admin', self.other)

    def _user(self, username, role, school):
        return User.objects.create_user(username=username, email=f'{username}@test.com', password='pass1234',
                                        school=school, role=role)

    def as_user(self, user):
        c = APIClient()
        c.force_authenticate(user=user)
        return c

    def make_hub(self, name='Lab laptop'):
        res = self.as_user(self.admin).post('/api/hub/hubs/', {'name': name}, format='json')
        self.assertEqual(res.status_code, 201, res.content)
        return res.data

    def pair(self, code, public=None):
        private, public_made = new_key_pair()
        res = APIClient().post('/api/hub/pair/', {'code': code, 'public_key': public or public_made}, format='json')
        return res, private


class CreateHubTest(HubTestBase):

    def test_admin_gets_a_code_once_and_only_its_hash_is_kept(self):
        data = self.make_hub()
        self.assertEqual(data['status'], 'waiting')
        self.assertRegex(data['pairing_code'], r'^[A-Z2-9]{5}-[A-Z2-9]{5}$')
        hub = Hub.objects.get(pk=data['id'])
        self.assertEqual(hub.school, self.school)
        self.assertEqual(hub.created_by, self.admin)
        self.assertNotIn(clean_code(data['pairing_code']), hub.pairing_code_hash)
        listed = self.as_user(self.admin).get('/api/hub/hubs/').data['results']
        self.assertNotIn('pairing_code', listed[0])
        self.assertNotIn('public_key', listed[0])

    def test_teachers_cannot_see_or_make_hubs(self):
        self.make_hub()
        self.assertEqual(self.as_user(self.teacher).get('/api/hub/hubs/').status_code, 403)
        self.assertEqual(self.as_user(self.teacher).post('/api/hub/hubs/', {'name': 'x'}).status_code, 403)

    def test_another_school_cannot_see_or_touch_the_hub(self):
        hub = self.make_hub()
        other = self.as_user(self.other_admin)
        self.assertEqual(other.get('/api/hub/hubs/').data['results'], [])
        self.assertEqual(other.post(f'/api/hub/hubs/{hub["id"]}/revoke/').status_code, 404)
        self.assertEqual(other.post(f'/api/hub/hubs/{hub["id"]}/new_code/').status_code, 404)

    def test_students_cannot_pair_hubs(self):
        student = self._user('stu', 'student', self.school)
        self.assertEqual(self.as_user(student).post('/api/hub/hubs/', {'name': 'x'}).status_code, 403)


class PairTest(HubTestBase):

    def test_code_pairs_once_typed_any_way(self):
        code = self.make_hub()['pairing_code']
        res, _ = self.pair(' ' + code.lower().replace('-', ' ') + ' ')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['school']['id'], str(self.school.pk))
        hub = Hub.objects.get(pk=res.data['hub_id'])
        self.assertEqual(hub.status, 'paired')
        self.assertEqual(hub.pairing_code_hash, '')
        again, _ = self.pair(code)
        self.assertEqual(again.status_code, 400)

    def test_wrong_expired_and_revoked_codes_get_the_same_answer(self):
        wrong, _ = self.pair('AAAAA-BBBBB')
        hub = self.make_hub()
        Hub.objects.filter(pk=hub['id']).update(pairing_expires_at=timezone.now() - timedelta(minutes=1))
        expired, _ = self.pair(hub['pairing_code'])
        revoked_hub = self.make_hub('Second')
        self.as_user(self.admin).post(f'/api/hub/hubs/{revoked_hub["id"]}/revoke/')
        revoked, _ = self.pair(revoked_hub['pairing_code'])
        for res in (wrong, expired, revoked):
            self.assertEqual(res.status_code, 400)
            self.assertEqual(res.data['detail'], wrong.data['detail'])

    def test_a_new_code_replaces_the_old_one(self):
        hub = self.make_hub()
        fresh = self.as_user(self.admin).post(f'/api/hub/hubs/{hub["id"]}/new_code/').data['pairing_code']
        old, _ = self.pair(hub['pairing_code'])
        self.assertEqual(old.status_code, 400)
        new, _ = self.pair(fresh)
        self.assertEqual(new.status_code, 200)
        self.assertEqual(self.as_user(self.admin).post(f'/api/hub/hubs/{hub["id"]}/new_code/').status_code, 400)

    def test_a_broken_key_is_refused_and_the_code_still_works(self):
        code = self.make_hub()['pairing_code']
        res, _ = self.pair(code, public='bm90IGEga2V5')
        self.assertEqual(res.status_code, 400)
        res, _ = self.pair(code)
        self.assertEqual(res.status_code, 200)

    def test_a_suspended_school_cannot_pair(self):
        code = self.make_hub()['pairing_code']
        School.objects.filter(pk=self.school.pk).update(status='suspended')
        res, _ = self.pair(code)
        self.assertEqual(res.status_code, 400)

    def test_guessing_is_throttled(self):
        codes = [self.pair('AAAAA-BBBBB')[0].status_code for _ in range(11)]
        self.assertEqual(codes[-1], 429)

    def test_the_client_only_pairs_in_hub_mode(self):
        with self.assertRaises(CloudError):
            pair('http://127.0.0.1:1', 'AAAAA-BBBBB')


class SignedRequestTest(HubTestBase):

    def setUp(self):
        super().setUp()
        res, self.private = self.pair(self.make_hub()['pairing_code'])
        self.hub_id = res.data['hub_id']

    def signed(self, private=None, path=WHOAMI, **kw):
        return meta(sign_headers(self.hub_id, private or self.private, 'GET', path, b'', **kw))

    def test_a_signed_request_is_accepted_and_the_hub_is_seen(self):
        res = APIClient().get(WHOAMI, **self.signed())
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['school_id'], str(self.school.pk))
        self.assertIsNotNone(Hub.objects.get(pk=self.hub_id).last_seen_at)

    def test_no_signature_or_a_user_token_is_refused(self):
        self.assertIn(APIClient().get(WHOAMI).status_code, (401, 403))
        self.assertEqual(self.as_user(self.admin).get(WHOAMI).status_code, 403)

    def test_another_key_is_refused(self):
        other_private, _ = new_key_pair()
        self.assertEqual(APIClient().get(WHOAMI, **self.signed(private=other_private)).status_code, 401)

    def test_a_signature_for_another_path_is_refused(self):
        headers = self.signed(path='/api/hub/other/')
        self.assertEqual(APIClient().get(WHOAMI, **headers).status_code, 401)

    def test_a_replayed_request_is_refused(self):
        headers = self.signed()
        self.assertEqual(APIClient().get(WHOAMI, **headers).status_code, 200)
        self.assertEqual(APIClient().get(WHOAMI, **headers).status_code, 401)

    def test_an_old_or_future_timestamp_is_refused(self):
        now = timezone.now().timestamp()
        for when in (now - 600, now + 600):
            res = APIClient().get(WHOAMI, **self.signed(now=when))
            self.assertEqual(res.status_code, 401)
            self.assertIn('clock', res.data['detail'])

    def test_a_revoked_hub_is_refused(self):
        self.as_user(self.admin).post(f'/api/hub/hubs/{self.hub_id}/revoke/')
        self.assertEqual(APIClient().get(WHOAMI, **self.signed()).status_code, 401)

    def test_a_tampered_header_is_refused(self):
        headers = self.signed()
        headers['HTTP_' + H_NONCE.upper().replace('-', '_')] = 'f' * 32
        self.assertEqual(APIClient().get(WHOAMI, **headers).status_code, 401)
        for name in (H_ID, H_TIME, H_SIG):
            self.assertTrue('HTTP_' + name.upper().replace('-', '_') in headers)

    def test_a_signed_hub_is_not_a_person(self):
        """A hub's signature opens hub endpoints only, never a school endpoint."""
        res = APIClient().get('/api/hub/hubs/', **self.signed(path='/api/hub/hubs/'))
        self.assertIn(res.status_code, (401, 403))


@override_settings(HUB_MODE=True)
class ClientTest(HubTestBase):

    def test_pair_refuses_a_second_time(self):
        from .models import HubIdentity
        HubIdentity.objects.create(hub_id=self.school.pk, cloud_url='http://x', private_key='k',
                                   school_id=self.school.pk, school_name='Queens')
        with self.assertRaisesMessage(CloudError, 'already paired'):
            pair('http://127.0.0.1:1', 'AAAAA-BBBBB')

    def test_unreachable_cloud_gives_a_plain_message(self):
        with self.assertRaisesMessage(CloudError, 'Could not reach Clarriva'):
            pair('http://127.0.0.1:1', 'AAAAA-BBBBB')
