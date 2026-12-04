from django.urls import path

from accounts.views import account_page

from . import views

urlpatterns = [
    path('klijenti/', views.platform_clients, name='platform_clients'),
    path('klijenti/dokumenti/', views.platform_documents, name='platform_documents'),
    path(
        'klijenti/dokumenti/biblioteka/<int:pk>/',
        views.platform_library_detail,
        name='platform_library_detail',
    ),
    path(
        'klijenti/dokumenti/biblioteka/<int:pk>/verzija/<int:version_id>/preuzmi/',
        views.platform_library_download,
        name='platform_library_download',
    ),
    path(
        'klijenti/dokumenti/biblioteka/<int:pk>/verzija/<int:version_id>/pregled/',
        views.platform_library_preview,
        name='platform_library_preview',
    ),
    path(
        'klijenti/dokumenti/biblioteka/<int:pk>/verzija/<int:version_id>/pregled-sa-podacima/',
        views.platform_library_preview_filled,
        name='platform_library_preview_filled',
    ),
    path(
        'klijenti/dokumenti/klijentski/<int:pk>/',
        views.platform_client_document_detail,
        name='platform_client_document_detail',
    ),
    path(
        'klijenti/dokumenti/klijentski/<int:pk>/verzija/<int:version_id>/preuzmi/',
        views.platform_client_doc_download,
        name='platform_client_doc_download',
    ),
    path(
        'klijenti/dokumenti/klijentski/<int:pk>/verzija/<int:version_id>/pregled/',
        views.platform_client_doc_preview,
        name='platform_client_doc_preview',
    ),
    path(
        'klijenti/dokumenti/klijentski/<int:pk>/verzija/<int:version_id>/pregled-sa-podacima/',
        views.platform_client_doc_preview_filled,
        name='platform_client_doc_preview_filled',
    ),
    path('klijenti/<int:pk>/', views.platform_client_detail, name='platform_client_detail'),
    path(
        'klijenti/<int:company_pk>/lokacija/<int:pk>/',
        views.platform_location_detail,
        name='platform_location_detail',
    ),
    path('podesavanja/', views.settings_page, name='settings'),
    path('podesavanja/nalog/', account_page, name='account'),
    path('podesavanja/firma/', views.settings_company, name='settings_company'),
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
