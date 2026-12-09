"""Read past questions out of a PDF, without any AI (so it is free, but it only reads what is plainly there).

It works for PDFs that hold real text: numbered questions with options A to E. It cannot understand a
scanned page (a photo of paper). Everything it finds is saved as a DRAFT for a person to check.

What it does:
- finds questions by their numbers (1, 2, 3 ... in order) and options by their letters (A, B, C ...);
- reads an answer key if the PDF has one ("Answers" followed by "1 A  2 C ...");
- cuts out pictures that sit inside a question and keeps the first one as the question's picture;
- if a question's maths or symbols did not copy as text, it keeps a snapshot of that part of the page
  as the picture, so the person checking can see what the paper really says.
"""
import bisect
import re

QUESTION = re.compile(r'^\s*(?:Q(?:uestion)?\.?\s*)?(\d{1,3})\s*[.)]\s*(.*)$', re.I)
OPTION = re.compile(r'^\s*\(?([A-Ea-e])\s*[.)]\s*(.*)$')
SECTION = re.compile(r'^\W*(section|part)\s+[A-Z0-9IVX]+(?![A-Za-z])', re.I)
KEY_HEADING = re.compile(r'^\W*(answers?|answer\s*key|marking\s*scheme)\b', re.I)
KEY_PAIR = re.compile(r'(?<!\d)(\d{1,3})\s*[.:)\-–]?\s*\(?([A-Ea-e])\)?(?![A-Za-z])')
# Characters that show text did not copy properly (zero-width marks, private-use glyphs, "replacement" boxes).
GARBLED = re.compile('[​‌‍﻿�-]')
MIN_PICTURE = 24          # pixels: smaller than this is a bullet or a line, not a picture
MAX_PAGES = 300


class PdfError(Exception):
    """The file cannot be used; the message is safe to show."""


def _lines(doc):
    """Every text line of the document in reading order: (page, top, bottom, text)."""
    out = []
    for number, page in enumerate(doc):
        rows = []
        for block in page.get_text('dict', sort=True)['blocks']:
            for line in block.get('lines', []):
                text = ''.join(span['text'] for span in line['spans']).strip()
                if text:
                    rows.append((number, line['bbox'][1], line['bbox'][3], text))
        out += sorted(rows, key=lambda r: (r[0], round(r[1])))
    return out


def _split(lines):
    """Walk the lines and cut them into questions. Returns (questions, key_text)."""
    questions, current, key, expect = [], None, [], 1
    for page, top, bottom, text in lines:
        if expect is None:                      # inside the answer key: everything is key text
            key.append(text)
            continue
        if KEY_HEADING.match(text) and questions:
            key.append(text)
            expect = None
            continue
        if SECTION.match(text):                 # "SECTION B": what follows is not part of this question
            current = None
            continue
        if current is None and not QUESTION.match(text):
            continue
        q = QUESTION.match(text)
        # A question number must be the next one in order; this stops "2. 5 apples" inside an option
        # from being taken as a new question.
        if q and int(q.group(1)) == expect and (current is None or not current['wants_option_text']):
            current = {'number': expect, 'page': page, 'top': top, 'stem': [q.group(2)], 'options': {},
                       'last': 'stem', 'wants_option_text': False}
            questions.append(current)
            expect += 1
            continue
        if current is None:
            continue
        o = OPTION.match(text)
        letter = o.group(1).upper() if o else None
        due = 'ABCDE'[len(current['options'])] if len(current['options']) < 5 else None
        if o and letter == due:
            current['options'][letter] = [o.group(2)]
            current['last'] = letter
            current['wants_option_text'] = not o.group(2).strip()
            continue
        # a continuation of whatever came last
        if current['last'] == 'stem':
            current['stem'].append(text)
        else:
            current['options'][current['last']].append(text)
            current['wants_option_text'] = False
    return questions, key


def _answers(key_lines):
    found = {}
    for number, letter in KEY_PAIR.findall(' '.join(key_lines)):
        found.setdefault(int(number), letter.upper())
    return found


def _pictures(doc, questions):
    """The first real picture inside each question, as PNG bytes. Also how many pictures there were."""
    import pymupdf
    starts = [(q['page'], q['top']) for q in questions]
    result = {}
    for number, page in enumerate(doc):
        for info in page.get_image_info(xrefs=True):
            x0, y0, x1, y1 = info['bbox']
            if not info.get('xref') or x1 - x0 < MIN_PICTURE or y1 - y0 < MIN_PICTURE:
                continue
            at = bisect.bisect_right(starts, (number, y0)) - 1
            if at < 0:
                continue
            slot = result.setdefault(at, [])
            try:
                pix = pymupdf.Pixmap(doc, info['xref'])
                if pix.colorspace is None or pix.colorspace.n > 3 or pix.alpha:
                    pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                slot.append(pix.tobytes('png'))
            except Exception:
                continue
    return result


def _snapshot(doc, q, nxt):
    """A picture of where a question sits on its page (down to the next question or the page end)."""
    import pymupdf
    page = doc[q['page']]
    bottom = nxt['top'] - 2 if nxt and nxt['page'] == q['page'] else page.rect.height
    clip = pymupdf.Rect(0, max(q['top'] - 4, 0), page.rect.width, max(bottom, q['top'] + 20))
    return page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=clip).tobytes('png')


def read_pdf(data):
    """Turn PDF bytes into a list of questions. Each is a dict with number, text, options, answer,
    figure (PNG bytes or None) and problems (short reasons a person must look). Also returns notes."""
    import pymupdf
    try:
        doc = pymupdf.open(stream=data, filetype='pdf')
    except Exception:
        raise PdfError('This file could not be opened as a PDF.')
    if doc.needs_pass:
        raise PdfError('This PDF is locked with a password.')
    if len(doc) > MAX_PAGES:
        raise PdfError(f'This PDF has {len(doc)} pages. Upload it in parts of up to {MAX_PAGES} pages.')

    raw, key_lines = _split(_lines(doc))
    keep = [q for q in raw if len(q['options']) >= 2]
    notes = {'skipped_no_options': len(raw) - len(keep), 'answer_key': False}
    answers = _answers(key_lines)
    # Trust the key only if it covers a fair share of the questions; otherwise it was probably noise.
    notes['answer_key'] = bool(answers) and len([q for q in keep if q['number'] in answers]) * 2 >= len(keep)
    pictures = _pictures(doc, keep)

    out = []
    for at, q in enumerate(keep):
        text = ' '.join(q['stem']).strip()
        options = {k: ' '.join(v).strip() for k, v in q['options'].items()}
        problems = []
        if not text:
            problems.append('no question text')
        if any(not v for v in options.values()):
            problems.append('an option is empty')
        garbled = bool(GARBLED.search(text + ''.join(options.values()))) or 'no question text' in problems \
            or 'an option is empty' in problems
        picture = (pictures.get(at) or [None])[0]
        if len(pictures.get(at, [])) > 1:
            problems.append(f'{len(pictures[at])} pictures found, only the first is kept')
        if garbled:
            problems.append('maths or symbols did not copy as text, compare with the picture')
            picture = picture or _snapshot(doc, q, keep[at + 1] if at + 1 < len(keep) else None)
        answer = answers.get(q['number'], '') if notes['answer_key'] else ''
        if answer and answer not in options:
            problems.append(f'the key says {answer}, which is not an option')
            answer = ''
        if not answer:
            problems.append('answer not set')
        out.append({'number': q['number'], 'text': text, 'options': options, 'answer': answer,
                    'figure': picture, 'problems': problems})
    return out, notes
