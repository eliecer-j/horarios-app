DAY_SHIFT_START_HOUR = 6
DAY_SHIFT_END_HOUR = 19

REGULAR_DAY_MINUTES = 7 * 60
LUNCH_MINUTES = 60
LUNCH_START_MINUTES = 13 * 60
# Fin exclusivo: la ventana de almuerzo es 13:00–13:59.
LUNCH_END_MINUTES = 14 * 60
# El almuerzo aplica desde 6 h de presencia programada, no desde la jornada normal de 7 h.
LUNCH_MINIMUM_SHIFT_MINUTES = 6 * 60

# Configuración por defecto. Las funciones aceptan un ``config`` opcional
# (ver ``app_settings.metrics_config``); si no se pasa, se usan estos valores.
DEFAULT_CONFIG = {
    "regular_day_minutes": REGULAR_DAY_MINUTES,
    "day_shift_start_hour": DAY_SHIFT_START_HOUR,
    "day_shift_end_hour": DAY_SHIFT_END_HOUR,
    "lunch_enabled": True,
    "lunch_minutes": LUNCH_MINUTES,
    "lunch_start_minutes": LUNCH_START_MINUTES,
    "lunch_end_minutes": LUNCH_END_MINUTES,
    "lunch_minimum_shift_minutes": LUNCH_MINIMUM_SHIFT_MINUTES,
}


def _cfg(config):
    return config or DEFAULT_CONFIG


def _minutes_from_time(value):
    hour, minute = map(int, value.split(":"))
    return hour * 60 + minute


def _shift_duration(start_time, end_time):
    start = _minutes_from_time(start_time)
    end = _minutes_from_time(end_time)
    duration = (end - start) % (24 * 60)
    return duration or 24 * 60


def shift_touches_lunch(start_time, end_time, config=None):
    cfg = _cfg(config)
    if not cfg["lunch_enabled"]:
        return False
    lunch_start = cfg["lunch_start_minutes"]
    lunch_end = cfg["lunch_end_minutes"]
    start = _minutes_from_time(start_time)
    end = _minutes_from_time(end_time)
    # Un turno que empieza al cierre de la ventana o después no descuenta almuerzo.
    if start >= lunch_end:
        return False
    if end <= start:
        return start < lunch_end or end > lunch_start
    return start < lunch_end and end > lunch_start


def shift_metrics(start_time, end_time, config=None):
    cfg = _cfg(config)
    lunch_minutes = 0
    if (
        _shift_duration(start_time, end_time) >= cfg["lunch_minimum_shift_minutes"]
        and shift_touches_lunch(start_time, end_time, config=cfg)
    ):
        lunch_minutes = cfg["lunch_minutes"]
    return shift_segments_metrics(
        ((start_time, end_time),), lunch_minutes=lunch_minutes, config=cfg
    )


def shift_segments_metrics(segments, lunch_minutes=0, config=None):
    cfg = _cfg(config)
    worked_minutes = 0
    regular_minutes_remaining = cfg["regular_day_minutes"] + lunch_minutes
    day_start = cfg["day_shift_start_hour"] * 60
    day_end = cfg["day_shift_end_hour"] * 60
    daytime_gross = nighttime_gross = 0
    for start_time, end_time in segments:
        start = _minutes_from_time(start_time)
        end = _minutes_from_time(end_time)
        duration = (end - start) % (24 * 60)
        if duration == 0:
            duration = 24 * 60
        overtime_start = min(regular_minutes_remaining, duration)
        for offset in range(duration):
            clock_minute = (start + offset) % (24 * 60)
            is_daytime = day_start <= clock_minute < day_end
            if offset < overtime_start:
                continue
            if is_daytime:
                daytime_gross += 1
            else:
                nighttime_gross += 1
        regular_minutes_remaining = max(0, regular_minutes_remaining - duration)
        worked_minutes += duration

    worked_minutes = max(0, worked_minutes - lunch_minutes)
    overtime = daytime_gross + nighttime_gross
    return (
        worked_minutes / 60,
        overtime / 60,
        daytime_gross / 60,
        nighttime_gross / 60,
    )


def _night_overtime_minutes(segments, actual_starts, lunch_minutes=0, config=None):
    """Minutos nocturnos extra realmente trabajados.

    La jornada regular se ancla al horario planificado, no a la llegada real:
    un atraso descuenta horas diurnas y no convierte la noche en jornada regular.
    """
    cfg = _cfg(config)
    regular_minutes_remaining = cfg["regular_day_minutes"] + lunch_minutes
    day_start = cfg["day_shift_start_hour"] * 60
    day_end = cfg["day_shift_end_hour"] * 60
    night_minutes = 0
    for (start_time, end_time), actual_start in zip(segments, actual_starts):
        start = _minutes_from_time(start_time)
        end = _minutes_from_time(end_time)
        duration = (end - start) % (24 * 60)
        if duration == 0:
            duration = 24 * 60
        overtime_start = min(regular_minutes_remaining, duration)
        arrival_offset = (_minutes_from_time(actual_start) - start) % (24 * 60)
        for offset in range(max(overtime_start, arrival_offset), duration):
            clock_minute = (start + offset) % (24 * 60)
            if not (day_start <= clock_minute < day_end):
                night_minutes += 1
        regular_minutes_remaining = max(0, regular_minutes_remaining - duration)
    return night_minutes


