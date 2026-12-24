---
title: "Bausteine: Zeit"
---

# Bausteine: Zeit

Zeitgesteuerte Auslöser, Verzögerungen, Zähler und Sequenzen.

## Trigger {#logic-block-timer-cron}

Löst automatisch nach einem Cron-Zeitplan aus (Minute Stunde Tag Monat Wochentag). Die
Konfiguration bietet drei ineinandergreifende Ebenen:

- **Vorgefertigte Zeitpläne** — häufige Muster wie „Alle 5 Minuten", „Täglich um 07:00" oder
  „Werktags (Mo–Fr) um 06:00" per Dropdown.
- **Zeitplan anpassen** — ein visueller Editor mit einem Eingabefeld je Cron-Feld (Minute, Stunde,
  Tag, Monat, Wochentag; `0`=Sonntag). Unterstützt `*` (jeden), `*/5` (alle 5), Bereiche (`1-5`)
  und Listen (`1,3`).
- **Ausdruck** — der rohe Cron-Ausdruck direkt editierbar, mit Link zu crontab.guru zum
  Nachschlagen komplexerer Muster.

Alle drei Ebenen sind synchron — eine Änderung an einer Stelle aktualisiert die anderen.

Der Zeitplan wird in der eingestellten Anwendungs-Zeitzone ausgewertet (**Einstellungen →
Allgemein**), nicht in UTC — ein Trigger „Täglich um 07:00" löst also um 07:00 Ortszeit aus und
folgt automatisch der Zeitumstellung (Sommer-/Winterzeit).

Ein Schritt, der beim höchsten Wert seines Feldes beginnt, bedeutet nur diesen Wert, nicht das ganze
Feld: `59/15 * * * *` löst nur in Minute 59 aus, `* * * * 6/1` nur samstags. Für „jede/alle“ `*/15`
oder `*` schreiben. Beim Speichern des Logikblatts und beim Serverstart warnt das Log vor einem
solchen Ausdruck. Ein Trigger, dessen Ausdruck ungültig ist oder nie mehr zutrifft (z. B.
`0 0 31/5 2 *`, der 31. Februar), wird nicht eingeplant; das Log nennt Logikblatt, Block und
Ausdruck.

Im Debug-Modus muss man nicht auf den nächsten Zeitpunkt warten: Der Reiter **Debug-Werte** eines
Trigger-Blocks bietet die Schaltfläche **Jetzt auslösen**. Sie führt das Logikblatt einmal so aus,
als hätte der Zeitplan gerade ausgelöst — mit allen Folgeaktionen wie Schreibvorgängen oder
Benachrichtigungen. Im Debug-Modus gesetzte Überschreibungen anderer Blöcke gelten dabei mit; der
Trigger selbst lässt sich nicht überschreiben. **Ausführen** in der Werkzeugleiste löst einen Trigger
dagegen nicht aus.

## Datum/Zeit {#logic-block-datetime}

Gibt das aktuelle Datum und die aktuelle Uhrzeit in der eingestellten Anwendungs-Zeitzone aus
(Ausgänge **Datum**, **Zeit**, **Benutzerdefiniert**). Das benutzerdefinierte Format verwendet
dieselben Formatierungs-Tokens wie unter **Einstellungen → Allgemein** (`d`/`dd`, `EE`/`EEE`/`EEEE`,
`M`/`MM`/`MMM`/`MMMM`, `yy`/`yyyy`, `H`/`HH`, `m`/`mm`, `s`/`ss`).

## Verzögerung {#logic-block-timer-delay}

Verzögert ein Trigger-Signal um eine konfigurierte Anzahl Sekunden, bevor es am Ausgang erscheint.
Nach Ablauf der Verzögerung läuft das Logikblatt erneut, und der Ausgang löst die nachgelagerten
Blöcke einmal aus — wie der Block **Trigger** zu seinem Zeitpunkt.

Der Ausgang ist ein Impuls: Er sendet nur in diesem Lauf und in allen anderen Läufen des
Logikblatts nichts — auch nicht über nachgelagerte Logik wie **NOT**. Ein angeschlossenes
**Objekt schreiben** schreibt also nur beim Auslösen.

- **Erneuter Trigger:** Trifft während einer laufenden Verzögerung ein neuer Trigger ein, beginnt
  die Verzögerung von vorn. Der Ausgang löst also einmal aus, eine Verzögerung nach dem letzten
  Trigger.
- **Auslösung:** Der Block startet bei einer steigenden Flanke am Eingang, bei jedem einzelnen
  Impuls (z. B. vom **Änderungsfilter** oder vom Block **Trigger**) und bei jedem erneut empfangenen
  Wahr-Telegramm eines direkt angeschlossenen **Objekt lesen** — auch wenn der Eingang dazwischen
  nicht auf falsch zurückfällt. Liegt eine Bedingung dazwischen (etwa ein Vergleich), zählt nur
  deren steigende Flanke.
