"""Pure, deterministic weather and load-weight risk classification engine."""

from typing import Literal, TypedDict

RiskLevel = Literal["Low", "Moderate", "High", "Severe", "No Travel"]
DominantFactor = Literal["wind", "rain", "snow", "none"]

RISK_SCORES: dict[RiskLevel, int] = {
    "Low": 1,
    "Moderate": 2,
    "High": 3,
    "Severe": 4,
    "No Travel": 5,
}
SCORE_TO_LEVEL: dict[int, RiskLevel] = {
    score: level for level, score in RISK_SCORES.items()
}


class RiskAssessment(TypedDict):
    """Structured checkpoint weather risk classification output."""

    level: RiskLevel
    score: int
    base_level: RiskLevel
    load_escalated: bool
    dominant_factor: DominantFactor
    reason: str


def _validate_non_negative(value: float, name: str) -> float:
    """Validate that a numeric measurement is non-negative (tolerating tiny float noise)."""
    numeric = float(value)
    if numeric < -1e-9:
        raise ValueError(f"{name} must be non-negative, got {value}.")
    return max(0.0, numeric)


def classify_wind(wind_mph: float) -> RiskLevel:
    """Classify sustained/gust wind speed (mph) into a base risk level."""
    wind = _validate_non_negative(wind_mph, "wind_mph")
    if wind < 25.0:
        return "Low"
    if wind < 35.0:
        return "Moderate"
    if wind < 45.0:
        return "High"
    if wind < 55.0:
        return "Severe"
    return "No Travel"


def classify_rain(rain_in_hr: float) -> RiskLevel:
    """Classify rainfall intensity (in/hr) into a risk level."""
    rain = _validate_non_negative(rain_in_hr, "rain_in_hr")
    if rain < 0.10:
        return "Low"
    if rain <= 0.25:
        return "Moderate"
    if rain <= 0.50:
        return "High"
    if rain <= 1.00:
        return "Severe"
    return "No Travel"


def classify_snow(snow_in_hr: float) -> RiskLevel:
    """Classify snowfall intensity (in/hr) into a risk level."""
    snow = _validate_non_negative(snow_in_hr, "snow_in_hr")
    if snow < 0.5:
        return "Low"
    if snow <= 1.0:
        return "Moderate"
    if snow <= 2.0:
        return "High"
    if snow <= 3.0:
        return "Severe"
    return "No Travel"


def apply_load_weight_rule(
    wind_mph: float,
    wind_base_level: RiskLevel,
    load_weight_lbs: float,
) -> RiskLevel:
    """Apply truck load weight escalation rules on top of base wind risk."""
    wind = _validate_non_negative(wind_mph, "wind_mph")
    weight = _validate_non_negative(load_weight_lbs, "load_weight_lbs")

    if wind >= 55.0:
        return "No Travel"
    if 45.0 <= wind < 55.0 and weight > 30000.0:
        return "No Travel"
    if 35.0 <= wind < 45.0 and weight > 40000.0:
        return "Severe"
    return wind_base_level


def _build_reason(
    wind_mph: float,
    rain_in_hr: float,
    snow_in_hr: float,
    load_weight_lbs: float,
    wind_base_level: RiskLevel,
    effective_wind_level: RiskLevel,
    rain_level: RiskLevel,
    snow_level: RiskLevel,
    final_level: RiskLevel,
    load_escalated: bool,
    dominant_factor: DominantFactor,
) -> str:
    """Construct a concise, human-readable explanation for the risk rating."""
    if final_level == "Low":
        return (
            f"Calm weather conditions (wind {wind_mph:.1f} mph, "
            f"rain {rain_in_hr:.2f} in/hr, snow {snow_in_hr:.2f} in/hr); safe for travel."
        )

    elevated_parts: list[str] = []
    factor_details = {
        "wind": (
            RISK_SCORES[effective_wind_level],
            f"wind {wind_mph:.1f} mph ({effective_wind_level})",
        ),
        "rain": (
            RISK_SCORES[rain_level],
            f"rain {rain_in_hr:.2f} in/hr ({rain_level})",
        ),
        "snow": (
            RISK_SCORES[snow_level],
            f"snow {snow_in_hr:.2f} in/hr ({snow_level})",
        ),
    }

    # Put dominant factor first, followed by any other Moderate+ hazards.
    ordered_factors = [dominant_factor] + [
        key for key in ("wind", "rain", "snow") if key != dominant_factor
    ]
    for factor in ordered_factors:
        if factor == "none":
            continue
        score_val, detail = factor_details[factor]
        if score_val >= 2:
            elevated_parts.append(detail)

    if load_escalated:
        threshold_note = (
            "load > 30,000 lbs" if wind_mph >= 45.0 else "load > 40,000 lbs"
        )
        base_msg = (
            f"Wind {wind_mph:.1f} mph ({wind_base_level}) escalated to {final_level} "
            f"due to {load_weight_lbs:,.0f} lb cargo ({threshold_note})."
        )
        other_hazards = [
            factor_details[f][1]
            for f in ("rain", "snow")
            if factor_details[f][0] >= 2
        ]
        if other_hazards:
            return f"{base_msg} Additional hazards: {', '.join(other_hazards)}."
        return base_msg

    return f"{final_level} risk driven by {', '.join(elevated_parts)}."


def assess_checkpoint_risk(
    wind_mph: float,
    rain_in_hr: float,
    snow_in_hr: float,
    load_weight_lbs: float,
) -> RiskAssessment:
    """Compute overall checkpoint risk across wind, rain, snow, and load weight rules."""
    wind = _validate_non_negative(wind_mph, "wind_mph")
    rain = _validate_non_negative(rain_in_hr, "rain_in_hr")
    snow = _validate_non_negative(snow_in_hr, "snow_in_hr")
    weight = _validate_non_negative(load_weight_lbs, "load_weight_lbs")

    wind_base_level = classify_wind(wind)
    rain_level = classify_rain(rain)
    snow_level = classify_snow(snow)

    base_score = max(
        RISK_SCORES[wind_base_level],
        RISK_SCORES[rain_level],
        RISK_SCORES[snow_level],
    )
    base_level = SCORE_TO_LEVEL[base_score]

    effective_wind_level = apply_load_weight_rule(wind, wind_base_level, weight)
    effective_wind_score = RISK_SCORES[effective_wind_level]
    rain_score = RISK_SCORES[rain_level]
    snow_score = RISK_SCORES[snow_level]

    final_score = max(effective_wind_score, rain_score, snow_score)
    final_level = SCORE_TO_LEVEL[final_score]
    load_escalated = final_score > base_score

    if final_score == 1:
        dominant_factor: DominantFactor = "none"
    else:
        candidates: list[tuple[int, int, int, DominantFactor]] = [
            (effective_wind_score, RISK_SCORES[wind_base_level], 3, "wind"),
            (rain_score, rain_score, 2, "rain"),
            (snow_score, snow_score, 1, "snow"),
        ]
        dominant_factor = max(candidates, key=lambda item: (item[0], item[1], item[2]))[3]

    reason = _build_reason(
        wind_mph=wind,
        rain_in_hr=rain,
        snow_in_hr=snow,
        load_weight_lbs=weight,
        wind_base_level=wind_base_level,
        effective_wind_level=effective_wind_level,
        rain_level=rain_level,
        snow_level=snow_level,
        final_level=final_level,
        load_escalated=load_escalated,
        dominant_factor=dominant_factor,
    )

    return {
        "level": final_level,
        "score": final_score,
        "base_level": base_level,
        "load_escalated": load_escalated,
        "dominant_factor": dominant_factor,
        "reason": reason,
    }
