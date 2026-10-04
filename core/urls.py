from django.urls import path

from .views import (
    about,
    dashboard,
    exit_guest,
    guest_access,
    home,
    job_detail,
    job_tracker,
    jobs,
    logout_view,
    privacy_policy,
    signup,
    terms_of_use,
    toggle_job_tracker,
    update_job_tracker,
    jarvis,
    jarvis_chat,
    jarvis_session_delete,
    jarvis_session_detail,
    jarvis_sessions,
)


urlpatterns = [
    path("", home, name="home"),
    path("about/", about, name="about"),
    path("privacy/", privacy_policy, name="privacy"),
    path("terms/", terms_of_use, name="terms"),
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
    path("api/jarvis/sessions/", jarvis_sessions, name="jarvis_sessions"),
    path(
        "api/jarvis/sessions/<int:session_id>/",
        jarvis_session_detail,
        name="jarvis_session_detail",
    ),
    path(
        "api/jarvis/sessions/<int:session_id>/delete/",
        jarvis_session_delete,
        name="jarvis_session_delete",
    ),
]