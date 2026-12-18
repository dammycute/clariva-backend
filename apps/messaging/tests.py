"""One layout and every message of plan 4.8: needed values, escaping, plain text, who may be written to."""
import re
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings

from apps.accounts.models import User
from apps.base.encryption import hash_value
from apps.messaging import send as sending
from apps.messaging.catalog import CATALOG, FORBIDDEN_VALUES
from apps.messaging.layout import render, safe_url
from apps.messaging.models import MessageLog, OptOut, SuppressedAddress
from apps.messaging.samples import SAMPLE, sample_for
from apps.messaging.send import MessageError, compose, send_message
from apps.schools.models import School

PLAN_IDS = {
    'A1', 'A2', 'A3', 'A4', 'A5', 'A6', 'A7', 'A8', 'A9', 'A10', 'A11',
    'B1', 'B2', 'B3', 'B4', 'B5', 'B6', 'B7', 'B8', 'B9', 'B10', 'B11', 'B12', 'B13',
    'D1', 'D2', 'D3', 'E1', 'E2', 'E3', 'E4', 'E5', 'E6', 'E7', 'F1', 'F2', 'F3', 'F4',
    'P1', 'P2', 'P3', 'P4', 'P5', 'P6',
}


class CatalogTest(SimpleTestCase):

    def test_every_message_in_the_plan_exists(self):
        self.assertTrue(PLAN_IDS <= set(CATALOG), PLAN_IDS - set(CATALOG))

    def test_every_template_renders_from_made_up_values(self):
        for template_id in CATALOG:
            subject, html, text = compose(template_id, sample_for(template_id), None)
            self.assertTrue(subject.strip(), template_id)
            self.assertNotIn('\n', subject, template_id)
            self.assertLess(len(subject), 120, template_id)
            self.assertNotRegex(subject, r'[A-Z]{6,}', f'{template_id}: no shouting in the subject')
            self.assertTrue(html.startswith('<!doctype html>'), template_id)
            self.assertTrue(text.strip(), template_id)
            self.assertNotIn('{', text + subject, f'{template_id}: an unfilled value')

    def test_each_has_its_plain_text_and_html_and_one_button_at_most(self):
        for template_id, template in CATALOG.items():
            _, html, text = compose(template_id, sample_for(template_id), None)
            links = re.findall(r'<a href=', html)
            self.assertEqual(len(links), 1 if template.button else 0, template_id)
            if template.button:
                self.assertIn('https://', text, f'{template_id}: the full link is written out')
            self.assertIn('Hello', text.splitlines()[0], template_id)

    def test_no_message_can_carry_a_password_marks_or_a_secret(self):
        for template_id, template in CATALOG.items():
            self.assertFalse(template.needed & FORBIDDEN_VALUES, template_id)
            _, _, text = compose(template_id, sample_for(template_id), None)
            self.assertNotRegex(text.lower(), r'password:[ 	]*\S', f'{template_id}: never a password in the text')

    def test_the_wording_is_in_plain_english_not_too_long(self):
        for template_id in CATALOG:
            _, _, text = compose(template_id, sample_for(template_id), None)
            sentences = [s for s in re.split(r'[.!?]\s', text) if s.strip()]
            self.assertTrue(all(len(s.split()) <= 60 for s in sentences), template_id)

    def test_essential_and_optional_follow_the_plan(self):
        optional = {'B2', 'D1', 'E1', 'E2', 'E3', 'E4', 'E5', 'E6', 'E7', 'F1', 'F4', 'P3'}
        for template_id in PLAN_IDS:
            self.assertEqual(not CATALOG[template_id].essential, template_id in optional, template_id)

    def test_priorities_follow_the_plan(self):
        one = {'A1', 'A2', 'A3', 'A4', 'A5', 'A6', 'A10', 'B1', 'B3', 'B4', 'B6', 'B7', 'B8', 'B9', 'B13', 'P1', 'P4'}
        for template_id in one:
            self.assertEqual(CATALOG[template_id].priority, 1, template_id)

    def test_texts_exist_for_the_messages_that_may_go_by_sms(self):
        for template_id in ('A1', 'E1', 'F2', 'F4'):
            sms = CATALOG[template_id].sms
            self.assertTrue(sms)
            text = sms.format(**{**SAMPLE, 'school_name': 'Queens College'})
            self.assertLess(len(text), 160, template_id)
            self.assertNotIn('http', text, 'no link in a text message')


