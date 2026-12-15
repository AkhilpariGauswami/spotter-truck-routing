"""URL routing for the Day 1 routing API."""

from django.urls import path

from .views import GeocodeView, HealthView, RouteAnalyzeView

urlpatterns = [
    path("health/", HealthView.as_view(), name="health"),
    path("geocode/", GeocodeView.as_view(), name="geocode"),
    path("routes/analyze/", RouteAnalyzeView.as_view(), name="routes-analyze"),
]
