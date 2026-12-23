from django.urls import path

from .auth_views import AuthCsrfView, AuthLoginView, AuthLogoutView, AuthMeView, AuthRefreshView, AuthRegisterView

urlpatterns = [
    path("login/", AuthLoginView.as_view(), name="auth_login"),
    path("register/", AuthRegisterView.as_view(), name="auth_register"),
    path("refresh/", AuthRefreshView.as_view(), name="auth_refresh"),
    path("logout/", AuthLogoutView.as_view(), name="auth_logout"),
    path("me/", AuthMeView.as_view(), name="auth_me"),
    path("csrf/", AuthCsrfView.as_view(), name="auth_csrf"),
]
