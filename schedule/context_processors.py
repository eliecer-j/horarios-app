from . import app_settings
from .permissions import user_can_edit


def permissions(request):
    """Expone ``can_edit`` a las plantillas para ocultar los controles de edición."""
    return {"can_edit": user_can_edit(getattr(request, "user", None))}


def app_options(request):
    """Expone opciones de presentación configurables (nombre, tema, toast)."""
    return {
        "company_name": app_settings.value("company_name"),
        "default_theme": app_settings.value("default_theme"),
        "toast_duration_ms": app_settings.value("toast_duration_ms"),
    }
