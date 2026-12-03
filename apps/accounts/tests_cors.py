"""The website's own address is allowed to call the API, so sign-in works on the platform domain itself."""
from django.conf import settings
from django.test import TestCase


class PlatformOriginTest(TestCase):

    def preflight(self, origin):
        return self.client.options('/api/auth/login/', HTTP_ORIGIN=origin, HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
                                   HTTP_ACCESS_CONTROL_REQUEST_HEADERS='content-type')

    def test_the_bare_platform_domain_and_www_are_allowed(self):
        domain = settings.PLATFORM_DOMAIN
        for origin in (f'https://{domain}', f'https://www.{domain}'):
            res = self.preflight(origin)
            self.assertEqual(res.headers.get('Access-Control-Allow-Origin'), origin, origin)

    def test_a_school_address_is_still_allowed(self):
        origin = f'https://queens.{settings.PLATFORM_DOMAIN}'
        self.assertEqual(self.preflight(origin).headers.get('Access-Control-Allow-Origin'), origin)

    def test_another_site_is_not(self):
        for origin in (f'https://{settings.PLATFORM_DOMAIN}.evil.example', 'https://evil.example',
                       f'http://{settings.PLATFORM_DOMAIN}'):
            self.assertIsNone(self.preflight(origin).headers.get('Access-Control-Allow-Origin'), origin)
