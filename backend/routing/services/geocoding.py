"""Multi-provider geocoding service (Open-Meteo primary, Photon/Nominatim fallback)."""

import hashlib
import logging
import math
import re
from collections.abc import Callable, Sequence
from typing import Any, TypedDict

import httpx
from django.core.cache import cache

OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
PHOTON_API_URL = "https://photon.komoot.io/api/"
NOMINATIM_API_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = (
    "WeatherAwareTruckRouting/1.0 (https://github.com/weather-aware-truck-routing)"
)
TIMEOUT_SECONDS = 10.0
CACHE_TTL_SECONDS = 3600  # 1 hour

STREET_FULL_KEYWORDS = frozenset(
    {
        "street",
        "avenue",
        "ave",
        "boulevard",
        "blvd",
        "road",
        "drive",
        "lane",
        "parkway",
        "pkwy",
        "highway",
        "hwy",
        "interstate",
        "expressway",
        "expy",
        "freeway",
        "fwy",
        "turnpike",
        "tpke",
        "terrace",
        "trail",
        "trl",
        "industrial",
        "warehouse",
        "distribution",
        "terminal",
        "depot",
        "intermodal",
        "logistics",
        "airport",
    }
)

# Abbreviations like "st" (Saint vs Street) or "dr" only indicate streets after token 0.
STREET_SUFFIX_KEYWORDS = frozenset(
    {
        "st",
        "rd",
        "dr",
        "ln",
        "ct",
        "sq",
        "cir",
        "way",
        "pl",
        "rte",
        "plaza",
        "court",
        "route",
    }
)

logger = logging.getLogger(__name__)


class GeocodingError(Exception):
    """Raised when all upstream geocoding providers fail with network/HTTP errors."""


class _ProviderError(Exception):
    """Internal error indicating a single geocoding provider failed."""


class GeocodeResult(TypedDict):
    """Normalized geocoding match."""

    label: str
    lat: float
    lon: float


