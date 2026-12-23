"""Hub side API for the exam teacher's screens: open an exam with the exam teacher's code, then watch the room.

Only served in hub mode. Nobody signs in with an account here: typing that code is the proof, and it returns a
pass for that one exam (invigilate.py). The pass is sent in the request body, never in the address.
"""
from django.conf import settings
from django.http import Http404
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from apps.accounts.throttling import AuthAddressThrottle

from .agent import SyncBusy, status as sync_status, sync_all
from .client import CloudError
from .health import health
from .invigilate import exam_list, free_device, give_new_pin, make_pass, pass_exam, room
from .roomtools import RoomToolError, close_exam, extend_time
from .unlock import UnlockError, unlock_exam
from .usbfile import FileError, make_file

NO_PASS = 'Type your code again to open the invigilator screen.'


class HubLocal(APIView):
    authentication_classes = ()
    permission_classes = (AllowAny,)
    throttle_classes = (AnonRateThrottle,)

    def initial(self, request, *args, **kwargs):
        if not getattr(settings, 'HUB_MODE', False):
            raise Http404
        super().initial(request, *args, **kwargs)

    def exam_from_pass(self, request, exam_id):
        """The exam the request's pass is for, if it is this one."""
        from .local import current_packs
        found = pass_exam(request.data.get('pass'))
        if not found or found != str(exam_id):
            return None
        # A pass outlives nothing: the exam must still be on this hub and open (a pass kept by the browser from
        # another hub, or from before the hub was reset, is asked for again instead of failing).
        return found if current_packs().filter(exam_id=exam_id, unlocked_at__isnull=False).exists() else None


class LocalExamsView(HubLocal):
    """GET: the exams on this hub, open or locked."""

    def get(self, request):
        return Response({'exams': exam_list()})


class LocalUnlockView(HubLocal):
    """POST {teacher}: open the exam (or, when open, just check the code). Returns the pass."""
    throttle_classes = (AuthAddressThrottle,)

    def post(self, request, exam_id):
        try:
            # The device is the connection's own address (never a forwarded-for header): wrong codes from a student's
            # phone block that phone only, not the exam teacher at the laptop.
            pack = unlock_exam(exam_id, str(request.data.get('teacher') or ''),
                               clock_ok=request.data.get('clock_ok') is True,
                               device=request.META.get('REMOTE_ADDR', ''))
        except UnlockError as exc:
            return Response({'detail': str(exc), 'code': exc.code}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'pass': make_pass(pack.exam_id), 'exam_id': str(pack.exam_id), 'title': pack.title})


class LocalRoomView(HubLocal):
    """POST {pass}: who is signed in, writing and done. POST rather than GET so the pass is not in the address."""

    def post(self, request, exam_id):
        if not self.exam_from_pass(request, exam_id):
            return Response({'detail': NO_PASS, 'code': 'no_pass'}, status=status.HTTP_403_FORBIDDEN)
        return Response(room(exam_id))


