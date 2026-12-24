"""Node definition for the ``countdown`` function block (Countdown, issue #1165)."""

from __future__ import annotations

from obs.logic.models import NodeTypeDef
from obs.logic.nodes.base import port

NODE_TYPE = NodeTypeDef(
    type="countdown",
    label="Countdown",
    category="timer",
    description="Zählt eine Restzeit herunter und gibt sie als Zahl und als Text aus; feuert bei Ablauf.",
    inputs=[
        port("start", "Start", "trigger"),
        port("hours", "Stunden", "number"),
        port("minutes", "Minuten", "number"),
        port("seconds", "Sekunden", "number"),
        port("stop", "Stopp", "trigger"),
        port("pause", "Pause", "boolean"),
        port("default_text", "Ruhetext", "string"),
    ],
    outputs=[
        port("hours", "Stunden", "number"),
        port("minutes", "Minuten", "number"),
        port("seconds", "Sekunden", "number"),
        port("text", "Text", "string"),
        port("remaining_s", "Restzeit (s)", "number"),
        port("percent", "Fortschritt (%)", "number"),
        port("running", "Läuft", "boolean"),
        port("finished", "Abgelaufen", "trigger"),
        port("aborted", "Abgebrochen", "trigger"),
    ],
    config_schema={
        "restart_policy": {
            "type": "string",
            "enum": ["restart", "ignore", "extend", "restart_if_longer"],
            "default": "restart",
        },
        "output_interval_s": {"type": "number", "default": 1, "min": 0.5},
        "text_format": {"type": "string", "enum": ["hh:mm:ss", "mm:ss", "auto"], "default": "hh:mm:ss"},
        "idle_text": {"type": "string", "default": "00:00:00"},
        "persist_state": {"type": "boolean", "default": True},
        "on_server_restart": {
            "type": "string",
            "enum": ["resume", "cancel"],
            "default": "resume",
            "visible_when": {"field": "persist_state", "not_in": [False]},
        },
    },
    color="#b45309",
    help_id="logic-block-countdown",
)