class LayoutTest(SimpleTestCase):

    spec = {'subject': 'Hi', 'preview': 'p', 'greeting': 'Hello Ada,', 'paragraphs': ['One.'], 'details': [],
            'button': ('Open', 'https://example.com/x'), 'safety': False, 'why': 'Because.', 'help': 'Help.'}

    def test_every_typed_value_is_escaped(self):
        evil = '<script>alert(1)</script>"><img src=x onerror=alert(2)>'
        html, text = render({**self.spec, 'greeting': f'Hello {evil},', 'paragraphs': [evil], 'details': [(evil, evil)]})
        self.assertNotIn('<script>', html)
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertIn(evil, text)                               # plain text keeps what was typed

    def test_only_normal_web_links_become_buttons(self):
        for bad in ('javascript:alert(1)', 'data:text/html,x', 'ftp://x.test/a', '//x.test', ''):
            self.assertEqual(safe_url(bad), '', bad)
            html, text = render({**self.spec, 'button': ('Open', bad)})
            self.assertNotIn('<a href=', html)
            self.assertNotIn(bad, text.replace('--', '')) if bad else None
        self.assertEqual(safe_url('https://a.test/b?c=1'), 'https://a.test/b?c=1')

    def test_phone_friendly_and_dark_mode_ready(self):
        html, _ = render(self.spec)
        self.assertIn('max-width:600px', html)
        self.assertIn('width=device-width', html)
        self.assertIn('prefers-color-scheme: dark', html)
        self.assertIn('lang="en"', html)

    def test_no_tracking_and_no_remote_pictures_by_default(self):
        html, _ = render(self.spec)
        self.assertNotIn('<img', html)
        self.assertNotRegex(html, r'(?i)pixel|track')

    def test_the_link_is_also_written_out_under_the_button(self):
        html, text = render(self.spec)
        self.assertEqual(html.count('https://example.com/x'), 2)
        self.assertIn('https://example.com/x', text)

    def test_the_look_comes_from_one_place_and_can_be_changed(self):
        with override_settings(EMAIL_BRAND={'color': '#112233', 'font': 'Georgia, serif', 'logo_url': 'https://cdn.test/logo.png'}):
            html, _ = render(self.spec)
        self.assertIn('#112233', html)
        self.assertIn('Georgia, serif', html)
        self.assertIn('src="https://cdn.test/logo.png"', html)

    def test_a_school_colour_and_logo_are_used_when_valid_and_ignored_when_not(self):
        good = School(name='Queens College', subdomain='q', accent_color='#AA3300', logo_url='https://cdn.test/q.png')
        html, _ = render(self.spec, school=good)
        self.assertIn('#AA3300', html)
        self.assertIn('https://cdn.test/q.png', html)
        self.assertIn('via Clarriva', html)
        bad = School(name='Queens College', subdomain='q', accent_color='red; x', logo_url='http://insecure.test/q.png')
        html, _ = render(self.spec, school=bad)
        self.assertNotIn('red; x', html)
        self.assertNotIn('insecure.test', html)

    def test_platform_mail_is_headed_by_clarriva_not_a_school(self):
        html, _ = render(self.spec)
        self.assertIn('>Clarriva<', html)
        self.assertNotIn('via Clarriva', html)


class SendBase(TestCase):

    def setUp(self):
        sending.OUTBOX.clear()
        self.school = School.objects.create(name='Queens College', subdomain='queens-msg', accent_color='#1A7A4A')
        self.owner = User.objects.create_user(username='owner', email='owner@gmail.com', password='x', role='school_admin',
                                              school=self.school)

    def send(self, template_id='B3', to='ada@gmail.com', school=True, **kw):
        ctx = {**sample_for(template_id), **kw.pop('context', {})}
        return send_message(template_id, to, ctx, school=self.school if school else None, **kw)


