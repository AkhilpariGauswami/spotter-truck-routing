"""DRF serializers for geocoding and route risk analysis endpoints."""

from datetime import timezone
from typing import Any

from rest_framework import serializers

from .services.sampler import ALLOWED_SAMPLE_INTERVALS


class GeocodeResultSerializer(serializers.Serializer):
    """Normalized geocoding match."""

    label = serializers.CharField()
    lat = serializers.FloatField()
    lon = serializers.FloatField()


class CoordinateSerializer(serializers.Serializer):
    """Latitude/longitude coordinate payload with optional human label."""

    lat = serializers.FloatField(min_value=-90.0, max_value=90.0)
    lon = serializers.FloatField(min_value=-180.0, max_value=180.0)
    label = serializers.CharField(required=False, allow_blank=True, default="")


class RouteAnalyzeRequestSerializer(serializers.Serializer):
    """Input validation for POST /api/routes/analyze/."""

    origin = serializers.CharField(required=False, allow_blank=True)
    origin_coords = CoordinateSerializer(required=False)
    destination = serializers.CharField(required=False, allow_blank=True)
    destination_coords = CoordinateSerializer(required=False)
    departure_time = serializers.DateTimeField(required=True)
    load_weight_lbs = serializers.FloatField(
        min_value=0.0,
        max_value=120000.0,
        required=True,
    )
    sample_interval_miles = serializers.IntegerField(required=True)

    def validate_sample_interval_miles(self, value: int) -> int:
        """Restrict checkpoint sampling to supported intervals (10, 25, or 50 miles)."""
        if value not in ALLOWED_SAMPLE_INTERVALS:
            raise serializers.ValidationError(
                f"sample_interval_miles must be one of {list(ALLOWED_SAMPLE_INTERVALS)}."
            )
        return value

    def validate_departure_time(self, value: Any) -> Any:
        """Ensure departure_time is UTC-aware."""
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Require either text query or explicit coordinates for origin and destination."""
        origin_text = (attrs.get("origin") or "").strip()
        destination_text = (attrs.get("destination") or "").strip()

        if not origin_text and not attrs.get("origin_coords"):
            raise serializers.ValidationError(
                {"origin": "Provide either 'origin' or 'origin_coords'."}
            )
        if not destination_text and not attrs.get("destination_coords"):
            raise serializers.ValidationError(
                {"destination": "Provide either 'destination' or 'destination_coords'."}
            )

        attrs["origin"] = origin_text
        attrs["destination"] = destination_text
        return attrs


class WeatherSampleSerializer(serializers.Serializer):
    """Checkpoint weather metrics."""

    wind_mph = serializers.FloatField()
    rain_in_hr = serializers.FloatField()
    snow_in_hr = serializers.FloatField()
    source = serializers.CharField()


class RiskAssessmentSerializer(serializers.Serializer):
    """Checkpoint weather and load-weight risk assessment."""

    level = serializers.CharField()
    score = serializers.IntegerField()
    base_level = serializers.CharField()
    load_escalated = serializers.BooleanField()
    dominant_factor = serializers.CharField()
    reason = serializers.CharField()


class CheckpointSerializer(serializers.Serializer):
    """Sampled route checkpoint with ETA, weather, and risk."""

    index = serializers.IntegerField()
    lat = serializers.FloatField()
    lon = serializers.FloatField()
    distance_from_start_miles = serializers.FloatField()
    segment_miles = serializers.FloatField()
    eta = serializers.DateTimeField(default_timezone=timezone.utc)
    weather = WeatherSampleSerializer()
    risk = RiskAssessmentSerializer()


class RiskSummarySerializer(serializers.Serializer):
    """Aggregated route-level risk summary."""

    max_level = serializers.CharField()
    max_score = serializers.IntegerField()
    weighted_score = serializers.FloatField()
    rank = serializers.IntegerField()
    recommended = serializers.BooleanField()
    max_risk_level = serializers.CharField(required=False)
    average_risk_score = serializers.FloatField(required=False)
    miles_by_risk = serializers.DictField(
        child=serializers.FloatField(), required=False
    )
    has_no_travel = serializers.BooleanField(required=False)
    is_recommended = serializers.BooleanField(required=False)
    recommendation_reason = serializers.CharField(required=False)


class GeoJSONLineStringSerializer(serializers.Serializer):
    """GeoJSON LineString geometry."""

    type = serializers.CharField()
    coordinates = serializers.ListField(
        child=serializers.ListField(child=serializers.FloatField())
    )


class AnalyzedRouteSerializer(serializers.Serializer):
    """Single analyzed driving corridor."""

    route_id = serializers.CharField()
    name = serializers.CharField()
    summary = serializers.CharField()
    is_detour_fallback = serializers.BooleanField()
    distance_miles = serializers.FloatField()
    duration_minutes = serializers.FloatField()
    duration_seconds = serializers.FloatField()
    geometry = GeoJSONLineStringSerializer()
    risk_summary = RiskSummarySerializer()
    checkpoints = CheckpointSerializer(many=True)


class RouteAnalyzeResponseSerializer(serializers.Serializer):
    """Top-level response payload for POST /api/routes/analyze/."""

    origin = GeocodeResultSerializer()
    destination = GeocodeResultSerializer()
    departure_time = serializers.DateTimeField(default_timezone=timezone.utc)
    load_weight_lbs = serializers.FloatField()
    sample_interval_miles = serializers.IntegerField()
    recommended_route_id = serializers.CharField(allow_null=True, required=False)
    all_routes_unsafe = serializers.BooleanField(required=False)
    routes = AnalyzedRouteSerializer(many=True)
    heatmap = serializers.DictField()
