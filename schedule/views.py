import calendar
import ipaddress
from datetime import date, timedelta
from urllib.parse import urlencode

from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .details import assignment_detail_rows
from .decorators import app_login_required
from .exports import fortnight_workbook, workbook_response
from .forms import AssignmentForm, BranchForm, LateArrivalForm, PersonForm
from .metrics import (
    DAY_SHIFT_END_HOUR,
    DAY_SHIFT_START_HOUR,
    LUNCH_END_MINUTES,
    LUNCH_MINIMUM_SHIFT_MINUTES,
    LUNCH_MINUTES,
    LUNCH_START_MINUTES,
    REGULAR_DAY_MINUTES,
    assignment_period_metrics,
    summarize_period,
)
from .models import AssignmentNovelty, AuditLog, Branch, Person, VacationPeriod
from .permissions import READONLY_MESSAGE, edit_required, user_can_edit
from .services import (
    assignments_between,
    archive_novelties,
    attach_vacation_ranges,
    available_weeks,
    clear_week,
    is_on_vacation,
    monday_of,
    name_counts,
    person_display_name,
    person_full_name,
    remove_vacation_assignments,
    needs_rest_before,
    REST_LOOKBACK_DAYS,
    save_assignment,
    person_short_name,
    week_assignments,
    week_historical_novelties,
    week_novelties,
)


DAYS = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")
MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
CONTENT_TEMPLATE = "content_template"


def _record_change(request, action, details=""):
    remote_addr = request.META.get("REMOTE_ADDR", "")
    try:
        ip_address = str(ipaddress.ip_address(remote_addr))
    except (TypeError, ValueError):
        ip_address = None
    user = request.user if getattr(request, "user", None) and request.user.is_authenticated else None
    AuditLog.objects.create(
        user=user,
        ip_address=ip_address,
        action=action,
        details=details,
    )


def render_screen(request, template, context=None, status=200):
    context = context or {}
    context[CONTENT_TEMPLATE] = template
    context.setdefault("current_path", request.path)
    if request.headers.get("HX-Request") == "true":
        from django.shortcuts import render

        return render(request, template, context, status=status)
    from django.shortcuts import render

    return render(request, "base.html", context, status=status)


@app_login_required
def home(request):
    selected_week = request.GET.get("week")
    week_start = _parse_week(selected_week) if selected_week else monday_of(timezone.localdate())
    return redirect("schedule", week_start=week_start.isoformat())


def _parse_week(value):
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise Http404("La semana solicitada no es válida.") from exc
    return monday_of(parsed)


def _week_label(week_start):
    week_end = week_start + timedelta(days=6)
    start = f"{week_start.day} {MONTHS[week_start.month - 1]}"
    end = f"{week_end.day} {MONTHS[week_end.month - 1]}"
    span = f"{start} – {end}" if week_start.month != week_end.month else f"{week_start.day}–{week_end.day} {MONTHS[week_start.month - 1]}"
    return f"Semana {week_start.isocalendar().week:02d} · {span} {week_end.year}"