- **Langsame Blöcke:** Die Verzögerung zählt ab dem Lauf, der den Trigger gesehen hat. Ein
  langsamer Block an anderer Stelle des Logikblatts (z. B. **API Client**) verlängert sie nicht.
- **Speichern und Neustart:** Eine laufende Verzögerung bleibt erhalten. Sie löst auch nach dem
  Speichern des Logikblatts oder einem Neustart des Servers zum geplanten Zeitpunkt aus; ist dieser
  bereits vorbei, sofort.
- **Pegel des Eingangs:** Der Block merkt sich, ob sein Eingang zuletzt wahr war — auch über
  Speichern und Neustart hinweg. Ein Eingang, der wahr bleibt, ist deshalb keine neue steigende
  Flanke. Ändert das Speichern, was den Eingang speist (eine Verbindung, ein Block davor oder
  dessen Einstellungen), wird der Eingang neu ausgewertet: Ist er jetzt falsch, zählt sein nächster
  Anstieg; ist er weiterhin wahr, löst der Block nicht erneut aus — ein geänderter Schwellwert bei
  einem weiterhin erfüllten Vergleich startet die Verzögerung also nicht neu. Hat ein neu
  verbundener Eingang noch keinen Wert, beginnt der Block wie neu. Das Umbenennen eines Blocks
  ändert nichts. Nach einem Neustart wird ebenso geprüft, ob der Eingang inzwischen falsch geworden
  ist.
- **Abbruch:** Deaktivieren oder Löschen des Logikblatts verwirft eine laufende Verzögerung. Liegt
  der Eingang nach dem erneuten Aktivieren noch an, startet sie beim nächsten Durchlauf des
  Logikblatts neu.
- **Rückkopplung:** Der Ausgang darf — auch über weitere Blöcke — zurück an den eigenen Eingang
  führen, ohne **Speicher** dazwischen. So entsteht etwa ein Signal, das sich alle N Sekunden
  wiederholt.
- **Ketten:** Nach Ablauf der Verzögerung beginnt eine neue Logik-Kaskade, wie beim Block
  **Trigger**. Eine Schleife über Datenpunkte — auch zurück ins eigene Logikblatt, etwa ein Blinker
  oder ein periodisches Signal — läuft deshalb unbegrenzt weiter. Bei einer Verzögerung unter einer
  Sekunde zählt der Lauf dagegen zur Kaskade des auslösenden Werts, und eine solche Schleife wird
  wie jede andere nach höchstens zehn Stufen gestoppt.

## Impuls {#logic-block-timer-pulse}

Gibt bei einem Trigger-Signal einen Impuls aus, der für eine konfigurierte Dauer (Sekunden)
anliegt: Der Ausgang wird sofort wahr und nach Ablauf der Dauer wieder falsch. Bei beiden Wechseln
läuft das Logikblatt erneut, damit die nachgelagerten Blöcke den neuen Zustand erhalten. Den
Ausgang am besten direkt an den **Wert** von **Objekt schreiben** ohne eigenen Trigger anschließen:
Dann folgt der Datenpunkt dem Impuls. Mit **Nur bei Änderung ausgeben** schreibt es nur bei einem
Wechsel und nicht bei jedem Lauf des Logikblatts. Löst **Objekt schreiben** dagegen über seinen eigenen Trigger
im selben Lauf aus, der auch den Impuls startet, schreibt es noch den Zustand vor dem Impuls.

- **Erneuter Trigger:** Ein neuer Trigger während des Impulses verlängert ihn — der Ausgang bleibt
  wahr, bis die Dauer ab dem letzten Trigger abgelaufen ist (nachtriggerbar, z. B. für
  Treppenhauslicht).
- **Langsame Blöcke:** Die Dauer zählt ab dem Lauf, der den Beginn des Impulses schreibt. Hält ein
  langsamer Block in diesem Lauf (z. B. **API Client**) dessen Schreibvorgänge auf, bleibt der
  Datenpunkt trotzdem die volle Dauer wahr. Der Beginn selbst wird zusammen mit den übrigen
  Schreibvorgängen dieses Laufs geschrieben, also erst nach dem langsamen Block.
- **Ketten:** Das Ende des Impulses beginnt — wie der Ablauf einer **Verzögerung** — eine neue
  Logik-Kaskade (bei einer Dauer unter einer Sekunde nicht).
- **Auslösung:** wie bei **Verzögerung** — steigende Flanke, einzelner Impuls oder erneutes
  Wahr-Telegramm am Eingang. Ein Bewegungsmelder, der während der Anwesenheit zyklisch „1“ sendet,
  hält den Impuls also an.
