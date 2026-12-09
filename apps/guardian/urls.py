from django.urls import path
from . import views
from apps.comms import inbox, portal as news, push_views

urlpatterns = [
    path('children/', views.portal_children, name='portal-children'),
    path('report-cards/', views.portal_report_cards, name='portal-report-cards'),
    path('payments/', views.portal_payments, name='portal-payments'),
    path('announcements/', news.portal_announcements, name='portal-announcements'),
    path('push/key/', push_views.push_key, name='portal-push-key'),
    path('push/subscribe/', push_views.push_subscribe, name='portal-push-subscribe'),
    path('push/unsubscribe/', push_views.push_unsubscribe, name='portal-push-unsubscribe'),
    path('inbox/', inbox.portal_inbox, name='portal-inbox'),
    path('inbox/read/', inbox.portal_inbox_read, name='portal-inbox-read'),
    path('inbox/read_all/', inbox.portal_inbox_read_all, name='portal-inbox-read-all'),
    path('announcements/read_all/', news.portal_announcements_read_all, name='portal-announcements-read-all'),
    path('announcements/<uuid:pk>/read/', news.portal_announcement_read, name='portal-announcement-read'),
]
