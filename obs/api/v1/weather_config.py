"""Die gemerkte OpenWeatherMap-URL des Wetter-Widgets bleibt beim Editor (#982).

Steht ein Wetter-Widget auf Open-Meteo oder MeteoSwiss, speichert der Editor die
zuvor eingegebene OpenWeatherMap-URL in ``openweathermap_url``, damit ein Wechsel
zurück sie wiederfindet. Diese URL trägt den API-Key (``appid``), wird zur Anzeige
aber nicht gebraucht. Antworten an Clients, die die Seite nicht bearbeiten dürfen,
enthalten das Feld deshalb nicht.

Speichert jemand eine Seite, in der das Feld fehlt, bleibt der gespeicherte Wert
desselben Widgets erhalten (zugeordnet über die Widget-ID bzw. die ID des
Mini-Widgets im Grundriss). Ein bewusst geleertes Feld kommt als ``""`` an und
wird übernommen.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from obs.models.visu import PageConfig

INACTIVE_URL_FIELD = "openweathermap_url"


def _is_weather_widget(widget_type: Any) -> bool:
    return str(widget_type or "").replace("_", "").casefold() == "wetter"


def _iter_weather_configs(widgets: Any, prefix: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], dict[str, Any]]]:
    """(Schlüssel, Config) aller Wetter-Widgets, auch als Mini-Widget im Grundriss."""
    if not isinstance(widgets, list):
        return
    for index, widget in enumerate(widgets):
        if not isinstance(widget, dict):
            continue
        config = widget.get("config")
        if not isinstance(config, dict):
            continue
        widget_id = widget.get("id")
        key = (*prefix, str(widget_id) if widget_id else f"#{index}")
        if _is_weather_widget(widget.get("type", widget.get("widgetType"))):
            yield key, config
        yield from _iter_weather_configs(config.get("miniWidgets"), key)


def strip_inactive_weather_urls(page_config: PageConfig) -> PageConfig:
    """Kopie der Seite ohne ``openweathermap_url``; unverändert, wenn keins vorkommt."""
    data = page_config.model_dump(mode="json")
    changed = False
    for _key, config in _iter_weather_configs(data.get("widgets")):
        if INACTIVE_URL_FIELD in config:
            del config[INACTIVE_URL_FIELD]
            changed = True
    return PageConfig.model_validate(data) if changed else page_config


def restore_inactive_weather_urls(page_config: PageConfig, stored: PageConfig | None) -> PageConfig:
    """Übernimmt ``openweathermap_url`` aus *stored*, wo es in *page_config* fehlt."""
    if stored is None:
        return page_config
    stored_urls = {
        key: config[INACTIVE_URL_FIELD]
        for key, config in _iter_weather_configs(stored.model_dump(mode="json").get("widgets"))
        if INACTIVE_URL_FIELD in config
    }
    if not stored_urls:
        return page_config
    data = page_config.model_dump(mode="json")
    changed = False
    for key, config in _iter_weather_configs(data.get("widgets")):
        if INACTIVE_URL_FIELD not in config and key in stored_urls:
            config[INACTIVE_URL_FIELD] = stored_urls[key]
            changed = True
    return PageConfig.model_validate(data) if changed else page_config
