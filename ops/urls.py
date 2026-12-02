from django.urls import path

from . import views

urlpatterns = [
    path('danas/', views.today, name='today'),
    path('temperature/', views.temperatures, name='temperatures'),
    path('temperature/korektivna/<int:pk>/', views.temperature_corrective, name='temperature_corrective'),
    path(
        'temperature/pozicija/<int:pk>/istorija/',
        views.temperature_spot_history,
        name='temperature_spot_history',
    ),
    path(
        'temperature/obaveza/<int:pk>/izuzmi/',
        views.temperature_duty_exempt,
        name='temperature_duty_exempt',
    ),
    path('alerti/', views.alerts, name='alerts'),
    path('alerti/epizoda/<int:pk>/', views.alarm_episode_detail, name='alarm_episode_detail'),
    path(
        'alerti/epizoda/<int:pk>/potvrdi/',
        views.alarm_episode_acknowledge,
        name='alarm_episode_acknowledge',
    ),
    path(
        'alerti/epizoda/<int:pk>/reakcija/',
        views.alarm_episode_react,
        name='alarm_episode_react',
    ),
    path(
        'alerti/epizoda/<int:pk>/korektivna/',
        views.alarm_episode_create_corrective,
        name='alarm_episode_create_corrective',
    ),
    path(
        'alerti/epizoda/<int:pk>/administrativno-zatvori/',
        views.alarm_episode_admin_close,
        name='alarm_episode_admin_close',
    ),
    path('zadaci/', views.tasks_page, name='tasks'),
    path(
        'zadaci/propust/<int:pk>/',
        views.missed_task_detail,
        name='missed_task_detail',
    ),
    path(
        'zadaci/propust/<int:pk>/objasni/',
        views.missed_task_explain,
        name='missed_task_explain',
    ),
    path(
        'zadaci/propust/<int:pk>/pregled/',
        views.missed_task_review,
        name='missed_task_review',
    ),
    path('danas/zadatak/<int:pk>/', views.task_done, name='task_done'),
    path('zadaci/<int:pk>/', views.task_detail, name='task_detail'),
    path(
        'zadaci/higijena-periodicna/<int:pk>/',
        views.hygiene_periodic_done,
        name='hygiene_periodic_done',
    ),
    path('higijena/', views.hygiene_list, name='hygiene_list'),
    path('higijena/danas/', views.hygiene_open_today, name='hygiene_today'),
    path('higijena/<int:pk>/', views.hygiene_detail, name='hygiene_detail'),
    path('higijena/<int:pk>/stavka/<int:line_id>/', views.hygiene_toggle, name='hygiene_toggle'),
    path('prijem/', views.receiving_list, name='receiving_list'),
    path('prijem/otvoreni/', views.receiving_open, name='receiving_open'),
    path('prijem/novi/', views.receiving_create, name='receiving_create'),
    path('prijem/<int:pk>/', views.receiving_detail, name='receiving_detail'),
    path(
        'prijem/<int:pk>/korektivna/',
        views.receiving_create_corrective,
        name='receiving_create_corrective',
    ),
    path('korektivne/', views.corrective_list, name='corrective_list'),
    path('korektivne/nova/', views.corrective_create, name='corrective_create'),
    path('korektivne/<int:pk>/', views.corrective_detail, name='corrective_detail'),
    path(
        'korektivne/<int:pk>/izmeni/',
        views.corrective_update_draft,
        name='corrective_update_draft',
    ),
    path(
        'korektivne/<int:pk>/otvori/',
        views.corrective_open,
        name='corrective_open',
    ),
    path(
        'korektivne/<int:pk>/izvrsi/',
        views.corrective_execute,
        name='corrective_execute',
    ),
    path(
        'korektivne/<int:pk>/verifikuj/',
        views.corrective_verify,
        name='corrective_verify',
    ),
]
