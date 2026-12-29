from datetime import date, timedelta

from django.db import connection, transaction
from django.utils import timezone

from .models import AssignmentNovelty, Person, VacationPeriod


def monday_of(day):
    return day - timedelta(days=day.weekday())


def week_assignments(week_start):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT person_id, day, branch_id, start_time, end_time, assignment_type, "
            "start_time_2, end_time_2 "
            "FROM assignments WHERE week_start = %s",
            [week_start.isoformat()],
        )
        return {
            (person_id, day): {
                "branch_id": branch_id,
                "start_time": start_time,
                "end_time": end_time,
                "assignment_type": assignment_type,
                "start_time_2": start_time_2,
                "end_time_2": end_time_2,
            }
            for (
                person_id, day, branch_id, start_time, end_time,
                assignment_type, start_time_2, end_time_2,
            )
            in cursor.fetchall()
        }


def week_novelties(week_start):
    return {
        (novelty.person_id, novelty.day): {
            "kind": novelty.kind,
            "kind_label": novelty.get_kind_display(),
            "actual_start_time": (
                novelty.actual_start_time.strftime("%H:%M")
                if novelty.actual_start_time else ""
            ),
            "actual_start_time_2": (
                novelty.actual_start_time_2.strftime("%H:%M")
                if novelty.actual_start_time_2 else ""
            ),
            "observation": novelty.observation,
        }
        for novelty in AssignmentNovelty.objects.filter(
            week_start=week_start, archived_at__isnull=True
        )
    }


def week_historical_novelties(week_start):
    historical = {}
    for novelty in AssignmentNovelty.objects.filter(
        week_start=week_start, archived_at__isnull=False
    ).order_by("archived_at", "pk"):
        historical.setdefault((novelty.person_id, novelty.day), []).append({
            "kind": novelty.kind,
            "actual_start_time": (
                novelty.actual_start_time.strftime("%H:%M")
                if novelty.actual_start_time else ""
            ),
            "actual_start_time_2": (
                novelty.actual_start_time_2.strftime("%H:%M")
                if novelty.actual_start_time_2 else ""
            ),
            "observation": novelty.observation,
            "archived_at": novelty.archived_at,
        })
    return historical


def archive_novelties(novelties):
    novelties.filter(archived_at__isnull=True).update(archived_at=timezone.now())


def available_weeks():
    with connection.cursor() as cursor:
        cursor.execute("SELECT DISTINCT week_start FROM assignments ORDER BY week_start")
        return [date.fromisoformat(row[0]) for row in cursor.fetchall()]


def is_on_vacation(person, assigned_date):
    ranges = getattr(person, "_vacation_ranges", None)
    if ranges is None:
        ranges = [
            {"start": start, "end": end}
            for start, end in VacationPeriod.objects.filter(
                person_id=person.pk
            ).values_list("start_date", "end_date")
        ]
        if person.vacation_start and person.vacation_end:
            legacy_range = {
                "start": person.vacation_start,
                "end": person.vacation_end,
            }
            if legacy_range not in ranges:
                ranges.append(legacy_range)
        person._vacation_ranges = ranges
    return any(
        period["start"] <= assigned_date <= period["end"]
        for period in ranges
    )


def attach_vacation_ranges(people):
    people = list(people)
    person_ids = [person.pk for person in people]
    ranges_by_person = {person_id: [] for person_id in person_ids}
    for period_id, person_id, start, end in VacationPeriod.objects.filter(
        person_id__in=person_ids
    ).order_by("start_date", "end_date").values_list(
        "pk", "person_id", "start_date", "end_date"
    ):
        ranges_by_person[person_id].append({
            "pk": period_id,
            "start": start,
            "end": end,
        })

    for person in people:
        ranges = ranges_by_person[person.pk]
        if person.vacation_start and person.vacation_end:
            legacy_range = {
                "pk": None,
                "start": person.vacation_start,
                "end": person.vacation_end,
            }
            if not any(
                period["start"] == legacy_range["start"]
                and period["end"] == legacy_range["end"]
                for period in ranges
            ):
                ranges.append(legacy_range)
        person._vacation_ranges = ranges
    return people


