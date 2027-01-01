---
title: Adapter-Instanzen
---

# Adapter-Instanzen {#adapters}

Adapter binden externe Systeme (KNX, Modbus, MQTT, 1-Wire, Home Assistant, ioBroker,
SNMP, Zeitschaltuhr, Anwesenheitssimulation und weitere) als **Instanzen** an OBS an.
Jede Instanz hat einen Typ, eine eigene Konfiguration und beliebig viele Verknüpfungen
(Bindings) zu Objekten (DataPoints).

## Instanzliste {#adapters-list}

Jede Karte zeigt eine Adapter-Instanz mit:

- **Status-Punkt** — fasst den Verbindungszustand farblich zusammen:

  | Farbe | Bedeutung |
  |---|---|
  | grau | Instanz inaktiv/gestoppt |
  | grün | läuft und verbunden |
  | gelb, pulsierend | läuft, aber (noch) nicht verbunden |
  | gelb | Warnung (eingeschränkter Betrieb) |
  | rot | Fehler |

- **Typ-Badge** — der Adapter-Typ (z. B. KNX, MODBUS_TCP).
- **Status-Badge** — Textform des Status-Punkts (Verbunden / Läuft / Eingeschränkt /
  Inaktiv / Fehler).
- **Verknüpfungen** — Anzahl der Objekt-Bindings dieser Instanz.

Bei Warnung oder Fehler erscheint zusätzlich eine Detailmeldung mit der genauen Ursache.
Ein Klick auf den Pfeil rechts klappt die Instanz auf und zeigt Konfiguration und Aktionen
(siehe unten).

## Neue Instanz erstellen {#adapters-create}

„+ Neue Instanz" öffnet ein Formular: zuerst **Adapter-Typ** und **Name** wählen, danach
erscheint die typ-spezifische Konfigurationsmaske (z. B. Host/Port für KNX oder Modbus TCP,
Broker-Adresse für MQTT). Erst nach dem Erstellen lassen sich Verknüpfungen zu Objekten
anlegen.

## Instanz-Aktionen {#adapters-instance-actions}

Im aufgeklappten Zustand einer Instanz:

- **Verbindung testen** — prüft die aktuell eingegebene Konfiguration, ohne zu speichern.
- **Speichern** — übernimmt Änderungen und verbindet den Adapter neu.
- **Neu verbinden** — trennt und verbindet die bestehende Konfiguration neu, ohne sie zu
  ändern.
