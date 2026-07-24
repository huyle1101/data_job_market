from django.urls import path

from .views import home, jobs, logout_view, signup


urlpatterns = [
    path("", home, name="home"),
    path("signup/", signup, name="signup"),
    path("jobs/", jobs, name="jobs"),
    path("logout/", logout_view, name="logout"),
]