def save_assignment(week_start, person_id, day, form):
    assigned_date = week_start + timedelta(days=day)
    person = Person.objects.get(pk=person_id)
    if not person.is_active:
        raise ValueError("No se pueden asignar turnos a una persona deshabilitada.")
    if getattr(person, "no_continua", False):
        raise ValueError("No se pueden asignar turnos a una persona que no continúa.")
    if is_on_vacation(person, assigned_date):
        raise ValueError("No se pueden asignar turnos durante las vacaciones.")

    status = form.cleaned_data["status"]
    current = week_assignments(week_start).get((person_id, day))
    if status == "unassigned":
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM assignments WHERE week_start = %s AND person_id = %s AND day = %s",
                    [week_start.isoformat(), person_id, day],
                )
            archive_novelties(AssignmentNovelty.objects.filter(
                week_start=week_start, person_id=person_id, day=day
            ))
        return

    if status in ("rest", "incapacity", "absent"):
        branch_id, start_time, end_time, start_time_2, end_time_2 = (
            None, None, None, None, None
        )
    else:
        branch_id = form.cleaned_data["branch"].pk
        start_time = form.cleaned_data["start_time"]
        end_time = form.cleaned_data["end_time"]
        if status == "split_shift":
            start_time_2 = form.cleaned_data["start_time_2"]
            end_time_2 = form.cleaned_data["end_time_2"]
        else:
            start_time_2 = end_time_2 = None
        if start_time == end_time:
            raise ValueError("La hora de inicio y la hora de fin no pueden ser iguales.")

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT OR REPLACE INTO assignments "
                "(week_start, person_id, day, branch_id, start_time, end_time, assignment_type, "
                "start_time_2, end_time_2) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    week_start.isoformat(), person_id, day, branch_id, start_time,
                    end_time, status, start_time_2, end_time_2,
                ],
            )
        if status in ("rest", "incapacity", "absent") or (
            status == "work"
            and current is not None
            and current["branch_id"] != branch_id
        ):
            archive_novelties(AssignmentNovelty.objects.filter(
                week_start=week_start, person_id=person_id, day=day
            ))


def assignments_between(start_date, end_date):
    earliest_week = (start_date - timedelta(days=6)).isoformat()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT week_start, person_id, day, branch_id, start_time, end_time, assignment_type, "
            "start_time_2, end_time_2 "
            "FROM assignments WHERE week_start BETWEEN %s AND %s "
            "ORDER BY week_start, day, person_id",
            [earliest_week, end_date.isoformat()],
        )
        rows = cursor.fetchall()
    novelties = {
        (novelty.week_start, novelty.person_id, novelty.day): (
            novelty.actual_start_time.strftime("%H:%M")
            if novelty.actual_start_time else None,
            novelty.kind,
            novelty.observation,
            novelty.actual_start_time_2.strftime("%H:%M")
            if novelty.actual_start_time_2 else None,
        )
        for novelty in AssignmentNovelty.objects.filter(
            week_start__gte=date.fromisoformat(earliest_week),
            week_start__lte=end_date,
            archived_at__isnull=True,
        )
    }
    assignments = []
    for (
        week_start, person_id, day, branch_id, start_time, end_time, assignment_type,
        start_time_2, end_time_2,
    ) in rows:
        assigned_date = date.fromisoformat(week_start) + timedelta(days=day)
        if start_date <= assigned_date <= end_date:
            actual_start_time, novelty_kind, observation, actual_start_time_2 = novelties.get(
                (date.fromisoformat(week_start), person_id, day),
                (None, None, "", None),
            )
            assignments.append((
                assigned_date, person_id, branch_id, start_time, end_time,
                actual_start_time, novelty_kind, observation, assignment_type,
                start_time_2, end_time_2, actual_start_time_2,
            ))
    return assignments


def clear_week(week_start):
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM assignments WHERE week_start = %s", [week_start.isoformat()])
        archive_novelties(AssignmentNovelty.objects.filter(week_start=week_start))


def remove_vacation_assignments(person, start, end):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT week_start, day FROM assignments WHERE person_id = %s",
            [person.pk],
        )
        rows = cursor.fetchall()
        remove_keys = []
        for week_start, day in rows:
            assigned_date = date.fromisoformat(week_start) + timedelta(days=day)
            if start <= assigned_date <= end:
                remove_keys.append((week_start, person.pk, day))
        cursor.executemany(
            "DELETE FROM assignments WHERE week_start = %s AND person_id = %s AND day = %s",
            remove_keys,
        )
    for week_start, person_id, day in remove_keys:
        archive_novelties(AssignmentNovelty.objects.filter(
            week_start=date.fromisoformat(week_start), person_id=person_id, day=day
        ))
    return len(remove_keys)


