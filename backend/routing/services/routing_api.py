"""OSRM driving route client with retries, 3-route guarantee, and resilient detour fallback."""

import logging
import math
import time
from typing import Any, Sequence, TypedDict

import httpx
from django.core.cache import cache

from .http_utils import UpstreamRequestError, fetch_json_with_retry
from .sampler import haversine_miles

OSRM_BASE_URL = "https://router.project-osrm.org/route/v1/driving"
USER_AGENT = "SpotterTruckRouting/1.0"
METERS_PER_MILE = 1609.344
TIMEOUT_SECONDS = 15.0
DETOUR_TIMEOUT_SECONDS = 10.0
CACHE_TTL_SECONDS = 1800  # 30 minutes
TARGET_ROUTE_COUNT = 3
MAX_RETRIES = 2
RETRY_BACKOFF_SECONDS = 0.5
MAX_POLYLINE_POINTS = 600
MIN_SYNTH_POLYLINE_POINTS = 25

logger = logging.getLogger(__name__)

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

# Perpendicular sine-arch offsets used to synthesize slight-detour corridors locally
# when secondary OSRM detour calls fail, time out, or get rate-limited.
SYNTH_DETOUR_OFFSETS: tuple[float, ...] = (0.055, -0.070, 0.095, -0.110, 0.135, -0.150)


class RoutingError(Exception):
    """Raised when OSRM fails to return a valid route."""

    def __init__(self, message: str, *, is_transient: bool = False) -> None:
        super().__init__(message)
        self.is_transient = is_transient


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


