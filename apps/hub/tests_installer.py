"""The hub installer download (written test-first): only a signed-in school admin gets a short-lived signed link.
The file stays private in the bucket; the link, version, size and SHA-256 come from the server."""
from unittest import mock

from django.test import override_settings

from .tests import HubTestBase

URL = '/api/hub/installer/'
SHA = 'ab' * 32
KEY = 'hub-installer/Clarriva-Hub-Setup-0.4-test.exe'
SETTINGS = dict(HUB_INSTALLER_KEY=KEY, HUB_INSTALLER_VERSION='0.4', HUB_INSTALLER_SHA256=SHA,
                HUB_INSTALLER_BUCKET='some-bucket')


class FakeR2:
    def __init__(self, size=81237351, missing=False):
        self.size, self.missing, self.signed = size, missing, []

    def head_object(self, Bucket, Key):
        if self.missing:
            from botocore.exceptions import ClientError
            raise ClientError({'Error': {'Code': '404', 'Message': 'no'}}, 'HeadObject')
        return {'ContentLength': self.size}

    def generate_presigned_url(self, op, Params, ExpiresIn):
        self.signed.append((op, Params, ExpiresIn))
        return f'https://r2.example/{Params["Key"]}?sig=abc'


@override_settings(**SETTINGS)
class InstallerDownloadTest(HubTestBase):

    def get(self, user=None, fake=None):
        fake = fake or FakeR2()
        with mock.patch('apps.hub.installer.r2_client', return_value=fake):
            client = self.as_user(user) if user else self.client
            return client.get(URL), fake

    def test_a_school_admin_gets_the_facts_and_a_short_link(self):
        res, fake = self.get(self.admin)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.data['version'], '0.4')
        self.assertEqual(res.data['size'], 81237351)
        self.assertEqual(res.data['sha256'], SHA)
        self.assertEqual(res.data['filename'], 'Clarriva Hub Setup.exe')
        self.assertTrue(res.data['url'].startswith('https://r2.example/'))
        op, params, seconds = fake.signed[0]
        self.assertEqual((op, params['Bucket'], params['Key']), ('get_object', 'some-bucket', KEY))
        self.assertLessEqual(seconds, 600)                       # a few minutes, not hours

    def test_the_link_downloads_with_the_plain_file_name(self):
        _, fake = self.get(self.admin)
        disposition = fake.signed[0][1]['ResponseContentDisposition']
        self.assertIn('Clarriva Hub Setup.exe', disposition)
        self.assertIn('attachment', disposition)

    def test_every_admin_role_may_download(self):
        for role in ('principal', 'admin_officer'):
            user = self._user(f'u-{role}', role, self.school)
            self.assertEqual(self.get(user)[0].status_code, 200, role)

    def test_nobody_else_gets_a_link(self):
        for role in ('teacher', 'student', 'parent', 'bursar'):
            user = self._user(f'u-{role}', role, self.school)
            res, fake = self.get(user)
            self.assertEqual(res.status_code, 403, role)
            self.assertEqual(fake.signed, [], role)

    def test_a_logged_out_visitor_gets_nothing(self):
        res, fake = self.get(None)
        self.assertIn(res.status_code, (401, 403))
        self.assertEqual(fake.signed, [])

    def test_a_hub_signature_is_not_enough(self):
        from rest_framework.test import APIClient
        res = APIClient().get(URL, HTTP_X_HUB_ID='x')
        self.assertIn(res.status_code, (401, 403))

    def test_the_answer_has_no_keys_or_bucket_secrets(self):
        res, _ = self.get(self.admin)
        text = str(res.data)
        self.assertNotIn('some-bucket', text)
        self.assertNotIn('secret', text.lower())

    def test_it_is_only_a_read(self):
        res = self.as_user(self.admin).post(URL, {}, format='json')
        self.assertEqual(res.status_code, 405)

    def test_a_file_that_is_not_in_the_bucket_says_so_without_a_link(self):
        res, fake = self.get(self.admin, FakeR2(missing=True))
        self.assertEqual(res.status_code, 404)
        self.assertEqual(fake.signed, [])
        self.assertNotIn('url', res.data)

    def test_the_download_is_asked_for_by_the_admin_only_once_per_look(self):
        # Each page view makes one fresh link; nothing is cached or stored on the server.
        _, fake = self.get(self.admin)
        self.assertEqual(len(fake.signed), 1)


class InstallerNotSetUpTest(HubTestBase):

    @override_settings(HUB_INSTALLER_KEY='')
    def test_no_installer_set_up_is_a_plain_404(self):
        with mock.patch('apps.hub.installer.r2_client') as client:
            res = self.as_user(self.admin).get(URL)
        self.assertEqual(res.status_code, 404)
        client.assert_not_called()

    @override_settings(HUB_INSTALLER_KEY=KEY, HUB_INSTALLER_BUCKET='')
    def test_a_missing_bucket_is_a_plain_404(self):
        with mock.patch('apps.hub.installer.r2_client') as client:
            res = self.as_user(self.admin).get(URL)
        self.assertEqual(res.status_code, 404)
        client.assert_not_called()

    @override_settings(HUB_MODE=True, **SETTINGS)
    def test_a_hub_laptop_does_not_serve_it(self):
        with mock.patch('apps.hub.installer.r2_client') as client:
            res = self.as_user(self.admin).get(URL)
        self.assertEqual(res.status_code, 404)
        client.assert_not_called()


HUB_PAIR = dict(HUB_INSTALLER_KEY=KEY, HUB_INSTALLER_VERSION='0.4', HUB_INSTALLER_SHA256=SHA,
                HUB_INSTALLER_BUCKET='https://acct123.r2.cloudflarestorage.com/hub-bucket',
                HUB_INSTALLER_KEY_ID='hub-key-id', HUB_R2_SECRET_ACCESS_KEY='hub-secret',
                R2_ACCESS_KEY_ID='old-key-id', R2_SECRET_ACCESS_KEY='old-secret', R2_ACCOUNT_ID='old-account')


@override_settings(**HUB_PAIR)
class InstallerBucketTest(HubTestBase):

    def test_the_bucket_may_be_given_as_its_address(self):
        fake = FakeR2()
        with mock.patch('apps.hub.installer.r2_client', return_value=fake):
            res = self.as_user(self.admin).get(URL)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(fake.signed[0][1]['Bucket'], 'hub-bucket')

    def test_it_uses_its_own_key_pair_and_that_buckets_account(self):
        from apps.hub.installer import r2_client
        with mock.patch('boto3.client') as boto:
            r2_client()
        kwargs = boto.call_args.kwargs
        self.assertEqual(kwargs['endpoint_url'], 'https://acct123.r2.cloudflarestorage.com')
        self.assertEqual(kwargs['aws_access_key_id'], 'hub-key-id')
        self.assertEqual(kwargs['aws_secret_access_key'], 'hub-secret')

    @override_settings(HUB_INSTALLER_KEY_ID='', HUB_R2_SECRET_ACCESS_KEY='')
    def test_without_its_own_pair_it_falls_back_to_the_shared_client(self):
        from apps.hub.installer import r2_client
        with mock.patch('apps.liveclass.livekit._r2', return_value='shared') as shared:
            self.assertEqual(r2_client(), 'shared')
        shared.assert_called_once()
