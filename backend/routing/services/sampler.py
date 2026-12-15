"""Route checkpoint sampling along GeoJSON polylines using Haversine distance."""

import math
from datetime import datetime, timedelta, timezone
from typing import Sequence, TypedDict

EARTH_RADIUS_MILES = 3958.7613
ALLOWED_SAMPLE_INTERVALS = (10, 25, 50)


class RouteCheckpoint(TypedDict):
    """Single interpolated checkpoint along a route polyline."""

    index: int
    lat: float
    lon: float
    distance_from_start_miles: float
    segment_miles: float
    eta: datetime


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in miles between two WGS84 points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.asin(min(1.0, math.sqrt(a)))
    return EARTH_RADIUS_MILES * c


def _validate_departure_time(departure_time: datetime) -> datetime:
    """Ensure departure_time is timezone-aware and normalized to UTC."""
    if departure_time.tzinfo is None or departure_time.utcoffset() is None:
        raise ValueError("departure_time must be timezone-aware.")
    return departure_time.astimezone(timezone.utc)


def _compute_voronoi_segment_miles(distances: list[float]) -> list[float]:
    """Assign each checkpoint the road span nearest to it so weights sum to total_distance."""
    count = len(distances)
    if count == 0:
        return []
    if count == 1:
        return [0.0]

    segments: list[float] = []
    for idx in range(count):
        if idx == 0:
            span = (distances[1] - distances[0]) / 2.0
        elif idx == count - 1:
            span = (distances[-1] - distances[-2]) / 2.0
        else:
            span = (distances[idx + 1] - distances[idx - 1]) / 2.0
        segments.append(span)
    return segments


def sample_route_checkpoints(
    coordinates: Sequence[Sequence[float]],
    total_distance_miles: float,
    total_duration_seconds: float,
    departure_time: datetime,
    sample_interval_miles: int,
) -> list[RouteCheckpoint]:
    """Walk a GeoJSON LineString and sample interpolated checkpoints at fixed intervals.

    Args:
        coordinates: Sequence of [lon, lat] pairs from a GeoJSON LineString.
        total_distance_miles: Authoritative route distance in miles.
        total_duration_seconds: Authoritative route duration in seconds.
        departure_time: Timezone-aware departure datetime.
        sample_interval_miles: Checkpoint spacing (10, 25, or 50 miles).

    Returns:
        Ordered list of checkpoints from origin (0 mi) to destination (total_distance_miles).
    """
    if sample_interval_miles not in ALLOWED_SAMPLE_INTERVALS:
        raise ValueError(
            f"sample_interval_miles must be one of {ALLOWED_SAMPLE_INTERVALS}, "
            f"got {sample_interval_miles}."
        )
    if len(coordinates) < 2:
        raise ValueError("LineString coordinates must contain at least 2 points.")
    if total_distance_miles < 0:
        raise ValueError("total_distance_miles must be non-negative.")
    if total_duration_seconds < 0:
        raise ValueError("total_duration_seconds must be non-negative.")

    utc_departure = _validate_departure_time(departure_time)

    # Compute cumulative Haversine distances along the polyline vertices.
    raw_cum_distances: list[float] = [0.0]
    for idx in range(1, len(coordinates)):
        lon_prev, lat_prev = float(coordinates[idx - 1][0]), float(coordinates[idx - 1][1])
        lon_curr, lat_curr = float(coordinates[idx][0]), float(coordinates[idx][1])
        step_miles = haversine_miles(lat_prev, lon_prev, lat_curr, lon_curr)
        raw_cum_distances.append(raw_cum_distances[-1] + step_miles)

    haversine_total = raw_cum_distances[-1]
    if total_distance_miles <= 1e-9 or haversine_total <= 1e-9:
        start_lon, start_lat = float(coordinates[0][0]), float(coordinates[0][1])
        return [
            {
                "index": 0,
                "lat": start_lat,
                "lon": start_lon,
                "distance_from_start_miles": 0.0,
                "segment_miles": 0.0,
                "eta": utc_departure,
            }
        ]

    # Normalize vertex cumulative distances to match authoritative total_distance_miles
    # while preserving exact proportional Haversine progress along every polyline edge.
    scale = total_distance_miles / haversine_total
    cum_distances = [d * scale for d in raw_cum_distances]
    cum_distances[-1] = float(total_distance_miles)

    target_distances: list[float] = [0.0]
    step = float(sample_interval_miles)
    next_dist = step
    while next_dist < total_distance_miles - 1e-4:
        target_distances.append(next_dist)
        next_dist += step
    target_distances.append(float(total_distance_miles))

    sampled_coords: list[tuple[float, float]] = []
    seg_idx = 0
    num_segments = len(coordinates) - 1

    for target in target_distances:
        if target <= 0.0:
            sampled_coords.append((float(coordinates[0][1]), float(coordinates[0][0])))
            continue
        if target >= total_distance_miles:
            sampled_coords.append((float(coordinates[-1][1]), float(coordinates[-1][0])))
            continue

        while seg_idx < num_segments - 1 and cum_distances[seg_idx + 1] < target:
            seg_idx += 1

        seg_start = cum_distances[seg_idx]
        seg_end = cum_distances[seg_idx + 1]
        seg_len = seg_end - seg_start

        lon_a, lat_a = float(coordinates[seg_idx][0]), float(coordinates[seg_idx][1])
        lon_b, lat_b = float(coordinates[seg_idx + 1][0]), float(coordinates[seg_idx + 1][1])

        if seg_len <= 1e-12:
            lat_interp, lon_interp = lat_a, lon_a
        else:
            frac = max(0.0, min(1.0, (target - seg_start) / seg_len))
            lat_interp = lat_a + frac * (lat_b - lat_a)
            lon_interp = lon_a + frac * (lon_b - lon_a)

        sampled_coords.append((lat_interp, lon_interp))

    segment_miles_list = _compute_voronoi_segment_miles(target_distances)

    checkpoints: list[RouteCheckpoint] = []
    for idx, (target, (lat, lon), seg_miles) in enumerate(
        zip(target_distances, sampled_coords, segment_miles_list)
    ):
        progress = target / total_distance_miles
        eta = utc_departure + timedelta(seconds=total_duration_seconds * progress)
        checkpoints.append(
            {
                "index": idx,
                "lat": lat,
                "lon": lon,
                "distance_from_start_miles": target,
                "segment_miles": seg_miles,
                "eta": eta,
            }
        )

    return checkpoints
