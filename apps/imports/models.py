import json

from django.db import models
from fernet_fields import EncryptedTextField

from apps.base.models import BaseUUIDModel

KINDS = [('students', 'Students'), ('staff', 'Staff')]
STATES = [
    ('uploaded', 'Uploaded'), ('planned', 'Checked'), ('running', 'Saving'),
    ('done', 'Done'), ('undone', 'Undone'), ('cancelled', 'Cancelled'),
]


class ImportRecord(BaseUUIDModel):
    """One import, from the file the school uploaded to the people it created.

    The uploaded rows and the checked rows hold personal details, so they are encrypted, and the
    raw file rows are removed when the import finishes. Passwords are never stored: they are shown
    once while saving, and can be made new for the people this import created.
    """
    school = models.ForeignKey('schools.School', on_delete=models.CASCADE, related_name='import_records')
    created_by = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, related_name='+')
    kind = models.CharField(max_length=10, choices=KINDS)
    status = models.CharField(max_length=10, choices=STATES, default='uploaded')
    filename = models.CharField(max_length=255, blank=True)
    payload = EncryptedTextField(default='{}')          # {'sheets': [...], 'plan': {...}}
    config = models.JSONField(default=dict)             # what the person chose: sheet, mapping ...
    results = models.JSONField(default=dict)            # {'rows': {'12': {...}}, 'classes': [...]}
    total = models.PositiveIntegerField(default=0)
    created_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ('-created_at',)

    def data(self):
        try:
            return json.loads(self.payload or '{}')
        except ValueError:
            return {}

    def save_data(self, data):
        self.payload = json.dumps(data)