class SendingRulesTest(SendBase):

    def test_a_real_address_gets_html_and_text_from_the_school_via_clarriva(self):
        self.assertEqual(self.send('B3'), 'sent')
        message = sending.OUTBOX[-1]
        self.assertEqual(message['to'], 'ada@gmail.com')
        self.assertEqual(message['from_name'], 'Queens College via Clarriva')
        self.assertEqual(message['reply_to'], 'owner@gmail.com')
        self.assertIn('<html', message['html'])
        self.assertIn('Reference: CLV-1042', message['text'])

    def test_platform_mail_is_from_clarriva(self):
        self.assertEqual(self.send('P1', to='sales@clarriva.com', school=False), 'sent')
        self.assertEqual(sending.OUTBOX[-1]['from_name'], 'Clarriva')

    def test_a_made_up_address_is_never_written_to(self):
        for address in ('stu1@queens-msg.clarriva.com', 'parent.q1@queens.clarriva.com', 'x@parent.clariva.ng',
                        'x@parent.clarriva.ng'):
            self.assertEqual(self.send('B3', to=address), 'skipped_address', address)
        self.assertEqual(sending.OUTBOX, [])

    def test_an_address_on_the_platform_domain_itself_is_real(self):
        self.assertEqual(self.send('P1', to='team@clarriva.com', school=False), 'sent')

    def test_bad_and_bounced_addresses_are_skipped(self):
        self.assertEqual(self.send('B3', to='not-an-email'), 'skipped_address')
        SuppressedAddress.objects.create(address_hash=hash_value('gone@gmail.com'), reason='bounced')
        self.assertEqual(self.send('B3', to='gone@gmail.com'), 'skipped_address')
        self.assertEqual(sending.OUTBOX, [])

    def test_the_same_key_is_never_sent_twice(self):
        self.assertEqual(self.send('B3', key='receipt:CLV-1'), 'sent')
        self.assertEqual(self.send('B3', key='receipt:CLV-1'), 'duplicate')
        self.assertEqual(len(sending.OUTBOX), 1)
        self.assertEqual(self.send('B3', key='receipt:CLV-2'), 'sent')

    def test_a_failed_send_is_kept_and_can_be_retried_once(self):
        with mock.patch('apps.messaging.send._deliver', side_effect=RuntimeError('provider down')):
            self.assertEqual(self.send('B3', key='r:1'), 'failed')
        self.assertEqual(MessageLog.objects.get(key='r:1').status, 'failed')
        self.assertEqual(self.send('B3', key='r:1'), 'sent')
        self.assertEqual(self.send('B3', key='r:1'), 'duplicate')

    def test_a_provider_that_says_no_is_a_failed_status_not_an_error(self):
        with mock.patch('apps.messaging.send._deliver', return_value=(False, 'http_403')):
            self.assertEqual(self.send('B3'), 'failed')

    def test_a_missing_value_is_a_programming_error_and_nothing_is_sent_or_logged(self):
        with self.assertRaisesMessage(MessageError, 'amount'):
            send_message('B3', 'ada@gmail.com', {'term': 'x'}, school=self.school)
        self.assertEqual(sending.OUTBOX, [])
        self.assertFalse(MessageLog.objects.filter(kind='B3').exists())

    def test_a_value_cannot_add_lines_to_the_subject(self):
        self.send('B3', context={'amount': '₦1\r\nBcc: attacker@evil.test'})
        self.assertNotIn('\n', sending.OUTBOX[-1]['subject'])

    def test_user_typed_names_are_escaped_in_the_html(self):
        self.send('B3', context={'first_name': '<b>Ada</b>'})
        self.assertNotIn('<b>Ada</b>', sending.OUTBOX[-1]['html'])

    def test_the_log_keeps_the_kind_a_masked_address_and_never_the_text(self):
        self.send('B3', key='r:9')
        row = MessageLog.objects.get(key='r:9')
        self.assertEqual((row.kind, row.status, row.channel), ('B3', 'sent', 'email'))
        self.assertEqual(row.to_masked, 'a***@gmail.com')
        self.assertNotIn('ada@gmail.com', str(row.__dict__))
        self.assertNotIn('CLV-1042', str(row.__dict__))

    def test_one_message_to_several_people_skips_the_ones_already_done(self):
        first = sending.send_to_many('B3', ['a@gmail.com', 'b@gmail.com', ''], sample_for('B3'), school=self.school, key_prefix='batch1')
        self.assertEqual(first, {'a@gmail.com': 'sent', 'b@gmail.com': 'sent'})
        again = sending.send_to_many('B3', ['a@gmail.com', 'b@gmail.com', 'c@gmail.com'], sample_for('B3'), school=self.school, key_prefix='batch1')
        self.assertEqual(again, {'a@gmail.com': 'duplicate', 'b@gmail.com': 'duplicate', 'c@gmail.com': 'sent'})