def assignment_period_metrics(people, assignments, config=None):
    cfg = _cfg(config)
    person_rows = {}
    for index, assignment in enumerate(assignments):
        _, person_id, branch_id, start_time, end_time = assignment[:5]
        actual_start_time = assignment[5] if len(assignment) > 5 else None
        novelty_kind = assignment[6] if len(assignment) > 6 else None
        assignment_type = assignment[8] if len(assignment) > 8 else "work"
        start_time_2 = assignment[9] if len(assignment) > 9 else None
        end_time_2 = assignment[10] if len(assignment) > 10 else None
        actual_start_time_2 = assignment[11] if len(assignment) > 11 else None
        if branch_id is None or not start_time or not end_time:
            continue
        if novelty_kind in ("did_not_attend", "calamity"):
            continue
        is_split_shift = (
            assignment_type == "split_shift" and start_time_2 and end_time_2
        )
        shift_is_long_enough = (
            _shift_duration(start_time, end_time)
            >= cfg["lunch_minimum_shift_minutes"]
        )
        lunch_minutes = 0
        if (
            not is_split_shift
            and shift_is_long_enough
            and shift_touches_lunch(
                actual_start_time or start_time, end_time, config=cfg
            )
        ):
            lunch_minutes = cfg["lunch_minutes"]
        scheduled_lunch_minutes = 0
        if (
            not is_split_shift
            and shift_is_long_enough
            and shift_touches_lunch(start_time, end_time, config=cfg)
        ):
            scheduled_lunch_minutes = cfg["lunch_minutes"]
        segments = [(actual_start_time or start_time, end_time)]
        scheduled_segments = [(start_time, end_time)]
        if is_split_shift:
            segments.append((actual_start_time_2 or start_time_2, end_time_2))
            scheduled_segments.append((start_time_2, end_time_2))
        metrics = shift_segments_metrics(
            segments, lunch_minutes=lunch_minutes, config=cfg
        )
        worked_minutes = round(metrics[0] * 60)
        overtime_minutes = worked_minutes - cfg["regular_day_minutes"]
        night_minutes = min(
            _night_overtime_minutes(
                scheduled_segments,
                [segment[0] for segment in segments],
                scheduled_lunch_minutes,
                config=cfg,
            ),
            max(0, worked_minutes),
        )
        person_rows.setdefault(person_id, []).append({
            "index": index,
            "worked": worked_minutes,
            "overtime": overtime_minutes,
            "daytime": overtime_minutes - night_minutes,
            "nighttime": night_minutes,
        })

    daily_metrics = {}
    people_by_id = {person.pk: person for person in people}
    for person_id, rows in person_rows.items():
        if person_id not in people_by_id:
            continue
        for row in rows:
            daily_metrics[row["index"]] = {
                "worked": row["worked"],
                "overtime": row["overtime"],
                "daytime": row["daytime"],
                "nighttime": row["nighttime"],
            }
    return daily_metrics


def summarize_period(people, assignments, daily_metrics=None, config=None):
    if daily_metrics is None:
        daily_metrics = assignment_period_metrics(people, assignments, config=config)
    period_minutes = {
        person.pk: {
            "days": 0,
            "worked": 0,
            "overtime": 0,
            "daytime": 0,
            "nighttime": 0,
        }
        for person in people
    }
    for index, metrics in daily_metrics.items():
        person_id = assignments[index][1]
        person_minutes = period_minutes[person_id]
        person_minutes["days"] += 1
        for key in ("worked", "overtime", "daytime", "nighttime"):
            person_minutes[key] += metrics[key]

    summaries = {}
    totals = {
        "days": 0,
        "worked": 0.0,
        "overtime": 0.0,
        "daytime": 0.0,
        "nighttime": 0.0,
    }
    for person_id, values in period_minutes.items():
        summary = {
            "days": values["days"],
            "worked": values["worked"] / 60,
            "overtime": values["overtime"] / 60,
            "daytime": values["daytime"] / 60,
            "nighttime": values["nighttime"] / 60,
        }
        summaries[person_id] = summary
        for key, value in summary.items():
            totals[key] += value
    return summaries, totals
