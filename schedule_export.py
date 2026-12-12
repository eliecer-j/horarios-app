"""Exporta horarios en formato de grilla a Excel."""
from io import BytesIO

from datetime import timedelta

DAYS = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")


def build_branch_schedule_workbook(
    start_date, end_date, people, assignments, branches, vacations, branch_filter=None
):
    """Exporta la grilla por sucursal: filas = días, columnas = sucursales."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    except ImportError as exc:
        raise RuntimeError("Para descargar el Excel instala openpyxl: pip install openpyxl") from exc

    if end_date < start_date:
        raise ValueError("La fecha final debe ser igual o posterior a la inicial.")

    days = [
        start_date + timedelta(days=offset)
        for offset in range((end_date - start_date).days + 1)
    ]
    if len(branches) + 2 > 16384:
        raise ValueError("El rango supera el máximo de columnas que admite Excel.")

    people_by_id = dict(people)
    if branch_filter is not None:
        branches = [branch for branch in branches if branch[0] == branch_filter]

    by_slot = {}
    assigned_days = set()
    for assignment in assignments:
        assigned_date, pid, branch_id, start_time, end_time = assignment[:5]
        if pid not in people_by_id:
            continue
        assigned_days.add((assigned_date, pid))
        assignment_type = assignment[8] if len(assignment) > 8 else "work"
        start_time_2 = assignment[9] if len(assignment) > 9 else None
        end_time_2 = assignment[10] if len(assignment) > 10 else None
        by_slot.setdefault((assigned_date, branch_id), []).append(
            (pid, start_time, end_time, assignment_type, start_time_2, end_time_2)
        )

    vacation_ranges = {}
    for pid, ranges in vacations.items():
        if ranges and isinstance(ranges[0], str):
            ranges = [ranges]
        vacation_ranges[pid] = ranges

    def on_vacation(pid, day):
        return any(
            start <= day.isoformat() <= end
            for start, end in vacation_ranges.get(pid, [])
        )

    def time_range(start_time, end_time, start_time_2, end_time_2):
        value = f"{start_time}–{end_time}"
        if start_time_2 and end_time_2:
            value += f" / {start_time_2}–{end_time_2}"
        return value

    def branch_cell_value(entries):
        lines = []
        for pid, start_time, end_time, _type, start_time_2, end_time_2 in sorted(
            entries, key=lambda item: (people_by_id[item[0]].casefold(), item[0])
        ):
            lines.append(
                f"{people_by_id[pid]} · "
                f"{time_range(start_time, end_time, start_time_2, end_time_2)}"
            )
        return "\n".join(lines)

    def rest_cell_value(entries, day):
        lines = []
        for pid, _start, _end, assignment_type, _start_2, _end_2 in sorted(
            entries, key=lambda item: (people_by_id[item[0]].casefold(), item[0])
        ):
            label = {
                "incapacity": "Incapacidad",
                "absent": "No se presentó",
            }.get(assignment_type, "Descanso")
            lines.append(f"{people_by_id[pid]} · {label}")
        for pid, display_name in people:
            if on_vacation(pid, day) and (day, pid) not in assigned_days:
                lines.append(f"{display_name} · Vacaciones")
        lines.sort(key=str.casefold)
        return "\n".join(lines)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Turnos por sucursal"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "B3"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = "1:2"

    last_column = len(branches) + 2
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_column)
    title = sheet.cell(
        row=1,
        column=1,
        value=f"Turnos por sucursal · {start_date:%d/%m/%Y} al {end_date:%d/%m/%Y}",
    )
    title.fill = PatternFill("solid", fgColor="123B37")
    title.font = Font(name="Roboto", size=14, bold=True, color="FFFFFF")
    title.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 28

    header_font = Font(name="Roboto", bold=True, color="FFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    day_cell = sheet.cell(row=2, column=1, value="Día")
    day_cell.fill = PatternFill("solid", fgColor="0F766E")
    day_cell.font = header_font
    day_cell.alignment = header_alignment
    for column, (_branch_id, branch_name, branch_color) in enumerate(branches, start=2):
        cell = sheet.cell(row=2, column=column, value=branch_name)
        color = str(branch_color).lstrip("#")
        if len(color) == 6:
            cell.fill = PatternFill("solid", fgColor=color.upper())
            red, green, blue = (int(color[index:index + 2], 16) for index in (0, 2, 4))
            luminance = 0.299 * red + 0.587 * green + 0.114 * blue
            cell.font = Font(name="Roboto", bold=True, color="172522" if luminance > 155 else "FFFFFF")
        else:
            cell.fill = PatternFill("solid", fgColor="0F766E")
            cell.font = header_font
        cell.alignment = header_alignment
    rest_header = sheet.cell(row=2, column=last_column, value="Sin sucursal")
    rest_header.fill = PatternFill("solid", fgColor="5B6469")
    rest_header.font = header_font
    rest_header.alignment = header_alignment
    sheet.row_dimensions[2].height = 34

    grid_border = Border(
        right=Side(style="hair", color="CFD8D6"),
        bottom=Side(style="hair", color="CFD8D6"),
    )
    regular_font = Font(name="Roboto", size=10, color="172522")
    centered_wrap = Alignment(horizontal="center", vertical="center", wrap_text=True)
    day_font = Font(name="Roboto", size=10, bold=True, color="172522")
    day_fill = PatternFill("solid", fgColor="F4F7F6")
    rest_fill = PatternFill("solid", fgColor="E9ECEF")

    for row_index, day in enumerate(days, start=3):
        day_cell = sheet.cell(
            row=row_index,
            column=1,
            value=f"{DAYS[day.weekday()]}\n{day:%d/%m/%Y}",
        )
        day_cell.font = day_font
        day_cell.fill = day_fill
        day_cell.alignment = centered_wrap
        day_cell.border = grid_border

        max_lines = 1
        for column, (branch_id, _branch_name, branch_color) in enumerate(branches, start=2):
            cell = sheet.cell(row=row_index, column=column)
            entries = by_slot.get((day, branch_id), [])
            cell.value = branch_cell_value(entries)
            cell.alignment = centered_wrap
            cell.border = grid_border
            cell.font = regular_font
            if entries:
                color = str(branch_color).lstrip("#")
                if len(color) == 6:
                    cell.fill = PatternFill("solid", fgColor=color.upper())
                    red, green, blue = (int(color[index:index + 2], 16) for index in (0, 2, 4))
                    luminance = 0.299 * red + 0.587 * green + 0.114 * blue
                    cell.font = Font(name="Roboto", size=9, color="172522" if luminance > 155 else "FFFFFF")
                max_lines = max(max_lines, len(entries))

        rest_cell = sheet.cell(
            row=row_index,
            column=last_column,
            value=rest_cell_value(by_slot.get((day, None), []), day),
        )
        rest_cell.font = regular_font
        rest_cell.fill = rest_fill
        rest_cell.alignment = centered_wrap
        rest_cell.border = grid_border
        if rest_cell.value:
            max_lines = max(max_lines, len(str(rest_cell.value).splitlines()))
        sheet.row_dimensions[row_index].height = min(120, max(24, 15 * max_lines))

    sheet.column_dimensions["A"].width = 16
    for column in range(2, last_column):
        sheet.column_dimensions[sheet.cell(row=2, column=column).column_letter].width = 26
    sheet.column_dimensions[sheet.cell(row=2, column=last_column).column_letter].width = 24

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def build_schedule_workbook(start_date, end_date, people, assignments, branches, vacations):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    except ImportError as exc:
        raise RuntimeError("Para descargar el Excel instala openpyxl: pip install openpyxl") from exc

    if end_date < start_date:
        raise ValueError("La fecha final debe ser igual o posterior a la inicial.")

    days = [start_date + timedelta(days=offset) for offset in range((end_date - start_date).days + 1)]
    if len(days) + 2 > 16384:
        raise ValueError("El rango supera el máximo de columnas que admite Excel.")

    assignments_by_day = {}
    for assignment in assignments:
        assigned_date, pid, branch_id, start_time, end_time = assignment[:5]
        assignment_type = assignment[8] if len(assignment) > 8 else "work"
        start_time_2 = assignment[9] if len(assignment) > 9 else None
        end_time_2 = assignment[10] if len(assignment) > 10 else None
        assignments_by_day[(assigned_date, pid)] = (
            branch_id, start_time, end_time, assignment_type, start_time_2, end_time_2
        )

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Turnos"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "B3"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = "1:2"

    last_column = len(days) + 2
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_column)
    title = sheet.cell(
        row=1, column=1,
        value=f"Horario de turnos · {start_date:%d/%m/%Y} al {end_date:%d/%m/%Y}",
    )
    title.fill = PatternFill("solid", fgColor="123B37")
    title.font = Font(name="Roboto", size=14, bold=True, color="FFFFFF")
    title.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 28

    header_fill = PatternFill("solid", fgColor="0F766E")
    header_font = Font(name="Roboto", bold=True, color="FFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.cell(row=2, column=1, value="Persona")
    for column, assigned_date in enumerate(days, start=2):
        sheet.cell(
            row=2, column=column,
            value=f"{DAYS[assigned_date.weekday()]}\n{assigned_date:%d/%m/%Y}",
        )
    sheet.cell(row=2, column=last_column, value="Descansos")
    for cell in sheet[2]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_alignment
    sheet.row_dimensions[2].height = 34

    grid_border = Border(
        right=Side(style="hair", color="CFD8D6"),
        bottom=Side(style="hair", color="CFD8D6"),
    )
    regular_font = Font(name="Roboto", size=10, color="172522")
    centered_wrap = Alignment(horizontal="center", vertical="center", wrap_text=True)
    rest_fill = PatternFill("solid", fgColor="E9ECEF")
    vacation_fill = PatternFill("solid", fgColor="FFF0CC")
    rests_fill = PatternFill("solid", fgColor="F4F7F6")

    for row_index, (pid, display_name) in enumerate(people, start=3):
        name_cell = sheet.cell(row=row_index, column=1, value=display_name)
        name_cell.font = Font(name="Roboto", size=10, bold=True, color="172522")
        name_cell.alignment = Alignment(vertical="center", wrap_text=True)
        name_cell.border = grid_border
        rest_count = 0
        vacation = vacations.get(pid)
        if vacation and isinstance(vacation[0], str):
            vacation = [vacation]

        for column, assigned_date in enumerate(days, start=2):
            cell = sheet.cell(row=row_index, column=column)
            cell.font = regular_font
            assignment = assignments_by_day.get((assigned_date, pid))
            if vacation and any(
                start <= assigned_date.isoformat() <= end
                for start, end in vacation
            ):
                cell.value = "Vacaciones"
                cell.fill = vacation_fill
            elif assignment is None:
                cell.value = ""
            else:
                (
                    branch_id, start_time, end_time, assignment_type,
                    start_time_2, end_time_2,
                ) = assignment
                if branch_id is None:
                    if assignment_type == "incapacity":
                        cell.value = "Incapacidad"
                    elif assignment_type == "absent":
                        cell.value = "No se presentó"
                    else:
                        cell.value = "Descanso"
                    cell.fill = rest_fill
                    if assignment_type == "rest":
                        rest_count += 1
                else:
                    branch_name, branch_color = branches.get(branch_id, ("Sucursal eliminada", "#E9ECEF"))
                    time_range = f"{start_time}–{end_time}"
                    if start_time_2 and end_time_2:
                        time_range += f" / {start_time_2}–{end_time_2}"
                    cell.value = f"{branch_name}\n{time_range}"
                    color = str(branch_color).lstrip("#")
                    if len(color) == 6:
                        cell.fill = PatternFill("solid", fgColor=color.upper())
                        red, green, blue = (int(color[index:index + 2], 16) for index in (0, 2, 4))
                        luminance = 0.299 * red + 0.587 * green + 0.114 * blue
                        cell.font = Font(name="Roboto", size=9, color="172522" if luminance > 155 else "FFFFFF")
            cell.alignment = centered_wrap
            cell.border = grid_border

        rest_cell = sheet.cell(row=row_index, column=last_column, value=rest_count)
        rest_cell.font = regular_font
        rest_cell.fill = rests_fill
        rest_cell.alignment = centered_wrap
        rest_cell.border = grid_border
        sheet.row_dimensions[row_index].height = 38

    sheet.column_dimensions["A"].width = 30
    for column in range(2, last_column):
        sheet.column_dimensions[sheet.cell(row=2, column=column).column_letter].width = 19
    sheet.column_dimensions[sheet.cell(row=2, column=last_column).column_letter].width = 12
    sheet.auto_filter.ref = f"A2:{sheet.cell(row=max(2, len(people) + 2), column=last_column).coordinate}"

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def build_novelties_workbook(start_date, end_date, rows):
    """Exporta una lista detallada de novedades activas del período."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    except ImportError as exc:
        raise RuntimeError("Para descargar el Excel instala openpyxl: pip install openpyxl") from exc

    if end_date < start_date:
        raise ValueError("La fecha final debe ser igual o posterior a la inicial.")

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Novedades"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "A3"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = "1:2"

    headers = (
        "Persona", "Día", "Tipo", "Sucursal", "Horario programado",
        "Llegada real 1", "Llegada real 2", "Observación",
    )
    last_column = len(headers)
    sheet.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_column)
    title = sheet.cell(
        row=1,
        column=1,
        value=f"Novedades del personal · {start_date:%d/%m/%Y} al {end_date:%d/%m/%Y}",
    )
    title.fill = PatternFill("solid", fgColor="123B37")
    title.font = Font(name="Roboto", size=14, bold=True, color="FFFFFF")
    title.alignment = Alignment(vertical="center")
    sheet.row_dimensions[1].height = 28

    header_fill = PatternFill("solid", fgColor="0F766E")
    header_font = Font(name="Roboto", bold=True, color="FFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for column, header in enumerate(headers, start=1):
        cell = sheet.cell(row=2, column=column, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_alignment
    sheet.row_dimensions[2].height = 30

    grid_border = Border(
        right=Side(style="hair", color="CFD8D6"),
        bottom=Side(style="hair", color="CFD8D6"),
    )
    regular_font = Font(name="Roboto", size=10, color="172522")
    centered_wrap = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left_wrap = Alignment(horizontal="left", vertical="center", wrap_text=True)
    kind_fills = {
        "Llegada tarde": PatternFill("solid", fgColor="D9F2EE"),
        "No se presentó": PatternFill("solid", fgColor="FBE3E1"),
        "Calamidad": PatternFill("solid", fgColor="FFF0CC"),
    }

    if not rows:
        sheet.merge_cells(start_row=3, start_column=1, end_row=3, end_column=last_column)
        empty_cell = sheet.cell(
            row=3, column=1,
            value="Sin novedades activas en el período seleccionado.",
        )
        empty_cell.font = regular_font
        empty_cell.alignment = centered_wrap
        empty_cell.border = grid_border
        sheet.row_dimensions[3].height = 26
    else:
        for row_index, row in enumerate(rows, start=3):
            values = (
                row["name"],
                row["day"],
                row["kind"],
                row["branch"],
                row["schedule"],
                row["actual_start_time"],
                row["actual_start_time_2"],
                row["observation"],
            )
            for column, value in enumerate(values, start=1):
                cell = sheet.cell(row=row_index, column=column, value=value)
                cell.font = regular_font
                cell.alignment = left_wrap if column in (1, 4, 5, 8) else centered_wrap
                cell.border = grid_border
            kind_cell = sheet.cell(row=row_index, column=3)
            fill = kind_fills.get(row["kind"])
            if fill:
                kind_cell.fill = fill
            sheet.row_dimensions[row_index].height = 30

    for column, width in zip(
        "ABCDEFGH", (30, 18, 16, 26, 24, 14, 14, 42)
    ):
        sheet.column_dimensions[column].width = width
    if rows:
        sheet.auto_filter.ref = f"A2:H{len(rows) + 2}"

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