def _parse_lat_lon(raw_lat: Any, raw_lon: Any) -> tuple[float, float] | None:
    """Convert raw coordinate values into finite (lat, lon) floats."""
    if (
        raw_lat is None
        or raw_lon is None
        or isinstance(raw_lat, bool)
        or isinstance(raw_lon, bool)
    ):
        return None
    try:
        lat = float(raw_lat)
        lon = float(raw_lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    return lat, lon


def _join_unique_parts(candidates: Sequence[str], lat: float, lon: float) -> str:
    """Join non-empty label fragments, deduplicated case-insensitively."""
    parts: list[str] = []
    seen_lower: set[str] = set()
    for raw in candidates:
        cleaned = str(raw or "").strip()
        if cleaned and cleaned.lower() not in seen_lower:
            parts.append(cleaned)
            seen_lower.add(cleaned.lower())
    return ", ".join(parts) if parts else f"{lat:.4f}, {lon:.4f}"


def _format_open_meteo_label(item: dict[str, Any], lat: float, lon: float) -> str:
    """Format Open-Meteo match label from name, admin1, and country."""
    return _join_unique_parts(
        (
            str(item.get("name") or ""),
            str(item.get("admin1") or ""),
            str(item.get("country") or ""),
        ),
        lat=lat,
        lon=lon,
    )


def _format_photon_label(properties: dict[str, Any], lat: float, lon: float) -> str:
    """Build a clean, deduplicated human-readable address/place label from Photon."""
    street = str(properties.get("street") or "").strip()
    housenumber = str(properties.get("housenumber") or "").strip()
    name = str(properties.get("name") or "").strip()

    street_line = f"{housenumber} {street}".strip() if housenumber and street else street
    primary = name or street_line

    locality = (
        str(properties.get("city") or "").strip()
        or str(properties.get("town") or "").strip()
        or str(properties.get("village") or "").strip()
        or str(properties.get("municipality") or "").strip()
        or str(properties.get("county") or "").strip()
    )

    return _join_unique_parts(
        (
            primary,
            street_line if primary != street_line else "",
            locality,
            str(properties.get("state") or ""),
            str(properties.get("country") or ""),
        ),
        lat=lat,
        lon=lon,
    )


def _format_nominatim_label(item: dict[str, Any], lat: float, lon: float) -> str:
    """Extract a readable label from a Nominatim search item."""
    display_name = str(item.get("display_name") or "").strip()
    if display_name:
        return display_name

    address = item.get("address")
    if isinstance(address, dict):
        locality = (
            str(address.get("city") or "").strip()
            or str(address.get("town") or "").strip()
            or str(address.get("village") or "").strip()
            or str(address.get("county") or "").strip()
        )
        return _join_unique_parts(
            (
                str(item.get("name") or ""),
                locality,
                str(address.get("state") or ""),
                str(address.get("country") or ""),
            ),
            lat=lat,
            lon=lon,
        )

    return _join_unique_parts((str(item.get("name") or ""),), lat=lat, lon=lon)


def _is_street_style_query(query: str) -> bool:
    """Return True when a query resembles a street address or longer facility query."""
    tokens = re.findall(r"[a-z0-9]+", query.lower())
    if not tokens:
        return False
    if any(ch.isdigit() for ch in query) and len(tokens) >= 2:
        return True
    if any(tok in STREET_FULL_KEYWORDS for tok in tokens):
        return True
    if any(tok in STREET_SUFFIX_KEYWORDS for tok in tokens[1:]):
        return True
    return len(tokens) >= 4 or (len(tokens) >= 3 and len(query) >= 24)


def _open_meteo_comma_candidates(cleaned: str) -> list[str]:
    """Build stripped fallback queries for comma-containing non-street inputs."""
    if "," not in cleaned:
        return []
    parts = [part.strip() for part in cleaned.split(",") if part.strip()]
    if not parts or parts[0].isdigit() or _is_street_style_query(parts[0]):
        return []

    candidates: list[str] = []
    if len(parts) >= 3:
        city_state = f"{parts[0]}, {parts[1]}"
        if city_state != cleaned:
            candidates.append(city_state)
    if parts[0] != cleaned and parts[0] not in candidates:
        candidates.append(parts[0])
    return candidates


def _fetch_json(url: str, params: dict[str, Any], provider_name: str) -> Any:
    """Perform an HTTP GET and return parsed JSON, wrapping network/HTTP errors."""
    try:
        response = httpx.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        status_code = getattr(response, "status_code", None)
        if type(status_code) is int and status_code >= 400:
            raise _ProviderError(f"{provider_name} returned HTTP {status_code}")
        return response.json()
    except _ProviderError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("%s geocoding request failed: %s", provider_name, exc)
        raise _ProviderError(f"{provider_name} request failed: {exc}") from exc


def _query_open_meteo(query: str, limit: int) -> list[GeocodeResult]:
    """Query Open-Meteo Geocoding API and normalize results."""
    payload = _fetch_json(
        OPEN_METEO_GEOCODING_URL,
        params={
            "name": query,
            "count": min(limit, 100),
            "language": "en",
            "format": "json",
        },
        provider_name="Open-Meteo",
    )
    if not isinstance(payload, dict):
        raise _ProviderError("Unexpected response schema from Open-Meteo.")
    if payload.get("error"):
        reason = payload.get("reason") or "Unknown Open-Meteo geocoding error"
        raise _ProviderError(f"Open-Meteo API error: {reason}")

    raw_results = payload.get("results")
    if raw_results is None:
        return []
    if not isinstance(raw_results, list):
        raise _ProviderError("Unexpected 'results' field type from Open-Meteo.")

    results: list[GeocodeResult] = []
    for item in raw_results[:limit]:
        if not isinstance(item, dict):
            continue
        coords = _parse_lat_lon(item.get("latitude"), item.get("longitude"))
        if coords is None:
            continue
        lat, lon = coords
        results.append(
            {
                "label": _format_open_meteo_label(item, lat=lat, lon=lon),
                "lat": lat,
                "lon": lon,
            }
        )
    return results


def _query_photon(query: str, limit: int) -> list[GeocodeResult]:
    """Query Komoot Photon geocoder and normalize results."""
    payload = _fetch_json(
        PHOTON_API_URL,
        params={"q": query, "limit": limit},
        provider_name="Komoot Photon",
    )
    if not isinstance(payload, dict):
        raise _ProviderError("Unexpected response schema from Komoot Photon.")

    features = payload.get("features")
    if not isinstance(features, list):
        raise _ProviderError("Unexpected response schema from Komoot Photon.")

    results: list[GeocodeResult] = []
    for feature in features[:limit]:
        if not isinstance(feature, dict):
            continue
        geometry = feature.get("geometry") or {}
        raw_coords = geometry.get("coordinates") or []
        if not isinstance(raw_coords, (list, tuple)) or len(raw_coords) < 2:
            continue
        coords = _parse_lat_lon(raw_coords[1], raw_coords[0])
        if coords is None:
            continue
        lat, lon = coords
        properties = feature.get("properties") or {}
        results.append(
            {
                "label": _format_photon_label(properties, lat=lat, lon=lon),
                "lat": lat,
                "lon": lon,
            }
        )
    return results


def _query_nominatim(query: str, limit: int) -> list[GeocodeResult]:
    """Query OpenStreetMap Nominatim geocoder and normalize results."""
    payload = _fetch_json(
        NOMINATIM_API_URL,
        params={"format": "json", "limit": limit, "q": query},
        provider_name="Nominatim",
    )
    if isinstance(payload, dict) and payload.get("error"):
        raise _ProviderError(f"Nominatim API error: {payload.get('error')}")
    if not isinstance(payload, list):
        raise _ProviderError("Unexpected response schema from Nominatim.")

    results: list[GeocodeResult] = []
    for item in payload[:limit]:
        if not isinstance(item, dict):
            continue
        coords = _parse_lat_lon(item.get("lat"), item.get("lon"))
        if coords is None:
            continue
        lat, lon = coords
        results.append(
            {
                "label": _format_nominatim_label(item, lat=lat, lon=lon),
                "lat": lat,
                "lon": lon,
            }
        )
    return results


def geocode(query: str, limit: int = 5) -> list[GeocodeResult]:
    """Search Open-Meteo with Photon/Nominatim fallback, cached for 1 hour."""
    cleaned = " ".join(query.strip().split())
    if not cleaned or limit <= 0:
        return []

    digest = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()
    cache_key = f"geocode:v2:{limit}:{digest}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    results: list[GeocodeResult] = []
    any_provider_succeeded = False
    had_provider_error = False
    had_open_meteo_error = False
    errors: list[str] = []

    try:
        results = _query_open_meteo(cleaned, limit=limit)
        any_provider_succeeded = True
    except _ProviderError as exc:
        had_provider_error = True
        had_open_meteo_error = True
        errors.append(str(exc))

    if not results and not had_open_meteo_error:
        for candidate in _open_meteo_comma_candidates(cleaned):
            try:
                results = _query_open_meteo(candidate, limit=limit)
                any_provider_succeeded = True
                if results:
                    break
            except _ProviderError as exc:
                had_provider_error = True
                had_open_meteo_error = True
                errors.append(str(exc))
                break

    should_fallback = not results and (
        had_open_meteo_error or _is_street_style_query(cleaned)
    )
    if should_fallback:
        fallback_providers: tuple[Callable[[str, int], list[GeocodeResult]], ...] = (
            _query_photon,
            _query_nominatim,
        )
        for provider_fn in fallback_providers:
            try:
                candidate_results = provider_fn(cleaned, limit=limit)
                any_provider_succeeded = True
            except _ProviderError as exc:
                had_provider_error = True
                errors.append(str(exc))
                continue

            if candidate_results:
                results = candidate_results
                break

    if not any_provider_succeeded:
        raise GeocodingError(
            f"All geocoding providers failed: {'; '.join(errors)}"
        )

    if results or not had_provider_error:
        cache.set(cache_key, results, timeout=CACHE_TTL_SECONDS)

    return results
