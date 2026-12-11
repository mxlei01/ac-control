"""Root URL configuration for Mitsubishi AC Control WebUI."""

from __future__ import annotations

from django.urls import include, path

urlpatterns = [
    path("", include("ac_control.ac_manager.urls")),
]
