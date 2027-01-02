---
title: Objekt-Detail
---

# Objekt-Detail

Zeigt ein einzelnes Objekt vollständig: seinen Live-Wert, alle Eigenschaften und jede Stelle,
mit der es verbunden ist — Adapter-Verknüpfungen, Logik-Nutzung und Hierarchie-Zuordnungen.
Erreichbar über einen Klick auf den Namen eines Objekts in der Liste **Objekte**.

## Aktueller Wert {#datapoints-detail}

Zeigt den Live-Wert (aktualisiert über die WebSocket-Verbindung), dessen Zeitstempel und das
MQTT-Topic (plus Alias, falls gesetzt). Ein Schreib-Element erscheint — ein Wahr/Falsch-
Umschalter bei BOOLEAN-Objekten, sonst ein Textfeld —, sobald mindestens eine aktivierte
Verknüpfung Werte entgegennehmen kann. Gesperrt ist der Bereich nur dann, wenn es
mindestens eine solche Verknüpfung gibt und keine davon schreibt. Nicht mitgezählt werden
dabei deaktivierte Verknüpfungen und die des Meldungs-Adapters: hat ein Objekt nur solche
— oder gar keine Verknüpfungen —, bleibt es beschreibbar, und der Wert lebt dann nur in OBS. Das Schreiben läuft über
denselben Weg wie jede andere Schreibquelle.

## Eigenschaften {#datapoints-detail-properties}

Name, Datentyp, Einheit, Tags sowie die Einstellungen „Wert dauerhaft speichern" /
„Historie aufzeichnen", dazu Erstellungs- und letzter Änderungszeitstempel. „Bearbeiten"
öffnet dasselbe Formular wie beim Anlegen eines Objekts; „Historie" springt zur Seite
**Historie**, vorgefiltert auf dieses Objekt.

## Hierarchie-Zuordnungen {#datapoints-detail-hierarchy}

Zeigt, welchen Hierarchieknoten dieses Objekt aktuell zugeordnet ist, und erlaubt einem
Admin, Zuordnungen über eine Suche im Hierarchiebaum hinzuzufügen oder zu entfernen — siehe
die Hierarchie-Dokumentation unter **Einstellungen** dafür, wie die Hierarchie selbst
verwaltet wird.

## Adapter-Verknüpfungen {#datapoints-detail-bindings}

Jede Adapter-Verknüpfung dieses Objekts, mit Richtung (Lesen/Schreiben/Lesen und Schreiben)
und Aktivierungsstatus. Eine KNX-Verknüpfung zeigt zusätzlich die beteiligte(n)
Gruppenadresse(n), die dafür bekannten KNX-Geräte sowie deren Kommunikationsobjekte, sofern
dieser Kontext verfügbar ist. „Verknüpfung hinzufügen" öffnet das Formular für eine neue
Adapter-Verbindung; jede bestehende Verknüpfung lässt sich von hier aus bearbeiten oder
löschen.

Eine KNX-Verknüpfung nimmt neben der Gruppenadresse optional eine
**Rückmelde-Gruppenadresse** auf, zum Beispiel für einen Schaltaktor, der Befehle auf `1/2/3`
empfängt und seinen Zustand auf `1/2/4` meldet. Bei „Lesen" und „Lesen/Schreiben" übernimmt
das Objekt Werte von beiden Adressen, und Leseanfragen von OBS gehen an die Rückmelde-GA.
Geschrieben wird immer auf die Gruppenadresse. Zum Entfernen das Feld leeren und speichern.

Admins sehen bei jeder Gruppenadresse einer KNX-Verknüpfung zusätzlich ihre **Gesundheit**
(#1474) und können sie überwachen lassen:

- *Passiv überwachen* — sendet nichts; erwartet innerhalb des Fensters ein Telegramm auf der
  Gruppenadresse. Für zyklisch sendende Funktionen (Temperaturen, Zählerstände) die
  schonendste Variante. Ein Telegramm meldet sofort „Liefert Werte“; ausgewertet wird einmal
  pro Fenster, ein eigenes Intervall gibt es nicht. „Liefert keine Werte“ ist erst nach einem
  ganzen beobachteten Fenster möglich — nach dem Start oder einer Wiederverbindung meldet
  „Jetzt prüfen“ bis dahin, wie lange es noch dauert. Es zählen nur Telegramme, die über
  die prüfende Adapterinstanz ankommen.
- *Aktiv lesen* — sendet ein `GroupValueRead`; ein Gerät mit gesetztem Lese-Flag antwortet.
  Die Antwort aktualisiert den Wert, löst aber weder Weiterleitung noch Logik aus.
- *Erwarteter Absender* (optional) — leer zählt jedes Gerät; mit Adresse zählt nur dieses
  Gerät: Passiv werden Telegramme anderer ignoriert, beim aktiven Lesen gilt eine Antwort nur
  von anderen Geräten als Fehlschlag. Ändert man Methode, Fenster oder erwarteten Absender,
  beginnt die Auswertung neu.

Fehlschläge in Folge lösen nach der eingestellten Schwelle einen Alarm aus, die Entwarnung
braucht die eingestellte Anzahl Erfolge. „Jetzt prüfen" führt die eingestellte Methode sofort
aus, ohne Überwachung ein Lesen. Alle überwachten Gruppenadressen stehen gesammelt in der
**KNX-Diagnose**.

## Logik-Verknüpfungen {#datapoints-detail-logic}

Jeder Logik-Graph-Knoten, der dieses Objekt liest oder beschreibt, mit einem Link, der den
Graphen im **Logik**-Editor öffnet.
