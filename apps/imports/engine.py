"""Steps shared by every import: what is in the file, which row is the heading, which column is which."""
from . import columns
from .models import ImportRecord
from .reader import MAX_ROWS


def create_record(user, kind, sheets, filename=''):
    record = ImportRecord(school=user.school, created_by=user, kind=kind, filename=str(filename)[:255])
    record.save_data({'sheets': sheets})
    record.save()
    return record


def remembered_mapping(school, kind):
    """{normalised heading: field or None} from this school's last finished import of this kind."""
    last = (ImportRecord.objects.filter(school=school, kind=kind, status__in=('done', 'running'))
            .exclude(config={}).order_by('-created_at').first())
    return dict((last.config or {}).get('mapping_by_heading') or {}) if last else {}


def sheet_table(record, sheet_index, header_row):
    """(headings, rows). Each row is ``(row number in the sheet, cells)``; empty rows are left out."""
    sheets = record.data().get('sheets') or []
    if not (0 <= sheet_index < len(sheets)):
        raise ValueError('That sheet does not exist.')
    rows = sheets[sheet_index]['rows']
    if not (0 <= header_row < len(rows)):
        raise ValueError('That heading row does not exist.')
    width = max((len(r) for r in rows), default=0)
    headings = (rows[header_row] + [''] * width)[:width]
    body = []
    for offset, cells in enumerate(rows[header_row + 1:], start=header_row + 2):
        cells = (list(cells) + [''] * width)[:width]
        if any(str(c).strip() for c in cells):
            body.append((offset, cells))
    return headings, body


def analyze(record, sheet_index=None, header_row=None):
    """What is in the upload and our first guess at the headings and columns."""
    sheets = record.data().get('sheets') or []
    if sheet_index is None:
        sheet_index = max(range(len(sheets)), key=lambda i: len(sheets[i]['rows'])) if sheets else 0
    rows = sheets[sheet_index]['rows']
    if header_row is None:
        header_row = columns.guess_header_row(rows, record.kind)
    headings, body = sheet_table(record, sheet_index, header_row)
    guess = columns.guess_mapping(record.kind, headings, [cells for _, cells in body],
                                  remembered_mapping(record.school, record.kind))
    mapping = {str(g['index']): g['field'] for g in guess}
    fields = columns.fields_for(record.kind)
    return {
        'id': str(record.pk),
        'kind': record.kind,
        'filename': record.filename,
        'sheets': [{'index': i, 'name': s['name'], 'rows': len(s['rows'])} for i, s in enumerate(sheets)],
        'sheet': sheet_index,
        'header_row': header_row,
        'first_rows': rows[:max(header_row + 4, 8)],
        'headings': guess,
        'mapping': mapping,
        'row_count': len(body),
        'too_many': len(body) > MAX_ROWS,
        'fields': [{'key': k, **v} for k, v in fields.items()],
        'problems': columns.missing_for(record.kind, mapping),
    }


def cells_by_field(cells, mapping):
    """{field: text} for one row, from the chosen mapping ``{column index: field}``."""
    out = {}
    for index, field in mapping.items():
        if field and int(index) < len(cells):
            value = str(cells[int(index)]).strip()
            if value or field not in out:
                out[field] = value
    return out


def mapping_by_heading(headings, mapping):
    return {columns.norm(h): mapping.get(str(i)) for i, h in enumerate(headings) if columns.norm(h)}
