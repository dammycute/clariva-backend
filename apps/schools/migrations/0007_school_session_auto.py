from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('schools', '0006_school_message_settings'),
    ]

    operations = [
        migrations.AddField(model_name='school', name='session_auto', field=models.BooleanField(default=False)),
        migrations.AddField(model_name='school', name='session_offset', field=models.IntegerField(default=0)),
        migrations.AddField(model_name='school', name='session_changed_on', field=models.DateField(blank=True, null=True)),
    ]
