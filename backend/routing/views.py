"""DRF API views for health checks, geocoding, and route risk analysis."""

from typing import Any

from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import (
    GeocodeResultSerializer,
    RouteAnalyzeRequestSerializer,
    RouteAnalyzeResponseSerializer,
)
from .services import analyzer, geocoding, routing_api, weather


def _resolve_endpoint_location(
    text_value: str,
    coords_value: dict[str, Any] | None,
    role: str,
) -> dict[str, Any]:
    """Resolve an origin or destination from explicit coords or Photon geocoding."""
    if coords_value:
        label = (
            (coords_value.get("label") or "").strip()
            or text_value
            or f"{coords_value['lat']:.4f}, {coords_value['lon']:.4f}"
        )
        return {
            "label": label,
            "lat": float(coords_value["lat"]),
            "lon": float(coords_value["lon"]),
        }

    matches = geocoding.geocode(text_value, limit=5)
    if not matches:
        raise ValueError(f"Could not geocode {role}: '{text_value}'.")
    return matches[0]


class HealthView(APIView):
    """Liveness check endpoint."""

    def get(self, request: Request) -> Response:
        return Response({"status": "ok"}, status=status.HTTP_200_OK)


class GeocodeView(APIView):
    """Forward geocoding endpoint backed by Komoot Photon."""

    def get(self, request: Request) -> Response:
        query = (request.query_params.get("q") or "").strip()
        if not query:
            return Response(
                {"detail": "Query parameter 'q' is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            results = geocoding.geocode(query)
        except geocoding.GeocodingError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        serializer = GeocodeResultSerializer(results, many=True)
        return Response({"results": serializer.data}, status=status.HTTP_200_OK)


class RouteAnalyzeView(APIView):
    """Analyze up to 3 driving corridors with checkpoint weather risk."""

    def post(self, request: Request) -> Response:
        request_serializer = RouteAnalyzeRequestSerializer(data=request.data)
        request_serializer.is_valid(raise_exception=True)
        data = request_serializer.validated_data

        try:
            origin = _resolve_endpoint_location(
                text_value=data.get("origin", ""),
                coords_value=data.get("origin_coords"),
                role="origin",
            )
            destination = _resolve_endpoint_location(
                text_value=data.get("destination", ""),
                coords_value=data.get("destination_coords"),
                role="destination",
            )
        except ValueError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except geocoding.GeocodingError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        try:
            analysis = analyzer.analyze_routes(
                origin=origin,
                destination=destination,
                departure_time=data["departure_time"],
                load_weight_lbs=data["load_weight_lbs"],
                sample_interval_miles=data["sample_interval_miles"],
            )
        except routing_api.RoutingError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except weather.WeatherError as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        response_serializer = RouteAnalyzeResponseSerializer(analysis)
        return Response(response_serializer.data, status=status.HTTP_200_OK)
