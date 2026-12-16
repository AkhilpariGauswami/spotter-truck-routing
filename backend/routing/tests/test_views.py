"""API endpoint integration tests using Django/DRF test client."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient


def _build_open_meteo_response(
    lat_count: int,
    base_dt: datetime,
    hours: int = 56,
    wind_mph: float = 0.0,
    rain: float = 0.0,
    showers: float = 0.0,
    snowfall: float = 0.0,
) -> MagicMock:
    times = [
        (base_dt + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(hours)
    ]
    items = [
        {
            "hourly_units": {"snowfall": "inch"},
            "hourly": {
                "time": times,
                "wind_speed_10m": [wind_mph] * hours,
                "rain": [rain] * hours,
                "showers": [showers] * hours,
                "snowfall": [snowfall] * hours,
            },
        }
        for _ in range(lat_count)
    ]
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = items[0] if lat_count == 1 else items
    return resp


def _osrm_three_routes_mock() -> MagicMock:
    osrm_resp = MagicMock()
    osrm_resp.raise_for_status.return_value = None
    osrm_resp.json.return_value = {
        "code": "Ok",
        "routes": [
            {
                "distance": 160934.4,  # 100 miles
                "duration": 5400.0,  # 90 minutes
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[-87.6298, 41.8781], [-89.0, 41.5]],
                },
                "legs": [{"summary": "I-80 W"}],
            },
            {
                "distance": 177027.84,  # 110 miles
                "duration": 6000.0,  # 100 minutes
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-87.6298, 41.8781],
                        [-88.3, 42.2],
                        [-89.0, 41.5],
                    ],
                },
                "legs": [{"summary": "US-20 W"}],
            },
            {
                "distance": 185074.56,  # 115 miles
                "duration": 6300.0,  # 105 minutes
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-87.6298, 41.8781],
                        [-88.3, 40.9],
                        [-89.0, 41.5],
                    ],
                },
                "legs": [{"summary": "I-88 W"}],
            },
        ],
    }
    return osrm_resp


class ApiEndpointsTests(TestCase):
    """Verify /api/health/, /api/geocode/, and /api/routes/analyze/."""

    def setUp(self) -> None:
        cache.clear()
        self.client = APIClient()
        self.base_dt = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)

    def test_health_endpoint(self) -> None:
        response = self.client.get("/api/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    @patch("routing.services.geocoding.httpx.get")
    def test_geocode_endpoint_and_validation(self, mock_get: MagicMock) -> None:
        bad = self.client.get("/api/geocode/")
        self.assertEqual(bad.status_code, 400)

        om_resp = MagicMock()
        om_resp.status_code = 200
        om_resp.raise_for_status.return_value = None
        om_resp.json.return_value = {
            "results": [
                {
                    "name": "Chicago",
                    "latitude": 41.8781,
                    "longitude": -87.6298,
                    "admin1": "Illinois",
                    "country": "United States",
                }
            ]
        }
        mock_get.return_value = om_resp

        response = self.client.get("/api/geocode/", {"q": "Chicago"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(
            data["results"],
            [
                {
                    "label": "Chicago, Illinois, United States",
                    "lat": 41.8781,
                    "lon": -87.6298,
                }
            ],
        )

        # Cached on second call
        cached = self.client.get("/api/geocode/", {"q": "Chicago"})
        self.assertEqual(cached.status_code, 200)
        self.assertEqual(mock_get.call_count, 1)

    @patch("routing.services.geocoding.httpx.get")
    def test_geocode_empty_results_on_typo_returns_200(
        self, mock_get: MagicMock
    ) -> None:
        empty_resp = MagicMock()
        empty_resp.status_code = 200
        empty_resp.raise_for_status.return_value = None
        empty_resp.json.return_value = {"generationtime_ms": 0.04}
        mock_get.return_value = empty_resp

        response = self.client.get("/api/geocode/", {"q": "dever"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"results": []})
        self.assertEqual(mock_get.call_count, 1)

    @patch("routing.services.geocoding.httpx.get")
    def test_geocode_fallback_when_provider_returns_403(
        self, mock_get: MagicMock
    ) -> None:
        def dispatch(url: str, **kwargs):
            if "geocoding-api.open-meteo.com" in url:
                raise httpx.ConnectTimeout("Open-Meteo unreachable")
            if "photon.komoot.io" in url:
                req = httpx.Request("GET", url)
                resp = httpx.Response(403, request=req)
                raise httpx.HTTPStatusError("403 Forbidden", request=req, response=resp)
            if "nominatim.openstreetmap.org" in url:
                nom_resp = MagicMock()
                nom_resp.status_code = 200
                nom_resp.raise_for_status.return_value = None
                nom_resp.json.return_value = [
                    {
                        "lat": "39.7392",
                        "lon": "-104.9903",
                        "display_name": "Denver, Colorado, United States",
                    }
                ]
                return nom_resp
            raise AssertionError(f"Unexpected URL: {url}")

        mock_get.side_effect = dispatch

        response = self.client.get("/api/geocode/", {"q": "Denver"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "results": [
                    {
                        "label": "Denver, Colorado, United States",
                        "lat": 39.7392,
                        "lon": -104.9903,
                    }
                ]
            },
        )

    @patch("routing.services.geocoding.httpx.get")
    def test_geocode_returns_502_only_when_all_providers_fail(
        self, mock_get: MagicMock
    ) -> None:
        def dispatch(url: str, **kwargs):
            req = httpx.Request("GET", url)
            status_code = 403 if "photon.komoot.io" in url else 503
            resp = httpx.Response(status_code, request=req)
            raise httpx.HTTPStatusError(
                f"HTTP {status_code}", request=req, response=resp
            )

        mock_get.side_effect = dispatch

        response = self.client.get("/api/geocode/", {"q": "Chicago"})
        self.assertEqual(response.status_code, 502)
        self.assertIn("detail", response.json())

    def _wire_http_dispatch(
        self,
        mock_httpx_get: MagicMock,
        mock_weather_client: MagicMock,
        dispatch,
    ) -> None:
        mock_httpx_get.side_effect = dispatch
        mock_weather_client.return_value.__enter__.return_value.get.side_effect = (
            dispatch
        )

    @patch("routing.services.weather.httpx.Client")
    @patch("httpx.get")
    def test_analyze_routes_with_coords_and_validation(
        self, mock_httpx_get: MagicMock, mock_weather_client: MagicMock
    ) -> None:
        osrm_resp = _osrm_three_routes_mock()

        def dispatch(url: str, **kwargs):
            if "open-meteo.com" in url:
                return _build_open_meteo_response(
                    lat_count=len(kwargs["params"]["latitude"].split(",")),
                    base_dt=self.base_dt,
                    wind_mph=0.0,
                )
            return osrm_resp

        self._wire_http_dispatch(mock_httpx_get, mock_weather_client, dispatch)

        payload = {
            "origin_coords": {"lat": 41.8781, "lon": -87.6298, "label": "Chicago, IL"},
            "destination_coords": {"lat": 41.5, "lon": -89.0, "label": "Princeton, IL"},
            "departure_time": "2026-12-15T14:00:00Z",
            "load_weight_lbs": 42000,
            "sample_interval_miles": 25,
        }
        response = self.client.post("/api/routes/analyze/", payload, format="json")
        self.assertEqual(response.status_code, 200)

        body = response.json()
        self.assertFalse(body["all_routes_unsafe"])
        self.assertEqual(body["recommended_route_id"], "route_1")
        self.assertEqual(body["heatmap"]["base_time"], "2026-12-15T14:00:00Z")
        self.assertEqual(len(body["heatmap"]["hours"]), 48)
        self.assertEqual(len(body["heatmap"]["hours"][0]["points"]), 36)
        self.assertEqual(len(body["routes"]), 3)

        route1 = body["routes"][0]
        self.assertAlmostEqual(route1["distance_miles"], 100.0, places=3)
        self.assertAlmostEqual(route1["duration_minutes"], 90.0, places=3)
        self.assertEqual(len(route1["checkpoints"]), 5)  # 0, 25, 50, 75, 100
        self.assertEqual(route1["checkpoints"][0]["weather"]["wind_mph"], 0.0)
        self.assertEqual(route1["checkpoints"][0]["weather"]["source"], "open-meteo")
        self.assertEqual(route1["checkpoints"][0]["risk"]["level"], "Low")
        self.assertEqual(route1["checkpoints"][0]["risk"]["dominant_factor"], "none")
        self.assertTrue(route1["risk_summary"]["recommended"])
        self.assertTrue(route1["risk_summary"]["is_recommended"])
        self.assertEqual(route1["risk_summary"]["max_risk_level"], "Low")
        self.assertIn("Low", route1["risk_summary"]["miles_by_risk"])
        self.assertAlmostEqual(
            sum(cp["segment_miles"] for cp in route1["checkpoints"]),
            100.0,
            delta=0.1,
        )

        # Validation error checks
        bad_weight = dict(payload, load_weight_lbs=120001)
        self.assertEqual(
            self.client.post("/api/routes/analyze/", bad_weight, format="json").status_code,
            400,
        )
        bad_interval = dict(payload, sample_interval_miles=15)
        self.assertEqual(
            self.client.post("/api/routes/analyze/", bad_interval, format="json").status_code,
            400,
        )

    @patch("routing.services.weather.httpx.Client")
    @patch("httpx.get")
    def test_analyze_routes_resolves_text_origin_and_destination(
        self, mock_httpx_get: MagicMock, mock_weather_client: MagicMock
    ) -> None:
        chi_resp = MagicMock()
        chi_resp.raise_for_status.return_value = None
        chi_resp.json.return_value = {
            "results": [
                {
                    "name": "Chicago",
                    "latitude": 41.8781,
                    "longitude": -87.6298,
                    "admin1": "Illinois",
                }
            ]
        }
        dsm_resp = MagicMock()
        dsm_resp.raise_for_status.return_value = None
        dsm_resp.json.return_value = {
            "results": [
                {
                    "name": "Des Moines",
                    "latitude": 41.5868,
                    "longitude": -93.6250,
                    "admin1": "Iowa",
                }
            ]
        }

        osrm_resp = MagicMock()
        osrm_resp.raise_for_status.return_value = None
        osrm_resp.json.return_value = {
            "code": "Ok",
            "routes": [
                {
                    "distance": 500000.0,
                    "duration": 18000.0,
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[-87.6298, 41.8781], [-93.6250, 41.5868]],
                    },
                    "legs": [{"summary": "I-80 W"}],
                },
                {
                    "distance": 520000.0,
                    "duration": 19000.0,
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [
                            [-87.6298, 41.8781],
                            [-90.5, 42.3],
                            [-93.6250, 41.5868],
                        ],
                    },
                    "legs": [{"summary": "US-20 W"}],
                },
                {
                    "distance": 530000.0,
                    "duration": 19500.0,
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [
                            [-87.6298, 41.8781],
                            [-90.5, 40.9],
                            [-93.6250, 41.5868],
                        ],
                    },
                    "legs": [{"summary": "US-34 W"}],
                },
            ],
        }

        def dispatch(url: str, **kwargs):
            if "geocoding-api.open-meteo.com" in url:
                q = kwargs["params"]["name"]
                return chi_resp if "Chicago" in q else dsm_resp
            if "open-meteo.com" in url:
                lat_count = len(kwargs["params"]["latitude"].split(","))
                return _build_open_meteo_response(
                    lat_count=lat_count,
                    base_dt=self.base_dt,
                )
            return osrm_resp

        self._wire_http_dispatch(mock_httpx_get, mock_weather_client, dispatch)

        response = self.client.post(
            "/api/routes/analyze/",
            {
                "origin": "Chicago, IL",
                "destination": "Des Moines, IA",
                "departure_time": "2026-12-15T14:00:00Z",
                "load_weight_lbs": 30000,
                "sample_interval_miles": 50,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["origin"]["label"], "Chicago, Illinois")
        self.assertEqual(body["destination"]["label"], "Des Moines, Iowa")
        self.assertEqual(len(body["routes"]), 3)
        self.assertEqual(len(body["heatmap"]["hours"]), 48)

    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    @patch("httpx.get")
    def test_analyze_routes_returns_503_with_upstream_detail_on_open_meteo_and_fallback_failure(
        self,
        mock_httpx_get: MagicMock,
        mock_weather_client: MagicMock,
        _mock_sleep: MagicMock,
    ) -> None:
        osrm_resp = _osrm_three_routes_mock()

        def dispatch_timeout(url: str, **kwargs):
            if "open-meteo.com" in url or "api.met.no" in url:
                raise httpx.ConnectTimeout("Weather upstream unreachable")
            return osrm_resp

        self._wire_http_dispatch(mock_httpx_get, mock_weather_client, dispatch_timeout)

        payload = {
            "origin_coords": {"lat": 41.8781, "lon": -87.6298},
            "destination_coords": {"lat": 41.5, "lon": -89.0},
            "departure_time": "2026-12-15T14:00:00Z",
            "load_weight_lbs": 30000,
            "sample_interval_miles": 50,
        }
        response = self.client.post("/api/routes/analyze/", payload, format="json")
        self.assertEqual(response.status_code, 503)
        detail = response.json()["detail"]
        self.assertIn("ConnectTimeout", detail)
        self.assertIn("Weather upstream unreachable", detail)

        cache.clear()

        def dispatch_429(url: str, **kwargs):
            if "open-meteo.com" in url:
                req = httpx.Request("GET", url)
                resp = httpx.Response(
                    429,
                    json={"error": True, "reason": "Minutely API request limit exceeded"},
                    request=req,
                )
                raise httpx.HTTPStatusError("429 Too Many Requests", request=req, response=resp)
            if "api.met.no" in url:
                req = httpx.Request("GET", url)
                resp = httpx.Response(503, request=req)
                raise httpx.HTTPStatusError("503 Service Unavailable", request=req, response=resp)
            return osrm_resp

        self._wire_http_dispatch(mock_httpx_get, mock_weather_client, dispatch_429)
        rate_resp = self.client.post("/api/routes/analyze/", payload, format="json")
        self.assertEqual(rate_resp.status_code, 503)
        rate_detail = rate_resp.json()["detail"]
        self.assertIn("429", rate_detail)
        self.assertIn("Too Many Requests", rate_detail)
        self.assertIn("Minutely API request limit exceeded", rate_detail)
        self.assertIn("503", rate_detail)

    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    @patch("httpx.get")
    def test_analyze_routes_succeeds_with_met_no_fallback_on_open_meteo_429_daily_limit(
        self,
        mock_httpx_get: MagicMock,
        mock_weather_client: MagicMock,
        mock_sleep: MagicMock,
    ) -> None:
        osrm_resp = _osrm_three_routes_mock()
        met_timeseries = [
            {
                "time": (self.base_dt + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "data": {
                    "instant": {
                        "details": {"air_temperature": 5.0, "wind_speed": 4.0}
                    },
                    "next_1_hours": {
                        "details": {"precipitation_amount": 0.0}
                    },
                },
            }
            for h in range(56)
        ]

        def dispatch(url: str, **kwargs):
            if "open-meteo.com" in url:
                req = httpx.Request("GET", url)
                resp = httpx.Response(
                    429,
                    json={"error": True, "reason": "Daily API request limit exceeded"},
                    request=req,
                )
                raise httpx.HTTPStatusError("429", request=req, response=resp)
            if "api.met.no" in url:
                resp = MagicMock()
                resp.status_code = 200
                resp.raise_for_status.return_value = None
                resp.json.return_value = {
                    "type": "Feature",
                    "properties": {"timeseries": met_timeseries},
                }
                return resp
            return osrm_resp

        self._wire_http_dispatch(mock_httpx_get, mock_weather_client, dispatch)

        response = self.client.post(
            "/api/routes/analyze/",
            {
                "origin_coords": {"lat": 41.8781, "lon": -87.6298},
                "destination_coords": {"lat": 41.5, "lon": -89.0},
                "departure_time": "2026-12-15T14:00:00Z",
                "load_weight_lbs": 30000,
                "sample_interval_miles": 50,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        mock_sleep.assert_not_called()
        body = response.json()
        self.assertEqual(len(body["routes"]), 3)
        self.assertEqual(len(body["heatmap"]["hours"]), 48)
        self.assertEqual(body["routes"][0]["checkpoints"][0]["weather"]["source"], "met.no")

    @patch("routing.services.routing_api.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    @patch("httpx.get")
    def test_analyze_routes_succeeds_with_synthesized_detours_when_osrm_detour_fails(
        self,
        mock_httpx_get: MagicMock,
        mock_weather_client: MagicMock,
        _mock_sleep: MagicMock,
    ) -> None:
        primary_only = MagicMock()
        primary_only.status_code = 200
        primary_only.raise_for_status.return_value = None
        primary_only.json.return_value = {
            "code": "Ok",
            "routes": [_osrm_three_routes_mock().json.return_value["routes"][0]],
        }

        def dispatch(url: str, **kwargs):
            if "open-meteo.com" in url:
                return _build_open_meteo_response(
                    lat_count=len(kwargs["params"]["latitude"].split(",")),
                    base_dt=self.base_dt,
                    wind_mph=12.0,
                )
            if url.count(";") == 2:
                req = httpx.Request("GET", url)
                resp = httpx.Response(429, request=req)
                raise httpx.HTTPStatusError("429", request=req, response=resp)
            return primary_only

        self._wire_http_dispatch(mock_httpx_get, mock_weather_client, dispatch)

        response = self.client.post(
            "/api/routes/analyze/",
            {
                "origin_coords": {"lat": 41.8781, "lon": -87.6298},
                "destination_coords": {"lat": 41.5, "lon": -89.0},
                "departure_time": "2026-12-15T14:00:00Z",
                "load_weight_lbs": 30000,
                "sample_interval_miles": 25,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(len(body["routes"]), 3)
        self.assertEqual(len(body["heatmap"]["hours"]), 48)
        detour_flags = sorted(r["is_detour_fallback"] for r in body["routes"])
        self.assertEqual(detour_flags, [False, True, True])

    @patch("routing.services.weather.httpx.Client")
    @patch("httpx.get")
    def test_analyze_routes_ranks_safer_alternate_route_above_stormy_direct(
        self, mock_httpx_get: MagicMock, mock_weather_client: MagicMock
    ) -> None:
        osrm_resp = _osrm_three_routes_mock()

        def dispatch(url: str, **kwargs):
            if "open-meteo.com" not in url:
                return osrm_resp
            lats = [float(x) for x in kwargs["params"]["latitude"].split(",")]
            lons = [float(x) for x in kwargs["params"]["longitude"].split(",")]
            times = [
                (self.base_dt + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M")
                for h in range(56)
            ]
            items = []
            for lat, lon in zip(lats, lons):
                # Storm sits on Route 1 midpoint (~41.69, -88.31) and Route 3 south (<=41.45);
                # northern detour Route 2 (via 42.2) remains calm end-to-end.
                in_storm = (
                    41.65 <= lat <= 41.75 and -88.60 <= lon <= -88.00
                ) or lat <= 41.45
                wind = 48.0 if in_storm else 10.0
                items.append(
                    {
                        "hourly_units": {"snowfall": "inch"},
                        "hourly": {
                            "time": times,
                            "wind_speed_10m": [wind] * 56,
                            "rain": [0.0] * 56,
                            "showers": [0.0] * 56,
                            "snowfall": [0.0] * 56,
                        },
                    }
                )
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = items[0] if len(items) == 1 else items
            return resp

        self._wire_http_dispatch(mock_httpx_get, mock_weather_client, dispatch)

        response = self.client.post(
            "/api/routes/analyze/",
            {
                "origin_coords": {"lat": 41.8781, "lon": -87.6298},
                "destination_coords": {"lat": 41.5, "lon": -89.0},
                "departure_time": "2026-12-15T14:00:00Z",
                "load_weight_lbs": 35000,
                "sample_interval_miles": 25,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        # Route 2 (north via 42.2) avoids the No Travel midpoint on routes 1 & 3.
        self.assertFalse(body["all_routes_unsafe"])
        self.assertEqual(body["recommended_route_id"], "route_2")
        self.assertEqual(body["routes"][0]["route_id"], "route_2")
        self.assertTrue(body["routes"][0]["risk_summary"]["is_recommended"])
        self.assertEqual(body["routes"][0]["risk_summary"]["rank"], 1)

    @patch("routing.services.weather.httpx.Client")
    @patch("httpx.get")
    def test_analyze_routes_all_unsafe_sets_recommended_none(
        self, mock_httpx_get: MagicMock, mock_weather_client: MagicMock
    ) -> None:
        osrm_resp = _osrm_three_routes_mock()

        def dispatch(url: str, **kwargs):
            if "open-meteo.com" in url:
                return _build_open_meteo_response(
                    lat_count=len(kwargs["params"]["latitude"].split(",")),
                    base_dt=self.base_dt,
                    wind_mph=60.0,
                )
            return osrm_resp

        self._wire_http_dispatch(mock_httpx_get, mock_weather_client, dispatch)

        response = self.client.post(
            "/api/routes/analyze/",
            {
                "origin_coords": {"lat": 41.8781, "lon": -87.6298},
                "destination_coords": {"lat": 41.5, "lon": -89.0},
                "departure_time": "2026-12-15T14:00:00Z",
                "load_weight_lbs": 30000,
                "sample_interval_miles": 50,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["all_routes_unsafe"])
        self.assertIsNone(body["recommended_route_id"])
        for route in body["routes"]:
            self.assertFalse(route["risk_summary"]["is_recommended"])
            self.assertFalse(route["risk_summary"]["recommended"])
            self.assertTrue(route["risk_summary"]["has_no_travel"])
            self.assertIn("Unsafe:", route["risk_summary"]["recommendation_reason"])

    @patch("routing.services.routing_api.httpx.get")
    def test_day1_stub_injection_still_serializes_cleanly(
        self, mock_osrm_get: MagicMock
    ) -> None:
        from routing.serializers import RouteAnalyzeResponseSerializer
        from routing.services import analyzer

        mock_osrm_get.return_value = _osrm_three_routes_mock()
        result = analyzer.analyze_routes(
            origin={"label": "Chicago, IL", "lat": 41.8781, "lon": -87.6298},
            destination={"label": "Princeton, IL", "lat": 41.5, "lon": -89.0},
            departure_time=self.base_dt,
            load_weight_lbs=30000,
            sample_interval_miles=50,
            weather_provider=analyzer.stub_weather_provider,
            route_ranker=analyzer.stub_route_ranker,
            heatmap_builder=analyzer.stub_heatmap_builder,
        )
        serialized = RouteAnalyzeResponseSerializer(result).data
        self.assertEqual(serialized["heatmap"], {"hours": []})
        self.assertEqual(serialized["recommended_route_id"], "route_1")
        self.assertFalse(serialized["all_routes_unsafe"])
