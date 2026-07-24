from django.contrib.auth import authenticate, login, logout
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.contrib.auth.forms import UserCreationForm
from .queries import fetch_jobs, fetch_platforms


def home(request):
    if request.user.is_authenticated:
        return redirect("jobs")

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        user = authenticate(request, username=username, password=password)

        if user is not None:
            login(request, user)
            return redirect("jobs")

        return render(
            request,
            "core/home.html",
            {"login_error": "Invalid username or password."},
        )

    return render(request, "core/home.html")

def signup(request):
    if request.user.is_authenticated:
        return redirect("jobs")

    form = UserCreationForm(request.POST or None)

    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        return redirect("jobs")

    return render(request, "core/signup.html", {"form": form})

@require_POST
def guest_access(request):
    request.session["is_guest"] = True
    request.session.set_expiry(0)
    return redirect("jobs")

@require_POST
def exit_guest(request):
    request.session.pop("is_guest", None)
    return redirect("home")

# @login_required(login_url="/")
def jobs(request):
    is_guest = (
        not request.user.is_authenticated
        and request.session.get("is_guest", False)
    )

    if not request.user.is_authenticated and not is_guest:
        return redirect("home")

    platforms = fetch_platforms()
    selected_platform = request.GET.get("platform", "").strip()
    selected_sort = request.GET.get("sort", "newest").strip().lower()

    if selected_platform not in platforms:
        selected_platform = ""

    if selected_sort not in {"newest", "oldest", "past_7_days", "past_month"}:
        selected_sort = "newest"

    jobs_data = fetch_jobs(
        limit=30,
        platform=selected_platform or None,
        sort=selected_sort,
    )

    return render(
        request,
        "core/jobs.html",
        {
            "is_guest": is_guest,
            "jobs": jobs_data,
            "platforms": platforms,
            "selected_platform": selected_platform,
            "selected_sort": selected_sort,
        },
    )
    
    
@require_POST
def logout_view(request):
    logout(request)
    return redirect("home")