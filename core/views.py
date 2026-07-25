from django.contrib.auth import authenticate, login, logout
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.contrib.auth.forms import UserCreationForm
from .queries import (
    count_jobs,
    fetch_cities,
    fetch_job_detail,
    fetch_jobs,
    fetch_keywords,
    fetch_next_jobs,
    fetch_platforms,
    fetch_seniority_levels,
)
from django.http import Http404

EXPERIENCE_OPTIONS = [
    ("no_experience", "No experience"),
    ("under_1_year", "Under 1 year"),
    ("1_2_years", "1–2 years"),
    ("2_3_years", "2–3 years"),
    ("3_5_years", "3–5 years"),
    ("5_plus_years", "5+ years"),
]

SALARY_OPTIONS = [
    ("under_10m", "Under ₫10M/month"),
    ("10_20m", "₫10M–20M/month"),
    ("20_30m", "₫20M–30M/month"),
    ("30_50m", "₫30M–50M/month"),
    ("50m_plus", "₫50M+/month"),
]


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
    seniority_levels = fetch_seniority_levels()
    cities = fetch_cities()
    keywords = fetch_keywords()

    selected_platform = request.GET.get("platform", "").strip()
    selected_sort = request.GET.get("sort", "newest").strip().lower()
    selected_keyword = request.GET.get("keyword", "").strip()
    selected_seniority = request.GET.get("seniority", "").strip()
    selected_experience = request.GET.get("experience", "").strip()
    selected_salary = request.GET.get("salary", "").strip()
    selected_location = request.GET.get("location", "").strip()

    if selected_platform not in platforms:
        selected_platform = ""

    if selected_sort not in {"newest", "oldest", "past_7_days", "past_month"}:
        selected_sort = "newest"

    if selected_seniority not in seniority_levels:
        selected_seniority = ""

    if selected_experience not in dict(EXPERIENCE_OPTIONS):
        selected_experience = ""

    if selected_salary not in dict(SALARY_OPTIONS):
        selected_salary = ""

    if selected_location not in cities:
        selected_location = ""

    filter_args = {
        "platform": selected_platform or None,
        "sort": selected_sort,
        "keyword": selected_keyword or None,
        "seniority": selected_seniority or None,
        "experience": selected_experience or None,
        "salary": selected_salary or None,
        "location": selected_location or None,
    }

    per_page = 30
    total_jobs = count_jobs(**filter_args)
    total_pages = max((total_jobs + per_page - 1) // per_page, 1)

    try:
        current_page = int(request.GET.get("page", 1))
    except (TypeError, ValueError):
        current_page = 1

    current_page = max(1, min(current_page, total_pages))
    offset = (current_page - 1) * per_page

    jobs_data = fetch_jobs(
        limit=per_page,
        offset=offset,
        **filter_args,
    )

    query_params = request.GET.copy()
    query_params.pop("page", None)

    return render(
        request,
        "core/jobs.html",
        {
            "is_guest": is_guest,
            "jobs": jobs_data,
            "keywords": keywords,
            "platforms": platforms,
            "seniority_levels": seniority_levels,
            "cities": cities,
            "experience_options": EXPERIENCE_OPTIONS,
            "salary_options": SALARY_OPTIONS,
            "selected_platform": selected_platform,
            "selected_sort": selected_sort,
            "selected_keyword": selected_keyword,
            "selected_seniority": selected_seniority,
            "selected_experience": selected_experience,
            "selected_salary": selected_salary,
            "selected_location": selected_location,
            "total_jobs": total_jobs,
            "current_page": current_page,
            "total_pages": total_pages,
            "has_previous": current_page > 1,
            "has_next": current_page < total_pages,
            "previous_page": current_page - 1,
            "next_page": current_page + 1,
            "query_string": query_params.urlencode(),
        },
    )

def dashboard(request):
    return render(request, "core/dashboard.html")


def job_detail(request, job_id):
    is_guest = (
        not request.user.is_authenticated
        and request.session.get("is_guest", False)
    )

    if not request.user.is_authenticated and not is_guest:
        return redirect("home")

    job = fetch_job_detail(job_id)

    if job is None:
        raise Http404("Job not found.")

    next_jobs = fetch_next_jobs(job_id, limit=4)

    return render(
        request,
        "core/job_detail.html",
        {
            "is_guest": is_guest,
            "job": job,
            "next_jobs": next_jobs,
        },
    )
   
    
@require_POST
def logout_view(request):
    logout(request)
    return redirect("home")