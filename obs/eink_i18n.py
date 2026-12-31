"""Texts drawn onto e-ink displays, in every language OBS can be set to.

The displays are rendered by the backend, so the locale files of the two
frontends are not available here.
"""

from __future__ import annotations

_LANGUAGES = ("de", "en", "fr", "it", "es")
# Swiss German has no vocabulary of its own here and must not fall back to English.
_ALIASES = {"gsw": "de"}

# One column per entry in _LANGUAGES.
_LABELS: dict[str, tuple[str, str, str, str, str]] = {
    "on": ("EIN", "ON", "MARCHE", "ON", "SÍ"),
    "off": ("AUS", "OFF", "ARRÊT", "OFF", "NO"),
    "weather": ("Wetter", "Weather", "Météo", "Meteo", "Tiempo"),
    "clear": ("Klar", "Clear", "Dégagé", "Sereno", "Despejado"),
    "mainly_clear": ("Überwiegend klar", "Mainly clear", "Plutôt dégagé", "Prevalentemente sereno", "Mayormente despejado"),
    "partly_cloudy": ("Teilweise bewölkt", "Partly cloudy", "Partiellement nuageux", "Parzialmente nuvoloso", "Parcialmente nublado"),
    "overcast": ("Bedeckt", "Overcast", "Couvert", "Coperto", "Cubierto"),
    "fog": ("Nebel", "Fog", "Brouillard", "Nebbia", "Niebla"),
    "drizzle": ("Nieselregen", "Drizzle", "Bruine", "Pioviggine", "Llovizna"),
    "rain": ("Regen", "Rain", "Pluie", "Pioggia", "Lluvia"),
    "snow": ("Schnee", "Snow", "Neige", "Neve", "Nieve"),
    "showers": ("Schauer", "Showers", "Averses", "Rovesci", "Chubascos"),
    "snow_showers": ("Schneeschauer", "Snow showers", "Averses de neige", "Rovesci di neve", "Chubascos de nieve"),
    "thunderstorms": ("Gewitter", "Thunderstorms", "Orages", "Temporali", "Tormentas"),
    "feels_like": ("Gefühlt", "Feels like", "Ressenti", "Percepita", "Sensación"),
    "humidity": ("Feuchte", "Humidity", "Humidité", "Umidità", "Humedad"),
    "wind": ("Wind", "Wind", "Vent", "Vento", "Viento"),
    "pressure": ("Druck", "Pressure", "Pression", "Pressione", "Presión"),
    "uvi": ("UV", "UV", "UV", "UV", "UV"),
    "clouds": ("Wolken", "Clouds", "Nuages", "Nuvole", "Nubes"),
    "visibility": ("Sicht", "Visibility", "Visibilité", "Visibilità", "Visibilidad"),
    "sun_times": ("Auf-/Untergang", "Sunrise/sunset", "Lever/coucher", "Alba/tramonto", "Salida/puesta"),
    "target": ("Soll", "Target", "Consigne", "Impostata", "Consigna"),
    "actual": ("Ist", "Actual", "Mesurée", "Attuale", "Actual"),
    "mode_auto": ("Auto", "Auto", "Auto", "Auto", "Auto"),
    "mode_comfort": ("Komfort", "Comfort", "Confort", "Comfort", "Confort"),
    "mode_standby": ("Standby", "Standby", "Veille", "Standby", "En espera"),
    "mode_economy": ("Economy", "Economy", "Éco", "Eco", "Eco"),
    "mode_frost": ("Frostschutz", "Frost protection", "Hors gel", "Antigelo", "Antihielo"),
    "mode_automatic": ("Automatik", "Automatic", "Automatique", "Automatico", "Automático"),
    "mode_heating": ("Heizen", "Heating", "Chauffage", "Riscaldamento", "Calefacción"),
    "mode_cooling": ("Kühlen", "Cooling", "Refroidissement", "Raffreddamento", "Refrigeración"),
    "mode_off": ("Aus", "Off", "Arrêt", "Spento", "Apagado"),
    "mode_fan": ("Nur Lüfter", "Fan only", "Ventilation seule", "Solo ventola", "Solo ventilador"),
    "mode_dry": ("Entfeuchten", "Dehumidifying", "Déshumidification", "Deumidificazione", "Deshumidificación"),
    "today": ("Heute", "Today", "Aujourd'hui", "Oggi", "Hoy"),
    "tomorrow": ("Morgen", "Tomorrow", "Demain", "Domani", "Mañana"),
    "no_calendar": (
        "Keine Kalenderquelle gewählt",
        "No calendar source selected",
        "Aucune source de calendrier sélectionnée",
        "Nessuna sorgente calendario selezionata",
        "Ninguna fuente de calendario seleccionada",
    ),
    "no_events": (
        "Keine Termine in den nächsten {n} Tagen",
        "No events in the next {n} days",
        "Aucun événement dans les {n} prochains jours",
        "Nessun evento nei prossimi {n} giorni",
        "Sin eventos en los próximos {n} días",
    ),
    "no_history": (
        "Keine Verlaufsdaten",
        "No history data",
        "Aucune donnée d'historique",
        "Nessun dato storico",
        "Sin datos históricos",
    ),
    "page_pending": (
        "Verbunden. Die Seite wird vorbereitet und erscheint in Kürze.",
        "Connected. The page is being prepared and will appear shortly.",
        "Connecté. La page est en préparation et s'affichera sous peu.",
        "Connesso. La pagina è in preparazione e apparirà a breve.",
        "Conectado. La página se está preparando y aparecerá en breve.",
    ),
    "page_failed": (
        "Die Seite konnte nicht dargestellt werden. Details stehen im OBS-Log.",
        "The page could not be rendered. See the OBS log for details.",
        "La page n'a pas pu être affichée. Détails dans le journal OBS.",
        "Impossibile visualizzare la pagina. Dettagli nel log di OBS.",
        "No se pudo mostrar la página. Detalles en el registro de OBS.",
    ),
}


def label(key: str, language: str) -> str:
    language = _ALIASES.get(language, language)
    return _LABELS[key][_LANGUAGES.index(language if language in _LANGUAGES else "en")]
