"""Hub Lite: offline CBT on a school's own laptop (hub-proof/PHASE0_REPORT.md).

The cloud keeps a `Hub` row for each laptop a school pairs. The laptop keeps one `HubIdentity` row: its own key
and where the cloud is. The same code runs in both places; each side leaves the other's table empty.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone
from fernet_fields import EncryptedCharField

from apps.base.models import BaseUUIDModel


class Hub(BaseUUIDModel):
    """A school laptop allowed to download exam packs. Cloud side."""
    WAITING, PAIRED, EXPIRED, REVOKED = 'waiting', 'paired', 'expired', 'revoked'

    school = models.ForeignKey('schools.School', on_delete=models.CASCADE, related_name='hubs')
    name = models.CharField(max_length=80)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    # The one-time pairing code, kept only as a keyed hash, and cleared once used.
    pairing_code_hash = models.CharField(max_length=64, blank=True, db_index=True)
    pairing_expires_at = models.DateTimeField(null=True, blank=True)
    # The laptop's Ed25519 public key (base64 of the 32 raw bytes). Every request it sends is signed with its key.
    public_key = models.CharField(max_length=64, blank=True)
    paired_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    # From the last results upload: when it came, and how far the hub's clock was from ours (hub minus cloud).
    last_results_at = models.DateTimeField(null=True, blank=True)
    clock_skew_seconds = models.IntegerField(null=True, blank=True)
    # The key pair a hub's USB results file is locked to (X25519, base64). The hub gets only the public half, so
    # only Clarriva can open the file (usbfile.py). Made on first need.
    results_public_key = models.CharField(max_length=64, blank=True)
    results_private_key = EncryptedCharField(max_length=64, blank=True)

    class Meta:
        ordering = ('-created_at',)

    def __str__(self):
        return f'{self.name} ({self.school_id})'

    @property
    def status(self):
        if self.revoked_at:
            return self.REVOKED
        if self.paired_at:
            return self.PAIRED
        if self.pairing_expires_at and self.pairing_expires_at < timezone.now():
            return self.EXPIRED
        return self.WAITING


class OfflineBatch(BaseUUIDModel):
    """A batch of exams the school sits on its exam hub, not online. Cloud side.

    A batch is what every exam already carries: term, academic year and the part of the grade it counts towards
    (Test 1, Exam ... or none). A batch is wholly offline or wholly online: every exam in an offline batch goes to
    the hub and cannot be started online; no other exam goes to the hub.
    """
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE, related_name='offline_batches')
    term = models.CharField(max_length=50)
    academic_year = models.CharField(max_length=20)
    component = models.CharField(max_length=20, blank=True, default='')      # '' = exams that count towards nothing
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = (('school', 'term', 'academic_year', 'component'),)
        ordering = ('-academic_year', 'term', 'component')

    def __str__(self):
        return f'{self.term} {self.academic_year} {self.component or "other"}'


class TermPin(BaseUUIDModel):
    """A student's hub login for one term: the same PIN opens every hub exam of that term. Cloud side.
    Only a hash is kept; the PIN is printed once."""
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    term = models.CharField(max_length=50, blank=True, default='')
    academic_year = models.CharField(max_length=20, blank=True, default='')
    pin_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = (('school', 'student', 'term', 'academic_year'),)


class ExamPin(BaseUUIDModel):
    """The old slips, one PIN per exam. No longer made; kept so results of exams sat with them are still taken."""
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    exam = models.ForeignKey('exams.Exam', on_delete=models.CASCADE, related_name='hub_pins')
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    pin_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = (('exam', 'student'),)


class ExamUnlockCodes(BaseUUIDModel):
    """The code that opens one exam on the hub. Cloud side.

    The teacher the school picked for this exam holds it, and the pack key is locked with a key made from it. It is
    kept encrypted so a new pack version can be locked to the same code; `salt` changes whenever the code does.
    """
    exam = models.OneToOneField('exams.Exam', on_delete=models.CASCADE, related_name='hub_codes')
    officer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')
    principal_code = EncryptedCharField(max_length=20, blank=True, default='')      # no longer used
    officer_code = EncryptedCharField(max_length=20)
    salt = models.CharField(max_length=32)
    updated_at = models.DateTimeField(auto_now=True)


class HubUnlockLog(models.Model):
    """Hub side: every time an exam was opened on this laptop, and whose codes opened it."""
    exam_id = models.UUIDField()
    version = models.PositiveIntegerField()
    principal_name = models.CharField(max_length=200)
    officer_name = models.CharField(max_length=200)
    unlocked_at = models.DateTimeField(auto_now_add=True)


class HubPin(models.Model):
    """Hub side: who may sign in for an exam on this laptop, by admission number with their password or a hub PIN.
    Filled when the pack is opened at unlock time, so before that no check is possible at all."""
    exam_id = models.UUIDField()
    student_id = models.UUIDField()
    pin_hash = models.CharField(max_length=128, blank=True, default='')          # '' = no PIN was made
    # A copy of Clarriva's one-way hash of the student's password, never the password. Wiped after the exam.
    password_hash = models.CharField(max_length=128, blank=True, default='')

    class Meta:
        unique_together = (('exam_id', 'student_id'),)


class ExamPack(BaseUUIDModel):
    """One version of an exam as sent to hubs. Cloud side.

    A new version is made only when what goes in the pack changes (its hash). Each version has its own random key;
    the pack travels and is stored locked with it. The key reaches a hub only at unlock time (milestone 4).
    """
    exam = models.ForeignKey('exams.Exam', on_delete=models.CASCADE, related_name='hub_packs')
    version = models.PositiveIntegerField()
    content_hash = models.CharField(max_length=64)
    key = EncryptedCharField(max_length=64)          # base64 of the 32-byte AES key, encrypted at rest
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = (('exam', 'version'),)
        ordering = ('-version',)

    def __str__(self):
        return f'{self.exam_id} v{self.version}'


class HubPack(models.Model):
    """A locked exam pack kept on this laptop. Hub side.

    Only what the hub needs to list the exam is readable; the questions and pictures stay locked until unlock.
    """
    exam_id = models.UUIDField(unique=True)
    version = models.PositiveIntegerField()
    content_hash = models.CharField(max_length=64)
    min_engine = models.PositiveIntegerField(default=1)
    title = models.CharField(max_length=255)
    duration_mins = models.IntegerField()
    start_time = models.DateTimeField(null=True, blank=True)
    end_time = models.DateTimeField(null=True, blank=True)
    nonce = models.CharField(max_length=32)
    ciphertext = models.TextField()                  # base64 of the locked, compressed pack
    downloaded_at = models.DateTimeField(auto_now=True)
    unlocked_at = models.DateTimeField(null=True, blank=True)
    # The pack key, locked with the two unlock codes (see unlock.py). Empty until the school picks the exam teacher.
    unlock_salt = models.CharField(max_length=32, blank=True)
    unlock_nonce = models.CharField(max_length=32, blank=True)
    unlock_wrapped = models.CharField(max_length=128, blank=True)
    principal_name = models.CharField(max_length=200, blank=True)
    officer_name = models.CharField(max_length=200, blank=True)
    failed_unlocks = models.PositiveSmallIntegerField(default=0)
    unlock_blocked_until = models.DateTimeField(null=True, blank=True)
    # How many reopens by a Clarriva admin this hub has applied (see HubExamReopen).
    reopened = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f'{self.title} v{self.version}'


class HubIdentity(models.Model):
    """Who this laptop is to the cloud. Hub side; at most one row."""
    hub_id = models.UUIDField()
    cloud_url = models.URLField()
    private_key = models.CharField(max_length=64)       # base64 of the 32 raw bytes
    school_id = models.UUIDField()
    school_name = models.CharField(max_length=200)
    paired_at = models.DateTimeField(auto_now_add=True)
    # Clarriva's public key for this hub's USB results files. Sent at pairing and with every results upload.
    results_public_key = models.CharField(max_length=64, blank=True)

    def __str__(self):
        return f'Hub {self.hub_id} of {self.school_name}'


class HubResult(models.Model):
    """One attempt sat on a hub, as Clarriva received it. Cloud side.

    The hub's attempt id is the key: the same attempt sent again (after a dropped connection, or by both sync and
    a USB file) changes nothing. A different copy of an attempt already received is refused and kept as a flag.
    """
    session_id = models.UUIDField(primary_key=True)          # the hub's attempt id, kept as the cloud attempt's id
    hub = models.ForeignKey(Hub, on_delete=models.SET_NULL, null=True, related_name='results')
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE)
    exam = models.ForeignKey('exams.Exam', on_delete=models.CASCADE, related_name='hub_results')
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    content_hash = models.CharField(max_length=64)
    pack_version = models.PositiveIntegerField(null=True, blank=True)
    received_at = models.DateTimeField(auto_now_add=True)
    via = models.CharField(max_length=10, default='sync')     # 'sync' or 'file'
    # A later copy that did not match, or a clash with an attempt Clarriva already had. Shown as a flag.
    problem = models.CharField(max_length=200, blank=True)


class HubResultSent(models.Model):
    """An attempt this hub has handed to Clarriva. Hub side. What is not here is still in the outbox."""
    session_id = models.UUIDField(primary_key=True)
    content_hash = models.CharField(max_length=64)
    sent_at = models.DateTimeField(auto_now=True)
    # Clarriva would not take it (the reason is shown on the hub). A refusal nothing can change is settled; any
    # other keeps being sent at every sync until it is accepted, or until someone marks it handled (below).
    refused = models.CharField(max_length=200, blank=True)
    # The exam teacher says this refusal has been dealt with outside Clarriva. It stops the retries for this exact
    # copy of the attempt; the attempt itself stays in the USB results file.
    handled_at = models.DateTimeField(null=True, blank=True)


class HubPinReplaced(models.Model):
    """A new PIN given on this laptop for a lost slip. Hub side. A pack that still carries the lost PIN gets the
    new one instead; once the school prints fresh slips in Clarriva those win."""
    student_id = models.UUIDField()
    old_hash = models.CharField(max_length=128)
    new_hash = models.CharField(max_length=128)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['student_id', 'old_hash'], name='hub_one_replacement_per_pin')]


class HubUnlockTry(models.Model):
    """Wrong unlock codes tried from one device (its network address) on one exam. Hub side.

    The block is per device, so a student on the exam Wi-Fi who guesses codes blocks only their own phone, never
    the exam teacher at the laptop."""
    exam_id = models.UUIDField()
    device = models.CharField(max_length=64)
    failed = models.PositiveSmallIntegerField(default=0)
    blocked_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['exam_id', 'device'], name='hub_one_unlock_try_per_device')]


class HubSyncState(models.Model):
    """The last sync with Clarriva, for the invigilator screen. Hub side; one row."""
    last_try_at = models.DateTimeField(null=True, blank=True)
    last_ok_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    last_summary = models.JSONField(default=dict, blank=True)
    clock_skew_seconds = models.IntegerField(null=True, blank=True)
    clock_checked_at = models.DateTimeField(null=True, blank=True)   # last time the clock was compared
    log_sent_seq = models.PositiveIntegerField(default=0)        # the last log entry Clarriva has


class HubLogEntry(models.Model):
    """One thing that happened on this hub, in order. Hub side.

    Each entry holds the fingerprint of the one before (chain.py), so an entry changed or taken out later no
    longer joins up when Clarriva checks it. Entries are only ever added."""
    seq = models.PositiveIntegerField(unique=True)
    at = models.DateTimeField()
    kind = models.CharField(max_length=30)
    exam_id = models.UUIDField(null=True, blank=True)
    student_id = models.UUIDField(null=True, blank=True)
    session_id = models.UUIDField(null=True, blank=True, db_index=True)
    detail = models.JSONField(default=dict, blank=True)
    prev_hash = models.CharField(max_length=64)
    hash = models.CharField(max_length=64)

    class Meta:
        ordering = ['seq']


class HubLogReceived(models.Model):
    """A hub's log entry as Clarriva received it. Cloud side.

    `joins` is False when the entry's fingerprint is wrong, the one before it is missing, or Clarriva already had a
    different entry with the same number (`problem` says which). Such entries are kept so the school can see them;
    they are warnings only and never change results."""
    hub = models.ForeignKey(Hub, on_delete=models.CASCADE, related_name='log')
    seq = models.PositiveIntegerField()
    at = models.DateTimeField()
    kind = models.CharField(max_length=30)
    exam_id = models.UUIDField(null=True, blank=True, db_index=True)
    student_id = models.UUIDField(null=True, blank=True)
    session_id = models.UUIDField(null=True, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    prev_hash = models.CharField(max_length=64)
    hash = models.CharField(max_length=64)
    joins = models.BooleanField(default=True)
    problem = models.CharField(max_length=20, blank=True)       # 'changed', 'gap' or 'rewritten'
    via = models.CharField(max_length=10, default='sync')
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['hub', 'seq'])]


class HubExamReopen(models.Model):
    """A Clarriva admin asked for an exam closed on a hub to be opened again. Cloud side.

    The hub learns of it as a count with each sync (PackListView) and opens the exam when the count goes up.
    Attempts the close already handed in stay handed in."""
    exam_id = models.UUIDField(db_index=True)
    requested_by = models.ForeignKey('accounts.User', null=True, on_delete=models.SET_NULL, related_name='+')
    requested_at = models.DateTimeField(auto_now_add=True)
