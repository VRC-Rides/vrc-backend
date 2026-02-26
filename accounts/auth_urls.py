from django.urls import path

from .auth_views import AuthLoginView, AuthLogoutView, AuthMeView, AuthRefreshView

urlpatterns = [
    path("login/", AuthLoginView.as_view(), name="auth_login"),
    path("refresh/", AuthRefreshView.as_view(), name="auth_refresh"),
    path("logout/", AuthLogoutView.as_view(), name="auth_logout"),
    path("me/", AuthMeView.as_view(), name="auth_me"),
]
