"""The import tool's API. Every step works on one ImportRecord of the signed-in school."""
import uuid

from rest_framework import permissions, status, viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from apps.classes.models import Class
from apps.permissions import ADMIN_ROLES

from . import columns, engine, reader, staff, students
from .models import ImportRecord

ALLOWED_CONFIG = ('sheet', 'header_row', 'mapping', 'name_order', 'date_order', 'default_class',
                  'class_decisions', 'add_duplicates', 'sibling_confirmed', 'skip_problem_rows', 'row_fixes')
SHOW_ROWS = 200


def _is_uuid(value):
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


class ImportViewSet(viewsets.ViewSet):
    permission_classes = (permissions.IsAuthenticated,)
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    # -- who may do what ---------------------------------------------------
    def _may_import(self, user, kind):
        """Admins import students and staff; a form teacher imports students into their own class."""
        role = getattr(user, 'role', None)
        if kind == 'students':
            return role in ADMIN_ROLES or role == 'teacher'
        return role in ('school_admin', 'admin_officer', 'principal')

    def _own_classes(self, user):
        if user.role != 'teacher':
            return None
        return set(Class.objects.filter(school=user.school, form_teacher=user).values_list('id', flat=True))

    def _record(self, request, pk):
        school = getattr(request.user, 'school', None)
        if school is None or not _is_uuid(pk):
            raise PermissionDenied('No import was found.')
        record = ImportRecord.objects.filter(pk=pk, school=school).first()
        if record is None or not self._may_import(request.user, record.kind):
            raise PermissionDenied('No import was found.')
        if request.user.role == 'teacher' and record.created_by_id != request.user.id:
            raise PermissionDenied('No import was found.')
        return record

    # -- steps ----------------------------------------------------------------
    def list(self, request):
        school = getattr(request.user, 'school', None)
        if school is None:
            return Response([])
        rows = ImportRecord.objects.filter(school=school).exclude(status__in=('cancelled',))[:20]
        if request.user.role == 'teacher':
            rows = [r for r in rows if r.created_by_id == request.user.id]
        return Response([self._summary(r) for r in rows if self._may_import(request.user, r.kind)])

    def fields(self, request):
        """The columns the tool understands, with plain-words help, for the instructions page."""
        kind = request.query_params.get('kind')
        if kind not in ('students', 'staff'):
            return Response({'error': 'Say whether you are importing students or staff.'}, status=400)
        if not self._may_import(request.user, kind):
            raise PermissionDenied('You cannot import this.')
        return Response({'kind': kind, 'fields': columns.describe_fields(kind),
                         'max_rows': reader.MAX_ROWS, 'max_mb': reader.MAX_BYTES // (1024 * 1024)})

    def create(self, request):
        kind = request.data.get('kind')
        if kind not in ('students', 'staff'):
            return Response({'error': 'Say whether you are importing students or staff.'}, status=400)
        if not self._may_import(request.user, kind):
            raise PermissionDenied('You cannot import this.')
        if getattr(request.user, 'school', None) is None:
            return Response({'error': 'No school is assigned to your account.'}, status=400)
        if kind == 'students' and request.user.role == 'teacher' and not self._own_classes(request.user):
            return Response({'error': 'No class is assigned to you yet. Ask the school admin to set you as '
                                      'the form teacher.'}, status=403)
        try:
            upload = request.FILES.get('file')
            if upload is not None:
                sheets = reader.read_upload(upload.name, upload.read(reader.MAX_BYTES + 1))
                filename = upload.name
            elif request.data.get('sheet_url'):
                sheets, filename = reader.read_google_sheet(request.data.get('sheet_url')), 'Google Sheet'
            else:
                sheets, filename = reader.read_pasted(request.data.get('text')), 'Pasted rows'
        except reader.ImportFileError as error:
            return Response({'error': str(error)}, status=400)
        record = engine.create_record(request.user, kind, sheets, filename)
        return Response(engine.analyze(record), status=status.HTTP_201_CREATED)

    def retrieve(self, request, pk=None):
        record = self._record(request, pk)
        out = self._summary(record)
        if record.status in ('uploaded', 'planned'):
            cfg = record.config or {}
            out['analysis'] = engine.analyze(record, cfg.get('sheet'), cfg.get('header_row'))
            out['config'] = cfg
            if record.status == 'planned':
                out['plan'] = self._plan_view(record.data().get('plan') or {})
        return Response(out)

    def analyze(self, request, pk=None):
        record = self._record(request, pk)
        if record.status != 'uploaded' and record.status != 'planned':
            return Response({'error': 'This import is already saving or finished.'}, status=400)
        try:
            return Response(engine.analyze(record, _int(request.data.get('sheet')), _int(request.data.get('header_row'))))
        except ValueError as error:
            return Response({'error': str(error)}, status=400)

    def plan(self, request, pk=None):
        record = self._record(request, pk)
        if record.status not in ('uploaded', 'planned'):
            return Response({'error': 'This import is already saving or finished.'}, status=400)
        config = {k: request.data.get(k) for k in ALLOWED_CONFIG if k in request.data}
        error = self._check_config(record, config)
        if error:
            return Response({'error': error}, status=400)
        config = {**(record.config or {}), **config}
        try:
            if record.kind == 'students':
                plan = students.build_plan(record, config, self._own_classes(request.user))
            else:
                plan = staff.build_plan(record, config, request.user)
        except ValueError as problem:
            return Response({'error': str(problem)}, status=400)
        headings, _ = engine.sheet_table(record, int(config.get('sheet', 0)), int(config.get('header_row', 0)))
        config['mapping_by_heading'] = engine.mapping_by_heading(headings, config.get('mapping') or {})
        data = record.data()
        data['plan'] = plan
        record.save_data(data)
        record.config = config
        record.status = 'planned'
        record.total = plan['summary']['to_add']
        record.save()
        return Response(self._plan_view(plan))

    def run(self, request, pk=None):
        record = self._record(request, pk)
        if record.status not in ('planned', 'running'):
            return Response({'error': 'Check the file first, then start saving.'}, status=400)
        plan = record.data().get('plan') or {}
        if not plan.get('can_run'):
            return Response({'error': 'This import still needs attention.', 'blockers': plan.get('blockers', [])},
                            status=400)
        size = max(1, min(_int(request.data.get('size')) or 20, 50))
        handler = students if record.kind == 'students' else staff
        return Response(handler.run_chunk(record, size))

    def undo(self, request, pk=None):
        record = self._record(request, pk)
        if record.status not in ('running', 'done'):
            return Response({'error': 'Nothing was saved, so there is nothing to undo.'}, status=400)
        handler = students if record.kind == 'students' else staff
        return Response(handler.undo(record))

    def regenerate(self, request, pk=None):
        """New passwords for the students this import made, for slips that were lost."""
        from apps.accounts.models import User
        from apps.students.logins import regenerate
        record = self._record(request, pk)
        if record.kind != 'students' or record.status not in ('running', 'done'):
            return Response({'error': 'There are no students from this import to make passwords for.'}, status=400)
        ids = [v['id'] for v in (record.results.get('rows') or {}).values() if v['status'] == 'created']
        people = User.objects.filter(pk__in=ids, school=record.school, role='student').select_related('student_profile')
        return Response({'school_code': record.school.subdomain,
                         'logins': regenerate(list(people), include_parents=bool(request.data.get('include_parents', True)))})

    def cancel(self, request, pk=None):
        record = self._record(request, pk)
        if record.status in ('running', 'done'):
            return Response({'error': 'Saving has started. Use Undo instead.'}, status=400)
        record.status = 'cancelled'
        record.save_data({})
        record.save(update_fields=['status', 'payload'])
        return Response({'cancelled': True})

    # -- helpers -----------------------------------------------------------------
    @staticmethod
    def _check_config(record, config):
        fields = set(columns.fields_for(record.kind))
        mapping = config.get('mapping')
        if mapping is not None:
            if not isinstance(mapping, dict) or any(v not in fields and v not in (None, '') for v in mapping.values()):
                return 'The column choices are not valid.'
            config['mapping'] = {str(k): (v or None) for k, v in mapping.items()}
        for key in ('class_decisions', 'row_fixes'):
            if key in config and not isinstance(config[key], dict):
                return 'The choices sent are not valid.'
        for key in ('add_duplicates', 'sibling_confirmed'):
            if key in config and not isinstance(config[key], list):
                return 'The choices sent are not valid.'
        if config.get('date_order') not in (None, '', 'dmy', 'mdy'):
            return 'Choose day first or month first.'
        if config.get('name_order') not in (None, '', 'first_last', 'last_first'):
            return 'Choose which name comes first.'
        if config.get('default_class') and not _is_uuid(config['default_class']):
            return 'Choose a class from your school.'
        if config.get('default_class') and not Class.objects.filter(
                pk=config['default_class'], school=record.school).exists():
            return 'Choose a class from your school.'
        for key in ('sheet', 'header_row'):
            if key in config:
                config[key] = _int(config[key]) or 0
        return None

    @staticmethod
    def _summary(record):
        return {'id': str(record.pk), 'kind': record.kind, 'status': record.status, 'filename': record.filename,
                'total': record.total, 'created': record.created_count, 'failed': record.failed_count,
                'created_at': record.created_at, 'finished_at': record.finished_at}

    @staticmethod
    def _plan_view(plan):
        rows = plan.get('rows') or []
        shown = [r for r in rows if r['status'] != 'add' or r['warnings']][:SHOW_ROWS]
        sample = [r for r in rows if r['status'] == 'add' and not r['warnings']][:15]
        return {**{k: v for k, v in plan.items() if k != 'rows'}, 'attention_rows': shown, 'sample_rows': sample,
                'hidden_attention': max(0, len([r for r in rows if r['status'] != 'add' or r['warnings']]) - SHOW_ROWS)}


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
