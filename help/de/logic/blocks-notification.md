---
title: "Bausteine: Benachrichtigung"
---

# Bausteine: Benachrichtigung

Bausteine zum Versenden von Benachrichtigungen, zum Wiederholen eines Alarms bis zur Quittierung
und zum Schreiben von Meldungen in ein Meldungsarchiv.

## Benachrichtigung {#logic-block-notify-message}

Sendet eine Nachricht über einen konfigurierten MESSAGE-Adapter. Nach Auswahl des Adapters
zeigt der Baustein die auf dieser Adapter-Instanz aktiven, konfigurierten **Ziele** als
Checkboxen an — nur dort ausgewählte Ziele erhalten die Nachricht. Titel und Nachricht sind
Fallback-Werte: Ist der **Nachricht**-Eingang verbunden, wird dessen Wert anstelle des
Fallback-Texts gesendet. Ohne Datenpunkt-Kontext im Logikblock werden MESSAGE-Platzhalter im
Text unverändert mitgesendet.

Ist ein Pushover-Ziel ausgewählt, bietet der Baustein die
[Pushover-Optionen](../adapters/list#adapters-message-pushover) an: Bild-URL, URL, URL-Titel,
Priorität (-2 bis 2, bei 2 mit Retry und Expire), Sound, Formatierung, TTL und Zeitstempel.
Die zusätzlichen Eingänge **URL**, **URL-Titel** und **Bild-URL** überschreiben die statischen
Werte; diese unterstützen dieselben Variablen wie der Titel, eingesetzte Werte werden in URL und Bild-URL URL-kodiert. Bei HTML-Formatierung werden eingesetzte Variablenwerte und ein über den Eingang verbundener Nachrichtentext für Pushover HTML-maskiert; HTML-Auszeichnung gehört in die Fallback-Nachricht. Andere Provider bleiben unberührt. Eine gespeicherte Priorität 2 ohne Retry und Expire wird wie bisher als Priorität 1 gesendet und im Log vermerkt.
**Gesendet** wird nur ausgelöst, wenn alle Ziele erfolgreich versendet haben — ein Bild, das
nicht geladen werden kann, lässt den Versand scheitern.

**Titel** und **Fallback-Nachricht** unterstützen Variablen: Datum/Zeit (`###HH###`, `###DATE###`,
`###TS###` …) und über **Variablen** zugeordnete Objekte (`###OBS1###` …), Liste siehe
[JSON Extractor](./blocks-integration#logic-block-json-extractor). Der über den Eingang
verbundene Nachrichtentext wird nicht ausgewertet. Ist ein `###OBSn###`-Slot nicht konfiguriert
oder ohne Wert, wird nichts gesendet und der Fehler am Baustein angezeigt.

Der Baustein löst automatisch aus, sobald am **Nachricht**-Eingang ein Wert ankommt oder der
**Trigger**-Eingang wahr wird.

## Meldungsarchiv {#logic-block-message-archive}

Schreibt eine Meldung in ein ausgewähltes Meldungsarchiv. **Meldungstyp** und **Schweregrad**
steuern, wie die Meldung im Archiv eingeordnet wird. Titel und Nachricht sind Fallback-Werte,
die nur verwendet werden, wenn die entsprechenden Eingänge (**Titel**/**Nachricht**) nicht
verbunden sind — ein verbundener Eingang überschreibt den Fallback-Text.

Die Fallback-Texte unterstützen dieselben Variablen wie die Benachrichtigung (Datum/Zeit und
`###OBSn###`, siehe [JSON Extractor](./blocks-integration#logic-block-json-extractor));
bei einem nicht auflösbaren Slot wird nichts archiviert und der Fehler angezeigt.

Der Baustein löst automatisch aus, sobald am **Nachricht**-Eingang ein Wert ankommt oder der
**Trigger**-Eingang wahr wird.

## Alarm mit Quittierung {#logic-block-alarm-ack}

Meldet einen Alarm im eingestellten Intervall wiederholt, bis er quittiert ist. Wird der
Eingang **Alarm** wahr, gibt der Baustein sofort die erste Meldung aus: **Melden** löst aus,
**Text** trägt den Meldungstext. Danach wiederholt er die Meldung alle **Wiederholintervall**
Minuten, bis der Eingang **Quittierung** von falsch auf wahr wechselt.

Den Ausgang **Melden** auf den Trigger und **Text** auf den Nachricht-Eingang einer
[Benachrichtigung](#logic-block-notify-message) verbinden. Der Baustein versendet selbst nichts.

| Eingang | Bedeutung |
|---|---|
| **Alarm** | Wahr = Alarmbedingung liegt an. Ein leerer Wert ändert nichts. |
| **Quittierung** | Quittiert beim Wechsel von falsch auf wahr. Ein Objekt, das wahr bleibt, quittiert keinen späteren Alarm; es muss zuerst wieder falsch werden. |
| **Nachricht** | Ersetzt den eingestellten Meldungstext, solange er einen Wert hat. |
| **Intervall (min)** | Ersetzt das eingestellte Wiederholintervall, solange er eine Zahl grösser 0 hat. |

| Ausgang | Bedeutung |
|---|---|
| **Melden** | Löst bei jeder Meldung aus. |
| **Text** | Text der Meldung, nur zusammen mit **Melden**. |
| **Aktiv** | Wahr, solange der Alarm besteht. |
| **Unquittiert** | Wahr, solange der Alarm noch nicht quittiert ist. |
| **Anzahl** | Wie oft dieser Alarm gemeldet wurde, Erstmeldung mitgezählt. |
| **Quittiert** | Löst einmal aus, wenn ein offener Alarm quittiert wird. |

Einstellungen:

- **Wiederholintervall (Minuten)**: Abstand zwischen zwei Meldungen, mindestens 1 Minute.
  Verpasste Wiederholungen werden nicht nachgeholt; die nächste folgt ein Intervall nach der letzten.
- **Maximale Wiederholungen**: Anzahl Wiederholungen nach der Erstmeldung, 0 = unbegrenzt.
  Danach bleibt der Alarm unquittiert, wird aber nicht mehr gemeldet.
- **Wenn der Alarm vor der Quittierung endet**: *Alarm bleibt bis zur Quittierung bestehen*
  meldet weiter, bis jemand quittiert. *Alarm erlischt von selbst* beendet Alarm und
  Wiederholung, sobald **Alarm** falsch wird.
- **Meldung bei Quittierung** und **Meldung bei Alarmende**: werden über **Melden**/**Text**
  ausgegeben, wenn sie nicht leer sind. Fallen Quittierung und Alarmende zusammen, gilt die
  Quittierungsmeldung.

Wird **Alarm** nach der Quittierung erneut wahr, beginnt ein neuer Alarm mit Erstmeldung.
Wird er wahr, solange der vorherige Alarm noch unquittiert ist, bleibt es derselbe Alarm.

Der Baustein plant die Wiederholungen selbst und braucht keinen Zeit-Baustein. Ein offener
Alarm übersteht einen Neustart und ein erneutes Speichern des Logikblatts; dabei wird er nicht
neu gemeldet. Eine Wiederholung, die während eines Neustarts fällig wurde, folgt danach einmal.