def _schedule_context(
    week_start,
    edit=None,
    form=None,
    message="",
    filter_key="all",
    branch_filter="",
    view="person",
    add=None,
):
    branch_filter = str(branch_filter or "").strip()
    branch_id = int(branch_filter) if branch_filter.isdigit() else None
    view_mode = "branch" if str(view).strip() == "branch" else "person"
    people = attach_vacation_ranges(
        Person.objects.filter(is_active=True, no_continua=False)
    )
    branches = list(Branch.objects.all())
    branch_options = [branch for branch in branches if branch.is_active]
    assignments = week_assignments(week_start)
    novelties = week_novelties(week_start)
    historical_novelties = week_historical_novelties(week_start)
    duplicate_names = name_counts(people)
    display_names = {
        person.pk: person_display_name(person, duplicate_names) for person in people
    }
    short_names = {person.pk: person_short_name(person) for person in people}
    today = timezone.localdate()
    days = [
        {
            "index": offset,
            "date": week_start + timedelta(days=offset),
            "label": DAYS[offset],
            "is_today": week_start + timedelta(days=offset) == today,
        }
        for offset in range(7)
    ]
    people_needing_rest = set()
    if view_mode == "person" and people:
        history = assignments_between(
            week_start - timedelta(days=REST_LOOKBACK_DAYS),
            week_start + timedelta(days=6),
        )
        history_by_day = {
            (assignment[0], assignment[1]): assignment for assignment in history
        }
        people_needing_rest = {
            person.pk
            for person in people
            if any(
                needs_rest_before(
                    history_by_day,
                    person.pk,
                    week_start + timedelta(days=offset),
                )
                for offset in range(7)
            )
        }
    no_rest_count = pending_cells = pending_people = 0
    rows = []
    for person in people:
        available_days = [day for day in days if not is_on_vacation(person, day["date"])]
        assigned = [assignments.get((person.pk, day["index"])) for day in available_days]
        assigned = [value for value in assigned if value is not None]
        rests = sum(
            1 for value in assigned if value["assignment_type"] == "rest"
        )
        missing = len(available_days) - len(assigned)
        has_pending = missing > 0
        alert = bool(available_days) and rests == 0
        pending_cells += missing
        pending_people += int(has_pending)
        no_rest_count += int(alert)
        if filter_key == "pending" and not has_pending:
            continue
        if filter_key == "no_rest" and not alert:
            continue
        if branch_id is not None and not any(
            value["branch_id"] == branch_id
            for (person_id, _), value in assignments.items()
            if person_id == person.pk
        ):
            continue
        rows.append({
            "person": person,
            "display_name": person_display_name(person, duplicate_names),
            "needs_rest": person.pk in people_needing_rest,
            "rests": rests,
            "alert": alert,
            "cells": [
                {
                    "day": day,
                    "assignment": assignments.get((person.pk, day["index"])),
                    "novelty": novelties.get((person.pk, day["index"])),
                    "historical_novelties": historical_novelties.get(
                        (person.pk, day["index"]), []
                    ),
                    "on_vacation": is_on_vacation(person, day["date"]),
                    "branch": next(
                        (branch for branch in branches
                         if assignments.get((person.pk, day["index"]), {}).get("branch_id") == branch.pk),
                        None,
                    ),
                }
                for day in days
            ],
        })

    branches_with_assignments = {
        value["branch_id"]
        for value in assignments.values()
        if value["branch_id"] is not None
    }
    branch_columns = [
        branch
        for branch in branches
        if branch.is_active or branch.pk in branches_with_assignments
    ]
    if branch_id is not None:
        branch_columns = [branch for branch in branch_columns if branch.pk == branch_id]

    branch_rows = []
    add_day = add_branch = add_date = None
    add_candidates = []
    if view_mode == "branch":
        people_by_id = {person.pk: person for person in people}
        assignments_by_slot = {}
        for (person_id, day_index), value in assignments.items():
            if person_id not in people_by_id:
                continue
            assignments_by_slot.setdefault(
                (day_index, value["branch_id"]), []
            ).append((person_id, value))

        for day in days:
            cells = []
            for branch in branch_columns:
                entries = [
                    {
                        "person": people_by_id[person_id],
                        "display_name": display_names[person_id],
                        "short_name": short_names[person_id],
                        "start_time": value["start_time"],
                        "end_time": value["end_time"],
                        "start_time_2": value["start_time_2"],
                        "end_time_2": value["end_time_2"],
                        "assignment_type": value["assignment_type"],
                        "novelty": novelties.get((person_id, day["index"])),
                    }
                    for person_id, value in assignments_by_slot.get(
                        (day["index"], branch.pk), []
                    )
                ]
                entries.sort(
                    key=lambda entry: (entry["person"].name.casefold(), entry["person"].pk)
                )
                cells.append({"branch": branch, "entries": entries})

            rest_entries = []
            for person_id, value in assignments_by_slot.get((day["index"], None), []):
                rest_entries.append({
                    "person": people_by_id[person_id],
                    "display_name": display_names[person_id],
                    "short_name": short_names[person_id],
                    "kind": value["assignment_type"],
                    "kind_label": {
                        "incapacity": "Incapacidad",
                        "absent": "No se presentó",
                    }.get(value["assignment_type"], "Descanso"),
                    "novelty": novelties.get((person_id, day["index"])),
                })
            for person in people:
                if (
                    is_on_vacation(person, day["date"])
                    and (person.pk, day["index"]) not in assignments
                ):
                    rest_entries.append({
                        "person": person,
                        "display_name": display_names[person.pk],
                        "short_name": short_names[person.pk],
                        "kind": "vacation",
                        "kind_label": "Vacaciones",
                        "novelty": novelties.get((person.pk, day["index"])),
                    })
            rest_entries.sort(
                key=lambda entry: (entry["person"].name.casefold(), entry["person"].pk)
            )
            branch_rows.append({
                "index": day["index"],
                "date": day["date"],
                "label": day["label"],
                "is_today": day["is_today"],
                "cells": cells,
                "rest_entries": rest_entries,
            })

    if add:
        add_branch_id, add_day_value = add
        if (
            0 <= add_day_value <= 6
            and (not add_branch_id or any(branch.pk == add_branch_id for branch in branches))
        ):
            add_day = add_day_value
            add_branch = next(
                (branch for branch in branches if branch.pk == add_branch_id), None
            )
            add_date = week_start + timedelta(days=add_day)
            candidates = [
                person
                for person in people
                if not is_on_vacation(person, add_date)
                and (person.pk, add_day) not in assignments
            ]
            recent_assignments = assignments_between(
                add_date - timedelta(days=REST_LOOKBACK_DAYS),
                add_date - timedelta(days=1),
            )
            recent_by_day = {
                (assignment[0], assignment[1]): assignment
                for assignment in recent_assignments
            }
            add_candidates = [
                {
                    "person": person,
                    "display_name": person_full_name(person),
                    "needs_rest": needs_rest_before(recent_by_day, person.pk, add_date),
                }
                for person in candidates
            ]

    edit_person = next(
        (person for person in people if edit and person.pk == edit[0]), None
    )
    all_weeks = {monday_of(value) for value in available_weeks()}
    all_weeks.update(week_start + timedelta(weeks=offset) for offset in range(-12, 27))
    all_weeks.add(monday_of(today))
    all_weeks.add(week_start)
    return {
        "week_start": week_start,
        "week_end": week_start + timedelta(days=6),
        "week_label": _week_label(week_start),
        "previous_week": (week_start - timedelta(days=7)).isoformat(),
        "next_week": (week_start + timedelta(days=7)).isoformat(),
        "today_week": monday_of(today).isoformat(),
        "is_current_week": week_start == monday_of(today),
        "week_options": sorted(all_weeks),
        "days": days,
        "rows": rows,
        "people_count": len(people),
        "pending_cells": pending_cells,
        "pending_people": pending_people,
        "no_rest_count": no_rest_count,
        "assigned_shifts_count": sum(
            1 for assignment in assignments.values() if assignment["branch_id"] is not None
        ),
        "active_novelties_count": len(novelties),
        "historical_novelties_count": sum(
            len(cell_novelties) for cell_novelties in historical_novelties.values()
        ),
        "filter_key": filter_key,
        "branch_filter": branch_filter,
        "view_mode": view_mode,
        "branch_view": view_mode == "branch",
        "branch_columns": branch_columns,
        "branch_rows": branch_rows,
        "add_day": add_day,
        "add_day_name": DAYS[add_day] if add_day is not None else "",
        "add_date": add_date,
        "add_branch": add_branch,
        "add_candidates": add_candidates,
        "edit": edit,
        "edit_person": edit_person,
        "edit_person_display_name": (
            person_full_name(edit_person) if edit_person else ""
        ),
        "edit_day": edit[1] if edit else None,
        "edit_day_name": DAYS[edit[1]] if edit else "",
        "edit_date": week_start + timedelta(days=edit[1]) if edit else None,
        "edit_branch": next(
            (
                branch
                for branch in branches
                if branch.pk
                == (assignments.get((edit[0], edit[1])) or {}).get("branch_id")
            ),
            None,
        )
        if edit
        else None,
        "edit_form": form,
        "branches": branches,
        "branch_options": branch_options,
        "message": message,
        "has_people": bool(people),
        "has_branches": bool(branch_options),
        "today": today,
        "week_route": "schedule",
        "novelties_mode": False,
    }


