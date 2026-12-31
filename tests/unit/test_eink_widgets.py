"""Content parity for the four directly rendered e-ink widgets."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from obs.eink_weather_icons import weather_symbol
from obs.eink_widgets import Card, ForecastDay, Reading, widget_card
from obs.models.visu import WidgetInstance


def widget(kind, config, datapoint=None):
    return WidgetInstance(type=kind, config=config, datapoint_id=datapoint)


def test_value_display_rules_calculation_and_secondary_value():
    definition = widget(
        "ValueDisplay",
        {
            "label": "Netzbezug",
            "rules": [
                {"fn": "default", "decimals": 0},
                {"fn": "gte", "threshold": "1000", "calculation": "/ 1000", "postfix": "kW", "decimals": 2},
                {"fn": "lt", "threshold": "0", "output_type": "text", "text": "Einspeisung"},
            ],
            "secondary_dp_id": "limit",
            "secondary_label": "Limit",
            "secondary_decimals": 0,
        },
        "power",
    )
    readings = {"power": Reading(1234, "W"), "limit": Reading(2300, "W")}
    card = widget_card(definition, readings, None, "de-DE", "de")
    assert card == Card("Netzbezug", "1,23 kW", ("Limit 2.300 W",))
    readings["power"] = Reading(-1, "W")
    assert widget_card(definition, readings, None, "de-DE", "de").value == "Einspeisung"


def test_info_extra_values_and_unit_override():
    definition = widget("Info", {"unit": "°C", "extra_datapoints": [{"id": "humidity", "label": "Feuchte", "unit": "%", "decimals": 0}]}, "temp")
    card = widget_card(definition, {"temp": Reading(21.4), "humidity": Reading(45, "ignored")}, None, "de-DE", "de")
    assert card.value == "21,4 °C"
    assert card.lines == ("Feuchte 45 %",)


def test_text_layout_and_markdown_content():
    definition = widget("Text", {"content": "## Status\n\n- **Offen**\n- [Details](https://example.com)", "align": "right", "fontSize": "xl"})
    card = widget_card(definition, {}, None, "de-DE", "de")
    assert (card.align, card.text_size, card.text) == ("right", 24, "Status\n\n• Offen\n• Details")


def test_open_meteo_forecast_starts_tomorrow_in_forecast_timezone():
    definition = widget("Wetter", {"label": "Schwendibach", "provider": "meteoswiss", "show_humidity": False, "forecast_days": 2})
    zone = ZoneInfo("Europe/Zurich")
    days = [datetime.fromisoformat(day).replace(tzinfo=zone).timestamp() for day in ("2026-12-30", "2026-12-31", "2027-01-01")]
    data = {
        "timezone": "Europe/Zurich",
        "current": {"temperature_2m": 4.4, "weather_code": 3, "relative_humidity_2m": 40, "wind_speed_10m": 1.2},
        "daily": {
            "time": days,
            "weather_code": [3, 71, 85],
            "temperature_2m_min": [1, 1, 1.4],
            "temperature_2m_max": [5, 5.5, 6.2],
            "precipitation_probability_max": [3, 100, 100],
        },
    }
    card = widget_card(definition, {}, data, "de-DE", "de")
    assert card.title == "Schwendibach"
    assert card.value == "4°C"
    assert card.lines == ("Bedeckt", "Wind 1,2 m/s")
    assert card.weather_icon == "cloud"
    assert card.forecast == (ForecastDay("Do", "snow", "6°C", "1°C", "100 %"), ForecastDay("Fr", "snow", "6°C", "1°C", "100 %"))


def test_openweathermap_forecast_uses_the_same_rounding_and_icons_as_visu():
    definition = widget("Wetter", {"provider": "openweathermap", "units": "imperial", "forecast_days": 2})
    data = {
        "current": {"temp": 59, "weather": [{"description": "clear sky", "icon": "01n"}], "wind_speed": 2.8},
        "daily": [
            {"dt": "2026-12-30", "temp": {"min": 30, "max": 59}},
            {"dt": "2026-12-31", "temp": {"min": -1.5, "max": 52.5}, "weather": [{"icon": "13d"}], "pop": 0},
            {"dt": "2027-01-01", "temp": {"min": 27, "max": 45}, "weather": [{"icon": "10d"}], "pop": 0.5},
        ],
    }
    card = widget_card(definition, {}, data, "en-US", "en")
    assert card.value == "59°F"
    assert card.lines == ("clear sky", "Wind 2.8 mph")
    assert card.weather_icon == "moon"
    assert card.forecast == (ForecastDay("Thu", "snow", "53°F", "-1°F"), ForecastDay("Fri", "rain", "45°F", "27°F", "50 %"))
    assert widget_card(definition, {}, None, "en-US", "en") == Card("Weather", "—")


def test_weather_icons_have_distinct_monochrome_geometry():
    pytest.importorskip("PIL")
    kinds = ("sun", "moon", "partly", "cloud", "snow", "rain", "storm", "fog", "thermometer")
    images = [weather_symbol(kind, 21).convert("1") for kind in kinds]
    assert all(image.getextrema() == (0, 255) for image in images)
    assert len({image.tobytes() for image in images}) == len(kinds)


def test_rtr_prefers_feedback_and_keeps_setpoint_and_actual_distinct():
    from obs.eink_render import _datapoints

    definition = WidgetInstance(
        type="RTR",
        name="Badezimmer",
        datapoint_id="command",
        status_datapoint_id="feedback",
        config={"actual_temp_dp_id": "actual", "mode_dp_id": "mode", "min_temp": 18, "max_temp": 25, "actual_offset": 0.2},
    )
    readings = {"command": Reading(24, "°C"), "feedback": Reading(23, "°C"), "actual": Reading(21), "mode": Reading(1)}
    card = widget_card(definition, readings, None, "de-DE", "de")
    assert tuple(_datapoints(definition)) == ("command", "feedback", "actual", "mode")
    assert card.title == "Badezimmer"
    assert card.thermostat is not None
    assert card.thermostat.target == "23,0"
    assert card.thermostat.actual == "21,2 °C"
    assert card.thermostat.target_fraction == pytest.approx(5 / 7)
    assert card.thermostat.actual_fraction == pytest.approx(3.2 / 7)
    assert card.thermostat.mode == "Komfort"
    missing = widget_card(definition, {"command": readings["command"]}, None, "de-DE", "de").thermostat
    assert missing.target == "24,0" and missing.actual == "—"
    assert missing.actual_fraction is None


def test_terminliste_combines_calendar_sources_and_keeps_one_heading_per_day():
    import json
    from datetime import UTC

    from obs.eink_render import _datapoints

    definition = widget(
        "Terminliste", {"sources": [{"datapoint_id": "bio"}, {"datapoint_id": "rest"}], "days": 10, "separator": "newline", "show_location": True}
    )
    readings = {
        "bio": Reading([["2027-01-04", "", "", "Bioabfälle"], ["2027-01-11", "", "", "Papier und Pappe"]]),
        "rest": Reading(
            json.dumps(
                [
                    ["2027-01-03", "", "", "Vergangen"],
                    ["2027-01-11", "08:00", "", "Kunststoffe und Metalle", "Sammelstelle"],
                    ["2027-01-11", "", "", "Restmüll"],
                    ["2027-02-30", "", "", "Ungültig"],
                ]
            )
        ),
    }
    # UTC is still January 3. At the configured location it is already January 4.
    now = datetime(2027, 1, 3, 23, 30, tzinfo=UTC)
    card = widget_card(definition, readings, None, "de-DE", "de", timezone="Europe/Zurich", now=now)
    assert tuple(_datapoints(definition)) == ("bio", "rest")
    assert [entry.label for entry in card.agenda] == ["Heute", "Mo. 11.01.27"]
    assert card.agenda[0].events == ("Bioabfälle",)
    assert card.agenda[1].events == ("Papier und Pappe", "Restmüll", "08:00 Kunststoffe und Metalle (Sammelstelle)")
    definition.config.update(separator="star", show_time=False, show_location=False, show_empty_days=True)
    card = widget_card(definition, readings, None, "de-DE", "de", now=now)
    assert card.agenda[1].label == "Morgen" and card.agenda[1].events == ("—",)
    assert card.agenda[7].events == ("Papier und Pappe * Restmüll * Kunststoffe und Metalle",)


@pytest.mark.parametrize(
    ("code", "expected"),
    [(0, "sun"), (1, "partly"), (45, "fog"), (51, "rain"), (95, "storm"), (None, "thermometer")],
)
def test_weather_codes_and_optional_measurements(code, expected):
    item = widget("Wetter", {"show_visibility": True, "show_sunrise_sunset": True})
    data = {
        "timezone": "Unknown/Timezone",
        "current": {"weather_code": code, "visibility": 3400, "sunrise": 0},
        "alerts": [{"end": 4102444800, "event": "Storm warning"}],
        "daily": None,
    }
    card = widget_card(item, {}, data, "en-US", "en")
    assert card.weather_icon == expected
    assert card.value == "—"
    assert "Visibility 3.4 km" in card.lines
    assert "Sunrise/sunset 00:00" in card.lines
    assert "Storm warning" in card.lines


@pytest.mark.parametrize(
    ("reading", "label"), [(None, "—"), (True, "ON"), (False, "OFF"), ("offen", "Geöffnet"), ("unbekannt", "unbekannt"), (12, "12.0")]
)
def test_value_display_handles_non_numeric_values_and_invalid_arithmetic(reading, label):
    item = widget(
        "ValueDisplay",
        {"rules": [None, {"fn": "eq", "threshold": "offen", "output_type": "text", "text": "Geöffnet"}, {"fn": "default", "calculation": "/ 0"}]},
        "state",
    )
    assert widget_card(item, {"state": Reading(reading)}, None, "en-US", "en").value == label


@pytest.mark.parametrize(
    ("value", "threshold", "expected"),
    [
        ("ARM", "ARM", "Aktiviert"),
        ("arm", "ARM", "arm"),
        ("ARM", "ARM ", "ARM"),
        (True, "true", "Aktiviert"),
        (False, "false", "Aktiviert"),
        (True, "True", "EIN"),
        ("ARM", None, "ARM"),
    ],
)
def test_text_rules_need_an_exact_match_as_in_the_visu(value, threshold, expected):
    config = {"rules": [{"fn": "eq", "threshold": threshold, "output_type": "text", "text": "Aktiviert"}]}
    assert widget_card(widget("ValueDisplay", config, "dp"), {"dp": Reading(value)}, None, "de-CH", "de").value == expected


@pytest.mark.parametrize("mode", ["value", "history", "gauge_arc", "gauge_circle"])
@pytest.mark.parametrize(
    ("rule", "expected", "unit"),
    [
        ({"calculation": "* 1.8 + 32", "postfix": ""}, "68", ""),
        ({"calculation": "* 1.8 + 32", "postfix": "°F"}, "68 °F", "°F"),
        ({"calculation": "", "postfix": ""}, "20 °C", "°C"),
    ],
)
def test_a_calculated_value_drops_the_unit_of_the_data_point(mode, rule, expected, unit):
    item = widget("ValueDisplay", {"mode": mode, "rules": [{"fn": "default", "decimals": 0, **rule}]}, "dp")
    card = widget_card(item, {"dp": Reading(20, "°C")}, None, "de-CH", "de")
    assert card.value == expected
    assert card.gauge is None or card.gauge.unit == unit


def test_info_short_cards_limit_extra_readings():
    item = widget("Info", {"extra_datapoints": [None, {}, *({"id": str(i)} for i in range(5))]})
    card = widget_card(item, {}, None, "de-DE", "de")
    assert card.value == "—"
    assert card.lines == ("—", "—", "—")


def test_empty_agendas_identify_missing_sources_and_invalid_events():
    item = widget("Terminliste", {})
    assert widget_card(item, {}, None, "en-US", "en").lines == ("No calendar source selected",)
    item.config["sources"] = [{"datapoint_id": name} for name in ("malformed", "map", "invalid", "missing")]
    readings = {"malformed": Reading("not JSON"), "map": Reading("{}"), "invalid": Reading([None, [], [1], ["2026-99-99"]])}
    assert widget_card(item, readings, None, "en-US", "en").lines == ("No events in the next 7 days",)


def test_forecast_ignores_a_row_with_an_invalid_date():
    definition = widget("Wetter", {})
    payload = {"current": {}, "daily": [{"dt": entry, "temp": {"min": 1, "max": 6}} for entry in ("2026-12-30", "invalid", "2027-01-01")]}
    card = widget_card(definition, {}, payload, "de-DE", "de")
    assert [entry.weekday for entry in card.forecast] == ["Fr"]


def test_weather_ignores_expired_alerts_and_unknown_sun_times():
    definition = widget("Wetter", {"provider": "open-meteo", "show_sunrise_sunset": True})
    payload = {"current": {"temperature_2m": 5}, "alerts": [None, {"end": 1, "event": "Expired"}]}
    card = widget_card(definition, {}, payload, "de-DE", "de")
    assert card.lines == ()
    assert card.attribution == "Open-Meteo.com (CC BY 4.0)"


@pytest.mark.parametrize(
    ("language", "today", "tomorrow", "target", "mode", "state", "condition"),
    [
        ("de", "Heute", "Morgen", "°C Soll", "Komfort", "EIN", "Bedeckt"),
        ("gsw", "Heute", "Morgen", "°C Soll", "Komfort", "EIN", "Bedeckt"),
        ("en", "Today", "Tomorrow", "°C Target", "Comfort", "ON", "Overcast"),
        ("fr", "Aujourd'hui", "Demain", "°C Consigne", "Confort", "MARCHE", "Couvert"),
        ("it", "Oggi", "Domani", "°C Impostata", "Comfort", "ON", "Coperto"),
        ("es", "Hoy", "Mañana", "°C Consigna", "Confort", "SÍ", "Cubierto"),
        ("unknown", "Today", "Tomorrow", "°C Target", "Comfort", "ON", "Overcast"),
    ],
)
def test_widgets_use_the_configured_language(language, today, tomorrow, target, mode, state, condition):
    from datetime import UTC

    agenda = widget("Terminliste", {"sources": [{"datapoint_id": "calendar"}], "show_empty_days": True})
    card = widget_card(agenda, {}, None, "de-CH", language, now=datetime(2027, 1, 4, 12, tzinfo=UTC))
    assert [day.label for day in card.agenda[:2]] == [today, tomorrow]
    thermostat = widget("RTR", {"mode_dp_id": "mode"}, "target")
    gauge = widget_card(thermostat, {"target": Reading(21), "mode": Reading(1)}, None, "de-CH", language).thermostat
    assert (gauge.target_label, gauge.mode) == (target, mode)
    value = widget("ValueDisplay", {}, "switch")
    assert widget_card(value, {"switch": Reading(True)}, None, "de-CH", language).value == state
    weather = widget_card(widget("Wetter", {}), {}, {"current": {"weather_code": 3}}, "de-CH", language)
    assert weather.lines == (condition,)


def test_thermostat_without_known_mode_shows_none():
    readings = {"target": Reading(21), "mode": Reading(1)}
    hidden = widget("RTR", {"mode_dp_id": "mode", "show_modes": False}, "target")
    assert widget_card(hidden, readings, None, "de-DE", "de").thermostat.mode == ""
    unknown = widget("RTR", {"mode_dp_id": "mode"}, "target")
    assert widget_card(unknown, readings | {"mode": Reading(99)}, None, "de-DE", "de").thermostat.mode == ""


def test_every_text_is_translated_into_every_language():
    from obs.datetime_format import SUPPORTED_LANGUAGES
    from obs.eink_i18n import _LABELS, label

    for key in _LABELS:
        for language in SUPPORTED_LANGUAGES:
            text = label(key, language)
            assert text and ("{n}" in text) == (key == "no_events")


@pytest.mark.parametrize(
    ("value", "calculation", "expected"),
    [
        (-5, "% 3", "-2"),
        (5, "% -3", "2"),
        (-6, "% 3", "0"),
        (10, "* -(2 + 1) / +4", "-7.5"),
        (10, "- 2e0", "8"),
        # Not computable: the value stays as it is.
        *((10, formula, "10") for formula in ("** 2", "// 3", "/ 0", "% 0", "(3)", "+", "* 1e400", "* 2j")),
    ],
)
def test_calculations_match_the_visu(value, calculation, expected):
    config = {"rules": [{"fn": "default", "calculation": calculation, "decimals": 1 if "." in expected else 0}]}
    assert widget_card(widget("ValueDisplay", config, "dp"), {"dp": Reading(value)}, None, "de-CH", "de").value == expected


def test_incomplete_today_keeps_the_forecast_for_tomorrow():
    daily = {
        "time": ["2026-07-06", "2026-07-07", "2026-07-08", "2026-07-09"],
        "temperature_2m_max": [None, 21, None, 23],
        "temperature_2m_min": [16, 17, 18, 19],
    }
    payload = {"timezone": "Europe/Zurich", "current": {"temperature_2m": 20}, "daily": daily}
    card = widget_card(widget("Wetter", {"forecast_days": 2}), {}, payload, "de-CH", "de")
    assert [day.high for day in card.forecast] == ["21°C", "23°C"]
