from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import SchoolViewSet, portal_address, school_by_domain, setup_overview, system_stats

router = DefaultRouter()
router.register(r'', SchoolViewSet)
urlpatterns = [
    path('setup-overview/', setup_overview, name='setup-overview'),
    path('system-stats/', system_stats, name='system-stats'),
    path('by-domain/', school_by_domain, name='school-by-domain'),
    path('portal-address/', portal_address, name='school-portal-address'),
] + router.urls
