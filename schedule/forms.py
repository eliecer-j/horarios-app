import re

from django import forms
from django.db.models import Q

from .models import AssignmentNovelty, Branch, Person


BRANCH_PALETTE = (
    "#2F6FED", "#12A37F", "#E59A1D", "#8B5CF6", "#E5534B", "#14A9C2",
    "#7FA81B", "#DB4F8E", "#5865F2", "#D9772B", "#3E9B8F", "#A16B4A",
)

TIME_PATTERN = r"(?:[01]\d|2[0-3])[:.,][0-5]\d"
TIME_ERROR = "Usa formato HH:MM."


def normalize_time(value):
    """Acepta 12.30, 12,30, 12:30, 930 o 1230 y devuelve HH:MM."""
    value = (value or "").strip()
    if not value:
        return ""
    value = value.replace(".", ":").replace(",", ":")
    separated = re.fullmatch(r"(\d{1,2}):(\d{1,2})", value)
    if separated:
        hour = int(separated.group(1))
        minute = separated.group(2)
        minute = minute if len(minute) == 2 else f"{minute}0"
        return f"{hour:02d}:{minute}"
    digits = re.fullmatch(r"\d{3,4}", value)
    if digits:
        raw = digits.group(0)
        if len(raw) == 3:
            return f"0{raw[0]}:{raw[1:]}"
        return f"{raw[:2]}:{raw[2:]}"
    return value