@app_login_required
def schedule(request, week_start):
    week_start = _parse_week(week_start)
    edit = None
    form = None
    edit_value = request.GET.get("edit", "") if user_can_edit(request.user) else ""
    if edit_value:
        try:
            person_id, day = map(int, edit_value.split("-", 1))
            if day not in range(7) or not Person.objects.filter(
                pk=person_id, is_active=True, no_continua=False
            ).exists():
                raise ValueError
            edit = (person_id, day)
            current = week_assignments(week_start).get(edit)
            preset_value = request.GET.get("preset_branch", "")
            preset_branch = (
                Branch.objects.filter(pk=int(preset_value), is_active=True).first()
                if preset_value.isdigit()
                else None
            )
            initial = {
                "status": "work",
                "branch": (
                    preset_branch.pk
                    if preset_branch
                    else Branch.objects.filter(is_active=True)
                    .order_by("name")
                    .values_list("pk", flat=True)
                    .first()
                ),
            }
            if current:
                initial = {
                    "status": current["assignment_type"],
                    "branch": current["branch_id"],
                    "start_time": current["start_time"] or "",
                    "end_time": current["end_time"] or "",
                    "start_time_2": current["start_time_2"] or "",
                    "end_time_2": current["end_time_2"] or "",
                }
            form = AssignmentForm(
                initial=initial,
                current_branch=(
                    current["branch_id"]
                    if current
                    else (preset_branch.pk if preset_branch else None)
                ),
            )
        except (ValueError, Person.DoesNotExist):
            raise Http404("La asignación solicitada no existe.")
    add = None
    add_value = request.GET.get("add", "") if user_can_edit(request.user) else ""
    if add_value:
        try:
            add_branch_id, add_day_value = map(int, add_value.split("-", 1))
            if (
                add_day_value not in range(7)
                or add_branch_id < 0
                or (
                    add_branch_id
                    and not Branch.objects.filter(pk=add_branch_id).exists()
                )
            ):
                raise ValueError
            add = (add_branch_id, add_day_value)
        except ValueError:
            raise Http404("La persona o el día solicitado no es válido.")
    context = _schedule_context(
        week_start, edit=edit, form=form, add=add,
        filter_key=request.GET.get("filter", "all"),
        branch_filter=request.GET.get("branch", ""),
        view=request.GET.get("view", "person"),
    )
    return render_screen(request, "schedule/content.html", context)


@app_login_required
def novelties(request):
    week_start = monday_of(timezone.localdate())
    return novelties_week(request, week_start.isoformat())


@app_login_required
def novelties_week(request, week_start):
    week_start = _parse_week(week_start)
    edit = None
    form = None
    edit_value = request.GET.get("edit", "") if user_can_edit(request.user) else ""
    if edit_value:
        try:
            person_id, day = map(int, edit_value.split("-", 1))
            if day not in range(7) or not Person.objects.filter(
                pk=person_id, is_active=True, no_continua=False
            ).exists():
                raise ValueError
            assignment = week_assignments(week_start).get((person_id, day))
            if assignment and assignment["branch_id"] is not None:
                edit = (person_id, day)
                current_novelty = week_novelties(week_start).get(edit)
                initial = {
                    "kind": current_novelty["kind"] if current_novelty else AssignmentNovelty.LATE_ARRIVAL,
                    "actual_start_time": current_novelty["actual_start_time"] if current_novelty else "",
                    "actual_start_time_2": current_novelty["actual_start_time_2"] if current_novelty else "",
                    "observation": current_novelty["observation"] if current_novelty else "",
                }
                form = LateArrivalForm(
                    initial=initial,
                    start_time=assignment["start_time"],
                    end_time=assignment["end_time"],
                    start_time_2=assignment["start_time_2"],
                    end_time_2=assignment["end_time_2"],
                    split_shift=assignment["assignment_type"] == "split_shift",
                )
        except (ValueError, Person.DoesNotExist):
            raise Http404("La asignación solicitada no existe.")
    context = _schedule_context(
        week_start,
        edit=edit,
        filter_key=request.GET.get("filter", "all"),
        branch_filter=request.GET.get("branch", ""),
    )
    context.update({
        "novelty_form": form,
        "novelties_mode": True,
        "week_route": "novelties_week",
    })
    return render_screen(request, "schedule/content.html", context)


@app_login_required
@edit_required
@require_POST
def novelty_save(request, week_start, person_id, day):
    week_start = _parse_week(week_start)
    if day not in range(7):
        raise Http404("El día solicitado no es válido.")
    try:
        Person.objects.get(pk=person_id, is_active=True, no_continua=False)
    except Person.DoesNotExist as exc:
        raise Http404("La persona solicitada no existe.") from exc
    assignment = week_assignments(week_start).get((person_id, day))
    if not assignment or assignment["branch_id"] is None:
        raise Http404("Solo se pueden registrar novedades en turnos asignados.")
    form = LateArrivalForm(
        request.POST,
        start_time=assignment["start_time"],
        end_time=assignment["end_time"],
        start_time_2=assignment["start_time_2"],
        end_time_2=assignment["end_time_2"],
        split_shift=assignment["assignment_type"] == "split_shift",
    )
    if form.is_valid():
        if form.cleaned_data["kind"] == LateArrivalForm.NO_NOVELTY:
            archive_novelties(AssignmentNovelty.objects.filter(
                week_start=week_start,
                person_id=person_id,
                day=day,
                archived_at__isnull=True,
            ))
            message = "Novedad conservada en el historial."
            action = "Novedad archivada"
        else:
            AssignmentNovelty.objects.filter(
                archived_at__isnull=True
            ).update_or_create(
                week_start=week_start,
                person_id=person_id,
                day=day,
                defaults={
                    "kind": form.cleaned_data["kind"],
                    "actual_start_time": form.cleaned_data["actual_start_time"],
                    "actual_start_time_2": form.cleaned_data.get("actual_start_time_2"),
                    "observation": form.cleaned_data["observation"],
                },
            )
            message = "Novedad guardada."
            action = "Novedad registrada"
        person = Person.objects.get(pk=person_id)
        novelty_kind = dict(AssignmentNovelty.KIND_CHOICES).get(
            form.cleaned_data["kind"], form.cleaned_data["kind"]
        )
        _record_change(
            request,
            action,
            f"{person.name} · {DAYS[day]} {week_start + timedelta(days=day):%d/%m/%Y} · {novelty_kind}",
        )
        context = _schedule_context(
            week_start,
            message=message,
            filter_key=request.POST.get("filter", "all"),
            branch_filter=request.POST.get("branch_filter", ""),
        )
        context.update({"novelties_mode": True, "week_route": "novelties_week"})
        return render_screen(request, "schedule/content.html", context)
    context = _schedule_context(
        week_start,
        edit=(person_id, day),
        filter_key=request.POST.get("filter", "all"),
        branch_filter=request.POST.get("branch_filter", ""),
    )
    context.update({
        "novelty_form": form,
        "novelties_mode": True,
        "week_route": "novelties_week",
    })
    return render_screen(request, "schedule/content.html", context)


