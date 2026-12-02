from django.urls import path

from .views import ImportViewSet

view = ImportViewSet.as_view
urlpatterns = [
    path('', view({'get': 'list', 'post': 'create'})),
    path('fields/', view({'get': 'fields'})),
    path('<str:pk>/', view({'get': 'retrieve'})),
    path('<str:pk>/analyze/', view({'post': 'analyze'})),
    path('<str:pk>/plan/', view({'post': 'plan'})),
    path('<str:pk>/run/', view({'post': 'run'})),
    path('<str:pk>/undo/', view({'post': 'undo'})),
    path('<str:pk>/regenerate/', view({'post': 'regenerate'})),
    path('<str:pk>/cancel/', view({'post': 'cancel'})),
]