class PersonForm(forms.Form):
    name = forms.CharField(max_length=200, label="Nombre completo")
    dni = forms.CharField(max_length=100, required=False, label="DNI (opcional)")
    vacation_start = forms.DateField(
        required=False,
        label="Desde",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    vacation_end = forms.DateField(
        required=False,
        label="Hasta",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )

    def __init__(self, *args, person=None, **kwargs):
        self.person = person
        initial = kwargs.setdefault("initial", {})
        if person:
            initial.update({
                "name": person.name,
                "dni": person.dni or "",
                "vacation_start": person.vacation_start,
                "vacation_end": person.vacation_end,
            })
        super().__init__(*args, **kwargs)
        self._style_widgets()

    def _style_widgets(self):
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean_dni(self):
        return " ".join(self.cleaned_data.get("dni", "").split()) or None

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get("vacation_start")
        end = cleaned.get("vacation_end")
        if bool(start) != bool(end):
            raise forms.ValidationError("Selecciona ambas fechas de vacaciones o quita el período.")
        if start and end and start > end:
            self.add_error("vacation_end", "La fecha final debe ser igual o posterior a la inicial.")

        name = cleaned.get("name")
        dni = cleaned.get("dni")
        people = Person.objects.all()
        if self.person:
            people = people.exclude(pk=self.person.pk)
        if name and not dni and people.filter(name__iexact=name).exists():
            self.add_error("name", "Ya existe una persona con ese nombre. Agrega su DNI para diferenciarla.")
        if dni and people.filter(dni__iexact=dni).exists():
            self.add_error("dni", "Ya existe una persona con ese DNI.")
        return cleaned


class BranchForm(forms.Form):
    name = forms.CharField(max_length=200, label="Nombre de la sucursal")
    color = forms.ChoiceField(choices=[(color, color) for color in BRANCH_PALETTE], label="Color")

    def __init__(self, *args, branch=None, **kwargs):
        self.branch = branch
        initial = kwargs.setdefault("initial", {})
        if branch:
            initial.update({"name": branch.name, "color": branch.color})
        elif "color" not in initial:
            initial["color"] = BRANCH_PALETTE[0]
        super().__init__(*args, **kwargs)
        self._style_widgets()

    def _style_widgets(self):
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean(self):
        cleaned = super().clean()
        name = cleaned.get("name")
        branches = Branch.objects.all()
        if self.branch:
            branches = branches.exclude(pk=self.branch.pk)
        if name and branches.filter(name__iexact=name).exists():
            self.add_error("name", "Ya existe una sucursal con ese nombre.")
        return cleaned


class AssignmentForm(forms.Form):
    STATUS_CHOICES = (
        ("work", "Turno"),
        ("split_shift", "Turno partido"),
        ("rest", "Descanso"),
        ("incapacity", "Incapacidad"),
        ("absent", "No se presentó"),
        ("unassigned", "Sin asignar"),
    )
    status = forms.ChoiceField(choices=STATUS_CHOICES, label="Tipo", initial="work")
    branch = forms.ModelChoiceField(queryset=Branch.objects.none(), required=False, label="Sucursal")
    start_time = forms.CharField(
        required=False,
        label="Entrada 1",
        widget=forms.TextInput(attrs={
            "placeholder": "12:00",
            "maxlength": "5",
            "inputmode": "numeric",
            "pattern": TIME_PATTERN,
            "data-time-input": "",
            "title": "Usa el formato de 24 horas HH:MM, por ejemplo 12:00.",
            "autocomplete": "off",
        }),
    )
    end_time = forms.CharField(
        required=False,
        label="Salida 1",
        widget=forms.TextInput(attrs={
            "placeholder": "17:00",
            "maxlength": "5",
            "inputmode": "numeric",
            "pattern": TIME_PATTERN,
            "data-time-input": "",
            "title": "Usa el formato de 24 horas HH:MM, por ejemplo 17:00.",
            "autocomplete": "off",
        }),
    )
    start_time_2 = forms.CharField(
        required=False,
        label="Entrada 2",
        widget=forms.TextInput(attrs={
            "placeholder": "17:00",
            "maxlength": "5",
            "inputmode": "numeric",
            "pattern": TIME_PATTERN,
            "data-time-input": "",
            "title": "Usa el formato de 24 horas HH:MM, por ejemplo 17:00.",
            "autocomplete": "off",
        }),
    )
    end_time_2 = forms.CharField(
        required=False,
        label="Salida 2",
        widget=forms.TextInput(attrs={
            "placeholder": "18:30",
            "maxlength": "5",
            "inputmode": "numeric",
            "pattern": TIME_PATTERN,
            "data-time-input": "",
            "title": "Usa el formato de 24 horas HH:MM, por ejemplo 18:30.",
            "autocomplete": "off",
        }),
    )

    def __init__(self, *args, current_branch=None, **kwargs):
        super().__init__(*args, **kwargs)
        branch_filter = Q(is_active=True)
        if current_branch:
            branch_filter |= Q(pk=current_branch)
        self.fields["branch"].queryset = Branch.objects.filter(branch_filter).order_by("name")
        self.fields["status"].widget.attrs["data-assignment-status-select"] = ""
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"

    def clean_start_time(self):
        value = normalize_time(self.cleaned_data.get("start_time", ""))
        if value and not re.fullmatch(TIME_PATTERN, value):
            raise forms.ValidationError(TIME_ERROR)
        return value

    def clean_end_time(self):
        value = normalize_time(self.cleaned_data.get("end_time", ""))
        if value and not re.fullmatch(TIME_PATTERN, value):
            raise forms.ValidationError(TIME_ERROR)
        return value

    def clean_start_time_2(self):
        value = normalize_time(self.cleaned_data.get("start_time_2", ""))
        if value and not re.fullmatch(TIME_PATTERN, value):
            raise forms.ValidationError(TIME_ERROR)
        return value

    def clean_end_time_2(self):
        value = normalize_time(self.cleaned_data.get("end_time_2", ""))
        if value and not re.fullmatch(TIME_PATTERN, value):
            raise forms.ValidationError(TIME_ERROR)
        return value

    def clean(self):
        cleaned = super().clean()
        status = cleaned.get("status")
        if status in ("work", "split_shift"):
            if not cleaned.get("branch"):
                self.add_error("branch", "Selecciona una sucursal.")
            if not cleaned.get("start_time"):
                self.add_error("start_time", "Indica la hora de inicio.")
            if not cleaned.get("end_time"):
                self.add_error("end_time", "Indica la hora de fin.")
            if cleaned.get("start_time") and cleaned.get("start_time") == cleaned.get("end_time"):
                self.add_error("end_time", "La hora de inicio y la hora de fin no pueden ser iguales.")
        if status == "split_shift":
            if not cleaned.get("start_time_2"):
                self.add_error("start_time_2", "Indica la hora de la segunda entrada.")
            if not cleaned.get("end_time_2"):
                self.add_error("end_time_2", "Indica la hora de la segunda salida.")
            if (
                cleaned.get("start_time_2")
                and cleaned.get("start_time_2") == cleaned.get("end_time_2")
            ):
                self.add_error(
                    "end_time_2",
                    "La hora de la segunda entrada y la segunda salida no pueden ser iguales.",
                )
            if (
                cleaned.get("end_time")
                and cleaned.get("start_time_2")
                and cleaned["start_time_2"] <= cleaned["end_time"]
            ):
                self.add_error(
                    "start_time_2",
                    "La segunda entrada debe ser posterior a la primera salida.",
                )
        return cleaned


class LateArrivalForm(forms.Form):
    NO_NOVELTY = ""

    kind = forms.ChoiceField(
        required=False,
        choices=(
            (NO_NOVELTY, "Sin novedad"),
            *AssignmentNovelty.KIND_CHOICES,
        ),
        label="Tipo de novedad",
        initial=AssignmentNovelty.LATE_ARRIVAL,
    )
    actual_start_time = forms.TimeField(
        required=False,
        label="Llegada real 1",
        input_formats=["%H:%M", "%H.%M", "%H,%M", "%H%M"],
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "00:00",
                "maxlength": "5",
                "inputmode": "numeric",
                "pattern": TIME_PATTERN,
                "data-time-input": "",
                "title": "Usa el formato de 24 horas HH:MM, por ejemplo 09:30.",
                "autocomplete": "off",
                "data-novelty-late-field": "",
            },
        ),
    )
    actual_start_time_2 = forms.TimeField(
        required=False,
        label="Llegada real 2",
        input_formats=["%H:%M", "%H.%M", "%H,%M", "%H%M"],
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "00:00",
                "maxlength": "5",
                "inputmode": "numeric",
                "pattern": TIME_PATTERN,
                "data-time-input": "",
                "title": "Usa el formato de 24 horas HH:MM, por ejemplo 17:15.",
                "autocomplete": "off",
                "data-novelty-late-field": "",
            },
        ),
    )
    observation = forms.CharField(
        required=False,
        max_length=1000,
        label="Observación (opcional)",
        widget=forms.Textarea(attrs={
            "class": "form-control",
            "rows": 3,
        }),
    )

    def __init__(
        self, *args, start_time, end_time, start_time_2=None, end_time_2=None,
        split_shift=False, **kwargs
    ):
        self.start_time = start_time
        self.end_time = end_time
        self.start_time_2 = start_time_2
        self.end_time_2 = end_time_2
        self.split_shift = split_shift
        super().__init__(*args, **kwargs)
        if not split_shift:
            self.fields.pop("actual_start_time_2")
        self.fields["kind"].widget.attrs.update({
            "class": "form-control",
            "data-novelty-kind-select": "",
        })

    def clean_actual_start_time(self):
        return self._clean_actual_time(
            "actual_start_time",
            self.start_time,
            self.end_time,
            required=not self.split_shift,
        )

    def clean_actual_start_time_2(self):
        return self._clean_actual_time(
            "actual_start_time_2",
            self.start_time_2,
            self.end_time_2,
            required=False,
        )

    def _clean_actual_time(self, field_name, start_time, end_time, required):
        if self.cleaned_data.get("kind") != AssignmentNovelty.LATE_ARRIVAL:
            return None
        raw_value = normalize_time(self.data.get(field_name, ""))
        if not raw_value and not required:
            return None
        if not re.fullmatch(TIME_PATTERN, raw_value):
            raise forms.ValidationError("Usa formato HH:MM, por ejemplo 09:30.")
        actual_time = self.cleaned_data[field_name]
        start_minutes = int(start_time[:2]) * 60 + int(start_time[3:])
        end_minutes = int(end_time[:2]) * 60 + int(end_time[3:])
        actual_minutes = actual_time.hour * 60 + actual_time.minute
        duration = (end_minutes - start_minutes) % (24 * 60)
        arrival_offset = (actual_minutes - start_minutes) % (24 * 60)
        if not 0 < arrival_offset < duration:
            raise forms.ValidationError(
                "La hora real debe ser posterior al inicio del turno y anterior a su fin."
            )
        return actual_time

    def clean(self):
        cleaned = super().clean()
        if (
            self.split_shift
            and cleaned.get("kind") == AssignmentNovelty.LATE_ARRIVAL
            and not cleaned.get("actual_start_time")
            and not cleaned.get("actual_start_time_2")
        ):
            raise forms.ValidationError(
                "Indica al menos una de las dos horas reales de llegada."
            )
        return cleaned

    def clean_observation(self):
        return self.cleaned_data["observation"].strip()


