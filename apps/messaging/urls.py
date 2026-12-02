from django.urls import path

from .views import TermiiWebhookView, UnsubscribeView

urlpatterns = [
    path('termii/webhook/', TermiiWebhookView.as_view()),
    path('unsubscribe/', UnsubscribeView.as_view()),
]
