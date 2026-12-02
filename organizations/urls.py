from django.urls import path

from accounts.views import account_page

from . import views

urlpatterns = [
    path('klijenti/', views.platform_clients, name='platform_clients'),
    path('klijenti/dokumenti/', views.platform_documents, name='platform_documents'),
    path('klijenti/<int:pk>/', views.platform_client_detail, name='platform_client_detail'),
    path(
        'klijenti/<int:company_pk>/lokacija/<int:pk>/',
        views.platform_location_detail,
        name='platform_location_detail',
    ),
    path('podesavanja/', views.settings_page, name='settings'),
    path('podesavanja/nalog/', account_page, name='account'),
    path('lokacija/', views.switch_location, name='switch_location'),
    path('podesavanja/lokacije/', views.settings_locations, name='settings_locations'),
    path(
        'podesavanja/lokacije/<int:pk>/',
        views.settings_location_detail,
        name='settings_location_detail',
    ),
    path('podesavanja/korisnici/', views.settings_users, name='settings_users'),
    path('lokacija/izlaz/', views.leave_location_work, name='leave_location_work'),
    path('podesavanja/konfiguracija/', views.settings_config, name='settings_config'),
    path('podesavanja/zadaci/', views.task_settings, name='task_settings'),
    path('podesavanja/<slug:section>/', views.settings_section, name='settings_section'),
]
