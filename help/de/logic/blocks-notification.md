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
| **Alarm** | Wahr = Alarmbedingung liegt an. Ein leerer Wert ändert nichts. Ein Impuls, z. B. von einem **Trigger**, einer **Flankenerkennung** oder dem Ausgang **Geändert**, meldet nach einer Quittierung jedes Mal einen neuen Alarm, wenn er bis zum Eingang durchkommt: Sperrt ihn unterwegs z. B. ein **UND**, dessen anderer Eingang falsch ist, meldet er nichts, auch wenn **Alarm** wegen eines Objekts daneben wahr ist. Entscheidend ist, ob der Impuls den Wert auf seinem Weg wirklich wahr macht: Zwei **NICHT** oder zwei **XOR** neben einem festen Wahr hintereinander geben ihn weiter, ein einzelnes **NICHT** macht daraus einen Einbruch, der keinen neuen Alarm meldet, und ein geschlossenes **TOR** hält ihn auf, auch wenn es einen wahren Wert hält. Ein **Speicher** gibt einen Impuls nie im selben Lauf weiter. Die Ausgänge **Melden** und **Quittiert** eines vorgeschalteten Alarms sowie **Abgelaufen** und **Abgebrochen** eines **Countdowns** zählen ebenfalls als Impuls. Stammt **Alarm** nur aus Impulsen, endet ein solcher Alarm nur mit der Quittierung; kommt daneben, z. B. über **ODER**, ein Objekt hinzu, beendet dessen Wert falsch einen Alarm mit *Alarm erlischt von selbst* weiterhin. |
| **Quittierung** | Quittiert beim Wechsel von falsch auf wahr. Ein Objekt, das wahr bleibt, quittiert keinen späteren Alarm; es muss zuerst wieder falsch werden. Hatte das Objekt bisher keinen Wert, gilt sein erster Wert nur als Ausgangswert und quittiert nicht. Ein Impuls, z. B. von einem **Trigger**, quittiert jedes Mal, auch wenn er über **ODER** neben einem Objekt ankommt, das wahr ist. |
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

- **Wiederholintervall (Minuten)**: Abstand zwischen zwei Meldungen, mindestens 1 Minute und
  höchstens 525 600 Minuten (ein Jahr); dasselbe gilt für den Eingang **Intervall (min)**.
  Verpasste Wiederholungen werden nicht nachgeholt; die nächste folgt ein Intervall nach der letzten.
- **Maximale Wiederholungen**: Anzahl Wiederholungen nach der Erstmeldung, 0 = unbegrenzt.
  Danach bleibt der Alarm unquittiert, wird aber nicht mehr gemeldet.
- **Wenn der Alarm vor der Quittierung endet**: *Alarm bleibt bis zur Quittierung bestehen*
  meldet weiter, bis jemand quittiert. *Alarm erlischt von selbst* beendet Alarm und
  Wiederholung, sobald **Alarm** falsch wird.