@app_login_required
@edit_required
@require_POST
def novelty_history_delete(request, week_start, person_id, day):
    week_start = _parse_week(week_start)
    if day not in range(7):
        raise Http404("El día solicitado no es válido.")
    if not Person.objects.filter(pk=person_id, is_active=True, no_continua=False).exists():
        raise Http404("La persona solicitada no existe.")

    deleted_count, _ = AssignmentNovelty.objects.filter(
        week_start=week_start,
        person_id=person_id,
        day=day,
        archived_at__isnull=False,
    ).delete()
    if deleted_count:
        person = Person.objects.get(pk=person_id)
        _record_change(
            request,
            "Historial de novedades eliminado",
            f"{person.name} · {DAYS[day]} {week_start + timedelta(days=day):%d/%m/%Y} · {deleted_count} registro(s)",
        )
    message = (
        "Historial de la celda eliminado."
        if deleted_count
        else "La celda no tenía historial para eliminar."
    )
    context = _schedule_context(
        week_start,
        message=message,
        filter_key=request.POST.get("filter", "all"),
        branch_filter=request.POST.get("branch_filter", ""),
    )
    context.update({"novelties_mode": True, "week_route": "novelties_week"})
    return render_screen(request, "schedule/content.html", context)


def _assignment_log_description(assignment):
    if assignment is None:
        return "Sin asignación"
    if assignment["branch_id"] is None:
        if assignment["assignment_type"] == "incapacity":
            return "Incapacidad"
        if assignment["assignment_type"] == "absent":
            return "No se presentó"
        return "Descanso"
    branch_name = Branch.objects.filter(pk=assignment["branch_id"]).values_list(
        "name", flat=True
    ).first() or "Sucursal eliminada"
    time_range = f"{assignment['start_time']}–{assignment['end_time']}"
    if assignment.get("start_time_2") and assignment.get("end_time_2"):
        time_range += f" / {assignment['start_time_2']}–{assignment['end_time_2']}"
    return f"{branch_name} · {time_range}"


def _normalized_assignment(assignment):
    if assignment is None:
        return None
    return (
        assignment["branch_id"],
        assignment["start_time"],
        assignment["end_time"],
        assignment["assignment_type"],
        assignment.get("start_time_2"),
        assignment.get("end_time_2"),
    )


@app_login_required
@edit_required
@require_POST
def assignment_save(request, week_start, person_id, day):
    week_start = _parse_week(week_start)
    if day not in range(7):
        raise Http404("El día solicitado no es válido.")
    if not Person.objects.filter(pk=person_id, is_active=True, no_continua=False).exists():
        raise Http404("La persona solicitada no existe.")
    posted_branch = str(request.POST.get("branch", "")).strip()
    form = AssignmentForm(
        request.POST,
        current_branch=int(posted_branch) if posted_branch.isdigit() else None,
    )
    try:
        if form.is_valid():
            previous = week_assignments(week_start).get((person_id, day))
            if form.cleaned_data["status"] == "unassigned":
                updated = None
            elif form.cleaned_data["status"] == "rest":
                updated = {"branch_id": None, "start_time": None, "end_time": None}
                updated["assignment_type"] = "rest"
            elif form.cleaned_data["status"] in ("incapacity", "absent"):
                updated = {
                    "branch_id": None,
                    "start_time": None,
                    "end_time": None,
                    "assignment_type": form.cleaned_data["status"],
                    "start_time_2": None,
                    "end_time_2": None,
                }
            else:
                status = form.cleaned_data["status"]
                is_split_shift = status == "split_shift"
                updated = {
                    "branch_id": form.cleaned_data["branch"].pk,
                    "start_time": form.cleaned_data["start_time"],
                    "end_time": form.cleaned_data["end_time"],
                    "assignment_type": status,
                    "start_time_2": (
                        form.cleaned_data["start_time_2"] if is_split_shift else None
                    ),
                    "end_time_2": (
                        form.cleaned_data["end_time_2"] if is_split_shift else None
                    ),
                }
            save_assignment(week_start, person_id, day, form)
            person = Person.objects.get(pk=person_id)
            assigned_date = week_start + timedelta(days=day)
            if _normalized_assignment(previous) != _normalized_assignment(updated):
                if previous is not None and updated is not None:
                    action = "Turno actualizado"
                    assignment_details = (
                        f"Antes: {_assignment_log_description(previous)} → "
                        f"Ahora: {_assignment_log_description(updated)}"
                    )
                elif updated is None:
                    action = "Turno eliminado"
                    assignment_details = (
                        f"Antes: {_assignment_log_description(previous)} → "
                        "Ahora: Sin asignación"
                    )
                elif form.cleaned_data["status"] == "rest":
                    action = "Descanso asignado"
                    assignment_details = f"Antes: Sin asignación → Ahora: {_assignment_log_description(updated)}"
                elif form.cleaned_data["status"] == "incapacity":
                    action = "Incapacidad asignada"
                    assignment_details = f"Antes: Sin asignación → Ahora: {_assignment_log_description(updated)}"
                elif form.cleaned_data["status"] == "absent":
                    action = "No se presentó asignado"
                    assignment_details = f"Antes: Sin asignación → Ahora: {_assignment_log_description(updated)}"
                else:
                    action = "Turno guardado"
                    assignment_details = f"Antes: Sin asignación → Ahora: {_assignment_log_description(updated)}"
                _record_change(
                    request,
                    action,
                    f"{person.name} · {DAYS[day]} {assigned_date:%d/%m/%Y} · {assignment_details}",
                )
            return render_screen(
                request, "schedule/content.html",
                _schedule_context(
                    week_start, message="Turno actualizado.",
                    branch_filter=request.POST.get("branch_filter", ""),
                    view=request.POST.get("view", "person"),
                ),
            )
    except ValueError as exc:
        form.add_error(None, str(exc))
    return render_screen(
        request, "schedule/content.html",
        _schedule_context(
            week_start, edit=(person_id, day), form=form,
            branch_filter=request.POST.get("branch_filter", ""),
            view=request.POST.get("view", "person"),
        ),
    )