class AppSettingsForm(forms.Form):
    """Formulario de configuración general (solo administrador)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("day_shift_start", "day_shift_end", "lunch_start", "lunch_end"):
            self.fields[name].widget = forms.TimeInput(
                attrs={"type": "time", "class": "form-control", "step": "60"}
            )

    regular_day_hours = forms.DecimalField(
        min_value=0.5, max_value=24, max_digits=4, decimal_places=2,
        localize=False, label="Jornada normal (horas)",
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.5"}),
    )
    day_shift_start = forms.TimeField(label="Inicio de franja diurna")
    day_shift_end = forms.TimeField(label="Fin de franja diurna")
    lunch_enabled = forms.BooleanField(required=False, label="Descontar almuerzo")
    lunch_minutes = forms.IntegerField(
        min_value=0, max_value=240, label="Duración del almuerzo (min)"
    )
    lunch_start = forms.TimeField(label="Inicio de la ventana de almuerzo")
    lunch_end = forms.TimeField(
        label="Fin de la ventana de almuerzo (exclusivo)",
        help_text=(
            "La ventana cubre desde el inicio hasta un minuto antes del fin: "
            "con fin 14:00 aplica hasta 13:59."
        ),
    )
    lunch_minimum_hours = forms.DecimalField(
        min_value=0, max_value=24, max_digits=4, decimal_places=2,
        label="Almuerzo desde (horas de turno)",
    )
    company_name = forms.CharField(max_length=120, label="Nombre de la empresa")
    default_theme = forms.ChoiceField(
        choices=(("light", "Claro"), ("dark", "Oscuro")),
        label="Tema por defecto",
    )
    toast_duration_ms = forms.IntegerField(
        min_value=500, max_value=60000, label="Duración del aviso (ms)"
    )
    time_zone = forms.CharField(max_length=64, label="Zona horaria")
    backup_dir = forms.CharField(
        max_length=500, required=False, label="Carpeta de respaldos",
        help_text="Vacío usa la carpeta predeterminada del proyecto.",
    )
    backup_retention = forms.IntegerField(
        min_value=0, max_value=365, label="Respaldos a conservar",
        help_text="0 conserva todos.",
    )

    def clean_time_zone(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        value = (self.cleaned_data["time_zone"] or "").strip()
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            raise forms.ValidationError("Zona horaria no reconocida.")
        return value

    def clean(self):
        cleaned = super().clean()
        day_start = cleaned.get("day_shift_start")
        day_end = cleaned.get("day_shift_end")
        if day_start and day_end and day_start >= day_end:
            self.add_error(
                "day_shift_end",
                "El fin de la franja diurna debe ser posterior a su inicio.",
            )
        lunch_start = cleaned.get("lunch_start")
        lunch_end = cleaned.get("lunch_end")
        if lunch_start and lunch_end and lunch_start >= lunch_end:
            self.add_error(
                "lunch_end",
                "El fin de la ventana de almuerzo debe ser posterior a su inicio.",
            )
        if cleaned.get("lunch_enabled") and not cleaned.get("lunch_minutes"):
            self.add_error(
                "lunch_minutes",
                "Indica una duración de almuerzo mayor que cero.",
            )
        return cleaned

