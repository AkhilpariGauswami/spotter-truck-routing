"""Batched Open-Meteo weather client with api.met.no fallback, caching, and ETA alignment."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Sequence, TypedDict

import httpx
from django.core.cache import cache

from . import sampler
from .http_utils import UpstreamRequestError, fetch_json_with_retry

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
MET_NO_URL = "https://api.met.no/weatherapi/locationforecast/2.0/compact"
USER_AGENT = "SpotterTruckRouting/1.0 github.com/spotter-truck-routing"
TIMEOUT_SECONDS = 15.0
CACHE_TTL_SECONDS = 7200  # 2 hours
MAX_BATCH_COORDS = 100
MAX_FORECAST_DAYS = 15
MAX_ATTEMPTS = 3
MET_NO_MAX_ATTEMPTS = 2
MET_NO_MAX_WORKERS = 8
RETRY_BACKOFF_BASE_SECONDS = 0.5
INTER_BATCH_DELAY_SECONDS = 0.1
MET_NO_WIND_MS_TO_MPH = 2.23694
MM_PER_INCH = 25.4
DAILY_LIMIT_MARKER = "daily api request limit exceeded"

logger = logging.getLogger(__name__)


class WeatherError(Exception):
    """Raised when both Open-Meteo and fallback weather providers fail."""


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
    """Round (lat, lon) to 1 decimal place and avoid negative-zero float keys."""
    r_lat = round(float(lat), 1)
    r_lon = round(float(lon), 1)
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
    return f"weather:v2:{coord[0]:.1f},{coord[1]:.1f}:{start_str}:{end_str}"


def _should_retry_open_meteo(
    status_code: int | None,
    detail: str,
    response: Any,
) -> bool:
    """Fail over immediately when Open-Meteo returns a daily quota 429 error."""
    if status_code != 429:
        return True
    if DAILY_LIMIT_MARKER in detail.lower():
        return False
    raw_text = getattr(response, "text", None)
    return not (isinstance(raw_text, str) and DAILY_LIMIT_MARKER in raw_text.lower())


def _query_open_meteo_batch(
    batch: Sequence[tuple[float, float]],
    start_str: str,
    end_str: str,
    *,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Query Open-Meteo for up to 100 coordinates with retry and exponential backoff."""
    if client is None:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
        ) as own_client:
            return _query_open_meteo_batch(
                batch,
                start_str=start_str,
                end_str=end_str,
                client=own_client,
            )

    params = {
        "latitude": ",".join(f"{lat:.1f}" for lat, _ in batch),
        "longitude": ",".join(f"{lon:.1f}" for _, lon in batch),
        "hourly": "wind_speed_10m,rain,showers,snowfall",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
        "timezone": "UTC",
        "start_date": start_str,
        "end_date": end_str,
    }
    try:
        payload = fetch_json_with_retry(
            lambda: client.get(
                OPEN_METEO_URL,
                params=params,
                headers={"User-Agent": USER_AGENT},
                timeout=TIMEOUT_SECONDS,
            ),
            service_label="Open-Meteo weather API",
            url=OPEN_METEO_URL,
            timeout_seconds=TIMEOUT_SECONDS,
            max_attempts=MAX_ATTEMPTS,
            backoff_base_seconds=RETRY_BACKOFF_BASE_SECONDS,
            sleep_fn=time.sleep,
            logger=logger,
            message_keys=("reason", "message", "error", "detail"),
            should_retry_http_error=_should_retry_open_meteo,
        )
    except UpstreamRequestError as exc:
        raise WeatherError(str(exc)) from exc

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


