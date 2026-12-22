---
title: Monitor
---

# Monitor {#ringbuffer}

Der Monitor zeigt Wertänderungen live an, sobald sie im System eintreffen, und hält eine
konfigurierbar große Historie davon im Ringbuffer vor. Anders als die Objekt-Historie
(siehe **Historie**) ist der Monitor kein reines Aufzeichnungswerkzeug für einzelne
Objekte, sondern ein durchsuchbarer, filterbarer Live-Strom **über alle Objekte**.

## Werkzeugleiste {#ringbuffer-toolbar}

- **⚙ Konfigurieren** (nur Admins) — öffnet die Monitor-Konfiguration: Speichermodell
  (memory oder disk), maximale Einträge, maximaler Speicherplatz, maximale Retention nach
  Alter sowie — im segmentierten Modus — die Segment-Rotationsgrenzen und das
  **Sammelfenster beim Schreiben**: Der Monitor sammelt Ereignisse und schreibt sie als
  einen Block, nach der eingestellten Zeit (Standard 5 Sekunden) oder sobald die
  eingestellte Blockgröße erreicht ist (Standard 100 Ereignisse).
  Das schont den Datenträger. Bei einem Absturz oder Stromausfall gehen höchstens die
  Ereignisse dieser Zeit verloren; `0` schreibt jedes Ereignis sofort. Der Monitor lässt
  sich hier auch vollständig deaktivieren (löscht dabei alle bisherigen Einträge) oder
  wieder aktivieren.
- **Segmente** — nur sichtbar im segmentierten Speichermodus; öffnet eine Übersicht der
  einzelnen Speicher-Segmente mit Status (Aktiv/Geschlossen/Altdaten/Isoliert), Größe,
  Zeitspanne und Integrität. Ein roter Punkt auf dem Button zeigt an, dass mindestens ein
  Segment ein Problem hat (z. B. beschädigt oder isoliert).
- **↻ Aktualisieren** — lädt die Tabelle mit den aktuell gesetzten Filtern neu.
- **⏸ Pause / ▶ Resume** — pausiert das Einreihen neuer Live-Einträge in die Tabelle
  (bereits geladene Einträge bleiben sichtbar); beim Fortsetzen werden während der Pause
  aufgelaufene Einträge nachgetragen.
- **Status-Badge** — fasst WebSocket-Verbindung und Pause-Zustand zusammen (Live /
  Pausiert / Offline).
- Die Zahlen rechts (Einträge / Kapazität · Speichermodell · ggf. Speicherplatz und
  Retention) zeigen den aktuellen Auslastungsstand; das „ⓘ"-Symbol daneben erklärt kurz
  das Rotationsverhalten (älteste Einträge werden bei Erreichen des Limits überschrieben).

### Filter-Sets und Zeitfilter

