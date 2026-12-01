from django.urls import path
from . import views

urlpatterns = [
    path('children/', views.portal_children, name='portal-children'),
]
