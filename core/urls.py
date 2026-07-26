from django.urls import path

from .views import (
    dashboard,
    exit_guest,
    guest_access,
    home,
    job_detail,
    job_tracker,
    jobs,
    logout_view,
    signup,
    toggle_job_tracker,
    update_job_tracker,
    jarvis,
    jarvis_chat,
)


urlpatterns = [
    path("", home, name="home"),
    path("signup/", signup, name="signup"),
    path("jobs/", jobs, name="jobs"),
    path("jobs/<str:job_id>/", job_detail, name="job_detail"),
    path("jobs/<str:job_id>/track/", toggle_job_tracker, name="toggle_job_tracker"),
    path("logout/", logout_view, name="logout"),
    path("guest/", guest_access, name="guest_access"),
    path("guest/exit/", exit_guest, name="exit_guest"),
    path("dashboard/", dashboard, name="dashboard"),
    path("job-tracker/", job_tracker, name="job_tracker"),
    path("job-tracker/<str:job_id>/update/", update_job_tracker, name="update_job_tracker"),
    path("jarvis/", jarvis, name="jarvis"),
    path("api/jarvis/chat/", jarvis_chat, name="jarvis_chat"),
]