@app_login_required
@edit_required
@require_POST
def schedule_clear(request, week_start):
    week_start = _parse_week(week_start)
    clear_week(week_start)
    _record_change(request, "Semana vaciada", f"Semana del {week_start:%d/%m/%Y}")
    return render_screen(
        request, "schedule/content.html",
        _schedule_context(week_start, message="Se vaciaron los turnos de la semana."),
    )


@app_login_required
def people(request):
    can_edit = user_can_edit(request.user)
    query = request.GET.get("q", "").strip()
    hide_vacations = (
        "hide_vacations" not in request.GET
        or "1" in request.GET.getlist("hide_vacations")
    )
    editing = request.GET.get("edit") if can_edit else None
    person = None
    if editing:
        try:
            person = Person.objects.get(pk=int(editing))
        except (ValueError, Person.DoesNotExist) as exc:
            raise Http404("La persona solicitada no existe.") from exc
    form = PersonForm(person=person)
    message = request.GET.get("message", "")
    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden(READONLY_MESSAGE)
        person_id = request.POST.get("person_id", "").strip()
        if person_id:
            try:
                person = Person.objects.get(pk=int(person_id))
            except (ValueError, Person.DoesNotExist) as exc:
                raise Http404("La persona solicitada no existe.") from exc
        form = PersonForm(request.POST, person=person)
        if form.is_valid():
            cleaned = form.cleaned_data
            is_new_person = person is None
            removed = 0
            with transaction.atomic():
                if person is None:
                    person = Person()
                elif person.vacation_start and person.vacation_end:
                    VacationPeriod.objects.get_or_create(
                        person_id=person.pk,
                        start_date=person.vacation_start,
                        end_date=person.vacation_end,
                    )
                person.surnames = cleaned["surnames"]
                person.given_names = cleaned["given_names"]
                person.name = cleaned["full_name"]
                person.dni = cleaned["dni"]
                person.vacation_start = cleaned["vacation_start"]
                person.vacation_end = cleaned["vacation_end"]
                person.save()
                if person.vacation_start and person.vacation_end:
                    VacationPeriod.objects.get_or_create(
                        person_id=person.pk,
                        start_date=person.vacation_start,
                        end_date=person.vacation_end,
                    )
                    removed = remove_vacation_assignments(
                        person, person.vacation_start, person.vacation_end
                    )
            details = person.name
            if person.vacation_start and person.vacation_end:
                details += (
                    f" · Vacaciones {person.vacation_start:%d/%m/%Y}–"
                    f"{person.vacation_end:%d/%m/%Y}"
                )
            if removed:
                details += f" · {removed} turno(s) retirado(s)"
            _record_change(
                request,
                "Persona creada" if is_new_person else "Persona actualizada",
                details,
            )
            editing = None
            person = None
            form = PersonForm()
            message = "Persona guardada."
            if removed:
                message += f" Se quitaron {removed} turnos durante sus vacaciones."

    queryset = Person.objects.all()
    if query:
        queryset = queryset.filter(Q(name__icontains=query) | Q(dni__icontains=query))
    people_list = attach_vacation_ranges(queryset)
    week_start = monday_of(timezone.localdate())
    assignments = week_assignments(week_start)
    duplicate_names = name_counts(people_list)
    for person_item in people_list:
        person_item.vacation_periods_display = person_item._vacation_ranges
        week_values = [
            assignments.get((person_item.pk, day))
            for day in range(7)
            if not is_on_vacation(person_item, week_start + timedelta(days=day))
        ]
        week_values = [value for value in week_values if value is not None]
        person_item.week_work = sum(1 for value in week_values if value["branch_id"] is not None)
        person_item.week_rest = sum(
            1 for value in week_values if value["assignment_type"] == "rest"
        )
        person_item.display_name = person_display_name(person_item, duplicate_names)
    return render_screen(request, "people/content.html", {
        "people": people_list,
        "query": query,
        "editing": editing,
        "editing_person": person,
        "form": form,
        "message": message,
        "week_label": _week_label(week_start),
        "total_people": Person.objects.count(),
        "active_people": Person.objects.filter(is_active=True).count(),
        "inactive_people": Person.objects.filter(is_active=False).count(),
        "stopped_people": Person.objects.filter(is_active=True, no_continua=True).count(),
        "hide_vacations": hide_vacations,
    })


@app_login_required
@edit_required
@require_POST
def person_toggle_active(request, person_id):
    try:
        person = Person.objects.get(pk=person_id)
    except Person.DoesNotExist as exc:
        raise Http404("La persona solicitada no existe.") from exc
    person.is_active = not person.is_active
    person.save(update_fields=("is_active",))
    if person.is_active:
        _record_change(request, "Persona habilitada", person.name)
        message = f"{person.name} vuelve a aparecer en las grillas y el análisis."
    else:
        _record_change(request, "Persona deshabilitada", person.name)
        message = (
            f"{person.name} quedó oculta de las grillas y el análisis. "
            "Sus turnos e historial se conservan."
        )
    if request.headers.get("HX-Request") != "true":
        return redirect("people")
    request.method = "GET"
    request.GET = request.GET.copy()
    request.GET["message"] = message
    return people(request)


