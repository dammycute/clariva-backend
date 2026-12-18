"""Hub side API for the exam teacher's screens: open an exam with the two codes, then watch the room.

Only served in hub mode. Nobody signs in with an account here: typing both codes is the proof, and it returns a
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
from .invigilate import exam_list, free_device, give_new_pin, make_pass, pass_exam, room
from .unlock import UnlockError, unlock_exam
from .usbfile import FileError, make_file

NO_PASS = 'Type both codes again to open the invigilator screen.'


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
        found = pass_exam(request.data.get('pass'))
        return found if found and found == str(exam_id) else None


class LocalExamsView(HubLocal):
    """GET: the exams on this hub, open or locked."""

    def get(self, request):
        return Response({'exams': exam_list()})


class LocalUnlockView(HubLocal):
    """POST {principal, teacher}: open the exam (or, when open, just check the codes). Returns the pass."""
    throttle_classes = (AuthAddressThrottle,)

    def post(self, request, exam_id):
        try:
            pack = unlock_exam(exam_id, str(request.data.get('principal') or ''),
                               str(request.data.get('teacher') or ''), clock_ok=request.data.get('clock_ok') is True)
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


class LocalAddressesView(HubLocal):
    """GET: what goes on the room sign: the addresses students type, the Wi-Fi name, and whether the firewall
    lets them in. Anyone on the hub's Wi-Fi already knows these."""

    def get(self, request):
        from .network import addresses, firewall_allowed, wifi_name
        port = request.get_port()
        return Response({'addresses': [f'http://{a}' + ('' if port in ('80', 80) else f':{port}') for a in addresses()],
                         'wifi': wifi_name(), 'firewall_allowed': firewall_allowed()})


class LocalSyncView(HubLocal):
    """GET: how the hub stands with Clarriva. POST: sync now (send results, then update exams).

    Anyone on the hub's Wi-Fi may press it: it only sends the hub's results and fetches its exams, both of which
    happen by themselves every few minutes anyway. One sync runs at a time."""

    def get(self, request):
        return Response(sync_status())

    def post(self, request):
        try:
            summary = sync_all()
        except SyncBusy:
            return Response({'detail': 'A sync is already running. Wait a moment.'}, status=status.HTTP_409_CONFLICT)
        except CloudError as exc:
            # Only the message: the screen reloads the status itself.
            return Response({'detail': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({'summary': summary, **sync_status()})


class LocalResultsFileView(HubLocal):
    """POST: every finished attempt on this hub in one locked file, to carry to Clarriva on a flash drive.
    Only Clarriva can open it, so anyone on the hub's Wi-Fi may make one."""

    def post(self, request):
        try:
            name, text, attempts = make_file()
        except FileError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'filename': name, 'content': text, 'attempts': attempts})
