from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .local_views import (LocalAddressesView, LocalCloseExamView, LocalExtendTimeView, LocalHealthView, LocalPairView, LocalExamsView, LocalFreeDeviceView, LocalNewPinView, LocalResultsFileView, LocalRoomView,
                          LocalResultHandledView, LocalSyncView, LocalUnlockView, LocalUnpairView)
from .views import (ExamFlagsView, InstallerView, ExamReopenView, ExamOfficerView, ExamSlipsView, HubViewSet, MyUnlockCodesView, OfflineBatchViewSet,
                    LogUploadView, PackDownloadView, PackListView, PairView, ResultsFileView, ResultsUploadView,
                    TimeView, WhoAmIView)

router = DefaultRouter()
router.register('hubs', HubViewSet, basename='hub')
router.register('batches', OfflineBatchViewSet, basename='offline-batch')

urlpatterns = [
    path('pair/', PairView.as_view(), name='hub-pair'),
    path('time/', TimeView.as_view(), name='hub-time'),
    path('whoami/', WhoAmIView.as_view(), name='hub-whoami'),
    path('packs/', PackListView.as_view(), name='hub-packs'),
    path('packs/<uuid:exam_id>/', PackDownloadView.as_view(), name='hub-pack'),
    path('results/', ResultsUploadView.as_view(), name='hub-results'),
    path('results-file/', ResultsFileView.as_view(), name='hub-results-file'),
    path('log/', LogUploadView.as_view(), name='hub-log'),
    path('exams/<uuid:exam_id>/slips/', ExamSlipsView.as_view(), name='hub-exam-slips'),
    path('exams/<uuid:exam_id>/officer/', ExamOfficerView.as_view(), name='hub-exam-officer'),
    path('installer/', InstallerView.as_view(), name='hub-installer'),
    path('exams/<uuid:exam_id>/reopen/', ExamReopenView.as_view(), name='hub-exam-reopen'),
    path('exams/<uuid:exam_id>/flags/', ExamFlagsView.as_view(), name='hub-exam-flags'),
    path('my-codes/', MyUnlockCodesView.as_view(), name='hub-my-codes'),
    # Hub mode only: the exam teacher's screens on the laptop.
    path('local/sync/', LocalSyncView.as_view(), name='hub-local-sync'),
    path('local/results-file/', LocalResultsFileView.as_view(), name='hub-local-results-file'),
    path('local/exams/', LocalExamsView.as_view(), name='hub-local-exams'),
    path('local/pair/', LocalPairView.as_view(), name='hub-local-pair'),
    path('local/addresses/', LocalAddressesView.as_view(), name='hub-local-addresses'),
    path('local/unpair/', LocalUnpairView.as_view(), name='hub-local-unpair'),
    path('local/results/handled/', LocalResultHandledView.as_view(), name='hub-local-result-handled'),
    path('local/exams/<uuid:exam_id>/unlock/', LocalUnlockView.as_view(), name='hub-local-unlock'),
    path('local/exams/<uuid:exam_id>/room/', LocalRoomView.as_view(), name='hub-local-room'),
    path('local/exams/<uuid:exam_id>/free/', LocalFreeDeviceView.as_view(), name='hub-local-free'),
    path('local/health/', LocalHealthView.as_view(), name='hub-local-health'),
    path('local/exams/<uuid:exam_id>/extend/', LocalExtendTimeView.as_view(), name='hub-local-extend'),
    path('local/exams/<uuid:exam_id>/close/', LocalCloseExamView.as_view(), name='hub-local-close'),
    path('local/exams/<uuid:exam_id>/new-pin/', LocalNewPinView.as_view(), name='hub-local-new-pin'),
    path('', include(router.urls)),
]
