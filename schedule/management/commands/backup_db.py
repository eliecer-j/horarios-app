"""Crea un respaldo de la base de datos SQLite.

Pensado para ejecutarse de forma programada (por ejemplo, con el Programador de
tareas de Windows) sobre la instalación que corre como servicio.
"""
from django.core.management.base import BaseCommand

from schedule import backup


class Command(BaseCommand):
    help = "Crea un respaldo consistente de la base de datos SQLite."

    def add_arguments(self, parser):
        parser.add_argument(
            "--keep",
            type=int,
            default=0,
            help=(
                "Conserva solo los N respaldos más recientes y elimina los "
                "demás. 0 (por defecto) no elimina nada."
            ),
        )

    def handle(self, *args, **options):
        path = backup.create_backup()
        self.stdout.write(self.style.SUCCESS(f"Respaldo creado: {path}"))
        keep = options.get("keep") or 0
        if keep > 0:
            backup.prune_backups(keep)
            self.stdout.write(f"Retención aplicada: se conservan {keep} respaldos.")
