from django.urls import path

from .views import exit_guest, guest_access, home, jobs, logout_view, signup


urlpatterns = [
    path("", home, name="home"),
    path("signup/", signup, name="signup"),
    path("jobs/", jobs, name="jobs"),
    path("logout/", logout_view, name="logout"),
    path("guest/", guest_access, name="guest_access"),
    path("guest/exit/", exit_guest, name="exit_guest"),
]