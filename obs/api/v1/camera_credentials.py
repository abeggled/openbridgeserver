"""Zugangsdaten des Kamera-Widgets bleiben auf dem Server (#1504).

Das Kamera-Widget (Quelle „Kamera-URL“) speichert Basic-Auth-Passwort und API-Key
in seiner Konfiguration. Diese Werte gehen nur an Admins; alle anderen Clients
sehen ``REDACTED``. Der Kamera-Proxy liest die echten Werte selbst aus der
gespeicherten Seite.

Kommt eine Seite mit ``REDACTED`` zurück, bleibt der gespeicherte Wert erhalten,
zugeordnet über die Widget-ID (bzw. die ID des Mini-Widgets im Grundriss). Der
Wert bleibt nur erhalten, wenn das Ziel unverändert ist; wer die URL oder den
API-Key-Parameter ändert, kann die gespeicherten Zugangsdaten sonst an ein Ziel
seiner Wahl schicken.

Zugangsdaten, die direkt im Feld ``url`` stehen, deckt dieses Modul nicht ab (#1522).
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from typing import Any

from obs.api.v1.redaction import REDACTED
from obs.models.visu import PageConfig

# Geheimes Feld → Felder, die zusammen das Ziel dieses Geheimnisses bilden.
CAMERA_SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "password": ("url",),
    "apiKeyValue": ("url", "apiKeyParam"),
}


def is_camera_widget(widget: dict[str, Any]) -> bool:
    widget_type = widget.get("type", widget.get("widgetType"))
    return str(widget_type or "").lower() in {"kamera", "camera"}


def normalize_camera_auth_type(raw: Any) -> str:
    value = "".join(ch for ch in str(raw or "none").lower() if ch.isalnum())
    if value == "basic" or value.startswith("basicauth"):
        return "basic"
    if value == "apikey" or value.startswith("apikey"):
        return "apikey"
    return "none"


def _iter_widget_configs(widgets: Any, prefix: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], dict[str, Any], dict[str, Any]]]:
    """Liefert (Schlüssel, Widget, Config) für alle Widgets inkl. ``miniWidgets``."""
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
        yield key, widget, config
        yield from _iter_widget_configs(config.get("miniWidgets"), key)


def iter_camera_configs(page_config: Any) -> Iterator[tuple[tuple[str, ...], dict[str, Any]]]:
    """Alle Kamera-Konfigurationen einer Seite (dict oder JSON), auch in ``miniWidgets``."""
    if isinstance(page_config, str):
        try:
            page_config = json.loads(page_config)
        except json.JSONDecodeError:
            return
    if not isinstance(page_config, dict):
        return
    for key, widget, config in _iter_widget_configs(page_config.get("widgets")):
        if is_camera_widget(widget):
            yield key, config


def _secret_is_set(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def redact_camera_secrets(page_config: PageConfig) -> PageConfig:
    """Kopie der Seite, in der jedes gesetzte Kamera-Geheimnis ``REDACTED`` ist."""
    data = page_config.model_dump(mode="json")
    changed = False
    for _key, config in iter_camera_configs(data):
        for field in CAMERA_SECRET_FIELDS:
            if _secret_is_set(config.get(field)):
                config[field] = REDACTED
                changed = True
    return PageConfig.model_validate(data) if changed else page_config


def restore_camera_secrets(page_config: PageConfig, stored: PageConfig | None) -> PageConfig:
    """Ersetzt ``REDACTED`` durch den gespeicherten Wert desselben Widgets.

    Ohne passendes gespeichertes Widget oder bei geändertem Ziel wird das Feld
    geleert, damit nie der Platzhalter selbst als Passwort gespeichert wird.
    """
    data = page_config.model_dump(mode="json")
    stored_configs = dict(iter_camera_configs(stored.model_dump(mode="json"))) if stored is not None else {}
    changed = False
    for key, config in iter_camera_configs(data):
        for field, target_fields in CAMERA_SECRET_FIELDS.items():
            if config.get(field) != REDACTED:
                continue
            previous = stored_configs.get(key, {})
            same_target = bool(previous) and all(str(previous.get(name, "")).strip() == str(config.get(name, "")).strip() for name in target_fields)
            config[field] = previous.get(field, "") if same_target else ""
            changed = True
    return PageConfig.model_validate(data) if changed else page_config


def find_camera_config(page_config: Any, url: str, widget_path: Sequence[str] = ()) -> dict[str, Any] | None:
    """Kamera-Widget der Seite, dessen URL genau *url* ist.

    *widget_path* ist die Widget-ID, bei einem Mini-Widget im Grundriss zuerst die
    des Grundrisses. Damit trifft der Proxy genau das anfragende Widget, auch wenn
    mehrere Widgets dieselbe URL mit verschiedenen Zugangsdaten nutzen. Ohne Pfad
    (ältere Clients) gilt das erste Widget mit dieser URL.
    """
    expected = url.strip()
    if not expected:
        return None
    path = tuple(widget_path)
    for key, config in iter_camera_configs(page_config):
        if path and key != path:
            continue
        if str(config.get("url", "")).strip() == expected:
            return config
    return None
