"""The installer says WHY it is not available (written test-first). The admin sees a plain, safe reason; the server log
holds enough to tell the causes apart; stray spaces and new lines in the settings are ignored."""
from unittest import mock

from botocore.exceptions import ClientError
from django.test import override_settings

from .tests import HubTestBase
from .tests_installer import FakeR2, KEY, SHA

URL = '/api/hub/installer/'
GOOD = dict(HUB_INSTALLER_KEY=KEY, HUB_INSTALLER_VERSION='0.4', HUB_INSTALLER_SHA256=SHA,
            HUB_INSTALLER_BUCKET='https://acct123.r2.cloudflarestorage.com/hub-bucket',
            HUB_INSTALLER_KEY_ID='hub-key-id', HUB_R2_SECRET_ACCESS_KEY='hub-secret-value')
LOGGER = 'apps.hub.installer'


def refused(code):
    class Refuse(FakeR2):
        def head_object(self, Bucket, Key):
            raise ClientError({'Error': {'Code': code, 'Message': 'no'}}, 'HeadObject')
    return Refuse()


class Base(HubTestBase):
    def ask(self, fake=None):
        with mock.patch('apps.hub.installer.r2_client', return_value=fake or FakeR2()):
            return self.as_user(self.admin).get(URL)

    def assertSafe(self, res):
        text = res.content.decode()
        for secret in ('hub-secret-value', 'hub-key-id', 'acct123'):
            self.assertNotIn(secret, text)


@override_settings(**GOOD)
class ReasonsTest(Base):

    @override_settings(HUB_INSTALLER_KEY='')
    def test_a_missing_file_path_is_named(self):
        res = self.ask()
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data['reason'], 'no_path')
        self.assertIn('file path', res.data['detail'])

    @override_settings(HUB_INSTALLER_BUCKET='')
    def test_a_missing_bucket_is_named(self):
        res = self.ask()
        self.assertEqual((res.status_code, res.data['reason']), (404, 'no_bucket'))

    @override_settings(HUB_INSTALLER_BUCKET='https://files.example.com/hub-bucket')
    def test_a_custom_domain_is_named_and_never_called(self):
        with mock.patch('apps.hub.installer.r2_client') as client:
            res = self.as_user(self.admin).get(URL)
        self.assertEqual((res.status_code, res.data['reason']), (404, 'bucket_not_r2_address'))
        self.assertIn('r2.cloudflarestorage.com', res.data['detail'])
        client.assert_not_called()
        self.assertNotIn('files.example.com', res.content.decode())

    @override_settings(HUB_INSTALLER_BUCKET='hub-bucket')
    def test_a_plain_bucket_name_is_logged_but_still_tried(self):
        with self.assertLogs(LOGGER, 'WARNING') as logs:
            res = self.ask()
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn('bucket_plain_name', '\n'.join(logs.output))

    def test_a_storage_refusal_is_named_with_its_code_and_logged(self):
        for code, reason, hint in (('403', 'r2_access_denied', 'refused'), ('404', 'r2_file_not_found', 'not found'),
                                   ('400', 'r2_bad_request', 'rejected')):
            with self.subTest(code=code), self.assertLogs(LOGGER, 'WARNING') as logs:
                res = self.ask(refused(code))
            self.assertEqual((res.status_code, res.data['reason']), (404, reason))
            self.assertIn(hint, res.data['detail'])
            self.assertSafe(res)
            log = '\n'.join(logs.output)
            self.assertIn(reason, log)
            self.assertIn('hub-bucket', log)
            self.assertIn(KEY, log)
            self.assertNotIn('hub-secret-value', log)
            self.assertNotIn('hub-key-id', log)

    def test_a_network_failure_is_named(self):
        from botocore.exceptions import EndpointConnectionError
        class Down(FakeR2):
            def head_object(self, Bucket, Key):
                raise EndpointConnectionError(endpoint_url='https://acct123.r2.cloudflarestorage.com')
        with self.assertLogs(LOGGER, 'WARNING'):
            res = self.ask(Down())
        self.assertEqual((res.status_code, res.data['reason']), (404, 'r2_unreachable'))
        self.assertSafe(res)

    @override_settings(HUB_MODE=True)
    def test_a_hub_laptop_just_says_not_available(self):
        res = self.ask()
        self.assertEqual((res.status_code, res.data['reason']), (404, 'hub_laptop'))

    def test_the_working_answer_is_unchanged(self):
        res = self.ask()
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('reason', res.data)


class TrimTest(Base):
    """A value pasted into a host's settings often carries a space or new line at its end, or a slash at its start."""

    def test_spaces_new_lines_and_a_leading_slash_are_ignored(self):
        fake = FakeR2()
        with override_settings(**{**GOOD, 'HUB_INSTALLER_KEY': '/' + KEY + ' \n',
                                  'HUB_INSTALLER_BUCKET': ' https://acct123.r2.cloudflarestorage.com/hub-bucket/\n',
                                  'HUB_INSTALLER_VERSION': '0.4\n', 'HUB_INSTALLER_SHA256': SHA + '\n'}):
            res = self.ask(fake)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(fake.signed[0][1]['Key'], KEY)
        self.assertEqual(fake.signed[0][1]['Bucket'], 'hub-bucket')
        self.assertEqual((res.data['version'], res.data['sha256']), ('0.4', SHA))

    def test_the_key_pair_is_trimmed_when_the_client_is_made(self):
        from apps.hub.installer import r2_client
        with override_settings(**{**GOOD, 'HUB_INSTALLER_KEY_ID': 'hub-key-id \n',
                                  'HUB_R2_SECRET_ACCESS_KEY': ' hub-secret-value\n'}), mock.patch('boto3.client') as boto:
            r2_client()
        self.assertEqual(boto.call_args.kwargs['aws_access_key_id'], 'hub-key-id')
        self.assertEqual(boto.call_args.kwargs['aws_secret_access_key'], 'hub-secret-value')
