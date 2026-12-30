"""Content for the supported Visu widgets in the monochrome layout."""

from __future__ import annotations

import json
import math
import operator
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from html import unescape
from itertools import zip_longest
from time import time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from obs.datetime_format import format_datetime
from obs.models.visu import WidgetInstance
from obs.regional_format import format_number

SUPPORTED_WIDGETS = frozenset({"ValueDisplay", "Info", "Text", "Wetter", "RTR", "Terminliste"})
EMPTY = "—"
_OPERATORS = {"eq": operator.eq, "lt": operator.lt, "lte": operator.le, "gt": operator.gt, "gte": operator.ge}
_DECIMAL_PREFIX = re.compile(r"^[\s]*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)")
_TEXT_SIZES = {"xs": 12, "sm": 14, "base": 17, "lg": 20, "xl": 24, "2xl": 28}


@dataclass(frozen=True)
class Reading:
    value: Any = None
    unit: str = ""


@dataclass(frozen=True)
class ForecastDay:
    weekday: str
    icon: str
    high: str
    low: str
    rain: str = ""


@dataclass(frozen=True)
class ThermostatGauge:
    target: str
    actual: str
    target_label: str
    actual_label: str
    minimum: str
    maximum: str
    target_fraction: float | None
    actual_fraction: float | None
    mode: str = ""


@dataclass(frozen=True)
class AgendaDay:
    label: str
    events: tuple[str, ...]
    today: bool = False


@dataclass(frozen=True)
class Card:
    title: str = ""
    value: str = ""
    lines: tuple[str, ...] = ()
    align: str = "left"
    text_size: int = 15
    text: str | None = None
    weather_icon: str = ""
    forecast: tuple[ForecastDay, ...] = ()
    attribution: str = ""
    thermostat: ThermostatGauge | None = None
    agenda: tuple[AgendaDay, ...] = ()


def _text(value: Any) -> str:
    return str(value).strip()[:4000] if value is not None else ""


