"""Cloud side of Hub Lite pairing.

A school admin adds a hub and gets a one-time pairing code (shown once). The laptop sends that code with its
new public key to `pair`; from then on it signs every request (authentication.py).
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import mixins, serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from apps.mixins import SchoolFilterMixin
from apps.permissions import ADMIN_ROLES

from .authentication import HubSignatureAuthentication, IsPairedHub
from .models import Hub
from apps.exams.models import Exam
from apps.exams.views import GRADED_COMPONENTS
from apps.permissions import RoleWritePermission
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated

from .models import ExamPin, ExamUnlockCodes, OfflineBatch
from .unlock import principal_holders, set_officer
from .usbfile import FileError, open_file, results_key
from .packs import (PackError, current_pack, eligible_students, exams_for_hub, locked_pack,
                    school_may_download)
from .pins import is_offline, make_pins
from .signing import PAIRING_HOURS, code_hash, new_pairing_code, valid_public_key

BAD_CODE = 'That pairing code is not valid or has expired. Make a new one on the school dashboard.'


class HubPairThrottle(SimpleRateThrottle):
    """Pairing codes from one address. A school pairs a laptop or two; guessing needs many tries."""
    scope = 'hub_pair'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class HubTimeThrottle(SimpleRateThrottle):
    """The open time check, from one address (a room of laptops shares one)."""
    scope = 'hub_time'

    def get_cache_key(self, request, view):
        return self.cache_format % {'scope': self.scope, 'ident': self.get_ident(request)}


class HubCallThrottle(SimpleRateThrottle):
    """Requests from one paired hub."""
    scope = 'hub'

    def get_cache_key(self, request, view):
        hub = request.auth if isinstance(request.auth, Hub) else None
        return self.cache_format % {'scope': self.scope, 'ident': hub.pk if hub else self.get_ident(request)}


class HubSerializer(serializers.ModelSerializer):
    status = serializers.CharField(read_only=True)

    class Meta:
        model = Hub
        fields = ('id', 'name', 'status', 'created_at', 'pairing_expires_at', 'paired_at', 'last_seen_at',
                  'revoked_at')
        read_only_fields = tuple(f for f in fields if f != 'name')


def _issue_code(hub):
    """Give the hub a fresh code and return it. Only its hash is kept."""
    code = new_pairing_code()
    hub.pairing_code_hash = code_hash(code)
    hub.pairing_expires_at = timezone.now() + timedelta(hours=PAIRING_HOURS)
    hub.save(update_fields=['pairing_code_hash', 'pairing_expires_at'])
    return code


class HubViewSet(SchoolFilterMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                 viewsets.GenericViewSet):
    """The school's hubs. Only admins see or change them."""
    queryset = Hub.objects.all()
    serializer_class = HubSerializer
    read_roles = ADMIN_ROLES
    write_roles = ADMIN_ROLES

    def perform_create(self, serializer):
        instance = super().perform_create(serializer)
        Hub.objects.filter(pk=instance.pk).update(created_by=self.request.user)
        return instance

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        hub = self.perform_create(serializer)
        code = _issue_code(hub)
        return Response({**HubSerializer(hub).data, 'pairing_code': code}, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def new_code(self, request, pk=None):
        """A new pairing code for a hub that has not paired yet (the old one stops working)."""
        hub = self.get_object()
        if hub.status in (Hub.PAIRED, Hub.REVOKED):
            return Response({'detail': 'This hub is already paired or switched off. Add a new hub instead.'},
                            status=status.HTTP_400_BAD_REQUEST)
        code = _issue_code(hub)
        return Response({**HubSerializer(hub).data, 'pairing_code': code})

    @action(detail=True, methods=['post'])
    def unpair(self, request, pk=None):
        """Take a paired laptop off this hub. Its key is forgotten, so every call it signs is refused from now on, and
        the hub gets a new pairing code so the same laptop (or another) can be paired again."""
        hub = self.get_object()
        if hub.status != Hub.PAIRED:
            return Response({'detail': 'Only a paired hub can be unpaired.'}, status=status.HTTP_400_BAD_REQUEST)
        hub.public_key, hub.paired_at = '', None
        hub.save(update_fields=['public_key', 'paired_at'])
        return Response({**HubSerializer(hub).data, 'pairing_code': _issue_code(hub)})

    @action(detail=True, methods=['post'])
    def revoke(self, request, pk=None):
        """Switch a hub off for good: it can no longer download packs or send results."""
        hub = self.get_object()
        if not hub.revoked_at:
            hub.revoked_at = timezone.now()
            hub.pairing_code_hash = ''
            hub.save(update_fields=['revoked_at', 'pairing_code_hash'])
        return Response(HubSerializer(hub).data)


class OfflineBatchSerializer(serializers.ModelSerializer):
    class Meta:
        model = OfflineBatch
        fields = ('id', 'term', 'academic_year', 'component', 'created_at')
        read_only_fields = ('id', 'created_at')

    def validate_component(self, value):
        if value not in ('',) + GRADED_COMPONENTS:
            raise serializers.ValidationError('Choose Test 1, Test 2, Assignment, Exam or none.')
        return value

    def validate(self, attrs):
        school = self.context['request'].user.school
        if OfflineBatch.objects.filter(school=school, term=attrs['term'], academic_year=attrs['academic_year'],
                                       component=attrs.get('component', '')).exists():
            raise serializers.ValidationError('That batch is already offline.')
        return attrs


class OfflineBatchViewSet(SchoolFilterMixin, mixins.ListModelMixin, mixins.CreateModelMixin,
                          mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """Batches of exams sat on the school's hub. Adding one takes its exams offline; removing it brings them back."""
    queryset = OfflineBatch.objects.all()
    serializer_class = OfflineBatchSerializer
    read_roles = ADMIN_ROLES
    write_roles = ADMIN_ROLES

    def perform_create(self, serializer):
        instance = super().perform_create(serializer)
        OfflineBatch.objects.filter(pk=instance.pk).update(created_by=self.request.user)
        return instance


OPEN_ON_HUB = ('This exam is already open on the hub, so new slips printed here would not reach it. For a lost '
               'slip, the exam teacher gives a new PIN on the hub\'s invigilator screen.')


def open_on_hub(exam) -> bool:
    """A hub has reported this exam opened (its record reached Clarriva)."""
    from .models import HubLogReceived
    return HubLogReceived.objects.filter(exam_id=exam.pk, kind='exam_opened', hub__school_id=exam.school_id).exists()


class ExamSlipsView(APIView):
    """Exam slips for one offline exam: how many students have a PIN (GET), and new PINs to print (POST).

    PINs are shown once. POST makes PINs for students who have none; with `replace` every student gets a new one
    and the old ones stop working (a hub that already holds this exam keeps the old ones until it syncs again).
    Once a hub has opened the exam it keeps its PINs, so new ones are refused here: a student who lost their slip
    gets a new PIN on the hub's invigilator screen.
    """
    permission_classes = (IsAuthenticated, RoleWritePermission)
    read_roles = ADMIN_ROLES
    write_roles = ADMIN_ROLES

    def _exam(self, request, exam_id):
        exam = Exam.objects.filter(pk=exam_id, school_id=request.user.school_id).first()
        if exam is None:
            raise NotFound('Exam not found.')
        return exam

    def get(self, request, exam_id):
        exam = self._exam(request, exam_id)
        students = eligible_students(exam)
        have = set(ExamPin.objects.filter(exam=exam).values_list('student_id', flat=True))
        return Response({'offline': is_offline(exam), 'students': len(students),
                         'with_pin': sum(1 for s in students if s.pk in have), 'open_on_hub': open_on_hub(exam)})

    def post(self, request, exam_id):
        exam = self._exam(request, exam_id)
        if not is_offline(exam):
            return Response({'detail': "This exam is not in an offline batch. Take its batch offline first."},
                            status=status.HTTP_400_BAD_REQUEST)
        if request.data.get('replace') and open_on_hub(exam):
            return Response({'detail': OPEN_ON_HUB}, status=status.HTTP_409_CONFLICT)
        made = make_pins(exam, eligible_students(exam), replace=bool(request.data.get('replace')))
        when = exam.start_time.isoformat() if exam.start_time else None
        return Response({'exam': exam.title, 'starts': when, 'school_code': request.user.school.subdomain, 'slips': [
            {'name': s.get_full_name() or s.username, 'admission_no': s.student_profile.admission_no or '',
             'class': s.student_profile.class_group.name if s.student_profile.class_group else '', 'pin': pin}
            for s, pin in made]})


class ExamFlagsView(APIView):
    """GET: warnings about an exam sat on a hub (flags.py), for school admins. They never change results."""
    permission_classes = (IsAuthenticated, RoleWritePermission)
    read_roles = ADMIN_ROLES
    write_roles = ADMIN_ROLES

    def get(self, request, exam_id):
        from .flags import exam_flags
        exam = Exam.objects.filter(pk=exam_id, school_id=request.user.school_id).first()
        if exam is None:
            raise NotFound('Exam not found.')
        return Response({'flags': exam_flags(exam)})


class InstallerView(APIView):
    """GET: the hub installer's version, size and SHA-256, and a link that works for a few minutes. Admins only."""
    permission_classes = (IsAuthenticated, RoleWritePermission)
    read_roles = ADMIN_ROLES
    write_roles = ADMIN_ROLES

    def get(self, request):
        from .installer import MESSAGES, installer_status
        offer, reason = installer_status()
        if offer is None:
            return Response({'detail': MESSAGES.get(reason, MESSAGES['hub_laptop']), 'reason': reason}, status=404)
        return Response(offer)


class ExamReopenView(APIView):
    """POST: ask for an exam that was closed on a hub to be opened again. The hub does it at its next sync.
    Students the close already handed in stay handed in. One request for each close the hub has reported."""
    permission_classes = (IsAuthenticated, RoleWritePermission)
    read_roles = ADMIN_ROLES
    write_roles = ADMIN_ROLES

    def post(self, request, exam_id):
        from .flags import closes_and_reopens
        from .models import HubExamReopen
        exam = Exam.objects.filter(pk=exam_id, school_id=request.user.school_id).first()
        if exam is None:
            raise NotFound('Exam not found.')
        closes, reopens = closes_and_reopens(exam)
        if closes <= reopens:
            return Response({'detail': 'Clarriva has not been told that this exam was closed on a hub, or a reopen '
                                       'was already asked for. Sync the hub, then try again.'},
                            status=status.HTTP_409_CONFLICT)
        HubExamReopen.objects.create(exam_id=exam.pk, requested_by=request.user)
        return Response({'reopen_requested': True})


class ExamOfficerView(APIView):
    """The teacher who holds an offline exam's second code (the principal holds the first).

    GET: who it is. PUT {officer: user id}: pick a teacher of the school. Picking someone new gives them a new code
    and the old one stops working at the hub's next sync.
    """
    permission_classes = (IsAuthenticated, RoleWritePermission)
    read_roles = ADMIN_ROLES
    write_roles = ADMIN_ROLES

    def _exam(self, request, exam_id):
        exam = Exam.objects.filter(pk=exam_id, school_id=request.user.school_id).first()
        if exam is None:
            raise NotFound('Exam not found.')
        return exam

    def _reply(self, exam):
        codes = ExamUnlockCodes.objects.filter(exam=exam).select_related('officer').first()
        officer = codes.officer if codes else None
        return Response({'offline': is_offline(exam),
                         'officer': {'id': str(officer.pk), 'name': officer.get_full_name() or officer.username}
                         if officer else None,
                         'principals': [u.get_full_name() or u.username for u in principal_holders(exam.school)]})

    def get(self, request, exam_id):
        return self._reply(self._exam(request, exam_id))

    def put(self, request, exam_id):
        from apps.accounts.models import User
        exam = self._exam(request, exam_id)
        if not is_offline(exam):
            return Response({'detail': 'This exam is not in an offline batch.'}, status=status.HTTP_400_BAD_REQUEST)
        officer = User.objects.filter(pk=request.data.get('officer'), school_id=exam.school_id, is_active=True,
                                      role='teacher').first() if _uuid(request.data.get('officer')) else None
        if officer is None:
            return Response({'detail': 'Choose a teacher of your school.'}, status=status.HTTP_400_BAD_REQUEST)
        set_officer(exam, officer)
        return self._reply(exam)


def _uuid(value) -> bool:
    import uuid
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


class MyUnlockCodesView(APIView):
    """The unlock codes this person holds: as the principal (or the admin of a school with no principal), or as
    the teacher picked for an exam. Only for exams that a hub still holds (published, not over)."""
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        user = request.user
        if not user.school_id or user.role not in ('principal', 'school_admin', 'teacher'):
            return Response({'codes': []})
        school = user.school
        holds_principal = user.role != 'teacher' and any(u.pk == user.pk for u in principal_holders(school))
        rows = []
        for exam in exams_for_hub(school).select_related('hub_codes', 'hub_codes__officer'):
            codes = getattr(exam, 'hub_codes', None)
            if codes is None or codes.officer is None:
                continue
            base = {'exam_id': str(exam.id), 'title': exam.title,
                    'start_time': exam.start_time.isoformat() if exam.start_time else None}
            if holds_principal:
                rows.append({**base, 'as': 'principal', 'code': codes.principal_code})
            if codes.officer_id == user.pk:
                rows.append({**base, 'as': 'exam teacher', 'code': codes.officer_code})
        return Response({'codes': rows})


class PairView(APIView):
    """The laptop trades the one-time code for a place: its public key is stored against the hub."""
    authentication_classes = ()
    permission_classes = (AllowAny,)
    throttle_classes = (HubPairThrottle,)

    def post(self, request):
        code = str(request.data.get('code') or '')
        public_key = str(request.data.get('public_key') or '')
        if not valid_public_key(public_key):
            return Response({'detail': 'The hub sent a broken key. Update the hub app and try again.'},
                            status=status.HTTP_400_BAD_REQUEST)
        hashed = code_hash(code)
        if not hashed:
            return Response({'detail': BAD_CODE}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            hub = (Hub.objects.select_for_update().select_related('school')
                   .filter(pairing_code_hash=hashed).first())
            if hub is None or hub.status != Hub.WAITING or hub.school.status == 'suspended':
                return Response({'detail': BAD_CODE}, status=status.HTTP_400_BAD_REQUEST)
            hub.public_key = public_key
            hub.paired_at = timezone.now()
            hub.pairing_code_hash = ''               # single use
            hub.save(update_fields=['public_key', 'paired_at', 'pairing_code_hash'])
        school = hub.school
        return Response({'hub_id': str(hub.pk), 'hub_name': hub.name, 'results_key': results_key(hub),
                         'school': {'id': str(school.pk), 'name': school.name, 'subdomain': school.subdomain}})


class HubOnly(APIView):
    authentication_classes = (HubSignatureAuthentication,)
    permission_classes = (IsPairedHub,)
    throttle_classes = (HubCallThrottle,)

    def paid_or_refuse(self, school):
        if school_may_download(school):
            return None
        return Response({'detail': 'The school has not paid for Clarriva. Exams cannot be downloaded to the hub '
                                   'until it is paid.', 'code': 'billing'}, status=status.HTTP_402_PAYMENT_REQUIRED)


class PackListView(HubOnly):
    """The exams this hub should hold, each with its current version. Nothing secret: no questions."""

    def get(self, request):
        school = request.auth.school
        refused = self.paid_or_refuse(school)
        if refused:
            return refused
        packs = []
        from collections import Counter
        from .models import HubExamReopen
        reopened = Counter(str(e) for e in HubExamReopen.objects.filter(exam_id__in=exams_for_hub(school).values('id'))
                           .values_list('exam_id', flat=True))
        for exam in exams_for_hub(school):
            pack, manifest = current_pack(exam)
            packs.append({'exam_id': str(exam.id), 'title': exam.title, 'version': pack.version,
                          'content_hash': pack.content_hash, 'min_engine': manifest['min_engine'],
                          'start_time': manifest['exam']['start_time'], 'end_time': manifest['exam']['end_time'],
                          'reopened': reopened.get(str(exam.id), 0)})
        return Response({'packs': packs, 'server_time': timezone.now().isoformat()})


class PackDownloadView(HubOnly):
    """One exam's current pack, locked. Only for an exam of the hub's own school that a hub should hold."""

    def get(self, request, exam_id):
        school = request.auth.school
        refused = self.paid_or_refuse(school)
        if refused:
            return refused
        exam = exams_for_hub(school).filter(pk=exam_id).first()
        if exam is None:
            return Response({'detail': 'This exam is not available to the hub.'}, status=status.HTTP_404_NOT_FOUND)
        pack, manifest = current_pack(exam)
        try:
            return Response(locked_pack(pack, manifest))
        except PackError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)


class TimeView(APIView):
    """What time Clarriva thinks it is. Open on purpose.

    A hub whose own clock is more than five minutes off has every signed call refused, so it could never ask a signed
    call how wrong it is. The time is not a secret (every reply carries it in its Date header), and the endpoint
    returns nothing else. Throttled by address."""
    authentication_classes = ()
    permission_classes = (AllowAny,)
    throttle_classes = (HubTimeThrottle,)

    def get(self, request):
        return Response({'server_time': timezone.now().isoformat()})


class WhoAmIView(APIView):
    """A signed check the hub runs after pairing and before each sync."""
    authentication_classes = (HubSignatureAuthentication,)
    permission_classes = (IsPairedHub,)
    throttle_classes = (HubCallThrottle,)

    def get(self, request):
        hub = request.auth
        return Response({'hub_id': str(hub.pk), 'hub_name': hub.name, 'school_id': str(hub.school_id),
                         'school_name': hub.school.name, 'server_time': timezone.now().isoformat(),
                         'results_key': results_key(hub)})


class ResultsUploadView(HubOnly):
    """POST {hub_time, results: [...]}: attempts sat on the hub. Each is checked, marked and kept on its own
    (results.py). Accepted even when the school's payment has lapsed: the answers are the school's, and seeing
    results in Clarriva is gated as usual."""
    MAX_PER_CALL = 200

    def post(self, request):
        from django.utils.dateparse import parse_datetime
        from .results import receive

        hub = request.auth
        records = request.data.get('results')
        if not isinstance(records, list) or len(records) > self.MAX_PER_CALL:
            return Response({'detail': f'Send a list of at most {self.MAX_PER_CALL} attempts.'},
                            status=status.HTTP_400_BAD_REQUEST)
        now = timezone.now()
        hub_time = parse_datetime(str(request.data.get('hub_time') or ''))
        skew = round((hub_time - now).total_seconds()) if hub_time else None
        replies = receive(hub, records)
        hub.last_results_at, hub.clock_skew_seconds = now, skew
        hub.save(update_fields=['last_results_at', 'clock_skew_seconds'])
        return Response({'results': replies, 'clock_skew_seconds': skew, 'server_time': now.isoformat(),
                         'results_key': results_key(hub)})


class LogUploadView(HubOnly):
    """POST {entries: [...]}: the hub's tamper record (chain.py). Returns the highest entry number taken, so the
    hub knows what not to send again. Entries that do not join on are kept as warnings, never refused."""

    def post(self, request):
        from .chain import MAX_PER_CALL, receive_log

        items = request.data.get('entries')
        if not isinstance(items, list) or len(items) > MAX_PER_CALL:
            return Response({'detail': f'Send a list of at most {MAX_PER_CALL} entries.'},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response({'through': receive_log(request.auth, items)})


class ResultsFileView(APIView):
    """POST {file: the file's text}: a school admin uploads a results file saved on one of the school's hubs
    (usbfile.py). Each attempt goes through the same checks as a sync, so uploading twice, or after a sync, is
    harmless."""
    permission_classes = (IsAuthenticated, RoleWritePermission)
    read_roles = ADMIN_ROLES
    write_roles = ADMIN_ROLES

    def post(self, request):
        from apps.accounts.models import User
        from .chain import receive_log
        from .results import receive

        try:
            hub, records, made_at, log = open_file(request.data.get('file'), request.user.school)
        except FileError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        replies = receive(hub, records, via='file')
        receive_log(hub, log, via='file')
        by_id = {str(r.get('session_id')): r for r in records if isinstance(r, dict)}
        refused = [r for r in replies if r['outcome'] == 'refused']
        names = {str(u.pk): u.get_full_name() or u.username for u in User.objects.filter(
            school=request.user.school, pk__in=[by_id.get(r['session_id'], {}).get('student_id') for r in refused
                                                if _is_uuid(by_id.get(r['session_id'], {}).get('student_id'))])}
        titles = dict(Exam.objects.filter(school=request.user.school).values_list('id', 'title'))
        titles = {str(k): v for k, v in titles.items()}
        return Response({
            'hub': hub.name, 'made_at': made_at, 'attempts': len(records),
            'saved': sum(r['outcome'] == 'saved' for r in replies),
            'already_there': sum(r['outcome'] == 'already_there' for r in replies),
            'refused': [{'student': names.get(str(by_id.get(r['session_id'], {}).get('student_id')), 'A student'),
                         'exam': titles.get(str(by_id.get(r['session_id'], {}).get('exam_id')), 'an exam'),
                         'reason': r['reason']} for r in refused],
        })


def _is_uuid(value) -> bool:
    import uuid
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False
