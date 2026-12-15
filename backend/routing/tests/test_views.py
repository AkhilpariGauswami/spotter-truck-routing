"""API endpoint integration tests using Django/DRF test client."""

from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient


class ApiEndpointsTests(TestCase):
    """Verify /api/health/, /api/geocode/, and /api/routes/analyze/."""

    def setUp(self) -> None:
        cache.clear()
        self.client = APIClient()

    def test_health_endpoint(self) -> None:
        response = self.client.get("/api/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    @patch("routing.services.geocoding.httpx.get")
    def test_geocode_endpoint_and_validation(self, mock_get: MagicMock) -> None:
        bad = self.client.get("/api/geocode/")
        self.assertEqual(bad.status_code, 400)

        photon_resp = MagicMock()
        photon_resp.raise_for_status.return_value = None
        photon_resp.json.return_value = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [-87.6298, 41.8781]},
                    "properties": {
                        "name": "Chicago",
                        "city": "Chicago",
                        "state": "Illinois",
                        "country": "United States",
                    },
                }
            ],
        }
        mock_get.return_value = photon_resp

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

    @patch("routing.services.routing_api.httpx.get")
    def test_analyze_routes_with_coords_and_validation(
        self, mock_osrm_get: MagicMock
    ) -> None:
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
                    "duration": 6000.0,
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
                    "duration": 6300.0,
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
        mock_osrm_get.return_value = osrm_resp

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
        self.assertEqual(body["heatmap"], {"hours": []})
        self.assertEqual(len(body["routes"]), 3)

        route1 = body["routes"][0]
        self.assertAlmostEqual(route1["distance_miles"], 100.0, places=3)
        self.assertAlmostEqual(route1["duration_minutes"], 90.0, places=3)
        self.assertEqual(len(route1["checkpoints"]), 5)  # 0, 25, 50, 75, 100
        self.assertEqual(route1["checkpoints"][0]["weather"]["wind_mph"], 0.0)
        self.assertEqual(route1["checkpoints"][0]["risk"]["level"], "Low")
        self.assertEqual(route1["checkpoints"][0]["risk"]["dominant_factor"], "none")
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

    @patch("httpx.get")
    def test_analyze_routes_resolves_text_origin_and_destination(
        self, mock_httpx_get: MagicMock
    ) -> None:
        chi_resp = MagicMock()
        chi_resp.raise_for_status.return_value = None
        chi_resp.json.return_value = {
            "type": "FeatureCollection",
            "features": [
                {
                    "geometry": {"type": "Point", "coordinates": [-87.6298, 41.8781]},
                    "properties": {"name": "Chicago", "state": "Illinois"},
                }
            ],
        }
        dsm_resp = MagicMock()
        dsm_resp.raise_for_status.return_value = None
        dsm_resp.json.return_value = {
            "type": "FeatureCollection",
            "features": [
                {
                    "geometry": {"type": "Point", "coordinates": [-93.6250, 41.5868]},
                    "properties": {"name": "Des Moines", "state": "Iowa"},
                }
            ],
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
            if "photon.komoot.io" in url:
                q = kwargs["params"]["q"]
                return chi_resp if "Chicago" in q else dsm_resp
            return osrm_resp

        mock_httpx_get.side_effect = dispatch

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
