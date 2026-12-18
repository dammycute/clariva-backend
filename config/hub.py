"""Hub mode: serve the exported exam pages (web/.next-hub) from Django itself, so one program on the
school's laptop answers both the pages and the API on a closed Wi-Fi."""
import mimetypes
import re

from django.conf import settings
from django.http import FileResponse, Http404

# The export holds one exam page, built for the placeholder id '_'; it reads the real id from the address.
EXAM_PAGE = re.compile(r'^student/exams/[^/]+/take/?$')
EXAM_DATA = re.compile(r'^student/exams/[^/]+/take/index\.txt$')


def _file(rel: str, root=None):
    root = (root or settings.HUB_WEB_DIR).resolve()
    path = (root / rel).resolve()
    if root not in path.parents and path != root:
        return None                      # '..' tricks never leave the export folder
    if path.is_dir():
        path = path / 'index.html'
    return path if path.is_file() else None


def page(request, rel=''):
    if rel.startswith('hub-media/'):
        # Question pictures from opened packs. Sandboxed, so a picture opened on its own can never run script.
        from apps.hub.unlock import media_dir
        path = _file(rel[len('hub-media/'):], root=media_dir())
        if path is None:
            raise Http404
        response = FileResponse(open(path, 'rb'), content_type=mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
        response['Content-Security-Policy'] = 'sandbox'
        response['X-Content-Type-Options'] = 'nosniff'
        return response
    if EXAM_PAGE.match(rel):
        rel = 'student/exams/_/take/'
    elif EXAM_DATA.match(rel):
        rel = 'student/exams/_/take/index.txt'   # the page's data, fetched when a link opens the exam
    elif rel.rstrip('/') == 'student':
        rel = 'student/exams/'           # the hub has no student home page: the exam list is home
    elif rel == 'student/index.txt':
        rel = 'student/exams/index.txt'
    path = _file(rel)
    if path is None:
        raise Http404
    kind = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    response = FileResponse(open(path, 'rb'), content_type=kind)
    if rel.startswith('_next/static/'):
        response['Cache-Control'] = 'public, max-age=31536000, immutable'   # file names carry a hash
    return response
