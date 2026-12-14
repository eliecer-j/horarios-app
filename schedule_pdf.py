"""Genera el PDF imprimible de la grilla por sucursal."""
from datetime import timedelta
from io import BytesIO
from xml.sax.saxutils import escape

DAYS = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")


def build_branch_schedule_pdf(
    start_date, end_date, people, assignments, branches, vacations, branch_filter=None
):
    """PDF Legal horizontal: filas = días, columnas = sucursales."""
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import legal, landscape
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import inch
        from reportlab.platypus import (
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )
    except ImportError as exc:
        raise RuntimeError("Para descargar el PDF instala reportlab: pip install reportlab") from exc

    if end_date < start_date:
        raise ValueError("La fecha final debe ser igual o posterior a la inicial.")

    days = [
        start_date + timedelta(days=offset)
        for offset in range((end_date - start_date).days + 1)
    ]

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

    def branch_cell(entries):
        lines = [
            f"{people_by_id[pid]} · "
            f"{time_range(start_time, end_time, start_time_2, end_time_2)}"
            for pid, start_time, end_time, _type, start_time_2, end_time_2 in sorted(
                entries, key=lambda item: (people_by_id[item[0]].casefold(), item[0])
            )
        ]
        return lines

    def rest_cell(entries, day):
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
        return lines

    page_size = landscape(legal)
    available_width = page_size[0] - 0.5 * inch
    day_width = 0.75 * inch
    rest_width = 1.05 * inch
    branch_count = max(1, len(branches))
    branch_width = max(0.5 * inch, (available_width - day_width - rest_width) / branch_count)
    widths = [day_width] + [branch_width] * len(branches) + [rest_width]
    total_width = sum(widths)
    if total_width > available_width:
        factor = available_width / total_width
        widths = [width * factor for width in widths]

    def render(font_size, leading, padding, blank_line):
        buffer = BytesIO()
        page_numbers = []
        document = SimpleDocTemplate(
            buffer,
            pagesize=page_size,
            leftMargin=0.25 * inch,
            rightMargin=0.25 * inch,
            topMargin=0.3 * inch,
            bottomMargin=0.4 * inch,
            title=f"Turnos por sucursal {start_date:%d/%m/%Y} - {end_date:%d/%m/%Y}",
            author="Turnos",
        )
        body_style = ParagraphStyle(
            "cell",
            fontName="Helvetica",
            fontSize=font_size,
            leading=leading,
            alignment=1,
        )
        head_style = ParagraphStyle(
            "head",
            parent=body_style,
            fontName="Helvetica-Bold",
        )
        title_style = ParagraphStyle(
            "title",
            fontName="Helvetica-Bold",
            fontSize=max(11, min(14, font_size + 3)),
            leading=max(14, leading + 4),
            alignment=1,
        )
        separator = "<br/><br/>" if blank_line else "<br/>"

        header = [Paragraph("Día", head_style)]
        header += [
            Paragraph(escape(branch_name), head_style)
            for _id, branch_name, _c in branches
        ]
        header.append(Paragraph("Sin sucursal", head_style))

        data = [header]
        for day in days:
            row = [
                Paragraph(f"{DAYS[day.weekday()]}<br/>{day:%d/%m/%Y}", head_style)
            ]
            for branch_id, _branch_name, _branch_color in branches:
                lines = branch_cell(by_slot.get((day, branch_id), []))
                row.append(
                    Paragraph(
                        separator.join(escape(line) for line in lines), body_style
                    )
                )
            rest_lines = rest_cell(by_slot.get((day, None), []), day)
            row.append(
                Paragraph(
                    separator.join(escape(line) for line in rest_lines), body_style
                )
            )
            data.append(row)

        table = Table(data, colWidths=widths, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#808080")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), padding),
                    ("RIGHTPADDING", (0, 0), (-1, -1), padding),
                    ("TOPPADDING", (0, 0), (-1, -1), padding),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), padding),
                ]
            )
        )

        title = Paragraph(
            f"Turnos por sucursal · {start_date:%d/%m/%Y} al {end_date:%d/%m/%Y}",
            title_style,
        )

        def draw_footer(canvas, doc):
            page_numbers.append(doc.page)
            canvas.saveState()
            canvas.setFont("Helvetica", 8)
            canvas.setFillColor(colors.black)
            canvas.drawString(
                document.leftMargin,
                0.22 * inch,
                f"{start_date:%d/%m/%Y} - {end_date:%d/%m/%Y}",
            )
            canvas.drawRightString(
                page_size[0] - document.rightMargin,
                0.22 * inch,
                f"Página {doc.page}",
            )
            canvas.restoreState()

        document.build(
            [title, Spacer(1, max(4, 8 if blank_line else 5)), table],
            onFirstPage=draw_footer,
            onLaterPages=draw_footer,
        )
        return buffer.getvalue(), (page_numbers[-1] if page_numbers else 1)

    attempts = (
        (11, 13, 4, True),
        (10.5, 12.5, 3, True),
        (10, 12, 3, True),
        (9.5, 11.5, 2, True),
        (9, 11, 2, True),
        (9, 10.5, 1, False),
    )
    last_payload = b""
    for font_size, leading, padding, blank_line in attempts:
        payload, pages = render(font_size, leading, padding, blank_line)
        last_payload = payload
        if pages <= 2:
            return payload
    return last_payload