class LocalFreeDeviceView(HubLocal):
    """POST {pass, student}: free a student's account from a device that stopped working."""

    def post(self, request, exam_id):
        if not self.exam_from_pass(request, exam_id):
            return Response({'detail': NO_PASS, 'code': 'no_pass'}, status=status.HTTP_403_FORBIDDEN)
        if not free_device(exam_id, request.data.get('student')):
            return Response({'detail': 'That student is not in this exam.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'freed': True})


class LocalNewPinView(HubLocal):
    """POST {pass, student}: a new exam PIN for a student who lost their slip. Shown once; the old PIN stops."""

    def post(self, request, exam_id):
        if not self.exam_from_pass(request, exam_id):
            return Response({'detail': NO_PASS, 'code': 'no_pass'}, status=status.HTTP_403_FORBIDDEN)
        pin = give_new_pin(exam_id, request.data.get('student'))
        if pin is None:
            return Response({'detail': 'That student is not in this exam.'}, status=status.HTTP_404_NOT_FOUND)
        return Response({'pin': pin})


class LocalExtendTimeView(HubLocal):
    """POST {pass, minutes, reason, student?}: more time for the whole room, or for one student who is writing now."""

    def post(self, request, exam_id):
        if not self.exam_from_pass(request, exam_id):
            return Response({'detail': NO_PASS, 'code': 'no_pass'}, status=status.HTTP_403_FORBIDDEN)
        try:
            return Response(extend_time(exam_id, request.data.get('minutes'), request.data.get('reason'),
                                        request.data.get('student')))
        except RoomToolError as exc:
            return Response({'detail': str(exc), 'code': exc.code}, status=exc.status)


class LocalCloseExamView(HubLocal):
    """POST {pass}: close the exam. Every attempt still open is submitted; nobody can start or reopen it."""

    def post(self, request, exam_id):
        if not self.exam_from_pass(request, exam_id):
            return Response({'detail': NO_PASS, 'code': 'no_pass'}, status=status.HTTP_403_FORBIDDEN)
        return Response(close_exam(exam_id))


class LocalAddressesView(HubLocal):
    """GET: what goes on the room sign: the addresses students type, the Wi-Fi name, and whether the firewall
    lets them in. Anyone on the hub's Wi-Fi already knows these."""

    def get(self, request):
        from .network import addresses, firewall_allowed, wifi_name
        port = request.get_port()
        return Response({'addresses': [f'http://{a}' + ('' if port in ('80', 80) else f':{port}') for a in addresses()],
                         'wifi': wifi_name(), 'firewall_allowed': firewall_allowed()})


LOOPBACK = {'127.0.0.1', '::1', '::ffff:127.0.0.1'}


def on_this_laptop(request) -> bool:
    """True for a request made on the hub laptop itself. The hub serves the Wi-Fi directly (no proxy), so the
    connection's own address is the truth; forwarded-for headers are never read here."""
    return request.META.get('REMOTE_ADDR', '') in LOOPBACK


def laptop_only(request, message):
    """None when the request is from the hub laptop itself, else the 403 answer that says where to do it."""
    if on_this_laptop(request):
        return None
    return Response({'detail': message}, status=status.HTTP_403_FORBIDDEN)


class LocalPairView(HubLocal):
    """Pair this hub with the school, from a page on the hub laptop (no command needed).
    GET: whether it is paired, and the Clarriva address. POST {code, cloud}: pair. A hub app built for one Clarriva
    server (HUB_CLOUD_URL) pairs only with that server; `cloud` is read only where none is set.
    Only from the laptop itself: anyone on the exam Wi-Fi can reach the hub, students included."""
    throttle_classes = (AuthAddressThrottle,)

    def get(self, request):
        from .client import identity
        me = identity()
        return Response({'paired': bool(me), 'school': me.school_name if me else '',
                         'cloud_url': me.cloud_url if me else getattr(settings, 'HUB_CLOUD_URL', ''),
                         'on_this_laptop': on_this_laptop(request)})

    def post(self, request):
        from urllib.parse import urlsplit

        from .client import call, pair
        denied = laptop_only(request, 'Pair the hub on the hub laptop itself, at http://localhost.')
        if denied:
            return denied
        code = str(request.data.get('code') or '').strip().upper()
        cloud = str(getattr(settings, 'HUB_CLOUD_URL', '') or request.data.get('cloud') or '').strip().rstrip('/')
        if cloud.endswith('/api'):
            cloud = cloud[:-4]                                    # the address shown in Clarriva may end in /api
        parts = urlsplit(cloud)
        if not code:
            return Response({'detail': 'Type the pairing code from Clarriva.'}, status=status.HTTP_400_BAD_REQUEST)
        if parts.scheme not in ('http', 'https') or not parts.netloc:
            return Response({'detail': 'Type Clarriva\'s address, such as https://api.example.com.'},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            me = pair(cloud, code)
            check = call('GET', '/api/hub/whoami/')
        except CloudError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'school': me.school_name, 'hub_name': check.get('hub_name', '')})


def for_device(data, request):
    """What this device may see of the sync status. Student and exam names only go to the laptop: a phone on the
    exam Wi-Fi gets the counts."""
    if on_this_laptop(request):
        return data
    data = dict(data)
    data['needs_attention'] = []
    for key in ('last_summary', 'summary'):
        if isinstance(data.get(key), dict):
            summary = dict(data[key])
            if 'refused' in summary:
                summary['refused_count'], summary['refused'] = len(summary['refused']), []
            data[key] = summary
    return data


class LocalUnpairView(HubLocal):
    """POST {anyway?}: forget the school, so this laptop can be paired again (a wrong school, or a new start).
    Only from the laptop itself. Results still waiting need a second yes; nothing is deleted from the laptop."""
    throttle_classes = (AuthAddressThrottle,)

    def post(self, request):
        from .chain import record
        from .client import identity
        from .models import HubIdentity, HubSyncState
        from .outbox import outbox
        denied = laptop_only(request, 'Unpair the hub on the hub laptop itself, at http://localhost.')
        if denied:
            return denied
        me = identity()
        if me is None:
            return Response({'detail': 'This laptop is not paired.'}, status=status.HTTP_400_BAD_REQUEST)
        waiting = len(outbox())
        if waiting and request.data.get('anyway') is not True:
            return Response({'detail': f'{waiting} finished result(s) have not reached Clarriva yet. Sync first, or '
                                       'save the results file. They stay on this laptop, but they can only be sent '
                                       'to the school this hub was paired with.',
                             'code': 'results_waiting', 'waiting': waiting}, status=status.HTTP_409_CONFLICT)
        record('unpaired', school=me.school_name, results_waiting=waiting)
        HubIdentity.objects.all().delete()
        HubSyncState.objects.update(last_error='', last_summary={}, last_ok_at=None, clock_skew_seconds=None,
                                    clock_checked_at=None)   # log_sent_seq stays: the next school must not get this school's log
        return Response({'unpaired': True})


class LocalResultHandledView(HubLocal):
    """POST {session_id}: the exam teacher says a refused result has been dealt with outside Clarriva. It stops
    being sent again; the attempt stays in the USB results file. Only from the laptop itself."""
    throttle_classes = (AuthAddressThrottle,)

    def post(self, request):
        from django.utils import timezone

        from .chain import record
        from .models import HubResultSent
        from .outbox import needing_attention
        denied = laptop_only(request, 'Do this on the hub laptop itself.')
        if denied:
            return denied
        wanted = str(request.data.get('session_id') or '')
        if wanted not in {row['session_id'] for row in needing_attention()}:
            return Response({'detail': 'That result is not waiting for attention.'}, status=status.HTTP_404_NOT_FOUND)
        HubResultSent.objects.filter(session_id=wanted).update(handled_at=timezone.now())
        record('result_handled', session_id=wanted)
        return Response({'handled': True})


class LocalSyncView(HubLocal):
    """GET: how the hub stands with Clarriva. POST: sync now (send results, then update exams).

    Anyone on the hub's Wi-Fi may press it: it only sends the hub's results and fetches its exams, both of which
    happen by themselves every few minutes anyway. One sync runs at a time."""

    def get(self, request):
        return Response(for_device(sync_status(), request))

    def post(self, request):
        try:
            summary = sync_all()
        except SyncBusy:
            return Response({'detail': 'A sync is already running. Wait a moment.'}, status=status.HTTP_409_CONFLICT)
        except CloudError as exc:
            # Only the message: the screen reloads the status itself.
            return Response({'detail': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(for_device({'summary': summary, **sync_status()}, request))


class LocalResultsFileView(HubLocal):
    """POST: every finished attempt on this hub in one locked file, to carry to Clarriva on a flash drive.
    Only Clarriva can open it, but it holds every student's answers, so only the laptop itself may make one: a
    phone on the exam Wi-Fi gets nothing."""

    def post(self, request):
        denied = laptop_only(request, 'Save the results file on the hub laptop itself.')
        if denied:
            return denied
        try:
            name, text, attempts = make_file()
        except FileError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'filename': name, 'content': text, 'attempts': attempts})


class LocalHealthView(HubLocal):
    """GET: the health page. Only on the laptop itself: it shows disk space and the hub's inner state."""

    def get(self, request):
        denied = laptop_only(request, 'Open the health page on the hub laptop itself.')
        return denied or Response(health())
