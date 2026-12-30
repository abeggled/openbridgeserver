---
title: e-Ink Displays
---

# e-Ink Displays {#settings-eink-displays}

Unter **Einstellungen → e-Ink Displays** richten Administratoren lokale Displays ein. Trage die aus dem WLAN des Displays erreichbare **OBS-Adresse** ein, etwa `http://192.168.1.20:8080`. Übernimm dieselbe Adresse im TRMNL-WLAN-Portal als **Custom Server**.

Erfasse pro Gerät den Namen, die MAC-Adresse und das Protokoll **TRMNL-API**. Wähle eine öffentliche oder schreibgeschützte Visu-Seite, die native Auflösung und das Aktualisierungsintervall in Sekunden. Das Seitenverhältnis bestimmt die nutzbare Fläche innerhalb der Auflösung. Bei abweichendem Verhältnis zentriert OBS die Visu mit weißen Rändern. Die Gerätekonfiguration übernimmt OBS beim Speichern. Wenn du ein Gerät entfernst, verweigert OBS ihm weitere Abrufe.

OBS übernimmt Raster, Reihenfolge und Position der Widgets aus der gewählten Visu-Seite. **Wertanzeige** zeigt den aktuellen Wert und den konfigurierten Zusatzwert, auch wenn in der Visu ein Diagramm- oder Zeigermodus gewählt ist. **Info** übernimmt Haupt- und Zusatzwerte. **Text** erscheint als umbrochener Text mit der gewählten Ausrichtung und Schriftgröße. **Wetter** übernimmt den konfigurierten Dienst, Temperatur, gewählte Messwerte und Vorhersage, soweit Platz vorhanden ist. **Raumtemperaturregler** zeigt Sollwert, Istwert und den Temperaturbereich als Schwarzweiß-Skala. **Terminliste** gruppiert die Kalendereinträge nach Datum und übernimmt den Anzeigezeitraum, die Trennzeichen und die Einstellungen für Uhrzeit und Ort. Andere Widgets lassen ihren Platz im Raster frei. Textbilder, Animationen und farbige Visu-Stile werden beim Schwarzweiß-Layout ausgelassen.

OBS rendert die Seite bei jedem Geräteabruf neu; nur Abrufe im Abstand von weniger als 30 Sekunden teilen sich ein Bild. Dauert das länger als acht Sekunden oder schlägt es fehl, erhält das Display das letzte erfolgreich erzeugte Bild. Gibt es noch keines, zeigt es eine Hinweisseite mit dem Gerätenamen und dem Grund und fragt nach spätestens fünf Minuten erneut an. Die Texte erscheinen in der Sprache aus den allgemeinen Einstellungen, für Schweizerdeutsch auf Deutsch. Bei Renderfehlern meldet das OBS-Log die betroffene Seite. Seiten mit PIN- oder Login-Schutz lassen sich nicht auswählen. Die Firmware des Displays muss beim Bildabruf `ID` und `Access-Token` mitsenden.

## Fertiges Bild über die config.yaml

Für Displays aus diesem Reiter brauchst du keinen Eintrag in der `config.yaml`. Der optionale Abschnitt `trmnl` liefert ohne Visu-Seite ein fertiges Bild aus, das du selbst oder ein eigenes Skript als Datei ablegst:

```yaml
trmnl:
  base_url: http://192.168.1.20:8080   # vom Display erreichbare OBS-Adresse; leer = aus
  image_path: /data/trmnl.bmp          # 1-Bit-BMP mit 800 × 480 Pixeln oder PNG
  refresh_rate: 300                    # Sekunden, 60 bis 86400
```

Dieses Bild erhält jedes Gerät, das anfragt. Der Abschnitt gilt nur, bis du in diesem Reiter zum ersten Mal speicherst. Danach zählt allein die gespeicherte Gerätekonfiguration, und du kannst ihn löschen. Bis dahin schlägt der Reiter die Adresse aus `base_url` vor, sofern sie keinen Pfad enthält.
