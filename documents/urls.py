from django.urls import path

from . import views

urlpatterns = [
    path('opsti-dokumenti/', views.general_documents, name='general_documents'),
    path(
        'opsti-dokumenti/<int:pk>/pregled/',
        views.general_document_preview,
        name='general_document_preview',
    ),
    path(
        'opsti-dokumenti/<int:pk>/preuzmi/',
        views.general_document_download,
        name='general_document_download',
    ),
    path(
        'opsti-dokumenti/sistem/<int:pk>/pregled/',
        views.managed_document_preview,
        name='managed_document_preview',
    ),
    path(
        'opsti-dokumenti/sistem/<int:pk>/preuzmi/',
        views.managed_document_download,
        name='managed_document_download',
    ),
    path('plan/', views.library, {'kind': 'HP'}, name='plan'),
    path('procedure/', views.library, {'kind': 'PR'}, name='procedures'),
    path('uputstva/', views.library, {'kind': 'UP'}, name='instructions'),
    path('obrasci/', views.library, {'kind': 'OB'}, name='forms'),
    path('inspekcija/', views.library, {'kind': 'IN'}, name='inspection'),
    path('dokument/<slug:code>/kontrola/<int:pk>/', views.inspection_run, name='inspection_run'),
    path('dokument/<slug:code>/', views.detail, name='document'),
]
