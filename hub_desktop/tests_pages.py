from unittest import TestCase

from hub_desktop import pages
from hub_desktop.startup import Problem


class ErrorPage(TestCase):
    def test_shows_the_message_and_the_next_step_in_plain_words(self):
        html = pages.error_html(Problem('pages_missing', 'The pages are missing.', 'Run the installer again.'))
        self.assertIn('The pages are missing.', html)
        self.assertIn('Run the installer again.', html)
        self.assertIn('Clarriva Hub', html)

    def test_text_is_escaped(self):
        html = pages.error_html(Problem('x', '<script>alert(1)</script>', '"quoted" & more'))
        self.assertNotIn('<script>alert', html)
        self.assertIn('&lt;script&gt;', html)

    def test_has_no_scripts_or_external_files(self):
        html = pages.error_html(Problem('x', 'm', 'n'))
        self.assertNotIn('<script', html.lower())
        self.assertNotIn('http://', html)
        self.assertNotIn('https://', html)

    def test_never_shows_a_python_error_text(self):
        html = pages.crash_html('/some/log.txt')
        self.assertNotIn('Traceback', html)
        self.assertNotIn('Error:', html)
        self.assertIn('did not start', html.lower())


class Loading(TestCase):
    def test_loading_page_is_plain(self):
        html = pages.loading_html()
        self.assertIn('Starting Clarriva Hub', html)
        self.assertNotIn('<script', html.lower())
