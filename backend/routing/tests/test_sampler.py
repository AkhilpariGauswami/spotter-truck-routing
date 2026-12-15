"""Unit tests for Haversine route checkpoint sampling."""

from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from routing.services.sampler import haversine_miles, sample_route_checkpoints


class SamplerTests(SimpleTestCase):
    """Verify 10/25/50-mile checkpoint sampling, monotonicity, and segment sums."""

    def setUp(self) -> None:
        # Three-point corridor (~135 miles across Illinois) in GeoJSON [lon, lat] order.
        self.coords = [
            [-87.6298, 41.8781],  # Chicago
            [-88.9937, 40.4842],  # Bloomington
            [-89.6501, 39.7817],  # Springfield
        ]
        self.total_distance = (
            haversine_miles(41.8781, -87.6298, 40.4842, -88.9937)
            + haversine_miles(40.4842, -88.9937, 39.7817, -89.6501)
        )
        self.total_duration = 7200.0  # 2 hours
        self.departure = datetime(2026, 12, 15, 14, 0, 0, tzinfo=timezone.utc)

    def test_sampling_at_10_25_and_50_mile_intervals(self) -> None:
        for interval in (10, 25, 50):
            with self.subTest(interval=interval):
                checkpoints = sample_route_checkpoints(
                    coordinates=self.coords,
                    total_distance_miles=self.total_distance,
                    total_duration_seconds=self.total_duration,
                    departure_time=self.departure,
                    sample_interval_miles=interval,
                )

                self.assertGreaterEqual(len(checkpoints), 2)

                # Start and destination endpoints must be preserved exactly.
                first = checkpoints[0]
                last = checkpoints[-1]
                self.assertAlmostEqual(first["lat"], 41.8781, places=6)
                self.assertAlmostEqual(first["lon"], -87.6298, places=6)
                self.assertAlmostEqual(first["distance_from_start_miles"], 0.0, places=6)
                self.assertEqual(first["eta"], self.departure)

                self.assertAlmostEqual(last["lat"], 39.7817, places=6)
                self.assertAlmostEqual(last["lon"], -89.6501, places=6)
                self.assertAlmostEqual(
                    last["distance_from_start_miles"],
                    self.total_distance,
                    places=6,
                )
                self.assertEqual(
                    last["eta"],
                    self.departure + timedelta(seconds=self.total_duration),
                )

                # Distances and ETAs must increase strictly monotonically.
                for idx in range(1, len(checkpoints)):
                    self.assertGreater(
                        checkpoints[idx]["distance_from_start_miles"],
                        checkpoints[idx - 1]["distance_from_start_miles"],
                    )
                    self.assertGreater(
                        checkpoints[idx]["eta"],
                        checkpoints[idx - 1]["eta"],
                    )

                # Interior intervals match requested step.
                for idx in range(len(checkpoints) - 1):
                    self.assertAlmostEqual(
                        checkpoints[idx]["distance_from_start_miles"],
                        idx * interval,
                        places=6,
                    )

                # Sum of segment_miles matches total_distance within 0.1 mi.
                total_seg_miles = sum(cp["segment_miles"] for cp in checkpoints)
                self.assertAlmostEqual(total_seg_miles, self.total_distance, delta=0.1)
                self.assertAlmostEqual(total_seg_miles, self.total_distance, places=6)

    def test_non_utc_timezone_converted_to_utc(self) -> None:
        est = timezone(timedelta(hours=-5))
        local_dep = datetime(2026, 12, 15, 9, 0, 0, tzinfo=est)
        checkpoints = sample_route_checkpoints(
            coordinates=self.coords,
            total_distance_miles=self.total_distance,
            total_duration_seconds=3600.0,
            departure_time=local_dep,
            sample_interval_miles=50,
        )
        self.assertEqual(checkpoints[0]["eta"].tzinfo, timezone.utc)
        self.assertEqual(
            checkpoints[0]["eta"],
            datetime(2026, 12, 15, 14, 0, 0, tzinfo=timezone.utc),
        )

    def test_invalid_interval_or_naive_datetime_raises(self) -> None:
        with self.assertRaises(ValueError):
            sample_route_checkpoints(
                coordinates=self.coords,
                total_distance_miles=self.total_distance,
                total_duration_seconds=3600.0,
                departure_time=self.departure,
                sample_interval_miles=15,
            )

        naive = datetime(2026, 12, 15, 14, 0, 0)
        with self.assertRaises(ValueError):
            sample_route_checkpoints(
                coordinates=self.coords,
                total_distance_miles=self.total_distance,
                total_duration_seconds=3600.0,
                departure_time=naive,
                sample_interval_miles=25,
            )

    def test_zero_distance_route_returns_single_checkpoint(self) -> None:
        checkpoints = sample_route_checkpoints(
            coordinates=[[-87.6298, 41.8781], [-87.6298, 41.8781]],
            total_distance_miles=0.0,
            total_duration_seconds=0.0,
            departure_time=self.departure,
            sample_interval_miles=25,
        )
        self.assertEqual(len(checkpoints), 1)
        self.assertEqual(checkpoints[0]["segment_miles"], 0.0)
        self.assertEqual(checkpoints[0]["eta"], self.departure)
