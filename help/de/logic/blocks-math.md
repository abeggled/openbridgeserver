---
title: "Bausteine: Mathematik"
---

# Bausteine: Mathematik

Berechnungs-, Statistik- und Zähler-Bausteine.

## Formel {#logic-block-math-formula}

Berechnet einen Ausdruck mit den Variablen `a` (= IN 1) und `b` (= IN 2), z. B. `a + b` oder
`(a - b) * 2`. Zusätzlich lässt sich eine **Ausgangs-Transformation** definieren — eine zweite
Formel mit der Variablen `x` (= Ergebnis der Hauptformel), z. B. für eine Einheitenumrechnung nach
der eigentlichen Berechnung. Für beide Formeln stehen Presets zum Multiplizieren/Dividieren sowie
`abs`, `round`, `min`, `max`, `sqrt`, `floor`, `ceil` und alle `math.*`-Funktionen zur Verfügung;
leer = keine Transformation.

## Rechenregeln {#logic-block-math-rules}

Berechnet aus **2–20 Eingängen** ein Ergebnis, in einer oder mehreren **Rechenregeln**. So ersetzt
ein Baustein eine ganze Kette von Formel-Bausteinen, z. B. um zehn Objekte zu summieren:
`in1 + in2 + in3 + in4 + in5 + in6 + in7 + in8 + in9 + in10`.

- **Anzahl Eingänge** bestimmt die Eingänge und damit die Variablen `in1` bis `inN`. Jede Regel
  darf alle davon verwenden.
- Die Regeln laufen **von oben nach unten**. Ab Regel 2 steht zusätzlich `x` für das Ergebnis der
  Regel direkt darüber. Die letzte Regel liefert den Ausgang **Ergebnis**.
- Die Reihenfolge lässt sich am Griff per Drag-and-drop ändern. Eine Regel bleibt immer bestehen.
- Operatoren und Funktionen sind dieselben wie beim Baustein **Formel**.

| Regel | Ausdruck | Ergebnis bei in1 = 4, in2 = 6, in3 = 3 |
| --- | --- | --- |
| 1 | `in1 + in2` | 10 |
| 2 | `x * in3` | 30 |
| 3 | `x + 2` | 32 |

Mit vertauschter zweiter und dritter Regel ist das Ergebnis 36.

Bei jeder Änderung eines Eingangs beginnt die Berechnung neu mit Regel 1 und den aktuellen
Eingangswerten. Aus einem früheren Durchlauf wird nichts übernommen.

**Ungültige Variablen** zeigt der Editor direkt an der betroffenen Regel an, z. B. `in11` bei zehn
Eingängen oder `x` in der ersten Regel, auch nach dem Verschieben oder nach dem Verringern der
Anzahl Eingänge.

**Fehlende Werte und Rechenfehler:** Der Baustein gibt **nichts** aus, auch kein Zwischenergebnis,
und ein direkt angeschlossenes **Objekt schreiben** schreibt nicht. Das gilt, wenn

- ein in einer Regel verwendeter Eingang nicht verbunden ist, noch keinen Wert hat oder keine Zahl
  liefert (anders als beim Baustein **Formel** zählt er nicht als 0). Das gilt auch für einen
  Eingang in dem Zweig einer Bedingung, der gerade nicht gebraucht wird;
- ein verwendeter Ausgang nur im Moment seines Ereignisses einen Wert sendet und gerade ruht: der
  **Ausgang** der **Flankenerkennung** sowie **Melden** und **Quittiert** von **Alarm mit
  Quittierung**. Die Trigger-Ausgänge der Flankenerkennung und der Überschussregelung zählen
  dagegen als 0, solange sie ruhen;
- eine Regel nicht berechnet werden kann, z. B. bei einer Division durch null;
- ein Ergebnis oder Zwischenergebnis keine endliche Zahl ist.

**Ganze Zahlen:** Eingänge sind Kommazahlen. Funktionen, die ganze Zahlen verlangen, brauchen
deshalb `floor`, z. B. `gcd(floor(in1), floor(in2))` oder `round(in1, floor(in2))`.

**Trigger an den Eingängen:** Solange ein Trigger-Ausgang von **Flankenerkennung**,
**Änderungsfilter**, **Verzögerung**, **Countdown** oder **Überschussregelung** ruht, schreibt
**Objekt schreiben** nur Ergebnisse, an denen dieser Trigger nichts ändern könnte, z. B. bei
`max(in1, in2)` mit einem Trigger an `in1` und dem Wert 50 an `in2`. Der Baustein **Trigger** und
der Ausgang **Geändert** von **Objekt lesen** zählen im Ruhezustand dagegen als 0, und das Ergebnis
wird geschrieben. Die Prüfung umfasst bis zu acht voneinander unabhängige
Trigger oder fünf **Flankenerkennungen**, bei denen beide Flanken verbunden sind. Bei mehr Triggern
schreibt es erst, wenn einer davon auslöst.

**Achtung bei einem weiteren Baustein dahinter:** Bausteine wie **Begrenzer**, **Skalieren** oder
**NOT** rechnen ohne Eingangswert mit 0 bzw. falsch weiter, wie nach jedem anderen Baustein ohne
Ergebnis. Ein **Objekt schreiben** dahinter schreibt dann diesen Wert. Begrenzen und Umrechnen
lässt sich stattdessen in einer letzten Regel, z. B. `max(0, min(100, x))`. Sonst hält ein
**Änderungsfilter** direkt vor **Objekt schreiben** den Wert zurück.

