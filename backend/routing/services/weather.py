"""Batched Open-Meteo weather client with LocMemCache caching and ETA alignment."""

from datetime import date, datetime, timedelta, timezone
from typing import Any, Sequence, TypedDict

import httpx
from django.core.cache import cache

from . import sampler

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
USER_AGENT = "WeatherAwareTruckRouting/1.0 (https://localhost)"
TIMEOUT_SECONDS = 15.0
CACHE_TTL_SECONDS = 1800  # 30 minutes
MAX_BATCH_COORDS = 50
MAX_FORECAST_DAYS = 15


class WeatherError(Exception):
    """Raised when Open-Meteo fails, times out, or returns invalid forecast data."""


class WeatherSample(TypedDict):
    """Weather observation/forecast at a single checkpoint ETA."""

    wind_mph: float
    rain_in_hr: float
    snow_in_hr: float
    source: str


class HourlyForecast(TypedDict):
    """Normalized UTC hourly weather series for a single rounded coordinate."""

    times: list[datetime]
    wind_mph: list[float]
    rain_in_hr: list[float]
    snow_in_hr: list[float]


def round_coord(lat: float, lon: float) -> tuple[float, float]:
    """Round (lat, lon) to 2 decimal places and avoid negative-zero float keys."""
    r_lat = round(float(lat), 2)
    r_lon = round(float(lon), 2)
    return (0.0 if r_lat == 0.0 else r_lat, 0.0 if r_lon == 0.0 else r_lon)


def _ensure_utc(dt: datetime) -> datetime:
    """Validate that a datetime is timezone-aware and convert it to UTC."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware.")
    return dt.astimezone(timezone.utc)


def clamp_forecast_dates(
    start_time: datetime,
    end_time: datetime,
    today_utc: date | None = None,
) -> tuple[date, date]:
    """Compute UTC start/end dates clamped to Open-Meteo's valid [today, +15d] range."""
    utc_start = _ensure_utc(start_time)
    utc_end = _ensure_utc(end_time)
    if utc_end < utc_start:
        utc_end = utc_start

    earliest_hour = utc_start.replace(minute=0, second=0, microsecond=0)
    latest_hour = (utc_end + timedelta(minutes=30)).replace(
        minute=0, second=0, microsecond=0
    )

    min_valid_date = today_utc or datetime.now(timezone.utc).date()
    max_valid_date = min_valid_date + timedelta(days=MAX_FORECAST_DAYS)

    req_start = earliest_hour.date()
    req_end = latest_hour.date()

    clamped_start = max(min_valid_date, min(req_start, max_valid_date))
    clamped_end = max(clamped_start, min(req_end, max_valid_date))
    return clamped_start, clamped_end


def parse_open_meteo_time(ts: str) -> datetime:
    """Parse an Open-Meteo ISO timestamp string into a UTC-aware datetime."""
    cleaned = str(ts).strip()
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def align_eta_to_hour_index(
    eta: datetime,
    hourly_times: Sequence[datetime | str],
) -> int:
    """Map a UTC-aware ETA to the nearest hourly timestamp index in hourly_times."""
    if not hourly_times:
        raise WeatherError("Open-Meteo hourly.time array is empty.")

    utc_eta = _ensure_utc(eta)
    rounded_eta = (utc_eta + timedelta(minutes=30)).replace(
        minute=0, second=0, microsecond=0
    )

    parsed_times: list[datetime] = [
        t if isinstance(t, datetime) else parse_open_meteo_time(t)
        for t in hourly_times
    ]

    for idx, ts in enumerate(parsed_times):
        if ts == rounded_eta:
            return idx

    # Fallback cleanly to closest available timestamp if ETA is outside or misaligned.
    return min(
        range(len(parsed_times)),
        key=lambda idx: abs((parsed_times[idx] - rounded_eta).total_seconds()),
    )


def _extract_hourly_forecast(item: dict[str, Any]) -> HourlyForecast:
    """Validate and normalize a single Open-Meteo location payload."""
    if not isinstance(item, dict):
        raise WeatherError("Unexpected location item schema from Open-Meteo.")
    if item.get("error"):
        reason = item.get("reason") or "Unknown Open-Meteo location error"
        raise WeatherError(f"Open-Meteo API error: {reason}")

    hourly = item.get("hourly")
    if not isinstance(hourly, dict):
        raise WeatherError("Open-Meteo response missing 'hourly' object.")

    raw_times = hourly.get("time")
    if not isinstance(raw_times, list) or not raw_times:
        raise WeatherError("Open-Meteo response missing 'hourly.time' timestamps.")

    hourly_units = item.get("hourly_units") or {}
    snow_unit = str(hourly_units.get("snowfall") or "").strip().lower()
    # Open-Meteo occasionally emits snowfall in cm even when precipitation_unit=inch.
    snow_divisor = 2.54 if snow_unit.startswith("cm") else 1.0

    raw_wind = hourly.get("wind_speed_10m") or []
    raw_rain = hourly.get("rain") or []
    raw_showers = hourly.get("showers") or []
    raw_snow = hourly.get("snowfall") or []

    times: list[datetime] = []
    wind_mph: list[float] = []
    rain_in_hr: list[float] = []
    snow_in_hr: list[float] = []

    for idx, raw_ts in enumerate(raw_times):
        try:
            times.append(parse_open_meteo_time(raw_ts))
        except ValueError as exc:
            raise WeatherError(f"Invalid timestamp in Open-Meteo response: {raw_ts}") from exc

        w_val = raw_wind[idx] if idx < len(raw_wind) and raw_wind[idx] is not None else 0.0
        r_val = raw_rain[idx] if idx < len(raw_rain) and raw_rain[idx] is not None else 0.0
        sh_val = (
            raw_showers[idx]
            if idx < len(raw_showers) and raw_showers[idx] is not None
            else 0.0
        )
        sn_val = raw_snow[idx] if idx < len(raw_snow) and raw_snow[idx] is not None else 0.0

        wind_mph.append(max(0.0, round(float(w_val), 4)))
        rain_in_hr.append(max(0.0, round(float(r_val) + float(sh_val), 4)))
        snow_in_hr.append(max(0.0, round(float(sn_val) / snow_divisor, 4)))

    return {
        "times": times,
        "wind_mph": wind_mph,
        "rain_in_hr": rain_in_hr,
        "snow_in_hr": snow_in_hr,
    }