@app_login_required
@edit_required
@require_POST
def person_toggle_continues(request, person_id):
    try:
        person = Person.objects.get(pk=person_id)
    except Person.DoesNotExist as exc:
        raise Http404("La persona solicitada no existe.") from exc
    person.no_continua = not person.no_continua
    person.save(update_fields=("no_continua",))
    if person.no_continua:
        _record_change(request, "Persona marcada como no continúa", person.name)
        message = (
            f"{person.name} ya no aparece en las grillas, pero sigue en el análisis. "
            "Sus turnos se conservan."
        )
    else:
        _record_change(request, "Persona vuelve a continuar", person.name)
        message = f"{person.name} vuelve a aparecer en las grillas."
    if request.headers.get("HX-Request") != "true":
        return redirect("people")
    request.method = "GET"
    request.GET = request.GET.copy()
    request.GET["message"] = message
    return people(request)


@app_login_required
@edit_required
@require_POST
def vacation_period_delete(request, person_id, period_id):
    try:
        person = Person.objects.get(pk=person_id)
    except Person.DoesNotExist as exc:
        raise Http404("La persona solicitada no existe.") from exc
    try:
        period = VacationPeriod.objects.get(pk=period_id, person_id=person.pk)
    except VacationPeriod.DoesNotExist as exc:
        raise Http404("El periodo de vacaciones solicitado no existe.") from exc

    period_start, period_end = period.start_date, period.end_date
    with transaction.atomic():
        if (
            person.vacation_start == period.start_date
            and person.vacation_end == period.end_date
        ):
            person.vacation_start = None
            person.vacation_end = None
            person.save(update_fields=("vacation_start", "vacation_end"))
        period.delete()
    _record_change(
        request,
        "Vacaciones eliminadas",
        f"{person.name} · {period_start:%d/%m/%Y}–{period_end:%d/%m/%Y}",
    )

    if request.headers.get("HX-Request") != "true":
        return redirect("people")
    request.method = "GET"
    request.GET = request.GET.copy()
    request.GET["message"] = "Periodo de vacaciones eliminado."
    return people(request)


@app_login_required
def branches(request):
    can_edit = user_can_edit(request.user)
    editing = request.GET.get("edit") if can_edit else None
    branch = None
    if editing:
        try:
            branch = Branch.objects.get(pk=int(editing))
        except (ValueError, Branch.DoesNotExist) as exc:
            raise Http404("La sucursal solicitada no existe.") from exc
    form = BranchForm(branch=branch)
    message = ""
    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden(READONLY_MESSAGE)
        branch_id = request.POST.get("branch_id", "").strip()
        if branch_id:
            try:
                branch = Branch.objects.get(pk=int(branch_id))
            except (ValueError, Branch.DoesNotExist) as exc:
                raise Http404("La sucursal solicitada no existe.") from exc
        form = BranchForm(request.POST, branch=branch)
        if form.is_valid():
            is_new_branch = branch is None
            branch = branch or Branch()
            branch.name = form.cleaned_data["name"]
            branch.color = form.cleaned_data["color"]
            try:
                branch.save()
            except IntegrityError:
                form.add_error("name", "Ya existe una sucursal con ese nombre.")
            else:
                _record_change(
                    request,
                    "Sucursal creada" if is_new_branch else "Sucursal actualizada",
                    branch.name,
                )
                message = "Sucursal guardada."
                branch = None
                editing = None
                form = BranchForm()

    branches_list = list(Branch.objects.all())
    week_start = monday_of(timezone.localdate())
    assignments = week_assignments(week_start)
    query = request.GET.get("q", "").strip()
    if query:
        branches_list = [item for item in branches_list if query.casefold() in item.name.casefold()]
    for branch_item in branches_list:
        matching = [value for value in assignments.values() if value["branch_id"] == branch_item.pk]
        branch_item.week_shifts = len(matching)
        branch_item.week_people = len({
            person_id for (person_id, _), value in assignments.items()
            if value["branch_id"] == branch_item.pk
        })
    return render_screen(request, "branches/content.html", {
        "branches": branches_list,
        "query": query,
        "editing": editing,
        "editing_branch": branch,
        "form": form,
        "message": request.GET.get("message", message),
        "week_label": _week_label(week_start),
        "active_branches": sum(1 for item in Branch.objects.all() if item.is_active),
        "inactive_branches": sum(1 for item in Branch.objects.all() if not item.is_active),
    })


@app_login_required
@edit_required
@require_POST
def branch_toggle_active(request, branch_id):
    try:
        branch = Branch.objects.get(pk=branch_id)
    except Branch.DoesNotExist as exc:
        raise Http404("La sucursal solicitada no existe.") from exc
    branch.is_active = not branch.is_active
    branch.save(update_fields=("is_active",))
    if branch.is_active:
        _record_change(request, "Sucursal habilitada", branch.name)
        message = f"{branch.name} vuelve a estar disponible para asignar turnos."
    else:
        _record_change(request, "Sucursal deshabilitada", branch.name)
        message = (
            f"{branch.name} quedó fuera del selector de turnos. "
            "Los turnos ya asignados se conservan."
        )
    if request.headers.get("HX-Request") == "true":
        request.method = "GET"
        request.GET = request.GET.copy()
        request.GET["message"] = message
        return branches(request)
    return redirect("branches")


