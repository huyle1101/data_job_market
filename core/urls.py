from django.urls import path

from .views import (
    exit_guest,
    guest_access,
    home,
    job_detail,
    jobs,
    logout_view,
    signup,
    dashboard,
)


urlpatterns = [
    path("", home, name="home"),
    path("signup/", signup, name="signup"),
    path("jobs/", jobs, name="jobs"),
    path("jobs/<str:job_id>/", job_detail, name="job_detail"),
    path("logout/", logout_view, name="logout"),
    path("guest/", guest_access, name="guest_access"),
    path("guest/exit/", exit_guest, name="exit_guest"),
    path("dashboard/", dashboard, name="dashboard"),
]