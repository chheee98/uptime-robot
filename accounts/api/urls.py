from django.urls import path

from accounts.api.views import (
    CsrfView,
    CurrentUserView,
    LoginView,
    LogoutView,
    UserAutocompleteView,
)


app_name = "accounts-api"

urlpatterns = [
    path("auth/csrf/", CsrfView.as_view(), name="csrf"),
    path("auth/login/", LoginView.as_view(), name="login"),
    path("auth/logout/", LogoutView.as_view(), name="logout"),
    path("auth/me/", CurrentUserView.as_view(), name="me"),
    path(
        "users/autocomplete/",
        UserAutocompleteView.as_view(),
        name="user-autocomplete",
    ),
]
