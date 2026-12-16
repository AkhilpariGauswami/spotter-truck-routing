"""Unit tests for multi-provider geocoding, fallbacks, typo handling, and caching."""

from unittest.mock import MagicMock, patch

import httpx
from django.core.cache import cache
from django.test import SimpleTestCase

from routing.services.geocoding import (
    NOMINATIM_API_URL,
    OPEN_METEO_GEOCODING_URL,
    PHOTON_API_URL,
    GeocodingError,
    geocode,
)


def _mock_json_response(payload: dict | list, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.raise_for_status.return_value = None
    resp.json.return_value = payload
    return resp


def _http_status_error(url: str, status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", url)
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError(
        f"HTTP {status_code} for {url}",
        request=request,
        response=response,
    )


class GeocodingServiceTests(SimpleTestCase):
    """Verify Open-Meteo primary geocoding, fallback providers, and LocMemCache."""

    def setUp(self) -> None:
        cache.clear()

    @patch("routing.services.geocoding.httpx.get")
    def test_empty_or_whitespace_query_returns_empty_without_http(
        self, mock_get: MagicMock
    ) -> None:
        self.assertEqual(geocode("   "), [])
        self.assertEqual(geocode(""), [])
        mock_get.assert_not_called()

    @patch("routing.services.geocoding.httpx.get")
    def test_open_meteo_success_formats_labels_and_caches(
        self, mock_get: MagicMock
    ) -> None:
        mock_get.return_value = _mock_json_response(
            {
                "results": [
                    {
                        "name": "Denver",
                        "latitude": 39.73915,
                        "longitude": -104.9847,
                        "admin1": "Colorado",
                        "country": "United States",
                    },
                    {
                        "name": "Denver",
                        "latitude": 42.67137,
                        "longitude": -92.3374,
                        "admin1": "Iowa",
                        "country": "",
                    },
                    {
                        "name": "Berlin",
                        "latitude": 52.52437,
                        "longitude": 13.41053,
                        "admin1": "Berlin",
                        "country": "Germany",
                    },
                ],
                "generationtime_ms": 0.42,
            }
        )

        results = geocode("  Denver,  CO  ")

        self.assertEqual(mock_get.call_count, 1)
        call_url = mock_get.call_args.args[0]
        call_kwargs = mock_get.call_args.kwargs
        self.assertEqual(call_url, OPEN_METEO_GEOCODING_URL)
        self.assertEqual(
            call_kwargs["params"],
            {
                "name": "Denver, CO",
                "count": 5,
                "language": "en",
                "format": "json",
            },
        )
        self.assertEqual(
            results,
            [
                {
                    "label": "Denver, Colorado, United States",
                    "lat": 39.73915,
                    "lon": -104.9847,
                },
                {
                    "label": "Denver, Iowa",
                    "lat": 42.67137,
                    "lon": -92.3374,
                },
                {
                    "label": "Berlin, Germany",
                    "lat": 52.52437,
                    "lon": 13.41053,
                },
            ],
        )

        # Cached on repeat call for 1 hour (even with differing whitespace/casing).
        cached = geocode("denver, co")
        self.assertEqual(cached, results)
        self.assertEqual(mock_get.call_count, 1)

    @patch("routing.services.geocoding.httpx.get")
    def test_open_meteo_empty_or_missing_results_on_typo_returns_empty_without_fallback(
        self, mock_get: MagicMock
    ) -> None:
        mock_get.return_value = _mock_json_response({"generationtime_ms": 0.04})

        self.assertEqual(geocode("dever"), [])
        self.assertEqual(mock_get.call_count, 1)
        self.assertEqual(mock_get.call_args.args[0], OPEN_METEO_GEOCODING_URL)

        # Valid empty lookup is cached so repeated typos do not re-query upstream.
        self.assertEqual(geocode("dever"), [])
        self.assertEqual(mock_get.call_count, 1)

        # Also handle explicit empty "results": [] cleanly.
        mock_get.return_value = _mock_json_response({"results": []})
        self.assertEqual(geocode("chcago"), [])
        self.assertEqual(mock_get.call_count, 2)

    @patch("routing.services.geocoding.httpx.get")
    def test_comma_query_strips_after_comma_when_open_meteo_returns_no_results(
        self, mock_get: MagicMock
    ) -> None:
        def dispatch(url: str, **kwargs):
            name = kwargs["params"]["name"]
            if name == "Denver, Colorado, United States":
                return _mock_json_response({"generationtime_ms": 0.05})
            if name == "Denver, Colorado":
                return _mock_json_response(
                    {
                        "results": [
                            {
                                "name": "Denver",
                                "latitude": 39.73915,
                                "longitude": -104.9847,
                                "admin1": "Colorado",
                                "country": "United States",
                            }
                        ]
                    }
                )
            raise AssertionError(f"Unexpected query: {url} {kwargs}")

        mock_get.side_effect = dispatch

        results = geocode("Denver, Colorado, United States")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["label"], "Denver, Colorado, United States")
        self.assertEqual(mock_get.call_count, 2)

    @patch("routing.services.geocoding.httpx.get")
    def test_comma_two_parts_falls_back_to_city_only_on_open_meteo(
        self, mock_get: MagicMock
    ) -> None:
        def dispatch(url: str, **kwargs):
            name = kwargs["params"]["name"]
            if name == "Denver, CO":
                return _mock_json_response({"results": []})
            if name == "Denver":
                return _mock_json_response(
                    {
                        "results": [
                            {
                                "name": "Denver",
                                "latitude": 39.73915,
                                "longitude": -104.9847,
                                "admin1": "Colorado",
                                "country": "United States",
                            }
                        ]
                    }
                )
            raise AssertionError(f"Unexpected query: {url} {kwargs}")

        mock_get.side_effect = dispatch

        results = geocode("Denver, CO")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["lat"], 39.73915)
        self.assertEqual(mock_get.call_count, 2)

    @patch("routing.services.geocoding.httpx.get")
    def test_street_query_with_zero_open_meteo_hits_falls_back_through_403_to_nominatim(
        self, mock_get: MagicMock
    ) -> None:
        def dispatch(url: str, **kwargs):
            if url == OPEN_METEO_GEOCODING_URL:
                return _mock_json_response({"generationtime_ms": 0.1})
            if url == PHOTON_API_URL:
                raise _http_status_error(url, 403)
            if url == NOMINATIM_API_URL:
                self.assertIn("User-Agent", kwargs["headers"])
                self.assertIn("WeatherAwareTruckRouting", kwargs["headers"]["User-Agent"])
                self.assertEqual(
                    kwargs["params"],
                    {
                        "format": "json",
                        "limit": 5,
                        "q": "1600 Pennsylvania Ave, Washington, DC",
                    },
                )
                return _mock_json_response(
                    [
                        {
                            "lat": "38.8976763",
                            "lon": "-77.0365298",
                            "display_name": "1600 Pennsylvania Avenue Northwest, Washington, District of Columbia, United States",
                        }
                    ]
                )
            raise AssertionError(f"Unexpected URL: {url}")

        mock_get.side_effect = dispatch

        results = geocode("1600 Pennsylvania Ave, Washington, DC")
        self.assertEqual(
            results,
            [
                {
                    "label": "1600 Pennsylvania Avenue Northwest, Washington, District of Columbia, United States",
                    "lat": 38.8976763,
                    "lon": -77.0365298,
                }
            ],
        )
        # 1 Open-Meteo (no stripped street retry) + 1 Photon (403) + 1 Nominatim (200)
        self.assertEqual(mock_get.call_count, 3)

        # Cached on subsequent lookup.
        cached = geocode("1600 Pennsylvania Ave, Washington, DC")
        self.assertEqual(cached, results)
        self.assertEqual(mock_get.call_count, 3)

    @patch("routing.services.geocoding.httpx.get")
    def test_open_meteo_error_falls_back_to_photon_then_nominatim(
        self, mock_get: MagicMock
    ) -> None:
        def dispatch(url: str, **kwargs):
            if url == OPEN_METEO_GEOCODING_URL:
                raise httpx.ConnectTimeout("Open-Meteo timed out")
            if url == PHOTON_API_URL:
                return _mock_json_response(
                    {
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "geometry": {"type": "Point", "coordinates": [-87.6298, 41.8781]},
                                "properties": {
                                    "name": "Chicago",
                                    "state": "Illinois",
                                    "country": "United States",
                                },
                            }
                        ],
                    }
                )
            raise AssertionError(f"Unexpected URL: {url}")

        mock_get.side_effect = dispatch
        results = geocode("Chicago")
        self.assertEqual(
            results,
            [
                {
                    "label": "Chicago, Illinois, United States",
                    "lat": 41.8781,
                    "lon": -87.6298,
                }
            ],
        )
        self.assertEqual(mock_get.call_count, 2)

    @patch("routing.services.geocoding.httpx.get")
    def test_all_providers_failing_raises_geocoding_error_without_caching(
        self, mock_get: MagicMock
    ) -> None:
        def dispatch(url: str, **kwargs):
            if url == OPEN_METEO_GEOCODING_URL:
                raise httpx.ReadTimeout("Open-Meteo timeout")
            if url == PHOTON_API_URL:
                raise _http_status_error(url, 403)
            if url == NOMINATIM_API_URL:
                raise _http_status_error(url, 429)
            raise AssertionError(f"Unexpected URL: {url}")

        mock_get.side_effect = dispatch

        with self.assertRaises(GeocodingError):
            geocode("Chicago")
        self.assertEqual(mock_get.call_count, 3)

        # Failed lookup must NOT be cached.
        with self.assertRaises(GeocodingError):
            geocode("Chicago")
        self.assertEqual(mock_get.call_count, 6)

    @patch("routing.services.geocoding.httpx.get")
    def test_street_query_when_fallbacks_fail_returns_empty_and_does_not_cache(
        self, mock_get: MagicMock
    ) -> None:
        def dispatch(url: str, **kwargs):
            if url == OPEN_METEO_GEOCODING_URL:
                return _mock_json_response({"results": []})
            if url == PHOTON_API_URL:
                raise _http_status_error(url, 403)
            if url == NOMINATIM_API_URL:
                raise _http_status_error(url, 429)
            raise AssertionError(f"Unexpected URL: {url}")

        mock_get.side_effect = dispatch

        self.assertEqual(geocode("100 Main St, Chicago, IL"), [])
        self.assertEqual(mock_get.call_count, 3)

        # Because fallback providers errored, empty result should not be cached.
        self.assertEqual(geocode("100 Main St, Chicago, IL"), [])
        self.assertEqual(mock_get.call_count, 6)