def _extract_met_no_forecast(payload: Any) -> HourlyForecast:
    """Parse and convert an api.met.no locationforecast/2.0/compact JSON payload."""
    if not isinstance(payload, dict):
        raise WeatherError("Unexpected JSON root type from api.met.no.")
    properties = payload.get("properties")
    if not isinstance(properties, dict):
        raise WeatherError("api.met.no response missing 'properties' object.")
    timeseries = properties.get("timeseries")
    if not isinstance(timeseries, list) or not timeseries:
        raise WeatherError("api.met.no response missing 'properties.timeseries' entries.")

    times: list[datetime] = []
    wind_mph: list[float] = []
    rain_in_hr: list[float] = []
    snow_in_hr: list[float] = []

    for entry in timeseries:
        if not isinstance(entry, dict) or not entry.get("time"):
            continue
        try:
            ts = parse_open_meteo_time(entry["time"])
        except ValueError as exc:
            raise WeatherError(
                f"Invalid timestamp in api.met.no response: {entry.get('time')}"
            ) from exc

        data = entry.get("data") or {}
        instant_details = (data.get("instant") or {}).get("details") or {}
        raw_wind_ms = instant_details.get("wind_speed")
        wind_ms = float(raw_wind_ms) if raw_wind_ms is not None else 0.0

        next_1h_details = (data.get("next_1_hours") or {}).get("details") or {}
        raw_precip_1h = next_1h_details.get("precipitation_amount")
        if raw_precip_1h is not None:
            precip_mm_hr = float(raw_precip_1h)
        else:
            next_6h_details = (data.get("next_6_hours") or {}).get("details") or {}
            raw_precip_6h = next_6h_details.get("precipitation_amount")
            precip_mm_hr = float(raw_precip_6h) / 6.0 if raw_precip_6h is not None else 0.0

        precip_in_hr = max(0.0, round(precip_mm_hr / MM_PER_INCH, 4))
        air_temp = instant_details.get("air_temperature")
        is_freezing = air_temp is not None and float(air_temp) <= 0.0

        times.append(ts)
        wind_mph.append(max(0.0, round(wind_ms * MET_NO_WIND_MS_TO_MPH, 4)))
        if is_freezing:
            rain_in_hr.append(0.0)
            snow_in_hr.append(precip_in_hr)
        else:
            rain_in_hr.append(precip_in_hr)
            snow_in_hr.append(0.0)

    if not times:
        raise WeatherError("api.met.no timeseries contained no valid forecast points.")

    return {
        "times": times,
        "wind_mph": wind_mph,
        "rain_in_hr": rain_in_hr,
        "snow_in_hr": snow_in_hr,
    }


def _query_met_no_coord(
    coord: tuple[float, float],
    *,
    client: httpx.Client,
) -> HourlyForecast:
    """Fetch and normalize hourly forecast for one rounded coordinate from api.met.no."""
    params = {"lat": f"{coord[0]:.1f}", "lon": f"{coord[1]:.1f}"}
    try:
        payload = fetch_json_with_retry(
            lambda: client.get(
                MET_NO_URL,
                params=params,
                headers={"User-Agent": USER_AGENT},
                timeout=TIMEOUT_SECONDS,
            ),
            service_label="api.met.no weather API",
            url=MET_NO_URL,
            timeout_seconds=TIMEOUT_SECONDS,
            max_attempts=MET_NO_MAX_ATTEMPTS,
            backoff_base_seconds=RETRY_BACKOFF_BASE_SECONDS,
            sleep_fn=time.sleep,
            logger=logger,
            message_keys=("message", "reason", "error", "detail"),
        )
    except UpstreamRequestError as exc:
        raise WeatherError(str(exc)) from exc

    return _extract_met_no_forecast(payload)


def _fetch_met_no_forecasts(
    coords: Sequence[tuple[float, float]],
    *,
    client: httpx.Client,
) -> dict[tuple[float, float], HourlyForecast]:
    """Fetch hourly forecasts concurrently from api.met.no using up to 8 worker threads."""
    if not coords:
        return {}

    results: dict[tuple[float, float], HourlyForecast] = {}
    worker_count = min(MET_NO_MAX_WORKERS, len(coords))
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        future_to_coord = {
            executor.submit(_query_met_no_coord, coord, client=client): coord
            for coord in coords
        }
        for future in as_completed(future_to_coord):
            coord = future_to_coord[future]
            results[coord] = future.result()
    return results


def _cache_forecast(
    coord: tuple[float, float],
    start_str: str,
    end_str: str,
    forecast: HourlyForecast,
    source: str,
) -> None:
    """Store a normalized forecast and its provider source in LocMemCache for 2 hours."""
    cache.set(
        _cache_key(coord, start_str, end_str),
        {"forecast": forecast, "source": source},
        timeout=CACHE_TTL_SECONDS,
    )


