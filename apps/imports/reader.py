"""Read an uploaded spreadsheet, a CSV file or pasted rows into plain tables of text.

Nothing in a file is ever run: Excel files are read for their saved values only, and every
cell becomes text. Size, row and column limits keep one upload from tying up the server.
"""
import csv
import io
import zipfile
from datetime import date, datetime, time

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 2000
MAX_COLS = 60
MAX_SHEETS = 12
HEADER_SEARCH_ROWS = 15


class ImportFileError(Exception):
    """A problem with the file, in words a school secretary can act on."""


def _cell(value):
    if value is None:
        return ''
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time(0, 0) else value.isoformat(sep=' ')
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return ' '.join(str(value).split())


def _trim(rows):
    """Drop empty rows at the end and empty columns at the right; keep the grid rectangular."""
    rows = [list(r) for r in rows]
    while rows and not any(c for c in rows[-1]):
        rows.pop()
    width = 0
    for r in rows:
        for i in range(len(r) - 1, -1, -1):
            if r[i]:
                width = max(width, i + 1)
                break
    return [(r + [''] * width)[:width] for r in rows]


def _check_size(data):
    if len(data) > MAX_BYTES:
        raise ImportFileError(f'This file is too big. The most is {MAX_BYTES // (1024 * 1024)} MB. '
                              'Split it into smaller files, or remove pictures and extra sheets.')
    if not data:
        raise ImportFileError('The file is empty.')


def _read_xlsx(data):
    try:
        from openpyxl import load_workbook
    except ImportError:                                     # pragma: no cover
        raise ImportFileError('Excel files cannot be read on this server. Save the file as CSV and try again.')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 60 * 1024 * 1024:
                raise ImportFileError('This Excel file is too large once opened. Split it into smaller files.')
            if any(i.filename.lower().endswith('vbaproject.bin') for i in z.infolist()):
                raise ImportFileError('Files with macros are not accepted. Save a copy as a normal .xlsx or CSV file.')
    except zipfile.BadZipFile:
        raise ImportFileError('This is not a real Excel (.xlsx) file. Open it in Excel and use Save As, '
                              'choosing "Excel Workbook (.xlsx)" or "CSV".')
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ImportFileError('This Excel file could not be opened. Save it again as .xlsx or CSV and retry.')
    sheets = []
    for sheet in book.worksheets[:MAX_SHEETS]:
        if getattr(sheet, 'sheet_state', 'visible') != 'visible':
            continue
        rows = []
        for raw in sheet.iter_rows(values_only=True, max_row=MAX_ROWS + HEADER_SEARCH_ROWS + 1,
                                   max_col=MAX_COLS):
            rows.append([_cell(c) for c in raw])
        rows = _trim(rows)
        if rows:
            sheets.append({'name': str(sheet.title)[:60], 'rows': rows})
    book.close()
    return sheets


def _decode(data):
    for encoding in ('utf-8-sig', 'cp1252'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ImportFileError('The text in this file could not be read. Save it as CSV (UTF-8) and try again.')


def parse_text(text):
    """Rows from CSV or pasted text. The separator is found from the first lines."""
    text = str(text or '').lstrip('﻿')
    if not text.strip():
        raise ImportFileError('There is nothing to read. Paste the rows, or choose a file.')
    sample = '\n'.join(text.splitlines()[:10])
    counts = {sep: sample.count(sep) for sep in ('\t', ',', ';', '|')}
    sep = max(counts, key=counts.get) if any(counts.values()) else ','
    reader = csv.reader(io.StringIO(text), delimiter=sep)
    rows = []
    for raw in reader:
        rows.append([_cell(c) for c in raw[:MAX_COLS]])
        if len(rows) > MAX_ROWS + HEADER_SEARCH_ROWS + 1:
            break
    return _trim(rows)


def read_upload(filename, data):
    """The sheets in an uploaded file: ``[{'name': ..., 'rows': [[...]]}]``."""
    _check_size(data)
    name = str(filename or '').lower()
    if name.endswith('.xlsm') or name.endswith('.xlsb'):
        raise ImportFileError('This type of Excel file is not accepted. Save a copy as .xlsx or CSV.')
    if name.endswith('.xls'):
        raise ImportFileError('This is an old Excel file (.xls). Open it in Excel and use Save As, '
                              'choosing "Excel Workbook (.xlsx)" or "CSV".')
    if name.endswith('.xlsx') or data[:2] == b'PK':
        sheets = _read_xlsx(data)
    else:
        rows = parse_text(_decode(data))
        sheets = [{'name': 'File', 'rows': rows}] if rows else []
    if not sheets:
        raise ImportFileError('No rows were found in this file.')
    for sheet in sheets:
        if len(sheet['rows']) > MAX_ROWS + HEADER_SEARCH_ROWS:
            raise ImportFileError(f'Sheet "{sheet["name"]}" has more than {MAX_ROWS} rows. '
                                  'Split it into smaller files.')
    return sheets


def read_pasted(text):
    rows = parse_text(text)
    if not rows:
        raise ImportFileError('There is nothing to read. Paste the rows, or choose a file.')
    return [{'name': 'Pasted rows', 'rows': rows}]
