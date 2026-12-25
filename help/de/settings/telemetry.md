---
title: Nutzungsstatistik
---

# Nutzungsstatistik

Die Nutzungsstatistik findest du im Admin-GUI unter **Einstellungen → Nutzungsstatistik**. Der
Tab ist nur für Administratoren sichtbar.

## Anonyme Nutzungsstatistik {#settings-telemetry}

open bridge server kann einmal täglich melden, dass es diese Installation gibt und worauf sie
läuft. Die Funktion ist **aus**, bis ein Administrator zustimmt. Ohne Zustimmung verlässt dafür
keine einzige Anfrage den Server.

**Warum** — Downloads lassen sich zählen, laufende Installationen nicht. Die Zahlen helfen zu
entscheiden, welche Plattformen und Versionen weiter unterstützt werden und welche Adapter die
meiste Aufmerksamkeit verdienen.

**Wann gefragt wird** — bei der Ersteinrichtung in einem eigenen Schritt; bei bestehenden
Installationen einmal nach dem Login eines Administrators. Nach **Nein** oder **Später** erscheint
die Frage nicht wieder, die Auswahl bleibt hier im Tab jederzeit änderbar.

### Was gesendet wird

**Basis:**

| Feld | Inhalt | Beispiel |
|---|---|---|
| `schema` | Version des Datenformats | `1` |
| `installation_id` | zufällige ID, erst mit der Zustimmung erzeugt | `9f2c…` (UUID) |
| `version` | installierte OBS-Version | `2026.12.0` |
| `channel` | Art der Version | `stable`, `rc`, `nightly`, `dev` |
| `platform` | Installationsart | `docker`, `lxc`, `native`, `unknown` |
| `arch` | Prozessorarchitektur | `x86_64`, `aarch64` |
| `os_id` | Name des Betriebssystems | `debian`, `ubuntu` |
| `python` | Python-Version | `3.14` |

**Feature-Nutzung** — eine zweite, getrennte Zustimmung, die „Basis“ voraussetzt:

| Feld | Inhalt | Beispiel |
|---|---|---|
| `adapters` | Typen der aktivierten Adapter, ohne Anzahl | `knx`, `mqtt` |
| `datapoints_bucket` | Größenklasse der Datenpunkte | `<100`, `<1k`, `<10k`, `>=10k` |
| `history_backend` | Art der Historie | `sqlite`, `influxdb`, `timescaledb`, `none` |
| `logic_graphs_bucket` | Größenklasse der Logikblätter | `0`, `<10`, `<50`, `>=50` |

**Nie gesendet** werden Namen, Hostnamen, IP- oder MAC-Adressen, Benutzer, Datenpunkte,
Gruppenadressen, Werte, Einstellungen, Zeitzone oder Sprache. **Gesendete Daten anzeigen** zeigt
genau das JSON, das übertragen wird.

### Wohin und wie lange

Empfänger ist ausschließlich `telemetry.open-bridge.io`, ein Server des Projekts in der Schweiz
(Infomaniak). Gesendet wird verschlüsselt, direkt nach der Zustimmung und danach alle 24 Stunden
(± 2 Stunden). Die IP-Adresse wird dort nicht gespeichert. Pro Installation gibt es nur den
jeweils letzten Stand, keinen Verlauf; nach 90 Tagen ohne Meldung löscht ihn der nächste tägliche Löschlauf. Veröffentlicht
werden nur zusammengefasste Zahlen, in denen Gruppen mit weniger als fünf Installationen nicht
einzeln erscheinen.

Verantwortlich ist der Betreiber des Projekts; Kontakt und Rechte stehen in der
[Datenschutzerklärung](https://www.open-bridge.io/de/privacy/).

### Abschalten und löschen

- **Zustimmung zurückziehen** — „Basis“ ausschalten. OBS löscht die Installations-ID und weist
  den Server an, den Datensatz zu löschen. Ist der Server dabei nicht erreichbar, merkt sich OBS
  die alte ID nur für diese Löschung und versucht es nach jedem Neustart und etwa einmal täglich
  erneut. Nach 97 Tagen ohne Erfolg gibt OBS auf: Der Server löscht den Datensatz nach 90 Tagen ohne
  Meldung beim nächsten täglichen Löschlauf selbst, die Woche mehr überbrückt ausgefallene Läufe.
  Eine spätere Zustimmung erzeugt eine neue ID.
- **ID zurücksetzen** — ersetzt die ID durch eine neue und löscht den Datensatz der alten.
- **Dauerhaft per Konfiguration** — für Flotten und Server ohne Oberfläche. OBS sendet dann
  nichts, auch keine Löschanfrage, und stellt die Frage nicht:

```yaml
telemetry:
  enabled: false
```

Als Umgebungsvariable: `OBS_TELEMETRY__ENABLED=false`, in der `.env` der mitgelieferten
`docker-compose.yml`: `OBS_TELEMETRY_ENABLED=false`. Mit `true` schaltet sich die Statistik nicht
ein; dafür braucht es immer die Zustimmung im Admin-GUI.

Zustimmung und ID gehören zu dieser Installation: Konfigurations-Export und -Import,
Datenbank-Sicherungen (auch mit `obs-admin db backup`) und eine wiederhergestellte Datenbank
übertragen sie nicht.