def count(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        return max(minimum, min(maximum, int(value)))
    except (TypeError, ValueError, OverflowError):
        return default


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    match = _DECIMAL_PREFIX.match(_text(value))
    return float(match[1]) if match else None


def _value(value: Any, decimals: Any, region: str, language: str) -> str:
    if value is None:
        return EMPTY
    if isinstance(value, bool):
        return ("EIN" if value else "AUS") if language == "de" else ("ON" if value else "OFF")
    if isinstance(value, (int, float)):
        return format_number(value, region, decimals=count(decimals, 1, 0, 12))
    return _text(value) or EMPTY


def _display_rule(config: dict, value: Any) -> dict:
    rules = config.get("rules")
    if not isinstance(rules, list):
        return {}
    fallback = {}
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        condition = _text(rule.get("fn"))
        if condition == "default":
            fallback = fallback or rule
        elif value is not None and condition in _OPERATORS:
            left, right = _number(value), _number(rule.get("threshold"))
            if left is not None and right is not None:
                if _OPERATORS[condition](left, right):
                    return rule
            elif condition == "eq" and _text(value).lower() == _text(rule.get("threshold")).lower():
                return rule
    return fallback


def _calculate(value: Any, formula: Any) -> Any:
    suffix = _text(formula)
    if type(value) not in (int, float) or not re.fullmatch(r"[\d.\s+\-*/%()eE]{1,80}", suffix) or "**" in suffix or "//" in suffix:
        return value
    from obs.logic.executor import ExecutionError, GraphExecutor

    try:
        result = GraphExecutor._safe_eval(f"x {suffix}", {"x": value})
        return result if type(result) in (int, float) and math.isfinite(result) else value
    except (ExecutionError, OverflowError):
        return value


def _join(*parts: str) -> str:
    return " ".join(part for part in parts if part)


def _reading(readings: Mapping[str, Reading], identifier: Any) -> Reading:
    return readings.get(_text(identifier), Reading())


def _value_display(widget: WidgetInstance, readings: Mapping[str, Reading], region: str, language: str) -> Card:
    config = widget.config
    primary = _reading(readings, widget.datapoint_id)
    rule = _display_rule(config, primary.value)
    result = _calculate(primary.value, rule.get("calculation"))
    if result is not None and rule.get("output_type") == "text":
        text = _text(rule.get("text")) or EMPTY
    else:
        text = _value(result, rule.get("decimals"), region, language)
    postfix = _text(rule.get("postfix"))
    if not postfix and type(result) in (int, float) and rule.get("output_type") != "text":
        postfix = primary.unit
    lines = ()
    if secondary_id := config.get("secondary_dp_id"):
        secondary = _reading(readings, secondary_id)
        lines = (
            _join(_text(config.get("secondary_label")), _value(secondary.value, config.get("secondary_decimals"), region, language), secondary.unit),
        )
    return Card(_text(config.get("label")) or widget.name, _join(_text(rule.get("prefix")), text, postfix), lines)


def _info(widget: WidgetInstance, readings: Mapping[str, Reading], region: str, language: str) -> Card:
    config = widget.config
    primary = _reading(readings, widget.datapoint_id)
    lines = []
    extras = config.get("extra_datapoints")
    for extra in extras if isinstance(extras, list) else []:
        if not isinstance(extra, dict) or not extra.get("id"):
            continue
        reading = _reading(readings, extra["id"])
        lines.append(
            _join(_text(extra.get("label")), _value(reading.value, extra.get("decimals"), region, language), _text(extra.get("unit")) or reading.unit)
        )
        if len(lines) == (3 if widget.h <= 2 else 6):
            break
    return Card(
        _text(config.get("label")) or widget.name,
        _join(_value(primary.value, config.get("decimals"), region, language), primary.unit or _text(config.get("unit"))),
        tuple(lines),
    )


def _plain_markdown(content: str) -> str:
    content = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", content)
    content = re.sub(r"(?m)^[ \t]{0,3}(?:#{1,6}[ \t]+|>[ \t]?|```[^\n]*$)", "", content)
    content = re.sub(r"(?m)^[ \t]*[-*+][ \t]+", "• ", content)
    content = re.sub(r"(\*\*|__|~~|`|(?<!\w)\*)(\S(?:[^\n]*?\S)?)\1", r"\2", content)
    return unescape(content).strip()


def _weather_condition(current: dict, language: str) -> str:
    conditions = current.get("weather")
    if isinstance(conditions, list) and conditions and isinstance(conditions[0], dict):
        return _text(conditions[0].get("description"))
    code = count(current.get("weather_code"), -1, -1, 99)
    categories = {
        0: ("Klar", "Clear"),
        1: ("Überwiegend klar", "Mainly clear"),
        2: ("Teilweise bewölkt", "Partly cloudy"),
        3: ("Bedeckt", "Overcast"),
        48: ("Nebel", "Fog"),
        57: ("Nieselregen", "Drizzle"),
        67: ("Regen", "Rain"),
        77: ("Schnee", "Snow"),
        82: ("Schauer", "Showers"),
        86: ("Schneeschauer", "Snow showers"),
        99: ("Gewitter", "Thunderstorms"),
    }
    if code < 0:
        return ""
    return next(labels[language != "de"] for maximum, labels in categories.items() if code <= maximum)


def _timezone(name: Any):
    try:
        return ZoneInfo(_text(name) or "UTC")
    except (ValueError, ZoneInfoNotFoundError):
        return UTC


def _weather_time(value: Any, zone: Any, pattern: str, language: str) -> str:
    tz = _timezone(zone)
    try:
        if type(value) in (int, float):
            date = datetime.fromtimestamp(value, tz)
        else:
            date = datetime.fromisoformat(_text(value))
        return format_datetime(date, pattern, language)
    except (OSError, ValueError, OverflowError):
        return ""


_METRICS = (
    ("feels_like", True, "apparent_temperature", "feels_like", "Gefühlt", "Feels like", "temperature"),
    ("humidity", True, "relative_humidity_2m", "humidity", "Feuchte", "Humidity", "%"),
    ("wind", True, "wind_speed_10m", "wind_speed", "Wind", "Wind", "speed"),
    ("pressure", False, "pressure_msl", "pressure", "Druck", "Pressure", "hPa"),
    ("uvi", False, "uv_index", "uvi", "UV", "UV", ""),
    ("clouds", False, "cloud_cover", "clouds", "Wolken", "Clouds", "%"),
    ("visibility", False, "visibility", "visibility", "Sicht", "Visibility", "m"),
)


def _forecast_days(daily: Any) -> list[dict]:
    if isinstance(daily, list):
        return [day for day in daily[:8] if isinstance(day, dict)]
    if not isinstance(daily, dict):
        return []
    columns = ("time", "temperature_2m_min", "temperature_2m_max", "precipitation_probability_max", "weather_code", "sunrise", "sunset")
    series = [daily.get(name) if isinstance(daily.get(name), list) else [] for name in columns]
    return [dict(zip(columns, values, strict=True)) for values in zip_longest(*(column[:8] for column in series))]


def _weather_symbol(data: dict) -> str:
    conditions = data.get("weather")
    if isinstance(conditions, list) and conditions and isinstance(conditions[0], dict):
        icon = _text(conditions[0].get("icon"))
        if icon == "01n":
            return "moon"
        return {
            "01": "sun",
            "02": "partly",
            "03": "cloud",
            "04": "cloud",
            "09": "rain",
            "10": "rain",
            "11": "storm",
            "13": "snow",
            "50": "fog",
        }.get(icon[:2], "thermometer")
    code = count(data.get("weather_code"), -1, -1, 99)
    if code == 0:
        return "moon" if data.get("is_day") == 0 else "sun"
    if code in {1, 2}:
        return "partly"
    if code == 3:
        return "cloud"
    if code in {45, 48}:
        return "fog"
    if 71 <= code <= 77 or code in {85, 86}:
        return "snow"
    if code >= 95:
        return "storm"
    if 51 <= code <= 67 or 80 <= code <= 82:
        return "rain"
    return "thermometer"


def _weather_round(value: Any) -> int | None:
    if type(value) in (int, float) and math.isfinite(value):
        return math.floor(value + 0.5)
    return None


def _temperatures(day: dict) -> tuple[int | None, int | None]:
    temp = day.get("temp") if isinstance(day.get("temp"), dict) else {}
    return _weather_round(day.get("temperature_2m_max", temp.get("max"))), _weather_round(day.get("temperature_2m_min", temp.get("min")))


def _weather_forecast(days: list[dict], zone: Any, config: dict, degree: str, language: str) -> tuple[ForecastDay, ...]:
    # The Visu's daily series includes today at index 0. Preserve each record's
    # association between date, high, low, precipitation and condition.
    valid = [(day, *_temperatures(day)) for day in days if day.get("time", day.get("dt")) is not None]
    valid = [(day, high, low) for day, high, low in valid if high is not None and low is not None]
    forecasts = []
    for day, high, low in valid[1 : 1 + count(config.get("forecast_days"), 4, 1, 7)]:
        weekday = _weather_time(day.get("time", day.get("dt")), zone, "EEE", language).rstrip(".")
        if not weekday:
            continue
        rain = day.get("precipitation_probability_max")
        if rain is None and type(rate := day.get("pop")) in (int, float):
            rain = rate * 100
        percent = _weather_round(rain)
        forecasts.append(
            ForecastDay(
                weekday,
                _weather_symbol(day),
                f"{high}{degree}",
                f"{low}{degree}",
                f"{percent} %" if percent and config.get("show_forecast_precipitation", True) is True else "",
            )
        )
    return tuple(forecasts)


def _weather(widget: WidgetInstance, payload: Any, region: str, language: str) -> Card:
    config = widget.config
    title = _text(config.get("label")) or widget.name or ("Wetter" if language == "de" else "Weather")
    if not isinstance(payload, dict) or not isinstance(current := payload.get("current"), dict):
        return Card(title, EMPTY)
    if not config.get("label") and not widget.name and (zone_name := _text(payload.get("timezone"))):
        title = zone_name.rsplit("/", 1)[-1].replace("_", " ")
    imperial = config.get("units") == "imperial"
    degree = "°F" if imperial else "°C"
    speed = "mph" if imperial else "m/s"

    def numeric(value, places=0):
        return _value(value, places, region, language)

    temperature = _weather_round(current.get("temperature_2m", current.get("temp")))
    lines = []
    if condition := _weather_condition(current, language):
        lines.append(condition)
    for option, default, meteo, owm, german, english, unit in _METRICS:
        value = current.get(meteo, current.get(owm))
        if config.get(f"show_{option}", default) is not True or type(value) not in (int, float):
            continue
        decimals = int(option in {"wind", "uvi", "visibility"})
        if option == "visibility":
            value, unit = value / 1000, "km"
        lines.append(
            _join(german if language == "de" else english, numeric(value, decimals), {"temperature": degree, "speed": speed}.get(unit, unit))
        )
    days = _forecast_days(payload.get("daily"))
    zone = payload.get("timezone")
    if config.get("show_sunrise_sunset") is True:
        day = days[0] if days else {}
        times = [_weather_time(current.get(key, day.get(key)), zone, "HH:mm", language) for key in ("sunrise", "sunset")]
        if any(times):
            lines.append(_join("Auf-/Untergang" if language == "de" else "Sunrise/sunset", *times))
    if config.get("show_alerts", True) is True and isinstance(payload.get("alerts"), list):
        now = time()
        for alert in payload["alerts"]:
            if isinstance(alert, dict) and type(alert.get("end")) in (int, float) and alert["end"] > now and alert.get("event"):
                lines.append(_text(alert["event"]))
    forecast = _weather_forecast(days, zone, config, degree, language) if config.get("show_forecast", True) is True else ()
    provider = config.get("provider")
    attribution = ""
    if provider in ("open-meteo", "meteoswiss") or "temperature_2m" in current:
        attribution = "Open-Meteo.com (CC BY 4.0)"
        if provider == "meteoswiss":
            attribution += " · MeteoSwiss"
    return Card(
        title,
        f"{temperature}{degree}" if temperature is not None else EMPTY,
        tuple(lines),
        weather_icon=_weather_symbol(current),
        forecast=forecast,
        attribution=attribution,
    )


_HEATING_MODES = {
    0: ("Auto", "Auto"),
    1: ("Komfort", "Comfort"),
    2: ("Standby", "Standby"),
    3: ("Economy", "Economy"),
    4: ("Frostschutz", "Frost protection"),
}
_AC_MODES = {
    0: ("Automatik", "Automatic"),
    1: ("Heizen", "Heating"),
    3: ("Kühlen", "Cooling"),
    6: ("Aus", "Off"),
    9: ("Nur Lüfter", "Fan only"),
    14: ("Entfeuchten", "Dehumidifying"),
}


def _finite(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and math.isfinite(number) else None


def _thermostat(widget: WidgetInstance, readings: Mapping[str, Reading], region: str, language: str) -> Card:
    config = widget.config
    feedback = _reading(readings, widget.status_datapoint_id)
    source = feedback if _finite(feedback.value) is not None else _reading(readings, widget.datapoint_id)
    target = _finite(source.value)
    actual = _finite(_reading(readings, config.get("actual_temp_dp_id")).value)
    minimum, maximum = _finite(config.get("min_temp")), _finite(config.get("max_temp"))
    minimum = 5 if minimum is None else minimum
    maximum = 35 if maximum is None else maximum
    target_offset = _finite(config.get("setpoint_offset")) or 0
    actual_offset = _finite(config.get("actual_offset")) or 0
    shown_target = target + target_offset if target is not None else None
    shown_actual = actual + actual_offset if actual is not None else None
    decimals = count(config.get("decimals"), 1, 0, 12)
    unit = source.unit or "°C"

    def fraction(value: float | None) -> float | None:
        return max(0, min(1, (value - minimum) / (maximum - minimum))) if value is not None and maximum > minimum else None

    modes = _AC_MODES if config.get("variant") == "ac" else _HEATING_MODES
    mode = _finite(_reading(readings, config.get("mode_dp_id")).value)
    labels = modes.get(mode, ("", "")) if config.get("show_modes", True) else ("", "")
    target_label, actual_label = ("Soll", "Ist") if language == "de" else ("Target", "Actual")
    gauge = ThermostatGauge(
        _value(shown_target, decimals, region, language),
        _join(_value(shown_actual, decimals, region, language), unit) if shown_actual is not None else EMPTY,
        _join(unit, target_label),
        actual_label,
        f"{format_number(int(minimum) if int(minimum) == minimum else minimum, region)}°",
        f"{format_number(int(maximum) if int(maximum) == maximum else maximum, region)}°",
        fraction(target),
        fraction(shown_actual),
        labels[language != "de"],
    )
    return Card(_text(config.get("label")) or widget.name, thermostat=gauge)


def calendar_sources(widget: WidgetInstance) -> tuple[str, ...]:
    sources = widget.config.get("sources")
    if not isinstance(sources, list):
        return ()
    return tuple(
        source["datapoint_id"]
        for source in sources
        if isinstance(source, dict) and isinstance(source.get("datapoint_id"), str) and source["datapoint_id"]
    )


def _calendar_events(value: Any) -> Iterable[tuple[date, str, str, str]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return
    if not isinstance(value, list):
        return
    for row in value:
        if not isinstance(row, list) or not row or not isinstance(row[0], str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row[0]):
            continue
        try:
            day = date.fromisoformat(row[0])
        except ValueError:
            continue
        yield day, _text(row[1]) if len(row) > 1 else "", _text(row[3]) if len(row) > 3 else "", _text(row[4]) if len(row) > 4 else ""


def _agenda(widget: WidgetInstance, readings: Mapping[str, Reading], language: str, timezone: str, now: datetime | None) -> Card:
    config = widget.config
    name = _text(config.get("label")) or widget.name
    days = count(config.get("days"), 7, 1, 366)
    today = (now or datetime.now(UTC)).astimezone(_timezone(timezone)).date()
    dates = [today + timedelta(days=offset) for offset in range(days)]
    groups: dict[date, list[tuple[str, str]]] = {day: [] for day in dates}
    sources = calendar_sources(widget)
    for source in sources:
        for day, start, summary, location in _calendar_events(_reading(readings, source).value):
            if day in groups:
                text = _join(
                    start if config.get("show_time", True) else "", summary, f"({location})" if location and config.get("show_location") else ""
                )
                groups[day].append((start, text or EMPTY))
    if not sources:
        return Card(name, lines=("Keine Kalenderquelle gewählt" if language == "de" else "No calendar source selected",))
    pattern = _text(config.get("date_pattern")) or "EEE dd.MM.yy"
    separator = {"newline": None, "semicolon": "; ", "star": " * "}.get(_text(config.get("separator")), "; ")
    agenda = []
    for offset, (day, events) in enumerate(groups.items()):
        if not events and not config.get("show_empty_days"):
            continue
        if offset == 0:
            label = "Heute" if language == "de" else "Today"
        elif offset == 1:
            label = "Morgen" if language == "de" else "Tomorrow"
        else:
            label = format_datetime(datetime.combine(day, datetime.min.time()), pattern, language)
        texts = tuple(text for _, text in sorted(events, key=lambda event: event[0])) or (EMPTY,)
        agenda.append(AgendaDay(label, (separator.join(texts),) if separator is not None else texts, offset == 0))
    if not agenda:
        return Card(name, lines=((f"Keine Termine in den nächsten {days} Tagen" if language == "de" else f"No events in the next {days} days"),))
    return Card(name, agenda=tuple(agenda))


def widget_card(
    widget: WidgetInstance,
    readings: Mapping[str, Reading],
    weather: Any,
    region: str,
    language: str,
    *,
    timezone: str = "Europe/Zurich",
    now: datetime | None = None,
) -> Card:
    if widget.type == "ValueDisplay":
        return _value_display(widget, readings, region, language)
    if widget.type == "Info":
        return _info(widget, readings, region, language)
    if widget.type == "Wetter":
        return _weather(widget, weather, region, language)
    if widget.type == "RTR":
        return _thermostat(widget, readings, region, language)
    if widget.type == "Terminliste":
        return _agenda(widget, readings, language, timezone, now)
    config = widget.config
    return Card(
        align=_text(config.get("align")),
        text_size=_TEXT_SIZES.get(_text(config.get("fontSize")), 17),
        text=_plain_markdown(_text(config.get("content"))),
    )
