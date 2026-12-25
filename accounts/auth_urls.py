from django.urls import path

from .password_views import (
    ChangePasswordView,
    ForgotPasswordView,
    ResendVerificationView,
    ResetPasswordView,
    VerifyEmailView,
)
from .auth_views import AuthCsrfView, AuthLoginView, AuthLogoutView, AuthMeView, AuthRefreshView, AuthRegisterView

urlpatterns = [
    path("login/", AuthLoginView.as_view(), name="auth_login"),
    path("register/", AuthRegisterView.as_view(), name="auth_register"),
    path("refresh/", AuthRefreshView.as_view(), name="auth_refresh"),
    path("logout/", AuthLogoutView.as_view(), name="auth_logout"),
    path("me/", AuthMeView.as_view(), name="auth_me"),
    path("csrf/", AuthCsrfView.as_view(), name="auth_csrf"),
    path("password/forgot/", ForgotPasswordView.as_view(), name="auth_password_forgot"),
    path("password/reset/", ResetPasswordView.as_view(), name="auth_password_reset"),
    path("password/change/", ChangePasswordView.as_view(), name="auth_password_change"),
    path("email/verify/", VerifyEmailView.as_view(), name="auth_email_verify"),
    path("email/resend/", ResendVerificationView.as_view(), name="auth_email_resend"),
]
