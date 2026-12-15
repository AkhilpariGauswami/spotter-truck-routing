"""Komoot Photon geocoding service with LocMemCache caching."""

import hashlib
from typing import TypedDict

import httpx
from django.core.cache import cache

PHOTON_API_URL = "https://photon.komoot.io/api/"
USER_AGENT = "WeatherAwareTruckRouting/1.0 (https://localhost)"
TIMEOUT_SECONDS = 10.0
CACHE_TTL_SECONDS = 3600  # 1 hour


class GeocodingError(Exception):
    """Raised when the upstream geocoding service fails or returns invalid data."""


class GeocodeResult(TypedDict):
    """Normalized geocoding match."""

    label: str
    lat: float
    lon: float


def _format_label(properties: dict, lat: float, lon: float) -> str:
    """Build a clean, deduplicated human-readable address/place label."""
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
    state = str(properties.get("state") or "").strip()
    country = str(properties.get("country") or "").strip()

    parts: list[str] = []
    seen_lower: set[str] = set()
    for candidate in (primary, street_line if primary != street_line else "", locality, state, country):
        if candidate and candidate.lower() not in seen_lower:
            parts.append(candidate)
            seen_lower.add(candidate.lower())

    return ", ".join(parts) if parts else f"{lat:.4f}, {lon:.4f}"


def geocode(query: str, limit: int = 5) -> list[GeocodeResult]:
    """Search Komoot Photon for normalized location candidates, cached for 1 hour."""
    cleaned = " ".join(query.strip().split())
    if not cleaned:
        return []

    digest = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()
    cache_key = f"geocode:v1:{limit}:{digest}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        response = httpx.get(
            PHOTON_API_URL,
            params={"q": cleaned, "limit": limit},
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise GeocodingError(f"Failed to query Komoot Photon geocoder: {exc}") from exc

    features = payload.get("features")
    if not isinstance(features, list):
        raise GeocodingError("Unexpected response schema from Komoot Photon.")

    results: list[GeocodeResult] = []
    for feature in features[:limit]:
        geometry = feature.get("geometry") or {}
        coords = geometry.get("coordinates") or []
        if len(coords) < 2:
            continue
        lon = float(coords[0])
        lat = float(coords[1])
        properties = feature.get("properties") or {}
        results.append(
            {
                "label": _format_label(properties, lat=lat, lon=lon),
                "lat": lat,
                "lon": lon,
            }
        )

    cache.set(cache_key, results, timeout=CACHE_TTL_SECONDS)
    return results