Über die Topleiste unterhalb der Werkzeugleiste lassen sich **Filter-Sets** anlegen,
bearbeiten und als Chips anheften — jedes Set kombiniert Hierarchie-Knoten, einzelne
Objekte, KNX-Geräte, Tags, Adapter, Quellen, Volltextsuche und optional einen Wertfilter (z. B.
„Temperatur > 25"). Mehrere angeheftete Sets werden mit ODER verknüpft; innerhalb eines
Sets mit UND (außer Hierarchie/Objekt, die sich mit ODER ergänzen). Sets lassen sich als
„geteilt" markieren, damit andere Benutzer sie ebenfalls anheften können. Der
**Zeitfilter** schränkt zusätzlich auf einen Zeitraum oder einen Zeitpunkt ± Spanne ein.
Über „Export" lässt sich die aktuell gefilterte Ansicht als CSV/TSV mit wählbaren
Formatoptionen (Trennzeichen, Zeichenkodierung, Zusatzspalten) herunterladen.

## Live-Tabelle {#ringbuffer-table}

Jede Zeile ist eine einzelne Wertänderung: Zeitstempel, Objekt (verlinkt zur
Detailseite), neuer und vorheriger Wert, Qualität und die **Quelle**. Passt eine
Zeile zu mindestens einem angehefteten Filter-Set, wird sie farblich hervorgehoben
(passend zur Set-Farbe); ein Titel-Tooltip nennt die treffenden Sets. Ohne gesetzten
Filter zeigt die Tabelle alle Wertänderungen im System.

Die Spalte **Quelle** nennt den Adapter und, wo bekannt, die konkrete Herkunft dieses
einen Werts. Bei KNX ist das die physikalische Adresse des Geräts, das das Telegramm
tatsächlich gesendet hat, ergänzt um den Gerätenamen aus dem importierten ETS-Projekt,
z. B. `KNX · 1.1.42 · Taster Küche`. Die Adresse bleibt immer sichtbar, auch wenn ein
Name gefunden wurde. Hat OBS den Wert selbst gesendet, folgt auf den Adapter `lokal`,
z. B. `KNX · lokal`. Das ist nicht zwingend das Gerät aus dem Gerätefilter: Mehrere Geräte können dieselbe Gruppenadresse
senden, die Quelle zeigt den tatsächlichen Absender.

Die anderen Adapter nennen als Quelle:

| Adapter | Quelle | Beispiel |
|---|---|---|
| Modbus TCP | Host:Port und Unit-ID | `192.168.1.20:502#1` |
| Modbus RTU | Schnittstelle und Unit-ID | `/dev/ttyUSB0#3` |
| SNMP | Host:Port und OID | `192.168.1.30:161#1.3.6.1.2.1.1.3.0` |
| 1-Wire | ROM-ID, dazu der gepflegte Alias | `28.4B057F0A1C10 · Vorlauf` |
| Home Assistant | Entity-ID | `sensor.wohnzimmer_temperatur` |
| ioBroker | State-ID | `hm-rpc.0.ABC123.1.STATE` |
| MQTT | Topic, auf dem die Nachricht ankam | `haus/eg/temperatur` |
| Webhook | Slug; der automatische Reset ist `lokal` | `haustuer-klingel` |
| Logik | ID des Logikblatts, dazu sein Name | `3f2a… · Beschattung Süd` |

Bei abfragenden Adaptern (Modbus, SNMP, 1-Wire) ist die Quelle der abgefragte Endpunkt,
nicht zwingend ein aktiv sendendes Gerät. Bei MQTT ist der veröffentlichende Client einem
Abonnenten nicht bekannt, deshalb steht dort das Topic. Einträge ohne bekannte Herkunft –
ältere Einträge, Schreibzugriffe über die API und die Zeitschaltuhr – zeigen nur den
Adapter. Der CSV/TSV-Export enthält die Herkunft in den Spalten `source_kind`,
`source_address` und `source_label`.

Im Filter-Set filtert das Feld **Quelle (Adresse/ID)** nach genau diesen Adressen, z. B.
`1.1.42` für die Werte, die das Gerät 1.1.42 gesendet hat. Ohne Zeitfilter durchsucht der
Monitor nur die neuesten Einträge (bis zu 10.000 je Speichersegment); für ein Gerät, das
selten sendet, setzt du deshalb zusätzlich einen Zeitfilter mit Startzeit. Jede Adresse steht in einem
eigenen Feld (**+ Quelle** fügt eines hinzu); mehrere Adressen werden mit ODER verknüpft.
Verglichen wird die ganze Adresse ohne
Gross-/Kleinschreibung, auch bei Umlauten. Für ein KNX-Gerät darf die physikalische Adresse
führende Nullen haben (`01.01.042`); bei allen anderen Quellen, etwa einem MQTT-Topic, gilt
die Eingabe so, wie sie dasteht, auch mit Komma oder Leerzeichen am Rand.

Bei einem 1-Wire-Sensor, den OWFS unter einem Alias anbietet (z. B. `/boiler/`), ist die
Quelle trotzdem die ROM-ID des Sensors; der OWFS-Alias erscheint als Name, solange in OBS
kein Alias gepflegt ist.
