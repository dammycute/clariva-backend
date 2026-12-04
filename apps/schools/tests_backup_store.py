"""The backup is made by the worker and kept in the bucket for a week (a memory store stands in for R2)."""
import json
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.schools import storage
from apps.schools.backup import decrypt
from apps.schools.backup_jobs import make_backup, purge_old_backups
from apps.schools.models import BackupFile, School

PHRASE = 'a long private passphrase'


@override_settings(BACKUP_STORE='memory')
class BackupStoreTest(TestCase):

    def setUp(self):
        storage._MEMORY.clear()
        self.school = School.objects.create(name='Store School', subdomain='store-school', status='active')
        self.other = School.objects.create(name='Other School', subdomain='other-school', status='active')
        self.admin = User.objects.create_user(username='a', email='a@store.test', password='Zq7!trailing-Pass',
                                              role='school_admin', school=self.school)
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def ask(self, **extra):
        return self.client.post('/api/schools/backup/', {'passphrase': PHRASE, **extra}, format='json')

    def test_the_button_returns_a_waiting_backup_and_the_file_is_in_the_store_and_opens(self):
        res = self.ask()
        self.assertEqual(res.status_code, 202, res.content)
        row = BackupFile.objects.get()                       # under tests the worker's job already ran
        self.assertEqual((row.status, row.school_id), ('done', self.school.id))
        self.assertEqual(row.sealed_passphrase, '')         # the passphrase is wiped once used
        wrapper = json.loads(storage._MEMORY[row.object_key])
        self.assertEqual(decrypt(wrapper, PHRASE)['school_id'], str(self.school.id))

    def test_status_gives_a_link_only_when_done_and_only_for_the_own_school(self):
        row = BackupFile.objects.create(school=self.school, requested_by=self.admin, sealed_passphrase=PHRASE)
        res = self.client.get(f'/api/schools/backup-status/?id={row.pk}')
        self.assertEqual((res.json()['status'], 'url' in res.json()), ('waiting', False))
        make_backup(str(row.pk))
        res = self.client.get(f'/api/schools/backup-status/?id={row.pk}')
        self.assertEqual(res.json()['status'], 'done')
        self.assertTrue(res.json()['url'].startswith('memory://'))
        foreign = BackupFile.objects.create(school=self.other, status='done', object_key='x/y.json')
        self.assertEqual(self.client.get(f'/api/schools/backup-status/?id={foreign.pk}').status_code, 404)
        self.assertEqual(self.client.get('/api/schools/backup-status/?id=not-an-id').status_code, 404)

    def test_a_failed_store_marks_the_backup_failed_and_still_wipes_the_passphrase(self):
        row = BackupFile.objects.create(school=self.school, sealed_passphrase=PHRASE)
        with mock.patch('apps.schools.backup_jobs.storage.put', side_effect=RuntimeError('r2 down')):
            make_backup(str(row.pk))
        row.refresh_from_db()
        self.assertEqual((row.status, row.reason, row.sealed_passphrase), ('failed', 'RuntimeError', ''))

    def test_a_finished_backup_is_not_made_twice(self):
        row = BackupFile.objects.create(school=self.school, sealed_passphrase=PHRASE)
        make_backup(str(row.pk))
        key = BackupFile.objects.get().object_key
        storage._MEMORY.clear()
        make_backup(str(row.pk))
        self.assertEqual(storage._MEMORY, {})
        self.assertEqual(BackupFile.objects.get().object_key, key)

    def test_a_short_passphrase_and_a_suspended_school_are_still_refused(self):
        self.assertEqual(self.client.post('/api/schools/backup/', {'passphrase': 'short'}, format='json').status_code, 400)
        School.objects.filter(pk=self.school.pk).update(status='suspended')
        self.assertEqual(self.ask().status_code, 403)
        self.assertEqual(BackupFile.objects.count(), 0)

    def test_a_teacher_cannot_ask_or_look(self):
        teacher = User.objects.create_user(username='t', email='t@store.test', password='Zq7!trailing-Pass',
                                           role='teacher', school=self.school)
        self.client.force_authenticate(teacher)
        self.assertEqual(self.ask().status_code, 403)
        self.assertEqual(self.client.get('/api/schools/backup-status/?id=x').status_code, 403)

    def test_a_week_old_file_is_deleted_from_the_store_and_a_recent_one_kept(self):
        old = BackupFile.objects.create(school=self.school, sealed_passphrase=PHRASE)
        new = BackupFile.objects.create(school=self.school, sealed_passphrase=PHRASE)
        make_backup(str(old.pk))
        make_backup(str(new.pk))
        old.refresh_from_db()
        old_key = old.object_key
        BackupFile.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=8))
        self.assertEqual(purge_old_backups(), 1)
        self.assertNotIn(old_key, storage._MEMORY)
        self.assertEqual(list(BackupFile.objects.values_list('pk', flat=True)), [new.pk])

    def test_a_file_that_cannot_be_deleted_is_kept_for_the_next_day(self):
        row = BackupFile.objects.create(school=self.school, sealed_passphrase=PHRASE)
        make_backup(str(row.pk))
        BackupFile.objects.update(created_at=timezone.now() - timedelta(days=9))
        with mock.patch('apps.schools.backup_jobs.storage.remove', side_effect=RuntimeError('r2 down')):
            self.assertEqual(purge_old_backups(), 0)
        self.assertEqual(BackupFile.objects.count(), 1)


class WithoutABucketTest(TestCase):

    def test_the_button_still_downloads_straight_away(self):
        school = School.objects.create(name='Plain School', subdomain='plain-school', status='active')
        admin = User.objects.create_user(username='p', email='p@plain.test', password='Zq7!trailing-Pass',
                                         role='school_admin', school=school)
        client = APIClient()
        client.force_authenticate(admin)
        self.assertFalse(storage.configured())
        res = client.post('/api/schools/backup/', {'passphrase': PHRASE}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['format'], 'clarriva-backup')
        self.assertEqual(BackupFile.objects.count(), 0)

    def test_it_counts_as_configured_only_with_all_four_settings(self):
        with override_settings(R2_ACCOUNT_ID='a', R2_ACCESS_KEY_ID='b', R2_SECRET_ACCESS_KEY='c', R2_BUCKET=''):
            self.assertFalse(storage.configured())
        with override_settings(R2_ACCOUNT_ID='a', R2_ACCESS_KEY_ID='b', R2_SECRET_ACCESS_KEY='c', R2_BUCKET='clarrivatest'):
            self.assertTrue(storage.configured())

    def test_a_link_is_signed_for_the_bucket_and_expires(self):
        with override_settings(R2_ACCOUNT_ID='acct', R2_ACCESS_KEY_ID='id', R2_SECRET_ACCESS_KEY='secret', R2_BUCKET='clarrivatest'):
            url = storage.link('s1/2026-12-04-x.json', 'backup.json')
        self.assertIn('acct.r2.cloudflarestorage.com', url)
        self.assertIn('clarrivatest', url)
        self.assertIn('X-Amz-Expires=900', url)
