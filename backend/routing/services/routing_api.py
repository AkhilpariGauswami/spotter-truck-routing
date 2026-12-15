"""OSRM driving route client with 3-route guarantee and perpendicular detour fallback."""

import math
from typing import Any, TypedDict

import httpx
from django.core.cache import cache

from .sampler import haversine_miles

OSRM_BASE_URL = "https://router.project-osrm.org/route/v1/driving"
USER_AGENT = "WeatherAwareTruckRouting/1.0 (https://localhost)"
METERS_PER_MILE = 1609.344
TIMEOUT_SECONDS = 15.0
CACHE_TTL_SECONDS = 1800  # 30 minutes
TARGET_ROUTE_COUNT = 3

# Candidate (along_fraction, perpendicular_offset_fraction) detour probes.
# Primary midpoint offsets are +/-7% (~5-10% of trip length), followed by fallbacks.
DETOUR_PROBES: tuple[tuple[float, float], ...] = (
    (0.50, 0.07),
    (0.50, -0.07),
    (0.50, 0.10),
    (0.50, -0.10),
    (0.50, 0.05),
    (0.50, -0.05),
    (0.35, 0.08),
    (0.65, -0.08),
)


class RoutingError(Exception):
    """Raised when OSRM fails to return a valid route."""


class NormalizedRoute(TypedDict):
    """Normalized OSRM driving route."""

    route_id: str
    name: str
    summary: str
    is_detour_fallback: bool
    distance_miles: float
    duration_minutes: float
    duration_seconds: float
    geometry: dict[str, Any]


def _query_osrm(coords_path: str, alternatives: str) -> dict[str, Any]:
    """Execute a single OSRM route HTTP GET request."""
    url = f"{OSRM_BASE_URL}/{coords_path}"
    params = {
        "alternatives": alternatives,
        "overview": "full",
        "geometries": "geojson",
        "steps": "false",
    }
    try:
        response = httpx.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise RoutingError(f"Failed to query OSRM routing API: {exc}") from exc

    if payload.get("code") != "Ok" or not payload.get("routes"):
        code = payload.get("code", "Unknown")
        message = payload.get("message", "No routes returned")
        raise RoutingError(f"OSRM error ({code}): {message}")

    return payload


def _extract_summary(osrm_route: dict[str, Any], fallback_label: str) -> str:
    """Extract a readable corridor summary from OSRM legs if present."""
    legs = osrm_route.get("legs") or []
    parts = [
        str(leg.get("summary")).strip()
        for leg in legs
        if isinstance(leg, dict) and str(leg.get("summary") or "").strip()
    ]
    if parts:
        # Deduplicate adjacent identical highway names across two-leg detour routes.
        deduped: list[str] = []
        for part in parts:
            if not deduped or deduped[-1] != part:
                deduped.append(part)
        return " -> ".join(deduped)
    return fallback_label


def _normalize_osrm_route(
    osrm_route: dict[str, Any],
    is_detour_fallback: bool,
    fallback_label: str,
) -> dict[str, Any] | None:
    """Convert raw OSRM route payload into normalized distance/duration/geometry dict."""
    geometry = osrm_route.get("geometry")
    if (
        not isinstance(geometry, dict)
        or geometry.get("type") != "LineString"
        or len(geometry.get("coordinates") or []) < 2
    ):
        return None

    distance_meters = float(osrm_route.get("distance", 0.0))
    duration_seconds = float(osrm_route.get("duration", 0.0))

    return {
        "summary": _extract_summary(osrm_route, fallback_label),
        "is_detour_fallback": is_detour_fallback,
        "distance_miles": distance_meters / METERS_PER_MILE,
        "duration_minutes": duration_seconds / 60.0,
        "duration_seconds": duration_seconds,
        "geometry": {
            "type": "LineString",
            "coordinates": [
                [float(pt[0]), float(pt[1])] for pt in geometry["coordinates"]
            ],
        },
    }


def _sample_polyline_points(
    coordinates: list[list[float]],
    fractions: list[float],
) -> list[tuple[float, float]]:
    """Sample (lat, lon) points along a polyline by arc-length fraction."""
    cum: list[float] = [0.0]
    for idx in range(1, len(coordinates)):
        lon_a, lat_a = coordinates[idx - 1]
        lon_b, lat_b = coordinates[idx]
        cum.append(cum[-1] + haversine_miles(lat_a, lon_a, lat_b, lon_b))

    total = cum[-1]
    if total <= 1e-9:
        return [(coordinates[0][1], coordinates[0][0]) for _ in fractions]

    sampled: list[tuple[float, float]] = []
    seg_idx = 0
    for frac in fractions:
        target = frac * total
        while seg_idx < len(coordinates) - 2 and cum[seg_idx + 1] < target:
            seg_idx += 1
        seg_start = cum[seg_idx]
        seg_end = cum[seg_idx + 1]
        seg_len = seg_end - seg_start
        lon_a, lat_a = coordinates[seg_idx]
        lon_b, lat_b = coordinates[seg_idx + 1]
        t = 0.0 if seg_len <= 1e-12 else max(0.0, min(1.0, (target - seg_start) / seg_len))
        sampled.append((lat_a + t * (lat_b - lat_a), lon_a + t * (lon_b - lon_a)))
    return sampled


