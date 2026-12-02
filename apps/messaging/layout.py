"""One shared email layout. Each email only fills it in (see catalog.py).

Rules: HTML and plain text are both made; one column up to 600px; every typed value is escaped;
a link must be http or https; one button with the whole link written under it; readable with
images off and in dark mode. Nothing is tracked.
"""
from html import escape
from urllib.parse import urlparse

from .brand import brand_for


def safe_url(url):
    """The link if it is a normal web address, else an empty string (never javascript: or data:)."""
    parsed = urlparse(str(url or '').strip())
    return str(url).strip() if parsed.scheme in ('http', 'https') and parsed.netloc else ''


def _e(value):
    return escape(str(value), quote=True)


def render(spec, school=None):
    """``spec`` keys: subject, preview, greeting, paragraphs, details [(label, value)], button
    (label, url) or None, safety (bool), why, help (text), footer_links [(label, url)], optional_note.
    Returns ``(html, text)``."""
    look = brand_for(school)
    header = look['school_name'] or look['name']
    small = look['name'] if look['school_name'] else ''
    button = spec.get('button')
    link = safe_url(button[1]) if button else ''

    # ---- plain text
    lines = [spec['greeting'], '']
    for p in spec['paragraphs']:
        lines += [p, '']
    for label, value in spec.get('details') or []:
        lines.append(f'{label}: {value}')
    if spec.get('details'):
        lines.append('')
    if button and link:
        lines += [f'{button[0]}:', link, '']
    if spec.get('safety'):
        lines += ['If you did not expect this, do not use any link in this message. Contact us.', '']
    lines += ['--', spec.get('why', ''), spec.get('help', '')]
    if spec.get('optional_note'):
        lines.append(spec['optional_note'])
    lines.append(f'{header}' + (f' via {small}' if small else ''))
    text = '\n'.join(x for x in lines if x is not None).strip() + '\n'

    # ---- html
    ink, muted, color, on_color = look['ink'], look['muted'], look['color'], look['on_color']
    parts = []
    for p in spec['paragraphs']:
        parts.append(f'<p style="margin:0 0 14px;font-size:16px;line-height:1.55;color:{ink}">{_e(p)}</p>')
    if spec.get('details'):
        rows = ''.join(
            f'<tr><td style="padding:6px 12px 6px 0;font-size:14px;color:{muted};vertical-align:top">{_e(label)}</td>'
            f'<td style="padding:6px 0;font-size:14px;color:{ink};font-weight:600">{_e(value)}</td></tr>'
            for label, value in spec['details'])
        parts.append(f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:6px 0 18px;border-top:1px solid {look["line"]};'
                     f'border-bottom:1px solid {look["line"]};width:100%">{rows}</table>')
    if button and link:
        parts.append(
            f'<p style="margin:18px 0 8px"><a href="{_e(link)}" style="display:inline-block;background:{color};color:{on_color};'
            f'text-decoration:none;font-weight:600;font-size:16px;padding:12px 22px;border-radius:6px">{_e(button[0])}</a></p>'
            f'<p style="margin:0 0 18px;font-size:13px;color:{muted};word-break:break-all">Or copy this link into your browser:<br>{_e(link)}</p>')
    if spec.get('safety'):
        parts.append(f'<p style="margin:0 0 14px;font-size:14px;color:{muted}">If you did not expect this, do not use any link in this message. Contact us.</p>')
    footer = ''.join(f'<p style="margin:0 0 6px">{_e(x)}</p>' for x in (spec.get('why'), spec.get('help'), spec.get('optional_note')) if x)
    logo = (f'<img src="{_e(look["logo_url"])}" alt="{_e(header)}" height="36" style="display:block;border:0;max-height:36px">'
            if look['logo_url'] else f'<span style="font-size:20px;font-weight:700;color:{on_color}">{_e(header)}</span>')
    small_html = f'<span style="font-size:12px;color:{on_color};opacity:.85">via {_e(small)}</span>' if small else ''
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">
<title>{_e(spec['subject'])}</title>
<style>@media (prefers-color-scheme: dark){{.card{{background:#1C2420 !important}}.page{{background:#101512 !important}}.card p,.card td{{color:#E8EEEA !important}}}}
@media (max-width:620px){{.card{{padding:20px !important}}}}</style></head>
<body style="margin:0;padding:0;background:{look['page']};font-family:{look['font']}" class="page">
<span style="display:none;max-height:0;overflow:hidden;opacity:0">{_e(spec.get('preview', ''))}</span>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{look['page']}" class="page"><tr><td align="center" style="padding:20px 10px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px">
<tr><td style="background:{color};padding:16px 24px;border-radius:8px 8px 0 0">{logo} {small_html}</td></tr>
<tr><td class="card" style="background:{look['card']};padding:28px 24px;border:1px solid {look['line']};border-top:0">
<p style="margin:0 0 16px;font-size:16px;color:{ink};font-weight:600">{_e(spec['greeting'])}</p>
{''.join(parts)}
</td></tr>
<tr><td style="padding:16px 24px;font-size:12px;line-height:1.5;color:{muted}">{footer}</td></tr>
</table></td></tr></table></body></html>"""
    return html, text
