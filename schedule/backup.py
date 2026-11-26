"""Respaldos consistentes de la base de datos SQLite.

La copia se hace con la API de respaldo en línea de ``sqlite3`` para obtener un
snapshot consistente aunque el servicio esté recibiendo escrituras. No se debe
copiar el archivo ``.db`` a mano con la aplicación en marcha.
"""
import re
import sqlite3
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.db import connection

# <nombre>-YYYY-MM-DD_HHMMSS.db, con un sufijo numérico opcional para evitar
# colisiones cuando se crean dos respaldos en el mismo segundo.
BACKUP_NAME_RE = re.compile(
    r"^[A-Za-z0-9_][A-Za-z0-9_.-]*-\d{4}-\d{2}-\d{2}_\d{6}(?:_\d+)?\.db$"
)


def backup_dir():
    from . import app_settings

    custom = app_settings.custom_backup_dir()
    if custom:
        return Path(custom)
    return Path(settings.BACKUP_DIR)


def _database_name():
    return str(connection.settings_dict["NAME"])


def _backup_stem():
    name = _database_name()
    if name.startswith("file:"):
        name = name[len("file:"):].split("?", 1)[0]
    stem = Path(name).stem
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", stem).strip("_")
    return stem or "turnos"


def create_backup():
    """Crea un snapshot de la base y devuelve la ruta del archivo.

    Usa como origen la conexión ya abierta por Django. Abrir una segunda
    conexión al mismo SQLite puede bloquearse si la primera mantiene una
    transacción de escritura (por ejemplo, dentro de las pruebas).
    """
    destination_dir = backup_dir()
    destination_dir.mkdir(parents=True, exist_ok=True)

    base = f"{_backup_stem()}-{datetime.now():%Y-%m-%d_%H%M%S}"
    candidate = destination_dir / f"{base}.db"
    counter = 2
    while candidate.exists():
        candidate = destination_dir / f"{base}_{counter}.db"
        counter += 1

    connection.ensure_connection()
    source_conn = connection.connection
    destination_conn = sqlite3.connect(str(candidate))
    try:
        with destination_conn:
            source_conn.backup(destination_conn)
    finally:
        destination_conn.close()
    return candidate


def list_backups():
    """Lista los respaldos existentes, del más reciente al más antiguo."""
    directory = backup_dir()
    if not directory.is_dir():
        return []
    entries = []
    for path in directory.iterdir():
        if not path.is_file() or not BACKUP_NAME_RE.match(path.name):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append({
            "name": path.name,
            "size": stat.st_size,
            "modified": datetime.fromtimestamp(stat.st_mtime),
        })
    entries.sort(key=lambda item: item["name"], reverse=True)
    return entries


def resolve_backup(name):
    """Devuelve la ruta del respaldo si el nombre es válido y está en la carpeta.

    Evita salir del directorio de respaldos (sin ``..`` ni separadores de ruta).
    """
    if not name or not BACKUP_NAME_RE.match(name):
        return None
    directory = backup_dir().resolve()
    candidate = (directory / name).resolve()
    if candidate.parent != directory or not candidate.is_file():
        return None
    return candidate


def prune_backups(keep):
    """Conserva los ``keep`` respaldos más recientes y elimina el resto."""
    if keep <= 0:
        return
    directory = backup_dir()
    for entry in list_backups()[keep:]:
        try:
            (directory / entry["name"]).unlink()
        except OSError:
            continue
