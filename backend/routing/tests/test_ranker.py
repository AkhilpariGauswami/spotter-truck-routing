"""Unit tests for route risk aggregation, ranking hierarchy, and No Travel safety."""

from django.test import SimpleTestCase

from routing.services import risk_engine
from routing.services.ranker import get_ranking_outcome, rank_routes, summarize_route


def _cp(
    segment_miles: float,
    wind_mph: float = 0.0,
    rain_in_hr: float = 0.0,
    snow_in_hr: float = 0.0,
    load_weight_lbs: float = 30000.0,
) -> dict:
    return {
        "segment_miles": segment_miles,
        "risk": risk_engine.assess_checkpoint_risk(
            wind_mph=wind_mph,
            rain_in_hr=rain_in_hr,
            snow_in_hr=snow_in_hr,
            load_weight_lbs=load_weight_lbs,
        ),
    }


def _route(
    route_id: str,
    duration_minutes: float,
    checkpoints: list[dict],
) -> dict:
    return {
        "route_id": route_id,
        "name": route_id,
        "summary": route_id,
        "is_detour_fallback": False,
        "distance_miles": sum(cp["segment_miles"] for cp in checkpoints),
        "duration_minutes": duration_minutes,
        "duration_seconds": duration_minutes * 60.0,
        "geometry": {"type": "LineString", "coordinates": [[-87.6, 41.8], [-89.0, 41.5]]},
        "checkpoints": checkpoints,
    }


class RankerTests(SimpleTestCase):
    """Verify summarize_route, 5-level sorting hierarchy, and No Travel handling."""

    def test_summarize_route_computes_miles_and_weighted_average(self) -> None:
        # 50 mi Low (score 1), 30 mi Moderate (score 2), 20 mi High (score 3) -> avg = 1.70
        checkpoints = [
            _cp(50.0, wind_mph=10.0),
            _cp(30.0, wind_mph=28.0),
            _cp(20.0, wind_mph=38.0),
        ]
        summary = summarize_route(checkpoints)
        self.assertEqual(
            summary["miles_by_risk"],
            {"Low": 50.0, "Moderate": 30.0, "High": 20.0, "Severe": 0.0, "No Travel": 0.0},
        )
        self.assertEqual(summary["max_risk_level"], "High")
        self.assertEqual(summary["max_level"], "High")
        self.assertEqual(summary["max_score"], 3)
        self.assertAlmostEqual(summary["average_risk_score"], 1.70, places=2)
        self.assertFalse(summary["has_no_travel"])

    def test_ranking_hierarchy_prioritizes_no_travel_then_severe_then_high_then_avg_then_duration(
        self,
    ) -> None:
        # Route A: fast, low avg, but has 10 mi of No Travel -> must rank LAST.
        route_a = _route(
            "route_1",
            duration_minutes=90.0,
            checkpoints=[_cp(90.0, wind_mph=5.0), _cp(10.0, wind_mph=60.0)],
        )
        # Route B: 0 No Travel, 20 mi Severe -> ranks 3rd.
        route_b = _route(
            "route_2",
            duration_minutes=100.0,
            checkpoints=[_cp(80.0, wind_mph=5.0), _cp(20.0, wind_mph=48.0)],
        )
        # Route C: 0 No Travel, 0 Severe, 30 mi High -> ranks 2nd.
        route_c = _route(
            "route_3",
            duration_minutes=110.0,
            checkpoints=[_cp(70.0, wind_mph=5.0), _cp(30.0, wind_mph=38.0)],
        )
        # Route D: 0 No Travel, 0 Severe, 10 mi High -> ranks 1st.
        route_d = _route(
            "route_4",
            duration_minutes=140.0,
            checkpoints=[_cp(90.0, wind_mph=5.0), _cp(10.0, wind_mph=38.0)],
        )

        ranked = rank_routes([route_a, route_b, route_c, route_d])
        self.assertEqual(
            [r["route_id"] for r in ranked],
            ["route_4", "route_3", "route_2", "route_1"],
        )

        outcome = get_ranking_outcome(ranked)
        self.assertFalse(outcome["all_routes_unsafe"])
        self.assertEqual(outcome["recommended_route_id"], "route_4")
        self.assertTrue(ranked[0]["risk_summary"]["is_recommended"])
        self.assertIn("High risk miles", ranked[0]["risk_summary"]["recommendation_reason"])
        self.assertFalse(ranked[1]["risk_summary"]["is_recommended"])
        self.assertFalse(ranked[3]["risk_summary"]["is_recommended"])
        self.assertIn("No Travel", ranked[3]["risk_summary"]["recommendation_reason"])

    def test_tiebreakers_average_risk_score_then_duration(self) -> None:
        # All routes have 0 No Travel, 0 Severe, 0 High.
        # r1: higher avg score (1.50), faster
        r1 = _route(
            "route_1",
            duration_minutes=100.0,
            checkpoints=[_cp(50.0, wind_mph=10.0), _cp(50.0, wind_mph=28.0)],
        )
        # r2: lower avg score (1.20), slower than r3
        r2 = _route(
            "route_2",
            duration_minutes=130.0,
            checkpoints=[_cp(80.0, wind_mph=10.0), _cp(20.0, wind_mph=28.0)],
        )
        # r3: same avg score (1.20) as r2, faster than r2 -> must win!
        r3 = _route(
            "route_3",
            duration_minutes=115.0,
            checkpoints=[_cp(80.0, wind_mph=10.0), _cp(20.0, wind_mph=28.0)],
        )

        ranked = rank_routes([r1, r2, r3])
        self.assertEqual([r["route_id"] for r in ranked], ["route_3", "route_2", "route_1"])
        self.assertTrue(ranked[0]["risk_summary"]["is_recommended"])
        self.assertIn("Fastest", ranked[0]["risk_summary"]["recommendation_reason"])
        self.assertIn("slower travel time", ranked[1]["risk_summary"]["recommendation_reason"])
        self.assertIn("higher average", ranked[2]["risk_summary"]["recommendation_reason"])

    def test_all_routes_unsafe_marks_none_recommended(self) -> None:
        r1 = _route(
            "route_1",
            duration_minutes=100.0,
            checkpoints=[_cp(50.0, wind_mph=10.0), _cp(50.0, wind_mph=60.0)],
        )
        r2 = _route(
            "route_2",
            duration_minutes=120.0,
            checkpoints=[_cp(80.0, wind_mph=10.0), _cp(25.0, snow_in_hr=3.5)],
        )

        ranked = rank_routes([r1, r2])
        outcome = get_ranking_outcome(ranked)

        self.assertTrue(outcome["all_routes_unsafe"])
        self.assertIsNone(outcome["recommended_route_id"])
        # Sorted fewest No Travel miles first (25.0 < 50.0), yet none recommended.
        self.assertEqual([r["route_id"] for r in ranked], ["route_2", "route_1"])
        for route in ranked:
            summary = route["risk_summary"]
            self.assertTrue(summary["has_no_travel"])
            self.assertFalse(summary["is_recommended"])
            self.assertFalse(summary["recommended"])
            self.assertIn("Unsafe:", summary["recommendation_reason"])
            self.assertIn("delay departure", summary["recommendation_reason"])
