---
title: Visu-Widgets
---

# Visu-Widgets {#visu-widgets}

Widgets sind die Bausteine einer Visu-Seite. Sie werden im Visu-Editor aus der Palette auf die
Seite gezogen und im Eigenschaften-Panel rechts konfiguriert.

## Kamera {#widget-kamera}

Das **Kamera**-Widget zeigt ein Kamerabild. Unter **Quelle** gibt es zwei Arten:

- **Kamera-URL** — ein MJPEG-Stream, ein JPEG-Standbild mit Aktualisierungsintervall oder ein
  HLS-Stream (`.m3u8`) direkt von der Kamera, optional über den Proxy von OBS.
- **Kamera-Server (go2rtc / Frigate)** — ein Livestream von einer Instanz des Adapters
  [GO2RTC](../adapters/list#adapters-camera-servers) (go2rtc oder Frigate). Damit lassen sich auch
  RTSP-Kameras anzeigen, die ein Browser selbst nicht abspielen kann.

### HLS-Streams

Einen HLS-Stream (`.m3u8`) spielt das Widget in allen gängigen Browsern ab, nicht nur in Safari.
Die dafür nötige Bibliothek lädt die Visu erst, wenn ein HLS-Widget auf der Seite ist. Die
Kamera muss dem Browser dafür den Abruf von einer anderen Adresse erlauben (CORS); sonst bleibt
das Bild schwarz und die Konsole des Browsers meldet einen CORS-Fehler. Safari und iOS, die HLS
selbst abspielen können, fallen in diesem Fall auf ihre eigene Wiedergabe zurück, die kein CORS
braucht. Über den **Proxy** lässt
sich HLS nicht abspielen, weil er nur die Playlist weiterreicht, nicht die Videosegmente.

### Zugangsdaten

Unter **Authentifizierung** lassen sich Benutzername und Passwort (Basic Auth) oder ein API-Key
hinterlegen. Diese Zugangsdaten bleiben auf dem Server: Die Browser der Visu bekommen Passwort
und API-Key nie zu sehen, nur Administratoren sehen sie im Visu-Editor. Sobald Zugangsdaten
gesetzt sind, lädt das Widget das Bild deshalb immer über den Proxy von OBS, der sie selbst aus
der gespeicherten Seite liest. Ein **HLS-Stream mit Zugangsdaten** ist damit nicht möglich; für
geschützte Livestreams eignet sich die Quelle **Kamera-Server**.

Zugangsdaten, die direkt in der Kamera-URL stehen (`http://benutzer:passwort@…`), schützt das
nicht — dafür die Felder unter **Authentifizierung** verwenden.

### Kamera-Server

- **Kamera-Server**, **Kamera** — Instanz und, bei Frigate, die Kamera.
- **Stream in der Kachel** / **Stream im Vollbild** — typischerweise der Substream in der
  Kachel und der Hauptstream im Vollbild. Bei Frigate werden beide vorgeschlagen.
- **Übertragung** — *Automatisch* versucht WebRTC (geringste Verzögerung, direkt zwischen
  Kamera-Server und Browser) und fällt nach wenigen Sekunden auf MSE zurück. *Nur MSE*
  überspringt WebRTC.

Bis der Stream läuft, und wenn er ausfällt, zeigt das Widget ein Standbild; es verbindet sich
selbstständig neu. Unten rechts schaltet ein Knopf ins Vollbild, bei Streams mit Ton ein
weiterer den Ton ein. Ein verdecktes Widget oder ein Tab im Hintergrund hält den Stream an. Im
Visu-Editor zeigt das Widget nur das Standbild.

### Darstellung und Antippen

- **Seitenverhältnis**, **Bildanpassung** — Format und Einpassung des Bildes.
- **Beim Antippen** — öffnet eine andere Seite oder springt zur zuvor besuchten Seite zurück.
  Die Knöpfe für Vollbild und Ton lösen das nicht aus.

## Terminliste {#widget-terminliste}

Die **Terminliste** zeigt die Termine der nächsten Tage als Liste, ein Eintrag pro Tag:
**Heute**, **Morgen** und danach das Datum (z. B. `Mi. 15.07.26`), dahinter die Termine des
Tages. Termine mit Uhrzeit beginnen mit ihrer Startzeit, ganztägige Termine stehen vor den
anderen. Mehrere Kalender lassen sich in einem Widget zusammenführen, jeder in seiner eigenen
Farbe, etwa Abfuhrtermine orange und private Termine grün.

### Kalender anbinden

Das Widget liest keine Kalender-URL, sondern **Objekte**. Den Kalender lädt der Logikbaustein
[iCalendar](../logic/blocks-integration#logic-block-ical) auf dem Server. So bleibt auch eine
private Kalenderadresse geheim, denn die Konfiguration einer Visu-Seite kann jeder Betrachter
lesen.

1. Ein **Objekt** vom Typ `STRING` anlegen, z. B. „Kalender Abfuhr“. Beim Objekt
   **Historisierung aktiv** ausschalten: Jede Aktualisierung schreibt die komplette Terminliste, die
   Historie würde damit schnell wachsen.
2. Im Logikmodul einen Baustein **iCalendar** mit der ICS-Adresse des Kalenders anlegen. Bei
   Google Kalender steht sie in den Einstellungen des jeweiligen Kalenders unter *Kalender
   integrieren* (*Privatadresse im iCal-Format* oder, für öffentliche Kalender, *Öffentliche
   Adresse im iCal-Format*).
3. Einen **Filter** hinzufügen (ohne Muster passt er auf alle Termine) und dessen Ausgang
   **Array** mit einem Baustein **Objekt schreiben** auf das Objekt aus Schritt 1 verbinden. Am
   Schreibbaustein **Nur schreiben wenn Wert sich geändert hat** einschalten. Der
   Schreibbaustein legt das Array als JSON-Text im `STRING`-Objekt ab.
4. Im Visu-Editor das Widget **Terminliste** einfügen und das Objekt als Kalenderquelle wählen.

Für einen weiteren Kalender oder eine weitere Kategorie (z. B. ein Filter nur auf „Papier“)
wird je ein weiteres Objekt beschrieben und als zusätzliche Quelle eingetragen.

### Einstellungen

- **Beschriftung** — optionaler Titel über der Liste.
- **Kalenderquellen** — bis zu acht Objekte, je mit **Farbe** und **Name**. Der Name erscheint
  als Tooltip über dem Termin.
- **Anzahl Tage** — Zeitraum ab heute (1–366 Tage, Standard 7).
- **Trennzeichen** — trennt die Termine eines Tages: Semikolon, Stern oder Zeilenumbruch (je
  Termin eine Zeile).
- **Datumsformat** — Format für Tage ab übermorgen, mit denselben Platzhaltern wie unter
  [Zeitzone, Datums- und Zeitformat](../settings/general#settings-general), z. B.
  `EEE dd.MM.yy` → `Mi. 15.07.26` oder `EEEE d. MMMM` → `Mittwoch 15. Juli`.
- **Startzeit anzeigen**, **Ort anzeigen** — blenden Uhrzeit bzw. Ort des Termins ein oder aus.
- **Tage ohne Termine anzeigen** — listet auch freie Tage (mit „–“), statt sie auszulassen.

Die Termine werden in der Zeitzone des Servers ausgewertet. Um Mitternacht rückt die Liste
selbstständig weiter.

## Wetter {#widget-wetter}

Das **Wetter**-Widget zeigt das aktuelle Wetter und eine Tagesvorhersage für einen Ort: Symbol,
Temperatur und Beschreibung, darunter wahlweise gefühlte Temperatur, Luftfeuchtigkeit, Wind,
Luftdruck, UV-Index, Bewölkung, Sichtweite und Sonnenauf-/-untergang, dazu bis zu sieben
Vorhersagetage mit Höchst- und Tiefstwert und Niederschlagswahrscheinlichkeit.

Die Daten holt der Server, nicht der Browser. Er ruft dabei nur die Adresse ab, die im Widget
gespeichert ist.

### Wetterdienst wählen

- **Open-Meteo** — weltweit, ohne Anmeldung und API-Key. Open-Meteo wählt für den Ort das
  passende Wettermodell. Es genügen **Breiten- und Längengrad** in Dezimalgrad, z. B.
  `47.3769` / `8.5417` für Zürich. In OpenStreetMap oder Google Maps zeigt ein Rechtsklick auf
  den Ort die Koordinaten an.
- **MeteoSwiss ICON-CH (via Open-Meteo)** — die hochaufgelösten Modelle ICON-CH1/CH2 von
  MeteoSwiss (ca. 1–2 km Raster), abgerufen über Open-Meteo. Sie decken die Schweiz und die
  angrenzenden Regionen ab und reichen rund **5 Tage** weit. **UV-Index und Sichtweite** liefern
  diese Modelle nicht, das Widget blendet sie dann aus. Das Wettersymbol berechnet Open-Meteo
  aus Bewölkung, Niederschlag und Temperatur.
- **OpenWeatherMap** — die vollständige Adresse der One Call API 3.0 inklusive eigenem API-Key,
  z. B. `https://api.openweathermap.org/data/3.0/onecall?lat=47.37&lon=8.54&appid=…&units=metric&lang=de`.
  Nur dieser Dienst liefert **Wetterwarnungen**. Die Einheit in der Adresse (`units=`) muss zur
  Einstellung **Einheiten** passen.

::: warning Nutzungsbedingungen von Open-Meteo
Die kostenlose Open-Meteo-API ist nur für **nicht-kommerzielle Nutzung** freigegeben
(bis 10 000 Abfragen pro Tag). Wer OBS gewerblich einsetzt, etwa als Integrator bei Kunden,
braucht dafür einen kostenpflichtigen Open-Meteo-Tarif. Die Daten stehen unter CC BY 4.0;
das Widget zeigt deshalb die Quellenangabe „Wetterdaten: Open-Meteo.com“, beim
MeteoSwiss-Modell zusätzlich „Quelle: MeteoSwiss“.
:::

::: warning API-Key von OpenWeatherMap
Der API-Key ist Teil der Adresse und damit Teil der Seitenkonfiguration. Jeder, der die
Visu-Seite öffnen darf, kann ihn auslesen. Nach einem Wechsel zu Open-Meteo merkt sich das
Widget die Adresse für einen späteren Wechsel zurück; diese gemerkte Adresse sehen nur Benutzer,
die die Seite bearbeiten dürfen. Kopiert jemand ohne dieses Recht die Seite, fehlt sie in der Kopie.
:::

### Einstellungen

- **Bezeichnung (Ortname)** — Titel des Widgets. Leer lassen, um den Ort aus der Zeitzone der
  Antwort zu übernehmen (z. B. „Zurich“).
- **Einheiten** — metrisch (°C, m/s) oder imperial (°F, mph). Bei Open-Meteo wird die Abfrage
  automatisch angepasst.
- **Aktualisierung (Sekunden)** — Abrufintervall, mindestens 60 Sekunden. Jeder geöffnete
  Visu-Client ruft selbst ab, ein Intervall von 10 Minuten (600) oder mehr schont die
  Abfragekontingente.
- **Aktuelle Wetterwerte anzeigen** — einzelne Werte ein- oder ausblenden.
- **Tagesvorhersage anzeigen** — mit **Anzahl Tage** (1–7) und optional der
  Niederschlagswahrscheinlichkeit.
- **Wetterwarnungen anzeigen** — nur bei OpenWeatherMap.
