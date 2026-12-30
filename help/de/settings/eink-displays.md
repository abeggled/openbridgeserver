---
title: e-Ink Displays
---

# e-Ink Displays {#settings-eink-displays}

Unter **Einstellungen → e-Ink Displays** richten Administratoren lokale Displays ein. Trage die aus dem WLAN des Displays erreichbare **OBS-Adresse** ein, etwa `http://192.168.1.20:8080`. Übernimm dieselbe Adresse im TRMNL-WLAN-Portal als **Custom Server**.

Erfasse pro Gerät den Namen, die MAC-Adresse und das Protokoll **TRMNL-API**. Wähle eine öffentliche oder schreibgeschützte Visu-Seite, die native Auflösung und das Aktualisierungsintervall in Sekunden. Das Seitenverhältnis bestimmt die nutzbare Fläche innerhalb der Auflösung. Bei abweichendem Verhältnis zentriert OBS die Visu mit weißen Rändern. Die Gerätekonfiguration übernimmt OBS beim Speichern. Wenn du ein Gerät entfernst, verweigert OBS ihm weitere Abrufe.

## Renderer installieren

Installiere Pillow in der Laufzeitumgebung des OBS-Backends.

```sh
python -m pip install -r requirements-eink.txt
```

OBS übernimmt Raster, Reihenfolge und Position der Widgets aus der gewählten Visu-Seite. **Wertanzeige** zeigt den aktuellen Wert und den konfigurierten Zusatzwert, auch wenn in der Visu ein Diagramm- oder Zeigermodus gewählt ist. **Info** übernimmt Haupt- und Zusatzwerte. **Text** erscheint als umbrochener Text mit der gewählten Ausrichtung und Schriftgröße. **Wetter** übernimmt den konfigurierten Dienst, Temperatur, gewählte Messwerte und Vorhersage, soweit Platz vorhanden ist. **Raumtemperaturregler** zeigt Sollwert, Istwert und den Temperaturbereich als Schwarzweiß-Skala. **Terminliste** gruppiert die Kalendereinträge nach Datum und übernimmt den Anzeigezeitraum, die Trennzeichen und die Einstellungen für Uhrzeit und Ort. Andere Widgets lassen ihren Platz im Raster frei. Textbilder, Animationen und farbige Visu-Stile werden beim Schwarzweiß-Layout ausgelassen.

OBS rendert im Hintergrund nach dem ersten Geräteabruf und liefert das letzte erfolgreich erzeugte Bild aus. Der erste Abruf kann daher vor dem fertigen Bild ankommen. Bei Renderfehlern meldet das OBS-Log die betroffene Seite. PIN- und Login-Seiten sind von der automatischen Aufnahme ausgenommen. Geräte mit Firmware, die `ID` und `Access-Token` beim Bildabruf sendet, können die gerenderte Seite laden.

Eine bestehende YAML-Testbildkonfiguration gilt bis zum ersten Speichern in diesem Reiter. Danach steuert die gespeicherte Gerätekonfiguration die TRMNL-API.
