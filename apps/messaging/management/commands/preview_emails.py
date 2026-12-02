"""Render every message with made-up values into a folder of HTML and text files, plus one index page.

    python manage.py preview_emails            (writes to ./email_preview)
    python manage.py preview_emails --out DIR  (somewhere else)

Open index.html in a browser. Use it to check a change to the layout, the colour or the wording.
"""
from pathlib import Path

from django.core.management.base import BaseCommand

from apps.messaging.catalog import CATALOG
from apps.messaging.samples import sample_for
from apps.messaging.send import compose


class Command(BaseCommand):
    help = 'Render every email with made-up values so they can be looked at.'

    def add_arguments(self, parser):
        parser.add_argument('--out', default='email_preview')

    def handle(self, *args, **options):
        out = Path(options['out'])
        out.mkdir(parents=True, exist_ok=True)
        school = None
        try:
            from apps.schools.models import School
            school = School(name='Queens College', subdomain='queens', accent_color='#1A7A4A')
        except Exception:                           # the preview works without the database
            pass
        rows = []
        for template in CATALOG.values():
            subject, html, text = compose(template.id, sample_for(template.id), school if template.audience == 'school' else None,
                                          address='parent@example.com')
            (out / f'{template.id}.html').write_text(html, encoding='utf-8')
            (out / f'{template.id}.txt').write_text(f'Subject: {subject}\n\n{text}', encoding='utf-8')
            kind = 'essential' if template.essential else 'optional'
            rows.append(f'<tr><td>{template.id}</td><td><a href="{template.id}.html">{template.title}</a></td>'
                        f'<td>{kind}</td><td>priority {template.priority}</td><td><a href="{template.id}.txt">text</a></td></tr>')
        (out / 'index.html').write_text(
            '<!doctype html><meta charset="utf-8"><title>Clarriva emails</title>'
            '<style>body{font:15px sans-serif;margin:24px}td{padding:4px 14px 4px 0}</style>'
            f'<h1>Clarriva emails ({len(rows)})</h1><table>{"".join(rows)}</table>', encoding='utf-8')
        self.stdout.write(f'{len(rows)} emails written to {out}')
