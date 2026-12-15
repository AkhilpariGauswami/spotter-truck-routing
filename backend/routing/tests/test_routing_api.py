"""Unit tests for OSRM routing client, 3-route fallback, deduplication, and caching."""

from unittest.mock import MagicMock, patch

import httpx
from django.core.cache import cache
from django.test import SimpleTestCase

from routing.services.routing_api import METERS_PER_MILE, RoutingError, fetch_routes


def _mock_osrm_response(routes: list[dict], code: str = "Ok") -> MagicMock:
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"code": code, "routes": routes}
    return response


def _make_route(
    coords: list[list[float]],
    meters: float,
    seconds: float,
    summary: str = "I-80",
) -> dict:
    return {
        "distance": meters,
        "duration": seconds,
        "geometry": {"type": "LineString", "coordinates": coords},
        "legs": [{"summary": summary}],
    }


class RoutingApiTests(SimpleTestCase):
    """Verify OSRM response parsing, 3-route guarantee, deduplication, and cache."""

    def setUp(self) -> None:
        cache.clear()
        self.origin = (41.8781, -87.6298)  # Chicago
        self.dest = (41.5868, -93.6250)  # Des Moines

    @patch("routing.services.routing_api.httpx.get")
    def test_three_route_success_and_caching(self, mock_get: MagicMock) -> None:
        route_1 = _make_route(
            [[-87.6298, 41.8781], [-90.5, 41.7], [-93.6250, 41.5868]],
            meters=500000.0,
            seconds=18000.0,
            summary="I-80 W",
        )
        route_2 = _make_route(
            [[-87.6298, 41.8781], [-90.5, 42.4], [-93.6250, 41.5868]],
            meters=530000.0,
            seconds=19800.0,
            summary="US-20 W",
        )
        route_3 = _make_route(
            [[-87.6298, 41.8781], [-90.5, 40.9], [-93.6250, 41.5868]],
            meters=545000.0,
            seconds=20400.0,
            summary="I-88 W",
        )
        mock_get.return_value = _mock_osrm_response([route_1, route_2, route_3])

        routes = fetch_routes(*self.origin, *self.dest)

        self.assertEqual(len(routes), 3)
        self.assertEqual(mock_get.call_count, 1)
        self.assertAlmostEqual(
            routes[0]["distance_miles"],
            500000.0 / METERS_PER_MILE,
            places=6,
        )
        self.assertAlmostEqual(routes[0]["duration_minutes"], 300.0, places=6)
        self.assertFalse(routes[0]["is_detour_fallback"])
        self.assertEqual(routes[0]["summary"], "I-80 W")

        # Subsequent call should be served from LocMemCache without HTTP calls.
        cached_routes = fetch_routes(*self.origin, *self.dest)
        self.assertEqual(len(cached_routes), 3)
        self.assertEqual(mock_get.call_count, 1)

    @patch("routing.services.routing_api.httpx.get")
    def test_one_route_triggers_perpendicular_detour_fallbacks(
        self, mock_get: MagicMock
    ) -> None:
        primary = _make_route(
            [[-87.6298, 41.8781], [-90.6274, 41.7324], [-93.6250, 41.5868]],
            meters=500000.0,
            seconds=18000.0,
            summary="I-80 W",
        )
        south_detour = _make_route(
            [[-87.6298, 41.8781], [-90.6, 41.1], [-93.6250, 41.5868]],
            meters=525000.0,
            seconds=19200.0,
            summary="I-80 W -> US-34 W",
        )
        north_detour = _make_route(
            [[-87.6298, 41.8781], [-90.6, 42.3], [-93.6250, 41.5868]],
            meters=528000.0,
            seconds=19500.0,
            summary="I-88 W -> US-30 W",
        )
        mock_get.side_effect = [
            _mock_osrm_response([primary]),
            _mock_osrm_response([south_detour]),
            _mock_osrm_response([north_detour]),
        ]

        routes = fetch_routes(*self.origin, *self.dest)

        self.assertEqual(len(routes), 3)
        self.assertEqual(mock_get.call_count, 3)
        self.assertFalse(routes[0]["is_detour_fallback"])
        self.assertTrue(routes[1]["is_detour_fallback"])
        self.assertTrue(routes[2]["is_detour_fallback"])
        # Verify detour calls included 3 semicolon-separated coordinates (with waypoint).
        detour_url = mock_get.call_args_list[1].args[0]
        self.assertEqual(detour_url.count(";"), 2)

    @patch("routing.services.routing_api.httpx.get")
    def test_deduplicates_nearly_identical_detour_and_recovers(
        self, mock_get: MagicMock
    ) -> None:
        primary = _make_route(
            [[-87.6298, 41.8781], [-90.6274, 41.7324], [-93.6250, 41.5868]],
            meters=500000.0,
            seconds=18000.0,
            summary="I-80 W",
        )
        duplicate_detour = _make_route(
            [[-87.6298, 41.8781], [-90.6270, 41.7330], [-93.6250, 41.5868]],
            meters=500200.0,
            seconds=18010.0,
            summary="I-80 W",
        )
        distinct_north = _make_route(
            [[-87.6298, 41.8781], [-90.6, 42.35], [-93.6250, 41.5868]],
            meters=530000.0,
            seconds=19600.0,
            summary="US-20 W",
        )
        distinct_south = _make_route(
            [[-87.6298, 41.8781], [-90.6, 41.05], [-93.6250, 41.5868]],
            meters=540000.0,
            seconds=20100.0,
            summary="US-34 W",
        )
        mock_get.side_effect = [
            _mock_osrm_response([primary]),
            _mock_osrm_response([duplicate_detour]),  # Should be deduplicated
            _mock_osrm_response([distinct_north]),
            httpx.ConnectTimeout("timeout on 3rd probe"),  # Gracefully skipped
            _mock_osrm_response([distinct_south]),
        ]

        routes = fetch_routes(*self.origin, *self.dest)

        self.assertEqual(len(routes), 3)
        self.assertEqual(mock_get.call_count, 5)
        self.assertEqual(
            [r["summary"] for r in routes],
            ["I-80 W", "US-20 W", "US-34 W"],
        )

    @patch("routing.services.routing_api.httpx.get")
    def test_primary_osrm_failure_raises_routing_error(
        self, mock_get: MagicMock
    ) -> None:
        mock_get.side_effect = httpx.ConnectTimeout("OSRM unreachable")
        with self.assertRaises(RoutingError):
            fetch_routes(*self.origin, *self.dest)