def _parse_log_date(value):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@app_login_required
def logs(request):
    start_date = _parse_log_date(request.GET.get("start", "").strip())
    end_date = _parse_log_date(request.GET.get("end", "").strip())
    if start_date and end_date and end_date < start_date:
        start_date, end_date = end_date, start_date
    person_filter = request.GET.get("person", "").strip()
    user_filter = request.GET.get("user", "").strip()
    queryset = AuditLog.objects.select_related("user")
    if start_date:
        queryset = queryset.filter(created_at__date__gte=start_date)
    if end_date:
        queryset = queryset.filter(created_at__date__lte=end_date)
    if person_filter:
        queryset = queryset.filter(details__startswith=person_filter)
    if user_filter == "__none__":
        queryset = queryset.filter(user__isnull=True)
    elif user_filter:
        queryset = queryset.filter(user__username=user_filter)
    paginator = Paginator(queryset, 50)
    page_obj = paginator.get_page(request.GET.get("page"))
    filter_query = urlencode({
        key: value
        for key, value in (
            ("start", start_date.isoformat() if start_date else ""),
            ("end", end_date.isoformat() if end_date else ""),
            ("person", person_filter),
            ("user", user_filter),
        )
        if value
    })
    user_options = list(
        User.objects.order_by("username").values_list("username", flat=True)
    )
    return render_screen(request, "logs/content.html", {
        "page_obj": page_obj,
        "start_value": start_date.isoformat() if start_date else "",
        "end_value": end_date.isoformat() if end_date else "",
        "person_filter": person_filter,
        "person_options": sorted({person.name for person in Person.objects.all()}),
        "user_filter": user_filter,
        "user_options": user_options,
        "has_filters": bool(filter_query),
        "filter_query": filter_query,
    })


def _analysis_period(request, default_fortnight="current"):
    today = timezone.localdate()
    month_value = request.GET.get("month", today.strftime("%Y-%m"))
    try:
        year, month = map(int, month_value.split("-"))
        if not 1 <= month <= 12:
            raise ValueError
    except ValueError as exc:
        raise Http404("El mes solicitado no es válido.") from exc
    if default_fortnight == "current":
        default_fortnight = "1" if today.day <= 15 else "2"
    fortnight = request.GET.get("fortnight", default_fortnight)
    if fortnight not in ("1", "2"):
        raise Http404("La quincena solicitada no es válida.")
    start_date = date(year, month, 1 if fortnight == "1" else 16)
    end_date = date(
        year,
        month,
        15 if fortnight == "1" else calendar.monthrange(year, month)[1],
    )
    return year, month, month_value, fortnight, start_date, end_date


@app_login_required
def analysis(request):
    year, month, month_value, fortnight, start_date, end_date = _analysis_period(request)
    people_list = list(Person.objects.filter(is_active=True))
    assignments = assignments_between(start_date, end_date)
    summaries, totals = summarize_period(people_list, assignments)
    duplicate_names = name_counts(people_list)
    for person in people_list:
        person.display_name = person_display_name(person, duplicate_names)
    return render_screen(request, "analysis/content.html", {
        "people": people_list,
        "summaries": summaries,
        "people_metrics": [
            (person, summaries[person.pk]) for person in people_list
        ],
        "totals": totals,
        "start_date": start_date,
        "end_date": end_date,
        "month_value": month_value,
        "fortnight": fortnight,
        "month_name": MONTHS[month - 1].title(),
        "day_shift_start": DAY_SHIFT_START_HOUR,
        "day_shift_end": DAY_SHIFT_END_HOUR,
        "regular_hours": REGULAR_DAY_MINUTES // 60,
        "lunch_minimum_hours": LUNCH_MINIMUM_SHIFT_MINUTES // 60,
        "lunch_window": (
            f"{LUNCH_START_MINUTES // 60:02d}:{LUNCH_START_MINUTES % 60:02d}"
            f"–{(LUNCH_END_MINUTES - 1) // 60:02d}:{(LUNCH_END_MINUTES - 1) % 60:02d}"
        ),
        "lunch_cutoff": f"{LUNCH_END_MINUTES // 60:02d}:00",
        "lunch_minutes": LUNCH_MINUTES,
    })


@app_login_required
def analysis_person_detail(request, person_id):
    try:
        person = Person.objects.get(pk=person_id, is_active=True)
    except Person.DoesNotExist as exc:
        raise Http404("La persona solicitada no existe.") from exc
    _, _, month_value, fortnight, start_date, end_date = _analysis_period(request)
    assignments = assignments_between(start_date, end_date)
    daily_metrics = assignment_period_metrics([person], assignments)
    summaries, _totals = summarize_period([person], assignments, daily_metrics)
    branches = {branch.pk: branch.name for branch in Branch.objects.all()}
    rows = assignment_detail_rows([person], assignments, daily_metrics, branches)
    duplicate_names = name_counts(Person.objects.filter(is_active=True))
    return render_screen(request, "analysis/_person_detail.html", {
        "person": person,
        "display_name": person_display_name(person, duplicate_names),
        "rows": rows,
        "summary": summaries[person.pk],
        "start_date": start_date,
        "end_date": end_date,
        "month_value": month_value,
        "fortnight": fortnight,
        "day_shift_start": DAY_SHIFT_START_HOUR,
        "day_shift_end": DAY_SHIFT_END_HOUR,
    })


def _parse_export_dates(request):
    try:
        start_date = date.fromisoformat(request.GET.get("start", ""))
        end_date = date.fromisoformat(request.GET.get("end", ""))
    except ValueError as exc:
        raise Http404("Selecciona un rango de fechas válido.") from exc
    if end_date < start_date:
        raise Http404("La fecha final debe ser igual o posterior a la inicial.")
    return start_date, end_date


