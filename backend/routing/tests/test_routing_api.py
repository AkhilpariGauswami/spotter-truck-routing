"""Unit tests for OSRM routing client, retries, 3-route fallback, and synthetic detours."""

from unittest.mock import MagicMock, patch

import httpx
from django.core.cache import cache
from django.test import SimpleTestCase

from routing.services.routing_api import (
    MAX_POLYLINE_POINTS,
    METERS_PER_MILE,
    USER_AGENT,
    RoutingError,
    _is_nearly_identical,
    fetch_routes,
)


def _mock_osrm_response(routes: list[dict], code: str = "Ok") -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status.return_value = None
    response.json.return_value = {"code": code, "routes": routes}
    return response


def _http_status_error(
    status_code: int,
    payload: dict | None = None,
    url: str = "https://router.project-osrm.org/route/v1/driving/test",
) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", url)
    if payload is not None:
        response = httpx.Response(status_code, json=payload, request=request)
    else:
        response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError(
        f"HTTP {status_code}",
        request=request,
        response=response,
    )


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
    """Verify OSRM response parsing, retries, simplified geometry, and detour synthesis."""

    def setUp(self) -> None:
        cache.clear()
        self.origin = (41.8781, -87.6298)  # Chicago
        self.dest = (41.5868, -93.6250)  # Des Moines

    @patch("routing.services.routing_api.httpx.get")
    def test_three_route_success_uses_simplified_overview_and_user_agent(
        self, mock_get: MagicMock
    ) -> None:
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
        call_kwargs = mock_get.call_args.kwargs
        self.assertEqual(call_kwargs["params"]["overview"], "simplified")
        self.assertEqual(call_kwargs["headers"]["User-Agent"], USER_AGENT)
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

    @patch("routing.services.routing_api.time.sleep")
    @patch("routing.services.routing_api.httpx.get")
    def test_deduplicates_nearly_identical_detour_and_recovers(
        self, mock_get: MagicMock, mock_sleep: MagicMock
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
            httpx.ConnectTimeout("timeout on 3rd probe"),  # Retried and recovered
            _mock_osrm_response([distinct_south]),
        ]

        routes = fetch_routes(*self.origin, *self.dest)

        self.assertEqual(len(routes), 3)
        self.assertEqual(mock_get.call_count, 5)
        mock_sleep.assert_called_once_with(0.5)
        self.assertEqual(
            [r["summary"] for r in routes],
            ["I-80 W", "US-20 W", "US-34 W"],
        )

    @patch("routing.services.routing_api.time.sleep")
    @patch("routing.services.routing_api.httpx.get")
    def test_primary_retries_on_429_and_503_then_succeeds(
        self, mock_get: MagicMock, mock_sleep: MagicMock
    ) -> None:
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
        mock_get.side_effect = [
            _http_status_error(429, {"message": "Rate limit"}),
            _http_status_error(503),
            _mock_osrm_response([route_1, route_2, route_3]),
        ]

        routes = fetch_routes(*self.origin, *self.dest)

        self.assertEqual(len(routes), 3)
        self.assertEqual(mock_get.call_count, 3)
        self.assertEqual(
            [call.args[0] for call in mock_sleep.call_args_list],
            [0.5, 1.0],
        )

    @patch("routing.services.routing_api.time.sleep")
    @patch("routing.services.routing_api.httpx.get")
    def test_primary_osrm_failure_after_retries_raises_routing_error(
        self, mock_get: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_get.side_effect = httpx.ConnectTimeout("OSRM unreachable")
        with self.assertRaises(RoutingError) as ctx:
            fetch_routes(*self.origin, *self.dest)

        self.assertEqual(mock_get.call_count, 3)
        self.assertEqual(
            [call.args[0] for call in mock_sleep.call_args_list],
            [0.5, 1.0],
        )
        self.assertIn("ConnectTimeout", str(ctx.exception))

        cache.clear()
        mock_get.reset_mock()
        mock_sleep.reset_mock()
        mock_get.side_effect = _http_status_error(429, {"message": "Too many requests"})
        with self.assertRaises(RoutingError) as ctx_429:
            fetch_routes(*self.origin, *self.dest)

        self.assertEqual(mock_get.call_count, 3)
        self.assertIn("429", str(ctx_429.exception))
        self.assertIn("Too Many Requests", str(ctx_429.exception))

    @patch("routing.services.routing_api.time.sleep")
    @patch("routing.services.routing_api.httpx.get")
    def test_detour_rate_limit_synthesizes_clean_alternatives_without_503(
        self, mock_get: MagicMock, mock_sleep: MagicMock
    ) -> None:
        primary = _make_route(
            [[-87.6298, 41.8781], [-93.6250, 41.5868]],
            meters=500000.0,
            seconds=18000.0,
            summary="I-80 W",
        )
        mock_get.side_effect = [
            _mock_osrm_response([primary]),
            _http_status_error(429),
            _http_status_error(429),
            _http_status_error(429),
        ]

        routes = fetch_routes(*self.origin, *self.dest)

        self.assertEqual(len(routes), 3)
        # 1 primary call + 3 attempts on first detour probe, then immediate synthetic fallback.
        self.assertEqual(mock_get.call_count, 4)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], [0.5, 1.0])
        self.assertFalse(routes[0]["is_detour_fallback"])
        self.assertTrue(routes[1]["is_detour_fallback"])
        self.assertTrue(routes[2]["is_detour_fallback"])

        for alt in routes[1:]:
            coords = alt["geometry"]["coordinates"]
            self.assertGreaterEqual(len(coords), 25)
            self.assertEqual(coords[0], [-87.6298, 41.8781])
            self.assertEqual(coords[-1], [-93.6250, 41.5868])
            self.assertGreater(alt["distance_miles"], routes[0]["distance_miles"])
            self.assertGreater(alt["duration_minutes"], routes[0]["duration_minutes"])
            self.assertIn("Alternate", alt["summary"])

        self.assertFalse(_is_nearly_identical(routes[0], routes[1]))
        self.assertFalse(_is_nearly_identical(routes[0], routes[2]))
        self.assertFalse(_is_nearly_identical(routes[1], routes[2]))

    @patch("routing.services.routing_api.time.sleep")
    @patch("routing.services.routing_api.httpx.get")
    def test_two_primary_routes_and_detour_timeout_synthesizes_third_route(
        self, mock_get: MagicMock, mock_sleep: MagicMock
    ) -> None:
        route_1 = _make_route(
            [[-87.6298, 41.8781], [-90.5, 41.7], [-93.6250, 41.5868]],
            meters=500000.0,
            seconds=18000.0,
            summary="I-80 W",
        )
        route_2 = _make_route(
            [[-87.6298, 41.8781], [-90.5, 42.3], [-93.6250, 41.5868]],
            meters=530000.0,
            seconds=19800.0,
            summary="US-20 W",
        )
        mock_get.side_effect = [
            _mock_osrm_response([route_1, route_2]),
            httpx.ReadTimeout("detour timed out"),
            httpx.ReadTimeout("detour timed out"),
            httpx.ReadTimeout("detour timed out"),
        ]

        routes = fetch_routes(*self.origin, *self.dest)

        self.assertEqual(len(routes), 3)
        self.assertEqual(mock_get.call_count, 4)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], [0.5, 1.0])
        self.assertFalse(routes[0]["is_detour_fallback"])
        self.assertFalse(routes[1]["is_detour_fallback"])
        self.assertTrue(routes[2]["is_detour_fallback"])
        self.assertFalse(_is_nearly_identical(routes[0], routes[2]))
        self.assertFalse(_is_nearly_identical(routes[1], routes[2]))

    @patch("routing.services.routing_api.httpx.get")
    def test_non_retryable_detour_400_continues_to_next_probe(
        self, mock_get: MagicMock
    ) -> None:
        primary = _make_route(
            [[-87.6298, 41.8781], [-90.6274, 41.7324], [-93.6250, 41.5868]],
            meters=500000.0,
            seconds=18000.0,
            summary="I-80 W",
        )
        detour_a = _make_route(
            [[-87.6298, 41.8781], [-90.6, 42.3], [-93.6250, 41.5868]],
            meters=528000.0,
            seconds=19500.0,
            summary="US-20 W",
        )
        detour_b = _make_route(
            [[-87.6298, 41.8781], [-90.6, 41.05], [-93.6250, 41.5868]],
            meters=535000.0,
            seconds=19800.0,
            summary="US-34 W",
        )
        mock_get.side_effect = [
            _mock_osrm_response([primary]),
            _http_status_error(400, {"code": "NoRoute", "message": "Impossible route"}),
            _mock_osrm_response([detour_a]),
            _mock_osrm_response([detour_b]),
        ]

        routes = fetch_routes(*self.origin, *self.dest)

        self.assertEqual(len(routes), 3)
        self.assertEqual(mock_get.call_count, 4)
        self.assertEqual(
            [r["summary"] for r in routes],
            ["I-80 W", "US-20 W", "US-34 W"],
        )

    @patch("routing.services.routing_api.httpx.get")
    def test_caps_oversized_polyline_points_while_preserving_endpoints(
        self, mock_get: MagicMock
    ) -> None:
        dense_coords = [
            [-87.6298 - (5.9952 * i / 1199), 41.8781 - (0.2913 * i / 1199)]
            for i in range(1200)
        ]
        r1 = _make_route(dense_coords, 500000.0, 18000.0, "I-80 W")
        r2 = _make_route(
            [[-87.6298, 41.8781], [-90.5, 42.4], [-93.6250, 41.5868]],
            530000.0,
            19800.0,
            "US-20 W",
        )
        r3 = _make_route(
            [[-87.6298, 41.8781], [-90.5, 40.9], [-93.6250, 41.5868]],
            545000.0,
            20400.0,
            "I-88 W",
        )
        mock_get.return_value = _mock_osrm_response([r1, r2, r3])

        routes = fetch_routes(*self.origin, *self.dest)

        capped_coords = routes[0]["geometry"]["coordinates"]
        self.assertEqual(len(capped_coords), MAX_POLYLINE_POINTS)
        self.assertEqual(capped_coords[0], dense_coords[0])
        self.assertEqual(capped_coords[-1], dense_coords[-1])
