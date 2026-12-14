from django.urls import path

from . import views


urlpatterns = [
    path("", views.home, name="home"),
    path("week/<str:week_start>/", views.schedule, name="schedule"),
    path("week/<str:week_start>/assignment/<int:person_id>/<int:day>/", views.assignment_save, name="assignment_save"),
    path("week/<str:week_start>/clear/", views.schedule_clear, name="schedule_clear"),
    path("novedades/", views.novelties, name="novelties"),
    path("novedades/<str:week_start>/", views.novelties_week, name="novelties_week"),
    path(
        "novedades/<str:week_start>/assignment/<int:person_id>/<int:day>/",
        views.novelty_save,
        name="novelty_save",
    ),
    path(
        "novedades/<str:week_start>/assignment/<int:person_id>/<int:day>/history/delete/",
        views.novelty_history_delete,
        name="novelty_history_delete",
    ),
    path("people/", views.people, name="people"),
    path(
        "people/<int:person_id>/vacations/<int:period_id>/delete/",
        views.vacation_period_delete,
        name="vacation_period_delete",
    ),
    path("people/<int:person_id>/toggle/", views.person_toggle_active, name="person_toggle_active"),
    path("people/<int:person_id>/continue/", views.person_toggle_continues, name="person_toggle_continues"),
    path("branches/", views.branches, name="branches"),
    path("branches/<int:branch_id>/toggle/", views.branch_toggle_active, name="branch_toggle_active"),
    path("analysis/", views.analysis, name="analysis"),
    path(
        "analysis/person/<int:person_id>/",
        views.analysis_person_detail,
        name="analysis_person_detail",
    ),
    path("logs/", views.logs, name="logs"),
    path("exports/schedule/", views.schedule_export, name="schedule_export"),
    path("exports/schedule/pdf/", views.schedule_pdf, name="schedule_pdf"),
    path("exports/novelties/", views.novelties_export, name="novelties_export"),
    path("exports/analysis/", views.analysis_export, name="analysis_export"),
]
