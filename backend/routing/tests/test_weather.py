"""Unit tests for batched Open-Meteo client, api.met.no fallback, retries, caching, and units."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import httpx
from django.core.cache import cache
from django.test import SimpleTestCase

from routing.services.weather import (
    CACHE_TTL_SECONDS,
    INTER_BATCH_DELAY_SECONDS,
    MET_NO_URL,
    MET_NO_WIND_MS_TO_MPH,
    MM_PER_INCH,
    OPEN_METEO_URL,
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


def _met_no_payload(entries: list[tuple[str, float, float, float | None]]) -> dict:
    """Build an api.met.no locationforecast/2.0/compact JSON payload.

    Each tuple is (iso_time, wind_ms, air_temp_c, precip_mm_1h).
    """
    timeseries = []
    for ts, wind_ms, temp_c, precip_mm in entries:
        data: dict = {
            "instant": {
                "details": {
                    "air_temperature": temp_c,
                    "wind_speed": wind_ms,
                }
            }
        }
        if precip_mm is not None:
            data["next_1_hours"] = {
                "summary": {"symbol_code": "rain"},
                "details": {"precipitation_amount": precip_mm},
            }
        timeseries.append({"time": ts, "data": data})
    return {
        "type": "Feature",
        "properties": {"timeseries": timeseries},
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
    url: str = OPEN_METEO_URL,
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
    """Verify Open-Meteo batching, 1-decimal rounding, met.no failover, caching, and units."""

    def setUp(self) -> None:
        cache.clear()
        self.base_time = datetime(2026, 12, 15, 14, 0, 0, tzinfo=timezone.utc)

    def test_round_coord_normalizes_to_one_decimal_and_no_negative_zero(self) -> None:
        self.assertEqual(round_coord(41.8781, -87.6298), (41.9, -87.6))
        lat, lon = round_coord(-0.001, 0.004)
        self.assertEqual((lat, lon), (0.0, 0.0))
        self.assertEqual(f"{lat:.1f}", "0.0")
        self.assertEqual(CACHE_TTL_SECONDS, 7200)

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
        # 1 unique coordinate (1-decimal rounding) -> Open-Meteo returns a dict, snowfall in cm.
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
                "lat": 41.9111,  # Rounds to same (41.9, -87.6)!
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
        self.assertEqual(params["latitude"], "41.9")
        self.assertEqual(params["longitude"], "-87.6")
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
    def test_chunks_coordinates_into_batches_of_at_most_100_with_pause(
        self, mock_client_cls: MagicMock, mock_sleep: MagicMock
    ) -> None:
        # 220 unique 1-decimal coordinates -> batches of 100, 100, and 20.
        coords = [
            (30.0 + (i // 20) * 0.2, -100.0 + (i % 20) * 0.2) for i in range(220)
        ]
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

        self.assertEqual(len(forecasts), 220)
        self.assertEqual(mock_client_cls.call_count, 1)
        self.assertEqual(mock_get.call_count, 3)
        batch_sizes = [
            len(call.kwargs["params"]["latitude"].split(","))
            for call in mock_get.call_args_list
        ]
        self.assertEqual(batch_sizes, [100, 100, 20])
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
            mock_get.call_args_list[3].kwargs["params"]["latitude"], "35.1"
        )
        # Single batch -> no inter-batch sleep added.
        self.assertEqual(mock_sleep.call_count, 2)

    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    def test_retries_with_exponential_backoff_on_429_minutely_and_503_per_chunk(
        self, mock_client_cls: MagicMock, mock_sleep: MagicMock
    ) -> None:
        coords = [(30.0 + (i // 20) * 0.2, -100.0 + (i % 20) * 0.2) for i in range(110)]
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
            make_batch(100),
            httpx.ReadTimeout("Chunk 2 timeout"),
            make_batch(10),
        ]

        forecasts = fetch_hourly_forecasts(
            coords,
            start_time=self.base_time,
            end_time=self.base_time,
        )

        self.assertEqual(len(forecasts), 110)
        self.assertEqual(mock_get.call_count, 5)
        self.assertEqual(
            [call.args[0] for call in mock_sleep.call_args_list],
            [0.5, 1.0, INTER_BATCH_DELAY_SECONDS, 0.5],
        )

    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    def test_open_meteo_429_daily_limit_fails_over_immediately_to_met_no_with_conversions(
        self, mock_client_cls: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_get = _client_get_mock(mock_client_cls)

        def dispatch(url: str, **kwargs):
            if url == OPEN_METEO_URL:
                raise _http_status_error(
                    429,
                    {
                        "error": True,
                        "reason": "Daily API request limit exceeded. Please try again tomorrow.",
                    },
                )
            if url == MET_NO_URL:
                self.assertIn("User-Agent", kwargs["headers"])
                self.assertEqual(kwargs["headers"]["User-Agent"], USER_AGENT)
                return _mock_response(
                    _met_no_payload(
                        [
                            ("2026-12-15T14:00:00Z", 10.0, 5.5, 25.4),   # >0C -> rain 1.0 in/hr
                            ("2026-12-15T15:00:00Z", 20.0, 0.0, 12.7),   # ==0C -> snow 0.5 in/hr
                            ("2026-12-15T16:00:00Z", 15.0, -4.0, 50.8),  # <0C -> snow 2.0 in/hr
                        ]
                    )
                )
            raise AssertionError(f"Unexpected URL: {url}")

        mock_get.side_effect = dispatch

        checkpoints = [
            {
                "index": 0,
                "lat": 41.8781,
                "lon": -87.6298,
                "distance_from_start_miles": 0.0,
                "segment_miles": 10.0,
                "eta": datetime(2026, 12, 15, 14, 10, tzinfo=timezone.utc),
            },
            {
                "index": 1,
                "lat": 41.8990,  # Same 1-decimal cell (41.9, -87.6)
                "lon": -87.6100,
                "distance_from_start_miles": 10.0,
                "segment_miles": 10.0,
                "eta": datetime(2026, 12, 15, 15, 5, tzinfo=timezone.utc),
            },
            {
                "index": 2,
                "lat": 41.9200,  # Same 1-decimal cell (41.9, -87.6)
                "lon": -87.6400,
                "distance_from_start_miles": 20.0,
                "segment_miles": 10.0,
                "eta": datetime(2026, 12, 15, 16, 15, tzinfo=timezone.utc),
            },
        ]

        samples = fetch_weather_for_checkpoints(checkpoints)

        # Immediate failover: Open-Meteo hit ONCE (0 retries/sleeps), then 1 met.no request.
        mock_sleep.assert_not_called()
        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(mock_get.call_args_list[0].args[0], OPEN_METEO_URL)
        self.assertEqual(mock_get.call_args_list[1].args[0], MET_NO_URL)
        self.assertEqual(
            mock_get.call_args_list[1].kwargs["params"],
            {"lat": "41.9", "lon": "-87.6"},
        )

        self.assertEqual(len(samples), 3)
        self.assertAlmostEqual(
            samples[0]["wind_mph"], round(10.0 * MET_NO_WIND_MS_TO_MPH, 4)
        )
        self.assertAlmostEqual(samples[0]["rain_in_hr"], round(25.4 / MM_PER_INCH, 4))
        self.assertAlmostEqual(samples[0]["snow_in_hr"], 0.0)
        self.assertEqual(samples[0]["source"], "met.no")

        # 0.0 C classifies precipitation as snow, not rain.
        self.assertAlmostEqual(
            samples[1]["wind_mph"], round(20.0 * MET_NO_WIND_MS_TO_MPH, 4)
        )
        self.assertAlmostEqual(samples[1]["rain_in_hr"], 0.0)
        self.assertAlmostEqual(samples[1]["snow_in_hr"], round(12.7 / MM_PER_INCH, 4))
        self.assertEqual(samples[1]["source"], "met.no")

        # Sub-zero C classifies precipitation as snow.
        self.assertAlmostEqual(
            samples[2]["wind_mph"], round(15.0 * MET_NO_WIND_MS_TO_MPH, 4)
        )
        self.assertAlmostEqual(samples[2]["rain_in_hr"], 0.0)
        self.assertAlmostEqual(samples[2]["snow_in_hr"], round(50.8 / MM_PER_INCH, 4))
        self.assertEqual(samples[2]["source"], "met.no")

        # Subsequent call is served from LocMemCache without HTTP calls and retains source.
        cached_samples = fetch_weather_for_checkpoints(checkpoints)
        self.assertEqual(cached_samples, samples)
        self.assertEqual(mock_get.call_count, 2)

    @patch("routing.services.weather.ThreadPoolExecutor", wraps=ThreadPoolExecutor)
    @patch("routing.services.weather.cache.set", wraps=cache.set)
    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    def test_met_no_fallback_fetches_concurrently_and_caches_for_two_hours(
        self,
        mock_client_cls: MagicMock,
        mock_sleep: MagicMock,
        mock_cache_set: MagicMock,
        mock_executor_cls: MagicMock,
    ) -> None:
        mock_get = _client_get_mock(mock_client_cls)
        coords = [(40.0 + i * 0.2, -90.0 - i * 0.2) for i in range(10)]

        def dispatch(url: str, **kwargs):
            if url == OPEN_METEO_URL:
                raise _http_status_error(
                    429,
                    {"error": True, "reason": "Daily API request limit exceeded"},
                )
            if url == MET_NO_URL:
                lat_val = float(kwargs["params"]["lat"])
                return _mock_response(
                    _met_no_payload([("2026-12-15T14:00:00Z", lat_val - 30.0, 4.0, 0.0)])
                )
            raise AssertionError(f"Unexpected URL: {url}")

        mock_get.side_effect = dispatch

        forecasts = fetch_hourly_forecasts(
            coords,
            start_time=self.base_time,
            end_time=self.base_time,
        )

        mock_sleep.assert_not_called()
        mock_executor_cls.assert_called_once_with(max_workers=8)
        self.assertEqual(len(forecasts), 10)
        # 1 failed Open-Meteo batch call + 10 concurrent api.met.no coordinate calls.
        self.assertEqual(mock_get.call_count, 11)
        # Verify cached with 2-hour (7200s) TTL.
        timeouts = {call.kwargs["timeout"] for call in mock_cache_set.call_args_list}
        self.assertEqual(timeouts, {7200})

        # Second lookup hits LocMemCache instantaneously.
        forecasts_cached = fetch_hourly_forecasts(
            coords,
            start_time=self.base_time,
            end_time=self.base_time,
        )
        self.assertEqual(forecasts_cached, forecasts)
        self.assertEqual(mock_get.call_count, 11)

    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    def test_open_meteo_503_exhaustion_fails_over_to_met_no(
        self, mock_client_cls: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_get = _client_get_mock(mock_client_cls)

        def dispatch(url: str, **kwargs):
            if url == OPEN_METEO_URL:
                raise _http_status_error(503)
            if url == MET_NO_URL:
                return _mock_response(
                    _met_no_payload([("2026-12-15T14:00:00Z", 5.0, 10.0, 0.0)])
                )
            raise AssertionError(f"Unexpected URL: {url}")

        mock_get.side_effect = dispatch

        forecasts = fetch_hourly_forecasts(
            [(41.9, -87.6)],
            start_time=self.base_time,
            end_time=self.base_time,
        )

        self.assertIn((41.9, -87.6), forecasts)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], [0.5, 1.0])
        self.assertEqual(mock_get.call_count, 4)  # 3 Open-Meteo attempts + 1 met.no

    @patch("routing.services.weather.time.sleep")
    @patch("routing.services.weather.httpx.Client")
    def test_timeout_or_error_raises_weather_error_when_both_providers_fail(
        self, mock_client_cls: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_get = _client_get_mock(mock_client_cls)
        mock_get.side_effect = httpx.ReadTimeout("Open-Meteo timed out")
        with self.assertRaises(WeatherError) as timeout_ctx:
            fetch_hourly_forecasts(
                [(41.9, -87.6)],
                start_time=self.base_time,
                end_time=self.base_time,
            )
        # 3 Open-Meteo attempts + 2 api.met.no attempts
        self.assertEqual(mock_get.call_count, 5)
        self.assertEqual(
            [call.args[0] for call in mock_sleep.call_args_list],
            [0.5, 1.0, 0.5],
        )
        self.assertIn("ReadTimeout", str(timeout_ctx.exception))
        self.assertIn("15.0s", str(timeout_ctx.exception))
        self.assertIn("api.met.no", str(timeout_ctx.exception))

        mock_get.reset_mock()
        mock_sleep.reset_mock()
        mock_get.side_effect = _http_status_error(
            429, {"error": True, "reason": "Hourly API request limit exceeded"}
        )
        with self.assertRaises(WeatherError) as rate_ctx:
            fetch_hourly_forecasts(
                [(42.1, -87.6)],
                start_time=self.base_time,
                end_time=self.base_time,
            )
        self.assertEqual(mock_get.call_count, 5)
        self.assertIn("429", str(rate_ctx.exception))
        self.assertIn("Too Many Requests", str(rate_ctx.exception))
        self.assertIn("Hourly API request limit exceeded", str(rate_ctx.exception))

        # Non-retryable 400 fails Open-Meteo without retries, then tries met.no fallback.
        mock_get.reset_mock()
        mock_sleep.reset_mock()
        mock_get.side_effect = _http_status_error(
            400, {"error": True, "reason": "Parameter out of range"}
        )
        with self.assertRaises(WeatherError) as bad_ctx:
            fetch_hourly_forecasts(
                [(42.3, -87.6)],
                start_time=self.base_time,
                end_time=self.base_time,
            )
        self.assertEqual(mock_get.call_count, 2)  # 1 Open-Meteo 400 + 1 met.no 400
        mock_sleep.assert_not_called()
        self.assertIn("400", str(bad_ctx.exception))
        self.assertIn("Parameter out of range", str(bad_ctx.exception))

        # Open-Meteo API error payload + invalid met.no payload raises WeatherError.
        mock_get.side_effect = None
        mock_get.return_value = _mock_response(
            {"error": True, "reason": "Invalid date range"}
        )
        with self.assertRaises(WeatherError) as api_ctx:
            fetch_hourly_forecasts(
                [(42.5, -87.6)],
                start_time=self.base_time,
                end_time=self.base_time,
            )
        self.assertIn("Invalid date range", str(api_ctx.exception))
