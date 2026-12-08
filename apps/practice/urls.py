from django.urls import path

from . import views

urlpatterns = [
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