def _cache_key(coord: tuple[float, float], start_str: str, end_str: str) -> str:
    return f"openmeteo:v1:{coord[0]:.2f},{coord[1]:.2f}:{start_str}:{end_str}"


def _query_open_meteo_batch(
    batch: Sequence[tuple[float, float]],
    start_str: str,
    end_str: str,
) -> list[dict[str, Any]]:
    """Query Open-Meteo for up to 50 coordinates and normalize response to a list."""
    params = {
        "latitude": ",".join(f"{lat:.2f}" for lat, _ in batch),
        "longitude": ",".join(f"{lon:.2f}" for _, lon in batch),
        "hourly": "wind_speed_10m,rain,showers,snowfall",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
        "timezone": "UTC",
        "start_date": start_str,
        "end_date": end_str,
    }
    try:
        response = httpx.get(
            OPEN_METEO_URL,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise WeatherError(f"Failed to fetch weather forecast from Open-Meteo: {exc}") from exc

    # Single coordinate returns a JSON object; 2+ coordinates return a JSON list.
    if isinstance(payload, dict):
        if payload.get("error"):
            reason = payload.get("reason") or "Unknown Open-Meteo API error"
            raise WeatherError(f"Open-Meteo API error: {reason}")
        items = [payload]
    elif isinstance(payload, list):
        items = payload
    else:
        raise WeatherError("Unexpected JSON root type from Open-Meteo.")

    if len(items) != len(batch):
        raise WeatherError(
            f"Open-Meteo returned {len(items)} locations for {len(batch)} requested coordinates."
        )
    return items


def fetch_hourly_forecasts(
    coordinates: Sequence[tuple[float, float]],
    start_time: datetime,
    end_time: datetime,
    today_utc: date | None = None,
) -> dict[tuple[float, float], HourlyForecast]:
    """Fetch and cache hourly Open-Meteo forecasts for unique rounded coordinates."""
    if not coordinates:
        return {}

    unique_coords = list(dict.fromkeys(round_coord(lat, lon) for lat, lon in coordinates))
    start_date, end_date = clamp_forecast_dates(start_time, end_time, today_utc=today_utc)
    start_str = start_date.isoformat()
    end_str = end_date.isoformat()

    forecasts: dict[tuple[float, float], HourlyForecast] = {}
    missed_coords: list[tuple[float, float]] = []

    for coord in unique_coords:
        cached = cache.get(_cache_key(coord, start_str, end_str))
        if cached is not None:
            forecasts[coord] = cached
        else:
            missed_coords.append(coord)

    for offset in range(0, len(missed_coords), MAX_BATCH_COORDS):
        batch = missed_coords[offset : offset + MAX_BATCH_COORDS]
        items = _query_open_meteo_batch(batch, start_str=start_str, end_str=end_str)
        for coord, item in zip(batch, items):
            forecast = _extract_hourly_forecast(item)
            cache.set(_cache_key(coord, start_str, end_str), forecast, timeout=CACHE_TTL_SECONDS)
            forecasts[coord] = forecast

    return forecasts


def fetch_weather_for_checkpoints(
    checkpoints: Sequence[sampler.RouteCheckpoint],
) -> list[WeatherSample]:
    """Fetch batched Open-Meteo weather aligned to each checkpoint's UTC ETA."""
    if not checkpoints:
        return []

    etas = [_ensure_utc(cp["eta"]) for cp in checkpoints]
    coords = [(float(cp["lat"]), float(cp["lon"])) for cp in checkpoints]

    forecasts = fetch_hourly_forecasts(
        coordinates=coords,
        start_time=min(etas),
        end_time=max(etas),
    )

    samples: list[WeatherSample] = []
    for cp, eta in zip(checkpoints, etas):
        r_coord = round_coord(float(cp["lat"]), float(cp["lon"]))
        forecast = forecasts[r_coord]
        idx = align_eta_to_hour_index(eta, forecast["times"])
        samples.append(
            {
                "wind_mph": forecast["wind_mph"][idx],
                "rain_in_hr": forecast["rain_in_hr"][idx],
                "snow_in_hr": forecast["snow_in_hr"][idx],
                "source": "open-meteo",
            }
        )
    return samples
