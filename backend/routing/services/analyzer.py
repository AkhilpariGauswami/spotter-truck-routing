"""Route analysis orchestrator with Day 2 hooks for weather batching, ranking, and heatmap."""

from datetime import datetime
from typing import Any, Callable, Sequence, TypedDict

from . import heatmap, ranker, risk_engine, routing_api, sampler, weather


class WeatherSample(TypedDict):
    """Weather observation/forecast at a single checkpoint ETA."""

    wind_mph: float
    rain_in_hr: float
    snow_in_hr: float
    source: str


WeatherProvider = Callable[
    [Sequence[sampler.RouteCheckpoint]],
    list[WeatherSample],
]
RouteRanker = Callable[[Sequence[dict[str, Any]]], list[dict[str, Any]]]
HeatmapBuilder = Callable[..., dict[str, Any]]


def stub_weather_provider(
    checkpoints: list[sampler.RouteCheckpoint],
) -> list[WeatherSample]:
    """Day 1 calm-weather stub; Day 2 replaces this with batched Open-Meteo lookups."""
    return [
        {
            "wind_mph": 0.0,
            "rain_in_hr": 0.0,
            "snow_in_hr": 0.0,
            "source": "stub",
        }
        for _ in checkpoints
    ]


def stub_route_ranker(analyzed_routes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Day 1 ranker hook preserving OSRM order while computing per-route risk summaries."""
    ranked: list[dict[str, Any]] = []
    for idx, route in enumerate(analyzed_routes, start=1):
        checkpoints = route["checkpoints"]
        total_miles = sum(cp["segment_miles"] for cp in checkpoints)
        if checkpoints:
            max_score = max(cp["risk"]["score"] for cp in checkpoints)
            max_level = risk_engine.SCORE_TO_LEVEL[max_score]
            if total_miles > 0:
                weighted_score = (
                    sum(cp["risk"]["score"] * cp["segment_miles"] for cp in checkpoints)
                    / total_miles
                )
            else:
                weighted_score = float(max_score)
        else:
            max_score = 1
            max_level = "Low"
            weighted_score = 1.0

        route_copy = dict(route)
        route_copy["risk_summary"] = {
            "max_level": max_level,
            "max_score": max_score,
            "weighted_score": round(weighted_score, 3),
            "rank": idx,
            "recommended": idx == 1,
        }
        ranked.append(route_copy)
    return ranked


def stub_heatmap_builder(
    *_args: Any,
    **_kwargs: Any,
) -> dict[str, Any]:
    """Day 1 empty heatmap stub; Day 2 populates 0-48h departure window scores."""
    return {"hours": []}


def analyze_routes(
    origin: dict[str, Any],
    destination: dict[str, Any],
    departure_time: datetime,
    load_weight_lbs: float,
    sample_interval_miles: int,
    weather_provider: WeatherProvider = weather.fetch_weather_for_checkpoints,
    route_ranker: RouteRanker = ranker.rank_routes,
    heatmap_builder: HeatmapBuilder = heatmap.build_corridor_heatmap,
) -> dict[str, Any]:
    """Fetch 3 OSRM routes, sample checkpoints, score weather risk, and rank routes."""
    routes = routing_api.fetch_routes(
        origin_lat=float(origin["lat"]),
        origin_lon=float(origin["lon"]),
        dest_lat=float(destination["lat"]),
        dest_lon=float(destination["lon"]),
    )

    sampled_by_route: list[list[sampler.RouteCheckpoint]] = []
    all_checkpoints: list[sampler.RouteCheckpoint] = []
    for route in routes:
        sampled = sampler.sample_route_checkpoints(
            coordinates=route["geometry"]["coordinates"],
            total_distance_miles=route["distance_miles"],
            total_duration_seconds=route["duration_seconds"],
            departure_time=departure_time,
            sample_interval_miles=sample_interval_miles,
        )
        sampled_by_route.append(sampled)
        all_checkpoints.extend(sampled)

    # Batch checkpoints across all candidate routes so overlapping coords share one lookup.
    all_weather_samples = (
        weather_provider(all_checkpoints) if all_checkpoints else []
    )
    if len(all_weather_samples) != len(all_checkpoints):
        raise ValueError(
            "weather_provider must return one WeatherSample per checkpoint."
        )

    analyzed_routes: list[dict[str, Any]] = []
    offset = 0
    for route, sampled in zip(routes, sampled_by_route):
        route_weather = all_weather_samples[offset : offset + len(sampled)]
        offset += len(sampled)

        enriched_checkpoints: list[dict[str, Any]] = []
        for cp, cp_weather in zip(sampled, route_weather):
            risk = risk_engine.assess_checkpoint_risk(
                wind_mph=cp_weather["wind_mph"],
                rain_in_hr=cp_weather["rain_in_hr"],
                snow_in_hr=cp_weather["snow_in_hr"],
                load_weight_lbs=load_weight_lbs,
            )
            enriched_checkpoints.append(
                {
                    "index": cp["index"],
                    "lat": cp["lat"],
                    "lon": cp["lon"],
                    "distance_from_start_miles": round(
                        cp["distance_from_start_miles"], 4
                    ),
                    "segment_miles": round(cp["segment_miles"], 4),
                    "eta": cp["eta"],
                    "weather": cp_weather,
                    "risk": risk,
                }
            )

        analyzed_routes.append(
            {
                **route,
                "checkpoints": enriched_checkpoints,
            }
        )

    ranked_routes = route_ranker(analyzed_routes)
    ranking_outcome = ranker.get_ranking_outcome(ranked_routes)
    corridor_heatmap = heatmap_builder(
        routes=ranked_routes,
        departure_time=departure_time,
        load_weight_lbs=load_weight_lbs,
    )

    return {
        "origin": origin,
        "destination": destination,
        "departure_time": departure_time,
        "load_weight_lbs": float(load_weight_lbs),
        "sample_interval_miles": int(sample_interval_miles),
        "recommended_route_id": ranking_outcome["recommended_route_id"],
        "all_routes_unsafe": ranking_outcome["all_routes_unsafe"],
        "routes": ranked_routes,
        "heatmap": corridor_heatmap,
    }