- **Importieren** (ioBroker und Home Assistant) — übernimmt States bzw. Entities als neue
  OBS-Objekte samt Verknüpfung; für Home Assistant siehe
  [Home Assistant](#adapters-homeassistant).
- **Objekte verwalten** (nur Anwesenheitssimulation) — wählt simulierte Boolean-/
  Integer-Objekte aus und verwaltet deren Bindings.
- **Bindings migrieren** — verschiebt alle Verknüpfungen dieser Instanz auf eine andere
  Instanz desselben Adapter-Typs; am Ziel bereits vorhandene Verknüpfungen werden dabei
  übersprungen.
- **Instanz löschen** — löscht die Instanz unwiderruflich, inklusive aller ihrer
  Verknüpfungen.

„Aktiviert" schaltet die Instanz komplett aus, ohne sie zu löschen — eine deaktivierte
Instanz behält ihre Konfiguration und Bindings, verbindet sich aber nicht.

## Home Assistant {#adapters-homeassistant}

Der Adapter `HOME_ASSISTANT` bindet eine bestehende Home-Assistant-Instanz an. Home Assistant
bleibt die Laufzeit für die Geräteintegrationen (z. B. Sonos, Velux); OBS bleibt führend für
Objekte, Logik, Berechtigungen, Historie und Visualisierung. Mehrere Instanzen sind möglich.

### Verbindung und Token

- **Host/Port/SSL** — Adresse der Home-Assistant-Instanz (Standard-Port 8123).
- **Zugriffstoken** — ein *langlebiges Zugriffstoken* aus dem Home-Assistant-Profil.
  Für Entity-Zustände und Aktionen genügt ein normaler Benutzer. Geräte-, Bereichs- und
  Integrationsangaben im Entity-Browser liefert Home Assistant nur einem
  **Administrator**-Token; ohne sie funktioniert alles andere unverändert, der Browser
  weist dann darauf hin.
- Das Token wird nur an Home Assistant gesendet, nie protokolliert, und Nutzern ohne
  Administratorrechte in OBS nie angezeigt.

Der Status wechselt erst nach erfolgreicher Anmeldung auf *Verbunden*. OBS hält eine einzige
WebSocket-Verbindung je Instanz, prüft sie alle 30 s per Ping und verbindet sich nach einem
Abbruch mit wachsender Wartezeit (1 s bis 60 s) neu. Ein ungültiges Token wird als
*Token ungültig* angezeigt.

### Synchronisation und Qualität

OBS abonniert nur die Entities, die von lesenden Verknüpfungen (Quelle/Beides) gebraucht
werden. Nach jedem Verbindungsaufbau und nach jeder Änderung der Verknüpfungen liefert Home
Assistant einen vollständigen Schnappschuss: eine neue Verknüpfung erhält ihren Wert sofort,
und Änderungen während eines Verbindungsabbruchs gehen nicht verloren.

| Home-Assistant-Zustand | Wert in OBS | Qualität |
|---|---|---|
| normaler Zustand | neuer Wert | good |
| `unknown`, Übergangszustand (z. B. `locking`, `opening`) | Wert des Objekts bleibt | uncertain |
| `unavailable`, Fehlerzustand (z. B. `jammed`), Entity entfernt | Wert des Objekts bleibt | bad |
| Verbindung zu Home Assistant verloren | Wert des Objekts bleibt | bad |

Nach einem Neustart von OBS gilt der gespeicherte Wert des Objekts als letzter stabiler Wert,
auch wenn Home Assistant gerade nicht erreichbar ist. Eine Änderung an den Verknüpfungen sendet
unveränderte Werte nicht erneut an andere Adapter.

Nur neue Werte mit Qualität *good* werden an andere Verknüpfungen weitergereicht und lösen
Logik aus; ein reiner Qualitätswechsel ändert nur die Anzeige des Objekts.

### Entities importieren

**Importieren** in der Instanz öffnet den Entity-Browser der verbundenen Instanz:

1. Entities suchen und nach Domain, Bereich, Integration, Gerät und Verfügbarkeit filtern.
2. Je Entity den vorgeschlagenen Eintrag anhaken oder aufklappen und gezielt wählen:
   den Zustand mit einem passenden **Profil**, den Zustand ohne Profil (nur lesen) oder
   einzelne **Attribute** (z. B. `current_position`, `volume_level`). Ein Attribut wird immer
   nur lesend importiert; zum Steuern das passende Profil (z. B. *Position*) anhaken.
3. **Vorschau** zeigt ohne jede Änderung, was entstehen würde: Name, Datentyp, Einheit,
   Richtung, Tags, Lese-Zuordnung, Aktionen und die Boolesche Konvention (z. B.
   *true = verriegelt*).
4. Den **Namen** neuer Objekte kannst du in der Vorschau direkt ändern; das Pfeilsymbol stellt
   den Vorschlag wieder her.
5. **Importieren** legt nur Einträge mit Status *neu* an.

Der Import ist wiederholbar: bereits verknüpfte Entities erscheinen als *vorhanden* und werden
übersprungen. Wurde eine Entity in Home Assistant umbenannt, erkennt OBS sie an ihrer
Registry-Identität und meldet einen *Konflikt*, statt ein Duplikat anzulegen. Ebenso ist es
ein *Konflikt*, wenn derselbe Zustand bzw. dasselbe Attribut schon manuell (ohne Profil)
verknüpft ist (reine Schreib-Verknüpfungen zählen dabei nicht) oder in derselben Auswahl
zweimal vorkommt. Bestehende Objekte und Verknüpfungen werden nie überschrieben. Der Datentyp
eines importierten Zustands richtet sich nach dem aktuellen Wert (`on`/`off` → Boolean,
Zahl → Zahl, sonst Text), und die Verknüpfung liest den Wert später genau in diesem Typ.

### Profile

Ein Profil beschreibt deklarativ, wie ein Zustand gelesen und welche Home-Assistant-Aktion
beim Schreiben ausgelöst wird — ohne Templates oder Ausdrücke.

| Profil | OBS-Wert | Aktion | Lesen |
|---|---|---|---|
| Verriegelt (`lock`) | true/false | `lock.lock` / `lock.unlock` | `locked` → true; `unlocked`, `open` → false |
| Öffnen (`lock`) | Befehl | `lock.open` | — |
| Offen/geschlossen (`cover`, `valve`) | true/false | `open_cover`/`close_cover` bzw. `open_valve`/`close_valve` | `open` → true; `closed` → false |
| Position (`cover`, `valve`) | 0–100 | `set_cover_position` / `set_valve_position`, Feld `position` | Attribut `current_position` |
| Stopp (`cover`, `valve`, `media_player`) | Befehl | `stop_cover` / `stop_valve` / `media_stop` | — |
| Ein/Aus (`switch`, `input_boolean`, `fan`, `light`) | true/false | `turn_on` / `turn_off` | `on` → true |
| Helligkeit (`light`) | 0–255 | `light.turn_on`, Feld `brightness` | Attribut `brightness`; ausgeschaltet → 0 |
| Zahlenwert (`number`, `input_number`) | Zahl | `set_value`, Feld `value` | Zustand |
| Auswahl (`select`, `input_select`) | Text | `select_option`, Feld `option` | Zustand |
| Text (`text`, `input_text`) | Text | `set_value`, Feld `value` | Zustand |
| Drücken (`button`) / Szene (`scene`) | Befehl | `button.press` / `scene.turn_on` | — |
| Medienplayer | Status, Lautstärke (0–1), Stumm, Quelle, Titel, Interpret, Wiedergabe/Pause, Ein/Aus, Weiter/Zurück | `media_play`/`media_pause`, `volume_set`, `volume_mute`, `select_source`, … | Zustand bzw. Attribute |

**Befehls-Profile** lösen ihre Aktion nur bei `true` aus; `false` bewirkt nichts. Auf einem
Zahlen-Objekt gelten 1 und 0 als `true` und `false`; ein Wert ohne zugeordnete Aktion gilt als
fehlgeschlagener Schreibvorgang. Passt der Datentyp eines Profils nicht zum Objekt, weist das
Verknüpfungsformular darauf hin. Ein Profil
wird nur angeboten, wenn die Entity die nötige Funktion meldet. Mehrdeutige Domains
(Alarmanlage, Klima, Staubsauger, Rasenmäher, Medienplayer-Wiedergabe gegenüber Ein/Aus)
erhalten nie eine stillschweigende Schreibzuordnung: ohne ausdrücklich gewähltes Profil
werden sie nur lesend importiert.

Beispiele: Ein **Velux**-Dachfenster wird mit *Offen/geschlossen*, dem Attribut
`current_position` (Profil *Position*) und *Stopp* vollständig bedienbar. Ein **Sonos**-Player
mit *Status*, *Lautstärke*, *Stumm*, *Wiedergabe/Pause* sowie *Weiter*/*Zurück*.

### Verknüpfung bearbeiten

Im Verknüpfungsformular lassen sich Profil, Attribut und die **aufgelöste Zuordnung**
einsehen und ändern. Entity-ID, Attribut, Service Domain, Service Name und Service Data Key
sind durchsuchbar: Beim Tippen schlägt OBS die Entities, Attribute, Domains, Aktionen und
Datenfelder der gewählten, verbundenen Instanz vor. Freie Eingabe bleibt möglich, etwa wenn
Home Assistant gerade nicht erreichbar ist. Der Entity-Browser im Import-Dialog sucht ebenfalls
schon während der Eingabe. Die manuellen Felder *Service Domain*, *Service Name* und
*Service Data Key* funktionieren wie bisher und haben Vorrang vor einem Profil — bestehende
Verknüpfungen verhalten sich daher unverändert, eine Migration ist nicht nötig.
Unter *Erweiterte Zuordnung (JSON)* sind zusätzlich möglich:

- `action` — eine Aktion `{"domain", "name", "target", "data", "value_path"}`; der Wert
  des Objekts landet im Feld `value_path`;
- `write_actions` — wertabhängige Aktionen, z. B.
  `{"true": {"domain": "lock", "name": "lock"}, "false": {"domain": "lock", "name": "unlock"}}`;
  ein leeres `{}` gilt als nicht gesetzt, die Aktionen des Profils bleiben;
- `state_map`, `transitional_states`, `fault_states` — eigene Lese-Normalisierung. Mit
  einem Attribut gilt `state_map` für dessen Wert; Werte, die kein Text sind, werden als JSON
  nachgeschlagen (`true`, `1`, `null`). Eine leere `state_map` `{}` gilt als nicht gesetzt.
  Ein eigenes Attribut ersetzt den Wert des Profils mitsamt dessen Typ und Zuordnung; die
  Aktionen des Profils bleiben.

**Lesen als** legt fest, in welchen Typ der Wert umgewandelt wird (Boolean, Zahl, Text oder
automatisch); ein unpassender Wert behält den letzten Wert mit Qualität *unsicher*. Als Text
erscheinen Werte, die kein Text sind, in der JSON-Form von Home Assistant (`true`, `[255, 0]`). Ein Profil
muss zur Richtung passen: ein reines Leseprofil kann nicht schreiben, ein Befehlsprofil nicht
lesen — solche Verknüpfungen lehnt OBS beim Speichern ab. Ungültiges JSON in der erweiterten
Zuordnung verhindert das Speichern.

Die Aktion wird nach dem typisierten Objektwert gewählt; Formel und Wertzuordnung der
Verknüpfung verändern nur den gesendeten Wert, nie die Auswahl der Aktion.

### Grenzen und Fehlersuche

- Lehnt Home Assistant eine Aktion ab, gilt der Schreibvorgang als fehlgeschlagen und die
  Instanz zeigt die Warnung *Home Assistant hat … abgelehnt*, bis eine Aktion wieder gelingt.
- Komplexe Aktionen (z. B. `play_media`, Gruppierung, Warteschlangen) und Antworten von
  Aktionen werden nicht abgebildet.
- *Token ungültig*: Token in Home Assistant neu erzeugen und in der Instanz eintragen.
- Entity-IDs müssen dem Home-Assistant-Format `domain.name` entsprechen (Kleinbuchstaben,
  Ziffern, `_` – aber kein `_` am Anfang oder Ende eines Teils und kein doppeltes `__`);
  eine ungültige Verknüpfung wird übersprungen, die übrigen laufen weiter.
- Keine Geräte-/Bereichsangaben im Browser: Token eines Administrators verwenden.
- Ein Objekt zeigt Qualität *bad*: Entity in Home Assistant prüfen (`unavailable`, entfernt)
  oder Verbindung der Instanz prüfen.

## Kamera-Server: go2rtc und Frigate {#adapters-camera-servers}

Der Adapter `GO2RTC` liefert Kamera-Livestreams für das
[Kamera-Widget](../visu/widgets#widget-kamera) der Visu, von einer eigenständigen go2rtc-Instanz
oder von Frigate. Beide sprechen dasselbe Protokoll: Frigate bringt go2rtc mit und reicht dessen
Streams durch. Welcher von beiden es ist, legt der **Server-Typ** fest. Der Adapter hat keine
Bindings; er stellt dem Widget die Kamera- und Streamliste bereit und vermittelt den
Verbindungsaufbau. Die Zugangsdaten bleiben dabei auf dem OBS-Server und gelangen nie zum
Browser.

**Videodaten laufen nicht durch OBS.** Bei WebRTC geht nur die Signalisierung (wenige kB beim
Verbindungsaufbau) über OBS, das Video fließt direkt vom Kamera-Server zum Browser. MSE, der
Rückfall, wenn WebRTC nicht durchkommt, läuft je nach **MSE-Übertragung**:

- **direct** (Standard) — der Browser holt den Stream selbst beim Kamera-Server. Keine Last auf
  OBS. Geht nur ohne Anmeldung am Kamera-Server und nicht aus einer per HTTPS geöffneten Visu
  (der Browser blockiert dort `ws://`).
- **proxy** — OBS reicht den Stream durch. Für Zugriff von unterwegs, eine HTTPS-Visu oder einen
  Kamera-Server mit Anmeldung. Kostet pro Betrachter und Stream die Bandbreite des Streams
  (typisch 1–3 Mbit/s).

Bleibt **Port** leer, gilt der Standard des Server-Typs: 1984 für go2rtc, 5000 für Frigate.

### Server-Typ go2rtc {#adapters-go2rtc}

Für eine eigenständige go2rtc-Instanz: **Host**, **Port** (Standard 1984) und, falls in go2rtc
`api.username`/`api.password` gesetzt sind, dieselben Zugangsdaten. Jeder Stream aus der
go2rtc-Konfiguration erscheint im Widget als eigene Auswahl; Kachel- und Vollbild-Stream wählt
man frei.

### Server-Typ Frigate {#adapters-frigate}

- **Port 5000** — die interne API von Frigate ohne Anmeldung. Benutzername leer lassen.
- **Port 8971** — mit Anmeldung, meist mit **SSL/TLS**. Benutzer und Passwort eines
  Frigate-Benutzers eintragen; bei einem selbst signierten Zertifikat **Zertifikat prüfen**
  ausschalten.

Das Widget bietet die Kameras aus Frigate an und schlägt Substream für die Kachel und
Hauptstream für das Vollbild vor (aus `live.streams` der Kamera in Frigate).

Ereignisse, Belegung, PTZ und Schalter wie Erkennung oder Aufnahme veröffentlicht Frigate per
MQTT (z. B. `frigate/<kamera>/person`, `frigate/<kamera>/ptz`, `frigate/<kamera>/detect/set`).
Diese bindet man mit dem MQTT-Adapter an Objekte, nicht über diesen Adapter.

### WebRTC im LAN einrichten

go2rtc muss dem Browser eine im LAN erreichbare Adresse für Port 8555 anbieten. Ohne Angabe
nennt es oft nur die öffentliche IP, dann scheitert WebRTC im LAN und das Widget fällt auf MSE
zurück. In der go2rtc- bzw. Frigate-Konfiguration:

```yaml
go2rtc:
  webrtc:
    candidates:
      - 192.168.1.20:8555          # IP-Adresse des Kamera-Servers im LAN
      - stun:8555                  # für Zugriff von außen
```

Hier die **IP-Adresse** eintragen, keinen Hostnamen: go2rtc reicht einen Hostnamen unverändert an
den Browser weiter, und nur Chrome löst ihn auf. Firefox verwirft ihn und fällt auf MSE zurück.
Der Kamera-Server braucht deshalb eine feste IP (z. B. per DHCP-Reservierung).

Port 5000 von Frigate und die go2rtc-API auf Port 1984 haben keine Anmeldung. Sie sollten nur aus
dem LAN erreichbar sein, besser nur für den OBS-Host.

## Webhook: eingehender HTTP-Aufruf als Quelle {#adapters-webhook}

Viele Geräte können bei einem Ereignis nur **eine URL aufrufen** — ohne eigene Header, ohne
Body, ohne MQTT. Eine Türsprechstelle ruft beim Klingeln eine konfigurierte URL auf, ein
IP-Taster beim Tastendruck, eine Kamera bei Bewegung. Der Adapter-Typ **WEBHOOK** macht aus
so einem Aufruf einen Wert auf einem Objekt. Von dort wirkt er wie jede andere Quelle: ein
zusätzliches DEST-Binding (z. B. KNX) auf demselben Objekt schickt das Telegramm auf den Bus,
auf das Gong, Visu und Logik reagieren.

### Instanz einrichten

| Feld | Bedeutung |
|---|---|
| **Pfad-Präfix** | Pfad, unter dem die Instanz erreichbar ist. Standard `/hook`. Maximal drei Segmente; `api`, `assets`, `help`, `setup` und `visu` sind belegt. |
| **X-Forwarded-For vertrauen** | Nur einschalten, wenn ein Reverse Proxy vorgeschaltet ist. Ohne Proxy könnte jeder Aufrufer eine erlaubte Absenderadresse vortäuschen. |
| **Ratenlimit** | Angenommene Aufrufe pro Minute und Absender-IP. Darüber antwortet der Endpunkt mit `429`. |

Zwei Instanzen können nicht dasselbe Präfix belegen; die zweite meldet einen Fehler und
bleibt getrennt.

### Verknüpfung anlegen

Eine Webhook-Verknüpfung entsteht wie jede andere: am Objekt unter **Verknüpfungen** die
Webhook-Instanz wählen. Die Richtung ist immer **Lesen (SOURCE)** — ein Webhook ist ein
Eingang.

| Feld | Bedeutung |
|---|---|
| **Slug** | Pfadsegment der Aufruf-URL, z. B. `haustuer-klingel`. Kleinbuchstaben, Ziffern, `-` und `_`; je Instanz eindeutig. |
| **Erlaubte HTTP-Methoden** | `GET`, `POST` oder beides. Geräte, die nur eine URL aufrufen können, benutzen `GET`. |
| **Wertquelle** | **Fester Wert** für Taster und Klingeln (`true`), oder **Wert aus der Anfrage**. |
| **Parameter-/Feldname** | Bei *Wert aus der Anfrage*: der Query-Parameter bei `GET` (`?value=1`), bzw. das gleichnamige Feld im JSON-Body bei `POST`. Standard `value`. Der Name `token` ist nicht erlaubt — dieser Parameter trägt die Zugangsdaten. |
| **Erlaubte Netze (CIDR)** | Von welchen Absenderadressen dieser Slug ausgelöst werden darf — z. B. die feste Adresse genau dieser Türsprechstelle. Einträge werden zeilenweise verwaltet. Leer = keine Einschränkung. |
| **Entprellung (ms)** | Weitere Aufrufe innerhalb dieser Zeit werden mit `204` bestätigt, setzen den Wert aber nicht erneut. `0` = aus. |
| **Auto-Reset** | Optional: setzt den Datenpunkt nach der eingestellten Zeit selbsttätig auf den Reset-Wert zurück — siehe unten. |

### Erlaubte Netze

Welche Absenderadressen einen Webhook auslösen dürfen, wird **je Verknüpfung**
festgelegt, nicht auf der Instanz: es ist eine Eigenschaft des einen Geräts
hinter diesem Slug, nicht des Endpunkts als Ganzes. Jede Verknüpfung bekommt so
genau die Adresse ihres eigenen Geräts; eine leere Liste schränkt nicht ein. Auf
der Instanz bleibt nur, was wirklich für den ganzen Endpunkt gilt — Pfad-Präfix,
Ermittlung der Absenderadresse und Ratenlimit.

::: warning Vorsicht bei einem Reverse Proxy
Steht ein Reverse Proxy (nginx, Caddy) vor OBS, kommen alle Aufrufe mit dessen
Adresse an — bei einem Proxy auf demselben Host also als `127.0.0.1`. Dann
greift die Allowlist nicht mehr wie gedacht. In dem Fall **X-Forwarded-For
vertrauen** einschalten *und* sicherstellen, dass der Proxy diesen Header selbst
setzt und einen vom Client mitgeschickten überschreibt.
:::

Der Wert wird in den Datentyp des Objekts umgewandelt — `1`, `true`, `on` und `yes` ergeben
auf einem Boolean-Objekt `true`, `0`, `false`, `off` und `no` ergeben `false`. Passt der Wert
nicht zum Datentyp, antwortet der Endpunkt mit `400` und es wird nichts gesetzt. Formel und
Wertzuordnung aus dem Reiter *Transformation* gelten wie bei jeder anderen Quelle.

### Auto-Reset: aus dem Webhook einen Trigger machen

Eine Klingel meldet ein *Ereignis*, keinen Zustand. Ohne Zutun bliebe der
Datenpunkt nach dem ersten Klingeln dauerhaft auf `true` stehen, und der zweite
Druck würde gar keine Flanke mehr erzeugen — Gong, Visu und Logik sähen nichts.

Mit **Auto-Reset** schickt der Adapter nach der eingestellten **Reset-Verzögerung**
von sich aus den **Reset-Wert** hinterher. Aus einem Aufruf werden damit zwei
Werte auf dem Bus — `1`, kurz darauf `0` — und der nächste Druck ist wieder eine
frische Flanke.

- Beide Werte nehmen denselben Weg: Typumwandlung, Formel und Wertzuordnung
  gelten für den Reset-Wert genauso wie für den ausgelösten. Eine Wertzuordnung
  `true → on` bildet den Reset `false` also auf `off` ab, nicht auf etwas anderes.
- Der Reset geht wie jeder Quellwert über die DEST-Bindings desselben Objekts
  hinaus — genau dadurch landet das `1`/`0`-Paar auf KNX.
- **Nachtriggerbar:** ein erneuter Aufruf während der laufenden Zeit startet sie
  neu, statt einen zweiten Timer anzulegen. Zweimal klingeln hält den Wert also
  bis zur eingestellten Zeit nach dem *letzten* Druck. Das gilt nur für
  angenommene Aufrufe: ein Aufruf innerhalb der **Entprellung** wird mit `204`
  bestätigt, aber ignoriert — er startet den Timer nicht neu. Ist die Entprellung
  länger als die Reset-Verzögerung, endet der Impuls daher immer nach der
  Verzögerung des *ersten* angenommenen Aufrufs.
- `0` als Verzögerung setzt sofort zurück — ein reiner Impuls.
- Wird das Reset-Verhalten der Verknüpfung (oder ihre Wertzuordnung, Formel bzw.
  das Objekt) geändert oder die Instanz gestoppt, verfällt ein noch laufender
  Reset. Er gehört zu der Konfiguration, unter der er gestartet wurde; ein
  Token-Wechsel berührt ihn nicht.

Die Richtung der Verknüpfung bleibt dabei **Lesen (SOURCE)**: der Adapter
speist weiterhin ausschließlich Werte *in* OBS ein und schreibt nie auf einen
Protokoll-Endpunkt hinaus. Der Reset ist ein weiterer Wert dieser Quelle — nur
auf eigener Uhr statt auf Zuruf, nicht anders als bei einem pollenden Adapter,
der einen zweiten Messwert liefert.

### Aufruf-URL und Token

Beim Anlegen erzeugt der Server **je Verknüpfung ein eigenes Token**. Nach dem Speichern zeigt
das Formular die fertige Aufruf-URL zum Kopieren — in zwei Varianten:

```
http://obs:8080/hook/haustuer-klingel?token=<geheimnis>
http://obs:8080/hook/haustuer-klingel/<geheimnis>
```

Die zweite Variante hilft bei Geräten, deren Konfigurationsfeld keine Query-Parameter
zulässt. Beide verhalten sich gleich:

| Antwort | Bedeutung |
|---|---|
| `204` | Wert übernommen (oder durch die Entprellung bewusst verworfen) |
| `400` | Wert fehlt oder passt nicht zum Datentyp des Objekts |
| `404` | Unbekannter Slug, falsches Token, nicht erlaubte Methode oder gesperrte Absenderadresse — bewusst nicht unterscheidbar |
| `429` | Ratenlimit der Instanz überschritten |

::: tip Die URL wird mit der Adresse gebaut, unter der die Admin-GUI gerade offen ist
Wer OBS über `http://localhost:8080` administriert, bekommt eine `localhost`-URL
zum Kopieren — und ein Aufruf von dort kommt als `127.0.0.1` an. Ist in der
Allowlist der Verknüpfung nur das LAN eingetragen (z. B. `10.38.0.0/16`), wird genau dieser
Testaufruf mit `404` abgewiesen, obwohl Slug und Token stimmen. Das Formular
weist darauf hin, sobald die Allowlist den gerade verwendeten Absender nicht
abdeckt; zum Testen entweder `127.0.0.1` ergänzen oder die GUI über die
LAN-Adresse öffnen.
:::

Unter der URL zeigt das Formular außerdem **Aufrufe**, **gesetzte Werte** und den **letzten
Aufruf** dieser Verknüpfung. Diese Zähler leben im laufenden Betrieb und beginnen nach einem
Neustart wieder bei null; die Werte selbst stehen wie immer im Monitor und in der Historie,
dort mit `WEBHOOK` als Quelle.

Abgewiesene Aufrufe erscheinen daneben mit **Grund und Absenderadresse** —
Ratenlimit, Adresse nicht in der Allowlist, unbekannter Slug, falsches Token
oder nicht erlaubte Methode. Weil die Antwort
nach außen bewusst ein nicht unterscheidbares `404` bleibt, ist diese Anzeige
der einzige Ort, an dem sich ein stiller Fehlschlag überhaupt erkennen lässt.
Beides steht im Formular einer Verknüpfung, unter deren Aufruf-URL: zuerst die Zähler
dieser Verknüpfung, dann — in einem eigenen Kasten — die Summe der abgewiesenen Aufrufe der ganzen Instanz. Sie
enthält auch die Aufrufe, die der Server keiner Verknüpfung zuordnen konnte (unbekannter Slug,
falsches Token), und das Ratenlimit, überschneidet sich also mit den Zählern der Verknüpfung.

**Token neu erzeugen** widerruft die bisherige URL sofort und gibt eine neue aus — z. B.
wenn ein Gerät ausgetauscht wird oder seine Konfiguration in falsche Hände geraten ist.
Andere Verknüpfungen und Integrationen bleiben davon unberührt.

::: warning Das Token steht in der URL — und damit in Logs
Beide URL-Varianten tragen das Token im Klartext, als `?token=…` oder als letztes
Pfadsegment. OBS selbst maskiert es im eigenen Zugriffsprotokoll (Journal bzw.
`docker logs`) zu `[redacted]`; Absenderadresse, Methode, Slug und Statuscode
bleiben für die Fehlersuche sichtbar. Alles **vor** OBS sieht die URL dagegen
unverändert und protokolliert sie oft mit: ein vorgeschalteter Reverse Proxy
(nginx, Caddy, Traefik), das aufrufende Gerät selbst und ein Log-Shipping, das
diese Logs einsammelt.

- Zugriff auf diese Logs und ihre Aufbewahrungsdauer passend absichern.
- Ist ein Token in einem Log oder einer Geräte-Konfiguration offengelegt worden,
  mit **Token neu erzeugen** ein neues ausstellen — die alte URL ist damit sofort
  ungültig.
:::

### Warum ein Token je Verknüpfung und kein API-Key

Ein API-Key darf jedes Objekt schreiben. In einem Gerät außen am Haus, dessen Konfiguration
oft im Klartext liegt, wäre das ein echtes Risiko — zumal Tokens in Geräte- und Proxy-Logs
landen. Das Webhook-Token berechtigt dagegen **genau dieses eine Objekt mit genau dieser
Wertabbildung**: ein kompromittiertes Gerät kann nur klingeln.

Aus demselben Grund lassen sich Webhook-Verknüpfungen **nicht** auf Objekte der Steuerklasse
`central_plant` legen — dieselbe Grenze, die auch der anonyme Schreibweg der Visu zieht. Wird
ein Objekt nachträglich so eingestuft, lehnt der Endpunkt den Aufruf mit `403` ab.

Das Anlegen und Rotieren einer Verknüpfung bleibt dagegen eine normale Konfigurationsänderung:
sie verlangt Schreibrechte (Rolle *operator*) auf der Adapter-Instanz und ist nur mit einem
Benutzer-Login möglich, nicht mit einem API-Key.

## HTTP-API: Geräte und Dienste über ein Profil anbinden {#adapters-http-api}

Der Adapter-Typ **HTTP_API** bindet eine HTTP-API an, ohne dass dafür ein eigener Adapter
nötig ist. Was die API kann, beschreibt ein **Profil**: wie sich OBS anmeldet, welche Anfragen
es gibt und wo in der Antwort der Wert steht. Typische Beispiele sind Strompreise (Tibber),
PV-Prognosen oder ein Gerät mit REST-Schnittstelle.

Eine Instanz besteht aus **Profil und Instanzdaten**. Das Profil lässt sich teilen und enthält
nie Zugangsdaten. Die Instanzdaten (Basis-URL, Token, Passwort) bleiben auf diesem Server.

### Instanz einrichten

| Feld | Bedeutung |
|---|---|
| **Basis-URL** | Ziel aller Anfragen, z. B. `https://api.tibber.com`. Darf einen Pfad-Präfix enthalten, aber keine Zugangsdaten, keine Query und kein Fragment. |
| **TLS-Zertifikat prüfen** | Nur für Geräte mit selbstsigniertem Zertifikat ausschalten. |
| **Profil** | Das Profil als JSON, eingefügt oder aus einer Datei geladen. Der Server prüft es beim Speichern. |
| **Instanzdaten** | Die Felder, die das Profil verlangt. Geheime Felder erscheinen als Passwortfeld. |

Jedes Ziel durchläuft dieselbe Prüfung wie der API-Client: Ein Gerät im lokalen Netz oder auf
`localhost` braucht einen Eintrag in der **URL Target Allowlist** unter *Einstellungen →
Sicherheit*.

### Aufbau eines Profils

```json
{
  "schema": 1,
  "name": "Tibber",
  "version": "1.0",
  "author": "Beispiel",
  "instance_fields": { "token": { "secret": true, "label": "API-Token" } },
  "auth": { "type": "bearer", "token": "${instance.token}" },
  "capabilities": {
    "price": {
      "kind": "poll",
      "label": "Strompreis aktuell",
      "request": {
        "method": "POST",
        "path": "/v1-beta/gql",
        "body": { "query": "{ viewer { homes { currentSubscription { priceInfo { current { total } } } } } }" }
      },
      "value": "data.viewer.homes[0].currentSubscription.priceInfo.current.total",
      "interval_s": 900,
      "data_type": "FLOAT",
      "unit": "CHF/kWh"
    }
  }
}
```

- **`instance_fields`**: Felder der Instanz, mit `type` (`string`, `integer`, `number`,
  `boolean`), `secret`, `required`, `default`, `label` und `description`. Ein geheimes Feld
  hat keinen Standardwert.
- **`auth`**: `none`, `basic` (Benutzer und Passwort), `bearer` (Token) oder `api_key` mit
  `location` `header`, `query` oder `path`. Ein Zugangsdatum muss auf ein geheimes Instanzfeld
  verweisen. Bei `path` trägt der Pfad den Schlüssel selbst, z. B.
  `"/${instance.key}/estimate"`.
- **`binding_fields`**: Parameter, die eine Verknüpfung setzt, z. B. eine Relaisnummer, auf
  Wunsch mit `options`.
- **`capabilities`**: Eine Fähigkeit ist entweder `poll` (lesen) oder `command` (schreiben).
  `request` enthält `method` (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`), `path`, `query`,
  `headers` und für `POST`, `PUT` und `PATCH` einen festen JSON-`body`. Header-Werte
  bestehen nur aus ASCII-Zeichen, auch nach dem Einsetzen der Platzhalter.
- **Nur bei `poll`**:
  - `value`: Pfad zum Wert, in derselben Schreibweise wie beim Baustein *JSON Extractor*, z. B.
    `items[0].price`. Leer bedeutet: die ganze Antwort.
  - `interval_s`: Abfrageintervall, mindestens 60 s.
  - `response`: `json` oder `text`.
  - `data_type`: `auto`, `BOOLEAN`, `INTEGER`, `FLOAT` oder `STRING`.
  - `unit`: Einheit des Werts.
  - `current_slot`: statt `value` der aktuelle Eintrag einer Zeitreihe, siehe unten.
- **`objects`**: Vorschläge für Objekte, siehe
  [Profile teilen und aktualisieren](#adapters-http-api-sharing).

**Platzhalter.** Dynamisch sind nur `${instance.<feld>}`, `${binding.<feld>}`, in einem
Befehl `${value}` (der geschriebene Wert) und in Wertpfaden und Query-Werten
`${date.today}` und `${date.tomorrow}` (das Datum in der Zeitzone aus *Einstellungen*, z. B.
`2026-12-25`). Platzhalter werden als Wert eingesetzt und nie
ausgewertet. Steht ein Platzhalter allein in einem JSON-String des Bodys, behält der Wert
seinen Typ: `{"on": "${value}"}` sendet `{"on": true}`.

**Was ein Profil nicht darf.** Ein Pfad beginnt mit `/` und hat weder Host noch Query,
`..`-Segmente oder `//`. Die Header `Host`, `Authorization` und die Transport-Header setzt
OBS selbst. Code, Ausdrücke oder nachgeladene Dateien gibt es nicht.

### Zeitreihen: der aktuelle Eintrag

Strompreis- und PV-Prognose-APIs antworten mit einer Zeitreihe. Der aktuelle Wert ist der
Eintrag, in dessen **Slot** die aktuelle Uhrzeit fällt. Dafür steht bei einer `poll`-Fähigkeit
statt `value` ein `current_slot`:

```json
"current_slot": {
  "series": "prices",
  "value": "feed_in[0].value",
  "slot": { "start": "start_timestamp", "end": "end_timestamp" }
}
```

- **`series`**: Pfad zur Liste oder zum Objekt der Einträge. Bis zu vier Pfade als Liste werden
  nacheinander gelesen, z. B. Tibbers `today` und `tomorrow`. Fehlt einer davon in der Antwort,
  zählen die übrigen; ein Fehler ist es erst, wenn keiner da ist.
- **`value`**: Pfad innerhalb des Eintrags. Leer bedeutet: der Eintrag selbst.
- **`slot`**, in einer von drei Formen:

| Form | Beispiel | Slot |
|---|---|---|
| `start` und `end` | BKW: `{"start": "start_timestamp", "end": "end_timestamp"}` | von Start bis Ende |
| `start` oder `end` mit `duration` oder `duration_field` | Tibber: `{"start": "startsAt", "duration": "PT1H"}`, Solcast: `{"end": "period_end", "duration_field": "period"}` | feste Dauer oder Dauer aus dem Eintrag, ab dem Start oder bis zum Ende |
| `keys` | forecast.solar: `{"keys": true}` bei `"series": "result.watts"` | die Schlüssel des Objekts sind die Zeiten, ein Slot reicht bis zum nächsten Schlüssel |

Zeiten dürfen ISO 8601 mit oder ohne Offset sein oder Epoch in Sekunden oder Millisekunden. Eine
Zeit ohne Offset gilt in der Zeitzone aus *Einstellungen*; nach einer Änderung dort die Instanz
neu starten. Eine Dauer ist ISO 8601 (`PT15M`, `PT1H`, `P1D`) oder eine Zahl von Sekunden. Der
Start gehört zum Slot, das Ende nicht. Beim letzten Schlüssel der Form `keys` beginnt kein Slot
mehr. Bei mehreren Objekten (z. B. `["today", "tomorrow"]`) zählt jedes für sich: Sein letzter
Schlüssel reicht nur dann bis zum ersten des nächsten Objekts, wenn die Lücke dazwischen höchstens
so gross ist wie sein eigener letzter Schritt. Eine grössere Lücke bleibt eine Lücke.

Zeigt `value` statt auf einen einzelnen Wert auf eine Liste oder ein Objekt, z. B.
`result.watts`, wird die ganze Zeitreihe als JSON geliefert. Dafür eignet sich ein Objekt vom
Typ `UNKNOWN`, oder `data_type` `STRING` für den JSON-Text.

### Verknüpfung anlegen

Am Objekt unter **Verknüpfungen** die HTTP-API-Instanz und eine **Fähigkeit** wählen. Die
Richtung ergibt sich aus der Fähigkeit: `poll` liest, `command` schreibt. Formel und
Wertzuordnung auf der Registerkarte *Transformation* wirken wie bei anderen Adaptern.

### Abfragen, Zwischenspeicher und Fehler

- Verknüpfungen auf dieselbe Fähigkeit mit denselben Parametern teilen sich **eine** Anfrage.
- Fragen mehrere Fähigkeiten zur selben Zeit dieselbe Anfrage ab, etwa mehrere Werte aus
  einer Statusdatei eines Geräts, schickt OBS sie nur **einmal** und liest alle Werte aus
  derselben Antwort.
- Eine Instanz schickt **eine Anfrage nach der anderen**, nie mehrere gleichzeitig. Kleine
  Geräte im lokalen Netz lehnen eine zweite Verbindung oft ab, solange die erste offen ist.
- Die letzte Antwort jeder Fähigkeit wird gespeichert und **übersteht einen Neustart**. Nach
  dem Start liefert OBS zuerst den gespeicherten Wert und fragt erst nach Ablauf des
  Intervalls neu ab. So verbraucht ein Neustart kein Kontingent der API.
- **Fehler**:
  - Nach einem Fehler wartet OBS 60 s, dann jeweils doppelt so lange, höchstens ein
    Intervall.
  - Bei `429` gilt `Retry-After`, mindestens ein Intervall. Die Wartezeit gilt auch dann
    weiter, wenn Verknüpfungen hinzukommen oder sich ändern.
  - Weiterleitungen werden nicht verfolgt.
  - Eine Antwort darf höchstens 1 MB groß sein.
- Scheitert ein erneuter Abruf, behält das Objekt seinen letzten Wert. Passt eine Antwort
  nicht zum Wertpfad oder Datentyp, wird der Wert als *bad* gemeldet. Das gilt auch für eine
  Zahl, die keine endliche Kommazahl ergibt, etwa `1e999` bei `FLOAT`; der nächste Abruf folgt
  wie gewohnt.
- **Zeitreihen** wertet OBS an jeder Slot-Grenze neu aus, und Wertpfade mit `${date.*}` um
  Mitternacht, beides ohne neue Anfrage. Neu abgefragt wird weiterhin nur nach dem Intervall.
- Nennt die Anfrage selbst ein Datum (`${date.*}` in `query`), gilt ihre Antwort für dieses
  Datum, auch wenn sie erst nach Mitternacht eintrifft, und bei jeder späteren Auswertung, etwa
  an einer Slot-Grenze oder nach einem Neustart.
- Liegt die aktuelle Zeit in keinem Slot, etwa weil die gespeicherte Antwort veraltet ist oder
  die Reihe eine Lücke hat, erfindet OBS keinen Wert: Das Objekt behält seinen letzten Wert,
  und der Status nennt die Fähigkeit mit „no current data“. Bei forecast.solar ist das nachts
  vor dem ersten Eintrag eines Tages der Fall.
- Der Status der Instanz nennt die betroffenen Fähigkeiten. Eine Fähigkeit bleibt dort, solange
  eine ihrer Anfragen scheitert, auch wenn dieselbe Fähigkeit mit anderen Parametern antwortet.
  Geheime Werte erscheinen weder dort noch im Log oder im Support-Paket.

## HTTP-API: Profile teilen und aktualisieren {#adapters-http-api-sharing}

Unter **Adapter** öffnet **Profil & Objekte** an einer HTTP-API-Instanz einen Dialog mit drei
Aufgaben: Objekte aus dem Profil anlegen, das Profil exportieren und ein anderes Profil
importieren.

### Objekte im Profil

Ein Profil kann unter `objects` fertige Objekte vorschlagen. Jedes nennt eine `capability`,
einen `name` und auf Wunsch `data_type`, `unit`, `tags`, `params` (die Werte der
`binding_fields`), `value_formula` und `value_map`. Beim Anlegen entsteht pro Objekt ein
Datenpunkt mit einer Verknüpfung auf die Fähigkeit; die Richtung ergibt sich aus der
Fähigkeit.

```json
{
  "schema": 1,
  "name": "Shelly Pro 2",
  "version": "1.0",
  "author": "Beispiel",
  "description": "Zwei Relais mit Leistungsmessung, lokale RPC-API ohne Passwort",
  "binding_fields": {
    "relay": { "type": "integer", "options": [0, 1], "default": 0, "label": "Kanal" }
  },
  "capabilities": {
    "power": {
      "kind": "poll",
      "label": "Leistung",
      "request": { "path": "/rpc/Switch.GetStatus", "query": { "id": "${binding.relay}" } },
      "value": "apower",
      "interval_s": 60,
      "data_type": "FLOAT",
      "unit": "W"
    },
    "switch": {
      "kind": "command",
      "label": "Schalten",
      "request": { "method": "POST", "path": "/rpc/Switch.Set", "body": { "id": "${binding.relay}", "on": "${value}" } }
    }
  },
  "objects": {
    "power_1": { "capability": "power", "name": "Leistung Kanal 1", "data_type": "FLOAT", "unit": "W", "params": { "relay": 0 }, "tags": ["energie"] },
    "power_2": { "capability": "power", "name": "Leistung Kanal 2", "data_type": "FLOAT", "unit": "W", "params": { "relay": 1 }, "tags": ["energie"] },
    "switch_1": { "capability": "switch", "name": "Relais Kanal 1", "data_type": "BOOLEAN", "params": { "relay": 0 } },
    "switch_2": { "capability": "switch", "name": "Relais Kanal 2", "data_type": "BOOLEAN", "params": { "relay": 1 } }
  }
}
```

- Beim **ersten** Anlegen sind alle Objekte vorgeschlagen.
- OBS merkt sich, welche Objekte schon angelegt wurden. Ein vorhandenes Objekt bleibt
  unberührt, auch wenn du es umbenannt, verschoben oder seine Verknüpfung deaktiviert hast.
  Als vorhanden gilt auch eine Verknüpfung, die du selbst auf dieselbe Fähigkeit mit denselben
  Parametern angelegt hast.
- Ein **gelöschtes** Objekt kommt nur zurück, wenn du *Gelöschte Objekte wiederherstellen*
  wählst. Wurde nur seine Verknüpfung gelöscht, bekommt der vorhandene Datenpunkt sie zurück;
  Logik und Visu, die ihn verwenden, laufen weiter.
- Wer an der Instanz die Rolle `operator` hat, darf Objekte anlegen, auch ohne Admin zu sein.

### Profil exportieren

**Profil exportieren** lädt `<name>-<version>.json` herunter. Die Datei enthält nur das
Profil: keine Basis-URL, keine Werte der Instanzfelder und keine Zugangsdaten. Der Export
bricht ab, wenn

- ein geheimer Wert der Instanz im Profil steht, z. B. ein Token in der Beschreibung oder fest
  in einem Pfad. Dann den Wert entfernen und über ein geheimes Instanzfeld einsetzen,
- die Basis-URL der Instanz im Profil steht oder
- das Profil keinen `author` hat.

Die Meldung nennt die Stelle im Profil, nie den Wert.

### Profil importieren und aktualisieren

**Profil importieren** liest eine JSON-Datei und zeigt vor jeder Änderung eine Vorschau. Das
dürfen nur Admins, denn das Profil bestimmt, was die Instanz sendet. Die Vorschau zeigt

- Name, Version und Autor, bei einem Update die bisherige Version,
- jede Fähigkeit mit Methode, Pfad, Query-Feldern und Intervall, markiert als *Neu*,
  *Geändert*, *Unverändert* oder *Entfällt*,
- Instanzfelder, die das neue Profil verlangt und die noch keinen Wert haben, oder deren
  gespeicherten Wert es nicht mehr annimmt (z. B. Text in einem Feld, das jetzt eine Zahl ist).
  Ein Feld mit Standardwert oder ein optionales Feld darf leer bleiben; es erhält dann den
  Standardwert des Profils bzw. keinen Wert,
- die Objekte des Profils und
- Verknüpfungen, die das neue Profil nicht mehr annimmt: ihre Fähigkeit entfällt, hat eine andere
  Richtung, oder ein Parameter ist nicht mehr erlaubt (z. B. ein Kanal, der aus den Optionen fällt).
  Ebenso Verknüpfungen, deren Ziel sich ändert, weil sie einen Parameter dem Standardwert überlassen
  und das neue Profil einen anderen Standard hat.

Ein Profil wird beim Import genauso streng geprüft wie beim Speichern der Instanz: Ein Pfad
mit Host, ein fest eingetragenes Zugangsdatum, ein Intervall unter 60 s, unbekannte Felder
oder ein zu großes Profil werden abgelehnt.

Beim **Update** einer Instanz bleiben Basis-URL und vorhandene Werte erhalten; Werte von
Feldern, die das neue Profil nicht mehr kennt, werden verworfen. Neue Objekte werden nur
angeboten, nicht automatisch angelegt, auch wenn aus dem bisherigen Profil noch kein Objekt
entstanden ist. Verknüpfungen, die das neue Profil nicht mehr annimmt, bleiben bestehen, liefern
aber nichts mehr. Das muss vor dem Übernehmen bestätigt werden; die Vorschau nennt bei jeder den
Grund. Fehlt die Fähigkeit, ist die Verknüpfung am Objekt danach mit **Fähigkeit fehlt** markiert. Nach dem Übernehmen startet eine
aktive Instanz neu.

## HTTP-API: Profil-Katalog und Testdaten {#adapters-http-api-catalog}

Profile schreiben Nutzer für Nutzer; das OBS-Team pflegt sie nicht selbst. Sie liegen im
Community-Repository
[open-bridge-project/openbridgeserver-profiles](https://github.com/open-bridge-project/openbridgeserver-profiles).
Ein eigenes Profil teilst du auf einem von drei Wegen:

1. als Datei weitergeben, die andere über **Profil importieren** übernehmen;
2. im Repository über das Formular **Profil einreichen** schicken, ohne Git-Kenntnisse; das
   Team macht daraus einen Pull Request;
3. selbst einen Pull Request im Repository öffnen.

### Profil aus dem Katalog übernehmen

**Aus Katalog** listet die Profile des Katalogs mit Suche nach Hersteller, Gerät oder Autor. Das
dürfen nur Admins. Den Button gibt es an zwei Stellen:

- **Beim Anlegen oder Bearbeiten einer Instanz**, neben **Datei laden**: **Vorschau** setzt das
  Profil ins Formular. Beim Speichern prüft OBS den Katalogeintrag noch einmal.
- **Im Dialog Profil & Objekte** einer bestehenden Instanz: **Vorschau** zeigt dieselbe Vorschau
  wie der Dateiimport, übernommen wird erst mit der Bestätigung. Das ist der Weg für Updates.

- OBS lädt den Katalog selbst, nicht der Browser, und nur, wenn jemand ihn öffnet. Im
  Hintergrund fragt OBS nie nach.
- Ein Profil wird nur übernommen, wenn seine Prüfsumme (SHA-256) zum Index des Katalogs passt.
  Danach gelten alle Prüfungen des Dateiimports.
- Ein Profil, dessen Schema-Version dieses OBS nicht kennt, ist als **Neuere OBS-Version nötig**
  markiert und lässt sich nicht übernehmen.
- Die Instanz merkt sich, aus welchem Katalogeintrag ihr Profil stammt. Gibt es dort eine
  neuere Version, steht beim Eintrag **Update verfügbar**. Aktualisiert wird nie von selbst;
  ein Update läuft über dieselbe Vorschau wie oben. **Lokal geändert** heißt, dass das Profil
  der Instanz seit der Übernahme bearbeitet wurde.

Unter **Einstellungen** schaltet ein Admin den Katalog ab, etwa für eine Installation ohne
Internet, oder stellt eine andere Index-URL ein, z. B. einen Fork oder einen internen Katalog.
Die URL muss mit `https://` beginnen. Der Dateiimport geht immer, auch mit abgeschaltetem
Katalog.

### Testdaten exportieren

Damit die Prüfung im Repository sieht, dass jedes Objekt seinen Wert findet, gehört zu einem
eingereichten Profil eine Datei `fixtures.json` mit aufgezeichneten Antworten des Geräts.
**Testdaten exportieren** erzeugt sie aus den letzten Antworten der Instanz und zeigt sie vor
dem Herunterladen an.

Die Antworten sind **beschnitten auf die Werte, die das Profil liest**. Alles andere fällt weg,
z. B. Seriennummer, IP-Adressen oder der WLAN-Name des Geräts. Wie beim Profil-Export bricht
der Export ab, wenn ein geheimer Wert der Instanz oder die Basis-URL darin steht. Für
Fähigkeiten, deren Antwort OBS noch nicht gespeichert hat, nennt die Vorschau den Namen; lass
die Instanz dann einmal abfragen und exportiere erneut. Das gilt auch für eine gespeicherte
Antwort auf eine frühere Fassung der Anfrage, etwa nachdem du Pfad, Query oder Body im Profil
geändert hast, und für einen Wertpfad, den die Instanz nicht mehr bilden kann, etwa weil das
optionale Feld darin leer ist.

Nutzt ein Wertpfad ein Instanzfeld wie `${instance.meter}`, steht dessen Wert unter `instance` in
den Testdaten, damit die Prüfung die Antworten genauso liest wie deine Instanz. Geheime Felder
kommen nie hinein. Die Datei darf höchstens 2 000 000 Bytes groß sein und höchstens 256
Antworten enthalten, eine je Fähigkeit und Parametersatz; wird sie größer, bricht der Export
mit der Größe oder der Zahl der Antworten ab.

Jede Antwort trägt unter `fetched_at` den Zeitpunkt, für den ihre Anfrage gestellt wurde. Hat
OBS sie zuletzt für einen anderen Zeitpunkt gelesen, steht dieser unter `evaluated_at`: Eine
Anfrage für den 25., kurz vor Mitternacht gestellt und danach beantwortet, liefert den Slot nach
Mitternacht, und eine gespeicherte Zeitreihe liefert an einem späteren Slot-Wechsel den nächsten
Slot ohne neue Anfrage. Die Prüfung liest die Antwort für dieselben beiden Zeitpunkte.

### Aufbau des Repositorys

```
profiles/<hersteller>/<gerät>/
    profile.json      # das exportierte Profil
    fixtures.json     # die exportierten Testdaten
    README.md         # Gerät, getestete Firmware, Hinweise
index.json            # erzeugt die CI, nie von Hand
```

Die CI prüft jedes Profil mit OBS selbst:

```bash
python -m obs.adapters.http_api.check profile.json --fixtures fixtures.json
```

Das prüft das Profil wie der Import und rechnet jedes Objekt gegen die Testdaten. Der
Exit-Code ist nicht 0, wenn etwas fehlschlägt; so lässt sich ein Profil auch vor dem
Einreichen lokal prüfen.

## MESSAGE: Pushover-Optionen {#adapters-message-pushover}

Ist in einer MESSAGE-Verknüpfung oder im Logikbaustein **Benachrichtigung** mindestens ein
Pushover-Ziel ausgewählt, erscheint der Abschnitt **Pushover-Optionen**. Die Optionen gelten
ausschliesslich für die Pushover-Ziele — Telegram, seven.io und andere Provider senden
unverändert. Leere Felder werden nicht an Pushover übertragen.

| Option | Wirkung |
|---|---|
| **Bild-URL** | OBS lädt das Bild und hängt es als Anhang an (ein Bild, max. 5 MB, JPEG/PNG/GIF/WebP). |
| **URL**, **URL-Titel** | Zusätzliche anklickbare URL mit eigenem Titel. Ein URL-Titel ohne URL ist ungültig; ergibt eine Vorlage zur Laufzeit eine leere URL, wird die Nachricht ohne Link gesendet. |
| **Priorität** | `-2` sehr niedrig bis `2` Notfall. **Standard** entspricht der normalen Priorität `0`. |
| **Retry**, **Expire** | Nur bei Priorität `2`, dann Pflicht: Retry mindestens 30 Sekunden, Expire höchstens 10800 Sekunden. |
| **Sound** | Überschreibt den Standard-Sound des Ziels. Auswahl der Pushover-Sounds oder freier Name eines eigenen Sounds. |
| **Formatierung** | Nur Text, HTML oder Monospace — immer nur eine davon. Bei HTML ist die Vorlage HTML; eingesetzte Werte werden für Pushover HTML-maskiert. |
| **TTL** | Gültigkeitsdauer in Sekunden; danach löscht Pushover die Nachricht (bei Priorität `2` ignoriert). |
| **Zeitstempel** | Abweichender Zeitpunkt der Nachricht als Unix-Zeit in Sekunden. |

In einer Verknüpfung unterstützen Bild-URL, URL und URL-Titel dieselben Platzhalter wie die
Nachrichtenvorlage (`###DP###`, `###DPN###`, `###DPU###`, `###DPI###`, `###TS###`,
`###DATE###`, `###TIME###`). In Bild-URL und URL kodiert OBS Zeichen, die eine URL nicht direkt enthalten kann (Leerzeichen, `+`, Umlaute …); URL-Trennzeichen wie `/`, `?`, `&` und `#` bleiben erhalten, damit ein Objekt auch eine vollständige URL liefern kann. Werte mit `&` oder `#` gehören daher nicht in einen Query-Parameter. Im Logikbaustein überschreiben die verbundenen Eingänge **URL**,
**URL-Titel** und **Bild-URL** die statischen Werte.

### Bildquellen und URL Target Allowlist

- **Externe Bildquellen** müssen HTTPS verwenden, z. B. `https://camera.example/snapshot.jpg`.
- **Interne Kameras** in privaten Adressbereichen dürfen HTTP oder HTTPS verwenden, müssen aber
  unter *Einstellungen → Sicherheit* in der **URL Target Allowlist** freigegeben sein — als
  IP-Adresse oder Netz, z. B. `192.168.1.50/32` für `http://192.168.1.50/snapshot.jpg`. Bei
  einem Hostnamen zählt die aufgelöste IP-Adresse; ein Eintrag nur mit dem Hostnamen genügt nicht.
- Zugangsdaten in der Bild-URL (`http://benutzer:passwort@…`) werden erst gesendet, wenn die Kamera danach fragt — per Digest, wenn sie es anbietet, sonst per Basic.
- Die Freigabe hebt nur die Sperre des Ziels auf. OBS verbindet sich weiterhin ausschliesslich
  mit der geprüften IP-Adresse (Schutz vor DNS-Rebinding), prüft jede Weiterleitung erneut,
  kontrolliert Content-Type, Bildinhalt und Grösse und bricht nach festen Zeitlimits ab.

Kann das Bild nicht sicher geladen werden, gilt der Versand an dieses Ziel als fehlgeschlagen:
Die Nachricht wird nicht ohne Bild versendet, der Fehler erscheint im Log, im Adapterstatus und
am Logikbaustein, und dessen Ausgang **Gesendet** wird nicht ausgelöst. Zugangsdaten aus der
Bild-URL, API-Token und User-Key erscheinen dabei nie in Fehlermeldungen.

## Modbus TCP: TLS {#adapters-modbus-tls}

Eine MODBUS_TCP-Instanz kann sich verschlüsselt verbinden, wenn das Gerät gesichertes
Modbus voraussetzt. Bestehende Instanzen bleiben unverschlüsselt, bis **TLS verwenden**
aktiviert wird.

- **Framing:** OBS spricht Modbus/TCP Security — der normale MBAP-Header (wie bei Modbus TCP)
  innerhalb einer TLS-Verbindung. Geräte oder TLS-Gateways (z. B. stunnel vor einem
  Modbus-TCP-Gerät), die genau das erwarten, funktionieren. RTU- oder ASCII-Framing
  innerhalb von TLS wird nicht unterstützt.
- **Port:** Beim Einschalten von TLS schlägt das Formular Port **802** vor (Standard für
  Modbus/TCP Security); ein eigener Port bleibt erhalten.
- **Serverzertifikat prüfen** (Standard: an) prüft Zertifikatskette, Gültigkeit und Hostname.
  Der Hostname wird gegen das Feld **Host** geprüft — bei einer IP-Adresse muss das Zertifikat
  diese IP als Subject Alternative Name enthalten. Mit einer **CA-Datei** vertraut OBS nur
  dieser CA, sonst dem Zertifikatsspeicher des Systems.
- **Prüfung deaktiviert:** Die Verbindung ist weiterhin verschlüsselt, die Identität des
  Servers wird jedoch nicht geprüft. Selbstsignierte oder abgelaufene Zertifikate und
  abweichende Hostnamen werden dann akzeptiert — ein Angreifer im Netz könnte sich als Gerät
  ausgeben. Nur verwenden, wenn keine CA hinterlegt werden kann.
- **Clientzertifikat (mTLS):** Optional Clientzertifikat und privaten Schlüssel (PEM)
  angeben; verschlüsselte Schlüssel brauchen das Passwort. Das Clientzertifikat wird auch
  bei deaktivierter Serverprüfung gesendet.

**Zertifikatsdateien** werden als Pfad auf dem OBS-Host angegeben und müssen für den
OBS-Prozess lesbar sein. Bei Docker und im LXC-Container empfiehlt sich `/data/certs/`
(liegt im Daten-Volume und übersteht Updates). Bei Docker lässt sich ein Host-Verzeichnis
auch zusätzlich einbinden, z. B. in `docker-compose.yml` unter `obs` → `volumes`:
`- ./certs:/certs:ro` und dann `/certs/ca.pem` als CA-Datei eintragen.

Beispielkonfiguration:

```json
{
  "host": "plc.example.lan",
  "port": 802,
  "tls": true,
  "tls_verify": true,
  "tls_ca_file": "/data/certs/ca.pem",
  "tls_client_cert_file": "/data/certs/obs-client.pem",
  "tls_client_key_file": "/data/certs/obs-client.key"
}
```

Schlägt der TLS-Aufbau fehl, zeigt der Adapterstatus den Grund, z. B. *TLS-Zertifikat von
…:802 abgelehnt: certificate has expired* oder *… Hostname mismatch*; unlesbare Dateien oder
ein falsches Schlüsselpasswort erscheinen als *TLS-Konfiguration ungültig*. OBS fällt nie auf
unverschlüsseltes Modbus TCP zurück. Wiederverbindungen nutzen erneut TLS mit denselben
Einstellungen. Schlüsselinhalte und das Schlüsselpasswort erscheinen nicht im Log.

Einschränkung bei mTLS: Lehnt ein Server mit TLS 1.3 das Clientzertifikat ab (fehlend, falsch
oder von einer unbekannten CA), erfährt OBS das erst nach dem Verbindungsaufbau und ohne Grund.
Der Status wechselt dann zwischen *Verbunden* und einem allgemeinen Verbindungsfehler, die Werte
haben Qualität *bad*. In diesem Fall Clientzertifikat, Schlüssel und die beim Server hinterlegte
CA prüfen. Der Knopf **Verbindung testen** zeigt die übrigen TLS-Fehler mit Ursache an. Lehnt der
Server das Clientzertifikat ab, meldet der Test *TLS-Verbindung aufgebaut, aber keine
Modbus-Antwort*.

## Modbus TCP: Verbindungstest und Unit-ID-Suche {#adapters-modbus-unit-check}

**Verbindung testen** prüft bei Modbus TCP mit reinen Leseanfragen, ob der Server wirklich auf
Modbus antwortet. Welche Unit-ID gefragt wird:

- **Unit-ID für den Test** ausgefüllt: nur diese Unit-ID.
- Feld leer, mit TLS: alle Unit-IDs der aktiven Verknüpfungen dieser Instanz, je eine Anfrage. Der
  Test liest das Register einer lesenden Verknüpfung, sonst Holding-Register 0. Ohne aktive
  Verknüpfung fragt er Unit-ID 1.
- Feld leer, ohne TLS: nur der Verbindungsaufbau wird geprüft.

Das Ergebnis nennt die Unit-IDs getrennt:

- **Antwort** — das Gerät hat geantwortet. Auch eine Modbus-Fehlerantwort zählt, etwa weil es das
  Register nicht gibt.
- **Gateway antwortet, Zielgerät nicht erreichbar** — das Gateway meldet, dass das Gerät hinter ihm
  nicht antwortet (Modbus-Fehler 10 oder 11). Die Verbindung zum Gateway funktioniert; Unit-ID,
  Verkabelung und Busparameter des Geräts prüfen.
- **Keine Antwort** — innerhalb des eingestellten Timeouts kam nichts zurück.
- **Nicht geprüft** — der Test endet nach rund 30 Sekunden oder wenn der Server die Verbindung
  schliesst.

Der Test gilt als erfolgreich, sobald das Gerät, eines von mehreren Geräten oder das Gateway
antwortet.

**Unit-ID suchen** fragt am eingetragenen Host und Port die Unit-IDs 1 bis 247 nacheinander ab:
eine Leseanfrage pro Unit-ID, höchstens 0,5 Sekunden Wartezeit, keine Wiederholung. Das dauert bis
zu etwa zwei Minuten und lässt sich jederzeit abbrechen. Ein Klick auf eine gefundene Unit-ID
übernimmt sie für den Test. Langsame Geräte kann die Suche übersehen: dann die Unit-ID von Hand
eintragen, der Test wartet den vollen Timeout ab. Die Suche belastet den Bus; laufende Abfragen
anderer Verknüpfungen können sich solange verzögern.

## Modbus: Textregister {#adapters-modbus-string}

Manche Geräte legen Texte wie Modellbezeichnung, Seriennummer oder Firmwareversion in
mehreren aufeinanderfolgenden 16-Bit-Registern ab. Das Datenformat **Text (ASCII)** liest
einen solchen Block in ein Objekt vom Typ **STRING**. Es gilt für Modbus TCP und RTU gleich.

- **Objekt und Richtung** — Das Format steht nur für Objekte vom Typ STRING zur Auswahl und
  nur mit Richtung **Lesen (von Adapter)** (SOURCE). OBS schreibt keine Texte auf ein Gerät.
- **Registertyp** — Holding- oder Input-Register. Coils und Discrete Inputs enthalten
  keinen Text.
- **Anz. Register** — Größe des Textblocks, 1 bis 125 Register. Jedes Register enthält
  zwei Zeichen, für 20 Zeichen also 10 Register. Der Block wird ab der Startadresse in einer
  einzigen Anfrage gelesen und muss vollständig im Adressbereich 0–65535 liegen.
- **Byte-Reihenfolge** — Reihenfolge der beiden Zeichen in einem Register. Bei **Big
  Endian** ist das höherwertige Byte das erste Zeichen: `0x5348` ergibt `SH`. **Little
  Endian** vertauscht die beiden Zeichen jedes Registers.
- **Word-Reihenfolge** — Reihenfolge, in der die Register zum Text zusammengesetzt werden:
  **Aufsteigende Adressen** (Standard) oder **Absteigende Adressen**.
- **Zeichensatz** — druckbares ASCII (0x20–0x7E). Leerzeichen und führende Nullen im Text
  bleiben erhalten.
- **Ende des Texts** — Der Text endet am ersten NUL-Byte (0x00). Damit funktionieren sowohl
  NUL-terminierte als auch mit NUL aufgefüllte Texte. Ohne NUL füllt der Text den ganzen
  Block.
- **Skalierung** — wirkt nur auf Zahlen und ist bei Text ausgeblendet.

Beispiel: Die Register `0x5348 0x3230 0x5400` ergeben mit Big Endian und aufsteigenden
Adressen den Text `SH20T`.

Liefert das Gerät weniger Register als angefordert oder steht im Text ein Byte außerhalb
von druckbarem ASCII, gilt der Lesevorgang als fehlgeschlagen: Das Objekt erhält die
Qualität **Schlecht**. Erscheinen dabei Zeichen vertauscht, passt meist die
Byte-Reihenfolge nicht.

## Zeitschaltuhr {#adapters-zeitschaltuhr}

Die Zeitschaltuhr ist eine reine **Quelle**: sie schreibt zu definierten Zeitpunkten in
Objekte, liest aber nie aus ihnen. Eine Verknüpfung ist dabei genau **ein Schaltpunkt** —
für mehrere Schaltzeiten am selben Objekt legt man mehrere Verknüpfungen an.

| Schaltuhr-Typ | Schaltet |
|---|---|
| Tagesschaltuhr | täglich bzw. an ausgewählten Wochentagen |
| Jahresschaltuhr | in ausgewählten Monaten (keine Auswahl = alle), wahlweise an einem festen Tag im Monat |
| Feiertagsschaltuhr | an ausgewählten Feiertagen (keine Auswahl = alle Feiertage) |
| Metadaten | kein Schaltpunkt — publiziert den Feiertags- bzw. Ferienstatus automatisch |

Der Schaltzeitpunkt ist entweder eine feste Uhrzeit oder an den Sonnenstand gekoppelt
(Sonnenaufgang, Sonnenuntergang, Sonnenhöchststand oder ein Sonnenhöhenwinkel), jeweils mit
einem Offset in Minuten. Zusätzlich kann ein Schaltpunkt getaktet wiederholen — stündlich
zur angegebenen Minute oder minütlich. Feiertage und Ferien lassen sich pro Schaltpunkt
ignorieren, überspringen, exklusiv schalten oder wie ein Sonntag behandeln.

### Schalt-Wert {#adapters-zeitschaltuhr-value}

Der **Schalt-Wert** wird gegen den Typ des verknüpften Objekts ausgewertet — eine
Zeitschaltuhr bedient damit jeden Objekttyp, nicht nur Ein/Aus:

| Objekttyp | Eingabefeld | Akzeptierte Werte |
|---|---|---|
| Ja/Nein | Ein/Aus-Auswahl | `1`/`0`, `true`/`false`, `on`/`off`, `ein`/`aus` |
| Ganzzahl | Zahlenfeld | Ganzzahl, z. B. `50` |
| Dezimalzahl | Zahlenfeld mit Einheit | Dezimalzahl, z. B. `21.5` |
| Text | Textfeld | wörtlich übernommen — auch `1`, `0`, `on` oder `ein` |
| Datum | Datumsauswahl | ISO 8601, z. B. `2026-12-24` |
| Uhrzeit | Zeitauswahl | ISO 8601, z. B. `08:00:00` |
| Zeitstempel | Datum-/Zeitauswahl | ISO 8601, z. B. `2026-12-24T08:00:00` |
| unbekannt | Textfeld | Heuristik: Ja/Nein-Literal → Ganzzahl → Dezimalzahl → Text |

Das Eingabefeld richtet sich also nach dem Objekt: ein Rollladen-Objekt vom Typ Dezimalzahl
bekommt ein Zahlenfeld mit seiner Einheit, ein Ja/Nein-Objekt eine Ein/Aus-Auswahl.

Passt der Wert nicht zum Objekttyp, erscheint der Fehler direkt unter dem Feld und **das
Speichern wird abgelehnt**. Der Fehler fällt damit beim Anlegen auf statt erst Stunden
später beim Schalten. Lässt sich ein bereits gespeicherter Wert zur Schaltzeit dennoch nicht
umwandeln — etwa weil der Objekttyp nachträglich geändert wurde —, protokolliert OBS eine
Warnung, hinterlegt am Objekt die Diagnose `type_mismatch` und überspringt den Schaltvorgang.

Metadaten-Verknüpfungen haben keinen Schalt-Wert: sie publizieren den Feiertags- bzw.
Ferienstatus selbst.
