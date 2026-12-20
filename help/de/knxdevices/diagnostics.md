---
title: KNX-Diagnose
---

# KNX-Diagnose {#knxdiagnostics}

Die KNX-Diagnose (nur für Admins) zeigt je KNX-Adapterinstanz, wie gesund die
KNX-Kommunikation ist und welche Diagnosetiefe die Verbindung tatsächlich liefert. Rohtelegramme
werden nicht dauerhaft gespeichert: OBS zählt in Minuten-Aggregaten (7 Tage aufbewahrt) und
schreibt Diagnoseereignisse (30 Tage, höchstens 10 000).

Die Ansicht aktualisiert sich alle 10 Sekunden. Gibt es mehrere KNX-Instanzen, wählt man oben
die Instanz; mehrere Instanzen bleiben vollständig getrennt.

## Diagnosetiefe {#knxdiagnostics-capabilities}

OBS beobachtet jeden cEMI-Frame, den das KNX/IP-Interface an xknx übergibt
(*cEMI-Ebene*). Lässt sich der Beobachter nicht installieren, bleibt es bei der
*Telegrammebene*. Die Tabelle sagt pro Messgröße, ob sie bei dieser Verbindungsart

- **verfügbar** ist,
- nur **eingeschränkt** (z. B. Verbindungsabbrüche bei Routing, das keine Verbindung kennt),
- **Interface-abhängig** (Wiederholungen: viele Interfaces bestätigen und verwerfen
  wiederholte TP-Frames, bevor sie sie tunneln),
- **von xknx nicht bereitgestellt** (Tunnel-Sequenzfehler, Busmonitor-Modus) oder
- **nicht verfügbar**. Kollisionen, Bitfehler, Busspannung und eine Buslast in % sind
  in einem cEMI-Datenframe nicht enthalten und werden **nie geschätzt**.

Bei *Routing* erzeugt xknx die Bestätigung (`L_Data.con`) selbst; Bestätigungsfehler sind dort
deshalb nicht verfügbar.

Die Matrix ist aus dem xknx-Quellcode abgeleitet und noch nicht im Labor verifiziert. Darunter
steht, was seit dem Start tatsächlich beobachtet wurde. Trägt jeder Frame das
Wiederholungs-Bit, weist ein Hinweis darauf hin, dass das Interface vermutlich die
Anfrage-Semantik weiterreicht — Wiederholungen sind dann nicht belastbar.

Nach dem Start von OBS und nach jedem Wiederverbinden gilt die **Anlaufwartezeit**: erst danach
beginnen aktive Prüfungen, versetzt und ohne nachgeholte Prüfungen.

## Raten {#knxdiagnostics-bus}

Für die letzte Minute und die letzten fünf Minuten:

- **Beobachtete Frames/s** — jeder gesehene Übertragungsversuch. Das ist *keine* elektrisch
  gemessene Buslast.
- **Logische Telegramme/s** — Frames ohne Wiederholungen.
- **Wiederholte Frames** und **Wiederholungsquote** — nur Frames, deren Wiederholungs-Bit das
  sagt. Zwei gleiche Telegramme ohne dieses Bit sind zwei logische Telegramme.
- **OBS-eigene Frames**, davon **Prüftelegramme** der Überwachung (PA-Prüfungen und GA-Lesen) — getrennt
  ausgewiesen.
- **Bestätigungsfehler**, **Bestätigungs-Timeouts**, **Parse-/Unsupported-Fehler**, **nicht
  entschlüsselbare Data-Secure-Telegramme** und **Verbindungsabbrüche**.
- Verteilung von **Hop Count** und **Priorität**.

Liegt die Wiederholungsquote über der Schwelle (bei genügend Frames) oder häufen sich
Bestätigungsfehler, erscheint ein Hinweis und ein Diagnoseereignis; Entwarnung mit Hysterese.

## Verlauf {#knxdiagnostics-trend}

Frames pro Minute, getrennt nach logischen Telegrammen und Wiederholungen, für 1, 6 oder
24 Stunden. Ein Klick auf „Als Tabelle“ zeigt die Werte je Minute.

## Top-Talker {#knxdiagnostics-talkers}

Die Quellen mit den meisten Frames, die Quellen mit den meisten Wiederholungen und die
Paare Quelle → Ziel mit den meisten Wiederholungen der letzten fünf Minuten. Die Quelladresse
zeigt, wer einen Frame **gesendet** hat — nicht zwingend, wer die Wiederholung verursacht
(z. B. ein Empfänger, der nicht quittiert).

## Überwachte Gruppenadressen {#knxdiagnostics-groupaddresses}

Alle Gruppenadressen mit eingerichteter Überwachung, mit Name aus dem ETS-Projekt, den
Datenpunkten, deren KNX-Binding sie verwendet, Zustand, Ursache und letztem Telegramm.
Überwachung einrichten, ändern, entfernen und „Jetzt prüfen" funktionieren hier wie beim
[Datenpunkt](../datapoints/detail.md#datapoints-detail-bindings). Die Gruppenadressen-Prüfung
ist von der Gerätegesundheit getrennt: Sie prüft eine Funktion, kein bestimmtes Gerät.

## Unbekannte Adressen {#knxdiagnostics-unknown}

Physikalische Adressen, die auf dem Bus senden, aber nicht im importierten Projekt sind. Sie
werden angezeigt, aber nicht als Geräte angelegt.

## Diagnoseereignisse {#knxdiagnostics-events}

Zustandswechsel der Geräte- und Gruppenadressen-Überwachung (Gerät nicht erreichbar bzw.
Gruppenadresse liefert keine Werte, Entwarnung, möglicher Adresskonflikt), Schwellwertwechsel der Busgesundheit, Verbindungsverlust und
-wiederherstellung sowie das Ein- und Ausschalten des Wartungsmodus. Ereignisse fließen nicht
in Datenpunkte und den Monitor ein.

## Einstellungen {#knxdiagnostics-settings}

Pro Adapterinstanz:

- **Wartungsmodus** — keine aktiven Prüfungen; „Jetzt prüfen“ wird abgelehnt. Nach dem
  Ausschalten wird neu und versetzt geplant, nichts wird nachgeholt.
- **Max. aktive Prüfungen pro Minute** — globales Rate-Limit für PA-Prüfungen und
  GA-Lesen dieser Instanz.
- **Anlaufwartezeit** — nach Start und Wiederverbinden.
- **„Länger still“ nach** — Standardfenster, nach dem ein Gerät der Geräteliste als „Länger
  still“ gilt; je Gerät überschreibbar. Die passive Gruppenadressen-Überwachung hat ihr
  eigenes Fenster.
- **Schwellen** für Wiederholungsquote (mit Mindestanzahl Frames) und Bestätigungsfehler.