def _fetch_forecasts_with_sources(
    coordinates: Sequence[tuple[float, float]],
    start_time: datetime,
    end_time: datetime,
    today_utc: date | None = None,
) -> tuple[dict[tuple[float, float], HourlyForecast], dict[tuple[float, float], str]]:
    """Fetch and cache hourly forecasts via Open-Meteo with api.met.no failover."""
    if not coordinates:
        return {}, {}

    unique_coords = list(dict.fromkeys(round_coord(lat, lon) for lat, lon in coordinates))
    start_date, end_date = clamp_forecast_dates(start_time, end_time, today_utc=today_utc)
    start_str = start_date.isoformat()
    end_str = end_date.isoformat()

    forecasts: dict[tuple[float, float], HourlyForecast] = {}
    sources: dict[tuple[float, float], str] = {}
    missed_coords: list[tuple[float, float]] = []

    for coord in unique_coords:
        cached = cache.get(_cache_key(coord, start_str, end_str))
        if isinstance(cached, dict) and "forecast" in cached:
            forecasts[coord] = cached["forecast"]
            sources[coord] = cached.get("source") or "open-meteo"
        elif isinstance(cached, dict) and "times" in cached:
            forecasts[coord] = cached
            sources[coord] = "open-meteo"
        else:
            missed_coords.append(coord)

    if missed_coords:
        batches = [
            missed_coords[offset : offset + MAX_BATCH_COORDS]
            for offset in range(0, len(missed_coords), MAX_BATCH_COORDS)
        ]
        with httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
        ) as client:
            open_meteo_error: WeatherError | None = None
            for batch_idx, batch in enumerate(batches):
                if batch_idx > 0:
                    time.sleep(INTER_BATCH_DELAY_SECONDS)
                try:
                    items = _query_open_meteo_batch(
                        batch,
                        start_str=start_str,
                        end_str=end_str,
                        client=client,
                    )
                except WeatherError as exc:
                    open_meteo_error = exc
                    break

                for coord, item in zip(batch, items):
                    forecast = _extract_hourly_forecast(item)
                    _cache_forecast(coord, start_str, end_str, forecast, "open-meteo")
                    forecasts[coord] = forecast
                    sources[coord] = "open-meteo"

            if open_meteo_error is not None:
                remaining_coords = [c for c in missed_coords if c not in forecasts]
                logger.warning(
                    "Open-Meteo unavailable (%s); falling back to api.met.no for %d coordinate(s).",
                    open_meteo_error,
                    len(remaining_coords),
                )
                try:
                    met_no_forecasts = _fetch_met_no_forecasts(
                        remaining_coords,
                        client=client,
                    )
                except WeatherError as met_no_error:
                    raise WeatherError(
                        f"{open_meteo_error}; fallback api.met.no failed: {met_no_error}"
                    ) from met_no_error

                for coord, forecast in met_no_forecasts.items():
                    _cache_forecast(coord, start_str, end_str, forecast, "met.no")
                    forecasts[coord] = forecast
                    sources[coord] = "met.no"

    return forecasts, sources


def fetch_hourly_forecasts(
    coordinates: Sequence[tuple[float, float]],
    start_time: datetime,
    end_time: datetime,
    today_utc: date | None = None,
) -> dict[tuple[float, float], HourlyForecast]:
    """Fetch and cache hourly weather forecasts for unique rounded coordinates."""
    forecasts, _ = _fetch_forecasts_with_sources(
        coordinates=coordinates,
        start_time=start_time,
        end_time=end_time,
        today_utc=today_utc,
    )
    return forecasts


def fetch_weather_for_checkpoints(
    checkpoints: Sequence[sampler.RouteCheckpoint],
) -> list[WeatherSample]:
    """Fetch batched weather aligned to each checkpoint's UTC ETA with met.no fallback."""
    if not checkpoints:
        return []

    etas = [_ensure_utc(cp["eta"]) for cp in checkpoints]
    coords = [(float(cp["lat"]), float(cp["lon"])) for cp in checkpoints]

    forecasts, sources = _fetch_forecasts_with_sources(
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
                "source": sources.get(r_coord, "open-meteo"),
            }
        )
    return samples