class OptionalMailTest(SendBase):

    def test_essential_mail_cannot_be_switched_off(self):
        OptOut.objects.create(address_hash=hash_value('ada@gmail.com'), category='billing')
        self.assertEqual(self.send('B3'), 'sent')

    def test_optional_staff_mail_goes_until_the_person_stops_it(self):
        self.assertEqual(self.send('E3'), 'sent')
        OptOut.objects.create(address_hash=hash_value('ada@gmail.com'), category='school_life')
        self.assertEqual(self.send('E3'), 'skipped_opted_out')

    def test_optional_mail_to_families_stays_off_until_the_school_turns_it_on(self):
        self.assertEqual(self.send('E1', to='parent@gmail.com'), 'skipped_school_switched_off')
        self.school.message_settings = {'school_life': True}
        self.school.save()
        self.assertEqual(self.send('E1', to='parent@gmail.com'), 'sent')

    def test_a_person_can_still_stop_it_after_the_school_turned_it_on(self):
        self.school.message_settings = {'school_life': True}
        self.school.save()
        OptOut.objects.create(address_hash=hash_value('parent@gmail.com'), category='school_life')
        self.assertEqual(self.send('E1', to='parent@gmail.com'), 'skipped_opted_out')

    def test_optional_mail_carries_a_way_to_stop_it_and_essential_mail_does_not(self):
        self.send('E3')
        self.assertIn('/unsubscribe?token=', sending.OUTBOX[-1]['text'])
        self.send('B3')
        self.assertNotIn('unsubscribe', sending.OUTBOX[-1]['text'])

    def test_the_stop_link_names_the_address_only_as_a_fingerprint(self):
        self.send('E3', to='teacher@gmail.com')
        token = re.search(r'token=(\S+)', sending.OUTBOX[-1]['text']).group(1)
        self.assertNotIn('teacher@gmail.com', token)
        address_hash, category = sending.read_optout_token(token)
        self.assertEqual((address_hash, category), (hash_value('teacher@gmail.com'), 'school_life'))

    def test_a_fees_message_is_off_for_families_too(self):
        self.assertEqual(self.send('F1', to='parent@gmail.com'), 'skipped_school_switched_off')


class PreviewCommandTest(TestCase):

    def test_every_message_is_written_to_a_folder_with_an_index(self):
        with tempfile.TemporaryDirectory() as folder:
            out = StringIO()
            call_command('preview_emails', '--out', folder, stdout=out)
            files = {p.name for p in Path(folder).iterdir()}
            self.assertIn('index.html', files)
            for template_id in CATALOG:
                self.assertIn(f'{template_id}.html', files)
                self.assertIn(f'{template_id}.txt', files)
            self.assertIn(str(len(CATALOG)), out.getvalue())
            self.assertIn('Receipt', (Path(folder) / 'B3.txt').read_text(encoding='utf-8'))
