"""Route-level weather risk aggregation, ranking hierarchy, and safety recommendations."""

from typing import Any, Sequence

from . import risk_engine

RISK_LEVELS: tuple[risk_engine.RiskLevel, ...] = (
    "Low",
    "Moderate",
    "High",
    "Severe",
    "No Travel",
)


def summarize_route(
    route_or_checkpoints: dict[str, Any] | Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Aggregate checkpoint segment mileage and risk scores into route-level metrics."""
    if isinstance(route_or_checkpoints, dict):
        checkpoints = route_or_checkpoints.get("checkpoints") or []
    else:
        checkpoints = route_or_checkpoints

    raw_miles: dict[str, float] = {level: 0.0 for level in RISK_LEVELS}
    total_segment_miles = 0.0
    weighted_sum = 0.0
    max_score = 1
    has_no_travel_checkpoint = False

    for cp in checkpoints:
        risk = cp["risk"]
        level = risk["level"]
        score = int(risk["score"])
        seg_miles = float(cp["segment_miles"])

        if level in raw_miles:
            raw_miles[level] += seg_miles
        if level == "No Travel":
            has_no_travel_checkpoint = True
        if score > max_score:
            max_score = score

        total_segment_miles += seg_miles
        weighted_sum += score * seg_miles

    miles_by_risk: dict[str, float] = {
        level: round(raw_miles[level], 1) for level in RISK_LEVELS
    }
    max_risk_level = risk_engine.SCORE_TO_LEVEL[max_score]

    if total_segment_miles > 0.0:
        raw_average = weighted_sum / total_segment_miles
    elif checkpoints:
        raw_average = sum(float(cp["risk"]["score"]) for cp in checkpoints) / len(
            checkpoints
        )
    else:
        raw_average = 1.0

    average_risk_score = round(raw_average, 2)
    weighted_score = round(raw_average, 3)
    has_no_travel = has_no_travel_checkpoint or miles_by_risk["No Travel"] > 0.0

    return {
        "miles_by_risk": miles_by_risk,
        "max_risk_level": max_risk_level,
        "max_level": max_risk_level,
        "max_score": max_score,
        "average_risk_score": average_risk_score,
        "weighted_score": weighted_score,
        "has_no_travel": has_no_travel,
    }


def _ranking_sort_key(
    route: dict[str, Any],
    summary: dict[str, Any],
) -> tuple[int, float, float, float, float, float]:
    """Exact ascending route preference key (lower is better)."""
    miles = summary["miles_by_risk"]
    return (
        1 if summary["has_no_travel"] else 0,
        miles["No Travel"],
        miles["Severe"],
        miles["High"],
        summary["average_risk_score"],
        float(route.get("duration_minutes", 0.0)),
    )


def _format_recommended_reason(
    best: dict[str, Any],
    best_summary: dict[str, Any],
    runner_up: dict[str, Any] | None,
    runner_up_summary: dict[str, Any] | None,
) -> str:
    """Build a concise explanation citing why the #1 route beat the runner-up."""
    best_avg = best_summary["average_risk_score"]
    best_dur = float(best.get("duration_minutes", 0.0))

    if runner_up is None or runner_up_summary is None:
        return (
            f"Recommended corridor (avg risk {best_avg:.2f}, "
            f"{best_dur:.0f} min travel time)."
        )

    b_miles = best_summary["miles_by_risk"]
    r_miles = runner_up_summary["miles_by_risk"]
    r_avg = runner_up_summary["average_risk_score"]
    r_dur = float(runner_up.get("duration_minutes", 0.0))

    if runner_up_summary["has_no_travel"] and not best_summary["has_no_travel"]:
        if r_miles["No Travel"] > 0.0:
            return (
                f"Safest corridor: avoids {r_miles['No Travel']:.1f} mi of "
                f"No Travel conditions on alternate route."
            )
        return "Safest corridor: avoids No Travel conditions on alternate route."

    if b_miles["Severe"] < r_miles["Severe"]:
        diff = r_miles["Severe"] - b_miles["Severe"]
        return (
            f"Safest corridor: {diff:.1f} fewer Severe risk miles "
            f"({b_miles['Severe']:.1f} vs {r_miles['Severe']:.1f} mi)."
        )

    if b_miles["High"] < r_miles["High"]:
        diff = r_miles["High"] - b_miles["High"]
        return (
            f"Safest corridor: {diff:.1f} fewer High risk miles "
            f"({b_miles['High']:.1f} vs {r_miles['High']:.1f} mi)."
        )

    if best_avg < r_avg:
        return (
            f"Lowest overall weather risk: average score {best_avg:.2f} "
            f"vs {r_avg:.2f}."
        )

    if best_dur < r_dur:
        return (
            f"Fastest among equal-risk routes ({best_dur:.0f} min "
            f"vs {r_dur:.0f} min)."
        )

    return (
        f"Recommended corridor (avg risk {best_avg:.2f}, "
        f"{best_dur:.0f} min travel time)."
    )


def _format_non_recommended_reason(
    rank_idx: int,
    route: dict[str, Any],
    summary: dict[str, Any],
    best: dict[str, Any],
    best_summary: dict[str, Any],
) -> str:
    """Explain concisely why a lower-ranked route lost to the recommended route."""
    r_miles = summary["miles_by_risk"]
    b_miles = best_summary["miles_by_risk"]
    r_avg = summary["average_risk_score"]
    b_avg = best_summary["average_risk_score"]
    r_dur = float(route.get("duration_minutes", 0.0))
    b_dur = float(best.get("duration_minutes", 0.0))

    if summary["has_no_travel"]:
        if r_miles["No Travel"] > 0.0:
            return (
                f"Ranked #{rank_idx}: {r_miles['No Travel']:.1f} mi of "
                f"No Travel conditions."
            )
        return f"Ranked #{rank_idx}: contains No Travel weather conditions."

    if r_miles["Severe"] > b_miles["Severe"]:
        diff = r_miles["Severe"] - b_miles["Severe"]
        return (
            f"Ranked #{rank_idx}: {diff:.1f} more Severe risk miles than "
            f"recommended route ({r_miles['Severe']:.1f} vs {b_miles['Severe']:.1f} mi)."
        )

    if r_miles["High"] > b_miles["High"]:
        diff = r_miles["High"] - b_miles["High"]
        return (
            f"Ranked #{rank_idx}: {diff:.1f} more High risk miles than "
            f"recommended route ({r_miles['High']:.1f} vs {b_miles['High']:.1f} mi)."
        )

    if r_avg > b_avg:
        return (
            f"Ranked #{rank_idx}: higher average weather risk score "
            f"({r_avg:.2f} vs {b_avg:.2f})."
        )

    if r_dur > b_dur:
        return (
            f"Ranked #{rank_idx}: slower travel time ({r_dur:.0f} min "
            f"vs {b_dur:.0f} min) with equal weather risk."
        )

    return f"Ranked #{rank_idx}: tied on weather risk and travel time."


def rank_routes(analyzed_routes: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort evaluated routes by safety-first hierarchy and attach recommendations."""
    if not analyzed_routes:
        return []

    paired: list[tuple[dict[str, Any], dict[str, Any]]] = [
        (route, summarize_route(route)) for route in analyzed_routes
    ]
    paired.sort(key=lambda pair: _ranking_sort_key(pair[0], pair[1]))

    all_routes_unsafe = all(summary["has_no_travel"] for _, summary in paired)
    best_route, best_summary = paired[0]
    runner_up_route, runner_up_summary = paired[1] if len(paired) > 1 else (None, None)

    ranked: list[dict[str, Any]] = []
    for idx, (route, summary) in enumerate(paired, start=1):
        if all_routes_unsafe:
            is_recommended = False
            no_travel_mi = summary["miles_by_risk"]["No Travel"]
            if no_travel_mi > 0.0:
                reason = (
                    f"Unsafe: {no_travel_mi:.1f} mi of No Travel conditions "
                    f"— delay departure"
                )
            else:
                reason = "Unsafe: No Travel conditions detected — delay departure"
        elif idx == 1:
            is_recommended = True
            reason = _format_recommended_reason(
                best=best_route,
                best_summary=best_summary,
                runner_up=runner_up_route,
                runner_up_summary=runner_up_summary,
            )
        else:
            is_recommended = False
            reason = _format_non_recommended_reason(
                rank_idx=idx,
                route=route,
                summary=summary,
                best=best_route,
                best_summary=best_summary,
            )

        route_copy = dict(route)
        route_copy["risk_summary"] = {
            **summary,
            "rank": idx,
            "recommended": is_recommended,
            "is_recommended": is_recommended,
            "recommendation_reason": reason,
        }
        ranked.append(route_copy)

    return ranked


def get_ranking_outcome(ranked_routes: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Compute top-level safety flags and recommended route ID from ranked routes."""
    if not ranked_routes:
        return {"all_routes_unsafe": False, "recommended_route_id": None}

    all_routes_unsafe = all(
        bool(route.get("risk_summary", {}).get("has_no_travel", False))
        for route in ranked_routes
    )
    if all_routes_unsafe:
        return {"all_routes_unsafe": True, "recommended_route_id": None}

    recommended_route = next(
        (
            route
            for route in ranked_routes
            if route.get("risk_summary", {}).get("is_recommended")
            or route.get("risk_summary", {}).get("recommended")
        ),
        None,
    )
    recommended_id = (
        recommended_route.get("route_id") or recommended_route.get("id")
        if recommended_route
        else None
    )
    return {
        "all_routes_unsafe": False,
        "recommended_route_id": recommended_id,
    }
