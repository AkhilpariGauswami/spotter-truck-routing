"""0-48 hour corridor risk heatmap grid generator over combined route bounds."""

from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from . import risk_engine, weather

GRID_SIZE = 6
HEATMAP_HOURS = 48
MIN_PADDING_DEGREES = 0.35
PADDING_FRACTION = 0.10


def compute_padded_bounds(
    routes: Sequence[dict[str, Any]],
) -> tuple[float, float, float, float] | None:
    """Compute (min_lat, max_lat, min_lon, max_lon) padded by >=10% or >=0.35 deg."""
    lats: list[float] = []
    lons: list[float] = []

    for route in routes:
        geometry = route.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        for pt in coords:
            if len(pt) >= 2:
                lons.append(float(pt[0]))
                lats.append(float(pt[1]))

    if not lats or not lons:
        return None

    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)

    lat_pad = max(MIN_PADDING_DEGREES, PADDING_FRACTION * (max_lat - min_lat))
    lon_pad = max(MIN_PADDING_DEGREES, PADDING_FRACTION * (max_lon - min_lon))

    return (
        max(-85.0, min_lat - lat_pad),
        min(85.0, max_lat + lat_pad),
        max(-180.0, min_lon - lon_pad),
        min(180.0, max_lon + lon_pad),
    )


def generate_grid_points(
    bounds: tuple[float, float, float, float],
    grid_size: int = GRID_SIZE,
) -> list[tuple[float, float]]:
    """Generate an evenly spaced grid_size x grid_size (lat, lon) grid."""
    min_lat, max_lat, min_lon, max_lon = bounds
    if grid_size <= 1:
        return [((min_lat + max_lat) / 2.0, (min_lon + max_lon) / 2.0)]

    lat_step = (max_lat - min_lat) / (grid_size - 1)
    lon_step = (max_lon - min_lon) / (grid_size - 1)

    points: list[tuple[float, float]] = []
    for row in range(grid_size):
        lat = min_lat + row * lat_step
        for col in range(grid_size):
            lon = min_lon + col * lon_step
            points.append((lat, lon))
    return points


def build_corridor_heatmap(
    routes: Sequence[dict[str, Any]],
    departure_time: datetime,
    load_weight_lbs: float,
) -> dict[str, Any]:
    """Build a 48-hour (0-47h) 6x6 weather-risk heatmap across all candidate routes."""
    if departure_time.tzinfo is None or departure_time.utcoffset() is None:
        raise ValueError("departure_time must be timezone-aware.")

    utc_departure = departure_time.astimezone(timezone.utc)
    base_dt = utc_departure.replace(minute=0, second=0, microsecond=0)
    base_time_str = base_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    bounds = compute_padded_bounds(routes)
    if bounds is None:
        return {"base_time": base_time_str, "hours": []}

    grid_points = generate_grid_points(bounds, grid_size=GRID_SIZE)
    end_dt = base_dt + timedelta(hours=HEATMAP_HOURS - 1)

    forecasts = weather.fetch_hourly_forecasts(
        coordinates=grid_points,
        start_time=base_dt,
        end_time=end_dt,
    )

    # Pre-index each grid point's forecast timestamps for O(1) hourly lookups.
    point_lookups: list[
        tuple[float, float, weather.HourlyForecast, dict[datetime, int]]
    ] = []
    for lat, lon in grid_points:
        forecast = forecasts[weather.round_coord(lat, lon)]
        ts_map = {ts: idx for idx, ts in enumerate(forecast["times"])}
        point_lookups.append((lat, lon, forecast, ts_map))

    hours_payload: list[dict[str, Any]] = []
    for hour_offset in range(HEATMAP_HOURS):
        target_dt = base_dt + timedelta(hours=hour_offset)
        timestamp_str = target_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        hour_points: list[dict[str, Any]] = []

        for lat, lon, forecast, ts_map in point_lookups:
            idx = ts_map.get(target_dt)
            if idx is None:
                idx = weather.align_eta_to_hour_index(target_dt, forecast["times"])

            wind_mph = forecast["wind_mph"][idx]
            rain_in_hr = forecast["rain_in_hr"][idx]
            snow_in_hr = forecast["snow_in_hr"][idx]

            risk = risk_engine.assess_checkpoint_risk(
                wind_mph=wind_mph,
                rain_in_hr=rain_in_hr,
                snow_in_hr=snow_in_hr,
                load_weight_lbs=load_weight_lbs,
            )

            hour_points.append(
                {
                    "lat": round(lat, 4),
                    "lon": round(lon, 4),
                    "risk_score": risk["score"],
                    "risk_level": risk["level"],
                    "wind_mph": round(wind_mph, 2),
                    "rain_in_hr": round(rain_in_hr, 3),
                    "snow_in_hr": round(snow_in_hr, 3),
                }
            )

        hours_payload.append(
            {
                "hour_offset": hour_offset,
                "timestamp": timestamp_str,
                "points": hour_points,
            }
        )

    return {
        "base_time": base_time_str,
        "hours": hours_payload,
    }
