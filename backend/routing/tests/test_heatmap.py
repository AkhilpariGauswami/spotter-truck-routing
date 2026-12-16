"""Unit tests for 0-48h 6x6 corridor weather-risk heatmap generation."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import SimpleTestCase

from routing.services.heatmap import (
    GRID_SIZE,
    HEATMAP_HOURS,
    build_corridor_heatmap,
    compute_padded_bounds,
    generate_grid_points,
)


def _mock_open_meteo_for_48h(wind_val: float = 12.4) -> MagicMock:
    base = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc)
    times = [
        (base + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M")
        for h in range(HEATMAP_HOURS)
    ]

    def responder(url: str, **kwargs):
        lat_count = len(kwargs["params"]["latitude"].split(","))
        items = [
            {
                "hourly_units": {"snowfall": "inch"},
                "hourly": {
                    "time": times,
                    "wind_speed_10m": [wind_val] * HEATMAP_HOURS,
                    "rain": [0.0] * HEATMAP_HOURS,
                    "showers": [0.0] * HEATMAP_HOURS,
                    "snowfall": [0.0] * HEATMAP_HOURS,
                },
            }
            for _ in range(lat_count)
        ]
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = items[0] if lat_count == 1 else items
        return resp

    return responder


class HeatmapTests(SimpleTestCase):
    """Verify bounding box padding, 6x6 grid, single batch call, and 48h structure."""

    def setUp(self) -> None:
        cache.clear()
        self.departure = datetime(2026, 12, 15, 14, 25, 0, tzinfo=timezone.utc)

    def test_padding_uses_minimum_0_35_or_10_percent_span(self) -> None:
        # Short corridor: span = 0.2 deg -> 10% = 0.02 < 0.35 -> uses 0.35 deg padding.
        short_routes = [
            {"geometry": {"coordinates": [[-88.0, 41.0], [-87.8, 41.2]]}}
        ]
        min_lat, max_lat, min_lon, max_lon = compute_padded_bounds(short_routes)
        self.assertAlmostEqual(min_lat, 40.65, places=6)
        self.assertAlmostEqual(max_lat, 41.55, places=6)
        self.assertAlmostEqual(min_lon, -88.35, places=6)
        self.assertAlmostEqual(max_lon, -87.45, places=6)

        # Long corridor: span = 10.0 deg -> 10% = 1.0 > 0.35 -> uses 1.0 deg padding.
        long_routes = [
            {"geometry": {"coordinates": [[-95.0, 35.0], [-85.0, 45.0]]}}
        ]
        min_lat2, max_lat2, min_lon2, max_lon2 = compute_padded_bounds(long_routes)
        self.assertAlmostEqual(min_lat2, 34.0, places=6)
        self.assertAlmostEqual(max_lat2, 46.0, places=6)
        self.assertAlmostEqual(min_lon2, -96.0, places=6)
        self.assertAlmostEqual(max_lon2, -84.0, places=6)

        grid = generate_grid_points((min_lat2, max_lat2, min_lon2, max_lon2))
        self.assertEqual(len(grid), GRID_SIZE * GRID_SIZE)
        self.assertEqual(grid[0], (34.0, -96.0))
        self.assertEqual(grid[-1], (46.0, -84.0))

    @patch("routing.services.weather.httpx.Client")
    def test_build_corridor_heatmap_single_batch_48_hours_and_load_escalation(
        self, mock_client_cls: MagicMock
    ) -> None:
        # 40 mph wind is High for 30,000 lbs, escalated to Severe for 45,000 lbs.
        mock_get = mock_client_cls.return_value.__enter__.return_value.get
        mock_get.side_effect = _mock_open_meteo_for_48h(wind_val=40.0)
        routes = [
            {
                "geometry": {
                    "coordinates": [[-95.0, 40.0], [-93.0, 41.0], [-91.0, 40.5]]
                }
            },
            {
                "geometry": {
                    "coordinates": [[-95.0, 40.0], [-93.0, 39.5], [-91.0, 40.5]]
                }
            },
        ]

        heatmap_light = build_corridor_heatmap(
            routes=routes,
            departure_time=self.departure,
            load_weight_lbs=30000.0,
        )

        # Single batched Open-Meteo call for all 36 grid points using timeout=15.0!
        self.assertEqual(mock_client_cls.call_args.kwargs["timeout"], 15.0)
        self.assertEqual(mock_get.call_count, 1)
        self.assertEqual(
            len(mock_get.call_args.kwargs["params"]["latitude"].split(",")),
            36,
        )

        self.assertEqual(heatmap_light["base_time"], "2026-12-15T14:00:00Z")
        self.assertEqual(len(heatmap_light["hours"]), 48)
        self.assertEqual(heatmap_light["hours"][0]["hour_offset"], 0)
        self.assertEqual(heatmap_light["hours"][0]["timestamp"], "2026-12-15T14:00:00Z")
        self.assertEqual(heatmap_light["hours"][47]["hour_offset"], 47)
        self.assertEqual(heatmap_light["hours"][47]["timestamp"], "2026-12-17T13:00:00Z")

        first_point = heatmap_light["hours"][0]["points"][0]
        self.assertEqual(len(heatmap_light["hours"][0]["points"]), 36)
        self.assertEqual(first_point["risk_level"], "High")
        self.assertEqual(first_point["risk_score"], 3)
        self.assertAlmostEqual(first_point["wind_mph"], 40.0)
        self.assertAlmostEqual(first_point["rain_in_hr"], 0.0)
        self.assertAlmostEqual(first_point["snow_in_hr"], 0.0)

        # Heavy load uses cached forecast (still 1 HTTP call total) and escalates to Severe.
        heatmap_heavy = build_corridor_heatmap(
            routes=routes,
            departure_time=self.departure,
            load_weight_lbs=45000.0,
        )
        self.assertEqual(mock_get.call_count, 1)
        heavy_point = heatmap_heavy["hours"][0]["points"][0]
        self.assertEqual(heavy_point["risk_level"], "Severe")
        self.assertEqual(heavy_point["risk_score"], 4)
