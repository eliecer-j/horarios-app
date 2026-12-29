import re
from datetime import date, datetime, time, timedelta
from io import BytesIO

from django.contrib import admin as django_admin
from django.contrib.auth.models import Group, User
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone
from django.urls import NoReverseMatch, reverse
from openpyxl import load_workbook

from .admin import BranchAdmin, PersonAdmin
from .exports import fortnight_workbook
from .forms import AssignmentForm, LateArrivalForm
from .metrics import (
    assignment_period_metrics,
    shift_metrics,
    shift_segments_metrics,
    shift_touches_lunch,
    summarize_period,
)
from .models import AssignmentNovelty, AuditLog, Branch, Person, VacationPeriod
from .permissions import READONLY_GROUP, user_can_edit
from .services import (
    assignments_between,
    clear_week,
    delete_branch,
    monday_of,
    short_person_name,
    week_assignments,
)
from .templatetags.schedule_tags import capitalize, signed_class


@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class LegacyDatabaseViewsTests(TestCase):
    def setUp(self):
        VacationPeriod.objects.all().delete()
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM assignments")
            cursor.execute("DELETE FROM branches")
            cursor.execute("DELETE FROM people")
        self.person = Person.objects.create(name="Ana Torres")
        self.branch = Branch.objects.create(name="Centro", color="#2F6FED")
        self.week_start = monday_of(date.today())
        self.user = User.objects.create_user("tester", password="test-pass-123")
        self.client.force_login(self.user)

    def test_schedule_page_renders_legacy_data(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        response = self.client.get(reverse("schedule", args=[self.week_start.isoformat()]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ana Torres")
        self.assertContains(response, "Centro")
        self.assertContains(response, "schedule-grid-scroll")
        self.assertContains(response, 'title="Ana Torres"', html=False)
        self.assertLess(
            response.content.index(b">Dom<span>"),
            response.content.index(b'class="rest-count-column">Descansos</th>'),
        )

    def test_current_day_column_is_highlighted(self):
        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertContains(response, "today-column")
        self.assertContains(response, 'aria-current="date"')

        other_week = self.week_start + timedelta(weeks=1)
        other_response = self.client.get(
            reverse("schedule", args=[other_week.isoformat()])
        )
        self.assertNotContains(other_response, "today-column")
        self.assertNotContains(other_response, 'aria-current="date"')

    def test_schedule_filters_rows_by_branch(self):
        other_person = Person.objects.create(name="Beto Ruiz")
        other_branch = Branch.objects.create(name="Norte", color="#EB5757")
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), other_person.pk, other_branch.pk],
            )

        filtered = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"branch": str(self.branch.pk)},
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Ana Torres")
        self.assertNotContains(filtered, "Beto Ruiz")
        self.assertContains(filtered, f'value="{self.branch.pk}" selected')
        self.assertContains(filtered, "Todas las sucursales")

        unfiltered = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
        )
        self.assertContains(unfiltered, "Ana Torres")
        self.assertContains(unfiltered, "Beto Ruiz")

    def test_branch_view_groups_shifts_by_day_and_branch(self):
        other_person = Person.objects.create(name="Beto Ruiz")
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '12:00', '20:00', 'work')",
                [self.week_start.isoformat(), other_person.pk, self.branch.pk],
            )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "branch-schedule-table")
        self.assertContains(response, "branch-heading-rotated")
        self.assertContains(response, "branch-name-text")
        self.assertContains(response, "Por sucursal")
        self.assertContains(response, "Sin sucursal")
        self.assertContains(response, "Ana Torres")
        self.assertContains(response, "Beto Ruiz")
        self.assertContains(response, "08:00–16:00")
        self.assertContains(response, "12:00–20:00")

    def test_person_form_stores_surnames_and_given_names(self):
        response = self.client.post(
            reverse("people"),
            {
                "surnames": "ARZUZA BAÑOS",
                "given_names": "NURIS ESTHER",
                "dni": "9001",
            },
        )
        self.assertEqual(response.status_code, 200)
        person = Person.objects.get(dni="9001")
        self.assertEqual(person.surnames, "ARZUZA BAÑOS")
        self.assertEqual(person.given_names, "NURIS ESTHER")
        self.assertEqual(person.name, "ARZUZA BAÑOS NURIS ESTHER")

        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), person.pk, self.branch.pk],
            )
        branch_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch"},
        )
        self.assertContains(branch_response, "Nuris Esther")

    def test_editing_legacy_person_prefills_split_names(self):
        response = self.client.get(
            reverse("people"), {"edit": self.person.pk}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].initial["surnames"], "Ana")
        self.assertEqual(response.context["form"].initial["given_names"], "Torres")

    def test_no_continua_person_is_hidden_from_grids_and_shown_in_analysis(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        self.person.no_continua = True
        self.person.save(update_fields=("no_continua",))

        schedule_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertNotContains(schedule_response, "Ana Torres")

        branch_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch"},
        )
        self.assertNotContains(branch_response, "Ana Torres")

        novelties_response = self.client.get(
            reverse("novelties_week", args=[self.week_start.isoformat()])
        )
        self.assertNotContains(novelties_response, "Ana Torres")

        analysis_response = self.client.get(reverse("analysis"))
        self.assertContains(analysis_response, "Ana Torres")

        grilla_response = self.client.get(
            reverse("schedule_export"),
            {"start": self.week_start.isoformat(), "end": self.week_start.isoformat()},
        )
        sheet = load_workbook(BytesIO(grilla_response.content), read_only=True).active
        first_column = [row[0] for row in sheet.iter_rows(values_only=True)]
        self.assertNotIn("Ana Torres", first_column)

    def test_person_toggle_continues_marks_and_logs(self):
        self.client.post(
            reverse("person_toggle_continues", args=[self.person.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.person.refresh_from_db()
        self.assertTrue(self.person.no_continua)
        self.assertTrue(
            AuditLog.objects.filter(
                action="Persona marcada como no continúa", details=self.person.name
            ).exists()
        )

        self.client.post(
            reverse("person_toggle_continues", args=[self.person.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.person.refresh_from_db()
        self.assertFalse(self.person.no_continua)
        self.assertTrue(
            AuditLog.objects.filter(
                action="Persona vuelve a continuar", details=self.person.name
            ).exists()
        )

    def test_short_person_name_uses_given_names(self):
        self.assertEqual(short_person_name("ARZUZA BAÑOS NURIS ESTHER"), "NURIS ESTHER")
        self.assertEqual(short_person_name("MALDONADO ELIECER"), "ELIECER")
        self.assertEqual(short_person_name("ARZUZA BAÑOS NURIS"), "NURIS")
        self.assertEqual(
            short_person_name("JIMENEZ PEREZ YANIRIS DEL CARMEN"),
            "YANIRIS DEL CARMEN",
        )
        self.assertEqual(short_person_name(""), "")

    def test_branch_view_shows_rests_in_unassigned_column(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, NULL, NULL, NULL, 'rest')",
                [self.week_start.isoformat(), self.person.pk],
            )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch"},
        )
        self.assertContains(response, "Sin sucursal")
        self.assertContains(response, "Ana Torres")
        self.assertContains(response, "Descanso")

    def test_branch_add_picker_lists_only_available_people(self):
        other_person = Person.objects.create(name="Beto Ruiz")
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch", "add": f"0-0"},
        )
        self.assertEqual(response.status_code, 200)
        candidate_names = [
            item["person"].name for item in response.context["add_candidates"]
        ]
        self.assertEqual(candidate_names, [other_person.name])
        self.assertContains(response, "branch-add-dialog")

    def test_branch_modals_show_given_names_before_surnames(self):
        person = Person.objects.create(
            name="ARZUZA BAÑOS NURIS ESTHER",
            surnames="ARZUZA BAÑOS",
            given_names="NURIS ESTHER",
        )
        add_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch", "add": "0-0"},
        )
        candidates = {
            item["person"].pk: item for item in add_response.context["add_candidates"]
        }
        self.assertEqual(
            candidates[person.pk]["display_name"], "NURIS ESTHER ARZUZA BAÑOS"
        )
        self.assertContains(add_response, "NURIS ESTHER ARZUZA BAÑOS")

        edit_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch", "edit": f"{person.pk}-0"},
        )
        self.assertContains(
            edit_response,
            '<h2 id="assignment-title">NURIS ESTHER ARZUZA BAÑOS</h2>',
        )

        person_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"edit": f"{person.pk}-0"},
        )
        self.assertContains(
            person_response,
            '<h2 id="assignment-title">ARZUZA BAÑOS NURIS ESTHER</h2>',
        )

    def _insert_day_assignment(self, assigned_date, person_id, branch_id, assignment_type):
        week_start = monday_of(assigned_date)
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    week_start.isoformat(),
                    person_id,
                    assigned_date.weekday(),
                    branch_id,
                    "08:00" if branch_id else None,
                    "16:00" if branch_id else None,
                    assignment_type,
                ],
            )

    def test_branch_add_picker_flags_seven_consecutive_work_days(self):
        target_date = self.week_start + timedelta(days=6)
        for offset in range(1, 8):
            self._insert_day_assignment(
                target_date - timedelta(days=offset),
                self.person.pk,
                self.branch.pk,
                "work",
            )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch", "add": "0-6"},
        )
        candidates = {item["person"].pk: item for item in response.context["add_candidates"]}
        self.assertTrue(candidates[self.person.pk]["needs_rest"])
        self.assertContains(response, "Debe descansar")

    def test_branch_add_picker_does_not_flag_with_a_rest_in_between(self):
        target_date = self.week_start + timedelta(days=6)
        for offset in range(1, 8):
            assignment_type = "rest" if offset == 4 else "work"
            branch_id = None if assignment_type == "rest" else self.branch.pk
            self._insert_day_assignment(
                target_date - timedelta(days=offset),
                self.person.pk,
                branch_id,
                assignment_type,
            )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch", "add": "0-6"},
        )
        candidates = {item["person"].pk: item for item in response.context["add_candidates"]}
        self.assertFalse(candidates[self.person.pk]["needs_rest"])

    def test_branch_add_picker_does_not_flag_fewer_days(self):
        target_date = self.week_start + timedelta(days=6)
        for offset in range(1, 4):
            self._insert_day_assignment(
                target_date - timedelta(days=offset),
                self.person.pk,
                self.branch.pk,
                "work",
            )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch", "add": "0-6"},
        )
        candidates = {item["person"].pk: item for item in response.context["add_candidates"]}
        self.assertFalse(candidates[self.person.pk]["needs_rest"])

    def test_person_grid_flags_active_streak_including_today(self):
        today = timezone.localdate()
        for offset in range(-5, 3):
            self._insert_day_assignment(
                today + timedelta(days=offset),
                self.person.pk,
                self.branch.pk,
                "work",
            )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        rows = {row["person"].pk: row for row in response.context["rows"]}
        self.assertTrue(rows[self.person.pk]["needs_rest"])
        self.assertContains(
            response,
            '<span class="rest-warning-badge">Debe descansar</span>',
            html=False,
        )

        other_week = self.client.get(
            reverse(
                "schedule",
                args=[(self.week_start + timedelta(weeks=1)).isoformat()],
            )
        )
        other_rows = {row["person"].pk: row for row in other_week.context["rows"]}
        self.assertTrue(other_rows[self.person.pk]["needs_rest"])

    def test_person_grid_does_not_flag_needs_rest_with_rest_in_between(self):
        today = timezone.localdate()
        for offset in range(-5, 3):
            assignment_type = "rest" if offset == -2 else "work"
            branch_id = None if assignment_type == "rest" else self.branch.pk
            self._insert_day_assignment(
                today + timedelta(days=offset),
                self.person.pk,
                branch_id,
                assignment_type,
            )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        rows = {row["person"].pk: row for row in response.context["rows"]}
        self.assertFalse(rows[self.person.pk]["needs_rest"])
        self.assertNotContains(response, "rest-warning-badge")

    def test_person_grid_clears_badge_when_gap_breaks_after_last_workday(self):
        today = timezone.localdate()
        for offset in range(-5, 3):
            self._insert_day_assignment(
                today + timedelta(days=offset),
                self.person.pk,
                self.branch.pk,
                "work",
            )
        self._insert_day_assignment(
            today + timedelta(days=4),
            self.person.pk,
            self.branch.pk,
            "work",
        )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        rows = {row["person"].pk: row for row in response.context["rows"]}
        self.assertFalse(rows[self.person.pk]["needs_rest"])
        self.assertNotContains(response, "rest-warning-badge")

    def test_person_grid_does_not_flag_a_streak_from_the_past(self):
        today = timezone.localdate()
        for offset in range(1, 8):
            self._insert_day_assignment(
                today - timedelta(days=offset),
                self.person.pk,
                self.branch.pk,
                "work",
            )

        past_week = monday_of(today - timedelta(days=14))
        response = self.client.get(
            reverse("schedule", args=[past_week.isoformat()])
        )
        rows = {row["person"].pk: row for row in response.context["rows"]}
        self.assertFalse(rows[self.person.pk]["needs_rest"])
        self.assertNotContains(response, "rest-warning-badge")

    def test_branch_add_picker_prefills_the_selected_branch(self):
        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {
                "view": "branch",
                "edit": f"{self.person.pk}-0",
                "preset_branch": str(self.branch.pk),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["edit_form"].initial["branch"], self.branch.pk
        )

    def test_saving_shift_keeps_the_branch_view(self):
        response = self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]),
            {
                "status": "work",
                "branch": self.branch.pk,
                "start_time": "08:00",
                "end_time": "16:00",
                "branch_filter": "",
                "view": "branch",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "branch-schedule-table")
        self.assertContains(response, "Ana Torres")

    def test_saving_shift_does_not_auto_filter_by_its_branch(self):
        other_person = Person.objects.create(name="Beto Ruiz")
        other_branch = Branch.objects.create(name="Norte", color="#EB5757")
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), other_person.pk, other_branch.pk],
            )

        response = self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]),
            {
                "status": "work",
                "branch": self.branch.pk,
                "start_time": "08:00",
                "end_time": "16:00",
                "branch_filter": "",
            },
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ana Torres")
        self.assertContains(response, "Beto Ruiz")

    def test_saving_shift_keeps_the_selected_branch_filter(self):
        other_person = Person.objects.create(name="Beto Ruiz")
        other_branch = Branch.objects.create(name="Norte", color="#EB5757")
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), other_person.pk, other_branch.pk],
            )

        response = self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 1]),
            {
                "status": "work",
                "branch": self.branch.pk,
                "start_time": "08:00",
                "end_time": "16:00",
                "branch_filter": str(other_branch.pk),
            },
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Beto Ruiz")
        self.assertNotContains(response, "Ana Torres")

    def test_pages_include_accessibility_basics(self):
        schedule_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertContains(schedule_response, "Saltar al contenido")
        self.assertContains(schedule_response, 'id="page-content" tabindex="-1"')
        self.assertContains(schedule_response, "Grilla semanal de turnos")
        self.assertContains(schedule_response, "sidebar-handle")
        self.assertContains(schedule_response, "sidebar-pin")
        self.assertContains(schedule_response, 'aria-label="Fijar menú"')

        pending_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"filter": "pending"},
        )
        self.assertContains(pending_response, 'aria-current="true"')

        logs_response = self.client.get(reverse("logs"))
        self.assertContains(logs_response, "Historial de cambios")
        self.assertContains(logs_response, 'scope="col"')

    def test_completed_vacation_days_remain_marked_in_past_week(self):
        week_start = monday_of(date(2020, 1, 6))
        self.person.vacation_start = date(2020, 1, 7)
        self.person.vacation_end = date(2020, 1, 8)
        self.person.save()

        response = self.client.get(
            reverse("schedule", args=[week_start.isoformat()])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.content.count(b'class="shift-cell vacation-cell">Vacaciones</span>'),
            2,
        )

    def test_new_vacation_period_preserves_previous_vacation_cells(self):
        first_start = date(2020, 1, 7)
        first_end = date(2020, 1, 8)
        second_start = date(2020, 2, 4)
        second_end = date(2020, 2, 5)
        self.person.vacation_start = first_start
        self.person.vacation_end = first_end
        self.person.save()

        response = self.client.post(
            reverse("people"),
            {
                "person_id": self.person.pk,
                "surnames": "Torres",
                "given_names": "Ana",
                "dni": "",
                "vacation_start": second_start.isoformat(),
                "vacation_end": second_end.isoformat(),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            set(
                VacationPeriod.objects.filter(person_id=self.person.pk).values_list(
                    "start_date", "end_date"
                )
            ),
            {(first_start, first_end), (second_start, second_end)},
        )
        for vacation_start in (first_start, second_start):
            week_start = monday_of(vacation_start)
            schedule_response = self.client.get(
                reverse("schedule", args=[week_start.isoformat()])
            )
            self.assertEqual(schedule_response.status_code, 200)
            self.assertEqual(
                schedule_response.content.count(
                    b'class="shift-cell vacation-cell">Vacaciones</span>'
                ),
                2,
            )

    def test_vacation_period_can_be_deleted_without_removing_other_periods(self):
        first_start = date(2020, 1, 7)
        first_end = date(2020, 1, 8)
        second_start = date(2020, 2, 4)
        second_end = date(2020, 2, 5)
        first_period = VacationPeriod.objects.create(
            person_id=self.person.pk,
            start_date=first_start,
            end_date=first_end,
        )
        second_period = VacationPeriod.objects.create(
            person_id=self.person.pk,
            start_date=second_start,
            end_date=second_end,
        )
        self.person.vacation_start = second_start
        self.person.vacation_end = second_end
        self.person.save()

        response = self.client.post(
            reverse(
                "vacation_period_delete",
                args=[self.person.pk, second_period.pk],
            ),
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(VacationPeriod.objects.filter(pk=first_period.pk).exists())
        self.assertFalse(VacationPeriod.objects.filter(pk=second_period.pk).exists())
        self.person.refresh_from_db()
        self.assertIsNone(self.person.vacation_start)
        self.assertIsNone(self.person.vacation_end)

        first_week = monday_of(first_start)
        response = self.client.get(
            reverse("schedule", args=[first_week.isoformat()])
        )
        self.assertEqual(
            response.content.count(
                b'class="shift-cell vacation-cell">Vacaciones</span>'
            ),
            2,
        )
        second_week = monday_of(second_start)
        response = self.client.get(
            reverse("schedule", args=[second_week.isoformat()])
        )
        self.assertEqual(
            response.content.count(
                b'class="shift-cell vacation-cell">Vacaciones</span>'
            ),
            0,
        )

    def test_rest_assignment_is_saved(self):
        response = self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]),
            {"status": "rest"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT branch_id, start_time, end_time FROM assignments "
                "WHERE week_start = %s AND person_id = %s AND day = 0",
                [self.week_start.isoformat(), self.person.pk],
            )
            self.assertEqual(cursor.fetchone(), (None, None, None))

    def test_incapacity_is_saved_displayed_and_counts_zero_worked_hours(self):
        response = self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]),
            {"status": "incapacity"},
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Incapacidad")
        assignment = week_assignments(self.week_start)[(self.person.pk, 0)]
        self.assertEqual(assignment["assignment_type"], "incapacity")
        self.assertIsNone(assignment["branch_id"])
        self.assertIsNone(assignment["start_time"])
        self.assertIsNone(assignment["end_time"])
        assignments = assignments_between(self.week_start, self.week_start)
        self.assertEqual(assignments[0][8], "incapacity")
        daily_metrics = assignment_period_metrics([self.person], assignments)
        summaries, _ = summarize_period([self.person], assignments, daily_metrics)
        self.assertEqual(daily_metrics, {})
        self.assertEqual(summaries[self.person.pk]["worked"], 0)
        workbook = load_workbook(
            BytesIO(fortnight_workbook(self.week_start, self.week_start, [self.person])),
            read_only=True,
        )
        self.assertEqual(workbook.active["C8"].value, "Incapacidad")
        self.assertEqual(workbook.active["F8"].value, 0)

        edit_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"edit": f"{self.person.pk}-0"},
        )
        self.assertEqual(edit_response.context["edit_form"]["status"].value(), "incapacity")

    def test_absent_is_saved_displayed_and_counts_zero_worked_hours(self):
        response = self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]),
            {"status": "absent"},
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No se presentó")
        assignment = week_assignments(self.week_start)[(self.person.pk, 0)]
        self.assertEqual(assignment["assignment_type"], "absent")
        self.assertIsNone(assignment["branch_id"])
        self.assertIsNone(assignment["start_time"])
        self.assertIsNone(assignment["end_time"])
        assignments = assignments_between(self.week_start, self.week_start)
        self.assertEqual(assignments[0][8], "absent")
        daily_metrics = assignment_period_metrics([self.person], assignments)
        summaries, _ = summarize_period([self.person], assignments, daily_metrics)
        self.assertEqual(daily_metrics, {})
        self.assertEqual(summaries[self.person.pk]["worked"], 0)
        self.assertEqual(summaries[self.person.pk]["days"], 0)
        workbook = load_workbook(
            BytesIO(fortnight_workbook(self.week_start, self.week_start, [self.person])),
            read_only=True,
        )
        self.assertEqual(workbook.active["C8"].value, "No se presentó")
        self.assertEqual(workbook.active["F8"].value, 0)

        export_response = self.client.get(
            reverse("schedule_export"),
            {"start": self.week_start.isoformat(), "end": self.week_start.isoformat()},
        )
        export_sheet = load_workbook(
            BytesIO(export_response.content), read_only=True
        ).active
        self.assertEqual(export_sheet["B3"].value, "No se presentó")
        self.assertEqual(export_sheet["C3"].value, 0)

        edit_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"edit": f"{self.person.pk}-0"},
        )
        self.assertEqual(edit_response.context["edit_form"]["status"].value(), "absent")

    def test_assignment_change_is_logged_with_ip_and_visible_in_logs(self):
        response = self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]),
            {
                "status": "work",
                "branch": self.branch.pk,
                "start_time": "08:00",
                "end_time": "16:00",
            },
            REMOTE_ADDR="203.0.113.7",
        )

        self.assertEqual(response.status_code, 200)
        entry = AuditLog.objects.get()
        self.assertEqual(entry.ip_address, "203.0.113.7")
        self.assertEqual(entry.action, "Turno guardado")
        self.assertIn("Ana Torres", entry.details)
        self.assertIn("Centro", entry.details)

        logs_response = self.client.get(reverse("logs"))
        self.assertEqual(logs_response.status_code, 200)
        self.assertContains(logs_response, "203.0.113.7")
        self.assertContains(logs_response, "Turno guardado")

    def test_assignment_update_logs_previous_and_new_shift(self):
        assignment_url = reverse(
            "assignment_save",
            args=[self.week_start.isoformat(), self.person.pk, 0],
        )
        initial_response = self.client.post(
            assignment_url,
            {
                "status": "work",
                "branch": self.branch.pk,
                "start_time": "08:00",
                "end_time": "16:00",
            },
        )
        self.assertEqual(initial_response.status_code, 200)

        updated_response = self.client.post(
            assignment_url,
            {
                "status": "work",
                "branch": self.branch.pk,
                "start_time": "09:00",
                "end_time": "17:00",
            },
            REMOTE_ADDR="203.0.113.8",
        )

        self.assertEqual(updated_response.status_code, 200)
        entry = AuditLog.objects.latest("pk")
        self.assertEqual(entry.ip_address, "203.0.113.8")
        self.assertEqual(entry.action, "Turno actualizado")
        self.assertIn("Antes: Centro · 08:00–16:00", entry.details)
        self.assertIn("Ahora: Centro · 09:00–17:00", entry.details)

    def test_unchanged_assignment_does_not_create_change_log(self):
        assignment_url = reverse(
            "assignment_save",
            args=[self.week_start.isoformat(), self.person.pk, 0],
        )
        payload = {
            "status": "work",
            "branch": self.branch.pk,
            "start_time": "08:00",
            "end_time": "16:00",
        }
        self.client.post(assignment_url, payload)
        self.client.post(assignment_url, payload)

        self.assertEqual(AuditLog.objects.count(), 1)

    def test_logs_require_login(self):
        self.client.logout()
        response = self.client.get(reverse("logs"))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_logs_can_be_filtered_by_date_range_and_person(self):
        january_entry = AuditLog.objects.create(
            ip_address="203.0.113.10",
            action="Turno guardado",
            details="Ana Torres · Lun 05/01/2026 · Centro · 08:00–16:00",
        )
        february_entry = AuditLog.objects.create(
            ip_address="203.0.113.11",
            action="Turno guardado",
            details="Ana Torres · Lun 02/02/2026 · Centro · 08:00–16:00",
        )
        other_person_entry = AuditLog.objects.create(
            ip_address="203.0.113.12",
            action="Turno guardado",
            details="Luis Pérez · Lun 05/01/2026 · Centro · 08:00–16:00",
        )
        AuditLog.objects.filter(pk=january_entry.pk).update(
            created_at=timezone.make_aware(datetime(2026, 1, 5, 10, 0))
        )
        AuditLog.objects.filter(pk=february_entry.pk).update(
            created_at=timezone.make_aware(datetime(2026, 2, 2, 10, 0))
        )
        AuditLog.objects.filter(pk=other_person_entry.pk).update(
            created_at=timezone.make_aware(datetime(2026, 1, 5, 11, 0))
        )

        response = self.client.get(
            reverse("logs"),
            {"start": "2026-01-01", "end": "2026-01-31", "person": "Ana Torres"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "203.0.113.10")
        self.assertNotContains(response, "203.0.113.11")
        self.assertNotContains(response, "203.0.113.12")

    def test_logs_with_invalid_or_inverted_dates_do_not_break(self):
        AuditLog.objects.create(
            ip_address="203.0.113.30",
            action="Turno guardado",
            details="Ana Torres · Lun 05/01/2026 · Centro · 08:00–16:00",
        )

        invalid_response = self.client.get(
            reverse("logs"), {"start": "no-es-fecha", "end": "2026-13-40"}
        )
        inverted_response = self.client.get(
            reverse("logs"), {"start": "2026-02-01", "end": "2026-01-01"}
        )

        self.assertEqual(invalid_response.status_code, 200)
        self.assertContains(invalid_response, "203.0.113.30")
        self.assertEqual(inverted_response.status_code, 200)

    def test_logs_pagination_keeps_active_filters(self):
        for index in range(51):
            AuditLog.objects.create(
                ip_address="203.0.113.20",
                action="Turno guardado",
                details=f"Ana Torres · registro {index}",
            )

        response = self.client.get(reverse("logs"), {"person": "Ana Torres"})

        self.assertContains(response, "page=2")
        self.assertContains(response, "person=Ana+Torres")

    def test_invalid_assignment_is_not_logged(self):
        response = self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]),
            {"status": "work", "branch": self.branch.pk, "start_time": "", "end_time": ""},
            REMOTE_ADDR="203.0.113.7",
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(AuditLog.objects.exists())

    def test_people_page_uses_legacy_table(self):
        response = self.client.get(reverse("people"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ana Torres")

    def test_people_search_swaps_only_results_container(self):
        Person.objects.create(name="Beto Ruiz")
        response = self.client.get(reverse("people"))
        self.assertContains(response, 'hx-target="#people-results"', html=False)
        self.assertContains(response, 'hx-select="#people-results"', html=False)
        self.assertContains(response, 'id="people-results"', html=False)

        filtered = self.client.get(
            reverse("people"), {"q": "Beto"}, HTTP_HX_REQUEST="true"
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Beto Ruiz")
        self.assertNotContains(filtered, "Ana Torres")
        self.assertContains(filtered, 'id="people-results"', html=False)

    def test_people_hide_vacations_by_default_and_can_be_shown(self):
        self.person.vacation_start = date(2026, 1, 5)
        self.person.vacation_end = date(2026, 1, 9)
        self.person.save()

        hidden = self.client.get(reverse("people"))
        self.assertContains(hidden, "Ocultar vacaciones")
        self.assertContains(hidden, 'value="1" checked')
        self.assertNotContains(hidden, "Vacaciones:")

        shown = self.client.get(reverse("people"), {"hide_vacations": "0"})
        self.assertContains(shown, "Vacaciones:")
        self.assertNotContains(shown, 'value="1" checked')

    def test_edit_person_form_loads_saved_vacation_dates(self):
        self.person.vacation_start = date(2026, 10, 12)
        self.person.vacation_end = date(2026, 10, 19)
        self.person.save()

        response = self.client.get(reverse("people"), {"edit": self.person.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="person-form-card"', html=False)
        self.assertContains(response, 'name="vacation_start" value="2026-10-12"', html=False)
        self.assertContains(response, 'name="vacation_end" value="2026-10-19"', html=False)

    def _insert_shift(self, person, day=0, branch=None):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, %s, %s, '08:00', '16:00', 'work')",
                [
                    self.week_start.isoformat(),
                    person.pk,
                    day,
                    (branch or self.branch).pk,
                ],
            )

    def test_disabled_person_is_hidden_from_schedule_and_novelties(self):
        self.person.is_active = False
        self.person.save()

        schedule_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertEqual(schedule_response.status_code, 200)
        self.assertNotContains(schedule_response, "Ana Torres")

        novelties_response = self.client.get(
            reverse("novelties_week", args=[self.week_start.isoformat()])
        )
        self.assertEqual(novelties_response.status_code, 200)
        self.assertNotContains(novelties_response, "Ana Torres")

    def test_disabled_person_is_hidden_from_analysis_and_exports(self):
        self._insert_shift(self.person)
        self.person.is_active = False
        self.person.save()
        month = self.week_start.strftime("%Y-%m")
        fortnight = "1" if self.week_start.day <= 15 else "2"

        analysis_response = self.client.get(
            reverse("analysis"), {"month": month, "fortnight": fortnight}
        )
        self.assertEqual(analysis_response.status_code, 200)
        self.assertNotContains(analysis_response, "Ana Torres")

        analysis_export = self.client.get(
            reverse("analysis_export"), {"month": month, "fortnight": fortnight}
        )
        self.assertEqual(analysis_export.status_code, 200)
        analysis_sheet = load_workbook(
            BytesIO(analysis_export.content), read_only=True
        ).active
        self.assertEqual(analysis_sheet["A3"].value, "TOTAL")

        schedule_export = self.client.get(
            reverse("schedule_export"),
            {"start": self.week_start.isoformat(), "end": self.week_start.isoformat()},
        )
        self.assertEqual(schedule_export.status_code, 200)
        schedule_sheet = load_workbook(
            BytesIO(schedule_export.content), read_only=True
        ).active
        self.assertIsNone(schedule_sheet["A3"].value)

    def test_disabled_person_keeps_assignments_and_can_be_reenabled(self):
        self._insert_shift(self.person)

        toggle = self.client.post(
            reverse("person_toggle_active", args=[self.person.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(toggle.status_code, 200)
        self.assertContains(toggle, "Deshabilitada")
        self.person.refresh_from_db()
        self.assertFalse(self.person.is_active)
        self.assertIn((self.person.pk, 0), week_assignments(self.week_start))
        self.assertTrue(
            AuditLog.objects.filter(action="Persona deshabilitada", details="Ana Torres").exists()
        )

        schedule_after_disable = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertNotContains(schedule_after_disable, "Ana Torres")

        reenable = self.client.post(
            reverse("person_toggle_active", args=[self.person.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(reenable.status_code, 200)
        self.person.refresh_from_db()
        self.assertTrue(self.person.is_active)
        self.assertContains(reenable, "Ana Torres")
        self.assertContains(reenable, "1 activas · 0 deshabilitadas")
        schedule_after_reenable = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertContains(schedule_after_reenable, "Ana Torres")
        self.assertContains(schedule_after_reenable, "Centro")
        self.assertTrue(
            AuditLog.objects.filter(action="Persona habilitada", details="Ana Torres").exists()
        )

    def test_disabled_person_cannot_receive_new_assignments(self):
        self.person.is_active = False
        self.person.save()

        assignment_response = self.client.post(
            reverse(
                "assignment_save",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            {"status": "work", "branch": self.branch.pk, "start_time": "08:00", "end_time": "16:00"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(assignment_response.status_code, 404)

        novelty_response = self.client.post(
            reverse(
                "novelty_save",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            {"kind": "late_arrival", "actual_start_time": "08:30"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(novelty_response.status_code, 404)

    def test_people_page_shows_disabled_state_and_counts(self):
        self.person.is_active = False
        self.person.save()

        response = self.client.get(reverse("people"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ana Torres")
        self.assertContains(response, "Deshabilitada")
        self.assertContains(response, "0 activas · 1 deshabilitadas")
        self.assertContains(response, "Habilitar")

    def test_branches_page_uses_legacy_table(self):
        response = self.client.get(reverse("branches"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Centro")

    def test_logs_record_the_logged_in_username(self):
        self.client.post(
            reverse(
                "assignment_save",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            {
                "status": "work",
                "branch": self.branch.pk,
                "start_time": "08:00",
                "end_time": "16:00",
            },
        )
        entry = AuditLog.objects.latest("pk")
        self.assertEqual(entry.user, self.user)

        response = self.client.get(reverse("logs"))
        self.assertContains(response, "tester")

    def test_person_delete_route_is_removed(self):
        with self.assertRaises(NoReverseMatch):
            reverse("person_delete", args=[self.person.pk])

    def test_branch_delete_route_is_removed(self):
        with self.assertRaises(NoReverseMatch):
            reverse("branch_delete", args=[self.branch.pk])

    def test_branch_can_be_disabled_and_is_hidden_from_assignment_choices(self):
        response = self.client.post(
            reverse("branch_toggle_active", args=[self.branch.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.branch.refresh_from_db()
        self.assertFalse(self.branch.is_active)

        page = self.client.get(reverse("branches"))
        self.assertContains(page, "Deshabilitada")

        form = AssignmentForm()
        self.assertNotIn(self.branch, form.fields["branch"].queryset)

    def test_branch_can_be_reenabled(self):
        self.client.post(reverse("branch_toggle_active", args=[self.branch.pk]))
        self.client.post(reverse("branch_toggle_active", args=[self.branch.pk]))
        self.branch.refresh_from_db()
        self.assertTrue(self.branch.is_active)

    def test_htmx_requests_redirect_to_login_when_session_expires(self):
        self.client.logout()
        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 204)
        self.assertIn(reverse("login"), response["HX-Redirect"])

    def _readonly_user(self, username="solo_lectura"):
        group, _ = Group.objects.get_or_create(name=READONLY_GROUP)
        user = User.objects.create_user(username, password="test-pass-123")
        user.groups.add(group)
        return user

    def test_readonly_group_restricts_editing(self):
        readonly = self._readonly_user()
        self.assertTrue(readonly.groups.filter(name=READONLY_GROUP).exists())
        self.assertFalse(user_can_edit(readonly))
        self.assertTrue(user_can_edit(self.user))

    def test_readonly_user_can_view_all_screens(self):
        self.client.force_login(self._readonly_user())
        for name, args in (
            ("schedule", [self.week_start.isoformat()]),
            ("people", []),
            ("branches", []),
            ("analysis", []),
            ("novelties_week", [self.week_start.isoformat()]),
            ("logs", []),
        ):
            response = self.client.get(reverse(name, args=args))
            self.assertEqual(response.status_code, 200, name)

    def test_readonly_user_is_blocked_from_write_endpoints(self):
        self.client.force_login(self._readonly_user())
        cases = (
            (reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]), {"status": "rest"}),
            (reverse("schedule_clear", args=[self.week_start.isoformat()]), {}),
            (reverse("novelty_save", args=[self.week_start.isoformat(), self.person.pk, 0]), {"kind": "late_arrival", "actual_start_time": "08:30"}),
            (reverse("novelty_history_delete", args=[self.week_start.isoformat(), self.person.pk, 0]), {}),
            (reverse("person_toggle_active", args=[self.person.pk]), {}),
            (reverse("vacation_period_delete", args=[self.person.pk, 1]), {}),
            (reverse("branch_toggle_active", args=[self.branch.pk]), {}),
            (reverse("people"), {"name": "Nueva", "dni": ""}),
            (reverse("branches"), {"name": "Sucursal", "color": "#2F6FED"}),
        )
        for url, payload in cases:
            response = self.client.post(url, payload)
            self.assertEqual(response.status_code, 403, url)

    def test_readonly_user_cannot_open_the_editors(self):
        self.client.force_login(self._readonly_user())

        schedule_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"edit": f"{self.person.pk}-0"},
        )
        self.assertNotContains(schedule_response, 'id="assignment-dialog"')

        people_response = self.client.get(reverse("people"), {"new": "1"})
        self.assertNotContains(people_response, 'id="person-form-card"')

        branches_response = self.client.get(reverse("branches"), {"new": "1"})
        self.assertNotContains(branches_response, "Guardar sucursal")

    def test_readonly_user_sees_no_edit_controls(self):
        self.client.force_login(self._readonly_user())

        people_response = self.client.get(reverse("people"))
        self.assertNotContains(people_response, "Nueva persona")
        self.assertNotContains(people_response, "Deshabilitar")

        branches_response = self.client.get(reverse("branches"))
        self.assertNotContains(branches_response, "Nueva sucursal")

        schedule_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertNotContains(schedule_response, "?edit=")
        self.assertContains(schedule_response, "Solo lectura")

    def test_editor_still_sees_edit_controls(self):
        schedule_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertContains(schedule_response, "?edit=")
        self.assertNotContains(schedule_response, "Solo lectura")

    def test_assignment_editor_renders(self):
        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"edit": f"{self.person.pk}-0"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Guardar turno")
        self.assertEqual(response.context["edit_form"]["status"].value(), "work")
        self.assertEqual(response.context["edit_form"]["branch"].value(), self.branch.pk)
        self.assertContains(response, '<dialog id="assignment-dialog"', html=False)
        self.assertContains(response, 'placeholder="12:00"', html=False)
        self.assertContains(response, 'placeholder="17:00"', html=False)
        self.assertContains(response, "data-split-shift-field hidden", html=False)

    def test_grid_has_person_search_in_shifts_and_novelties(self):
        schedule_response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertEqual(schedule_response.status_code, 200)
        self.assertContains(schedule_response, "data-grid-search", html=False)
        self.assertContains(schedule_response, "data-person-search", html=False)
        self.assertContains(schedule_response, "Buscar persona")

        novelties_response = self.client.get(
            reverse("novelties_week", args=[self.week_start.isoformat()])
        )
        self.assertEqual(novelties_response.status_code, 200)
        self.assertContains(novelties_response, "data-grid-search", html=False)
        self.assertContains(novelties_response, "data-person-search", html=False)

    def test_assignment_form_accepts_dots_and_normalizes_hours(self):
        for raw_value in ("12:00", "12.00", "12,00", "1200"):
            with self.subTest(raw_value=raw_value):
                form = AssignmentForm(data={
                    "status": "work",
                    "branch": self.branch.pk,
                    "start_time": raw_value,
                    "end_time": "17:00",
                })
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.cleaned_data["start_time"], "12:00")

        single_digit_hour = AssignmentForm(data={
            "status": "work",
            "branch": self.branch.pk,
            "start_time": "9.30",
            "end_time": "17.00",
        })
        self.assertTrue(single_digit_hour.is_valid(), single_digit_hour.errors)
        self.assertEqual(single_digit_hour.cleaned_data["start_time"], "09:30")
        self.assertEqual(single_digit_hour.cleaned_data["end_time"], "17:00")

        for raw_value in ("25:00", "12:60", "abc"):
            with self.subTest(raw_value=raw_value):
                invalid_form = AssignmentForm(data={
                    "status": "work",
                    "branch": self.branch.pk,
                    "start_time": raw_value,
                    "end_time": "17:00",
                })
                self.assertFalse(invalid_form.is_valid())
                self.assertIn("Usa formato HH:MM.", invalid_form.errors["start_time"])

    def test_split_shift_form_requires_two_ordered_time_ranges(self):
        form = AssignmentForm(data={
            "status": "split_shift",
            "branch": self.branch.pk,
            "start_time": "10:00",
            "end_time": "14:00",
            "start_time_2": "17:00",
            "end_time_2": "18:30",
        })
        self.assertTrue(form.is_valid(), form.errors)

        missing_second_range = AssignmentForm(data={
            "status": "split_shift",
            "branch": self.branch.pk,
            "start_time": "10:00",
            "end_time": "14:00",
        })
        self.assertFalse(missing_second_range.is_valid())
        self.assertIn("start_time_2", missing_second_range.errors)
        self.assertIn("end_time_2", missing_second_range.errors)

        overlapping_ranges = AssignmentForm(data={
            "status": "split_shift",
            "branch": self.branch.pk,
            "start_time": "10:00",
            "end_time": "14:00",
            "start_time_2": "13:00",
            "end_time_2": "18:30",
        })
        self.assertFalse(overlapping_ranges.is_valid())
        self.assertIn("posterior a la primera salida", overlapping_ranges.errors["start_time_2"][0])

    def test_split_shift_saves_displays_and_excludes_break_from_analysis(self):
        week_start = monday_of(date(2026, 10, 7))
        assignment_url = reverse(
            "assignment_save",
            args=[week_start.isoformat(), self.person.pk, 0],
        )
        response = self.client.post(assignment_url, {
            "status": "split_shift",
            "branch": self.branch.pk,
            "start_time": "10:00",
            "end_time": "14:00",
            "start_time_2": "17:00",
            "end_time_2": "18:30",
        })
        self.assertEqual(response.status_code, 200)

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT assignment_type, start_time, end_time, start_time_2, end_time_2 "
                "FROM assignments WHERE week_start = %s AND person_id = %s AND day = 0",
                [week_start.isoformat(), self.person.pk],
            )
            self.assertEqual(
                cursor.fetchone(),
                ("split_shift", "10:00", "14:00", "17:00", "18:30"),
            )

        schedule_response = self.client.get(
            reverse("schedule", args=[week_start.isoformat()])
        )
        self.assertContains(schedule_response, "10:00–14:00 / 17:00–18:30")
        split_shift_editor = self.client.get(
            reverse("schedule", args=[week_start.isoformat()]),
            {"edit": f"{self.person.pk}-0"},
        )
        self.assertContains(split_shift_editor, "data-split-shift-field>", html=False)
        self.assertNotContains(
            split_shift_editor, "data-split-shift-field hidden", html=False
        )

        analysis_response = self.client.get(
            reverse("analysis"),
            {"month": "2026-10", "fortnight": "1"},
        )
        self.assertEqual(analysis_response.status_code, 200)
        self.assertAlmostEqual(
            analysis_response.context["summaries"][self.person.pk]["worked"],
            5.5,
        )

        export_response = self.client.get(
            reverse("analysis_export"),
            {"month": "2026-10", "fortnight": "1"},
        )
        workbook = load_workbook(BytesIO(export_response.content), read_only=True)
        sheet = workbook.active
        self.assertAlmostEqual(sheet["C3"].value, 5.5)
        self.assertEqual(sheet["D8"].value, "10:00 / 17:00")
        self.assertEqual(sheet["E8"].value, "14:00 / 18:30")
        self.assertAlmostEqual(sheet["F8"].value, 5.5)

        schedule_export_response = self.client.get(
            reverse("schedule_export"),
            {"start": week_start.isoformat(), "end": week_start.isoformat()},
        )
        schedule_workbook = load_workbook(
            BytesIO(schedule_export_response.content), read_only=True
        )
        self.assertEqual(
            schedule_workbook.active["B3"].value,
            "Centro\n10:00–14:00 / 17:00–18:30",
        )

    def test_analysis_page_renders_for_logged_in_user(self):
        response = self.client.get(
            reverse("analysis"),
            {"month": self.week_start.strftime("%Y-%m"), "fortnight": "1"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Horas trabajadas")
        self.assertContains(response, "Negativo: faltante contra la jornada de 7 h")
        self.assertContains(response, "Positivo: horas extra")
        self.assertContains(response, "Horas extra netas sobre 7 h trabajadas")
        self.assertContains(response, "turnos de 6 h o más")
        self.assertContains(response, "empiecen antes de 14:00")
        self.assertContains(response, "13:00–13:59")

    def _analysis_params(self):
        return {
            "month": self.week_start.strftime("%Y-%m"),
            "fortnight": "1" if self.week_start.day <= 15 else "2",
        }

    def test_analysis_names_open_the_detail_modal(self):
        response = self.client.get(reverse("analysis"), self._analysis_params())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-analysis-person")
        self.assertContains(response, 'id="analysis-detail-slot"')
        self.assertContains(
            response,
            reverse("analysis_person_detail", args=[self.person.pk]),
        )

    def test_analysis_person_detail_requires_login(self):
        self.client.logout()
        response = self.client.get(
            reverse("analysis_person_detail", args=[self.person.pk]),
            self._analysis_params(),
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_analysis_person_detail_shows_day_by_day_rows(self):
        self._insert_shift(self.person)

        response = self.client.get(
            reverse("analysis_person_detail", args=[self.person.pk]),
            self._analysis_params(),
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="analysis-detail-dialog"')
        self.assertContains(response, "Ana Torres")
        self.assertContains(response, "Centro")
        self.assertContains(response, "08:00")
        self.assertContains(response, "16:00")
        self.assertContains(response, "7,00")
        self.assertEqual(response.context["summary"]["worked"], 7)
        self.assertEqual(len(response.context["rows"]), 1)

    def test_analysis_person_detail_respects_selected_period(self):
        self._insert_shift(self.person)

        response = self.client.get(
            reverse("analysis_person_detail", args=[self.person.pk]),
            {"month": "2020-01", "fortnight": "1"},
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["rows"], [])
        self.assertContains(response, "No hay turnos registrados en este período.")

    def test_analysis_person_detail_includes_non_work_rows(self):
        self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]),
            {"status": "absent"},
            HTTP_HX_REQUEST="true",
        )

        response = self.client.get(
            reverse("analysis_person_detail", args=[self.person.pk]),
            self._analysis_params(),
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        rows = response.context["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["branch"], "No se presentó")
        self.assertTrue(rows[0]["is_non_work"])
        self.assertEqual(rows[0]["worked"], 0)

    def test_analysis_person_detail_marks_numeric_cells_for_selection(self):
        self._insert_shift(self.person)

        response = self.client.get(
            reverse("analysis_person_detail", args=[self.person.pk]),
            self._analysis_params(),
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-analysis-table")
        self.assertContains(response, "data-analysis-status")
        self.assertContains(response, "data-analysis-metrics")
        self.assertContains(response, 'data-metric="sum"')
        self.assertContains(response, "data-analysis-copy")
        self.assertContains(response, 'data-value="7.00"')
        self.assertContains(response, 'data-value="0.00"')

    def test_analysis_person_detail_keeps_modal_regions(self):
        self._insert_shift(self.person)

        response = self.client.get(
            reverse("analysis_person_detail", args=[self.person.pk]),
            self._analysis_params(),
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        for marker in (
            'class="modal-header"',
            'class="analysis-detail-summary"',
            'class="analysis-detail-scroll"',
            'class="analysis-detail-status"',
        ):
            self.assertIn(marker, body)
        self.assertLess(
            body.index("analysis-detail-summary"),
            body.index("analysis-detail-scroll"),
        )
        self.assertLess(
            body.index("analysis-detail-scroll"),
            body.index("analysis-detail-status"),
        )
        self.assertNotIn("modal-actions", body)
        self.assertContains(response, 'aria-label="Refrescar detalle"')
        self.assertContains(response, 'hx-target="closest dialog"')
        detail_url = reverse("analysis_person_detail", args=[self.person.pk])
        params = self._analysis_params()
        self.assertContains(
            response,
            f'{detail_url}?month={params["month"]}&amp;fortnight={params["fortnight"]}',
        )

    def test_analysis_person_detail_rejects_disabled_person(self):
        self.person.is_active = False
        self.person.save()

        response = self.client.get(
            reverse("analysis_person_detail", args=[self.person.pk]),
            self._analysis_params(),
        )

        self.assertEqual(response.status_code, 404)

    def test_novelties_requires_login(self):
        self.client.logout()
        response = self.client.get(
            reverse("novelties_week", args=[self.week_start.isoformat()])
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"],
            f"{reverse('login')}?next=%2Fnovedades%2F{self.week_start.isoformat()}%2F",
        )

    def test_login_returns_to_requested_novelties_grid(self):
        self.client.logout()
        target = reverse("novelties_week", args=[self.week_start.isoformat()])
        response = self.client.get(target)
        login_url = response["Location"]

        login_page = self.client.get(login_url)
        self.assertEqual(login_page.status_code, 200)
        self.assertContains(login_page, 'name="next" value="' + target + '"', html=False)

        response = self.client.post(
            login_url,
            {
                "username": "tester",
                "password": "test-pass-123",
                "next": target,
            },
        )
        self.assertRedirects(response, target, fetch_redirect_response=False)
        grid = self.client.get(target)
        self.assertEqual(grid.status_code, 200)
        self.assertContains(grid, "schedule-grid-scroll")

    def test_htmx_login_requests_full_page_reload_to_novelties(self):
        self.client.logout()
        target = reverse("novelties_week", args=[self.week_start.isoformat()])

        response = self.client.get(target, HTTP_HX_REQUEST="true")

        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            response["HX-Redirect"],
            f"{reverse('login')}?next=%2Fnovedades%2F{self.week_start.isoformat()}%2F",
        )

    def test_login_page_renders(self):
        self.client.logout()
        response = self.client.get(reverse("login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ingresar")
        self.assertContains(response, 'name="username"', html=False)
        self.assertContains(response, 'name="password"', html=False)

    def test_novelties_menu_renders_grid_without_redirect(self):

        response = self.client.get(reverse("novelties"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "schedule-grid-scroll")
        self.assertContains(response, "Novedades")
        self.assertContains(response, "MODO NOVEDADES")
        self.assertContains(response, "Ir a Turnos")
        self.assertContains(response, "Novedades activas")
        self.assertContains(response, 'title="Ana Torres"', html=False)
        self.assertNotContains(response, "Sin asignar")
        self.assertContains(response, "schedule-main-shell")

    def test_late_arrival_is_included_in_analysis_hours(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )

        page = self.client.get(
            reverse("novelties_week", args=[self.week_start.isoformat()]),
            {"edit": f"{self.person.pk}-0"},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Novedades")
        self.assertContains(page, "Llegada tarde")
        self.assertContains(page, "No se presentó")
        self.assertContains(page, "Calamidad")
        self.assertContains(page, 'data-novelty-kind-select', html=False)
        self.assertContains(page, 'type="text"', html=False)
        self.assertContains(page, 'placeholder="00:00"', html=False)
        self.assertContains(page, 'pattern="(?:[01]\\d|2[0-3])[:.,][0-5]\\d"', html=False)
        self.assertContains(page, 'data-time-input', html=False)
        self.assertContains(page, "Observación (opcional)")
        self.assertContains(page, "Horario del turno")
        self.assertContains(page, "08:00–16:00")
        self.assertContains(page, "Inicio programado 08:00")

        response = self.client.post(
            reverse(
                "novelty_save",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            {"kind": AssignmentNovelty.LATE_ARRIVAL, "actual_start_time": "09:30"},
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Llegada tarde")
        novelty = AssignmentNovelty.objects.get(
            week_start=self.week_start, person_id=self.person.pk, day=0
        )
        self.assertEqual(novelty.actual_start_time.strftime("%H:%M"), "09:30")
        assignments = assignments_between(self.week_start, self.week_start)
        self.assertEqual(assignments[0][5], "09:30")

        month = self.week_start.strftime("%Y-%m")
        fortnight = "1" if self.week_start.day <= 15 else "2"
        analysis = self.client.get(
            reverse("analysis"),
            {"month": month, "fortnight": fortnight},
        )
        self.assertEqual(analysis.status_code, 200)
        self.assertEqual(analysis.context["totals"]["worked"], 5.5)

        workbook_response = self.client.get(
            reverse("analysis_export"),
            {"month": month, "fortnight": fortnight},
        )
        workbook = load_workbook(BytesIO(workbook_response.content), read_only=True)
        self.assertEqual(workbook.active["C4"].value, 5.5)
        self.assertEqual(workbook.active["D8"].value, "09:30")

    def test_absence_and_calamity_do_not_add_worked_hours(self):
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, %s, %s, '08:00', '16:00', 'work')",
                [
                    (self.week_start.isoformat(), self.person.pk, day, self.branch.pk)
                    for day in (0, 1)
                ],
            )

        for day, kind, observation, badge in (
            (0, AssignmentNovelty.DID_NOT_ATTEND, "No avisó", "No se presentó"),
            (1, AssignmentNovelty.CALAMITY, "Emergencia familiar", "Calamidad"),
        ):
            with self.subTest(kind=kind):
                response = self.client.post(
                    reverse(
                        "novelty_save",
                        args=[self.week_start.isoformat(), self.person.pk, day],
                    ),
                    {"kind": kind, "observation": observation},
                    HTTP_HX_REQUEST="true",
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, badge)
                self.assertContains(response, observation)

                novelty = AssignmentNovelty.objects.get(
                    week_start=self.week_start, person_id=self.person.pk, day=day
                )
                self.assertIsNone(novelty.actual_start_time)
                self.assertEqual(novelty.observation, observation)

        assignments = assignments_between(self.week_start, self.week_start + timedelta(days=1))
        self.assertEqual(assignments[0][5:7], (None, AssignmentNovelty.DID_NOT_ATTEND))
        self.assertEqual(assignments[1][5:7], (None, AssignmentNovelty.CALAMITY))

        month = self.week_start.strftime("%Y-%m")
        fortnight = "1" if self.week_start.day <= 15 else "2"
        analysis = self.client.get(
            reverse("analysis"),
            {"month": month, "fortnight": fortnight},
        )
        metric = analysis.context["summaries"][self.person.pk]
        self.assertEqual(metric["days"], 0)
        self.assertEqual(metric["worked"], 0)

        workbook_response = self.client.get(
            reverse("analysis_export"),
            {"month": month, "fortnight": fortnight},
        )
        workbook = load_workbook(BytesIO(workbook_response.content), read_only=True)
        self.assertEqual(workbook.active["C3"].value, 0)
        self.assertEqual(workbook.active["F8"].value, 0)
        self.assertEqual(workbook.active["F9"].value, 0)
        self.assertIn("No se presentó", workbook.active["C8"].value)
        self.assertIn("Calamidad", workbook.active["C9"].value)
        self.assertEqual(workbook.active["J8"].value, "No avisó")
        self.assertEqual(workbook.active["J9"].value, "Emergencia familiar")

    def test_changing_shift_times_preserves_existing_novelty(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            actual_start_time="09:30",
        )

        response = self.client.post(
            reverse(
                "assignment_save",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            {
                "status": "work",
                "branch": self.branch.pk,
                "start_time": "09:00",
                "end_time": "17:00",
            },
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        novelty = AssignmentNovelty.objects.get()
        self.assertIsNone(novelty.archived_at)
        self.assertEqual(novelty.actual_start_time.strftime("%H:%M"), "09:30")
        assignments = assignments_between(self.week_start, self.week_start)
        self.assertEqual(assignments[0][5], "09:30")

        novelties_page = self.client.get(
            reverse("novelties_week", args=[self.week_start.isoformat()])
        )

        self.assertEqual(novelties_page.status_code, 200)
        self.assertContains(novelties_page, "Llegada tarde")
        self.assertNotContains(novelties_page, "Histórico ·")

    def test_changing_shift_branch_archives_outdated_novelty(self):
        other_branch = Branch.objects.create(name="Norte", color="#2F6FED")
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            actual_start_time="09:30",
        )

        response = self.client.post(
            reverse(
                "assignment_save",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            {
                "status": "work",
                "branch": other_branch.pk,
                "start_time": "08:00",
                "end_time": "16:00",
            },
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        novelty = AssignmentNovelty.objects.get()
        self.assertIsNotNone(novelty.archived_at)
        self.assertEqual(novelty.actual_start_time.strftime("%H:%M"), "09:30")

    def test_removing_shift_archives_associated_novelty(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            actual_start_time="09:30",
        )

        response = self.client.post(
            reverse(
                "assignment_save",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            {"status": "unassigned"},
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        novelty = AssignmentNovelty.objects.get()
        self.assertIsNotNone(novelty.archived_at)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT COUNT(*) FROM assignments "
                "WHERE week_start = %s AND person_id = %s AND day = 0",
                [self.week_start.isoformat(), self.person.pk],
            )
            self.assertEqual(cursor.fetchone()[0], 0)

        history_response = self.client.get(
            reverse("novelties_week", args=[self.week_start.isoformat()])
        )
        self.assertEqual(history_response.status_code, 200)
        self.assertContains(history_response, "Histórico · Llegada tarde")
        self.assertContains(history_response, "09:30")

    def test_selecting_no_novelty_archives_record_without_changing_shift(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            kind=AssignmentNovelty.CALAMITY,
            observation="Registro equivocado",
        )

        response = self.client.post(
            reverse(
                "novelty_save",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            {"kind": "", "actual_start_time": "", "observation": ""},
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Novedad conservada en el historial.")
        self.assertNotContains(response, "+ Calamidad")
        novelty = AssignmentNovelty.objects.get()
        self.assertIsNotNone(novelty.archived_at)
        self.assertEqual(novelty.observation, "Registro equivocado")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT branch_id, start_time, end_time FROM assignments "
                "WHERE week_start = %s AND person_id = %s AND day = 0",
                [self.week_start.isoformat(), self.person.pk],
            )
            self.assertEqual(cursor.fetchone(), (self.branch.pk, "08:00", "16:00"))

    def test_clearing_week_archives_novelties(self):
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            actual_start_time="09:30",
        )

        clear_week(self.week_start)

        novelty = AssignmentNovelty.objects.get()
        self.assertIsNotNone(novelty.archived_at)

    def test_deleting_branch_archives_associated_novelties(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            actual_start_time="09:30",
        )

        delete_branch(self.branch)

        novelty = AssignmentNovelty.objects.get()
        self.assertIsNotNone(novelty.archived_at)

    def test_admin_bulk_delete_person_removes_related_rows(self):
        VacationPeriod.objects.create(
            person_id=self.person.pk,
            start_date=self.week_start,
            end_date=self.week_start + timedelta(days=2),
        )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            actual_start_time="09:30",
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )

        request = RequestFactory().post("/admin/schedule/person/")
        PersonAdmin(Person, django_admin.site).delete_queryset(
            request, Person.objects.filter(pk=self.person.pk)
        )

        self.assertFalse(Person.objects.filter(pk=self.person.pk).exists())
        self.assertFalse(
            AssignmentNovelty.objects.filter(person_id=self.person.pk).exists()
        )
        self.assertFalse(
            VacationPeriod.objects.filter(person_id=self.person.pk).exists()
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM assignments WHERE person_id = %s",
                [self.person.pk],
            )
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_admin_bulk_delete_branch_archives_novelties_and_removes_assignments(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            actual_start_time="09:30",
        )

        request = RequestFactory().post("/admin/schedule/branch/")
        BranchAdmin(Branch, django_admin.site).delete_queryset(
            request, Branch.objects.filter(pk=self.branch.pk)
        )

        self.assertFalse(Branch.objects.filter(pk=self.branch.pk).exists())
        self.assertIsNotNone(AssignmentNovelty.objects.get().archived_at)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM assignments WHERE branch_id = %s",
                [self.branch.pk],
            )
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_history_can_be_deleted_for_one_cell_without_removing_current_novelty(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            actual_start_time="09:30",
            archived_at=timezone.now(),
        )
        current_novelty = AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            actual_start_time="10:00",
        )

        page = self.client.get(
            reverse("novelties_week", args=[self.week_start.isoformat()])
        )
        self.assertContains(page, "Borrar historial")

        response = self.client.post(
            reverse(
                "novelty_history_delete",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            HTTP_HX_REQUEST="true",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Historial de la celda eliminado.")
        self.assertFalse(
            AssignmentNovelty.objects.filter(archived_at__isnull=False).exists()
        )
        self.assertEqual(
            AssignmentNovelty.objects.get(archived_at__isnull=True).pk,
            current_novelty.pk,
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT branch_id, start_time, end_time FROM assignments "
                "WHERE week_start = %s AND person_id = %s AND day = 0",
                [self.week_start.isoformat(), self.person.pk],
            )
            self.assertEqual(cursor.fetchone(), (self.branch.pk, "08:00", "16:00"))

    def test_novelty_time_must_fall_after_shift_start(self):
        no_attendance_form = LateArrivalForm(
            data={
                "kind": AssignmentNovelty.DID_NOT_ATTEND,
                "actual_start_time": "",
                "observation": "No avisó",
            },
            start_time="08:00",
            end_time="16:00",
        )
        self.assertTrue(no_attendance_form.is_valid(), no_attendance_form.errors)

        dotted_format_form = LateArrivalForm(
            data={"kind": AssignmentNovelty.LATE_ARRIVAL, "actual_start_time": "9.30"},
            start_time="08:00",
            end_time="16:00",
        )
        self.assertTrue(dotted_format_form.is_valid(), dotted_format_form.errors)
        self.assertEqual(
            dotted_format_form.cleaned_data["actual_start_time"].strftime("%H:%M"),
            "09:30",
        )

        invalid_format_form = LateArrivalForm(
            data={"kind": AssignmentNovelty.LATE_ARRIVAL, "actual_start_time": "25.00"},
            start_time="08:00",
            end_time="16:00",
        )
        self.assertFalse(invalid_format_form.is_valid())

        form = LateArrivalForm(
            data={"kind": AssignmentNovelty.LATE_ARRIVAL, "actual_start_time": "07:30"},
            start_time="08:00",
            end_time="16:00",
        )
        self.assertFalse(form.is_valid())
        self.assertIn("posterior al inicio del turno", form.errors["actual_start_time"][0])

        overnight_form = LateArrivalForm(
            data={"kind": AssignmentNovelty.LATE_ARRIVAL, "actual_start_time": "00:30"},
            start_time="22:00",
            end_time="06:00",
        )
        self.assertTrue(overnight_form.is_valid())

        split_shift_times = {
            "kind": AssignmentNovelty.LATE_ARRIVAL,
            "actual_start_time": "",
            "actual_start_time_2": "",
        }
        split_shift_form = LateArrivalForm(
            data=split_shift_times,
            start_time="10:00",
            end_time="14:00",
            start_time_2="17:00",
            end_time_2="18:30",
            split_shift=True,
        )
        self.assertFalse(split_shift_form.is_valid())
        self.assertIn(
            "Indica al menos una de las dos horas reales de llegada.",
            split_shift_form.non_field_errors(),
        )

        first_arrival_only = LateArrivalForm(
            data={**split_shift_times, "actual_start_time": "10:30"},
            start_time="10:00",
            end_time="14:00",
            start_time_2="17:00",
            end_time_2="18:30",
            split_shift=True,
        )
        self.assertTrue(first_arrival_only.is_valid(), first_arrival_only.errors)

        second_arrival_only = LateArrivalForm(
            data={**split_shift_times, "actual_start_time_2": "17:30"},
            start_time="10:00",
            end_time="14:00",
            start_time_2="17:00",
            end_time_2="18:30",
            split_shift=True,
        )
        self.assertTrue(second_arrival_only.is_valid(), second_arrival_only.errors)

    def test_split_shift_novelty_records_and_applies_both_arrival_times(self):
        week_start = monday_of(date(2026, 10, 7))
        assignment_url = reverse(
            "assignment_save",
            args=[week_start.isoformat(), self.person.pk, 0],
        )
        self.client.post(assignment_url, {
            "status": "split_shift",
            "branch": self.branch.pk,
            "start_time": "10:00",
            "end_time": "14:00",
            "start_time_2": "17:00",
            "end_time_2": "18:30",
        })

        novelty_page = self.client.get(
            reverse("novelties_week", args=[week_start.isoformat()]),
            {"edit": f"{self.person.pk}-0"},
        )
        self.assertEqual(novelty_page.status_code, 200)
        self.assertContains(novelty_page, 'name="actual_start_time"')
        self.assertContains(novelty_page, 'name="actual_start_time_2"')
        self.assertContains(novelty_page, "Llegada real 1")
        self.assertContains(novelty_page, "Llegada real 2")
        self.assertContains(novelty_page, "Horario del turno")
        self.assertContains(novelty_page, "10:00–14:00 / 17:00–18:30")
        self.assertContains(novelty_page, "Inicio programado 10:00")
        self.assertContains(novelty_page, "reanuda 17:00")

        response = self.client.post(
            reverse(
                "novelty_save",
                args=[week_start.isoformat(), self.person.pk, 0],
            ),
            {
                "kind": AssignmentNovelty.LATE_ARRIVAL,
                "actual_start_time": "10:30",
                "actual_start_time_2": "17:30",
                "observation": "",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        novelty = AssignmentNovelty.objects.get()
        self.assertEqual(novelty.actual_start_time.strftime("%H:%M"), "10:30")
        self.assertEqual(novelty.actual_start_time_2.strftime("%H:%M"), "17:30")

        assignments = assignments_between(week_start, week_start)
        self.assertEqual(assignments[0][5], "10:30")
        self.assertEqual(assignments[0][11], "17:30")
        summary, _ = summarize_period([self.person], assignments)
        self.assertAlmostEqual(summary[self.person.pk]["worked"], 4.5)

        normal_assignment_url = reverse(
            "assignment_save",
            args=[week_start.isoformat(), self.person.pk, 1],
        )
        self.client.post(normal_assignment_url, {
            "status": "work",
            "branch": self.branch.pk,
            "start_time": "08:00",
            "end_time": "16:00",
        })
        normal_novelty_page = self.client.get(
            reverse("novelties_week", args=[week_start.isoformat()]),
            {"edit": f"{self.person.pk}-1"},
        )
        self.assertNotContains(normal_novelty_page, 'name="actual_start_time_2"')

    def test_schedule_cell_marks_active_novelty_with_a_dot(self):
        self._insert_shift(self.person)
        self.client.post(
            reverse(
                "novelty_save",
                args=[self.week_start.isoformat(), self.person.pk, 0],
            ),
            {
                "kind": AssignmentNovelty.LATE_ARRIVAL,
                "actual_start_time": "08:30",
                "observation": "Sin aviso",
            },
            HTTP_HX_REQUEST="true",
        )

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "novelty-dot novelty-dot-late_arrival")
        self.assertContains(response, 'aria-label="Novedad: Llegada tarde"')
        self.assertContains(response, "Llegada 1: 08:30")

        novelties_response = self.client.get(
            reverse("novelties_week", args=[self.week_start.isoformat()])
        )
        self.assertNotContains(novelties_response, "novelty-dot")

    def test_schedule_cell_without_novelty_has_no_dot(self):
        self._insert_shift(self.person)

        response = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "novelty-dot")

    def test_schedule_export_downloads_excel(self):
        response = self.client.get(
            reverse("schedule_export"),
            {"start": self.week_start.isoformat(), "end": self.week_start.isoformat()},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def test_schedule_export_branch_view_uses_days_as_rows(self):
        other_person = Person.objects.create(
            name="RUIZ BETO ALONSO", surnames="RUIZ", given_names="BETO ALONSO"
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '09:00', '17:00', 'work')",
                [self.week_start.isoformat(), other_person.pk, self.branch.pk],
            )

        response = self.client.get(
            reverse("schedule_export"),
            {
                "start": self.week_start.isoformat(),
                "end": self.week_start.isoformat(),
                "view": "branch",
            },
        )
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertEqual(sheet["A2"].value, "Día")
        self.assertEqual(sheet["B2"].value, "Centro")
        self.assertEqual(sheet["C2"].value, "Sin sucursal")
        self.assertTrue(sheet["A3"].value.startswith("Lun"))
        self.assertEqual(
            sheet["B3"].value,
            "Ana Torres · 08:00–16:00\n\nBETO ALONSO · 09:00–17:00",
        )
        self.assertGreaterEqual(sheet.row_dimensions[3].height, 54)
        for coordinate in ("A1", "B2", "C2", "B3", "C3"):
            self.assertIsNone(sheet[coordinate].fill.patternType)
        self.assertEqual(sheet.page_setup.orientation, "landscape")
        self.assertEqual(int(sheet.page_setup.paperSize), int(sheet.PAPERSIZE_LEGAL))
        self.assertEqual(sheet.page_setup.fitToWidth, 1)
        self.assertEqual(sheet.page_setup.fitToHeight, 1)
        self.assertEqual(sheet["B2"].alignment.text_rotation, 0)
        self.assertTrue(sheet.print_options.horizontalCentered)

        long_response = self.client.get(
            reverse("schedule_export"),
            {
                "start": self.week_start.isoformat(),
                "end": (self.week_start + timedelta(days=8)).isoformat(),
                "view": "branch",
            },
        )
        long_sheet = load_workbook(BytesIO(long_response.content)).active
        self.assertEqual(long_sheet.page_setup.fitToHeight, 0)

    def test_schedule_pdf_downloads_branch_grid(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )

        response = self.client.get(
            reverse("schedule_pdf"),
            {
                "start": self.week_start.isoformat(),
                "end": self.week_start.isoformat(),
                "branch": self.branch.pk,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn(
            'filename="grilla_turnos_sucursales_', response["Content-Disposition"]
        )

        branch_view = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()]),
            {"view": "branch"},
        )
        self.assertContains(branch_view, "Descargar PDF")
        person_view = self.client.get(
            reverse("schedule", args=[self.week_start.isoformat()])
        )
        self.assertNotContains(person_view, "Descargar PDF")

    def test_branch_export_grows_row_for_wrapped_content(self):
        long_person = Person.objects.create(
            name="RUIZ ALEJANDRA MARIA",
            surnames="RUIZ",
            given_names="ALEJANDRA MARIA",
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '12:30', '20:30', 'work')",
                [self.week_start.isoformat(), long_person.pk, self.branch.pk],
            )

        response = self.client.get(
            reverse("schedule_export"),
            {
                "start": self.week_start.isoformat(),
                "end": self.week_start.isoformat(),
                "view": "branch",
            },
        )
        sheet = load_workbook(BytesIO(response.content)).active
        self.assertIn("ALEJANDRA MARIA", sheet["B3"].value)
        self.assertGreater(sheet.row_dimensions[3].height, 28)

    def test_schedule_pdf_limits_heavy_week_to_two_pages(self):
        people = [
            Person.objects.create(name=f"PERSONA {index}", given_names=f"PERSONA {index}")
            for index in range(1, 7)
        ]
        with connection.cursor() as cursor:
            for person in people:
                for day in range(7):
                    cursor.execute(
                        "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                        "VALUES (%s, %s, %s, %s, '08:00', '16:00', 'work')",
                        [
                            self.week_start.isoformat(),
                            person.pk,
                            day,
                            self.branch.pk,
                        ],
                    )

        response = self.client.get(
            reverse("schedule_pdf"),
            {
                "start": self.week_start.isoformat(),
                "end": (self.week_start + timedelta(days=6)).isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        pages = re.findall(rb"/Type\s*/Page\b", response.content)
        self.assertGreaterEqual(len(pages), 1)
        self.assertLessEqual(len(pages), 2)

    def test_novelties_export_lists_active_novelties_in_range(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, 0, %s, '08:00', '16:00', 'work')",
                [self.week_start.isoformat(), self.person.pk, self.branch.pk],
            )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            kind=AssignmentNovelty.LATE_ARRIVAL,
            actual_start_time=time(9, 10),
            observation="Llegó tarde",
        )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=1,
            kind=AssignmentNovelty.CALAMITY,
            archived_at=timezone.now(),
        )

        response = self.client.get(
            reverse("novelties_export"),
            {"start": self.week_start.isoformat(), "end": self.week_start.isoformat()},
        )
        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content), read_only=True).active
        self.assertEqual(sheet["A2"].value, "Persona")
        self.assertEqual(sheet["A3"].value, "Ana Torres")
        self.assertTrue(sheet["B3"].value.startswith("Lun"))
        self.assertEqual(sheet["C3"].value, "Llegada tarde")
        self.assertEqual(sheet["D3"].value, "Centro")
        self.assertEqual(sheet["E3"].value, "08:00–16:00")
        self.assertEqual(sheet["F3"].value, "09:10")
        self.assertEqual(sheet["H3"].value, "Llegó tarde")
        self.assertEqual(sheet.max_row, 3)

    def test_incapacity_appears_in_both_excel_exports(self):
        assignment_response = self.client.post(
            reverse("assignment_save", args=[self.week_start.isoformat(), self.person.pk, 0]),
            {"status": "incapacity"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(assignment_response.status_code, 200)

        schedule_response = self.client.get(
            reverse("schedule_export"),
            {"start": self.week_start.isoformat(), "end": self.week_start.isoformat()},
        )
        self.assertEqual(schedule_response.status_code, 200)
        schedule_sheet = load_workbook(
            BytesIO(schedule_response.content), read_only=True
        ).active
        self.assertEqual(schedule_sheet["B3"].value, "Incapacidad")
        self.assertEqual(schedule_sheet["C3"].value, 0)

        month = self.week_start.strftime("%Y-%m")
        fortnight = "1" if self.week_start.day <= 15 else "2"
        analysis_response = self.client.get(
            reverse("analysis_export"),
            {"month": month, "fortnight": fortnight},
        )
        self.assertEqual(analysis_response.status_code, 200)
        analysis_sheet = load_workbook(
            BytesIO(analysis_response.content), read_only=True
        ).active
        self.assertEqual(analysis_sheet["C8"].value, "Incapacidad")
        self.assertEqual(analysis_sheet["F8"].value, 0)

    def test_schedule_export_marks_all_vacation_periods(self):
        VacationPeriod.objects.create(
            person_id=self.person.pk,
            start_date=date(2020, 1, 7),
            end_date=date(2020, 1, 8),
        )
        VacationPeriod.objects.create(
            person_id=self.person.pk,
            start_date=date(2020, 2, 4),
            end_date=date(2020, 2, 5),
        )

        response = self.client.get(
            reverse("schedule_export"),
            {"start": "2020-01-06", "end": "2020-02-06"},
        )

        self.assertEqual(response.status_code, 200)
        sheet = load_workbook(BytesIO(response.content), read_only=True).active
        self.assertEqual(sheet["C3"].value, "Vacaciones")
        self.assertEqual(sheet["D3"].value, "Vacaciones")
        self.assertEqual(sheet["AE3"].value, "Vacaciones")
        self.assertEqual(sheet["AF3"].value, "Vacaciones")

    def test_overnight_shift_metrics(self):
        self.assertEqual(
            shift_metrics("22:00", "06:00"), (8.0, 1.0, 0.0, 1.0)
        )

    def test_lunch_is_deducted_only_when_shift_touches_it(self):
        for start_time, end_time, expected in (
            ("09:00", "17:00", (7.0, 0.0, 0.0, 0.0)),
            ("09:00", "18:00", (8.0, 1.0, 1.0, 0.0)),
            ("10:30", "19:00", (7.5, 0.5, 0.5, 0.0)),
            ("13:30", "22:00", (7.5, 0.5, 0.0, 0.5)),
            ("12:00", "20:00", (7.0, 0.0, 0.0, 0.0)),
            ("13:00", "22:00", (8.0, 1.0, 0.0, 1.0)),
        ):
            with self.subTest(start_time=start_time, end_time=end_time):
                self.assertEqual(shift_metrics(start_time, end_time), expected)

    def test_lunch_is_not_deducted_outside_the_lunch_window(self):
        for start_time, end_time, expected in (
            ("05:00", "13:00", (8.0, 1.0, 1.0, 0.0)),
            ("14:00", "22:00", (8.0, 1.0, 0.0, 1.0)),
            ("22:00", "06:00", (8.0, 1.0, 0.0, 1.0)),
        ):
            with self.subTest(start_time=start_time, end_time=end_time):
                self.assertEqual(shift_metrics(start_time, end_time), expected)

    def test_lunch_requires_a_six_hour_shift(self):
        self.assertEqual(
            shift_metrics("10:00", "16:00"), (5.0, 0.0, 0.0, 0.0)
        )
        self.assertEqual(
            shift_metrics("10:00", "15:30"), (5.5, 0.0, 0.0, 0.0)
        )

    def test_lunch_window_is_13_00_to_13_59(self):
        self.assertFalse(shift_touches_lunch("05:00", "13:00"))
        self.assertTrue(shift_touches_lunch("05:00", "13:01"))
        self.assertTrue(shift_touches_lunch("13:00", "20:00"))
        self.assertTrue(shift_touches_lunch("13:59", "22:00"))
        self.assertFalse(shift_touches_lunch("14:00", "22:00"))

    def test_shifts_starting_at_or_after_14_00_skip_lunch(self):
        for start_time, end_time in (
            ("14:00", "22:00"),
            ("14:01", "22:00"),
            ("15:00", "23:00"),
            ("22:00", "14:00"),
            ("23:00", "13:30"),
        ):
            with self.subTest(start_time=start_time, end_time=end_time):
                self.assertFalse(shift_touches_lunch(start_time, end_time))
        self.assertTrue(shift_touches_lunch("05:00", "14:00"))
        self.assertTrue(shift_touches_lunch("13:59", "22:00"))

    def test_lunch_does_not_apply_to_split_shifts(self):
        self.assertEqual(
            shift_segments_metrics(
                (("09:00", "13:00"), ("14:00", "18:30"))
            ),
            (8.5, 1.5, 1.5, 0.0),
        )
        self.assertEqual(
            shift_segments_metrics(
                (("09:00", "14:00"), ("15:00", "19:00"))
            ),
            (9.0, 2.0, 2.0, 0.0),
        )

    def test_overtime_starts_after_the_lunch_hour(self):
        self.assertEqual(
            shift_metrics("09:00", "19:00"), (9.0, 2.0, 2.0, 0.0)
        )

    def test_late_arrival_after_lunch_skips_the_deduction(self):
        assignments = [(
            self.week_start,
            self.person.pk,
            self.branch.pk,
            "09:00",
            "18:00",
            "14:00",
            None,
            "",
            "work",
            None,
            None,
            None,
        )]
        daily_metrics = assignment_period_metrics([self.person], assignments)
        self.assertEqual(daily_metrics[0]["worked"], 4 * 60)

    def test_late_arrival_deducts_daytime_and_preserves_night_overtime(self):
        week_start = date(2026, 11, 9)
        assignments = [
            (
                week_start,
                self.person.pk,
                self.branch.pk,
                "11:00",
                "20:00",
                "11:11",
                AssignmentNovelty.LATE_ARRIVAL,
                "",
            ),
            (
                week_start + timedelta(days=1),
                self.person.pk,
                self.branch.pk,
                "11:00",
                "20:00",
                None,
                None,
                "",
            ),
        ]

        daily_metrics = assignment_period_metrics([self.person], assignments)

        self.assertEqual(daily_metrics[0]["worked"], 469)
        self.assertEqual(daily_metrics[0]["overtime"], 49)
        self.assertEqual(daily_metrics[0]["daytime"], -11)
        self.assertEqual(daily_metrics[0]["nighttime"], 60)
        self.assertEqual(daily_metrics[1]["daytime"], 0)
        self.assertEqual(daily_metrics[1]["nighttime"], 60)

    def test_late_arrival_preserves_night_overtime_on_split_shift(self):
        assignments = [(
            date(2026, 11, 9),
            self.person.pk,
            self.branch.pk,
            "09:00",
            "13:00",
            "09:00",
            AssignmentNovelty.LATE_ARRIVAL,
            "",
            "split_shift",
            "18:00",
            "23:00",
            "18:30",
        )]

        daily_metrics = assignment_period_metrics([self.person], assignments)

        self.assertEqual(daily_metrics[0]["worked"], 510)
        self.assertEqual(daily_metrics[0]["overtime"], 90)
        self.assertEqual(daily_metrics[0]["daytime"], -30)
        self.assertEqual(daily_metrics[0]["nighttime"], 120)

    def test_analysis_preserves_negative_daytime_balance_and_nighttime_overtime(self):
        week_start = date(2026, 10, 5)
        shift_data = (
            ("09:30", "18:30", None, None),
            ("09:30", "14:00", None, None),
            ("09:30", "18:00", None, None),
            ("09:30", "20:00", "09:37", AssignmentNovelty.LATE_ARRIVAL),
            ("09:30", "15:00", None, None),
            ("09:30", "18:30", None, None),
        )
        assignments = [
            (
                week_start + timedelta(days=day),
                self.person.pk,
                self.branch.pk,
                start_time,
                end_time,
                actual_start_time,
                novelty_kind,
                "",
            )
            for day, (start_time, end_time, actual_start_time, novelty_kind) in zip(
                (0, 1, 2, 3, 4, 6), shift_data
            )
        ]

        daily_metrics = assignment_period_metrics([self.person], assignments)
        summaries, _ = summarize_period([self.person], assignments, daily_metrics)
        metric = summaries[self.person.pk]

        self.assertAlmostEqual(metric["worked"], 42 + 53 / 60)
        self.assertAlmostEqual(metric["overtime"], 53 / 60)
        self.assertAlmostEqual(metric["daytime"], -7 / 60)
        self.assertEqual(metric["nighttime"], 1)
        self.assertEqual(daily_metrics[3]["nighttime"], 60)
        self.assertEqual(daily_metrics[1]["daytime"], -150)
        self.assertEqual(daily_metrics[4]["daytime"], -90)
        self.assertEqual(
            sum(item["overtime"] for item in daily_metrics.values()),
            53,
        )

    def test_analysis_nets_overtime_against_shorter_workdays(self):
        week_start = monday_of(date(2026, 10, 8))
        shift_end_times = ("17:16", "17:16", "17:16", "17:16", "13:00", "15:15", "15:00")
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, %s, %s, '08:00', %s, 'work')",
                [
                    (week_start.isoformat(), self.person.pk, day, self.branch.pk, end_time)
                    for day, end_time in enumerate(shift_end_times)
                ],
            )

        assignments = assignments_between(
            week_start, week_start + timedelta(days=6)
        )
        summaries, totals = summarize_period([self.person], assignments)
        metric = summaries[self.person.pk]

        self.assertEqual(metric["days"], 7)
        self.assertAlmostEqual(metric["worked"], 3019 / 60)
        self.assertAlmostEqual(metric["overtime"], 79 / 60)
        self.assertAlmostEqual(metric["daytime"], 79 / 60)
        self.assertEqual(metric["nighttime"], 0)
        self.assertAlmostEqual(totals["overtime"], 79 / 60)

        month = week_start.strftime("%Y-%m")
        fortnight = "1" if week_start.day <= 15 else "2"
        response = self.client.get(
            reverse("analysis"),
            {"month": month, "fortnight": fortnight},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="metric-positive"')
        self.assertAlmostEqual(
            response.context["summaries"][self.person.pk]["overtime"],
            79 / 60,
        )

        workbook_response = self.client.get(
            reverse("analysis_export"),
            {"month": month, "fortnight": fortnight},
        )
        workbook = load_workbook(BytesIO(workbook_response.content), read_only=True)
        self.assertEqual(
            tuple(workbook.active.cell(row=2, column=column).value for column in range(1, 7)),
            (
                "Nombre", "Días trabajados", "Horas trabajadas",
                "Horas diurnas", "Horas nocturnas", "Horas extra",
            ),
        )
        self.assertAlmostEqual(workbook.active["C3"].value, 3019 / 60)
        self.assertAlmostEqual(workbook.active["D3"].value, 79 / 60)
        self.assertEqual(workbook.active["E3"].value, 0)
        self.assertAlmostEqual(workbook.active["F3"].value, 79 / 60)
        self.assertEqual(workbook.active["G7"].value, "Horas extra")
        self.assertEqual(workbook.active["H7"].value, "HD")
        self.assertEqual(workbook.active["I7"].value, "HN")
        self.assertEqual(workbook.active["J7"].value, "Observación")
        self.assertAlmostEqual(
            sum(workbook.active.cell(row=row, column=7).value for row in range(8, 15)),
            workbook.active["F3"].value,
        )
        self.assertAlmostEqual(
            sum(workbook.active.cell(row=row, column=8).value for row in range(8, 15)),
            workbook.active["D3"].value,
        )
        self.assertAlmostEqual(
            sum(workbook.active.cell(row=row, column=9).value for row in range(8, 15)),
            workbook.active["E3"].value,
        )

    def test_analysis_export_shows_daily_daytime_and_nighttime_overtime(self):
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'work')",
                [
                    (
                        self.week_start.isoformat(), self.person.pk, 0,
                        self.branch.pk, "22:00", "08:00",
                    ),
                    (
                        self.week_start.isoformat(), self.person.pk, 1,
                        self.branch.pk, "15:00", "01:00",
                    ),
                ],
            )

        workbook_response = self.client.get(
            reverse("analysis_export"),
            {
                "month": self.week_start.strftime("%Y-%m"),
                "fortnight": "1" if self.week_start.day <= 15 else "2",
            },
        )

        self.assertEqual(workbook_response.status_code, 200)
        workbook = load_workbook(BytesIO(workbook_response.content), read_only=True)
        sheet = workbook.active
        self.assertEqual(
            tuple(sheet.cell(row=2, column=column).value for column in range(1, 7)),
            (
                "Nombre", "Días trabajados", "Horas trabajadas",
                "Horas diurnas", "Horas nocturnas", "Horas extra",
            ),
        )
        self.assertEqual((sheet["D3"].value, sheet["E3"].value, sheet["F3"].value), (2, 4, 6))
        self.assertEqual((sheet["G8"].value, sheet["H8"].value, sheet["I8"].value), (3, 2, 1))
        self.assertEqual((sheet["G9"].value, sheet["H9"].value, sheet["I9"].value), (3, 0, 3))
        self.assertEqual(sheet["F3"].value, sheet["G8"].value + sheet["G9"].value)
        self.assertEqual(sheet["D3"].value, sheet["H8"].value + sheet["H9"].value)
        self.assertEqual(sheet["E3"].value, sheet["I8"].value + sheet["I9"].value)

    def test_absence_and_calamity_reduce_overtime_and_daily_quota(self):
        shift_end_times = ("17:16", "17:16", "17:16", "17:16", "13:00", "15:15", "15:00")
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO assignments (week_start, person_id, day, branch_id, start_time, end_time, assignment_type) "
                "VALUES (%s, %s, %s, %s, '08:00', %s, 'work')",
                [
                    (self.week_start.isoformat(), self.person.pk, day, self.branch.pk, end_time)
                    for day, end_time in enumerate(shift_end_times)
                ],
            )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=0,
            kind=AssignmentNovelty.DID_NOT_ATTEND,
        )
        AssignmentNovelty.objects.create(
            week_start=self.week_start,
            person_id=self.person.pk,
            day=4,
            kind=AssignmentNovelty.CALAMITY,
        )

        assignments = assignments_between(
            self.week_start, self.week_start + timedelta(days=6)
        )
        summaries, _ = summarize_period([self.person], assignments)
        metric = summaries[self.person.pk]

        self.assertEqual(metric["days"], 5)
        self.assertAlmostEqual(metric["worked"], 2223 / 60)
        self.assertAlmostEqual(metric["overtime"], 123 / 60)
        self.assertAlmostEqual(metric["daytime"], 123 / 60)
        self.assertEqual(metric["nighttime"], 0)


class WeekDateTests(TestCase):
    def test_monday_of_week(self):
        self.assertEqual(monday_of(date(2026, 10, 3)), date(2026, 9, 28))

    def test_capitalize_person_name_and_keep_dni_acronym(self):
        self.assertEqual(capitalize("ANA TORRES"), "Ana Torres")
        self.assertEqual(capitalize("ANA TORRES · DNI 123"), "Ana Torres · DNI 123")


class TemplateTagTests(TestCase):
    def test_signed_class_marks_negative_and_positive_values(self):
        self.assertEqual(signed_class(-1.5), "metric-negative")
        self.assertEqual(signed_class(0), "")
        self.assertEqual(signed_class(2), "metric-positive")
        self.assertEqual(signed_class(None), "")