def _query_osrm(
    coords_path: str,
    alternatives: str,
    *,
    max_retries: int = MAX_RETRIES,
    timeout: float = TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Execute an OSRM route HTTP GET request with transient retry and backoff."""
    url = f"{OSRM_BASE_URL}/{coords_path}"
    params = {
        "alternatives": alternatives,
        "overview": "simplified",
        "geometries": "geojson",
        "steps": "false",
    }
    try:
        payload = fetch_json_with_retry(
            lambda: httpx.get(
                url,
                params=params,
                headers={"User-Agent": USER_AGENT},
                timeout=timeout,
            ),
            service_label="OSRM routing API",
            url=url,
            timeout_seconds=timeout,
            max_attempts=max(1, max_retries + 1),
            backoff_base_seconds=RETRY_BACKOFF_SECONDS,
            sleep_fn=time.sleep,
            logger=logger,
            message_keys=("message", "reason", "error", "detail"),
        )
    except UpstreamRequestError as exc:
        raise RoutingError(str(exc), is_transient=exc.is_transient) from exc

    if not isinstance(payload, dict) or payload.get("code") != "Ok" or not payload.get("routes"):
        code = payload.get("code", "Unknown") if isinstance(payload, dict) else "Invalid"
        message = (
            payload.get("message", "No routes returned")
            if isinstance(payload, dict)
            else "Unexpected OSRM payload"
        )
        raise RoutingError(f"OSRM error ({code}): {message}", is_transient=False)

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


def _downsample_coordinates(
    raw_coords: Sequence[Sequence[float]],
    max_points: int = MAX_POLYLINE_POINTS,
) -> list[list[float]]:
    """Normalize [lon, lat] coordinates and cap vertex count while preserving endpoints."""
    cleaned = [[float(pt[0]), float(pt[1])] for pt in raw_coords]
    if len(cleaned) <= max_points or max_points < 2:
        return cleaned

    last_idx = len(cleaned) - 1
    return [cleaned[(i * last_idx) // (max_points - 1)] for i in range(max_points)]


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
            "coordinates": _downsample_coordinates(geometry["coordinates"]),
        },
    }


def _cumulative_haversine_miles(coordinates: Sequence[Sequence[float]]) -> list[float]:
    """Compute cumulative Haversine mileage at each [lon, lat] vertex."""
    cum: list[float] = [0.0]
    for idx in range(1, len(coordinates)):
        lon_a, lat_a = float(coordinates[idx - 1][0]), float(coordinates[idx - 1][1])
        lon_b, lat_b = float(coordinates[idx][0]), float(coordinates[idx][1])
        cum.append(cum[-1] + haversine_miles(lat_a, lon_a, lat_b, lon_b))
    return cum


def _sample_polyline_points(
    coordinates: list[list[float]],
    fractions: list[float],
) -> list[tuple[float, float]]:
    """Sample (lat, lon) points along a polyline by arc-length fraction."""
    cum = _cumulative_haversine_miles(coordinates)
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


def _compass_direction(d_lat: float, d_lon: float) -> str:
    """Return primary cardinal direction for a perpendicular offset vector."""
    if abs(d_lat) >= abs(d_lon):
        return "North" if d_lat >= 0 else "South"
    return "East" if d_lon >= 0 else "West"


def _synthesize_detour_route(
    primary_route: dict[str, Any],
    offset_fraction: float,
) -> dict[str, Any] | None:
    """Synthesize a smooth slight-detour corridor geometry from the primary route."""
    coords = primary_route["geometry"]["coordinates"]
    if len(coords) < 2:
        return None

    origin_lon, origin_lat = float(coords[0][0]), float(coords[0][1])
    dest_lon, dest_lat = float(coords[-1][0]), float(coords[-1][1])
    mid_lat = 0.5 * (origin_lat + dest_lat)
    cos_lat = max(0.1, math.cos(math.radians(mid_lat)))

    dx = (dest_lon - origin_lon) * cos_lat
    dy = dest_lat - origin_lat
    chord_len = math.hypot(dx, dy)
    if chord_len < 1e-6:
        return None

    perp_x = -dy / chord_len
    perp_y = dx / chord_len

    if len(coords) < MIN_SYNTH_POLYLINE_POINTS:
        fracs = [i / (MIN_SYNTH_POLYLINE_POINTS - 1) for i in range(MIN_SYNTH_POLYLINE_POINTS)]
        base_coords = [
            [lon, lat] for lat, lon in _sample_polyline_points(coords, fracs)
        ]
        base_coords[0] = [origin_lon, origin_lat]
        base_coords[-1] = [dest_lon, dest_lat]
    else:
        base_coords = [[float(pt[0]), float(pt[1])] for pt in coords]

    cum = _cumulative_haversine_miles(base_coords)
    total_hav = cum[-1]
    if total_hav <= 1e-9:
        return None

    bent_coords: list[list[float]] = [[origin_lon, origin_lat]]
    for idx in range(1, len(base_coords) - 1):
        lon, lat = base_coords[idx]
        frac = cum[idx] / total_hav
        envelope = math.sin(math.pi * frac)
        shift_lat = offset_fraction * chord_len * perp_y * envelope
        shift_lon = (offset_fraction * chord_len * perp_x * envelope) / cos_lat
        new_lat = max(-85.0, min(85.0, lat + shift_lat))
        new_lon = lon + shift_lon
        if new_lon < -180.0 or new_lon > 180.0:
            new_lon = ((new_lon + 180.0) % 360.0) - 180.0
        bent_coords.append([round(new_lon, 6), round(new_lat, 6)])
    bent_coords.append([dest_lon, dest_lat])

    synth_hav = _cumulative_haversine_miles(bent_coords)[-1]
    geom_ratio = synth_hav / total_hav if total_hav > 1e-9 else 1.0
    distance_scale = max(geom_ratio, 1.0 + abs(offset_fraction) * 0.6)
    duration_scale = distance_scale * 1.02

    direction = _compass_direction(offset_fraction * perp_y, offset_fraction * perp_x)
    base_summary = str(primary_route.get("summary") or "").strip()
    if not base_summary or base_summary.startswith("Route "):
        summary = f"{direction} Alternate Corridor (Est.)"
    else:
        summary = f"{base_summary} ({direction} Alternate)"

    duration_seconds = float(primary_route["duration_seconds"]) * duration_scale
    return {
        "summary": summary,
        "is_detour_fallback": True,
        "distance_miles": float(primary_route["distance_miles"]) * distance_scale,
        "duration_minutes": duration_seconds / 60.0,
        "duration_seconds": duration_seconds,
        "geometry": {
            "type": "LineString",
            "coordinates": bent_coords,
        },
    }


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
                detour_payload = _query_osrm(
                    detour_path,
                    alternatives="false",
                    timeout=DETOUR_TIMEOUT_SECONDS,
                )
            except RoutingError as exc:
                if exc.is_transient:
                    logger.warning(
                        "OSRM detour probe failed transiently (%s); synthesizing remaining alternatives.",
                        exc,
                    )
                    break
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

    if len(unique_routes) < TARGET_ROUTE_COUNT and unique_routes:
        primary_route = unique_routes[0]
        for offset_frac in SYNTH_DETOUR_OFFSETS:
            if len(unique_routes) >= TARGET_ROUTE_COUNT:
                break
            synthesized = _synthesize_detour_route(primary_route, offset_frac)
            if synthesized is None:
                continue
            if not any(
                _is_nearly_identical(synthesized, existing)
                for existing in unique_routes
            ):
                unique_routes.append(synthesized)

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
