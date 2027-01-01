# open bridge multiprotocol ai server

![**open bridge server** Logo](logo/obs_logo_light.svg#gh-light-mode-only)
![**open bridge server** Logo](logo/obs_logo_dark.svg#gh-dark-mode-only)

![Version](https://img.shields.io/github/v/release/open-bridge-project/openbridgeserver?style=for-the-badge)
[![Tests][tests-badge]][tests]
[![Coverage][coverage-badge]][coverage]

> 🇬🇧 [English version](/README.md)

**Offene Gebäudeautomations-Plattform — verbindet KNX, Modbus, MQTT, Home Assistant und mehr**

open bridge verbindet verschiedene Gebäudetechnik-Protokolle zu einem einheitlichen System. Alle Werte lassen sich über eine Weboberfläche überwachen, per Logik verknüpfen und über MQTT weitergeben — ohne proprietäre Konfigurationsdateien.

---

## Was kann open bridge?

| Funktion | Beschreibung |
|---|---|
| **Protokolle** | KNX/IP (Tunneling + Routing + KNX IP Secure), Modbus TCP, Modbus RTU, 1-Wire, externes MQTT, Home Assistant, ioBroker, SNMP, Anwesenheitssimulation, Zeitschaltuhr |
| **Mehrere Instanzen** | Beliebig viele Instanzen pro Protokoll (z. B. 2× KNX, 3× Modbus TCP) |
| **Protokoll-Brücke** | Ein KNX-Wert wird automatisch in ein Modbus-Register geschrieben — und umgekehrt |
| **Logik-Editor** | Visuelle Automatisierungslogik ohne Programmierung: 35+ Blocktypen, Zeitpläne, Formeln, Python-Skripte, Benachrichtigungen, HTTP-Anfragen, Sonnenstand |
| **MQTT** | Stabiler UUID-Topic + lesbarer Alias-Topic; Retain-Unterstützung |
| **Weboberfläche** | Vollständige Bedienung über den Browser — kein separates Programm nötig |
| **Datenbank** | SQLite — keine externe Datenbank erforderlich |
| **Verlauf** | Werteverlauf mit Diagramm, Aggregation nach Zeit (Std / Tag / Woche …); pro Datenpunkt konfigurierbar |
| **Änderungsprotokoll** | Letzten N Wertänderungen einsehbar (RingBuffer) — aktualisiert sich live |
| **Alles sofort** | Änderungen greifen ohne Neustart |
| **Installation** | Docker Compose, direkt als Python-Programm oder als Proxmox LXC-Template |
| **Lizenz** | MIT (kostenlos und quelloffen) |

---

## Inhaltsverzeichnis

1. [Schnellstart — Proxmox LXC](#schnellstart--proxmox-lxc)
2. [Schnellstart — Docker Compose](#schnellstart--docker-compose)
3. [Konfiguration](#konfiguration)
4. [Wie funktioniert open bridge?](#wie-funktioniert-open-bridge)
5. [Datenpunkte](#datenpunkte)
6. [Verknüpfungen (Bindings)](#verknüpfungen-bindings)
7. [Suche](#suche)
8. [Adapter](#adapter)
9. [Verlauf (History)](#verlauf-history)
10. [Änderungsprotokoll (RingBuffer)](#änderungsprotokoll-ringbuffer)
11. [Sicherung & Wiederherstellung](#sicherung--wiederherstellung)
12. [Systemstatus](#systemstatus)
13. [Log-Viewer](#log-viewer)
14. [Live-Verbindung (WebSocket)](#live-verbindung-websocket)
15. [Logik-Editor](#logik-editor)
16. [Adapter-Konfiguration](#adapter-konfiguration)
    - [KNX-Adapter](#knx-adapter)
    - [Modbus-TCP-Adapter](#modbus-tcp-adapter)
    - [Modbus-RTU-Adapter](#modbus-rtu-adapter)
    - [1-Wire-Adapter](#1-wire-adapter)
    - [MQTT-Adapter (externer Broker)](#mqtt-adapter-externer-broker)
    - [MESSAGE-Adapter](#message-adapter)
    - [Home-Assistant-Adapter](#home-assistant-adapter)
    - [ioBroker-Adapter](#iobroker-adapter)
    - [SNMP-Adapter](#snmp-adapter)
    - [Anwesenheitssimulation-Adapter](#anwesenheitssimulation-adapter)
    - [Zeitschaltuhr-Adapter](#zeitschaltuhr-adapter)
17. [MQTT-Topics](#mqtt-topics)
18. [Datentypen](#datentypen)
19. [Einstellungen](#einstellungen)
20. [Hilfsskripte](#hilfsskripte)
21. [Visualisierung (Visu)](#visualisierung-visu)
    - [e-Ink Displays](#e-ink-displays)
    - [Grundriss- und Anlagenschema-Widget](#grundriss--und-anlagenschema-widget)
22. [Entwicklung](#entwicklung)
    - [Lokale Entwicklung mit PyCharm](#lokale-entwicklung-mit-pycharm)
    - [Lokale Git-Hooks (Pre-Push Gate)](#lokale-git-hooks-pre-push-gate)

---

## Schnellstart — Proxmox LXC

Das LXC-Template enthält ein vollständiges Ubuntu 26.04-System mit **open bridge server** und startet den Dienst automatisch beim Hochfahren des Containers.

**Schritt 1 — Template herunterladen**

1. Auf der [Release-Seite](../../releases/latest) die Assets aufklappen und via rechter Maustaste die URL der `.tar.zst`-Datei der gewünschten Architektur kopieren:

   ![ProxmoxDownloadFromURL](docs/Release-Assets.png)

2. In der Proxmox-Weboberfläche zu **Datacenter → Storage → local → CT Templates** navigieren.
3. **Download from URL** klicken.
4. Die kopierte URL einfügen und auf **Query URL** klicken.
5. Wenn nicht bereits aktiviert, im Popup unten rechts **Advanced** aktivieren.
6. Als Hash-Algorithmus **SHA256** auswählen.
7. Auf der [Release-Seite](../../releases/latest) im Abschnitt **Checksums** via Copy-Button die Checksumme des gewünschten Templates kopieren:

   ![ProxmoxDownloadFromURL](docs/Release-Asset-Checksums.png)

   Achtung: Wenn die Checksummen direkt aus der Spalte neben den Assets kopiert wurden, muss der Prefix `SHA256:` entfernt werden, da Proxmox diesen nicht erwartet!
8. Zurück auf der Proxmox-Weboberfläche den kopierten Hash unter **Checksum** einfügen.
9. Das sollte jetzt beispielsweise so aussehen:

   ![ProxmoxDownloadFromURL](docs/ProxmoxDownloadFromURL.png)

10. Auf **Download** klicken.


**Schritt 2 — Container erstellen**

1. Im Proxmox-Menü **Create CT** wählen.
2. Als Template das gerade heruntergeladene `openbridgeserver-lxc_…` auswählen.
3. Hostname, Passwort, CPU, RAM und Netzwerk nach Bedarf konfigurieren — empfohlen: mindestens 512 MB RAM.
4. Container starten.

**Schritt 3 — Zugriff**

| Dienst | Adresse |
|---|---|
| **open bridge server** Weboberfläche + API | `http://<container-ip>:8080` |

OBS liefert keine Zugangsdaten aus, deshalb zeigt der erste Start ausschliesslich die
Einrichtungsseite: Öffne die Adresse oben im Browser und lege Benutzername und Passwort des
Administrators fest. Jede andere Seite, die API und die Visu bleiben blockiert, bis dieses Konto
existiert.

Erledige das direkt nach der Installation — bis das Konto angelegt ist, kann es jeder anlegen, der
den Server im Netzwerk erreicht. Eine Installation, die auf diesem Weg nie beanspruchbar sein
darf, legt den Eigentümer stattdessen offline an, bevor der Dienst erreichbar ist:

```bash
obs-admin auth first-owner <benutzername> --password-stdin
```

**Sicherheitskonfiguration** (erforderlich):

```bash
# Umgebungsvariablen in /etc/obs.env setzen, z. B.:
OBS_MQTT__HOST=192.168.1.10
# Wird im LXC-Template automatisch beim ersten Start gesetzt (zufällig, pro Container).
# Nur bei manuellem Override setzen:
OBS_SECURITY__JWT_SECRET=<mindestens-32-zufällige-zeichen>

# Dienst neu starten
systemctl restart obs
```

---

## Schnellstart — Docker Compose

Der Compose-Stack betreibt **open bridge server** zusammen mit einem eigenen Mosquitto-Broker.
Auf dem Host wird nichts außer Docker benötigt.

**Schritt 1 — Stack holen**

```bash
git clone https://github.com/open-bridge-project/openbridgeserver.git
cd openbridgeserver
cp .env.example .env      # optional — MQTT-Dienstpasswort, Host-Ports, Instanzname
```

**Schritt 2 — Stack starten**

```bash
docker compose up -d
```

**Schritt 3 — Administrator-Passwort festlegen**

Öffne `http://<host-ip>:8080` im Browser. OBS liefert keine Zugangsdaten aus, deshalb zeigt eine
frische Installation ausschliesslich ihre Einrichtungsseite: Benutzername und Passwort dort
eintragen, fertig — keine Shell, kein `docker exec`, kein Neustart. Jede andere Seite, die API und
die Visu bleiben blockiert, bis dieses Konto existiert.

Erledige das direkt nach dem Start — bis das Konto angelegt ist, kann es jeder anlegen, der den
Server im Netzwerk erreicht. Eine Installation, die auf diesem Weg nie beanspruchbar sein darf,
legt den Eigentümer stattdessen offline an, bevor der Container erreichbar ist:

```bash
docker compose up -d mosquitto
```

```bash
printf '%s\n' '<passwort>' | docker compose run --rm --no-deps -T obs obs-admin auth first-owner <benutzername> --password-stdin
```

```bash
docker compose up -d
```

`--no-deps` verhindert, dass Compose die Abhängigkeiten ein zweites Mal hochzieht; Mosquitto muss
bereits laufen, weil der `obs`-Dienst dessen PID-Namespace teilt. Wird der Stack ohne
Compose-Datei verwaltet (Portainer, ein einfaches `docker run`), läuft derselbe Befehl im
Container selbst: `docker exec -i <container> obs-admin auth first-owner <benutzername> --password-stdin`.

**Schritt 4 — Zugriff**

| Dienst | Adresse |
|---|---|
| **open bridge server** Weboberfläche + API | `http://<host-ip>:8080` |

**Sicherheitskonfiguration**: Der Container erzeugt beim ersten Start ein zufälliges JWT-Secret pro
Instanz und legt es im Daten-Volume ab (`/data/secrets/jwt-secret`) — hier ist nichts zu
konfigurieren. `OBS_JWT_SECRET` in `.env` nur setzen, um ein eigenes Secret festzulegen; ein
späterer Wechsel entwertet alle ausgegebenen Tokens. Das Mosquitto-Dienstkonto
(`OBS_MQTT_USERNAME` / `OBS_MQTT_PASSWORD`) teilen sich beide Container und ist nur im
Compose-Netz erreichbar — der veröffentlichte Port `1883` macht eine Änderung des Standardwerts
trotzdem sinnvoll.

---

## Konfiguration

Die Konfiguration wird in dieser Reihenfolge geladen (höher = Vorrang):

1. Umgebungsvariablen (`OBS_<ABSCHNITT>__<SCHLÜSSEL>`)
2. `config.yaml` (Pfad über `OBS_CONFIG`, Standard: `./config.yaml`)
3. Eingebaute Standardwerte

```yaml
server:
  host: 0.0.0.0               # Netzwerkschnittstelle
  port: 8080                  # Port der Weboberfläche
  log_level: INFO             # Protokollstufe: DEBUG|INFO|WARNING|ERROR

mqtt:
  host: localhost             # Interner Mosquitto-Broker
  port: 1883
  username: null              # Zugangsdaten für internen Broker
  password: null

database:
  path: /data/obs.db      # Datenbankdatei

message_archive:
  path: /data/archives/messages.sqlite3  # separate Archiv-DB für Meldungsarchive

ringbuffer:
  storage: file               # Änderungsprotokoll: file-only (Datei)
  max_entries: 10000          # Maximale Anzahl Einträge
  max_file_size_bytes: null   # Optional: harte Dateigrenze für den Ringbuffer
  max_age: null               # Optional: maximale Eintrags-Alterung in Sekunden

security:
  jwt_secret: changeme        # Sitzungsschlüssel — unbedingt ändern!
  jwt_expire_minutes: 1440    # Laufzeit des Access-Tokens (Standard: 24 Stunden)
  # Optionaler Override für die Allowlist privater/interner URL-Ziele.
  # Standard: OBS_SECRET_FILE_DIR/url-target-allowlist.yaml, wenn OBS_SECRET_FILE_DIR gesetzt ist,
  # sonst secrets/url-target-allowlist.yaml neben der konfigurierten Datenbank.
  # url_target_allowlist_path: /data/secrets/url-target-allowlist.yaml
```

> **Hinweis:** Der `mqtt`-Abschnitt betrifft den **internen** Mosquitto-Broker. Externe MQTT-Broker werden als separate Adapter-Instanzen eingerichtet (siehe [MQTT-Adapter](#mqtt-adapter-externer-broker)).

> **Hinweis:** `jwt_expire_minutes` begrenzt die Laufzeit eines einzelnen **Access-Tokens**, nicht
> die Dauer der Anmeldung. `POST /api/v1/auth/login` liefert zusätzlich einen 30 Tage gültigen
> Refresh-Token, mit dem Admin-GUI und Visu den Access-Token automatisch erneuern. Ein Browser, der
> mindestens alle 30 Tage genutzt wird, muss sich deshalb nicht neu anmelden; ein kleinerer Wert
> verkürzt nur das Zeitfenster, in dem ein entwendeter Access-Token nutzbar ist.

### Offline-Administration mit `obs-admin`

Für Support- und Fehlerfälle gibt es ein Offline-CLI, das direkt auf die SQLite-Konfigurationsdatenbank zugreift und keinen laufenden OBS-HTTP-Server benötigt.

Im LXC-Template wird der Befehl direkt im Container ausgeführt:

```bash
obs-admin status
obs-admin db info
obs-admin adapters list
obs-admin adapters disable <instanz-id-oder-name>
obs-admin adapters enable <instanz-id-oder-name>
obs-admin bindings list --adapter <instanz-id-oder-name>
obs-admin bindings disable <binding-id>
obs-admin loglevel set DEBUG
obs-admin support-package create --output /tmp/obs-support.json
```

Im Docker-Betrieb wird der Befehl auf dem Host im OBS-Container ausgeführt, zum Beispiel:

```bash
docker compose exec obs obs-admin status
docker compose exec obs obs-admin adapters disable <instanz-id-oder-name>
```

Falls die Datenbank nicht am normalen Pfad liegt, kann sie explizit angegeben werden:

```bash
obs-admin --db /data/obs.db adapters list --json
obs-admin --db /data/obs.db db backup --output /var/backups/obs/
```

Schreibende Befehle erzeugen standardmäßig vor der Änderung ein SQLite-Backup neben der Datenbank. Das Offline-Supportpaket verwendet dieselbe zentrale Sanitizing-Logik wie die Support-API und redigiert Secrets, Tokens, Passwörter, Endpunkte und vollständige Pfade.

### URL-Ziel-Allowlist für interne Dienste

Backend-Abrufe aus Logik-API-Client-Knoten, iCalendar-Knoten, Pushover-`image_url`-Anhängen (interne HTTP-Kameras brauchen einen Allowlist-Eintrag; öffentliche Bildquellen müssen HTTPS verwenden), dem Kamera-Proxy und der Wetter-API blockieren private/lokale Netzwerkziele standardmäßig. Admins können bewusst benötigte interne Ziele unter **Einstellungen → Sicherheit → URL-Ziel-Allowlist** freigeben oder die YAML-Datei bearbeiten, die über `security.url_target_allowlist_path` konfiguriert ist.

Standardmäßig wird die YAML-Datei nach `OBS_SECRET_FILE_DIR/url-target-allowlist.yaml` geschrieben, wenn `OBS_SECRET_FILE_DIR` gesetzt ist. Sonst schreibt OBS nach `secrets/url-target-allowlist.yaml` neben der konfigurierten Datenbankdatei. Für private Ziele sollte eine IP-Adresse oder ein CIDR-Eintrag verwendet werden, zum Beispiel `192.168.1.23/32` für eine einzelne LAN-Kamera oder `10.38.113.0/24` für ein internes Netz.

Wenn ein Hostname wie `internal.example` auf eine private IP-Adresse auflöst, muss die aufgelöste IP beziehungsweise das passende CIDR-Netz freigegeben werden. Ein reiner Hostname-Eintrag hebt die private-IP-Sperre nicht auf und umgeht keine DNS-Validierung.

### Telemetrie (opt-in)

OBS kann eine anonyme Nutzungsstatistik an das Projekt senden: Version, Installationsart, Architektur, Betriebssystem und Python-Version und, mit einer zweiten Zustimmung, die verwendeten Adapter-Typen und grobe Größenklassen. **Sie ist aus, bis ein Administrator zustimmt**, entweder bei der Ersteinrichtung, in der einmaligen Frage nach dem Login oder unter **Einstellungen → Nutzungsstatistik**. Dort steht auch das genaue JSON, und die Zustimmung lässt sich jederzeit zurückziehen. Namen, Adressen, Datenpunkte und Einstellungen werden nie gesendet.

`OBS_TELEMETRY__ENABLED=false` (oder `telemetry.enabled: false` in der `config.yaml`) schaltet sie dauerhaft ab und blendet die Frage aus. Was wohin gesendet und wie lange gespeichert wird: [Hilfeseite](help/de/settings/telemetry.md), [Datenschutzerklärung](https://www.open-bridge.io/de/privacy/), [veröffentlichte Zahlen](https://github.com/open-bridge-project/openbridgeserver-ops/tree/main/stats).

---

## Wie funktioniert open bridge?

```
┌──────────────────────────────────────────────────────────────┐
│                        open bridge server                    │
│                                                              │
│  ┌─────────────────────┐  Wertänderung  ┌─────────────────┐  │
│  │   Adapter-Instanzen │ ─────────────▶ │   Ereignisbus   │  │
│  │                     │ ◀── schreiben  │  (verteilt an   │  │
│  │  KNX, Modbus,       │                │  alle Abnehmer) │  │
│  │  MQTT, 1-Wire …     │                └──┬──────┬───────┘  │
│  └─────────────────────┘                   │      │          │
│                                     ┌──────▼─┐ ┌──▼──────┐   │
│                                     │ Werte- │ │ Verlauf │   │
│                                     │ Abbild │ │ RingBuf │   │
│                                     │        │ │ MQTT    │   │
│                                     └────────┘ │ WS      │   │
│                                                └─────────┘   │
│                                                              │
│  ┌───────────────────────────────────────────────────────┐   │
│  │                  Logik-Editor                         │   │
│  │  Wertänderung → Graph ausführen → DataPoint schreiben │   │
│  └───────────────────────────────────────────────────────┘   │
│                                                              │
│  ┌───────────────────────────────────────────────────────┐   │
│  │                   REST-API + WebSocket                │   │
│  └───────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────────────────────┘
```

**Kernprinzipien:**
- **Adapter** lesen Werte aus dem Gebäude (KNX-Telegramm, Modbus-Register, MQTT-Nachricht, …) und melden sie an den Ereignisbus.
- Der **Ereignisbus** verteilt jeden Wert gleichzeitig an: Werteabbild (aktueller Stand), Verlauf, Änderungsprotokoll, MQTT-Broker, WebSocket-Clients und den Logik-Editor.
- Der **Logik-Editor** reagiert auf Wertänderungen, führt Automatisierungslogiken aus und schreibt Ergebnisse zurück in DataPoints.
- **Protokoll-Brücke:** Wenn ein Wert über ein Protokoll empfangen wird, schreibt **open bridge server** ihn automatisch über alle anderen verknüpften Protokolle weiter — ohne zusätzliche Konfiguration.

---

## Datenpunkte

Ein Datenpunkt ist das zentrale Objekt in **open bridge server**. Jeder physische oder virtuelle Wert im System — eine Temperatur, ein Schaltzustand, ein Energiezähler — ist ein Datenpunkt.

```
GET    /api/v1/datapoints?page=0&size=50       # Liste (seitenweise)
POST   /api/v1/datapoints                      # Neu anlegen
GET    /api/v1/datapoints/{id}                 # Einzelnen laden (inkl. aktueller Wert)
PATCH  /api/v1/datapoints/{id}                 # Ändern
DELETE /api/v1/datapoints/{id}                 # Löschen (entfernt auch alle Verknüpfungen)
GET    /api/v1/datapoints/{id}/value           # Nur den aktuellen Wert
```

**Felder:**

| Feld | Beschreibung |
|---|---|
| `name` | Lesbarer Name, z. B. „Wohnzimmer Temperatur" |
| `data_type` | Datentyp: `BOOLEAN`, `INTEGER`, `FLOAT`, `STRING`, `DATE`, `TIME`, `DATETIME` |
| `unit` | Einheit, z. B. `°C`, `%rH`, `kWh`, `lx`, `mm/h`, `nSv/h` |
| `tags` | Schlagwörter zum Gruppieren und Filtern |
| `persist_value` | Letzten Wert beim Neustart wiederherstellen (Standard: `true`) |
| `record_history` | Werteverlauf in der Datenbank speichern (Standard: `true`). Auf `false` setzen um einen Datenpunkt von der History auszuschliessen. |
| `mqtt_topic` | Automatisch vergeben: `dp/{uuid}/value` |
| `mqtt_alias` | Lesbares Alias-Topic, z. B. `alias/klima/wohnzimmer/value` |

```bash
# Temperatur-Datenpunkt anlegen
curl -X POST http://localhost:8080/api/v1/datapoints \
  -H "Authorization: Bearer {token}" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Wohnzimmer Temperatur",
    "data_type": "FLOAT",
    "unit": "°C",
    "tags": ["klima", "wohnzimmer"]
  }'
```

---

## Verknüpfungen (Bindings)

Eine Verknüpfung verbindet einen Datenpunkt mit einer Adapter-Instanz und einer Adresse (z. B. KNX-Gruppenadresse oder Modbus-Register).

```
GET    /api/v1/datapoints/{id}/bindings
POST   /api/v1/datapoints/{id}/bindings
PATCH  /api/v1/datapoints/{id}/bindings/{binding_id}
DELETE /api/v1/datapoints/{id}/bindings/{binding_id}
```

**Richtungen:**

| Richtung | Bedeutung |
|---|---|
| `SOURCE` | Lesen: Adapter empfängt Werte und leitet sie an **open bridge server** weiter |
| `DEST` | Schreiben: **open bridge server** sendet Werte an den Adapter |
| `BOTH` | Beides gleichzeitig |

**Wert-Transformation (`value_formula`):**

Optional: eine Formel, die auf den Wert angewendet wird, bevor er ins System eingeht (SOURCE) oder herausgeht (DEST). Die Variable ist immer `x`.

```json
{ "value_formula": "x / 10" }
```

| Formel | Wirkung |
|---|---|
| `x * 3600` | Stunden → Sekunden |
| `x / 10` | Festkomma durch 10 |
| `round(x, 2)` | Auf 2 Dezimalstellen runden |
| `max(0, min(100, x))` | Auf 0–100 begrenzen |

Verfügbare Funktionen: `abs`, `round`, `min`, `max` und alle `math.*`-Funktionen. Division durch null und ungültige Ergebnisse werden abgefangen — der ursprüngliche Wert bleibt erhalten.

> **Hinweis:** `round()` verwendet mathematisches Runden (0.5 → aufrunden), nicht das in der Programmierung übliche „Bankers Rounding".

**Wert-Zuordnung (`value_map`):**

Optional: eine Tabelle, die Rohwerte auf andere Werte abbildet — nützlich z. B. bei Enumerationen oder Zustandstexten.

```json
{ "value_map": { "0": "Aus", "1": "Ein", "2": "Standby" } }
```

Der Schlüssel ist immer ein String (der Rohwert wird intern umgewandelt). Die Zuordnung prüft zuerst den exakten Schlüssel und danach ohne Beachtung der Gross-/Kleinschreibung, sodass `OFF` auch einen Eintrag wie `"off"` trifft. Gibt es keinen passenden Eintrag, wird der Originalwert unverändert weitergegeben. `value_map` wird nach `value_formula` angewendet.

**Sendefilter** (nur für DEST/BOTH, werden der Reihe nach geprüft):

| Filter | Beschreibung |
|---|---|
| `send_throttle_ms` | Mindestabstand zwischen zwei Schreibvorgängen in Millisekunden |
| `send_on_change` | Nur senden wenn der Wert sich geändert hat |
| `send_min_delta` | Nur senden wenn die Abweichung zum letzten Wert mindestens so gross ist (absolut) |
| `send_min_delta_pct` | Nur senden wenn die Abweichung mindestens so gross ist (prozentual) |

**Beispiel: KNX-Temperatur → Modbus-Register**

```bash
# 1. Datenpunkt anlegen
DP_ID=$(curl -s -X POST http://localhost:8080/api/v1/datapoints \
  -H "Authorization: Bearer {token}" \
  -H "Content-Type: application/json" \
  -d '{"name":"Wohnzimmer Temperatur","data_type":"FLOAT","unit":"°C"}' \
  | jq -r .id)

# 2. KNX-Verknüpfung (Lesen von GA 1/2/3)
curl -X POST http://localhost:8080/api/v1/datapoints/$DP_ID/bindings \
  -H "Authorization: Bearer {token}" \
  -H "Content-Type: application/json" \
  -d '{"adapter_instance_id": "KNX-UUID", "direction": "SOURCE",
       "config": {"group_address": "1/2/3", "dpt_id": "DPT9.001"}}'

# 3. Modbus-Verknüpfung (Schreiben in Register 100)
curl -X POST http://localhost:8080/api/v1/datapoints/$DP_ID/bindings \
  -H "Authorization: Bearer {token}" \
  -H "Content-Type: application/json" \
  -d '{"adapter_instance_id": "MODBUS-UUID", "direction": "DEST",
       "config": {"unit_id": 1, "register_type": "holding", "address": 100, "data_format": "float32"}}'
```

---

## Suche

Servergestützte Suche über alle Datenpunkte. Gibt nie den gesamten Datenbestand zurück.

```
GET /api/v1/search?q=&tag=&type=&adapter=&page=0&size=50
```

| Parameter | Beschreibung |
|---|---|
| `q` | Suche im Namen |
| `tag` | Nach Schlagwort filtern |
| `type` | Nach Datentyp filtern (z. B. `FLOAT`) |
| `adapter` | Nach Protokoll filtern (z. B. `KNX`) |

---

## Adapter

Jeder Adapter-Typ kann in mehreren unabhängigen Instanzen betrieben werden. Alle Instanzen werden über die Weboberfläche oder die API verwaltet.

Die **Adapter-Konfiguration erfolgt vollständig über die Weboberfläche** — alle Felder werden aus dem JSON-Schema des jeweiligen Adapters dynamisch gerendert. Passwort-Felder erscheinen maskiert. Änderungen greifen sofort ohne Neustart.

```
GET    /api/v1/adapters/instances              # Alle Instanzen mit Status
POST   /api/v1/adapters/instances              # Neue Instanz anlegen
PATCH  /api/v1/adapters/instances/{id}         # Konfiguration ändern + neu verbinden
DELETE /api/v1/adapters/instances/{id}         # Stoppen + löschen
POST   /api/v1/adapters/instances/{id}/restart # Neu verbinden
POST   /api/v1/adapters/instances/{id}/test    # Verbindung testen

GET    /api/v1/adapters/{type}/schema          # JSON-Schema der Instanz-Konfiguration
GET    /api/v1/adapters/{type}/binding-schema  # JSON-Schema der Verknüpfungs-Konfiguration
```

### Anmeldung und Zugangsverwaltung

**open bridge server** unterstützt zwei Anmeldemethoden:

| Methode | Verwendung |
|---|---|
| Benutzername + Passwort → JWT-Token | Weboberfläche, Browser |
| API-Schlüssel (`X-API-Key: obs_…`) | Skripte, Automatisierungen |

```
POST   /api/v1/auth/login                              # Anmelden → Token erhalten
POST   /api/v1/auth/refresh                            # Token erneuern

GET    /api/v1/auth/users                              # Alle Benutzer (nur Admin)
POST   /api/v1/auth/users                              # Benutzer anlegen (nur Admin)
DELETE /api/v1/auth/users/{username}                   # Benutzer löschen (nur Admin)
POST   /api/v1/auth/me/change-password                 # Eigenes Passwort ändern

POST   /api/v1/auth/apikeys                            # API-Schlüssel anlegen
DELETE /api/v1/auth/apikeys/{id}                       # API-Schlüssel widerrufen

POST   /api/v1/auth/users/{username}/mqtt-password     # MQTT-Zugang einrichten
DELETE /api/v1/auth/users/{username}/mqtt-password     # MQTT-Zugang entziehen
```

**MQTT-Zugang:** Der interne Mosquitto-Broker ist passwortgeschützt. Jeder Benutzer kann einen separaten MQTT-Zugang (unabhängig vom Anmeldepasswort) erhalten, um sich direkt mit dem Broker zu verbinden.

---

## Verlauf (History)

Werteverlauf eines Datenpunkts — roh oder als Zusammenfassung.

```
GET /api/v1/history/{id}?from=&to=&limit=
GET /api/v1/history/{id}/aggregate?fn=avg&interval=1h&from=&to=
```

**Zusammenfassungsfunktionen:** `avg` (Durchschnitt), `min`, `max`, `last`

**Zeitintervalle:** `1m`, `5m`, `15m`, `30m`, `1h`, `6h`, `12h`, `1d`

Alle Zeitangaben richten sich nach der in den Einstellungen konfigurierten Zeitzone.

**Aufzeichnung steuern:** Das Feld `record_history` am Datenpunkt kontrolliert, ob Werte in den Verlauf geschrieben werden. Datenpunkte mit `record_history: false` werden vom History-Modul ignoriert. Die Verwaltung erfolgt unter Einstellungen → Verlauf.

---

## Änderungsprotokoll (RingBuffer)

Der RingBuffer speichert die letzten N Wertänderungen als Protokoll. In der Weboberfläche aktualisiert sich die Liste **sofort** (ohne Neuladen), da neue Einträge live über die WebSocket-Verbindung übertragen werden.

```
GET  /api/v1/ringbuffer?q=&adapter=&from=&limit=   # Einträge abfragen
POST /api/v1/ringbuffer/query                       # v2 Query-DSL (Filtergruppen + Pagination + Sortierung)
POST /api/v1/ringbuffer/export/csv                  # CSV-Export der vollständigen gefilterten Ergebnismenge
GET  /api/v1/ringbuffer/stats                       # Anzahl Einträge, Kapazität
POST /api/v1/ringbuffer/config                      # file-only + Kapazität ändern
```

Der Parameter `q` durchsucht sowohl den Namen als auch die ID des Datenpunkts.

`POST /api/v1/ringbuffer/query` verwendet eine Filter-DSL mit klarer Semantik:
- `filters.adapters.any_of`: OR innerhalb der Adapterliste.
- `filters.values`: typbewusste Wertfilter (`eq/ne/gt/gte/lt/lte/between/contains/regex`) passend zu `data_type`.
- `filters.metadata`: filterbare Snapshot-Metadaten aus DataPoint/Binding-Kontext (`tags`, `adapter_types`, `group_addresses`, `topics`, `entity_ids`, `register_types`, `register_addresses`).
- Filtergruppen (`time`, `adapters`, `datapoints`, `values`, `metadata`, `q`) werden per AND kombiniert.
- Zeitfilter unterstützen offene Ränder (`from` ohne `to`, `to` ohne `from`) und die Kombination aus absoluten Grenzen (`from`/`to`) plus relativen Offsets (`from_relative_seconds`/`to_relative_seconds`).
- Pagination über `pagination.limit` + `pagination.offset`, Sortierung über `sort.field` (`id|ts`) und `sort.order` (`asc|desc`).
- Das versionierte Metadatenmodell ist dokumentiert in `docs/ringbuffer-metadata-model-v1.md` (`metadata_version: 1`).

`POST /api/v1/ringbuffer/export/csv` nutzt denselben Request-Body wie `/query`, exportiert aber immer die vollständige gefilterte Ergebnismenge (Pagination der UI wird ignoriert).

CSV-Spalten: `id`, `ts`, `datapoint_id`, `name`, `topic`, `old_value_json`, `new_value_json`, `source_adapter`, `quality`, `metadata_version`, `metadata_json`.

---

## Sicherung & Wiederherstellung

Vollständige Konfigurationssicherung und -wiederherstellung. Bestehende Einträge werden aktualisiert, fehlende neu angelegt.

```
GET  /api/v1/config/export    # Sicherungsdatei herunterladen (JSON)
POST /api/v1/config/import    # Sicherungsdatei einspielen
```

Die Sicherung enthält: alle Datenpunkte, Verknüpfungen, Adapter-Instanzen und KNX-Gruppenadressen.

**KNX-Projektdatei importieren:**

```
POST /api/v1/knxproj/import   # .knxproj-Datei hochladen (multipart/form-data)
GET  /api/v1/knxproj/ga       # Importierte Gruppenadressen anzeigen
DELETE /api/v1/knxproj/ga     # Alle importierten Adressen löschen
```

Nach dem Import erscheinen die Gruppenadressen als Suchvorschläge im Verknüpfungs-Formular.

---

## Systemstatus

```
GET /api/v1/system/health      # Erreichbarkeit prüfen (kein Login nötig)
GET /api/v1/system/adapters    # Adapter-Status + Anzahl Verknüpfungen
GET /api/v1/system/datatypes   # Alle verfügbaren Datentypen
GET /api/v1/system/settings    # Systemeinstellungen lesen (z. B. Zeitzone)
PUT /api/v1/system/settings    # Systemeinstellungen ändern

GET /api/v1/adapters/knx/dpts  # Alle registrierten KNX-DPT-Typen auflisten
```

---

## Log-Viewer

Der Log-Viewer zeigt aktuelle Anwendungsmeldungen in Echtzeit. Die Admin-GUI zeigt die letzten 500 Einträge und streamt neue Einträge live via WebSocket.

```
GET /api/v1/system/logs?limit=N   # Aktuelle Log-Einträge (neueste zuerst, max. 500)
GET /api/v1/system/log-level      # Aktuellen Log-Level lesen (nur Admin)
PUT /api/v1/system/log-level      # Log-Level zur Laufzeit ändern (nur Admin)
```

Log-Einträge enthalten folgende Felder:

| Feld | Beschreibung |
|---|---|
| `ts` | Zeitstempel (ISO 8601, UTC) |
| `level` | Log-Level: `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `logger` | Logger-Name (Modulpfad) |
| `message` | Log-Meldung |

Der Log-Level kann ohne Neustart zur Laufzeit geändert werden (nur Admin). Der Puffer hält die letzten 500 Einträge und wird beim Neustart nicht gespeichert.

---

## Live-Verbindung (WebSocket)

Über die WebSocket-Verbindung werden Wertänderungen und neue RingBuffer-Einträge sofort an alle verbundenen Browser übertragen — kein manuelles Neuladen nötig.

```
WS /api/v1/ws?token={jwt}
```

**Datenpunkt abonnieren:**
```json
{"action": "subscribe", "datapoint_ids": ["uuid-1", "uuid-2"]}
```

**Eingehende Wertänderung:**
```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "v": 21.4,
  "u": "°C",
  "t": "2026-03-27T10:23:41.123Z",
  "q": "good"
}
```

**Neuer RingBuffer-Eintrag** (an alle Verbindungen, ohne Abo):
```json
{
  "action": "ringbuffer_entry",
  "entry": {
    "ts": "2026-03-27T10:23:41.123Z",
    "datapoint_id": "550e8400-...",
    "name": "Wohnzimmer Temperatur",
    "new_value": 21.4,
    "old_value": 21.1,
    "quality": "good",
    "source_adapter": "KNX"
  }
}
```

**Datenqualität (`q`):**

| Wert | Bedeutung |
|---|---|
| `good` | Wert erfolgreich empfangen, Verbindung aktiv |
| `bad` | Adapter getrennt oder Lesefehler |
| `uncertain` | Verbindung wird wiederhergestellt oder Wert möglicherweise veraltet |

---

## Logik-Editor

### Übersicht

Der Logik-Editor ermöglicht das visuelle Erstellen von Automatisierungsregeln — ohne Programmierkenntnisse. Blöcke werden per Drag & Drop auf einer Arbeitsfläche platziert und mit Verbindungslinien verknüpft.

**Ablauf:**
1. Ein **DP Lesen**-Block beobachtet einen Datenpunkt.
2. Ändert sich der Wert, führt **open bridge server** den gesamten Graphen aus.
3. Die Blöcke werden der Reihe nach berechnet.
4. Ein **DP Schreiben**-Block schreibt das Ergebnis zurück — das löst automatisch alle Adapter, MQTT, den Verlauf und den RingBuffer aus.
5. Der **Trigger**-Block löst den Graphen nach einem Zeitplan aus (z. B. täglich um 07:00 Uhr).

Der Graph kann auch manuell über den **▶ Ausführen**-Button gestartet werden.

**Zustände** (Hysterese, Speicher, Flankenerkennung, Statistik, Betriebsstunden, Min/Max-Tracker, Verbrauchszähler) werden in der Datenbank gespeichert und überleben einen Neustart.

Direkte Rückkopplungen werden im Editor validiert und beim Verbinden oder Speichern blockiert. Für kontrollierte Rückkopplungen wird ein **Speicher**-Block als explizite Tick-Grenze verwendet: Er gibt den Wert aus dem vorherigen Graph-Lauf aus und speichert den aktuellen Eingang für den nächsten Lauf.

Jeder Block — Funktionsblöcke wie Kommentarblöcke — lässt sich **umbenennen**: Ein Doppelklick auf den Blocktitel auf dem Logikblatt macht ihn zu einem Eingabefeld — Enter oder ein Klick daneben übernimmt den Namen, Escape bricht ab. Alternativ steht das Feld oben in den Blockeigenschaften zur Verfügung, also auch während einer Debug-Sitzung. Der eigene Name ersetzt den Standardtitel des Blocktyps auf der Karte und in den Blockeigenschaften; darunter bleiben Blocktyp und die generierte Block-ID als sekundäre Zeile sichtbar. Ein leerer Name stellt den Standardtitel wieder her. Verbindungen und Referenzen laufen weiterhin über die Block-ID, und das Umbenennen allein setzt gespeicherte Blockzustände (Speicher, Zähler, Statistik) nicht zurück. Umbenennen ist eine Bearbeitung des Logikblatts und steht daher nur Benutzern mit Schreibrechten zur Verfügung; ohne diese bleibt der Titel reine Anzeige.

Ein oder mehrere Blöcke lassen sich markieren (Shift + Rahmen aufziehen, oder Strg/Cmd-Klick für einzelne Blöcke) und per **Kopieren** / **Einfügen** (bzw. Strg/Cmd+C / Strg/Cmd+V) inklusive ihrer Einstellungen vervielfältigen — auch seitenübergreifend, indem man vor dem Einfügen auf ein anderes Logikblatt wechselt. Eingefügte Blöcke erscheinen leicht versetzt und bereits markiert, sodass sie sich sofort an die gewünschte Stelle verschieben lassen.

---

### Blocktypen

#### Konstante

| Block | Ausgänge | Beschreibung |
|---|---|---|
| **Festwert** | Wert | Gibt einen festen Wert aus — Zahl, Ein/Aus oder Text. |

#### Logik

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **UND** | A, B | Aus | Wahr wenn **alle** Eingänge wahr sind. |
| **ODER** | A, B | Aus | Wahr wenn **mindestens ein** Eingang wahr ist. |
| **NICHT** | Ein | Aus | Kehrt den Eingang um. |
| **EXKLUSIV-ODER** | A, B | Aus | Wahr wenn **genau ein** Eingang wahr ist. |
| **Binärstatistik** | Ein 1 … Ein 30 | Anzahl TRUE, Anzahl FALSE, Mehrheit TRUE, Gesamt, Anteil TRUE %, Gleichstand, Schwelle erreicht | Zählt TRUE/FALSE über 2–30 Binäreingänge (Negation je Eingang vor der Zählung). Unverbundene Eingänge werden standardmässig ignoriert oder als FALSE gezählt; mit „Schwelle“ entsteht ein „k von n“-Ausgang. Ohne Zustand. |
| **Speicher** | Ein, Zurücksetzen | Aus | Gibt den gespeicherten Wert aus dem vorherigen Graph-Lauf aus und speichert den aktuellen Eingang für den nächsten Lauf. Für kontrollierte Rückkopplungen verwenden. |
| **Vergleich** | A, B | Ergebnis | Vergleicht zwei Werte. Auswahl: `>` `<` `=` `>=` `<=` `≠` |
| **Flankenerkennung** | Ein, Zurücksetzen | Aus, Trigger-Steigend, Trigger-Fallend | Wertet den Eingang boolesch aus und reagiert auf den Wechsel: Bei steigender Flanke (falsch → wahr) wird der konfigurierte Wert für steigende Flanken ausgegeben und der Trigger „Steigend" gesetzt, bei fallender Flanke (wahr → falsch) entsprechend der Wert für fallende Flanken und der Trigger „Fallend". Ohne Flanke wird nichts auf „Aus" gesendet, ein nachgelagertes Objekt schreiben schreibt also nicht bei jedem Lauf. Jede Flankenrichtung wird für sich eingestellt — Wert senden, nur den Trigger auslösen oder ganz stumm bleiben — und „Zurücksetzen" verwirft den gemerkten Vorzustand, sodass der nächste Wert wieder flankenlos startet. |
| **Hysterese** | Wert | Aus | Schaltet ein wenn der Wert über „Schwelle EIN" steigt, und erst wieder aus wenn er unter „Schwelle AUS" fällt. Verhindert schnelles Hin- und Herschalten. |
| **Klemme** | IN 1, IN 2, … (2-30) | Aus | Bündelt mehrere unabhängige Wertquellen auf einen gemeinsamen Ausgang: wer zuletzt einen neuen Wert liefert, wird durchgereicht (Edomi-Klemme). Ersetzt das Verdrahten mehrerer Quellen auf denselben Eingang eines anderen Blocks — das wird nicht unterstützt und beim Verbinden/Speichern blockiert. |
| **Entscheidung** | Wert | 2-n boolesche Ausgänge | Prüft mehrere unabhängige Bedingungen gegen einen Eingang. Jeder Ausgang hat eigenen Namen und eigene Bedingung; mehrere Ausgänge können gleichzeitig wahr sein. |
| **Zuordnung** | Wert | Ergebnis | Prüft geordnete Regeln und gibt das Ergebnis der ersten passenden Regel aus. Ausgangstyp wählbar als Bool, Int, Float oder String; optionaler Sonst-Wert für nicht passende Eingänge. |

Entscheidung und Zuordnung teilen dieselben Bedingungsoperatoren: gleich, ungleich, größer/kleiner als, größer/kleiner oder gleich, Wertebereich, Textvergleich, enthält, beginnt mit, endet mit und regulärer Ausdruck.

#### Datenpunkt

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **DP Lesen** | — | Wert, Geändert | Liest einen Datenpunkt. Löst den Graphen bei Wertänderung automatisch aus. Optionale Filter (Mindestabstand, Mindeständerung) und Wert-Transformation. |
| **DP Schreiben** | Wert, Trigger | — | Schreibt einen Wert in einen Datenpunkt. Optionaler Trigger-Eingang: nur schreiben wenn Trigger wahr. Optionale Filter und Wert-Transformation. |

#### Mathematik

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **Formel** | a, b | Ergebnis | Berechnet einen Ausdruck aus den Eingängen `a` und `b`. Optional: eine zweite Formel zur Transformation des Ergebnisses (Variable `x`). |
| **Rechenregeln** | in1–inN (2–20) | Ergebnis | Berechnet aus bis zu 20 Eingängen in einer oder mehreren sortierbaren Rechenregeln ein Ergebnis. Ab Regel 2 ist `x` das Ergebnis der vorherigen Regel. Fehlt ein verwendeter Wert oder schlägt eine Regel fehl, wird nichts ausgegeben (ein weiterer Baustein dahinter kann dann mit 0 oder falsch weiterrechnen). |
| **Skalieren** | Wert | Ergebnis | Rechnet einen Wert von einem Bereich in einen anderen um, z. B. 0–255 → 0–100 %. |
| **Begrenzer** | Wert | Ergebnis | Begrenzt den Wert auf einen Bereich [Min, Max]. Werte darunter oder darüber werden auf den Grenzwert gesetzt. |
| **Statistik** | Wert, Zurücksetzen | Min, Max, Mittelwert, Anzahl | Führt eine laufende Statistik über alle empfangenen Werte. Reset setzt alles zurück. Ergebnisse werden gespeichert und überleben einen Neustart. |
| **Min/Max-Tracker** | Wert | Min tägl., Max tägl., Min wöch., Max wöch., Min monatl., Max monatl., Min jährl., Max jährl., Min abs., Max abs. | Verfolgt Minimal- und Maximalwerte über verschiedene Zeiträume (täglich, wöchentlich, monatlich, jährlich, absolut). Setzt sich automatisch bei Periodengrenze zurück. |
| **Verbrauchszähler** | Wert (Zählerstand) | Täglich, Wöchentlich, Monatlich, Jährlich, Vorheriger Tag, Vorherige Woche, Vorheriger Monat, Vorheriges Jahr | Berechnet Verbrauch aus einem kumulierten Zählerstand. Speichert Vorperiodenwerte für Vergleiche. |
| **Sommer/Winter (DIN)** | Wert (Aussentemperatur) | Heizungsmodus, Tagesdurchschnitt, Monatsdurchschnitt | Steuert die Heizungsumschaltung nach DIN-Norm anhand von drei Tageswerten (T1 ≈ 07:00, T2 ≈ 14:00, T3 ≈ 22:00). Tagesdurchschnitt = (T1 + T2 + 2×T3) / 4. |

#### Text

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **Text verbinden** | 2–20 Eingänge (konfigurierbar) | Ergebnis | Verbindet mehrere Texte zu einem. Optionales Trennzeichen (z. B. `,` oder ` `). |
| **Suchen/Ersetzen** | Text | Ergebnis | Ersetzt Treffer in einem Text anhand einer geordneten Regelliste — Regeln lassen sich im Block hinzufügen, verschieben und löschen. Je Regel wird nach einem Suchtext (Plain) oder einem regulären Ausdruck (RegEx, Gruppenverweise wie `\1` im Ersetzen-Feld) gesucht, wahlweise ohne Beachtung der Gross-/Kleinschreibung und wahlweise nur für das erste Vorkommen. Die Regeln werden von oben nach unten nacheinander angewendet, jede auf dem Ergebnis der vorherigen. |

#### Timer

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **Verzögerung** | Trigger | Trigger | Verzögert einen Trigger um N Sekunden: Ist die Zeit abgelaufen, läuft das Logikblatt erneut und der Ausgang löst einmal aus. Der Ausgang ist ein Impuls, ein angeschlossenes **Objekt schreiben** schreibt also nur dann. Startet bei einer steigenden Flanke, bei jedem einzelnen Impuls (z. B. vom Änderungsfilter oder vom Block Trigger) und bei jedem wiederholten Wahr-Telegramm eines direkt angeschlossenen **Objekt lesen**; ein neuer Trigger während der Wartezeit startet sie neu. Die Zeit zählt ab dem Lauf, der den Trigger gesehen hat, ein langsamer Block an anderer Stelle des Logikblatts (z. B. API Client) verlängert sie also nicht. Eine laufende Verzögerung übersteht Speichern und Neustart (und löst sofort aus, wenn ihre Zeit schon vorbei ist); Deaktivieren oder Löschen des Logikblatts verwirft sie. Der Ausgang darf ohne Speicher auf den eigenen Eingang zurückführen; ab einer Sekunde beginnt beim Auslösen eine neue Logik-Kaskade, ein Blinker oder Keep-alive über Datenpunkte läuft also weiter. |
| **Impuls** | Trigger | Aus | Gibt für N Sekunden „Wahr" aus, dann „Falsch"; das Logikblatt läuft bei beiden Wechseln erneut. Den Ausgang direkt auf den Wert eines **Objekt schreiben** legen. Auslösung wie bei der Verzögerung; ein neuer Trigger während des Impulses verlängert ihn (nachtriggerbar, z. B. Treppenhauslicht). Die Dauer zählt ab dem Lauf, der den Beginn des Impulses schreibt: Dieser Lauf veröffentlicht ihn zusammen mit seinen übrigen Schreibvorgängen, also nach einem langsamen Block darin (z. B. API Client), und der Datenpunkt bleibt trotzdem die volle Dauer wahr. Ein laufender Impuls übersteht Speichern und Neustart; Löschen des Logikblatts oder des Blocks beendet ihn. |
| **Countdown** | Start, Stunden, Minuten, Sekunden, Stopp, Pause, Ruhetext | Stunden, Minuten, Sekunden, Text, Restzeit (s), Fortschritt (%), Läuft, Abgelaufen, Abgebrochen | Zählt eine Restzeit herunter und gibt sie im einstellbaren Ausgabetakt als Zahlen, als formatierten Text (`hh:mm:ss`, `mm:ss` oder automatisch) und als Fortschritt aus. Ein erneuter Start während der Laufzeit startet neu, wird ignoriert, addiert die Zeit oder startet nur neu, wenn die neue Zeit länger ist. Pause hält die Restzeit an. Abgelaufen löst bei 0 einmal aus, Abgebrochen bei einem Stopp davor; beide sind Impulse, ein angeschlossenes **Objekt schreiben** schreibt also nur dann. Ein laufender Countdown übersteht Speichern und standardmässig auch einen Neustart (ist er inzwischen abgelaufen, löst Abgelaufen einmal nach); Deaktivieren oder Löschen des Logikblatts verwirft ihn. |
| **Trigger** | — | Trigger | Löst den Graphen nach einem Zeitplan aus (Cron-Format). Konfigurierbar über Vorlagen, einen visuellen Editor (Min/Std/Tag/Mon/Wochentag) oder direkte Eingabe des Ausdrucks. |
| **Betriebsstunden** | Aktiv, Zurücksetzen | Stunden | Zählt Betriebsstunden solange „Aktiv" wahr ist. Gespeicherter Zählerstand überlebt Neustarts. |
| **Sensor Watchdog** | IN 1…N (1–10, konfigurierbar) | OUT 1…N, Fehlertext, Fehler-Trigger | Überwacht bis zu 10 Eingänge auf das Ausbleiben neuer Werte. Jeder Eingang hat einen eigenen Timeout und Fault-Value; bleibt ein neuer Wert länger als der Timeout aus, wechselt der Ausgang auf den Fault-Value und ein einmaliger Fehlertext/Fehler-Trigger wird ausgelöst. Arbeitet über einen eigenen internen Scheduler und erkennt den Timeout autonom, auch wenn sonst nichts im Graphen passiert. |

Verzögerung und Impuls merken sich den Pegel ihres Triggers, auch über Speichern und Neustart hinweg: Ein Trigger, der noch wahr ist, ist keine neue steigende Flanke. Ändert ein Speichern, was den Trigger speist, wird sein Pegel neu ausgewertet: Ist er jetzt falsch, zählt der nächste Anstieg; ist er weiterhin wahr, löst der Block nicht erneut aus (ein geänderter Schwellwert bei weiterhin erfülltem Vergleich startet nichts neu), und ein neu verbundener Eingang ohne Wert beginnt wie neu. Das Umbenennen eines Blocks ändert nichts. Nach einem Neustart wird ein Pegel zurückgenommen, dessen Eingang inzwischen gefallen ist, damit der nächste Anstieg zählt. Überlappende Läufe eines Logikblatts überschreiben nie den Pegel, den ein neuerer Lauf schon gesehen hat.

#### Skript

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **Python-Skript** | a, b, c | Ergebnis | Führt Python-Code aus. Eingangswerte sind über `inputs['a']`, `inputs['b']`, `inputs['c']` verfügbar. Das Ergebnis wird mit `result = …` gesetzt. Nur mathematische Funktionen erlaubt — kein Dateizugriff, kein Netzwerk. |

#### KI

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **KI-Logik** | Trigger | Ergebnis | Platzhalter für zukünftige KI-Integration. |

#### MCP

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **MCP-Werkzeug** | Trigger, Eingabe | Ergebnis, Fertig | Ruft ein Werkzeug auf einem externen MCP-Server auf. |

#### Astro

| Block | Ausgänge | Beschreibung |
|---|---|---|
| **Astro Sonne** | Sonnenaufgang, Sonnenuntergang, Tagsüber | Berechnet Sonnenauf- und -untergang für den konfigurierten Standort. Gibt auch aus, ob es gerade hell ist. Konfiguration: Breitengrad, Längengrad. Berücksichtigt die eingestellte Zeitzone. |

#### Benachrichtigung

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **Alarm mit Quittierung** | Alarm, Quittierung, Nachricht, Intervall (min) | Melden, Text, Aktiv, Unquittiert, Anzahl, Quittiert | Meldet einen Alarm im eingestellten Intervall wiederholt, bis er quittiert ist; den Ausgang Melden/Text mit einer Benachrichtigung verbinden. Konfiguration: Meldungstext, Wiederholintervall, maximale Wiederholungen, Verhalten bei Alarmende vor der Quittierung, Meldungen bei Quittierung und Alarmende. Ein offener Alarm übersteht Neustart und Speichern. Quittiert wird beim Wechsel des Quittier-Objekts von falsch auf wahr, in der Visu z. B. mit einem Taster mit Rückfall auf `false`; Beispiel mit Verdrahtung in der integrierten Hilfe. |
| **Pushover** | Trigger, Nachricht | Gesendet | Sendet eine Push-Benachrichtigung auf das Handy via [Pushover](https://pushover.net). Konfiguration: App-Token, User-Key, Titel, Priorität. |
| **SMS (seven.io)** | Trigger, Nachricht | Gesendet | Sendet eine SMS via [seven.io](https://seven.io). Konfiguration: API-Schlüssel, Empfänger, Absender. |

#### Integration

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **API-Abfrage** | Trigger, Inhalt | Antwort, Statuscode, Erfolg | Sendet eine HTTP-Anfrage an eine externe Adresse. Methode wählbar (GET/POST/PUT/PATCH/DELETE). Antwortformat: JSON oder Text. SSL-Prüfung konfigurierbar. |
| **JSON-Extraktor** | Daten (JSON-Text) | Wert | Parst einen JSON-String und extrahiert einen Wert anhand eines Pfads mit Punktnotation, z. B. `sensors.temperature`. |
| **XML-Extraktor** | Daten (XML-Text) | Wert | Parst einen XML-String und extrahiert einen Wert per XPath-Ausdruck, z. B. `./sensor/temperature`. |

#### Energiemanagement

| Block | Eingänge | Ausgänge | Beschreibung |
|---|---|---|---|
| **Überschussregelung** | Netzleistung (oder Bezug/Einspeisung bzw. nur Einspeisung), Freigabe, Einspeisereserve, Anlage OK, je Verbraucher: Gemessene Leistung / Maximalleistung / Reset | Je Verbraucher: Sollwert (0–100 %), Ein/Aus oder Triggerimpuls plus Status; Diagnose: Netzleistung, Überschuss, Budget, Verteilt, Verbleibend, Status, Warnung | HEMS Lite: verteilt den am Netzanschlusspunkt gemessenen Überschuss nach Priorität (Listenreihenfolge, Drag-and-drop) auf beliebig viele Verbraucher. Verbraucher sind stufenlos (0–100 %), Ein/Aus mit Hysterese oder einmalige Trigger, mit Mindestlauf-/Auszeiten und Ein-/Ausschaltverzögerung. Ein ungültiger oder veralteter Zählerwert setzt alle Ausgänge in den sicheren Zustand (0 %, aus, kein Trigger). Eigenes Regelintervall (Standard 30 s). |

---

### Filter und Transformation bei DP-Blöcken

Beide DataPoint-Blöcke haben drei Tabs: **Verbindung**, **Transformation** und **Filter**. Ein Punkt (•) erscheint im Tab wenn etwas aktiv ist.

#### Transformation

Optionale Formel die auf den Wert angewendet wird. Variable: `x`

Vordefinierte Vorlagen (Beispiele):

| Vorlage | Formel |
|---|---|
| × 1.000 | `x * 1000` |
| × 100 | `x * 100` |
| ÷ 10 | `round(x / 10, 1)` |
| ÷ 100 | `round(x / 100, 2)` |
| Sekunden → Stunden | `x / 3600` |
| Stunden → Sekunden | `x * 3600` |

#### Filter bei DP Lesen

| Filter | Beschreibung |
|---|---|
| Mindestabstand | Wie oft der Graph höchstens ausgelöst wird (z. B. maximal alle 10 Sekunden) |
| Nur bei Änderung | Graph nur auslösen wenn der Wert sich wirklich geändert hat |
| Mindeständerung (absolut) | Nur auslösen wenn der Wert sich um mindestens N geändert hat |
| Mindeständerung (%) | Nur auslösen wenn die Änderung mindestens N Prozent beträgt |

#### Filter bei DP Schreiben

| Filter | Beschreibung |
|---|---|
| Mindestabstand | Wie oft höchstens geschrieben wird |
| Nur bei Änderung | Nicht schreiben wenn der Wert gleich dem zuletzt geschriebenen ist |
| Mindeständerung (absolut) | Nur schreiben wenn der Wert sich um mindestens N geändert hat |

---

### Zeitplan-Konfiguration (Trigger-Block)

Der **Trigger**-Block löst Graphen nach einem Zeitplan aus. Drei Eingabewege, die sich gegenseitig synchronisieren:

**1. Vorlagen** — über 30 vordefinierte Zeitpläne in 4 Gruppen (Minuten-Intervalle, Stunden-Intervalle, Täglich, Wöchentlich/Monatlich)

**2. Visueller Editor** — fünf Felder: Minute / Stunde / Tag / Monat / Wochentag

**3. Direkteingabe** — Standard Cron-Ausdruck

```
0 7 * * *         → täglich um 07:00
*/15 * * * *      → alle 15 Minuten
0 8 * * 1-5       → werktags um 08:00
0 6,18 * * *      → täglich um 06:00 und 18:00
```

Zur Überprüfung: [crontab.guru](https://crontab.guru) (Link direkt im Konfigurations-Panel)

---

### Formel-Referenz

In **allen** Formelfeldern (DP Lesen, DP Schreiben, Formel-Block, Verknüpfungs-Transformation) gilt:

- Variable `x` = der eingehende Wert (immer als Zahl übergeben)
- Kein Import nötig — alle Funktionen direkt verfügbar
- `round()` verwendet mathematisches Runden (0.5 → aufrunden)

| Funktion | Beispiel | Beschreibung |
|---|---|---|
| `abs(x)` | `abs(x - 50)` | Absolutbetrag (immer positiv) |
| `round(x, n)` | `round(x, 2)` | Runden auf n Nachkommastellen |
| `min(a, b)` | `min(x, 100)` | Kleinerer der beiden Werte |
| `max(a, b)` | `max(x, 0)` | Grösserer der beiden Werte |
| `sqrt(x)` | `sqrt(x)` | Quadratwurzel |
| `floor(x)` | `floor(x)` | Abrunden auf ganze Zahl |
| `ceil(x)` | `ceil(x)` | Aufrunden auf ganze Zahl |
| `math.log(x)` | `math.log(x)` | Natürlicher Logarithmus |
| `math.sin(x)` | `math.sin(x)` | Sinus |
| `math.pi` | `x * math.pi / 180` | Kreiszahl π |

**Praktische Beispiele:**

| Ziel | Formel |
|---|---|
| Auf 0–100 begrenzen | `max(0, min(100, x))` |
| Fahrenheit → Celsius | `(x - 32) * 5 / 9` |
| Wh → kWh | `x / 1000` |
| Auf halbe Stufen runden | `round(x * 2) / 2` |
| Negativen Wert abschneiden | `max(0, x)` |

**Formel-Block** (Eingänge `a` und `b`):

```
a * 2 + b              # Eingang a verdoppeln, b addieren
max(a, b)              # Grösseren der beiden Werte nehmen
round((a + b) / 2, 1)  # Mittelwert, 1 Nachkommastelle
abs(a - b)             # Absolute Differenz
```

Zusätzlich kann eine **Ausgangs-Transformation** konfiguriert werden — eine zweite Formel (Variable `x`) die auf das berechnete Ergebnis angewendet wird.

---

### Automatische Typumwandlung

Die Logik-Engine wandelt Werte automatisch um:

| Von | Nach | Regel |
|---|---|---|
| `true`/`false` | Zahl | Wahr → 1.0, Falsch → 0.0 |
| Zahl | Ein/Aus | 0 → Falsch, alles andere → Wahr |
| Text `"123"` | Zahl | 123.0 |
| Text `"true"`, `"on"`, `"1"` | Ein/Aus | Wahr |
| Text `"false"`, `"off"`, `"0"` | Ein/Aus | Falsch |
| Kein Wert | Zahl | 0.0 |

Verbindungen zwischen unterschiedlichen Blocktypen funktionieren damit immer.

---

### Debug-Modus

Zeigt berechnete Zwischenwerte direkt auf den Blöcken an — live und automatisch.

1. Graph öffnen
2. **🔍 Debug**-Button in der Werkzeugleiste klicken
3. Jeder Block zeigt ein gelbes Band mit seinen aktuellen Ausgangswerten
4. Die Anzeige aktualisiert sich automatisch nach jeder Ausführung (Wertänderung, Zeitplan, manueller Start)
5. Ein Klick auf einen Block öffnet dessen Konfigurationspanel — im Debug-Modus mit einem Tab
   **Debug-Werte** (bei Objekt-Lesen/-Schreiben an die vorhandene Tab-Leiste angehängt, bei allen
   anderen Blöcken neben einem Tab **Einstellungen**), der Block bleibt also während einer
   Debug-Sitzung konfigurierbar. Der Tab **Debug-Werte** zeigt die vollständigen Ein- und Ausgänge
   sowie Ausführungs-Metadaten und erlaubt temporäre Eingangs-Überschreibungen für einen Testlauf

| Typ | Darstellung |
|---|---|
| Wahr | `out=✓` |
| Falsch | `out=✗` |
| Zahl | `value=230.45` |
| DP Schreiben | `→ 21.5` |
| Kein Wert | `value=—` |

---

## Adapter-Konfiguration

### KNX-Adapter

**Instanz-Konfiguration — Grundparameter:**

| Feld | Werte | Beschreibung |
|---|---|---|
| `connection_type` | `tunneling` / `tunneling_secure` / `routing` / `routing_secure` | Verbindungstyp (siehe unten) |
| `host` | IP-Adresse | IP der KNX/IP-Zentrale (Tunneling) oder Multicast-Adresse (Routing) |
| `port` | Standard `3671` | Port der KNX/IP-Zentrale |
| `individual_address` | z. B. `1.1.210` | Eigene KNX-Adresse des open bridge Servers |
| `local_ip` | IP-Adresse | Lokale Netzwerkschnittstelle (optional). Bei Routing/Routing Secure: wählt die Netzwerkkarte für Multicast — bei mehreren Netzwerkkarten **empfohlen**. Bei Tunneling/Tunneling Secure: bindet den Socket an eine bestimmte Schnittstelle — meist nur bei Mehrfach-Netzwerkkarten nötig. Leer lassen = automatische Auswahl. |

**Verbindungstypen:**

| `connection_type` | Beschreibung |
|---|---|
| `tunneling` | UDP-Tunneling zur KNX/IP-Zentrale (Standard) |
| `tunneling_secure` | KNX IP Secure Tunneling (verschlüsselt, TCP) |
| `routing` | IP-Multicast-Routing |
| `routing_secure` | KNX IP Secure Routing (verschlüsselt, Multicast) |

**KNX IP Secure — Keyfile-Modus (empfohlen)**

Der einfachste Weg für KNX IP Secure ist der Import der `.knxkeys`-Datei aus ETS:

1. In ETS: **Sicherheit → Schlüsselsicherung exportieren** → `.knxkeys`-Datei speichern
2. In open bridge server: **Einstellungen → Adapter → KNX-Instanz bearbeiten → Keyfile hochladen**
3. Keyfile-Passwort eingeben — open bridge server zeigt alle verfügbaren Tunnel mit PA, User-ID und Anzahl gesicherter Gruppenadressen
4. Gewünschten Tunnel wählen → `individual_address` wird automatisch gesetzt
5. `connection_type` auf `tunneling_secure` (oder `routing_secure`) setzen

| Feld | Beschreibung |
|---|---|
| `knxkeys_file_path` | Wird automatisch gesetzt nach dem Hochladen der Keyfile |
| `knxkeys_password` | Passwort-Feld — Passwort zur `.knxkeys`-Datei |
| `individual_address` | PA des gewählten Tunnels (aus der Tunnel-Liste) |

**KNX IP Secure — Manueller Modus** (nur wenn kein Keyfile vorhanden):

Für `tunneling_secure`:

| Feld | Werte | Beschreibung |
|---|---|---|
| `user_id` | `1`–`127`, Standard `2` | Benutzer-ID am KNX/IP-Gateway |
| `user_password` | Passwort-Feld | Benutzerpasswort |
| `device_authentication_password` | Passwort-Feld | Geräte-Authentifizierungspasswort |

Für `routing_secure`:

| Feld | Werte | Beschreibung |
|---|---|---|
| `backbone_key` | Passwort-Feld | 128-Bit Backbone-Schlüssel als Hex-String (32 Zeichen, z. B. `0102030405060708090a0b0c0d0e0f10`; Trennzeichen `:` und Leerzeichen werden ignoriert) |

> **Hinweis:** Sind `knxkeys_file_path` und `knxkeys_password` gesetzt, haben sie Vorrang vor den manuellen Feldern. Alle Passwort-Felder werden in der Weboberfläche maskiert dargestellt.

**Keyfile API** (für eigene Integrationen):

```
POST /api/v1/knx/keyfile   # .knxkeys hochladen, Tunnel-Liste zurückgeben
DELETE /api/v1/knx/keyfile/{file_id}  # Keyfile löschen
```

Antwort des Upload-Endpunkts:
```json
{
  "file_id": "uuid",
  "file_path": "/data/knxkeys/uuid.knxkeys",
  "project_name": "Mein KNX-Projekt",
  "tunnels": [
    { "individual_address": "1.1.100", "host": "1.1.50", "user_id": 2, "secure_ga_count": 15 },
    { "individual_address": "1.1.101", "host": "1.1.50", "user_id": 3, "secure_ga_count": 15 }
  ],
  "backbone": null
}
```

**Verknüpfungs-Konfiguration:**

| Feld | Beschreibung |
|---|---|
| `group_address` | KNX-Gruppenadresse (dreiteilig, z. B. `27/6/6`) |
| `dpt_id` | DPT-Kennung — Tabelle unten |
| `state_group_address` | Optionale Rückmelde-Adresse für DEST-Verknüpfungen |
| `respond_to_read` | `true`: **open bridge server** beantwortet KNX-Leseanfragen (GroupValueRead) mit dem aktuellen Wert. Standard: `false` |
| `read_interval_s` | Nur SOURCE/BOTH: sendet alle *n* Sekunden einen `GroupValueRead` an `state_group_address` (sonst `group_address`), damit Geräte, die ihren Zustand nicht selbst senden, aktuell bleiben. Leer oder `0` = aus (Standard), sonst `10` bis `86400` (ein Tag). Erzeugt zusätzliche KNX-Buslast |

**Unterstützte DPTs:**

**open bridge server** unterstützt über 85 KNX-Datentypen. Die vollständige Liste ist über `GET /api/v1/adapters/knx/dpts` abrufbar.

**DPT 1 — 1-Bit Boolean**

| DPT | Typische Verwendung |
|---|---|
| `DPT1.001` | Schalten (Ein/Aus) |
| `DPT1.002` | Boolean |
| `DPT1.003` | Freigabe (Enable) |
| `DPT1.007` | Schritt/Richtung |
| `DPT1.008` | Auf/Ab |
| `DPT1.009` | Öffnen/Schliessen |
| `DPT1.010` | Start/Stopp |
| `DPT1.011` | Zustandsanzeige |
| `DPT1.017` | Auslöser (Trigger) |
| `DPT1.018` | Anwesenheit |
| `DPT1.019` | Fenster/Tür |
| `DPT1.021` | Szene A/B |
| `DPT1.022` | Jalousie-Modus |
| `DPT1.023` | Tag/Nacht |
| *(weitere DPT1.x)* | *1-Bit Steuerungen* |

**DPT 2 — 2-Bit Gesteuerter Wert**

| DPT | Typische Verwendung |
|---|---|
| `DPT2.001` | Schaltsteuerung (Priorität + Wert) |
| `DPT2.002` | Boolsche Steuerung |

**DPT 3 — 4-Bit Relativer Steuerwert**

| DPT | Typische Verwendung |
|---|---|
| `DPT3.007` | Dimmen (Richtung + Geschwindigkeit) |
| `DPT3.008` | Jalousie (Richtung + Geschwindigkeit) |

**DPT 4 — 1-Byte Zeichen**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT4.001` | 1 Byte | Text | ASCII-Zeichen |
| `DPT4.002` | 1 Byte | Text | ISO-8859-1-Zeichen |

**DPT 5 — 8-Bit Vorzeichenlos**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT5.001` | 1 Byte | Zahl (0–100 %) | Dimmen / Jalousie-Position |
| `DPT5.003` | 1 Byte | Zahl (0–360°) | Winkel |
| `DPT5.004` | 1 Byte | Ganzzahl (0–255) | Prozent (unsigned) |
| `DPT5.010` | 1 Byte | Ganzzahl | Zählerwert |

**DPT 6 — 8-Bit Vorzeichenbehaftet**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT6.001` | 1 Byte | Ganzzahl (−128…127) | Relativer Wert (%) |
| `DPT6.010` | 1 Byte | Ganzzahl | Impulszähler (vorzeichenbehaftet) |

**DPT 7 — 16-Bit Vorzeichenlos**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT7.001` | 2 Byte | Ganzzahl (0–65535) | Impulszähler |
| `DPT7.002` | 2 Byte | Ganzzahl | Zeitraum (ms) |
| `DPT7.003` | 2 Byte | Ganzzahl | Zeitraum (10 ms) |
| `DPT7.004` | 2 Byte | Ganzzahl | Zeitraum (100 ms) |
| `DPT7.005` | 2 Byte | Ganzzahl | Zeitraum (s) |
| `DPT7.006` | 2 Byte | Ganzzahl | Zeitraum (min) |
| `DPT7.007` | 2 Byte | Ganzzahl | Zeitraum (h) |
| `DPT7.011` | 2 Byte | Ganzzahl | Länge (mm) |
| `DPT7.012` | 2 Byte | Ganzzahl | Stromstärke (mA) |
| `DPT7.013` | 2 Byte | Ganzzahl | Helligkeit (lx) |
| `DPT7.600` | 2 Byte | Ganzzahl | Farbtemperatur (K) |

**DPT 8 — 16-Bit Vorzeichenbehaftet**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT8.001` | 2 Byte | Ganzzahl | Impulszähler (vorzeichenbehaftet) |
| `DPT8.002` | 2 Byte | Ganzzahl | Zeitraum (ms) |
| `DPT8.005` | 2 Byte | Ganzzahl | Zeitraum (s) |
| `DPT8.010` | 2 Byte | Ganzzahl | Drehzahl-Differenz (1/min) |
| `DPT8.011` | 2 Byte | Ganzzahl | Prozent-Differenz |
| `DPT8.012` | 2 Byte | Ganzzahl | Rotationswinkel (°) |

**DPT 9 — 2-Byte KNX-Gleitkomma (EIS5)**

| DPT | Typische Verwendung |
|---|---|
| `DPT9.001` | Temperatur (°C) |
| `DPT9.002` | Temperaturdifferenz (K) |
| `DPT9.003` | Kelvin/Stunde (K/h) |
| `DPT9.004` | Windgeschwindigkeit (m/s) |
| `DPT9.005` | Luftdruck (Pa) |
| `DPT9.006` | Luftfeuchtigkeit (%) |
| `DPT9.007` | Luftfeuchtigkeit (% rH) |
| `DPT9.008` | CO₂-Konzentration (ppm) |
| `DPT9.009` | Spannung (mV) |
| `DPT9.010` | Leistung (W) |
| `DPT9.011` | Zeit (s) |
| `DPT9.020` | Spannung (mV) |
| `DPT9.021` | Strom (mA) |
| `DPT9.024` | Leistung (kW) |
| `DPT9.025` | Volumenfluss (l/h) |
| `DPT9.026` | Niederschlag (l/m²) |
| `DPT9.027` | Luftdruck (Pa) |
| `DPT9.028` | Windgeschwindigkeit (km/h) |
| `DPT9.029` | Absolute Luftfeuchtigkeit (g/m³) |
| `DPT9.030` | Einstrahlungsdichte (W/m²) |

**DPT 10, 11 — Uhrzeit und Datum**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT10.001` | 3 Byte | Text `HH:MM:SS` | Uhrzeit (inkl. Wochentag) |
| `DPT11.001` | 3 Byte | Text `JJJJ-MM-TT` | Datum |

**DPT 12, 13 — 32-Bit Integer**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT12.001` | 4 Byte | Ganzzahl (0–4 Mrd.) | Energiezähler (vorzeichenlos) |
| `DPT13.001` | 4 Byte | Ganzzahl (±2 Mrd.) | Impulszähler (vorzeichenbehaftet) |
| `DPT13.010` | 4 Byte | Ganzzahl | Wirkenergie (Wh) |
| `DPT13.013` | 4 Byte | Ganzzahl | Wirkenergie (kWh) |

**DPT 14 — 32-Bit IEEE-754-Gleitkomma (physikalische Grössen)**

| DPT | Typische Verwendung |
|---|---|
| `DPT14.000` | Beschleunigung (m/s²) |
| `DPT14.005` | Winkelgeschwindigkeit (rad/s) |
| `DPT14.007` | Fläche (m²) |
| `DPT14.012` | Kapazität (F) |
| `DPT14.017` | Dichte (kg/m³) |
| `DPT14.019` | Elektrischer Strom (A) |
| `DPT14.020` | Elektrische Feldstärke (V/m) |
| `DPT14.023` | Elektrisches Potential (V) |
| `DPT14.024` | Elektrische Spannung (V) |
| `DPT14.027` | Energie (J) |
| `DPT14.028` | Kraft (N) |
| `DPT14.029` | Frequenz (Hz) |
| `DPT14.033` | Wärmestrom (W) |
| `DPT14.039` | Länge (m) |
| `DPT14.046` | Lichtstrom (lm) |
| `DPT14.050` | Masse (kg) |
| `DPT14.055` | Leistung (W) |
| `DPT14.056` | Leistungsfaktor |
| `DPT14.058` | Druck (Pa) |
| `DPT14.065` | Widerstand (Ω) |
| `DPT14.066` | Winkelauflösung (°) |
| `DPT14.067` | Drehzahl (1/min) |
| `DPT14.068` | Geschwindigkeit (m/s) |
| `DPT14.069` | Drehmoment (Nm) |
| `DPT14.070` | Volumen (m³) |
| `DPT14.071` | Volumenfluss (m³/s) |
| `DPT14.075` | Scheinleistung (VA) |
| *(weitere DPT14.x)* | *Physikalische Mess­grössen* |

**DPT 16, 17, 18, 19 — Text, Szenen, Datum/Zeit**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT16.000` | 14 Byte | Text | ASCII-Text (14 Zeichen) |
| `DPT16.001` | 14 Byte | Text | ISO-8859-1-Text (14 Zeichen) |
| `DPT17.001` | 1 Byte | Ganzzahl | Szenennummer (0–63) |
| `DPT18.001` | 1 Byte | Ganzzahl | Szenen-Steuerung (inkl. Lernmodus) |
| `DPT19.001` | 8 Byte | ISO-8601-Text | Datum und Uhrzeit |

**DPT 20 — 1-Byte Enum/Modus**

| DPT | Typische Verwendung |
|---|---|
| `DPT20.001` | HVAC-Modus (Auto/Komfort/Standby/Nacht/Schutz) |
| `DPT20.002` | HVAC-Brennermodus |
| `DPT20.003` | HVAC-Gebläsemodus |
| `DPT20.004` | HVAC-Mastermodus |
| `DPT20.005` | HVAC-Statusmeldung |
| `DPT20.006` | HVAC-Positionswert |
| `DPT20.007` | DALI-Verblend-Modus |
| `DPT20.008` | Steuerungsverhalten |
| `DPT20.011` | Priorität |
| `DPT20.012` | Lichtsteuermodus |
| `DPT20.013` | Heizungsregelungsmodus |
| `DPT20.017` | Belüftungsmodus |
| `DPT20.020` | Alarmschwere |
| `DPT20.021` | Testmodus |
| `DPT20.100` | Gebäude-Betriebsmodus |
| `DPT20.102` | Aktiver Grundmodus |
| `DPT20.105` | Warmwasser-Modus (DHW) |
| `DPT20.111` | Heizklima-Modus |
| `DPT20.113` | Zeitprogramm |
| `DPT20.600` | Ventilator-Modus |
| `DPT20.601` | Heizungstyp |
| `DPT20.602` | Klappenventil-Modus |
| `DPT20.603` | Heizkreis-Modus |
| `DPT20.604` | Heizkörpermodus |
| *(weitere DPT20.x)* | *1-Byte Enums/Modi* |

**DPT 29 — 64-Bit Integer (Smart Metering)**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT29.010` | 8 Byte | Ganzzahl | Wirkenergie (Wh), hochauflösend |
| `DPT29.011` | 8 Byte | Ganzzahl | Scheinenergie (VAh) |
| `DPT29.012` | 8 Byte | Ganzzahl | Blindenergie (VARh) |

**DPT 219, 240 — Spezielle Typen**

| DPT | Grösse | Typ | Typische Verwendung |
|---|---|---|---|
| `DPT219.001` | 2 Byte | Ganzzahl | AlarmInfo (Modus + Statusbits) |
| `DPT240.800` | 3 Byte | JSON-Text | Jalousie-Kombination (Höhe % + Lamellen %) |

> **Hinweis für KNX-Dimmer:** Zwei separate Verknüpfungen anlegen — eine DEST für die Schreib-Adresse, eine SOURCE für die Rückmelde-Adresse.

---

### Modbus-TCP-Adapter

**Instanz-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `host` | — | IP-Adresse der Modbus-Gegenstelle |
| `port` | `502` | TCP-Port |
| `timeout` | `3.0` | Verbindungs-Timeout in Sekunden |

**Verknüpfungs-Konfiguration:**

| Feld | Werte | Beschreibung |
|---|---|---|
| `unit_id` | `1` | Modbus-Slave-ID (Geräteadresse) |
| `register_type` | `holding`, `input`, `coil`, `discrete_input` | Registertyp |
| `address` | Ganzzahl | Registeradresse (0-basiert) |
| `count` | `1` | Anzahl zu lesender Register |
| `data_format` | `uint16`, `int16`, `uint32`, `int32`, `float32`, `uint64`, `int64` | Datenformat |
| `scale_factor` | `1.0` | Rohwert × Faktor = Messwert |
| `byte_order` | `big` / `little` | Byte-Reihenfolge im Register |
| `word_order` | `big` / `little` | Wort-Reihenfolge bei 32/64-Bit-Werten |
| `poll_interval` | `1.0` | Abfrageintervall in Sekunden (nur SOURCE/BOTH) |

> **Praxistipp:** Die meisten Steuerungen (Siemens, Beckhoff …) verwenden `big`/`big`. Bei offensichtlich falschem Wert zuerst `word_order` auf `little` wechseln.

---

### Modbus-RTU-Adapter

Gleiche Verknüpfungs-Konfiguration wie TCP. Zusätzliche Instanz-Felder: `port` (z. B. `/dev/ttyUSB0`), `baudrate`, `parity`, `stopbits`, `bytesize`, `timeout`.

---

### 1-Wire-Adapter

Verbindet sich mit einem **externen** `owserver`-Prozess (dem [OWFS](https://owfs.org)-1-Wire-Bus-Server) über das `pyownet`-TCP-Protokoll — dieselbe "OBS ist Client eines externen Diensts"-Beziehung, die der MQTT-Adapter zu Mosquitto hat. `owserver` abstrahiert USB-Busmaster (einfache USB-Sticks wie den DS9490, die mehrfachen Kanäle des ElabNET PBM) und den nativen Kernel-1-Wire-Bus hinter einem einheitlichen Gerätebaum — der Adapter selbst muss nie wissen, welche Hardware tatsächlich dahintersteckt.

`owserver` wird **nicht von OBS selbst gestartet** — es läuft als optionaler Docker-Compose-Sidecar oder, im Proxmox-LXC-Template, als systemd-Dienst. Die komplette Einrichtung besteht aus fünf Schritten — die ersten drei finden auf dem Proxmox-/Docker-**Host** statt, die letzten beiden sind OBS-seitige Konfiguration:

1. 1-Wire-Gerät(e) identifizieren — Busmaster und/oder PBM
2. udev-Regeln für stabile Gerätepfade anlegen
3. Gerät(e) an den Container durchreichen
4. `/etc/owfs.conf` konfigurieren
5. 1-Wire-Adapter in OBS konfigurieren

#### 1. Gerät(e) identifizieren

Zuerst mit `lsusb` prüfen, welche Hardware überhaupt angeschlossen ist — nicht jeder Host hat beide Typen gleichzeitig. Ein einfacher USB-Busmaster (DS9490R, DS1490F, …) meldet sich mit der festen VID:PID `04fa:2490`, das ElabNET PBM als FTDI-Chip mit Vendor `0403` (die genaue Produkt-ID hängt von der jeweiligen FTDI-Chip-Variante ab):

```bash
lsusb
```

Beispielhafte Ausgabe für einen Host mit beiden Gerätetypen:

```
$ lsusb
Bus 001 Device 004: ID 04fa:2490 Dallas Semiconductor DS1490F 2-in-1 Fob, 1-Wire adapter
Bus 002 Device 004: ID 0403:6015 Future Technology Devices International, Ltd Bridge(I2C/SPI/UART/FIFO)
```

Anschließend für das tatsächlich vorhandene Gerät Vendor-/Produkt-/Seriennummer auslesen — beim Busmaster über den `/dev/bus/usb/<bus>/<device>`-Pfad aus `lsusb` (hier `001`/`004`), beim PBM entweder direkt über den von udev bereits angelegten `/dev/serial/by-id/...`-Eintrag (`ls /dev/serial/by-id/`) oder über den zugewiesenen `/dev/ttyUSB*`:

```bash
# einfacher USB-Busmaster (nur falls oben mit 04fa:2490 in lsusb gelistet)
udevadm info -a -n /dev/bus/usb/001/004 | grep -E 'idVendor|idProduct|serial' | head -5

# PBM / Serial-Gerät (nur falls oben mit 0403:xxxx in lsusb gelistet)
udevadm info -a -n /dev/serial/by-id/usb-ElabNET_PBM01-USB_BM_00000401-if00-port0 | grep -E 'idVendor|idProduct|serial' | head -5
```

Beispielhafte Ausgabe für obige Geräte:

```
$ udevadm info -a -n /dev/bus/usb/001/004 | grep -E 'idVendor|idProduct|serial' | head -5
    ATTR{idProduct}=="2490"
    ATTR{idVendor}=="04fa"
    ATTRS{idProduct}=="0024"
    ATTRS{idVendor}=="8087"

$ ls /dev/serial/by-id/
usb-ElabNET_PBM01-USB_BM_00000401-if00-port0

$ udevadm info -a -n /dev/serial/by-id/usb-ElabNET_PBM01-USB_BM_00000401-if00-port0 | grep -E 'idVendor|idProduct|serial' | head -5
    SUBSYSTEMS=="usb-serial"
    ATTRS{idProduct}=="6015"
    ATTRS{idVendor}=="0403"
    ATTRS{serial}=="BM_00000401"
    ATTRS{idProduct}=="0024"
```

Zwei Dinge fallen dabei auf:

- Beim Busmaster taucht **kein** `serial`-Attribut auf — dieses Fob-Gerät meldet schlicht keine Seriennummer. Die Regel kann sich hier also nur auf `idVendor`/`idProduct` stützen; bei mehreren identischen Busmastern am selben Host reicht das allein nicht zur Unterscheidung (dann stattdessen z. B. über den festen `KERNELS`/Bus-Pfad matchen).
- Beim PBM zeigt `udevadm info -a` `ATTRS{...}` (Plural), nicht `ATTR{...}` — `idVendor`/`idProduct`/`serial` sitzen auf dem übergeordneten USB-Gerät in der sysfs-Kette, nicht auf dem `tty`-Gerät selbst. In der udev-Regel muss deshalb ebenfalls `ATTRS{}` (Attribut eines Parent-Geräts) statt `ATTR{}` (Attribut des Geräts selbst) verwendet werden — sonst matcht die Regel nie, weil das `tty`-Gerät diese Attribute gar nicht besitzt. Beim einfachen USB-Busmaster (`SUBSYSTEM=="usb"` matcht direkt das Busmaster-Gerät selbst) ist dagegen `ATTR{}` richtig.

`serial` bevorzugen, wenn das Gerät eine Seriennummer meldet — anders als `idVendor`/`idProduct` ist sie pro physischem Gerät eindeutig, sodass die Regel auch bei einem zweiten Gerät desselben Modells noch das richtige trifft.

#### 2. udev-Regeln für stabile Gerätepfade anlegen

Der Gerätepfad eines 1-Wire-Busmasters ist über Reboots hinweg oder beim Anschließen weiterer USB-/Serial-Geräte nicht garantiert stabil:

- Ein einfacher USB-Busmaster (z. B. DS9490) meldet sich als `/dev/bus/usb/<bus>/<device>` — Bus-/Device-Nummern können sich verschieben.
- Das ElabNET PBM meldet sich als FTDI-Serial-Gerät (`/dev/ttyUSB0`, `/dev/ttyUSB1`, …) — die laufende Nummer hängt von der Anschlussreihenfolge ab.

Für das PBM ist `/dev/serial/by-id/usb-FTDI_...` in der Regel bereits ein stabiler Pfad, den udev automatisch für jedes Serial-Gerät mit Seriennummer anlegt — ohne eigene Regel (siehe die `ls /dev/serial/by-id/`-Ausgabe in Schritt 1) — `OBS_ONEWIRE__PBM_DEVICES` direkt auf diesen Pfad zu setzen reicht aus, dann kann direkt zu Schritt 3 übergegangen werden. Ein einfacher USB-Busmaster braucht dagegen **gar keinen** stabilen Pfad: `owserver` (`server: usb = all`) bekommt keinen Gerätepfad, sondern durchsucht `/dev/bus/usb` selbst per libusb und findet jeden Busmaster, egal unter welcher Nummer er sich meldet. Seine udev-Regel legt deshalb keinen Symlink an, sondern erlaubt nur root im unprivilegierten LXC, das Gerät zu öffnen (warum der Symlink für den Busmaster nicht taugt, steht in Schritt 3). Eine eigene Regel für das PBM lohnt sich nur, wenn ein kurzer, selbst gewählter Name statt des langen `by-id`-Pfads gewünscht ist.

Die Regel auf dem **Proxmox-Host** anlegen (nicht im Container — Geräteknoten und ihre Rechte kommen aus dem Gerätebaum des Hosts, und Proxmox löst einen durchgereichten Symlink dort auf, bevor der Container startet), z. B. `/etc/udev/rules.d/99-onewire.rules`:

```
# DS9490/DS1490F einfacher USB-Busmaster (04fa:2490) — kein Symlink: owserver (usb = all)
# durchsucht /dev/bus/usb selbst (siehe Schritt 3). GROUP/MODE erlauben root im
# unprivilegierten LXC das Öffnen; 100000 ist bei der Standard-ID-Zuordnung von Proxmox die
# Host-GID der root-Gruppe im Container. Das Match gilt für jeden Busmaster dieser Familie,
# mehrere Busmaster funktionieren also ebenso.
SUBSYSTEM=="usb", ATTR{idVendor}=="04fa", ATTR{idProduct}=="2490", GROUP="100000", MODE="0660"

# ElabNET PBM (FTDI) — ATTRS{} statt ATTR{}, da idVendor/idProduct/serial auf dem
# übergeordneten USB-Gerät sitzen, nicht auf dem tty-Gerät selbst (siehe Schritt 1).
# idProduct ist je nach FTDI-Chip-Variante unterschiedlich (hier 6015) — mit lsusb/udevadm
# die eigene Variante und Seriennummer prüfen.
SUBSYSTEM=="tty", ATTRS{idVendor}=="0403", ATTRS{idProduct}=="6015", ATTRS{serial}=="BM_00000401", SYMLINK+="onewire-pbm"
```

Nur die Blöcke übernehmen, deren Hardware auch tatsächlich vorhanden ist (siehe `lsusb`-Ausgabe in Schritt 1) — eine Regel für nicht angeschlossene Hardware ist harmlos, erzeugt aber logischerweise auch keinen Symlink.

Ohne Neustart anwenden und das Ergebnis prüfen (Busmaster: der `/dev/bus/usb/<bus>/<device>`-Pfad aus `lsusb`):

```bash
udevadm control --reload-rules && udevadm trigger
ls -l /dev/bus/usb/001/004 /dev/onewire-pbm
```

Beispielhafte Ausgabe für die Geräte aus Schritt 1 (beide Regeln angewendet):

```
$ ls -l /dev/bus/usb/001/004 /dev/onewire-pbm
crw-rw---- 1 root 100000 189, 3 Jul 26 14:02 /dev/bus/usb/001/004
lrwxrwxrwx 1 root root  7 Jul 26 14:02 /dev/onewire-pbm -> ttyUSB0
```

Falls nur eine der beiden Regeln zur eigenen Hardware passt, meldet `ls` für den anderen Pfad `No such file or directory` — das ist erwartet, kein Fehler (siehe Hinweis oben). Das Symlink-**Ziel** (`ttyUSB0`, `ttyUSB1`, …) kann sich über Reboots oder Neuanstecken hinweg ebenfalls ändern — die Regel matcht auf feste Geräteattribute, nicht auf den vom Kernel vergebenen Namen, udev richtet den Symlink also bei jedem Mal neu auf den tatsächlichen Ort aus. Das ist unkritisch: Stabil bleiben muss nur der Symlink-Name selbst (`/dev/onewire-pbm`), denn genau darauf beziehen sich Schritt 3 und 4 — nie auf den rohen Gerätepfad.

#### 3. Gerät(e) an den Container durchreichen

- **Proxmox-LXC, einfacher USB-Busmaster**: das komplette `/dev/bus/usb` des Hosts per Bind-Mount in den Container einbinden und die USB-Zeichengeräte (Major 189) freigeben. Beide Zeilen auf dem Host in `/etc/pve/lxc/<CTID>.conf` eintragen, und zwar im obersten Abschnitt — hat der Container Snapshots, folgen weiter unten `[snapshot]`-Abschnitte, und ganz ans Ende angehängte Zeilen landen im letzten Snapshot statt in der aktiven Konfiguration:

  ```
  lxc.cgroup2.devices.allow: c 189:* rwm
  lxc.mount.entry: /dev/bus/usb dev/bus/usb none bind,optional,create=dir
  ```

  Den Busmaster nicht als Symlink per *Device Passthrough* durchreichen: Der Knoten existiert dann im Container nur unter dem Symlink-Namen, libusb sucht Busmaster aber ausschließlich unter `/dev/bus/usb/<bus>/<device>` — `owserver` bricht mit `LIBUSB_ERROR_NO_DEVICE` / `No valid 1-wire buses found` ab (https://github.com/open-bridge-project/openbridgeserver/issues/1287). Der Bind-Mount deckt außerdem mehrere Busmaster und Umstecken ohne Container-Neustart ab (ein durchgereichter Pfad wird nur einmal beim Containerstart aufgelöst). Nach dem Eintragen den Container einmal neu starten (`pct reboot <CTID>`); beide Zeilen sind nötig — der Mount allein reicht nicht.

  Hinweis: Mit der cgroup-Regel und dem Bind-Mount sieht der Container **alle** USB-Geräte des Hosts, nicht nur den Busmaster. Bei den üblichen Rechten unter `/dev/bus/usb` (`0664 root:root`) kann root im unprivilegierten Container sie nur lesen; vergeben andere udev-Regeln am Host lockerere Rechte (z. B. `MODE="0666"`), kann der Container auch diese Geräte benutzen.

- **Proxmox-LXC, ElabNET PBM**: Container öffnen → **Resources** → **Add** → **Device Passthrough**, bei **Device Path** den stabilen Pfad aus Schritt 2 eintragen (z. B. `/dev/onewire-pbm` oder den `/dev/serial/by-id/...`-Pfad), bestätigen:

  ![Proxmox-Container-Resources-Tab mit durchgereichtem PBM](docs/device-passthrough1.jpeg)
  ![Proxmox-Device-Passthrough-Bearbeitungsdialog für das PBM](docs/device-passthrough2.jpeg)

  Proxmox schreibt den passenden Mount-Eintrag und die cgroup-Geräteberechtigung selbst — kein manuelles Editieren von `lxc.mount.entry`/`lxc.cgroup2.devices.allow`. Anschließend den Container neu starten (`pct reboot <CTID>`), damit der Passthrough greift.

- **Docker Compose** (`docker-compose.yml`):
  ```yaml
  devices:
    - "/dev/bus/usb:/dev/bus/usb"          # einfache(r) USB-Busmaster — ganzer Baum, nicht der Symlink
    - "/dev/onewire-pbm:/dev/ttyUSB0"
  ```

  Wie beim LXC für einen einfachen Busmaster `/dev/bus/usb` durchreichen, nicht den Symlink. Docker legt die Geräteliste beim Erstellen des Containers fest — nach dem Umstecken eines Busmasters den Sidecar neu erstellen (`docker compose up -d --force-recreate owserver`).

#### 4. `/etc/owfs.conf` konfigurieren

`/etc/owfs.conf` ist die eigene Konfigurationsdatei von `owserver` — sie legt fest, welche(n) Bus(se) `owserver` bedient. Bei OBS' eigenem `owserver`-Packaging (dem systemd-Dienst im Proxmox-LXC-Template und dem Docker-Compose-Sidecar) wird diese Datei nie von Hand bearbeitet: Beide erzeugen sie bei jedem Start komplett neu aus einer kleinen Menge `OBS_ONEWIRE__*`-Umgebungsvariablen, über dasselbe gemeinsame Skript (`scripts/obs-onewire-configure.sh`), das hinter beiden Deployment-Wegen steckt. „`/etc/owfs.conf` konfigurieren" bedeutet also, ein paar Umgebungsvariablen an der richtigen Stelle zu setzen, nicht die Datei selbst zu editieren — für ein PBM dabei den stabilen Pfad aus Schritt 2 verwenden (nicht das rohe `/dev/ttyUSB0`) — ein einfacher Busmaster braucht keinen Pfad, nur `OBS_ONEWIRE__USB_ALL=true`.

**Proxmox-LXC** — `/etc/obs.env` im Container bearbeiten (auskommentieren/ergänzen):

```bash
OBS_ONEWIRE__USB_ALL=true                    # falls ein einfacher Busmaster durchgereicht wurde
OBS_ONEWIRE__PBM_DEVICES=/dev/onewire-pbm    # kommagetrennt für mehrere PBMs
# OBS_ONEWIRE__PORT hat im LXC keine Wirkung — der systemd-Socket (127.0.0.1:4304) legt den Port fest
```

Anschließend den Dienst neu starten — `ExecCondition=` wird bei jedem Startversuch neu ausgewertet, das regeneriert also sowohl `/etc/owfs.conf` als auch startet `owserver` jetzt, wo es tatsächlich etwas zu bedienen gibt:

```bash
systemctl restart owserver
systemctl status owserver          # sollte "active (running)" zeigen, nicht "inactive (dead)"
journalctl -u owserver -n 20 --no-pager
```

**Docker Compose** — `.env` bearbeiten (siehe den auskommentierten `OBS_ONEWIRE_*`-Block; hier mit *einfachem* Unterstrich im Gegensatz zu `OBS_ONEWIRE__*` oben — `docker-compose.yml` übernimmt das Mapping):

```bash
OBS_ONEWIRE_USB_ALL=true
OBS_ONEWIRE_PBM_DEVICES=/dev/onewire-pbm
COMPOSE_PROFILES=onewire
```

```bash
docker compose up -d owserver
docker compose logs owserver
```

In beiden Fällen sieht die erzeugte Datei so aus (Beispiel für einen Host mit Busmaster **und** PBM):

```
# Generated by obs-onewire-configure.sh — do not edit by hand.
server: port = 4304
server: usb = all
server: pbm = /dev/onewire-pbm
```

> **Hinweis:** Diese beiden Umgebungsvariablen (plus der optionale Port) sind alles, was OBS' eigenes `owserver`-Packaging anbietet. Falls das eigene Setup eine `/etc/owfs.conf`-Direktive jenseits von `usb`/`pbm`/`port` braucht — siehe die [OWFS-Konfigurationsdokumentation](https://owfs.org) für die vollständige Syntax —, läuft `owserver` außerhalb von OBS' LXC-/Docker-Packaging, und die Datei wird eigenständig gepflegt; dann die beiden oben beschriebenen Deployment-Wege überspringen und die Datei direkt von Hand schreiben.

#### 5. 1-Wire-Adapter in OBS konfigurieren

Sobald `owserver` läuft und erreichbar ist, eine **1-Wire**-Adapterinstanz in OBS anlegen, die darauf zeigt:

> **Hinweis:** Im Normalfall können die untenstehenden Standardwerte unverändert übernommen werden — beim Proxmox-LXC-Template laufen `owserver` und OBS im selben Container, `host: localhost` / `port: 4304` funktionieren daher ohne Anpassung. Bei Docker Compose läuft `owserver` in einem eigenen Sidecar-Container: hier `host` auf den Compose-Service-Namen `owserver` statt `localhost` setzen (alles andere bleibt beim Standard).

**Instanz-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `host` | `localhost` | Hostname oder IP-Adresse des owserver-Prozesses |
| `port` | `4304` | owserver-TCP-Port |
| `poll_interval` | `30.0` | Abfrageintervall in Sekunden |
| `request_timeout` | `10.0` | Timeout in Sekunden pro owserver-Aufruf |
| `aliases` | — | ROM-ID → Label-Zuordnung; wird nicht hier bearbeitet, sondern über den Sensor-Scan im Verknüpfungsformular gepflegt (siehe unten) |

**Verknüpfungs-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `sensor_id` | — | ROM-ID, z. B. `28.4B057F0A1C10` |
| `property` | `temperature` | OWFS-Property ("Datei"), z. B. `temperature`, `humidity`, `PIO.0` |

Der **Scan**-Button im Verknüpfungsformular durchsucht die verbundene owserver-Instanz nach angeschlossenen Sensoren und deren verfügbaren Properties und erlaubt das Vergeben eines dauerhaften Alias-Labels je ROM-ID.

---

### MQTT-Adapter (externer Broker)

Verbindet sich mit einem **externen** MQTT-Broker (getrennt vom internen Mosquitto).

**Instanz-Konfiguration:** `host`, `port`, `username`, `password`

**Verknüpfungs-Konfiguration:**

| Feld | Beschreibung |
|---|---|
| `topic` | Topic zum Empfangen (SOURCE/BOTH) |
| `publish_topic` | Topic zum Senden (DEST/BOTH) — Standard: gleich wie `topic` |
| `retain` | Retain-Flag beim Senden setzen |

---

### MESSAGE-Adapter

Sendet Benachrichtigungen, wenn sich ein verknüpfter Datenpunkt ändert und die Bedingung der Verknüpfung erfüllt ist. Der Adapter ist als lesende Verknüpfung (`SOURCE`) konfiguriert, weil er Wertänderungen beobachtet und daraus Nachrichten auslöst.

**Unterstützte Provider:**

| Provider | Instanz-Felder | Ziel-Felder |
|---|---|---|
| `pushover` | `api_token` | `user_key` |
| `telegram` | `bot_token` | `chat_id` |
| `seven.io` | `api_key`, optional `sender` | `to`, `channel` (`sms`/`voice`) |

**Verknüpfungs-Konfiguration:**

| Feld | Beschreibung |
|---|---|
| `operator` | Bedingung: `any`, `==`, `!=`, `<`, `<=`, `>`, `>=`, `contains`, `contains not`, `starts with`, `ends with` |
| `compare_value` | Vergleichswert; bei `any` nicht nötig |
| `message` | Nachrichtenvorlage mit Platzhaltern |
| `title` | Optionaler Nachrichtentitel |
| `providers` | Liste aus Provider und Zielname, an die gesendet wird |
| `priority` | Optionale Pushover-Priorität (`-2` … `2`) |
| `pushover` | Optionale Pushover-Optionen, nur für Pushover-Ziele: `image_url`, `url`, `url_title`, `sound`, `format` (`text`/`html`/`monospace`), `ttl`, `timestamp`, `retry`/`expire` (Pflicht bei Priorität `2`). `image_url`, `url` und `url_title` unterstützen die Platzhalter unten. |
| `send_on_change` | Sendet nur beim Wechsel in den erfüllten Zustand; bei `any` nur bei geändertem Wert |
| `cooldown_seconds` | Mindestabstand zwischen zwei gesendeten Nachrichten |
| `enabled` | Aktiviert/deaktiviert die Verknüpfung |

Platzhalter in der Nachricht: `###DP###` = Wert, `###DPU###` = Einheit, `###DPN###` = Datenpunktname, `###DPI###` = Datenpunkt-ID, `###TS###` = ISO-Zeitstempel, `###DATE###` / `###TIME###` = Datum und Uhrzeit in den konfigurierten Anzeigeformaten.

Zahlenwerte in `###DP###` werden im konfigurierten **Regionalformat** ausgegeben (siehe [Einstellungen](#einstellungen)) — mit der deutschen Voreinstellung wird aus `1.05` also `1,05`. Nicht-numerische Werte (Zeichenketten, Wahrheitswerte, Objekte) behalten ihre locale-neutrale Darstellung, und `###TS###` bleibt immer ein locale-neutraler ISO-Zeitstempel.

> **Hinweis:** Signal wird im MESSAGE-Adapter vorerst nicht angeboten, weil dafür ein separater Signal-Gateway-Dienst betrieben werden müsste.

---

### Home-Assistant-Adapter

Verbindet **open bridge server** bidirektional mit einer Home-Assistant-Instanz. Empfängt Zustandsänderungen in Echtzeit über WebSocket (`state_changed`-Ereignisse) und schreibt Werte über die HA-REST-API (Dienst-Aufrufe).

**Instanz-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `host` | `homeassistant.local` | Hostname oder IP-Adresse der HA-Instanz |
| `port` | `8123` | Port der HA-Weboberfläche |
| `token` | — | Long-Lived Access Token (Passwort-Feld) |
| `ssl` | `false` | HTTPS/WSS verwenden |

**Verknüpfungs-Konfiguration:**

| Feld | Beschreibung |
|---|---|
| `entity_id` | Home-Assistant-Entity-ID, z. B. `sensor.wohnzimmer_temperatur` |
| `attribute` | Optionales Attribut statt dem Hauptzustand, z. B. `unit_of_measurement` |
| `service_domain` | Dienst-Domain für Schreibbefehle, wird automatisch aus der Entity abgeleitet wenn leer |
| `service_name` | Dienst-Name: Standard `turn_on`/`turn_off` für Boolean, `set_value` sonst |
| `service_data_key` | Schlüssel für den Wert im Dienst-Aufruf, z. B. `brightness` oder `value` |

Textzustände wie `"on"`/`"off"`, `"true"`/`"false"` werden automatisch in Boolean-Werte umgewandelt. Numerische Texte werden als Zahl übergeben.

---

### ioBroker-Adapter

Verbindet **open bridge server** bidirektional mit einer ioBroker-Instanz über Socket.IO. Werte werden beim Verknüpfen initial gelesen und danach in Echtzeit über `stateChange`-Ereignisse aktualisiert; Schreibbefehle werden per `setState` an ioBroker gesendet.

**Instanz-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `host` | `iobroker.local` | Hostname oder IP-Adresse der ioBroker-Instanz |
| `port` | `8084` | Port des ioBroker Socket.IO/Web-Adapters |
| `username` | — | Optionaler Benutzername |
| `password` | — | Optionales Passwort (Passwort-Feld) |
| `ssl` | `false` | HTTPS verwenden |
| `path` | `/socket.io` | Socket.IO-Pfad |
| `access_token` | — | Optionaler Bearer/OAuth-Token (Passwort-Feld) |

**Verknüpfungs-Konfiguration:**

| Feld | Beschreibung |
|---|---|
| `state_id` | ioBroker-State-ID, z. B. `0_userdata.0.wohnzimmer.temperatur` |
| `command_state_id` | Optional abweichender State für Schreibbefehle, z. B. ein `.SET`-State |
| `ack` | Ack-Flag beim Schreiben (`false` = Befehl, `true` = bestätigter Status) |
| `source_data_type` | Optionaler Datentyp für eingehende Werte: `string`, `int`, `float`, `bool`, `json` |
| `json_key` | Optionaler Schlüssel zum Extrahieren eines Werts aus JSON |

Textzustände wie `"on"`/`"off"`, `"true"`/`"false"` werden automatisch in Boolean-Werte umgewandelt. Numerische Texte werden als Zahl übergeben. Für getrennte Status- und Befehlsobjekte kann `state_id` auf den Status und `command_state_id` auf den Befehls-State zeigen.

Entwicklungs- und Review-Notizen zur aktuellen Implementierung stehen in [`docs/iobroker-adapter.md`](docs/iobroker-adapter.md).

---

### SNMP-Adapter

Liest OID-Werte von SNMP-fähigen Geräten (SNMPv1, v2c, v3) und schreibt Werte per SNMP SET. Jedes Binding konfiguriert seinen eigenen Host und OID — keine persistente TCP-Verbindung, zustandsloses UDP pro Anfrage.

**Instanz-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `version` | `2c` | SNMP-Version: `1`, `2c` oder `3` |
| `community` | `public` | Community-String (nur v1/v2c) |
| `security_name` | — | Security-Name / Benutzername (nur v3) |
| `security_level` | `noAuthNoPriv` | Sicherheitsstufe (v3): `noAuthNoPriv`, `authNoPriv`, `authPriv` |
| `auth_protocol` | `MD5` | Authentifizierungsprotokoll (v3): `MD5`, `SHA`, `SHA256`, `SHA512` |
| `auth_key` | — | Authentifizierungsschlüssel (v3, Passwort-Feld) |
| `priv_protocol` | `DES` | Privacy-Protokoll (v3): `DES`, `3DES`, `AES128`, `AES192`, `AES256` |
| `priv_key` | — | Privacy-Schlüssel (v3, Passwort-Feld) |

**Verknüpfungs-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `host` | `192.168.1.1` | IP-Adresse oder DNS-Name des SNMP-Geräts |
| `port` | `161` | UDP-Port |
| `oid` | `1.3.6.1.2.1.1.1.0` | Objekt-Identifier, z. B. `1.3.6.1.2.1.1.3.0` |
| `data_type` | `auto` | Werttyp: `auto`, `int`, `float`, `string`, `hex`, `counter`, `gauge`, `timeticks` |
| `poll_interval` | `30.0` | Abfrageintervall in Sekunden (SOURCE/BOTH) |
| `timeout` | `5.0` | Timeout pro Anfrage in Sekunden |
| `retries` | `1` | Wiederholungen bei Fehler |

> **Hinweis:** `pysnmp` muss installiert sein (`pip install pysnmp`). Fehlt die Bibliothek, startet der Adapter ohne Fehlermeldung, kann aber keine Abfragen durchführen.

---

### Anwesenheitssimulation-Adapter

Wiederholt historische Schaltzustände während der Abwesenheit, damit das Gebäude bewohnt wirkt. Wenn die Simulation aktiv ist, liest der Adapter die Verlaufs-Datenbank der letzten N Tage und löst jeden historischen Schaltvorgang zur gleichen Uhrzeit heute aus.

**Instanz-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `offset_days` | `7` | Anzahl Tage in der Vergangenheit, deren Schaltzustände wiederholt werden (1–30) |
| `control_dp_id` | — | Optionaler Boolean-Datenpunkt: Wert `1` = Anwesend (Simulation aus), Wert `0` = Abwesend (Simulation an) |
| `control_invert` | `false` | Steuerobjekt invertieren |
| `on_presence` | `behalten` | Verhalten bei Anwesenheitserkennung: `behalten` (aktuellen Zustand beibehalten), `zuruecksetzen` (alle auf falsch/0 setzen), `setzen` (auf einen bestimmten Wert setzen) |
| `on_presence_value` | — | Wert der gesetzt wird wenn `on_presence = setzen` |

**Verknüpfungs-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `offset_override` | — | Überschreibt `offset_days` für diesen Datenpunkt (1–30) |
| `on_presence_override` | — | Überschreibt `on_presence` für diesen Datenpunkt |
| `on_presence_value` | — | Überschreibt den Wert für diesen Datenpunkt wenn `on_presence_override = setzen` |

> **Hinweis:** Nur SOURCE-Verknüpfungen sind gültig — der Adapter wiederholt historische Werte, akzeptiert aber keine eingehenden Schreibbefehle. DEST/BOTH-Verknüpfungen werden mit einer Warnung übersprungen.

---

### Zeitschaltuhr-Adapter

Erzeugt zeitgesteuerte Ereignisse ohne externe Hardware — für tageszeit- oder sonnenstandsbasierte Automatisierungen, Feiertags- und Ferienlogik.

**Instanz-Konfiguration:**

| Feld | Standard | Beschreibung |
|---|---|---|
| `latitude` | `47.5` | Breitengrad für Sonnenstandsberechnung |
| `longitude` | `8.0` | Längengrad für Sonnenstandsberechnung |
| `altitude` | `400.0` | Höhe über NN in Metern |
| `timezone` | (App-Zeitzone) | IANA-Zeitzone; leer = Systemzeitzone von **open bridge server** verwenden |
| `holiday_country` | `CH` | ISO-3166-Ländercode für Feiertagskalender |
| `holiday_subdivision` | — | Kanton/Bundesland, z. B. `ZH` oder `BY` |
| `holiday_language` | `de` | Sprache für Feiertagsnamen |
| `vacation_1_start` … `vacation_6_end` | — | Bis zu 6 Ferienperioden im Format `JJJJ-MM-TT` |

**Verknüpfungs-Konfiguration:**

| Feld | Werte | Beschreibung |
|---|---|---|
| `timer_type` | `daily`, `annual`, `meta` | `daily` = täglich wiederkehrend; `annual` = einmaliges Datum; `meta` = Metadaten-Ausgang (Feiertag, Ferien) |
| `meta_type` | `holiday_today`, `holiday_tomorrow`, `holiday_name_today`, `holiday_name_tomorrow`, `vacation_1`…`vacation_6` | Für `timer_type = meta`: welcher Metadatenwert ausgegeben wird |
| `time_ref` | `absolute`, `sunrise`, `sunset`, `solar_noon`, `solar_altitude` | Zeitreferenz |
| `hour` / `minute` | `0`–`23` / `0`–`59` | Absolute Uhrzeit oder Offset zur Zeitreferenz |
| `offset_minutes` | Ganzzahl | Versatz zur Zeitreferenz in Minuten (positiv = später) |
| `solar_altitude_deg` | `-18`–`90` | Sonnenstand-Schwellwert in Grad (nur `solar_altitude`) |
| `sun_direction` | `rising`, `setting` | Aufsteigende oder absteigende Sonnenbahn (nur `solar_altitude`) |
| `weekdays` | Liste `[0–6]` | Wochentage (0 = Montag). Leer = alle. |
| `months` | Liste `[1–12]` | Monate. Leer = alle. |
| `day_of_month` | `0`–`31` | Tag im Monat; `0` = alle. |
| `every_hour` | `true`/`false` | Jede Stunde zur konfigurierten Minute auslösen |
| `every_minute` | `true`/`false` | Jede Minute auslösen |
| `holiday_mode` | `ignore`, `skip`, `only`, `as_sunday` | Verhalten an Feiertagen |
| `vacation_mode` | `ignore`, `skip`, `only`, `as_sunday` | Verhalten in Ferienperioden |
| `value` | Text | Wert der beim Auslösen geschrieben wird (Standard: `"1"`). Wird gegen den `data_type` des Ziel-Objekts geparst — siehe unten. |

**Schaltwert und Objekttyp:**

Der Schaltwert wird als Text gespeichert und beim Auslösen in den `data_type` des Ziel-Objekts
umgewandelt. Beide Frontends zeigen ein passendes Eingabefeld für das verknüpfte Objekt und
lehnen einen unpassenden Wert bereits beim Speichern der Verknüpfung ab (HTTP 422).

| Objekttyp | Erlaubte Schaltwerte | Ergebnis |
|---|---|---|
| `BOOLEAN` | `1`/`0`, `true`/`false`, `on`/`off`, `ein`/`aus`, `yes`/`no`, `ja`/`nein` | `True` / `False` |
| `INTEGER` | Ganzzahl (`50`, `-3`, `0`); boolesche Literale werden zu `1`/`0` | `int` |
| `FLOAT` | Zahl (`21.5`, `0`, `50`); boolesche Literale werden zu `1.0`/`0.0` | `float` |
| `STRING` | Beliebiger Text, wörtlich übernommen — auch `on`, `1` oder `ein` | `str` |
| `DATE` | ISO-8601-Datum, z. B. `2026-12-24` | `date` |
| `TIME` | ISO-8601-Uhrzeit, z. B. `08:00:00` | `time` |
| `DATETIME` | ISO-8601-Zeitstempel, z. B. `2026-12-24T08:00:00` | `datetime` |
| `UNKNOWN` | Beliebiger Text | Heuristik: boolesches Literal → `int` → `float` → `str` |

Ein nicht konvertierbarer Wert wird nicht publiziert; es wird eine Warnung geloggt und ein
`type_mismatch`-Diagnostic am Datenpunkt hinterlegt.

**Feiertagsmodi:**

| Modus | Verhalten |
|---|---|
| `ignore` | Feiertage/Ferien werden wie normale Tage behandelt |
| `skip` | An diesen Tagen wird nicht ausgelöst |
| `only` | Auslösen nur an Feiertagen/Ferien |
| `as_sunday` | Feiertag/Ferientag wird für die Wochentagsprüfung als Sonntag (6) behandelt |

---

## MQTT-Topics

**open bridge server** verwendet zwei parallele Topic-Strategien:

| Topic | Beschreibung |
|---|---|
| `dp/{uuid}/value` | Stabil — ändert sich nie, sicher für Automatisierungen. Mit Retain gespeichert. |
| `dp/{uuid}/set` | Auf diesen Topic schreiben um einen Wert zu setzen |
| `dp/{uuid}/status` | Verbindungsstatus des Adapters (mit Retain) |
| `alias/{tag}/{name}/value` | Lesbar und durchsuchbar (nur wenn `mqtt_alias` gesetzt) |

**Nachrichtenformat (`dp/{uuid}/value`):**

```json
{ "v": 21.4, "u": "°C", "t": "2026-03-27T10:23:41.123Z", "q": "good" }
```

| Schlüssel | Bedeutung |
|---|---|
| `v` | Wert |
| `u` | Einheit |
| `t` | Zeitstempel (ISO 8601) |
| `q` | Qualität: `good` / `bad` / `uncertain` |

**Wert setzen:**
```bash
mosquitto_pub -t "dp/550e8400-.../set" -m '{"v": 22.5}'
```

---

## Datentypen

| Typ | Beschreibung | MQTT-Format |
|---|---|---|
| `BOOLEAN` | Ein/Aus | `true` / `false` |
| `INTEGER` | Ganze Zahl | Zahl |
| `FLOAT` | Dezimalzahl | Zahl |
| `STRING` | Text | Zeichenkette |
| `DATE` | Datum | `JJJJ-MM-TT` |
| `TIME` | Uhrzeit | `HH:MM:SS` |
| `DATETIME` | Datum und Uhrzeit | ISO 8601 mit Zeitzone |
| `UNKNOWN` | Unbekannt | Hexadezimal-Text |

Typumwandlungen sind verlustfrei wo möglich — bei Verlust wird eine Meldung ins Protokoll geschrieben.

---

## Einstellungen

Die Einstellungen sind über die Weboberfläche erreichbar (⚙ in der Seitenleiste).

**Allgemein:**
- **Zeitzone** — alle Zeitangaben in der Oberfläche werden in dieser Zeitzone dargestellt (Verlauf, RingBuffer, History-Suche, Astro-Block)
- **Standard-Datumsformat / Standard-Zeitformat** — Token-Muster (`dd.MM.yyyy`, `HH:mm:ss`, …) für jede Datums- und Zeitanzeige
- **Regionalformat** — Dezimaltrennzeichen, Tausendergruppierung sowie Datums- und Währungskonventionen für **alle** Zahlenausgaben in der Admin-GUI, der Visu und in servergenerierten Benachrichtigungstexten. Das ist eine **eigene Einstellung neben der Sprache**, weil beide unabhängig voneinander sind: Deutsch in der Schweiz formatiert `1'234.50`, Deutsch in Deutschland `1.234,50`. `Automatisch` leitet das Format aus der gewählten Sprache ab (`de` → `de-DE`, `gsw` → `de-CH`, `en` → `en-US`, …); jeder explizite Eintrag (`de-DE`, `de-AT`, `de-CH`, `en-US`, `en-GB`, `fr-FR`, `fr-CH`, `it-IT`, `it-CH`, `es-ES`) überschreibt sie. Datenpunktwerte, Berechnungen, API-Payloads, Exporte und gespeicherte History bleiben locale-neutrale Zahlen.
- **Währung** — ISO-Währung (`EUR`, `CHF`, `USD`, `GBP`) für Geldbeträge. `Automatisch` leitet sie aus dem Regionalformat ab (`de-CH`/`fr-CH`/`it-CH` → `CHF`, `en-US` → `USD`, `en-GB` → `GBP`, sonst `EUR`).
- **KNX-Projektdatei importieren** — ETS-Projektdatei (`.knxproj`) hochladen, um Gruppenadressen als Suchvorschläge im Verknüpfungs-Formular zu nutzen

Das Regionalformat wird zusätzlich schreibgeschützt und ohne Anmeldung unter `GET /api/v1/system/display-settings` bereitgestellt, damit die Visu es auch für anonyme und PIN-Nutzer anwendet.

Formatkonventionen und übersetzte Namen sind bewusst getrennt: **Trennzeichen, Datums-/Zeitmuster und Währung stammen aus diesen Server-Einstellungen und sind für jeden Betrachter identisch** — eine Anlage hat eine Zahlenkonvention —, während **Wochentags- und Monatsnamen der UI-Sprache des jeweiligen Betrachters folgen**. Eine in einem englischen Browser geöffnete Visu zeigt daher englische Monatsnamen mit dem konfigurierten deutschen Zahlen- und Datumsformat.

**Verlauf:** Übersicht aller Datenpunkte mit History-Aufzeichnung. Datenpunkte mit deaktivierter Aufzeichnung (`record_history: false`) werden zuerst angezeigt. Aufzeichnung per Datenpunkt ein- und ausschalten.

**Passwort:** Eigenes Anmeldepasswort ändern

**Benutzer** (nur Administratoren): Benutzer anlegen, löschen, MQTT-Zugang verwalten

**API-Schlüssel:** Schlüssel für die Anbindung externer Systeme erstellen und widerrufen

**e-Ink Displays** (nur Administratoren): TRMNL-kompatible Displays einrichten, siehe [e-Ink Displays](#e-ink-displays)

**Nutzungsstatistik** (nur Administratoren): Zustimmung zur anonymen Nutzungsstatistik, siehe [Telemetrie](#telemetrie-opt-in)

**Sicherung:** Vollständige Konfiguration herunterladen oder einspielen

---

## Hilfsskripte

### Import-EtsGaCsv.ps1 — ETS-GA-Export importieren

Das Skript `scripts/Import-EtsGaCsv.ps1` liest einen ETS-GA-CSV-Export und legt je Gruppenadresse
automatisch einen DataPoint mit passendem Typ und Einheit an. Anschliessend wird eine
Verknüpfung zur angegebenen KNX-Adapter-Instanz erstellt.

**Voraussetzungen:** PowerShell 5.1 oder neuer, erreichbare **open bridge server**-Instanz, gültiger API-Schlüssel.

**Parameter:**

| Parameter | Pflicht | Beschreibung |
|---|---|---|
| `-Url` | ja | Basis-URL der **open bridge server**-Instanz, z.B. `http://localhost:8080` |
| `-ApiKey` | ja | API-Schlüssel (`obs_…`) |
| `-File` | ja | Pfad zur ETS-GA-CSV-Datei |
| `-Adapter` | ja | Name der KNX-Adapter-Instanz in **open bridge server** |
| `-LogFile` | nein | Pfad für Fehlerprotokoll; ohne Angabe werden Fehler auf der Konsole ausgegeben |
| `-Direction` | nein | Verknüpfungsrichtung: `SOURCE` (Standard), `DEST` oder `BOTH` |
| `-Encoding` | nein | Zeichenkodierung der CSV-Datei: `UTF8` (Standard) oder `Default` (ANSI/Windows-1252). ETS 5 exportiert i.d.R. ANSI, ETS 6 UTF-8. |

**CSV-Format (ETS 5/6 GA-Export):**

Der Export erfolgt in ETS über *Gruppenadressliste exportieren → CSV*. Das Skript erkennt Semikolon- und
Komma-Trennzeichen sowie deutschsprachige und englischsprachige Spaltenköpfe automatisch.

```
"Group name";"Address";"Central";"Unfiltered";"Description";"Comment";"DatapointType";"Security"
"Wohnzimmer Temperatur";"1/1/1";"";"";"";"";DPST-9-1;Auto
"Wohnzimmer Helligkeit";"1/1/2";"";"";"";"";DPST-9-2;Auto
"Rolllade EG Auf/Ab";"1/2/1";"";"";"";"";DPST-1-8;Auto
```

DPT-Angaben im Format `DPST-X-Y` (Haupt- und Subtyp) oder `DPT-X` (nur Haupttyp) werden
automatisch in das **open bridge server**-Format (`DPT9.001`) umgewandelt und der passende Datentyp (`FLOAT`,
`INTEGER`, `BOOLEAN`, `STRING`) sowie die Einheit werden gesetzt. Fehlt der DPT, wird `FLOAT`
ohne Einheit verwendet.

**Beispiel:**

```powershell
.\scripts\Import-EtsGaCsv.ps1 `
    -Url    http://localhost:8080 `
    -ApiKey obs_abc123 `
    -File   C:\Projekte\GA_Export.csv `
    -Adapter "KNX/IP"
```

ETS 5 (ANSI-Kodierung):

```powershell
.\scripts\Import-EtsGaCsv.ps1 `
    -Url      http://localhost:8080 `
    -ApiKey   obs_abc123 `
    -File     C:\Projekte\GA_Export.csv `
    -Adapter  "KNX/IP" `
    -Encoding Default
```

Mit Fehlerprotokoll:

```powershell
.\scripts\Import-EtsGaCsv.ps1 `
    -Url     http://localhost:8080 `
    -ApiKey  obs_abc123 `
    -File    C:\Projekte\GA_Export.csv `
    -Adapter "KNX/IP" `
    -LogFile C:\Projekte\import_errors.log
```

Das Skript läuft bei Einzelfehlern durch. Am Ende werden Anzahl der erfolgreich importierten,
übersprungenen (Zeilen ohne Adresse) und fehlgeschlagenen GAs ausgegeben.

---

## Visualisierung (Visu)

Die Visu-Oberfläche ist eine separate Single-Page-App (erreichbar unter `/visu/`), mit der interaktive Bedienoberflächen — sogenannte **Visu-Seiten** — erstellt und im Vollbildmodus auf Displays oder Tablets angezeigt werden können. Jede Seite besteht aus frei platzierbaren Widgets, die Datenpunkte anzeigen oder steuern.

### e-Ink Displays

OBS kann eine Visu-Seite direkt an Displays mit TRMNL-Firmware ausliefern, lokal und ohne TRMNL-Cloud:

1. Unter **Einstellungen → e-Ink Displays** die vom Display erreichbare OBS-Adresse eintragen und das Gerät mit MAC-Adresse, Auflösung, Aktualisierungsintervall und Visu-Seite anlegen. Die Seite muss öffentlich oder schreibgeschützt sein.
2. Im WLAN-Portal des Displays dieselbe Adresse als **Custom Server** eintragen.

OBS stellt die Widgets Wertanzeige (auch mit Verlauf und Gauge), Verlauf (eine Datenreihe als Linie oder Balken), Info, Text, Wetter, Raumtemperaturregler und Terminliste in Schwarzweiß dar; andere Widgets bleiben leer.

### Grundriss- und Anlagenschema-Widget

Das **Grundriss-Widget** ermöglicht es, einen Gebäudegrundriss oder ein Anlagenschema als interaktiven Hintergrund in eine Visu-Seite einzubinden. Auf dem Bild lassen sich Bereiche (Polygone) definieren, beschriften und mit Aktionen verknüpfen — sowie Mini-Widgets direkt auf dem Plan platzieren.

#### Bild einbinden

Im Konfigurations-Panel des Widgets kann ein Bild hochgeladen werden (SVG, PNG oder JPG). Das Bild wird als Base64-Data-URL direkt im Konfig-JSON gespeichert — kein separater Upload-Endpunkt nötig. Bei Dateien über 2 MB erscheint ein Hinweis; für Grundrisse wird **SVG empfohlen**, da es verlustfrei skaliert.

Die **Rotation** des Bildes lässt sich in 90°-Schritten einstellen (0° / 90° / 180° / 270°), um Landscape-Grafiken direkt im Portrait-Modus verwenden zu können.

#### Bereiche (Polygone) zeichnen

Mit dem Polygon-Werkzeug im Vollbild-Canvas lassen sich Bereiche auf dem Grundriss einzeichnen:

1. Im Konfigurations-Panel auf **Neuer Bereich** klicken — der Fullscreen-Canvas öffnet sich.
2. Durch Klicken auf die Arbeitsfläche werden Eckpunkte des Polygons gesetzt.
3. Das Polygon wird geschlossen, indem der erste Punkt erneut angeklickt oder **Enter** gedrückt wird.

Jedem Bereich können folgende Eigenschaften zugewiesen werden:

| Eigenschaft | Beschreibung |
|---|---|
| **Name** | Bezeichnung des Bereichs (z. B. „Wohnzimmer") |
| **Beschriftung anzeigen** | Schaltet die Textbeschriftung auf dem Plan ein/aus |
| **Beschriftungsfarbe** | Textfarbe der Bereichsbeschriftung |
| **Beschriftungsposition** | Durch Klick auf den Bereich im Canvas frei positionierbar |
| **Aktion bei Klick** | `Keine` oder `Navigation` — bei Navigation: Ziel-Visu-Seite auswählen |

#### Navigation zwischen Seiten

Wenn als Klick-Aktion **Navigation** gewählt wird, öffnet sich eine Seitenauswahl. Die gewählte Visu-Seite wird beim Klick auf den Bereich im Viewer direkt aufgerufen. So lassen sich z. B. Etagenpläne miteinander verknüpfen — Klick auf einen Raum öffnet eine Detailansicht.

#### Mini-Widgets platzieren

Auf dem Grundriss können beliebige **Mini-Widgets** (z. B. Schalter, Temperaturanzeige, Dimmregler) direkt auf dem Plan positioniert werden:

1. Im Konfigurations-Panel auf **Mini-Widget hinzufügen** klicken und den Widget-Typ wählen.
2. Auf **Positionieren** klicken — der Fullscreen-Canvas öffnet sich.
3. Das Mini-Widget per **Drag & Drop** an die gewünschte Stelle auf dem Plan ziehen.

Für jedes Mini-Widget lassen sich einstellen:

| Eigenschaft | Beschreibung |
|---|---|
| **Widget-Typ** | Beliebiger Visu-Widget-Typ (Schalter, Anzeige, Dimmer, …) |
| **Datenpunkt** | Steuert den Wert des Widgets (Hauptdatenpunkt) |
| **Status-Datenpunkt** | Optionaler zweiter Datenpunkt für den Anzeigestatus |
| **Breite / Höhe** | Größe des Mini-Widgets in Pixeln |
| **Sichtbar** | Blendet das Widget im Viewer ein oder aus |

Mini-Widgets drehen sich beim Rotieren des Grundrisses nicht mit — sie bleiben immer aufrecht und werden anhand der Bildkoordinaten korrekt über dem Grundriss positioniert.

---

## Entwicklung

### Lokale Entwicklung mit PyCharm

Das Repository enthält vorkonfigurierte [PyCharm](https://www.jetbrains.com/de-de/pycharm/)-Startkonfigurationen im Verzeichnis `.run/`. Nach dem Öffnen des Projekts stehen sie direkt in der Run-Auswahl zur Verfügung.

#### Einmalige Einrichtung

**1. Python-Umgebung anlegen**

```bash
cd openbridgeserver
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt -r requirements_dev.txt
```

In PyCharm unter **Settings → Project → Python Interpreter** den Interpreter `.venv/bin/python` auswählen.

**2. Frontend-Abhängigkeiten installieren**

```bash
cd gui && npm install
```

**3. Konfigurationsdatei anlegen**

```bash
cp config.example.yaml config.yaml
```

Folgende Werte in `config.yaml` anpassen:

```yaml
mqtt:
  username: obs
  password: change-this-mqtt-service-password   # muss mit .env übereinstimmen

database:
  path: /absoluter/pfad/zum/projekt/data/obs.db  # lokaler Pfad, kein /data

mosquitto:
  passwd_file: /absoluter/pfad/zum/projekt/data/mosquitto/passwd
  reload_pid: null
  reload_command: null
  service_username: obs
  service_password: change-this-mqtt-service-password
```

**4. Umgebungsvariablen einrichten**

```bash
cp .env.example .env   # falls noch nicht vorhanden
```

Die `.env`-Datei enthält das MQTT-Passwort, mit dem der Docker-Mosquitto initialisiert wird — dieser Wert muss mit `mqtt.password` in `config.yaml` übereinstimmen.

#### Starten

| Run-Konfiguration | Beschreibung |
|---|---|
| **OBS Mosquitto (Docker)** | Startet den MQTT-Broker via Docker |
| **OBS Backend** | Startet den FastAPI-Server auf `localhost:8080` |
| **OBS GUI (Admin)** | Startet den Vite-Dev-Server auf `localhost:5173` |
| **OBS Full Dev Stack** | Startet alle drei gleichzeitig (Compound) |

> **Voraussetzung:** Docker Desktop muss laufen (für den Mosquitto-Broker).

#### Erreichbare Dienste im Dev-Modus

| Dienst | Adresse |
|---|---|
| Admin-GUI | http://localhost:5173 |
| API (Swagger) | http://localhost:8080/docs |
| MQTT | localhost:1883 |

Lege nach dem ersten, die Datenbank initialisierenden Backend-Start einmalig den
Eigentümer an, bevor du das Backend neu startest:

```bash
tools/with-venv python -m obs.admin_cli auth first-owner <benutzername> --password-stdin
```

#### Tests ausführen

```bash
# Nur Unit- und Adapter-Tests (kein Docker nötig)
pytest tests/unit/ tests/adapters/

# Alle Tests inkl. Integration (Docker muss laufen)
pytest tests/
```

#### Lint lokal (identisch zu GitHub CI)

```bash
# Nur prüfen (gleiches Verhalten wie CI-Job)
./tools/lint.sh --check

# Mit Auto-Fix
./tools/lint.sh --fix
```

#### Lokale Builds (Docker-Image, LXC-Template, App-Bundle)

Vollständige Dokumentation zu `build-local.sh` — Befehle, Optionen und das Docker-Image-Namensschema — siehe **[tools/README.de.md](tools/README.de.md)**.

### Lokale Git-Hooks (Pre-Push Gate)

Versionierte Hooks liegen in `.githooks/`. Um sie in einem Klon zu aktivieren, `core.hooksPath` einmalig setzen:

```bash
./tools/setup-git-hooks.sh
```

Bei jedem `git push` führt der Hook aus:

- `./tools/check-i18n-hardcoded-strings.sh`
- `python3 -m ruff check .`
- `python3 -m ruff format . --check`
- `pytest tests/ -v --cov=obs --cov-report=xml --cov-report=term --junitxml="${TMPDIR:-/tmp}/openbridge-pre-push-junit.xml"`

Das i18n-Gate prüft geänderte GUI-/Visu-Dateien auf hart codierte sichtbare Texte, Locale-Key-Parität und rohe Übersetzungsausdrücke wie `$t(...)`, die als Template-Text gerendert würden.

Einmalig umgehen:

```bash
git push --no-verify
```

---

#### Übersetzungen (Weblate / wlc)

Die GUI-Übersetzungen werden über [hosted.weblate.org](https://hosted.weblate.org/projects/openbridgeserver/) verwaltet. Quellsprache ist Deutsch (`de.json`); die Community übersetzt auf Weblate.

**Voraussetzung:** `wlc` ist bereits in `requirements_dev.txt` enthalten und wird bei der normalen Einrichtung mitinstalliert.

Zugangsdaten einrichten — entweder in `~/.config/weblate`:

```ini
[weblate]
url = https://hosted.weblate.org/api/

[keys]
https://hosted.weblate.org/api/ = <dein-api-key>
```

oder via Umgebungsvariablen: `WLC_URL` / `WLC_KEY`.

**Quell-Strings hochladen** (nach Änderungen an `de.json`):

```bash
wlc push gui-admin       # Admin-GUI  (gui/src/locales/de.json)
wlc push frontend-visu   # Visu-SPA   (frontend/src/locales/de.json)
```

**Übersetzungen herunterladen** (nach Community-Übersetzungen auf Weblate):

```bash
wlc pull gui-admin
wlc pull frontend-visu
```

Die Weblate-Projektkonfiguration liegt in `.weblate` im Projektwurzelverzeichnis.

---

### Starten ohne Docker

```bash
# Mosquitto (temporär)
docker run -d -p 1883:1883 eclipse-mosquitto:2

# Konfiguration
cp config.example.yaml config.yaml

# Server mit automatischem Neustart bei Codeänderungen
uvicorn obs.main:create_app --factory --reload --host 0.0.0.0 --port 8080
```

### Logik-Engine erweitern

Jeder eingebaute Logikbaustein ist in einem eigenen Modul unterhalb von `obs/logic/nodes/<kategorie>/` definiert; `obs/logic/registry.py` setzt den öffentlichen Bausteinkatalog aus den Kategorie-Registries zusammen. Ein neuer Baustein berührt dadurch nur sein eigenes Modul, eine Kategorie-Registrierung, seine Capability-Einstufung und seine eigenen Tests. Der Kontrakt, die Abhängigkeitsregeln und das Schritt-für-Schritt-Vorgehen sind in [`docs/architecture/logic-nodes.md`](docs/architecture/logic-nodes.md) dokumentiert und werden durch Architekturtests abgesichert.

### Datenbankstruktur

Die Datenbank wird automatisch aktualisiert — jede neue Version fügt fehlende Tabellen und Spalten hinzu, ohne bestehende Daten zu verlieren. Aktuelle Version: **V21**.

| Tabelle | Inhalt |
|---|---|
| `datapoints` | Alle Datenpunkte (inkl. `persist_value`- und `record_history`-Flag) |
| `adapter_bindings` | Verknüpfungen zwischen Datenpunkten und Adaptern (inkl. `value_map`) |
| `adapter_instances` | Adapter-Instanzen |
| `users` | Benutzerkonten |
| `api_keys` | API-Schlüssel (nur als Hashwert gespeichert) |
| `history_values` | Werteverlauf (inkl. `source_adapter`) |
| `logic_graphs` | Logik-Graphen (inkl. gespeichertem Block-Zustand) |
| `app_settings` | Systemeinstellungen (z. B. Zeitzone) |
| `datapoint_last_values` | Letzter bekannter Wert je Datenpunkt — wird beim Start wiederhergestellt |

---

## Übersetzungen
Zukünftig möchten wir [Weblate](https://hosted.weblate.org/projects/open-bridge-server) für Community-Übersetzungen verwenden. Sobald das möglich ist, sind Beiträge sind jederzeit willkommen.

## Lizenz

MIT — kostenlos und quelloffen.

[tests]: https://github.com/open-bridge-project/openbridgeserver/actions/workflows/unittest.yml
[tests-badge]: https://img.shields.io/github/actions/workflow/status/open-bridge-project/openbridgeserver/unittest.yml?style=for-the-badge&logo=github&logoColor=ccc&label=Tests

[coverage]: https://app.codecov.io/github/open-bridge-project/openbridgeserver
[coverage-badge]: https://img.shields.io/codecov/c/github/open-bridge-project/openbridgeserver?style=for-the-badge&logo=codecov&logoColor=ccc&label=Coverage
