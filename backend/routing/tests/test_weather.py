"""Unit tests for batched Open-Meteo client, retries, caching, units, and ETA alignment."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
from django.core.cache import cache
from django.test import SimpleTestCase

from routing.services.weather import (
    INTER_BATCH_DELAY_SECONDS,
    TIMEOUT_SECONDS,
    USER_AGENT,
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
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = payload
    return resp


def _http_status_error(
    status_code: int,
    payload: dict | None = None,
    url: str = "https://api.open-meteo.com/v1/forecast",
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


def _client_get_mock(mock_client_cls: MagicMock) -> MagicMock:
    """Return the MagicMock representing httpx.Client().__enter__().get."""
    return mock_client_cls.return_value.__enter__.return_value.get


class WeatherServiceTests(SimpleTestCase):
    """Verify Open-Meteo batching, retries, rounding, caching, units, and ETA alignment."""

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

    @patch("routing.services.weather.httpx.Client")
    def test_single_location_dict_and_unit_conversions(
        self, mock_client_cls: MagicMock
    ) -> None:
        # 1 unique coordinate -> Open-Meteo returns a dict (not a list), and snowfall in cm.
        mock_get = _client_get_mock(mock_client_cls)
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

        self.assertEqual(mock_client_cls.call_count, 1)
        self.assertEqual(mock_client_cls.call_args.kwargs["timeout"], TIMEOUT_SECONDS)
        self.assertEqual(mock_get.call_count, 1)
        params = mock_get.call_args.kwargs["params"]
        self.assertEqual(params["latitude"], "41.88")
        self.assertEqual(params["longitude"], "-87.63")
        self.assertEqual(params["wind_speed_unit"], "mph")
        self.assertEqual(params["precipitation_unit"], "inch")
        self.assertEqual(params["timezone"], "UTC")
        self.assertEqual(mock_get.call_args.kwargs["headers"]["User-Agent"], USER_AGENT)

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

    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    def test_chunks_coordinates_into_batches_of_at_most_50_with_pause(
        self, mock_client_cls: MagicMock, mock_sleep: MagicMock
    ) -> None:
        # 120 unique rounded coordinates -> batches of 50, 50, and 20.
        coords = [(40.0 + i * 0.05, -90.0 - i * 0.05) for i in range(120)]
        mock_get = _client_get_mock(mock_client_cls)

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
        self.assertEqual(mock_client_cls.call_count, 1)
        self.assertEqual(mock_get.call_count, 3)
        batch_sizes = [
            len(call.kwargs["params"]["latitude"].split(","))
            for call in mock_get.call_args_list
        ]
        self.assertEqual(batch_sizes, [50, 50, 20])
        self.assertEqual(
            [call.args[0] for call in mock_sleep.call_args_list],
            [INTER_BATCH_DELAY_SECONDS, INTER_BATCH_DELAY_SECONDS],
        )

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
        # Single batch -> no inter-batch sleep added.
        self.assertEqual(mock_sleep.call_count, 2)

    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    def test_retries_with_exponential_backoff_on_429_and_503_per_chunk(
        self, mock_client_cls: MagicMock, mock_sleep: MagicMock
    ) -> None:
        coords = [(40.0 + i * 0.05, -90.0 - i * 0.05) for i in range(60)]
        mock_get = _client_get_mock(mock_client_cls)

        def make_batch(count: int) -> MagicMock:
            return _mock_response(
                [
                    _hourly_block(["2026-12-15T14:00"], [15.0], [0.0], [0.0], [0.0])
                    for _ in range(count)
                ]
            )

        mock_get.side_effect = [
            _http_status_error(429, {"error": True, "reason": "Minutely limit exceeded"}),
            _http_status_error(503),
            make_batch(50),
            httpx.ReadTimeout("Chunk 2 timeout"),
            make_batch(10),
        ]

        forecasts = fetch_hourly_forecasts(
            coords,
            start_time=self.base_time,
            end_time=self.base_time,
        )

        self.assertEqual(len(forecasts), 60)
        self.assertEqual(mock_get.call_count, 5)
        self.assertEqual(
            [call.args[0] for call in mock_sleep.call_args_list],
            [0.5, 1.0, INTER_BATCH_DELAY_SECONDS, 0.5],
        )

    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    def test_timeout_or_error_raises_weather_error_with_upstream_detail(
        self, mock_client_cls: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_get = _client_get_mock(mock_client_cls)
        mock_get.side_effect = httpx.ReadTimeout("Open-Meteo timed out")
        with self.assertRaises(WeatherError) as timeout_ctx:
            fetch_hourly_forecasts(
                [(41.88, -87.63)],
                start_time=self.base_time,
                end_time=self.base_time,
            )
        self.assertEqual(mock_get.call_count, 3)
        self.assertEqual(
            [call.args[0] for call in mock_sleep.call_args_list],
            [0.5, 1.0],
        )
        self.assertIn("ReadTimeout", str(timeout_ctx.exception))
        self.assertIn("15.0s", str(timeout_ctx.exception))

        mock_get.reset_mock()
        mock_sleep.reset_mock()
        mock_get.side_effect = _http_status_error(
            429, {"error": True, "reason": "Hourly API request limit exceeded"}
        )
        with self.assertRaises(WeatherError) as rate_ctx:
            fetch_hourly_forecasts(
                [(41.90, -87.63)],
                start_time=self.base_time,
                end_time=self.base_time,
            )
        self.assertEqual(mock_get.call_count, 3)
        self.assertIn("429", str(rate_ctx.exception))
        self.assertIn("Too Many Requests", str(rate_ctx.exception))
        self.assertIn("Hourly API request limit exceeded", str(rate_ctx.exception))

        # Non-retryable 400 fails immediately without retries.
        mock_get.reset_mock()
        mock_sleep.reset_mock()
        mock_get.side_effect = _http_status_error(
            400, {"error": True, "reason": "Parameter out of range"}
        )
        with self.assertRaises(WeatherError) as bad_ctx:
            fetch_hourly_forecasts(
                [(41.91, -87.63)],
                start_time=self.base_time,
                end_time=self.base_time,
            )
        self.assertEqual(mock_get.call_count, 1)
        mock_sleep.assert_not_called()
        self.assertIn("400", str(bad_ctx.exception))
        self.assertIn("Parameter out of range", str(bad_ctx.exception))

        mock_get.side_effect = None
        mock_get.return_value = _mock_response(
            {"error": True, "reason": "Invalid date range"}
        )
        with self.assertRaises(WeatherError) as api_ctx:
            fetch_hourly_forecasts(
                [(41.89, -87.63)],
                start_time=self.base_time,
                end_time=self.base_time,
            )
        self.assertIn("Invalid date range", str(api_ctx.exception))