- **Pegel des Eingangs:** wie bei **Verzögerung** — ein Eingang, der wahr bleibt, verlängert den
  Impuls nach dem Speichern oder einem Neustart nicht.
- **Speichern und Neustart:** Ein laufender Impuls bleibt im Zustand des Blocks erhalten. Er endet
  auch nach dem Speichern des Logikblatts oder einem Neustart des Servers zum geplanten Zeitpunkt;
  ist dieser bereits vorbei, sofort.
- **Deaktivieren:** In einem deaktivierten Logikblatt läuft nichts. Ist der Impuls inzwischen
  abgelaufen, fällt der Ausgang beim erneuten Aktivieren auf falsch.
- **Löschen:** Wird das Logikblatt oder der Impuls-Block gelöscht, endet auch der Impuls; ein
  Datenpunkt, den er geschrieben hat, behält seinen letzten Wert.

## Countdown {#logic-block-countdown}

Zählt eine Restzeit herunter und gibt sie als Zahl und als fertigen Text aus — z. B. für
„Bewässerung läuft noch 20 Minuten“ oder die Restlaufzeit der Sauna. Eine steigende Flanke oder ein
erneutes Wahr-Telegramm am Eingang **Start** übernimmt **Stunden**, **Minuten** und **Sekunden** und
startet den Countdown; nicht verbundene Zeiteingänge zählen als 0. Liefert ein verbundener
Zeiteingang keinen Wert, z. B. weil sein Objekt noch keinen hat, wird der Start ignoriert.

::: tip Eigenes Logikblatt
Bei jeder Ausgabe läuft — wie bei Zeitsteuerung und Überschussregelung — das ganze Logikblatt. Den
Block deshalb auf ein eigenes Blatt legen, damit andere Write-Objekte nicht bei jedem Ausgabetakt
erneut schreiben (oder dort *Nur bei Änderung* aktivieren) und Statistikblöcke unveränderte Werte
nicht mehrfach zählen.
:::

- **Ausgänge:** **Stunden**, **Minuten** und **Sekunden** teilen die Restzeit auf, **Text** zeigt sie
  formatiert, **Restzeit (s)** und **Fortschritt (%)** eignen sich für Balken und Vergleiche.
  **Läuft** ist auch während einer Pause wahr.
- **Ende und Abbruch:** Bei 0 löst **Abgelaufen** einmal aus. **Stopp** vor dem Ablauf löst
  stattdessen **Abgebrochen** aus. Kommen Start und Stopp im selben Durchlauf, gewinnt Stopp. Ein
  Start mit der Dauer 0 löst **Abgelaufen** sofort aus. Beide Ausgänge sind Impulse: Ein
  angeschlossenes **Objekt schreiben** schreibt nur, wenn sie auslösen.
- **Pause:** Solange der Eingang wahr ist, bleibt die Restzeit stehen; danach läuft sie ohne Verlust
  weiter.
- **Bei erneutem Start:** **Neu starten** beginnt mit der vollen Zeit neu, **Ignorieren** ignoriert
  den Start, **Zeit addieren** addiert die neue Zeit zur Restzeit, **Neu starten, wenn länger**
  startet nur neu, wenn die neue Zeit länger ist als die Restzeit.
- **Ausgabetakt (s):** Abstand der Ausgaben in Sekunden, mindestens 0,5. Das
  Logikblatt läuft nur, wenn sich die angezeigte Restzeit ändert.
- **Textformat:** `hh:mm:ss`, `mm:ss` oder automatisch (Stunden nur bei Bedarf).
- **Ruhetext:** Ohne laufenden Countdown zeigt **Text** den Wert des Eingangs **Ruhetext**, sonst den
  konfigurierten Ruhetext.
- **Nach Server-Neustart:** **Fortsetzen** setzt den Countdown mit der richtigen
  Restzeit fort; ist er inzwischen abgelaufen, löst **Abgelaufen** einmal nach. **Abbrechen**
  verwirft ihn. Ist **Zustand über Neustart erhalten** aus, wird sein Zustand nicht gespeichert. In
  beiden Fällen gibt der Block nach dem Neustart einmal den Ruhezustand aus. Startet der ganze
  Rechner neu, bestimmt seine Uhr die Restzeit. Geht sie falsch, wird die Restzeit korrigiert, sobald
  die Uhr gestellt ist; ist das nicht eindeutig möglich, endet der Countdown eher zu früh als zu spät.
- **Deaktivieren oder Löschen** des Logikblatts verwirft den Countdown, ohne **Abgebrochen**
  auszulösen. Nach dem erneuten Aktivieren gibt der Block einmal den Ruhezustand aus; ein Start, der
  noch wahr ist, startet ihn nicht. Hängt der Start an einem Block, der erst mit einem Ereignis einen
  Wert liefert (z. B. **Python Script**), zählt das erste Ereignis, das ihn wahr macht, als Start.
