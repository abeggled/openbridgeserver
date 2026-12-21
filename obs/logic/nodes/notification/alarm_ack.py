"""Node definition for the ``alarm_ack`` function block (Alarm mit Quittierung, #1588)."""

from __future__ import annotations

from obs.logic.models import NodeTypeDef
from obs.logic.nodes.base import port

NODE_TYPE = NodeTypeDef(
    type="alarm_ack",
    label="Alarm mit Quittierung",
    category="notification",
    description=(
        "Meldet einen aktiven Alarm wiederholt im eingestellten Intervall, bis er quittiert wird. "
        "Ein Alarm beginnt, wenn der Eingang Alarm wahr wird; die Quittierung zählt, wenn der Eingang "
        "Quittierung von falsch auf wahr wechselt. Ein neuer Alarm nach der Quittierung meldet wieder "
        "von vorn. Arbeitet über einen eigenen Scheduler, unabhängig von anderen Ereignissen im Graphen; "
        "ein offener Alarm übersteht einen Neustart und ein erneutes Speichern ohne neue Erstmeldung."
    ),
    inputs=[
        port("alarm", "Alarm", "boolean"),
        port("ack", "Quittierung", "trigger"),
        port("message", "Nachricht", "string"),
        port("interval", "Intervall (min)", "number"),
    ],
    outputs=[
        port("notify", "Melden", "trigger"),
        port("text", "Text", "string"),
        port("active", "Aktiv", "boolean"),
        port("unacked", "Unquittiert", "boolean"),
        port("count", "Anzahl", "number"),
        port("acked", "Quittiert", "trigger"),
    ],
    config_schema={
        "message": {
            "type": "string",
            "default": "Alarm",
            "label": "Meldungstext",
            "description": "Text jeder Meldung, solange der Eingang Nachricht nicht verbunden ist oder keinen Wert hat.",
        },
        "interval_min": {
            "type": "number",
            "default": 5,
            "min": 1,
            "label": "Wiederholintervall (Minuten)",
            "description": "Ein Wert am Eingang Intervall hat Vorrang.",
        },
        "max_repeats": {
            "type": "integer",
            "default": 0,
            "min": 0,
            "label": "Maximale Wiederholungen",
            "description": "0 = unbegrenzt. Die Erstmeldung zählt nicht als Wiederholung.",
        },
        "clear_mode": {
            "type": "string",
            "enum": ["latching", "auto"],
            "default": "latching",
            "label": "Alarm endet vor der Quittierung",
            "description": "latching: Der Alarm bleibt bis zur Quittierung bestehen. auto: Er erlischt mit dem Eingang Alarm.",
        },
        "ack_message": {
            "type": "string",
            "default": "",
            "label": "Meldung bei Quittierung",
            "description": "Leer = keine Meldung.",
        },
        "end_message": {
            "type": "string",
            "default": "",
            "label": "Meldung bei Alarmende",
            "description": "Leer = keine Meldung.",
        },
    },
    color="#e11d48",
    help_id="logic-block-alarm-ack",
)
