"""Acceso a la configuración editable de la aplicación.

Se lee el registro único de ``AppSettings`` en cada consulta (una lectura
indexada) para evitar estados cacheados obsoletos entre peticiones y pruebas.
Si la tabla todavía no existe (por ejemplo antes de migrar) se devuelven los
valores por defecto históricos.
"""
from datetime import time

from django.db import DatabaseError

# Valores por defecto equivalentes a las constantes históricas del cálculo.
DEFAULTS = {
    "regular_day_minutes": 7 * 60,
    "day_shift_start_hour": 6,
    "day_shift_end_hour": 19,
    "lunch_enabled": True,
    "lunch_minutes": 60,
    "lunch_start_minutes": 13 * 60,
    "lunch_end_minutes": 14 * 60,
    "lunch_minimum_shift_minutes": 6 * 60,
    "company_name": "Turnos",
    "default_theme": "light",
    "toast_duration_ms": 4000,
    "time_zone": "America/Lima",
    "backup_dir": "",
    "backup_retention": 0,
}


def get_settings():
    """Devuelve el registro de ajustes, o ``None`` si aún no está disponible."""
    from .models import AppSettings

    try:
        return AppSettings.objects.first()
    except DatabaseError:
        return None


def value(field):
    """Devuelve un campo de la configuración con su valor por defecto."""
    obj = get_settings()
    if obj is None:
        return DEFAULTS[field]
    return getattr(obj, field)


def metrics_config():
    """Configuración lista para pasar a las funciones de ``metrics``."""
    obj = get_settings()
    if obj is None:
        return None
    return {
        "regular_day_minutes": obj.regular_day_minutes,
        "day_shift_start_hour": obj.day_shift_start_hour,
        "day_shift_end_hour": obj.day_shift_end_hour,
        "lunch_enabled": obj.lunch_enabled,
        "lunch_minutes": obj.lunch_minutes,
        "lunch_start_minutes": obj.lunch_start_minutes,
        "lunch_end_minutes": obj.lunch_end_minutes,
        "lunch_minimum_shift_minutes": obj.lunch_minimum_shift_minutes,
    }


def custom_backup_dir():
    """Carpeta de respaldos configurada en la app, o cadena vacía."""
    return (value("backup_dir") or "").strip()


def minutes_to_time(minutes):
    """Convierte minutos desde medianoche en ``datetime.time`` (HH:MM)."""
    minutes = int(minutes or 0) % (24 * 60)
    return time(minutes // 60, minutes % 60)


def minutes_to_label(minutes):
    """Formatea minutos desde medianoche como HH:MM."""
    return minutes_to_time(minutes).strftime("%H:%M")


def time_to_minutes(moment):
    """Convierte un ``datetime.time`` en minutos desde medianoche."""
    if moment is None:
        return 0
    return moment.hour * 60 + moment.minute