def _is_nearly_identical(route_a: dict[str, Any], route_b: dict[str, Any]) -> bool:
    """Detect whether two routes follow virtually the same corridor."""
    dist_a = route_a["distance_miles"]
    dist_b = route_b["distance_miles"]
    avg_dist = max(0.1, (dist_a + dist_b) / 2.0)

    if abs(dist_a - dist_b) > max(1.0, 0.03 * avg_dist):
        return False

    coords_a = route_a["geometry"]["coordinates"]
    coords_b = route_b["geometry"]["coordinates"]

    interior_fracs = [0.2, 0.35, 0.5, 0.65, 0.8]
    dense_fracs = [i / 20.0 for i in range(21)]

    samples_a = _sample_polyline_points(coords_a, interior_fracs)
    dense_b = _sample_polyline_points(coords_b, dense_fracs)
    samples_b = _sample_polyline_points(coords_b, interior_fracs)
    dense_a = _sample_polyline_points(coords_a, dense_fracs)

    max_dev_a = max(
        min(haversine_miles(pa[0], pa[1], pb[0], pb[1]) for pb in dense_b)
        for pa in samples_a
    )
    max_dev_b = max(
        min(haversine_miles(pb[0], pb[1], pa[0], pa[1]) for pa in dense_a)
        for pb in samples_b
    )

    tolerance_miles = max(0.25, min(2.0, 0.015 * avg_dist))
    return max(max_dev_a, max_dev_b) < tolerance_miles


def _compute_perpendicular_waypoint(
    origin_lat: float,
    origin_lon: float,
    dest_lat: float,
    dest_lon: float,
    along_fraction: float,
    perp_offset_fraction: float,
) -> tuple[float, float] | None:
    """Compute a perpendicular detour waypoint scaled by local latitude cosine."""
    mid_lat = origin_lat + along_fraction * (dest_lat - origin_lat)
    mid_lon = origin_lon + along_fraction * (dest_lon - origin_lon)
    cos_lat = max(0.1, math.cos(math.radians(mid_lat)))

    dx = (dest_lon - origin_lon) * cos_lat
    dy = dest_lat - origin_lat
    chord_len = math.hypot(dx, dy)
    if chord_len < 1e-6:
        return None

    perp_x = -dy / chord_len
    perp_y = dx / chord_len

    wp_lat = mid_lat + perp_offset_fraction * chord_len * perp_y
    wp_lon = mid_lon + (perp_offset_fraction * chord_len * perp_x) / cos_lat

    wp_lat = max(-85.0, min(85.0, wp_lat))
    wp_lon = ((wp_lon + 180.0) % 360.0) - 180.0
    return wp_lat, wp_lon


def fetch_routes(
    origin_lat: float,
    origin_lon: float,
    dest_lat: float,
    dest_lon: float,
) -> list[NormalizedRoute]:
    """Fetch up to 3 distinct driving routes from OSRM, using detour fallbacks if needed."""
    cache_key = (
        f"osrm:routes:v1:"
        f"{origin_lat:.5f},{origin_lon:.5f}:{dest_lat:.5f},{dest_lon:.5f}"
    )
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    primary_path = f"{origin_lon},{origin_lat};{dest_lon},{dest_lat}"
    primary_payload = _query_osrm(primary_path, alternatives="3")

    unique_routes: list[dict[str, Any]] = []
    for idx, raw_route in enumerate(primary_payload.get("routes", [])):
        normalized = _normalize_osrm_route(
            raw_route,
            is_detour_fallback=False,
            fallback_label=f"Route {idx + 1}",
        )
        if normalized is None:
            continue
        if not any(_is_nearly_identical(normalized, existing) for existing in unique_routes):
            unique_routes.append(normalized)
        if len(unique_routes) >= TARGET_ROUTE_COUNT:
            break

    if len(unique_routes) < TARGET_ROUTE_COUNT:
        for along_frac, perp_frac in DETOUR_PROBES:
            if len(unique_routes) >= TARGET_ROUTE_COUNT:
                break
            waypoint = _compute_perpendicular_waypoint(
                origin_lat=origin_lat,
                origin_lon=origin_lon,
                dest_lat=dest_lat,
                dest_lon=dest_lon,
                along_fraction=along_frac,
                perp_offset_fraction=perp_frac,
            )
            if waypoint is None:
                break

            wp_lat, wp_lon = waypoint
            detour_path = (
                f"{origin_lon},{origin_lat};"
                f"{wp_lon:.6f},{wp_lat:.6f};"
                f"{dest_lon},{dest_lat}"
            )
            try:
                detour_payload = _query_osrm(detour_path, alternatives="false")
            except RoutingError:
                continue

            for raw_route in detour_payload.get("routes", []):
                normalized = _normalize_osrm_route(
                    raw_route,
                    is_detour_fallback=True,
                    fallback_label=f"Alternate Corridor {len(unique_routes) + 1}",
                )
                if normalized is None:
                    continue
                if not any(
                    _is_nearly_identical(normalized, existing)
                    for existing in unique_routes
                ):
                    unique_routes.append(normalized)
                    break

    final_routes: list[NormalizedRoute] = []
    for idx, route in enumerate(unique_routes[:TARGET_ROUTE_COUNT], start=1):
        final_routes.append(
            {
                "route_id": f"route_{idx}",
                "name": f"Route {idx}",
                "summary": route["summary"],
                "is_detour_fallback": route["is_detour_fallback"],
                "distance_miles": route["distance_miles"],
                "duration_minutes": route["duration_minutes"],
                "duration_seconds": route["duration_seconds"],
                "geometry": route["geometry"],
            }
        )

    cache.set(cache_key, final_routes, timeout=CACHE_TTL_SECONDS)
    return final_routes