@app_login_required
def schedule_export(request):
    from schedule_export import build_branch_schedule_workbook, build_schedule_workbook

    start_date, end_date = _parse_export_dates(request)
    view_mode = request.GET.get("view", "person")
    people_list = attach_vacation_ranges(
        Person.objects.filter(is_active=True, no_continua=False)
    )
    duplicate_names = {}
    for person in people_list:
        key = person.name.strip().lower()
        duplicate_names[key] = duplicate_names.get(key, 0) + 1
    people_for_export = [
        (person.pk, person_display_name(person, duplicate_names))
        for person in people_list
    ]
    assignments = assignments_between(start_date, end_date)
    vacations = {
        person.pk: [
            (period["start"].isoformat(), period["end"].isoformat())
            for period in person._vacation_ranges
        ]
        for person in people_list
        if person._vacation_ranges
    }
    if str(view_mode).strip() == "branch":
        branch_filter_value = str(request.GET.get("branch", "")).strip()
        branch_filter_id = (
            int(branch_filter_value) if branch_filter_value.isdigit() else None
        )
        branch_ids_with_assignments = {
            assignment[2] for assignment in assignments if assignment[2] is not None
        }
        branch_columns = [
            branch
            for branch in Branch.objects.all()
            if branch.is_active or branch.pk in branch_ids_with_assignments
        ]
        if branch_filter_id is not None:
            branch_columns = [
                branch for branch in branch_columns if branch.pk == branch_filter_id
            ]
        branch_people_for_export = [
            (
                person.pk,
                " ".join((person.given_names or "").split()[:2]) or person.name,
            )
            for person in people_list
        ]
        payload = build_branch_schedule_workbook(
            start_date,
            end_date,
            branch_people_for_export,
            assignments,
            [
                (branch.pk, branch.name, branch.color)
                for branch in branch_columns
            ],
            vacations,
        )
        filename = (
            f"grilla_turnos_sucursales_{start_date:%Y%m%d}_{end_date:%Y%m%d}.xlsx"
        )
    else:
        branch_map = {
            branch.pk: (branch.name, branch.color)
            for branch in Branch.objects.all()
        }
        payload = build_schedule_workbook(
            start_date, end_date, people_for_export,
            assignments, branch_map, vacations,
        )
        filename = f"grilla_turnos_{start_date:%Y%m%d}_{end_date:%Y%m%d}.xlsx"
    return workbook_response(payload, filename)


@app_login_required
def schedule_pdf(request):
    from schedule_pdf import build_branch_schedule_pdf

    start_date, end_date = _parse_export_dates(request)
    people_list = attach_vacation_ranges(
        Person.objects.filter(is_active=True, no_continua=False)
    )
    branch_filter_value = str(request.GET.get("branch", "")).strip()
    branch_filter_id = (
        int(branch_filter_value) if branch_filter_value.isdigit() else None
    )
    assignments = assignments_between(start_date, end_date)
    branch_ids_with_assignments = {
        assignment[2] for assignment in assignments if assignment[2] is not None
    }
    branch_columns = [
        branch
        for branch in Branch.objects.all()
        if branch.is_active or branch.pk in branch_ids_with_assignments
    ]
    if branch_filter_id is not None:
        branch_columns = [
            branch for branch in branch_columns if branch.pk == branch_filter_id
        ]
    people_for_pdf = [
        (
            person.pk,
            " ".join((person.given_names or "").split()[:2]) or person.name,
        )
        for person in people_list
    ]
    vacations = {
        person.pk: [
            (period["start"].isoformat(), period["end"].isoformat())
            for period in person._vacation_ranges
        ]
        for person in people_list
        if person._vacation_ranges
    }
    payload = build_branch_schedule_pdf(
        start_date,
        end_date,
        people_for_pdf,
        assignments,
        [
            (branch.pk, branch.name, branch.color)
            for branch in branch_columns
        ],
        vacations,
        branch_filter=branch_filter_id,
    )
    response = HttpResponse(payload, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="grilla_turnos_sucursales_'
        f'{start_date:%Y%m%d}_{end_date:%Y%m%d}.pdf"'
    )
    return response


@app_login_required
def novelties_export(request):
    from schedule_export import build_novelties_workbook

    start_date, end_date = _parse_export_dates(request)
    people = list(Person.objects.all())
    duplicate_names = name_counts(people)
    display_names = {
        person.pk: person_display_name(person, duplicate_names) for person in people
    }
    excluded_people = {
        person.pk
        for person in people
        if getattr(person, "no_continua", False) or not person.is_active
    }
    assignments = assignments_between(start_date, end_date)
    assignment_map = {
        (assignment[0], assignment[1]): assignment for assignment in assignments
    }
    branch_names = {branch.pk: branch.name for branch in Branch.objects.all()}
    kind_labels = dict(AssignmentNovelty.KIND_CHOICES)
    novelties = AssignmentNovelty.objects.filter(
        archived_at__isnull=True,
        week_start__gte=start_date - timedelta(days=6),
        week_start__lte=end_date,
    ).order_by("week_start", "day", "person_id")
    rows = []
    for novelty in novelties:
        if novelty.person_id in excluded_people:
            continue
        assigned_date = novelty.week_start + timedelta(days=novelty.day)
        if not start_date <= assigned_date <= end_date:
            continue
        assignment = assignment_map.get((assigned_date, novelty.person_id))
        branch_name = ""
        schedule = ""
        if assignment is not None:
            branch_id = assignment[2]
            if branch_id is not None:
                branch_name = branch_names.get(branch_id, "Sucursal eliminada")
            start_time = assignment[3]
            end_time = assignment[4]
            start_time_2 = assignment[9] if len(assignment) > 9 else None
            end_time_2 = assignment[10] if len(assignment) > 10 else None
            if start_time and end_time:
                schedule = f"{start_time}–{end_time}"
                if start_time_2 and end_time_2:
                    schedule += f" / {start_time_2}–{end_time_2}"
        rows.append({
            "date": assigned_date,
            "name": display_names.get(
                novelty.person_id, f"Persona {novelty.person_id}"
            ),
            "day": f"{DAYS[assigned_date.weekday()]} {assigned_date:%d/%m/%Y}",
            "kind": kind_labels.get(novelty.kind, novelty.kind),
            "branch": branch_name,
            "schedule": schedule,
            "actual_start_time": (
                novelty.actual_start_time.strftime("%H:%M")
                if novelty.actual_start_time else ""
            ),
            "actual_start_time_2": (
                novelty.actual_start_time_2.strftime("%H:%M")
                if novelty.actual_start_time_2 else ""
            ),
            "observation": novelty.observation,
        })
    rows.sort(key=lambda row: (row["date"], row["name"].casefold()))
    payload = build_novelties_workbook(start_date, end_date, rows)
    return workbook_response(
        payload, f"novedades_{start_date:%Y%m%d}_{end_date:%Y%m%d}.xlsx"
    )


@app_login_required
def analysis_export(request):
    _, _, _, _, start_date, end_date = _analysis_period(
        request, default_fortnight="1"
    )
    payload = fortnight_workbook(
        start_date, end_date, list(Person.objects.filter(is_active=True))
    )
    return workbook_response(payload, f"turnos_{start_date:%Y-%m}_{start_date.day:02d}-{end_date.day:02d}.xlsx")
