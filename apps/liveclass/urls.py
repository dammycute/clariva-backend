from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import LiveClassViewSet, WebhookView

router = DefaultRouter()
router.register(r'classes', LiveClassViewSet)

urlpatterns = [
    path('webhook/', WebhookView.as_view()),
    path('', include(router.urls)),
]
