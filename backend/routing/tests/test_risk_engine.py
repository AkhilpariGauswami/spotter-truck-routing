"""Unit tests for pure weather and load-weight risk classification."""

from django.test import SimpleTestCase

from routing.services.risk_engine import (
    RISK_SCORES,
    assess_checkpoint_risk,
    classify_rain,
    classify_snow,
    classify_wind,
)


class RiskEngineTests(SimpleTestCase):
    """Verify every threshold boundary, load escalation rule, and multi-hazard max."""

    def test_wind_threshold_boundaries(self) -> None:
        cases = [
            (0.0, "Low"),
            (24.99, "Low"),
            (25.0, "Moderate"),
            (34.99, "Moderate"),
            (35.0, "High"),
            (44.99, "High"),
            (45.0, "Severe"),
            (54.99, "Severe"),
            (55.0, "No Travel"),
            (80.0, "No Travel"),
        ]
        for wind, expected in cases:
            with self.subTest(wind=wind):
                self.assertEqual(classify_wind(wind), expected)

    def test_rain_threshold_boundaries(self) -> None:
        cases = [
            (0.0, "Low"),
            (0.09, "Low"),
            (0.10, "Moderate"),
            (0.25, "Moderate"),
            (0.251, "High"),
            (0.50, "High"),
            (0.501, "Severe"),
            (1.00, "Severe"),
            (1.001, "No Travel"),
            (2.5, "No Travel"),
        ]
        for rain, expected in cases:
            with self.subTest(rain=rain):
                self.assertEqual(classify_rain(rain), expected)

    def test_snow_threshold_boundaries(self) -> None:
        cases = [
            (0.0, "Low"),
            (0.49, "Low"),
            (0.5, "Moderate"),
            (1.0, "Moderate"),
            (1.01, "High"),
            (2.0, "High"),
            (2.01, "Severe"),
            (3.0, "Severe"),
            (3.01, "No Travel"),
            (5.0, "No Travel"),
        ]
        for snow, expected in cases:
            with self.subTest(snow=snow):
                self.assertEqual(classify_snow(snow), expected)

    def test_calm_conditions_return_low_and_none_factor(self) -> None:
        result = assess_checkpoint_risk(
            wind_mph=0.0,
            rain_in_hr=0.0,
            snow_in_hr=0.0,
            load_weight_lbs=45000.0,
        )
        self.assertEqual(result["level"], "Low")
        self.assertEqual(result["score"], RISK_SCORES["Low"])
        self.assertEqual(result["base_level"], "Low")
        self.assertFalse(result["load_escalated"])
        self.assertEqual(result["dominant_factor"], "none")
        self.assertTrue(result["reason"])

    def test_load_weight_rule_high_wind_40000_vs_40001(self) -> None:
        for wind in (35.0, 44.99):
            with self.subTest(wind=wind):
                at_boundary = assess_checkpoint_risk(
                    wind_mph=wind,
                    rain_in_hr=0.0,
                    snow_in_hr=0.0,
                    load_weight_lbs=40000.0,
                )
                self.assertEqual(at_boundary["level"], "High")
                self.assertEqual(at_boundary["score"], 3)
                self.assertEqual(at_boundary["base_level"], "High")
                self.assertFalse(at_boundary["load_escalated"])
                self.assertEqual(at_boundary["dominant_factor"], "wind")

                above_boundary = assess_checkpoint_risk(
                    wind_mph=wind,
                    rain_in_hr=0.0,
                    snow_in_hr=0.0,
                    load_weight_lbs=40001.0,
                )
                self.assertEqual(above_boundary["level"], "Severe")
                self.assertEqual(above_boundary["score"], 4)
                self.assertEqual(above_boundary["base_level"], "High")
                self.assertTrue(above_boundary["load_escalated"])
                self.assertEqual(above_boundary["dominant_factor"], "wind")

    def test_load_weight_rule_severe_wind_30000_vs_30001(self) -> None:
        for wind in (45.0, 54.99):
            with self.subTest(wind=wind):
                at_boundary = assess_checkpoint_risk(
                    wind_mph=wind,
                    rain_in_hr=0.0,
                    snow_in_hr=0.0,
                    load_weight_lbs=30000.0,
                )
                self.assertEqual(at_boundary["level"], "Severe")
                self.assertEqual(at_boundary["score"], 4)
                self.assertEqual(at_boundary["base_level"], "Severe")
                self.assertFalse(at_boundary["load_escalated"])
                self.assertEqual(at_boundary["dominant_factor"], "wind")

                above_boundary = assess_checkpoint_risk(
                    wind_mph=wind,
                    rain_in_hr=0.0,
                    snow_in_hr=0.0,
                    load_weight_lbs=30001.0,
                )
                self.assertEqual(above_boundary["level"], "No Travel")
                self.assertEqual(above_boundary["score"], 5)
                self.assertEqual(above_boundary["base_level"], "Severe")
                self.assertTrue(above_boundary["load_escalated"])
                self.assertEqual(above_boundary["dominant_factor"], "wind")

    def test_wind_55_plus_is_no_travel_for_any_load(self) -> None:
        for weight in (0.0, 15000.0, 80000.0):
            with self.subTest(weight=weight):
                result = assess_checkpoint_risk(
                    wind_mph=55.0,
                    rain_in_hr=0.0,
                    snow_in_hr=0.0,
                    load_weight_lbs=weight,
                )
                self.assertEqual(result["level"], "No Travel")
                self.assertEqual(result["score"], 5)
                self.assertEqual(result["base_level"], "No Travel")
                self.assertFalse(result["load_escalated"])
                self.assertEqual(result["dominant_factor"], "wind")

    def test_moderate_wind_does_not_escalate_even_with_max_load(self) -> None:
        result = assess_checkpoint_risk(
            wind_mph=34.99,
            rain_in_hr=0.0,
            snow_in_hr=0.0,
            load_weight_lbs=120000.0,
        )
        self.assertEqual(result["level"], "Moderate")
        self.assertEqual(result["score"], 2)
        self.assertFalse(result["load_escalated"])

    def test_multi_hazard_max_severity_selection(self) -> None:
        # Rain drives Severe over Moderate wind and Low snow.
        rain_dominant = assess_checkpoint_risk(
            wind_mph=28.0,
            rain_in_hr=0.75,
            snow_in_hr=0.2,
            load_weight_lbs=50000.0,
        )
        self.assertEqual(rain_dominant["level"], "Severe")
        self.assertEqual(rain_dominant["score"], 4)
        self.assertEqual(rain_dominant["base_level"], "Severe")
        self.assertFalse(rain_dominant["load_escalated"])
        self.assertEqual(rain_dominant["dominant_factor"], "rain")

        # Snow drives No Travel over Severe wind (without >30k escalation).
        snow_dominant = assess_checkpoint_risk(
            wind_mph=48.0,
            rain_in_hr=0.40,
            snow_in_hr=3.2,
            load_weight_lbs=25000.0,
        )
        self.assertEqual(snow_dominant["level"], "No Travel")
        self.assertEqual(snow_dominant["score"], 5)
        self.assertFalse(snow_dominant["load_escalated"])
        self.assertEqual(snow_dominant["dominant_factor"], "snow")

        # Rain already Severe, wind escalated from High to Severe -> not escalated beyond base.
        rain_equals_escalated_wind = assess_checkpoint_risk(
            wind_mph=40.0,
            rain_in_hr=0.60,
            snow_in_hr=0.0,
            load_weight_lbs=45000.0,
        )
        self.assertEqual(rain_equals_escalated_wind["level"], "Severe")
        self.assertEqual(rain_equals_escalated_wind["base_level"], "Severe")
        self.assertFalse(rain_equals_escalated_wind["load_escalated"])
        self.assertEqual(rain_equals_escalated_wind["dominant_factor"], "rain")

        # Rain Severe, wind 48 + 35,000 lb load escalates overall risk to No Travel.
        load_beats_rain = assess_checkpoint_risk(
            wind_mph=48.0,
            rain_in_hr=0.80,
            snow_in_hr=0.0,
            load_weight_lbs=35000.0,
        )
        self.assertEqual(load_beats_rain["level"], "No Travel")
        self.assertEqual(load_beats_rain["base_level"], "Severe")
        self.assertTrue(load_beats_rain["load_escalated"])
        self.assertEqual(load_beats_rain["dominant_factor"], "wind")

    def test_negative_inputs_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            assess_checkpoint_risk(-1.0, 0.0, 0.0, 10000.0)
        with self.assertRaises(ValueError):
            assess_checkpoint_risk(0.0, -0.1, 0.0, 10000.0)
        with self.assertRaises(ValueError):
            assess_checkpoint_risk(0.0, 0.0, -0.2, 10000.0)
        with self.assertRaises(ValueError):
            assess_checkpoint_risk(0.0, 0.0, 0.0, -500.0)
