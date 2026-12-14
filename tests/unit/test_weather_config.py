"""Gemerkte OpenWeatherMap-URL des Wetter-Widgets nur für den Editor (#982)."""

from __future__ import annotations

from obs.api.v1.weather_config import restore_inactive_weather_urls, strip_inactive_weather_urls
from obs.models.visu import PageConfig

OWM = "https://api.openweathermap.org/data/3.0/onecall?lat=47&lon=8&appid=SECRET"
METEO = "https://api.open-meteo.com/v1/forecast?latitude=47&longitude=8"


def _page(*widgets: dict) -> PageConfig:
    return PageConfig.model_validate({"widgets": list(widgets)})


def _weather(widget_id: str, **config) -> dict:
    return {"id": widget_id, "type": "Wetter", "config": config}


def _floorplan(widget_id: str, *minis: dict) -> dict:
    return {"id": widget_id, "type": "Grundriss", "config": {"miniWidgets": list(minis)}}


def _mini(mini_id: str | None, widget_type: str, **config) -> dict:
    mini: dict = {"widgetType": widget_type, "config": config}
    if mini_id is not None:
        mini["id"] = mini_id
    return mini


def _configs(page: PageConfig) -> list[dict]:
    return [w.config for w in page.widgets]


def test_strip_removes_the_field_from_weather_and_floorplan_widgets():
    page = _page(
        _weather("w1", provider="open-meteo", url=METEO, openweathermap_url=OWM),
        _floorplan("f1", _mini("m1", "Wetter", url=METEO, openweathermap_url=OWM)),
    )

    stripped = strip_inactive_weather_urls(page)

    assert stripped is not page
    assert _configs(stripped)[0] == {"provider": "open-meteo", "url": METEO}
    assert _configs(stripped)[1]["miniWidgets"][0]["config"] == {"url": METEO}
    assert "SECRET" not in stripped.model_dump_json()
    # Das Original bleibt unverändert.
    assert _configs(page)[0]["openweathermap_url"] == OWM


def test_strip_returns_the_same_page_when_nothing_to_remove():
    page = _page(
        _weather("w1", url=OWM),
        {"id": "x", "type": "Text", "config": {"openweathermap_url": "not a weather widget"}},
    )

    assert strip_inactive_weather_urls(page) is page


def test_strip_skips_malformed_mini_widgets():
    page = _page(
        {"id": "f1", "type": "Grundriss", "config": {"miniWidgets": ["kaputt", {"widgetType": "Wetter", "config": None}]}},
        {"id": "f2", "type": "Grundriss", "config": {"miniWidgets": "kaputt"}},
    )

    assert strip_inactive_weather_urls(page) is page


def test_restore_keeps_the_stored_url_where_the_field_is_missing():
    stored = _page(
        _weather("w1", provider="meteoswiss", url=METEO, openweathermap_url=OWM),
        _floorplan("f1", _mini(None, "wetter", url=METEO, openweathermap_url=OWM)),
    )
    incoming = _page(
        _weather("w1", provider="meteoswiss", url=METEO),
        _floorplan("f1", _mini(None, "wetter", url=METEO)),
    )

    restored = restore_inactive_weather_urls(incoming, stored)

    assert _configs(restored)[0]["openweathermap_url"] == OWM
    assert _configs(restored)[1]["miniWidgets"][0]["config"]["openweathermap_url"] == OWM


def test_restore_accepts_a_deliberately_cleared_or_changed_value():
    stored = _page(_weather("w1", url=METEO, openweathermap_url=OWM))
    incoming = _page(_weather("w1", url=METEO, openweathermap_url=""))

    assert restore_inactive_weather_urls(incoming, stored) is incoming


def test_restore_does_not_move_the_url_to_another_widget():
    stored = _page(_weather("w1", url=METEO, openweathermap_url=OWM))
    incoming = _page(_weather("w2", url=METEO))

    assert restore_inactive_weather_urls(incoming, stored) is incoming


def test_restore_without_stored_page_or_stored_url_changes_nothing():
    incoming = _page(_weather("w1", url=METEO))

    assert restore_inactive_weather_urls(incoming, None) is incoming
    assert restore_inactive_weather_urls(incoming, _page(_weather("w1", url=OWM))) is incoming
