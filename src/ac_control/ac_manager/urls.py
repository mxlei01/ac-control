"""URL routes for the `ac_manager` app."""

from __future__ import annotations

from django.urls import path

from ac_control.ac_manager import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("api/overview", views.api_overview, name="api_overview"),
    path("api/sync-config", views.api_sync_config, name="api_sync_config"),
    path("api/ota-update-all", views.api_ota_update_all, name="api_ota_update_all"),
    path("api/units/<slug:slug>/update", views.api_unit_update, name="api_unit_update"),
    path("api/units/<slug:slug>/toggle", views.api_unit_toggle, name="api_unit_toggle"),
    path("api/units/<slug:slug>/ota-update", views.api_unit_ota_update, name="api_unit_ota_update"),
]
