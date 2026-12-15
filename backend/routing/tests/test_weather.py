"""Unit tests for batched Open-Meteo client, caching, units, and ETA alignment."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
from django.core.cache import cache
from django.test import SimpleTestCase

from routing.services.weather import (
    WeatherError,
    align_eta_to_hour_index,
    clamp_forecast_dates,
    fetch_hourly_forecasts,
    fetch_weather_for_checkpoints,
    round_coord,
)


def _hourly_block(
    times: list[str],
    wind: list[float | None],
    rain: list[float | None],
    showers: list[float | None],
    snowfall: list[float | None],
    snow_unit: str = "inch",
) -> dict:
    return {
        "hourly_units": {
            "time": "iso8601",
            "wind_speed_10m": "mp/h",
            "rain": "inch",
            "showers": "inch",
            "snowfall": snow_unit,
        },
        "hourly": {
            "time": times,
            "wind_speed_10m": wind,
            "rain": rain,
            "showers": showers,
            "snowfall": snowfall,
        },
    }


def _mock_response(payload: dict | list) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = payload
    return resp


class WeatherServiceTests(SimpleTestCase):
    """Verify Open-Meteo batching, rounding, caching, units, and ETA alignment."""

    def setUp(self) -> None:
        cache.clear()
        self.base_time = datetime(2026, 12, 15, 14, 0, 0, tzinfo=timezone.utc)

    def test_round_coord_normalizes_negative_zero(self) -> None:
        self.assertEqual(round_coord(41.8781, -87.6298), (41.88, -87.63))
        lat, lon = round_coord(-0.001, 0.004)
        self.assertEqual((lat, lon), (0.0, 0.0))
        self.assertEqual(f"{lat:.2f}", "0.00")

    def test_clamp_forecast_dates_respects_today_and_15_day_window(self) -> None:
        today = date(2026, 12, 15)
        past = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        far_future = datetime(2027, 1, 10, 12, 0, tzinfo=timezone.utc)
        start, end = clamp_forecast_dates(past, far_future, today_utc=today)
        self.assertEqual(start, date(2026, 12, 15))
        self.assertEqual(end, date(2026, 12, 30))

        # Verify :45 rounds up across midnight so end_date includes next UTC day.
        late = datetime(2026, 12, 15, 23, 45, tzinfo=timezone.utc)
        start2, end2 = clamp_forecast_dates(
            datetime(2026, 12, 15, 22, 0, tzinfo=timezone.utc),
            late,
            today_utc=today,
        )
        self.assertEqual(start2, date(2026, 12, 15))
        self.assertEqual(end2, date(2026, 12, 16))

    def test_align_eta_to_hour_index_rounding_and_clamping(self) -> None:
        times = [
            "2026-12-15T14:00",
            "2026-12-15T15:00",
            "2026-12-15T16:00",
        ]
        # Before window -> index 0
        self.assertEqual(
            align_eta_to_hour_index(
                datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc), times
            ),
            0,
        )
        # 14:29 -> rounds down to 14:00 (0)
        self.assertEqual(
            align_eta_to_hour_index(
                datetime(2026, 12, 15, 14, 29, tzinfo=timezone.utc), times
            ),
            0,
        )
        # 14:30 -> rounds up to 15:00 (1)
        self.assertEqual(
            align_eta_to_hour_index(
                datetime(2026, 12, 15, 14, 30, tzinfo=timezone.utc), times
            ),
            1,
        )
        # After window -> last index
        self.assertEqual(
            align_eta_to_hour_index(
                datetime(2026, 12, 15, 22, 0, tzinfo=timezone.utc), times
            ),
            2,
        )

    @patch("routing.services.weather.httpx.get")
    def test_single_location_dict_and_unit_conversions(
        self, mock_get: MagicMock
    ) -> None:
        # 1 unique coordinate -> Open-Meteo returns a dict (not a list), and snowfall in cm.
        mock_get.return_value = _mock_response(
            _hourly_block(
                times=["2026-12-15T14:00", "2026-12-15T15:00"],
                wind=[22.5, 38.0],
                rain=[0.10, None],
                showers=[0.15, 0.25],
                snowfall=[2.54, 5.08],
                snow_unit="cm",
            )
        )
        checkpoints = [
            {
                "index": 0,
                "lat": 41.8781,
                "lon": -87.6298,
                "distance_from_start_miles": 0.0,
                "segment_miles": 10.0,
                "eta": datetime(2026, 12, 15, 14, 15, tzinfo=timezone.utc),
            },
            {
                "index": 1,
                "lat": 41.8811,  # Rounds to same (41.88, -87.63)!
                "lon": -87.6320,
                "distance_from_start_miles": 10.0,
                "segment_miles": 10.0,
                "eta": datetime(2026, 12, 15, 14, 45, tzinfo=timezone.utc),
            },
        ]

        samples = fetch_weather_for_checkpoints(checkpoints)

        self.assertEqual(mock_get.call_count, 1)
        params = mock_get.call_args.kwargs["params"]
        self.assertEqual(params["latitude"], "41.88")
        self.assertEqual(params["longitude"], "-87.63")
        self.assertEqual(params["wind_speed_unit"], "mph")
        self.assertEqual(params["precipitation_unit"], "inch")
        self.assertEqual(params["timezone"], "UTC")

        self.assertEqual(len(samples), 2)
        self.assertAlmostEqual(samples[0]["wind_mph"], 22.5)
        self.assertAlmostEqual(samples[0]["rain_in_hr"], 0.25)  # rain 0.10 + showers 0.15
        self.assertAlmostEqual(samples[0]["snow_in_hr"], 1.0)  # 2.54 cm -> 1.0 in
        self.assertEqual(samples[0]["source"], "open-meteo")

        self.assertAlmostEqual(samples[1]["wind_mph"], 38.0)
        self.assertAlmostEqual(samples[1]["rain_in_hr"], 0.25)  # None + 0.25
        self.assertAlmostEqual(samples[1]["snow_in_hr"], 2.0)  # 5.08 cm -> 2.0 in

        # Second call hits LocMemCache without any new HTTP call.
        cached_samples = fetch_weather_for_checkpoints(checkpoints)
        self.assertEqual(cached_samples, samples)
        self.assertEqual(mock_get.call_count, 1)

    @patch("routing.services.weather.httpx.get")
    def test_chunks_coordinates_into_batches_of_at_most_50(
        self, mock_get: MagicMock
    ) -> None:
        # 120 unique rounded coordinates -> batches of 50, 50, and 20.
        coords = [(40.0 + i * 0.05, -90.0 - i * 0.05) for i in range(120)]

        def build_batch_resp(url: str, **kwargs):
            lat_count = len(kwargs["params"]["latitude"].split(","))
            if lat_count == 1:
                return _mock_response(
                    _hourly_block(["2026-12-15T14:00"], [10.0], [0.0], [0.0], [0.0])
                )
            return _mock_response(
                [
                    _hourly_block(["2026-12-15T14:00"], [10.0 + j], [0.0], [0.0], [0.0])
                    for j in range(lat_count)
                ]
            )

        mock_get.side_effect = build_batch_resp

        forecasts = fetch_hourly_forecasts(
            coords,
            start_time=self.base_time,
            end_time=self.base_time + timedelta(hours=2),
        )

        self.assertEqual(len(forecasts), 120)
        self.assertEqual(mock_get.call_count, 3)
        batch_sizes = [
            len(call.kwargs["params"]["latitude"].split(","))
            for call in mock_get.call_args_list
        ]
        self.assertEqual(batch_sizes, [50, 50, 20])

        # Calling again for 10 of those + 1 new coordinate only requests the 1 cache miss.
        extra_coords = coords[:10] + [(35.12, -80.44)]
        forecasts2 = fetch_hourly_forecasts(
            extra_coords,
            start_time=self.base_time,
            end_time=self.base_time + timedelta(hours=2),
        )
        self.assertEqual(len(forecasts2), 11)
        self.assertEqual(mock_get.call_count, 4)
        self.assertEqual(
            mock_get.call_args_list[3].kwargs["params"]["latitude"], "35.12"
        )

    @patch("routing.services.weather.httpx.get")
    def test_timeout_or_error_raises_weather_error(self, mock_get: MagicMock) -> None:
        mock_get.side_effect = httpx.ReadTimeout("Open-Meteo timed out")
        with self.assertRaises(WeatherError):
            fetch_hourly_forecasts(
                [(41.88, -87.63)],
                start_time=self.base_time,
                end_time=self.base_time,
            )

        mock_get.side_effect = None
        mock_get.return_value = _mock_response(
            {"error": True, "reason": "Invalid date range"}
        )
        with self.assertRaises(WeatherError):
            fetch_hourly_forecasts(
                [(41.89, -87.63)],
                start_time=self.base_time,
                end_time=self.base_time,
            )
