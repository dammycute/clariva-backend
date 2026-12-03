from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView
from .authentication import SessionTokenRefreshSerializer
from rest_framework_simplejwt.views import TokenViewBase
from .serializers import EmailTokenObtainPairSerializer
from .throttling import PublicAddressThrottle
from . import identity
from .views import (
    SIGN_IN_LIMITS, OnboardView, AdminCreateUserView, AdminGenerateLoginView,
    ChangePasswordView, MeView, StudentLoginView, UserListView, LogoutView,
)

class EmailTokenObtainPairView(TokenViewBase):
    serializer_class = EmailTokenObtainPairSerializer
    throttle_classes = SIGN_IN_LIMITS

class SessionTokenRefreshView(TokenRefreshView):
    serializer_class = SessionTokenRefreshSerializer
    # A whole lab refreshes together; renewal is not a guessing route.
    throttle_classes = (PublicAddressThrottle,)

urlpatterns = [
    path('login/', EmailTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('refresh/', SessionTokenRefreshView.as_view(), name='token_refresh'),
    path('onboard/', OnboardView.as_view(), name='onboard'),
    path('admin/create-user/', AdminCreateUserView.as_view(), name='admin-create-user'),
    path('admin/generate-login/', AdminGenerateLoginView.as_view(), name='admin-generate-login'),
    path('change-password/', ChangePasswordView.as_view(), name='change-password'),
    path('me/', MeView.as_view(), name='me'),
    path('student-login/', StudentLoginView.as_view(), name='student-login'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('phone/send-code/', identity.PhoneSendCodeView.as_view()),
    path('phone/verify/', identity.PhoneVerifyView.as_view()),
    path('phone-login/send-code/', identity.PhoneLoginSendView.as_view()),
    path('phone-login/verify/', identity.PhoneLoginVerifyView.as_view()),
    path('password-reset/request/', identity.PasswordResetRequestView.as_view()),
    path('password-reset/confirm/', identity.PasswordResetConfirmView.as_view()),
    path('email/send-code/', identity.EmailSendCodeView.as_view()),
    path('email/verify/', identity.EmailVerifyView.as_view()),
    path('email/set/', identity.EmailSetView.as_view()),
    path('set-password/check/', identity.SetPasswordCheckView.as_view()),
    path('set-password/', identity.SetPasswordView.as_view()),
    path('users/', UserListView.as_view(), name='user-list'),
]
