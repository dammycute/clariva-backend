from rest_framework.routers import DefaultRouter
from .views import ClassViewSet, LevelViewSet, SubjectGroupViewSet, TeachingAssignmentViewSet

router = DefaultRouter()
router.register(r'levels', LevelViewSet)      # before the empty prefix, which would read "levels" as an id
router.register(r'assignments', TeachingAssignmentViewSet)
router.register(r'subject-groups', SubjectGroupViewSet)
router.register(r'', ClassViewSet)
urlpatterns = router.urls