def person_display_name(person, duplicate_names=None):
    if duplicate_names is None:
        duplicate_names = name_counts(Person.objects.all())
    if duplicate_names.get(person.name.strip().lower(), 0) > 1:
        return f"{person.name} · DNI {person.dni}" if person.dni else f"{person.name} · sin DNI"
    return person.name


def person_full_name(person):
    """Nombre completo con los nombres primero y luego los apellidos.

    Para registros antiguos sin nombres/apellidos separados se mantiene el
    valor original de ``person.name`` para no invertirlo por error.
    """
    given_names = (getattr(person, "given_names", "") or "").strip()
    surnames = (getattr(person, "surnames", "") or "").strip()
    if given_names:
        return " ".join(part for part in (given_names, surnames) if part)
    return person.name


def split_person_name(name):
    """Separa un nombre guardado como apellidos y nombres.

    Con 3 o más tokens se asumen dos apellidos al inicio; con 2, un apellido
    y un nombre. Es una heurística para registros antiguos.
    """
    parts = str(name or "").split()
    if len(parts) >= 3:
        return " ".join(parts[:2]), " ".join(parts[2:])
    if len(parts) == 2:
        return parts[0], parts[1]
    if len(parts) == 1:
        return "", parts[0]
    return "", ""


def short_person_name(name):
    """Nombres completos a partir del nombre combinado (sin apellidos)."""
    surnames, given_names = split_person_name(name)
    return given_names or surnames


REQUIRED_CONSECUTIVE_WORK_DAYS = 7
REST_LOOKBACK_DAYS = 30


def _is_branch_work_assignment(assignment):
    if assignment is None:
        return False
    assignment_type = assignment[8] if len(assignment) > 8 else "work"
    return assignment[2] is not None and assignment_type in ("work", "split_shift")


def worked_consecutive_days_before(assignments_by_day, person_id, target_date):
    """Días seguidos trabajados en sucursal inmediatamente antes de la fecha."""
    streak = 0
    day_cursor = target_date - timedelta(days=1)
    for _ in range(REST_LOOKBACK_DAYS):
        if not _is_branch_work_assignment(
            assignments_by_day.get((day_cursor, person_id))
        ):
            break
        streak += 1
        day_cursor -= timedelta(days=1)
    return streak


def needs_rest_before(assignments_by_day, person_id, target_date):
    return (
        worked_consecutive_days_before(assignments_by_day, person_id, target_date)
        >= REQUIRED_CONSECUTIVE_WORK_DAYS
    )


def people_needing_rest(people, today):
    """Personas cuya última racha programada termina con 7 o más días seguidos."""
    people = list(people)
    if not people:
        return set()
    with connection.cursor() as cursor:
        cursor.execute("SELECT MAX(week_start) FROM assignments")
        latest_week_start = cursor.fetchone()[0]
    end_date = today
    if latest_week_start:
        latest_scheduled_date = date.fromisoformat(latest_week_start) + timedelta(days=6)
        if latest_scheduled_date > end_date:
            end_date = latest_scheduled_date

    history = assignments_between(
        today - timedelta(days=REST_LOOKBACK_DAYS), end_date
    )
    assignments_by_day = {
        (assignment[0], assignment[1]): assignment for assignment in history
    }
    last_work_by_person = {}
    for (assigned_date, person_id), assignment in assignments_by_day.items():
        if assigned_date >= today and _is_branch_work_assignment(assignment):
            previous = last_work_by_person.get(person_id)
            if previous is None or assigned_date > previous:
                last_work_by_person[person_id] = assigned_date

    needing_rest = set()
    for person in people:
        anchor_date = last_work_by_person.get(person.pk, today)
        if needs_rest_before(
            assignments_by_day, person.pk, anchor_date + timedelta(days=1)
        ):
            needing_rest.add(person.pk)
    return needing_rest


def person_short_name(person):
    """Nombre para la grilla: el contenido exacto del campo Nombres."""
    given_names = (getattr(person, "given_names", "") or "").strip()
    if given_names:
        return given_names
    return short_person_name(person.name)


def name_counts(people):
    counts = {}
    for person in people:
        key = person.name.strip().lower()
        counts[key] = counts.get(key, 0) + 1
    return counts


def delete_person(person):
    """Borra la persona y sus datos relacionados (limpieza en Person.delete)."""
    person.delete()


def delete_branch(branch):
    """Borra la sucursal y sus turnos (limpieza en Branch.delete)."""
    branch.delete()