**Vor einem Alarm mit Quittierung:** Verbinde die Rechenregeln direkt mit **Alarm** oder
**Quittierung** und schreibe den Vergleich in die letzte Regel, z. B. `x > 50`. Ein fehlendes
Ergebnis ändert dann nichts am Alarm. Liegt ein anderer Baustein dazwischen, z. B. **Vergleich**
oder **NOT**, kann es einen Alarm auslösen, beenden oder quittieren.

Im Debug-Modus nennt die Fehlermeldung die Nummer der Regel. Eingänge, die keine Regel verwendet,
dürfen leer bleiben.

## Skalieren {#logic-block-math-map}

Skaliert einen Wert linear von einem Eingangsbereich (**Min/Max**) in einen Ausgangsbereich
(**Min/Max**) — z. B. einen Rohsensorwert 0–1023 auf 0–100 % umrechnen.

## Begrenzer {#logic-block-clamp}

Begrenzt den Eingangswert auf einen Bereich [**Min**, **Max**]. Werte außerhalb werden auf den
jeweiligen Grenzwert gesetzt (kein Abschneiden/Verwerfen).

## Zufallswert {#logic-block-random-value}

Gibt bei jedem **Trigger**-Signal einen zufälligen Wert zwischen **Minimum** und **Maximum** aus.
**Datentyp** „int" liefert eine Ganzzahl, „float" eine Gleitkommazahl mit einstellbaren
**Nachkommastellen**.

## Statistik {#logic-block-statistics}

Berechnet laufend Minimum, Maximum, Mittelwert und Anzahl über alle seit dem letzten Reset
empfangenen Werte. Der **Reset**-Eingang setzt alle vier Ausgänge zurück.

## Mittelwert {#logic-block-avg-multi}

Berechnet den aktuellen Mittelwert von 2–20 Eingängen sowie zusätzlich **gleitende Mittelwerte**
über feste Zeitfenster (1 Minute, 1 Stunde, 1 Tag, 7/14/30/180/365 Tage) — jeweils als eigener
Ausgang. Jeder neu empfangene Wert wird mit Zeitstempel gespeichert; „Zustand nach Neustart
wiederherstellen" entscheidet, ob diese Zeitreihe einen Server-Neustart übersteht.

## Min/Max Tracker {#logic-block-min-max-tracker}

Verfolgt Minimum und Maximum eines Werts über mehrere Zeitperioden gleichzeitig (täglich,
wöchentlich, monatlich, jährlich, sowie absolut seit Beginn) — jede Periode als eigenes
Ausgangspaar. Die periodenbezogenen Werte setzen sich automatisch beim jeweiligen Perioden-Wechsel
zurück (Tages-/Wochen-/Monats-/Jahreswechsel); nur „absolut" akkumuliert unbegrenzt. Für jede
Periode lässt sich optional ein Startwert vorgeben.

## Verbrauchszähler {#logic-block-consumption-counter}

Berechnet aus einem fortlaufend steigenden Zählerstand (z. B. Stromzähler-Gesamtwert) die
Verbrauchswerte je Periode: täglich, wöchentlich, monatlich, jährlich — sowie zusätzlich den
jeweiligen Wert der **Vorperiode** zum Vergleich (Vortag, Vorwoche, Vormonat, Vorjahr). Für
Zählerstand und jede Periode lässt sich optional ein Startwert vorgeben, z. B. beim erstmaligen
Einrichten mit einem bereits laufenden Zähler.

Als Zählerstand zählen nur endliche Zahlen (ein Wahrheitswert zählt als 1 bzw. 0). Leere Werte,
Text, `NaN` und Unendlich werden ignoriert; der letzte gültige Zählerstand bleibt die Basis. Ein
Wert **unter** der Basis wird nicht sofort übernommen, sondern vorgemerkt. Steigt der Zähler danach
wieder auf höchstens 10 % unter die Basis oder darüber, war der tiefe Wert ein Ausreißer: Die Basis
bleibt, und gezählt wird erst, was über sie hinausgeht. Steigt er dagegen tiefer unten an, gilt das
als Zählerwechsel oder -rücksetzung, und ab dort zählt nur dieser Anstieg — der unbeobachtete
Verbrauch vor dem ersten tiefen Wert wird nicht geschätzt. Ein echter Zählerwechsel, dessen erster
Anstieg schon im 10-%-Band liegt, wird deshalb erst gezählt, sobald der Zähler die alte Basis
überschreitet.

## Sommer/Winter (DIN) {#logic-block-heating-circuit}

Sommer/Winter-Umschaltung für die Heizungssteuerung nach DIN (Mannheimer Methode), basierend auf
der Außentemperatur am Eingang. Drei feste Messzeitpunkte pro Tag (07:00, 14:00, 21:00) ergeben
ein gewichtetes **Tagesmittel** (`T1 + T2 + 2×T3) / 4`); ein gleitendes **Monatsmittel** aus den
letzten 31 Tagesmitteln glättet zusätzlich. Der **Heizmodus**-Ausgang schaltet EIN, wenn das
Tagesmittel die **Grenztemperatur** unterschreitet, und erst AUS, wenn Grenztemperatur +
**Hysterese** überschritten wird (verhindert häufiges Umschalten). Fehlende Messzeitpunkte werden
beim Start soweit möglich aus der Historie ergänzt; der Zustand übersteht einen Neustart.