- **Speichern** eines Logikblatts löst weder Start noch Stopp aus, auch wenn der Eingang danach wahr
  ist, etwa weil der Block neu ist oder anders verbunden wurde. Erst das nächste Ereignis zählt.

## Betriebsstunden {#logic-block-operating-hours}

Zählt Betriebsstunden, solange der **Aktiv**-Eingang wahr ist. Der **Reset**-Eingang setzt den
Zähler auf null zurück. „Zustand nach Neustart wiederherstellen" bestimmt, ob der Zählerstand
einen Server-Neustart übersteht.

## Sequenz {#logic-block-value-sequence}

Schreibt eine Folge von Werten mit konfigurierbaren Pausen dazwischen — z. B. für Blink- oder
Ablaufsteuerungen. Jeder **Schritt** definiert ein Zielobjekt (leer = reine Pause ohne Schreiben),
den zu schreibenden Wert und die Wartezeit (ms) bis zum nächsten Schritt; Schritte lassen sich per
Pfeil-Buttons verschieben, duplizieren und entfernen — „Blink-Vorlage" legt eine fertige
Ein/Aus-Sequenz an.

- **Ausführung** — Einmal, eine feste Anzahl Wiederholungen, oder solange der
  **Bedingung**-Eingang wahr ist.
- **Bei neuem Trigger** — was passiert, wenn während einer laufenden Sequenz erneut getriggert
  wird: Ignorieren, Neu starten (von vorne), oder Einreihen (nach Ende der aktuellen anhängen).
- **Abbrechen, wenn Bedingung false wird** — nur bei „Solange Bedingung wahr ist": bricht eine
  laufende Sequenz sofort ab, sobald die Bedingung nicht mehr erfüllt ist.

## Sensor Watchdog {#logic-block-timer-sensor-watchdog}

Überwacht bis zu 10 Eingänge auf das Ausbleiben neuer Telegramme. Jeder Eingang hat einen eigenen
**Timeout** (Sekunden), **Fault-Value**, optionalen Anzeigenamen und optionale **Wiederholung**
(Sekunden). Solange auf einem Eingang regelmässig ein Telegramm eintrifft, wird sein Wert
unverändert an den zugehörigen Ausgang durchgereicht; bleibt ein neues Telegramm länger als der
konfigurierte Timeout aus, liefert der Ausgang stattdessen den Fault-Value — so lange, bis wieder
ein Telegramm eintrifft.

**Wichtig beim Verdrahten:** Pro Eingang müssen sowohl **Wert** als auch **Geändert** vom
vorgeschalteten Objekt-lesen-Block verbunden werden. Nur ein echtes neues Telegramm (Geändert =
true) setzt den Timeout zurück — ein unverändert erneut gesendeter Wert zählt dabei ausdrücklich
weiterhin als Lebenszeichen (wichtig z. B. für Kontaktsensoren, deren Wert lange gleich bleiben
kann, obwohl sie aktiv senden). Ein bloßes Neu-Auswerten des Graphen (z. B. durch ein anderes
Ereignis oder den eigenen periodischen Scheduler) zählt dagegen **nicht** als Lebenszeichen. Ist
nur **Wert** verbunden, meldet der Eingang nach dem ersten Timeout einmalig einen Fehler und
erholt sich danach nie wieder — kein Bug, sondern die erwartete, sicherheitshalber
„fail-stale"-Reaktion auf die fehlende Geändert-Verbindung.

Der Baustein arbeitet über einen internen, periodischen Scheduler und erkennt einen abgelaufenen
Timeout auch dann, wenn im restlichen Graphen kein anderes Ereignis eintritt — anders als eine
Nachbildung aus Verzögerung/Impuls-Bausteinen, die nur auf ein neues Trigger-Signal reagieren und
sich nicht selbst „aufwecken".

Sobald ein Eingang neu in den Fault-Zustand wechselt, liefert **Fehlertext** eine Meldung wie
„Keine Daten von &lt;Name&gt;" und **Fehler-Trigger** einen Impuls — z. B. um eine Benachrichtigung
auszulösen. Ist **Wiederholung** auf 0 (Standard) gesetzt, geschieht das nur einmalig beim
Auslösen; mit einem Wert größer 0 löst der Trigger zusätzlich in diesem Intervall erneut aus,
solange der Eingang weiter ausbleibt — z. B. Prüfung alle 10 s, aber nur stündlich erneut
benachrichtigen. Erholt sich ein Eingang wieder (neues Telegramm trifft ein), wird kein weiterer
Trigger ausgelöst und die Wiederholung beginnt beim nächsten Ausbleiben von vorne.
