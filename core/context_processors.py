from django.utils.functional import SimpleLazyObject

from .models import FaroPreference


def faro_preferences(request):
    """Expose the signed-in user's Faro history setting to every template (lazily)."""
    user = getattr(request, "user", None)
    return {
        "faro_save_history": SimpleLazyObject(
            lambda: FaroPreference.saves_history(user)
        ),
    }