- **Meldung bei Quittierung** und **Meldung bei Alarmende**: werden über **Melden**/**Text**
  ausgegeben, wenn sie nicht leer sind. Ist **Alarm** schon falsch, wenn quittiert wird, endet
  der Alarm mit der Quittierung. Fallen Quittierung und Alarmende zusammen, gilt die
  Quittierungsmeldung.

Wird **Alarm** nach der Quittierung erneut wahr, beginnt ein neuer Alarm mit Erstmeldung.
Wird er wahr, solange der vorherige Alarm noch unquittiert ist, bleibt es derselbe Alarm.

Der Baustein plant die Wiederholungen selbst und braucht keinen Zeit-Baustein. Ein offener
Alarm übersteht einen Neustart und ein erneutes Speichern des Logikblatts; dabei wird er nicht
neu gemeldet. Eine Wiederholung, die während eines Neustarts fällig wurde, folgt danach einmal.
Nach dem Start gleicht der Baustein einen offenen Alarm einmal mit dem Eingang **Alarm** ab:
Meldet das Objekt inzwischen falsch, endet ein Alarm mit *Alarm erlischt von selbst* oder ein
bereits quittierter Alarm, statt wiederholt zu werden. Das gilt nur, wenn **Alarm** aus Objekten
oder festen Werten stammt und jedes dieser Objekte schon einen Wert hat — ein Vergleich mit einem
Sensor, der nach dem Neustart noch nichts gemeldet hat, ist keine Entwarnung; der Ruhewert eines **Triggers** zwischen zwei Impulsen ist keine
Entwarnung, ebenso wenig der des Ausgangs **Geändert** von **Objekt lesen** zwischen zwei
Telegrammen. Eine Wiederholung, die gerade versendet wird, geht auch beim Speichern des
Logikblatts noch hinaus. Bei einer Wiederholung und beim Abgleich nach dem Start wirken nur die
Bausteine, die vom Baustein aus erreicht werden: Die übrigen Zweige des Logikblatts schreiben
dabei nichts, senden keine Anfrage, kein Wake-on-LAN, keinen Host-Check und keine Meldung und
starten keine Wertesequenz und keinen Verzögerungs- oder Impuls-Timer. Ihre Bausteine behalten
ihren Zustand, z. B. erkennt ein **Änderungsfilter** eine Änderung erst mit ihrem eigenen
Telegramm, und ein **Host Check** gibt sein letztes Ergebnis weiter.

Steht der Alarm beim Speichern des Logikblatts oder beim Start schon an, meldet der Baustein
ihn erst beim nächsten Telegramm des Objekts. Ein gespeicherter Wert allein löst keine
Erstmeldung aus.

### Beispiel: Wassermelder mit Quittierung

**Objekte anlegen.** Neben dem Alarmobjekt (z. B. der Wassermelder, BOOLEAN) braucht es ein
Quittier-Objekt vom Typ BOOLEAN. Ein neues Quittier-Objekt hat noch keinen Wert; sein erster
Wert gilt nur als Ausgangswert. Am besten einmal `false` darauf schreiben, sonst quittiert erst
das zweite Tippen.

**Logik bauen:**

1. **Objekt lesen** mit dem Alarmobjekt: Ausgang **Wert** → Eingang **Alarm**.
2. **Objekt lesen** mit dem Quittier-Objekt: Ausgang **Wert** → Eingang **Quittierung**.
3. **Melden** → **Trigger** und **Text** → **Nachricht** einer
   [Benachrichtigung](#logic-block-notify-message), dort Adapter und Ziele wählen.
4. Optional **Unquittiert** oder **Aktiv** über **Objekt schreiben** auf ein Statusobjekt
   legen, um den Zustand in der Visu anzuzeigen, oder **Quittiert** für eine Rückmeldung nutzen.

**Quittieren.** Der Baustein quittiert nur beim Wechsel von falsch auf wahr. Jede Quelle muss das
Objekt deshalb auf wahr und danach wieder auf falsch setzen:

- **Visu:** Widget **Taster** auf das Quittier-Objekt, **Sendewert** `true`, **Rückfall**
  einschalten, **Rückfallwert** `false`, **Verzögerung (ms)** z. B. `1000`. Ein Tippen quittiert,
  danach steht das Objekt wieder auf falsch. Ein **Schalter** funktioniert auch, schaltet aber
  bei jedem Tippen um, sodass manchmal zweimal getippt werden muss. Den Zustand zeigt eine
  **Wertanzeige** auf dem Statusobjekt aus Schritt 4.
- **KNX-Taster:** in der ETS so parametrieren, dass Drücken `1` und Loslassen `0` sendet. Sendet
  der Taster nur `1`, quittiert er nur einmal; dann das Objekt nach der Quittierung
  zurücksetzen: ein **Objekt schreiben** auf das Quittier-Objekt, **Festwert** `false` am
  Eingang **Wert** und **Quittiert** am Eingang **Trigger**.
- **MQTT, Home Assistant, ioBroker, API:** zuerst `true`, danach `false` schreiben, z. B. zweimal
  `POST /api/v1/datapoints/{id}/value`. Über den MQTT-Alias schreiben andere Clients nur, wenn
  beim Objekt **Externes Schreiben erlauben** gesetzt ist.

Die Quittierung in einer Push-App (z. B. Pushover mit Priorität 2) gelangt nicht zurück zu OBS
und quittiert den Alarm hier nicht.
