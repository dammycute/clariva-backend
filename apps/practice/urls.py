from django.urls import path

from rest_framework.routers import SimpleRouter

from . import views
from .bank import BankUploadView, BankViewSet
from .own import OwnQuestionViewSet

urlpatterns = [
    path('bank/upload/', BankUploadView.as_view()),
    path('catalog/', views.CatalogView.as_view()),
    path('attempts/', views.AttemptListView.as_view()),
    path('attempts/<uuid:pk>/', views.AttemptView.as_view()),
    path('attempts/<uuid:pk>/answer/', views.AnswerView.as_view()),
    path('attempts/<uuid:pk>/finish/', views.FinishView.as_view()),
    path('progress/', views.ProgressView.as_view()),
    path('reports/', views.ReportView.as_view()),
]

urlpatterns += [
    path('batches/', views.BatchListView.as_view()),
    path('batches/<uuid:pk>/', views.BatchView.as_view()),
]

router = SimpleRouter()
router.register('bank', BankViewSet, basename='bank-question')
router.register('own', OwnQuestionViewSet, basename='own-question')
urlpatterns += router.urls
