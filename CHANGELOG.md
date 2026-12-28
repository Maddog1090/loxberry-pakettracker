# Changelog

Alle nennenswerten Änderungen am Plugin. Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/), Versionen nach [Semantic Versioning](https://semver.org/lang/de/) (Details: [docs/RELEASE_LOXBERRY.md](docs/RELEASE_LOXBERRY.md#versionsschema)).

> Die Versionen bis einschließlich 0.2.2 entstanden am 2026-10-02 während der Entwicklung und wurden nicht öffentlich veröffentlicht. Die Datumsangaben sind die Build-Daten. 0.2.2 ist die erste zur Veröffentlichung vorgesehene Version.

## [1.1.1] – 2026-12-28

Danke an elixier (Meldungen und Vorschläge) und stefan01220 (Analyse und Lösung zu „Abgeholt“).

### Behoben
- **Amazon an DHL-Packstation:** Die Mail „Abgeholt: …“ setzte die Sendung auf *Angekündigt* zurück; jetzt *Zugestellt* (#2).
- **UPS-Versandbenachrichtigung als „Zugestellt“:** Sätze wie „Pakete, die an Ihre Adresse zugestellt werden“ gelten nicht mehr als Zustellung (alle Paketdienste). „Wird heute zwischen 10 und 12 Uhr zugestellt“ wird als *In Zustellung* erkannt (#4).
- **UPS-Termine** im Format `TT/MM/JJJJ` samt Zeitfenster werden aus deutschen Mails übernommen, auch nach einer Verschiebung („Neuer Termin für Zustellung“) (#4).
- Mails mit sehr langen Textzeilen konnten die Auswertung stark verzögern.

### Hinzugefügt
- Amazon: Einstellung *Nur DHL anzeigen, wenn das Paket an einer DHL-Packstation liegt* gegen doppelte Einträge (Standard: aus) (#3).
- UPS: Versender als Beschreibung (deutsche Mails, neue Sendungen) (#2); ein Zeitfenster für den Tag der Mail gilt als *In Zustellung* (#4).
- DHL: „DHL-Packstation 191“ statt „Ihre Sendung ist abholbereit“ als Beschreibung (#4).
- Allgemein: Einstellung *Unbestätigte Termine als voraussichtlich kennzeichnen* – `eta_text` lautet dann „kommt vorauss. heute“ (Standard: aus) (#4).

## [1.1.0] – 2026-10-07

### Hinzugefügt
- **DHL ohne Konto und ohne API-Key:** öffentliche Sendungsverfolgung von dhl.de (dieselbe JSON-Abfrage wie im Browser, nur die Sendungsnummer wird übertragen). Manuell eingetragene DHL-Nummern werden damit im normalen Abfragezyklus automatisch aktualisiert – Status, Statustext, Zeitpunkt, Sendungsverlauf mit Ort, zugestellt/in Zustellung/abholbereit/Rücksendung sowie Zustelltag und -zeitfenster, soweit DHL sie öffentlich anzeigt. Neue Einstellung *Öffentliche Sendungsverfolgung von dhl.de* (Standard: an) und Schnittstelle *Öffentliche Sendungsverfolgung* in *DHL-Schnittstelle*.
- DHL-Live-Tracking (Zustellstopps, Live-Zeitfenster) gibt DHL nur nach einer PLZ-Prüfung im Browser frei, die automatisierte Abfragen ablehnt. Das Plugin umgeht diese Prüfung nicht und zeigt „Live-Daten erfordern zusätzliche Verifikation.“ Liefert DHL Live-Daten in der öffentlichen Antwort mit, werden sie übernommen.
- Optionale **Empfänger-PLZ je Sendung** (Sendungen → Sendung hinzufügen) – nur für die offiziellen DHL-APIs mit API-Key, nie angezeigt, geloggt oder in state.json/MQTT/REST ausgegeben.
- Neue **optionale** Slot-Felder (MQTT/REST, bestehende unverändert): `live_tracking`, `remaining_stops`, `last_update`, `last_checked`, `tracking_error`; je Sendung zusätzlich `last_location`.
- Fehlerarten je Sendung (`tracking_error`): `tracking_not_found`, `temporary_provider_error`, `provider_unreachable`, `parsing_error`, `verification_required`, `live_tracking_unavailable`, `rate_limited`. Der letzte gültige Status bleibt bei jedem Fehler erhalten.
- Weboberfläche: Live-Tracking-Hinweis, Zustellstopps (falls vorhanden), letztes Ereignis mit Ort, letzte Aktualisierung und Abfragefehler je Sendung.
- Öffentliche DHL-Abfrage mit angepassten Abständen: angekündigt höchstens alle 3 Stunden, in Zustellung alle 15 Minuten, zugestellt nicht mehr; Pause nach Ablehnung (2 h) bzw. Rate-Limit (30 min). Log-Zeilen `[PAKETTRACKER][DHL]` mit gekürzter Sendungsnummer.

### Geändert
- DHL-Schnittstelle *Automatisch*: Parcel DE (API-Key + Secret) → Unified (API-Key) → öffentliche Sendungsverfolgung. Mit API-Key bleibt die offizielle Logik unverändert die erste Wahl; lehnt DHL den Key ab, wird die offizielle Schnittstelle 6 Stunden pausiert und die Sendung öffentlich abgefragt.
- DHL ohne API-Key gilt nicht mehr als „nur E-Mail“/„keine Quelle“, sondern als Live-Quelle.

### Behoben
- **Amazon-/Mail-Datumslogik:** Eine „Versendet“-Mail mit dem Hinweis „…sobald Ihr Paket in Zustellung ist“ wurde als *In Zustellung* geführt. Sätze über einen künftigen Zustand („sobald“, „wenn“, „wird morgen zugestellt“) bestimmen den Status nicht mehr; „versendet“ wird als *Unterwegs* erkannt.
- Ein ausdrückliches Datum („Mittwoch, 7. Oktober“) hat Vorrang vor „heute“ im selben Text – eine abendliche Mail für den Folgetag erscheint nicht mehr als „kommt heute“.
- „Ihr Paket wird morgen zugestellt“ wurde als *Zugestellt* erkannt; jetzt *Unterwegs* mit Termin morgen.
- „In Zustellung“ ohne Datum setzt keinen Termin „heute“ mehr und überschreibt keinen bekannten zukünftigen Termin. „heute/morgen“ wird wie bisher sofort anhand des Mailzeitpunkts (Europe/Berlin) in ein festes Datum umgerechnet.

### Hinweis
- **DPD unverändert:** Automatisches DPD-Webtracking ist nicht Bestandteil dieser Version – die öffentliche DPD-Sendungsverfolgung verlangt für Details eine PLZ-Prüfung mit CAPTCHA. DPD-Sendungen werden weiterhin über die Benachrichtigungsmails aktualisiert.
- Die öffentliche DHL-Abfrage ist nicht offiziell dokumentiert und kann sich ändern; das Plugin meldet dann einen Auswertungsfehler und behält den letzten Stand.

## [1.0.2] – 2026-10-03

### Hinzugefügt
- DHL: optionale Anbindung von **Parcel DE Tracking (Post & Parcel Germany)**, der offiziellen DHL-Paket-Deutschland-Sendungsverfolgung – „public“-Abfrage `get-status-for-public-user` mit XML-Request/-Antwort, API-Key + API-Secret als Basic Auth, optional Benutzerkennung/Passwort (falls von DHL vergeben) und Empfänger-PLZ. Statuszuordnung über DHL-Zustell-/Rücksende-Flag, ICE-Ereigniscodes (Codeliste 05/2026), Statustext und Standard-Ereigniscode; Sendungsverlauf mit Ort, Zustelltag/-zeitfenster soweit DHL sie liefert. XML wird sicher verarbeitet (keine DTD/Entities).
- Neue DHL-Einstellungen: *DHL-Schnittstelle* (Automatisch / Parcel DE Tracking / Shipment Tracking – Unified), *API-Secret*, *Tracking-Benutzerkennung*, *Tracking-Passwort* – alle Zugangsdaten in `credentials.json`.
- Automatik: Parcel DE, sobald ein API-Secret hinterlegt ist, sonst Unified. Lehnt DHL den Parcel-DE-Zugang ab, wird Parcel DE 6 Stunden pausiert und die Abfrage einmal über Unified gestellt; sonst keine Doppelabfragen.
- Anbieter-Seite: welche DHL-Schnittstelle aktiv ist („Parcel DE Tracking aktiv“ / „Shipment Tracking – Unified aktiv“ erst nach erfolgreicher Antwort), fehlende Angaben, Parcel-DE-Fehler und Pause.
- DHL-Verbindungstest prüft jede konfigurierte Schnittstelle einzeln (✓/✗ je Schritt) und nutzt dafür eine aktive eigene DHL-Sendung, falls vorhanden.
- Auswahlfelder der Einstellungen zeigen verständliche Bezeichnungen (de/en).

### Geändert
- HTTP 401/403 von DHL: Die Meldung nennt die möglichen Ursachen (Key/Secret, Freigabe der App für die gewählte Schnittstelle, Produktions- statt Sandbox-Key), ohne eine bestimmte zu behaupten – das DHL-Gateway unterscheidet sie nicht.
- Feld „API-Key (Shipment Tracking – Unified)“ heißt jetzt „API-Key (DHL Developer App)“; der gespeicherte Key bleibt erhalten. Bestehende Installationen fragen unverändert Unified ab.

### Hinweis
- Laut DHL schaltet DHL die produktive Nutzung von Parcel DE Tracking frei; je nach Abschnitt der Dokumentation sind zusätzlich Benutzerkennung und Passwort von DHL nötig. Getestet ist die Anbindung gegen nachgebildete DHL-Antworten, nicht gegen einen freigeschalteten Produktivzugang.

## [1.0.1] – 2026-10-03

### Behoben
- Veraltete Liefertermine: „kommt heute“ aus einer alten Mail wurde dauerhaft übernommen (z.B. Amazon-Sendung mit Termin 01.10. am 03.10. noch „In Zustellung – kommt heute“). Relative Angaben (heute/morgen/übermorgen) in Statustexten werden jetzt bei jedem Lauf bezogen auf den Tag der Statusinformation neu berechnet; liegt der gemeinte Tag in der Vergangenheit, entfällt die Angabe. Gespeichert wird weiterhin der Originaltext (`status_text_raw` in state.json).
- Eine später eingegangene Mailprognose konnte den Status einer live abgefragten Sendung überschreiben und blockierte danach alle weiteren API-Ergebnisse (deren Ereigniszeit älter war). Das Ergebnis einer Live-Abfrage hat jetzt immer Vorrang; Mails ergänzen bei aktuellem Live-Tracking (letzte erfolgreiche Abfrage höchstens 48 h alt) nur noch Beschreibung, Referenz und Herkunft.
- Tagesvergleiche (heute, zugestellt heute, Mail-Bezugstag, Zustellzeitfenster, Tageskontingent) rechnen ausdrücklich in Europe/Berlin statt in der Systemzeitzone.

### Hinzugefügt
- **Abgelaufene Sendungen (stale):** Termin verstrichen, seitdem keine neue Statusinformation und kein aktuelles Live-Tracking → die Sendung gilt nicht mehr als aktiv. Sie erscheint nicht mehr in den Slots (MQTT/REST), in `summary/active`, den Status-Zählern, `arriving_today`, `next_eta` und `provider/<id>/active`, bleibt aber bis `max_age_days` gespeichert und in der Oberfläche unter *Sendungen → Abgelaufene Sendungen* sichtbar. Abholbereite Sendungen laufen nicht ab. Neue Mail oder Live-Status → wieder aktiv.
- Neue Felder (zusätzlich, bestehende unverändert): `slot/<n>/eta_text` und `eta_text` je Sendung („kommt heute“, „kommt morgen“, „kommt am Fr 09.10.“, bei verspäteten Live-Sendungen „verspätet – ursprünglicher Termin 01.10.“), `summary/stale`, je Sendung `stale` und `live_checked`, je Anbieter `live`, `live_last_success`, `live_error`.
- Anbieter-Seite: Abschnitt **Live-Abfrage** je Paketdienst (aktiv/inaktiv, letzte erfolgreiche Abfrage, Fehler, Hinweis bei fehlenden Zugangsdaten).
- DHL: Zustellversuch/nicht angetroffen → Problem, Packstation/Filiale zur Abholung → abholbereit, Rücksendung → Rücksendung (aus dem Statustext der Unified API).
- Neues Plugin-Symbol.
- Tests für Datums-/Stale-Logik, Zeitzone und Tageswechsel (Sommer-/Winterzeit), DHL ohne IMAP, Fehlerfälle und das Leeren von MQTT-Slots.

### Geändert
- Datenquelle je Anbieter zeigt die tatsächlich genutzte Quelle: DHL mit API-Key und ausgeschaltetem E-Mail-Eingang → „API“ (vorher immer „API + E-Mail“); ohne Zugangsdaten und ohne E-Mail → „keine“.
- `summary/next_eta` berücksichtigt nur Termine ab heute.
- Hinweis bei fehlendem API-Key lautet „keine Live-Abfrage (nur E-Mail, falls eingerichtet)“.

## [1.0.0] – 2026-10-02

Erste stabile Version: MQTT-Topics, Status-Codes 0–7 und REST-Felder gelten ab jetzt als feste Schnittstelle.

### Hinzugefügt
- Hermes: optionale **Live-Abfrage** über die Sendungsverfolgung von myhermes.de (Einstellungen → Hermes → *Live-Abfrage über myhermes.de*, standardmäßig aus). Liefert Status, Originaltext, Verlauf und Zustellzeitfenster auch ohne Benachrichtigungsmail – z.B. für manuell eingetragene Nummern. Ohne Zugangsdaten; die Schnittstelle ist öffentlich, aber nicht offiziell dokumentiert. Drosselung wie bei DHL/UPS (Mindestabstand je Sendung, Tageslimit), Verbindungstest.
- Neues Feld **Zustellzeitfenster** `eta_window` (z.B. `10:00–14:00`, Ortszeit): in Sendungsliste, Slots, MQTT (`slot/<n>/eta_window`) und REST. Befüllt von Hermes (Live), DHL (`estimatedDeliveryTimeFrame`) und UPS (`deliveryTime`).
- Sendungsliste: Originaltext des Paketdienstes direkt unter dem Status und aufklappbarer Sendungsverlauf.

### Geändert
- Termine werden in der Oberfläche als TT.MM.JJJJ angezeigt (MQTT/REST unverändert JJJJ-MM-TT).
- Zustand je Anbieter: Die Datenquelle berücksichtigt, ob eine optionale Live-Abfrage eingeschaltet ist.

## [0.2.3] – 2026-10-02

### Hinzugefügt
- REST-API: Einzelwert-Abfragen für Loxone, z.B. `api.php?q=summary&field=active&format=text` oder `api.php?q=slot&n=1&field=description&format=text`. Die Antwort ist genau der Wert als UTF-8-Klartext (ohne Feldnamen, JSON oder HTML, ohne Leerzeichen am Rand, HTML-Entities aufgelöst). Leere Slots liefern `0` bzw. einen leeren Text. Mit JSON-Format: `{"q":…,"field":…,"value":…}`
- Hilfe: Abschnitt „Loxone per HTTP/REST“ mit fertigen Adressen (aktuelle LoxBerry-Adresse, Token nur bei aktivem Token-Schutz) und Tabelle der empfohlenen Loxone-Eingänge
- Tests für die REST-API gegen den PHP-Webserver und für die Hilfe-Seite

### Geändert
- REST-API: Ist die Schnittstelle ausgeschaltet, kommt **403** statt 404. Unbekanntes Feld oder ungültiger Slot bei `field=…` → 400. Nur GET/HEAD erlaubt (405).
- REST-API: `api.php` sendet nie PHP-Warnungen oder HTML-Fehlerseiten; Parameter als Array (`q[]=…`) werden abgefangen. Die bisherige Zeilenausgabe (`format=text`) bereinigt Werte genauso.
- Einstellungen → REST-Beispiele: Token nur bei aktivem Token-Schutz, zusätzliche Einzelwert-Beispiele. Die Adressen nutzen die IP-Adresse des LoxBerry, wenn die Oberfläche über einen Hostnamen geöffnet wurde.

## [0.2.2] – 2026-10-02

### Hinzugefügt
- Automatische Updates über GitHub Releases: `plugin.cfg` enthält `RELEASECFG`, `PRERELEASECFG` und `WEBSITE`; `release.cfg`/`prerelease.cfg` werden beim Build erzeugt
- `LICENSE` (MIT), `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `docs/RELEASE_LOXBERRY.md`
- Build (`tools/build_release.py`) prüft zusätzlich Changelog-Eintrag, Auto-Update-URLs sowie das Paket auf private IP-Adressen, lokale Pfade und fest gesetzte Geheimnisse; erzeugt eine `.sha256`-Datei

### Geändert
- Dokumentation: Leere MQTT-Werte (z.B. `provider/<id>/error` ohne Fehler) werden nach MQTT-Standard nicht im Broker gespeichert – Hinweis in Anleitung, Hilfe-Seite, README und Architektur; Feldhilfe „Retained senden“ ergänzt. Das Verhalten selbst ist unverändert.

### Getestet
- Auf echtem LoxBerry 4.0.0.15 (Debian 13, Apache mit PHP 7.4, Python 3.13, paho-mqtt 2.1) mit Version 0.2.1: Upgrade von 0.1.1, Weboberfläche, Cron, MQTT, Hilfe-Seite, REST (deaktiviert)

## [0.2.1] – 2026-10-02

### Hinzugefügt
- Ausführliche Benutzeranleitung `docs/ANLEITUNG_DE.md`
- Seite **Hilfe** in der Weboberfläche (Kurzanleitung, de/en) mit Knopf „Ausführliche Anleitung öffnen“
- Anleitung wird als HTML-Seite mitinstalliert (`anleitung.html`, beim Build aus der Markdown-Datei erzeugt)

### Geändert
- Build prüft, dass alle Versionsangaben übereinstimmen

## [0.2.0] – 2026-10-02

### Hinzugefügt
- Anbieter UPS (offizielle Tracking API mit OAuth + E-Mail), Hermes, DPD, GLS (E-Mail); FedEx und TNT vorbereitet (standardmäßig aus)
- Produktiver IMAP-Abruf: SSL/STARTTLS, mehrere Ordner, nur lesend, nur neue und relevante Mails, optionale Markierung, Verbindungstest
- Anbieter-Erkennung mit Prüfziffern (UPS 1Z, UPU S10, GS1) und Hinweis bei mehrdeutigen Nummern; manuelle Anbieterwahl hat Vorrang
- Duplikat-Erkennung über Anbieter und Quellen hinweg, Amazon-Platzhalter bis zur Versandmail
- Gesundheitsstatus je Anbieter: Oberfläche, MQTT `provider/<id>/error|last_success|shipment_count`, REST
- Weboberfläche: Anbieter-Übersicht, Verbindungstests, aufklappbare Anbieter-Einstellungen

### Geändert
- Amazon-Mail-Parser neu (Bestellnummer, Artikel, Termin, TBA, Weiterleitung an den ausliefernden Paketdienst)
- DHL intern auf gemeinsame API-Basis umgestellt (Verhalten unverändert)
- E-Mail-Einstellung „SSL“ durch „Verschlüsselung“ (ssl/starttls/none) ersetzt

## [0.1.1] – 2026-10-02

### Hinzugefügt
- DHL-Live-Tracking über die offizielle „Shipment Tracking – Unified“ API
- Drosselung für das DHL-Kontingent (5 s Abstand, max. 10 Abfragen pro Lauf, Tageslimit, Mindestabstand je Sendung, Pause nach HTTP 429)

### Behoben
- Beim Abschalten des Testmodus werden simulierte Statusdaten verworfen, damit echte Daten sofort übernommen werden
- Zeitstempel mit `Z` werden auch unter Python < 3.11 korrekt gelesen

## [0.1.0] – 2026-10-02

### Hinzugefügt
- Erste Testversion: Plugin-Grundstruktur für LoxBerry, Testmodus, manuelle Sendungen, MQTT- und REST-Ausgabe, Weboberfläche
