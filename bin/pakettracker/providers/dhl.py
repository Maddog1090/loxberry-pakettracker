"""DHL (Deutschland).

Zwei offizielle Schnittstellen von developer.dhl.com, beide optional:

1. Shipment Tracking – Unified (Standard, Self-Service, kostenloser API-Key)
   GET https://api-eu.dhl.com/track/shipments?trackingNumber=…&language=de[&recipientPostalCode=…]
   Header "DHL-API-Key: <Consumer Key aus My Apps>"
   Termin: estimatedTimeOfDelivery bzw. estimatedDeliveryTimeFrame (estimatedFrom/estimatedThrough)
   Kostenloser Zugang: 250 Abfragen/Tag, höchstens 1 Abfrage alle 5 Sekunden (sonst HTTP 429).
   Fehler kommen als application/problem+json (RFC 7807: title, detail, status).

2. Parcel DE Tracking (Post & Parcel Germany) – "public"-Abfrage get-status-for-public-user
   GET https://api-eu.dhl.com/parcel/de/tracking/v0/shipments?xml=<data request="get-status-for-public-user" …>
   Gateway: API-Key + API-Secret als HTTP Basic Auth (zusätzlich Header dhl-api-key, wie DHLs Postman-Sammlung).
   Antwort: XML (<data name="piece-status-public-list" code="…"><data name="piece-status-public" …/>).
   Laut DHL-Doku wird die produktive Nutzung von DHL freigeschaltet; je nach Abschnitt der Doku sind zusätzlich
   eine Benutzerkennung (appname) und ein Passwort nötig, die DHL vergibt. Beides ist daher optional
   konfigurierbar. Mit Empfänger-PLZ liefert DHL u.a. Ort und Adresse von Filiale/Packstation; Zustelltag und
   -zeitfenster nur mit gesondertem Recht. Limit laut DHL: 1000 Abfragen/Tag, 3 pro Sekunde, zugestellte
   Sendungen nicht erneut abfragen. Die Business-Abfrage (d-get-piece-detail) liefert nur Sendungen aus dem
   eigenen Nummernkreis eines Geschäftskunden und wird deshalb nicht genutzt.

3. Öffentliche Sendungsverfolgung von dhl.de (1.1.0, ohne Konto/API-Key, Standard ohne Zugangsdaten)
   GET https://www.dhl.de/int-verfolgen/data/search?piececode=…&noRedirect=true&language=de
   Dieselbe JSON-Abfrage, die die Seite dhl.de/…/verfolgen.html im Browser selbst ausführt – ohne Anmeldung,
   Cookie oder Token. Nicht offiziell dokumentiert, kann sich ändern. Antwort: sendungen[].sendungsdetails
   (sendungsverlauf.status/datumAktuellerStatus/events[datum,ort,status], istZugestellt, zustellung.
   zustellzeitfensterVon/-Bis, liveTracking{state,countdown,timeframe}), "sendungNichtGefunden", "rateLimited".
   Live-Tracking (Zustellstopps, Live-Zeitfenster) gibt DHL nur nach Eingabe der Empfänger-PLZ heraus; diese
   Prüfung (POST …/data/shipment) ist durch eine Bot-Erkennung geschützt und lehnt automatisierte Abfragen ab
   (getestet 07.10.2026: HTTP 406). Sie wird deshalb nicht verwendet – die Sendung zeigt dann
   „Live-Daten erfordern zusätzliche Verifikation“. Liefert DHL Live-Daten in der öffentlichen Antwort mit,
   werden sie übernommen.

Auswahl ("api"): auto = Parcel DE (mit API-Secret) → Unified (mit API-Key) → öffentliche Sendungsverfolgung.
Lehnt eine offizielle Schnittstelle die Anmeldung ab, wird sie für einige Stunden pausiert und die nächste
verwendet (nur im Modus auto). Funktioniert ohne E-Mail-Eingang: manuell eingetragene Nummern werden direkt
abgefragt.
Ankündigungen (optional): Benachrichtigungsmails von DHL / Deutsche Post.
"""
from __future__ import annotations

import base64
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

from .. import __version__
from ..models import LOCAL_TZ, Shipment, Status, TrackingEvent, parse_ts
from ..packstation import DHL_LABEL, station_number
from ..registry import register
from ..schema import Field
from ..sources.mail import Mail
from . import checkdigits
from .apibase import ApiProvider, throttle_fields
from .base import ProviderError, local_window, status_from_keywords
from .mailparse import parse_carrier_email

# Für den Verbindungstest: gültiges Format, existiert aber nicht → Unified 404, Parcel DE Code 100
_TEST_NUMBER = "00340434000000000000"

UNIFIED = "unified"
PARCEL_DE = "parcel_de"
PUBLIC = "public"
API_LABELS = {UNIFIED: "Shipment Tracking – Unified", PARCEL_DE: "Parcel DE Tracking",
              PUBLIC: "Öffentliche Sendungsverfolgung (dhl.de)"}


class _AuthError(ProviderError):
    """Zugang zur gewählten DHL-Schnittstelle abgelehnt (Gateway 401/403 oder Parcel-DE-Anmeldefehler)."""

    def __init__(self, message: str):
        super().__init__(message, abort=True, level=logging.ERROR)


def _local_iso(value: str) -> str:
    """DHL-Zeitangabe ("16.03.2012 15:29", "2012-03-16 15:29:00", ISO) → ISO-Zeitstempel; Ortszeit Europe/Berlin."""
    value = (value or "").strip()
    if not value:
        return ""
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(value, fmt)
        except ValueError:
            continue
        dt = dt.replace(tzinfo=LOCAL_TZ) if LOCAL_TZ else dt.astimezone()
        return dt.isoformat(timespec="seconds")
    dt = parse_ts(value.replace(" ", "T", 1))
    return dt.isoformat(timespec="seconds") if dt else ""


def _local_day(value: str) -> str:
    """Zustelltag ("2026-10-05", "05.10.2026") → JJJJ-MM-TT, sonst leer."""
    value = (value or "").strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def mask(number: str) -> str:
    """Sendungsnummer fürs Log: „0034…1234“."""
    return number if len(number) <= 8 else f"{number[:4]}…{number[-4:]}"


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


@register
class DhlProvider(ApiProvider):
    id = "dhl"
    name = "DHL"
    detection_priority = 10
    email_domains = ("dhl.de", "dhl.com", "deutschepost.de")
    required_secrets = ()   # 1.1.0: ohne API-Key über die öffentliche Sendungsverfolgung
    supports_test = True
    accepts_postal_code = True
    settings_schema = (
        Field("public_tracking", "Öffentliche Sendungsverfolgung von dhl.de", "bool", True,
              help="Fragt Sendungen ohne Kundenkonto und ohne API-Key über die öffentliche Sendungsverfolgung "
                   "von dhl.de ab (dieselbe Abfrage wie im Browser). Übertragen wird nur die Sendungsnummer. "
                   "Mit API-Key werden zuerst die offiziellen Schnittstellen verwendet."),
        Field("api_key", "API-Key (DHL Developer App, optional)", secret=True,
              help="Consumer Key aus developer.dhl.com → My Apps. Gilt für jede DHL-API, für die die App "
                   "freigeschaltet ist (Shipment Tracking – Unified und/oder Parcel DE Tracking). "
                   "Wird nur genutzt, wenn der Testmodus aus ist."),
        Field("api", "DHL-Schnittstelle", "select", "auto", options=("auto", PARCEL_DE, UNIFIED, PUBLIC),
              help="auto = Parcel DE Tracking (mit API-Secret), sonst Shipment Tracking – Unified (mit API-Key), "
                   "sonst die öffentliche Sendungsverfolgung. Lehnt DHL eine offizielle Schnittstelle ab, nutzt "
                   "auto vorübergehend die nächste."),
        Field("api_secret", "API-Secret (nur Parcel DE Tracking)", secret=True,
              help="Secret derselben App aus My Apps. Parcel DE Tracking muss DHL für die Produktion "
                   "freischalten („Die produktive Verwendung wird durch DHL freigeschaltet“)."),
        Field("tracking_user", "Tracking-Benutzerkennung (Parcel DE, nur falls von DHL vergeben)", secret=True,
              help="appname laut DHL-Doku. Nur eintragen, wenn DHL Ihnen eine Benutzerkennung für die "
                   "Sendungsverfolgung gegeben hat; sonst leer lassen."),
        Field("tracking_password", "Tracking-Passwort (Parcel DE, nur falls von DHL vergeben)", secret=True),
        Field("language", "Sprache der Statustexte", "select", "de", options=("de", "en")),
        Field("recipient_postal_code", "Postleitzahl des Empfängers (optional)",
              help="Wird nur an DHL übertragen und nur bei Einzelabfragen der offiziellen Schnittstellen "
                   "mitgeschickt (eine bei der Sendung hinterlegte PLZ hat Vorrang). Parcel DE liefert damit z.B. Ort "
                   "und Adresse von Filiale/Packstation, Unified ausführlichere Sendungsdaten."),
        *throttle_fields(60, 250, "Kostenloser DHL-Zugang: 250. Nur erhöhen, wenn DHL ein höheres Kontingent "
                                  "freigegeben hat. Bei 60 Minuten reicht das für etwa 10 aktive Sendungen."),
    )
    strong_patterns = (
        re.compile(r"0034\d{16}"),                 # DHL Paket (NVE/SSCC mit Präfix 00340…)
        re.compile(r"JJD\d{18,20}"),               # DHL Express / Paket international
        re.compile(r"JVGL\d{16,20}"),
        re.compile(r"[A-Z]{2}\d{9}DE"),            # Deutsche Post / DHL (UPU S10, z.B. RR…DE)
    )
    tracking_patterns = (
        re.compile(r"\d{12}"),                     # DHL Paket (12-stellig) – auch GLS/FedEx möglich
        re.compile(r"\d{20}"),
    )
    tracking_url_template = "https://www.dhl.de/de/privatkunden/pakete-empfangen/verfolgen.html?piececode={number}"

    API_URL = "https://api-eu.dhl.com/track/shipments"
    PARCEL_URL = "https://api-eu.dhl.com/parcel/de/tracking/v0/shipments"
    PUBLIC_URL = "https://www.dhl.de/int-verfolgen/data/search"
    RATE_LIMIT_PAUSE = 30
    PARCEL_AUTH_PAUSE = timedelta(hours=6)  # nach abgelehnter Anmeldung bei Parcel DE/Unified (Modus auto)
    PUBLIC_BLOCK_PAUSE = timedelta(hours=2)  # DHL verweigert die öffentliche Abfrage (HTTP 403/406)
    MAX_XML_BYTES = 500_000

    # Parcel DE: "International Coded Event" (Codeliste ICE/RIC von DHL, Stand 05/2026) → Status.
    # Nur eindeutige Codes; alles andere über Statustext und Standard-Ereigniscode.
    _ICE_STATUS = {
        "DLVRD": Status.DELIVERED,          # Ausgeliefert
        "RETRN": Status.RETURNED,           # Rücksendung
        "HLDCC": Status.PICKUP_READY,       # Sendung liegt zur Abholung bereit
        "CNRFC": Status.PICKUP_READY,       # Benachrichtigt (Filiale/Lagerung)
        "DLVRF": Status.EXCEPTION,          # Annahme verweigert
        "NTDEL": Status.EXCEPTION,          # Nicht ausgeliefert
        "LDEXC": Status.EXCEPTION,          # Ladungsrückstellung
        "MSRTD": Status.EXCEPTION,          # Routingfehler
        "MVTEX": Status.EXCEPTION,          # Problem beim Transport
        "DMGDS": Status.EXCEPTION,          # Beschädigt
        "CANCL": Status.EXCEPTION,          # Versand vom Absender storniert
        "DSPSD": Status.EXCEPTION,          # Vernichtung
        "PARCV": Status.ANNOUNCED,          # Elektronische Sendungsdaten liegen vor
    }
    # Parcel DE: standard-event-code → Status
    _STANDARD_EVENT_STATUS = {
        "ZU": Status.DELIVERED,             # Zugestellt
        "ZN": Status.EXCEPTION,             # Zustellversuch nicht erfolgreich
        "ZF": Status.PICKUP_READY,          # Zustellung Filiale
        "PO": Status.OUT_FOR_DELIVERY,      # Im Zustellprozess
        "VA": Status.ANNOUNCED,             # Vorankündigung (per EDI)
        "AA": Status.IN_TRANSIT, "EE": Status.IN_TRANSIT, "NB": Status.IN_TRANSIT,
        "ES": Status.IN_TRANSIT, "AE": Status.IN_TRANSIT, "ZO": Status.IN_TRANSIT,
    }
    # Parcel DE: code der Antwort → (Meldung, Art); Art: auth | not_found | number | zip | technical
    _PARCEL_CODES = {
        5: ("Anmeldung fehlgeschlagen", "auth"),
        6: ("Zu viele ungültige Anmeldungen – später erneut versuchen", "auth"),
        62: ("Bearbeitung wegen fehlender Berechtigung abgebrochen", "auth"),
        64: ("Recht zur Anfrage ohne Prüfziffer fehlt", "auth"),
        41: ("IDC-Prüfsumme ungültig", "number"),
        45: ("Keine Sendungsnummer übergeben", "number"),
        59: ("Keine Sendungsnummer übergeben", "number"),
        57: ("Zur angegebenen PLZ sind keine Informationen verfügbar", "zip"),
        100: ("Keine Daten gefunden", "not_found"),
        200: ("Es liegen keine elektronischen Sendungsdaten vor", "not_found"),
    }

    # statusCode der Unified API → normalisierter Status
    _API_STATUS = {
        "pre-transit": Status.ANNOUNCED,
        "transit": Status.IN_TRANSIT,
        "delivered": Status.DELIVERED,
        "failure": Status.EXCEPTION,
        "unknown": Status.UNKNOWN,
    }

    # Feinere Einordnung über den Statustext: Die API meldet Zustellung, Zustellversuch, Abholbereitschaft
    # und Rücksendung meist nur als "transit" bzw. "failure". Spezifische Formulierungen zuerst.
    _TEXT_RULES = (
        (Status.RETURNED, ("rücksendung", "zurück an den absender", "an den absender zurück", "returned to sender",
                           "return to sender", "being returned")),
        (Status.EXCEPTION, ("konnte nicht zugestellt", "nicht angetroffen", "zustellversuch", "nicht zustellbar",
                            "could not be delivered", "delivery attempt", "unsuccessful delivery")),
        (Status.OUT_FOR_DELIVERY, ("zustellfahrzeug", "in zustellung", "out for delivery")),
        (Status.PICKUP_READY, ("abholbereit", "zur abholung", "ready for pick", "packstation eingeliefert",
                               "in der packstation", "available for pick")),
    )

    @classmethod
    def check_digit_ok(cls, number: str) -> bool | None:
        if re.fullmatch(r"[A-Z]{2}\d{9}DE", number):
            return checkdigits.upu_s10(number)
        if re.fullmatch(r"0034\d{16}", number):
            return checkdigits.gs1_mod10(number)
        return None

    # --- Auswahl der Schnittstelle --------------------------------------------

    def _setting(self, key: str) -> str:
        return str(self.settings.get(key) or "").strip()

    def parcel_configured(self) -> bool:
        """API-Key + API-Secret vorhanden; Benutzerkennung/Passwort entweder beide oder keines."""
        return bool(self._setting("api_key") and self._setting("api_secret")) and \
            bool(self._setting("tracking_user")) == bool(self._setting("tracking_password"))

    def _mode(self) -> str:
        mode = self._setting("api") or "auto"
        return mode if mode in ("auto", PARCEL_DE, UNIFIED, PUBLIC) else "auto"

    def _public_enabled(self) -> bool:
        value = self.settings.get("public_tracking", True)
        return value in (True, 1, "1", "true", "on", "yes")

    def _parcel_paused(self) -> bool:
        until = parse_ts(self.state.get("parcel_de_paused_until"))
        return until is not None and datetime.now(timezone.utc) < until

    def _paused(self, key: str) -> bool:
        until = parse_ts(self.state.get(key))
        return until is not None and datetime.now(timezone.utc) < until

    def _plan(self) -> list[str]:
        """Reihenfolge der Schnittstellen für eine Abfrage (die nächste nur nach abgelehnter Anmeldung)."""
        mode = self._mode()
        if mode == UNIFIED:
            return [UNIFIED]
        if mode == PARCEL_DE:
            return [PARCEL_DE]
        if mode == PUBLIC:
            return [PUBLIC]
        plan = []
        if self.parcel_configured() and not self._parcel_paused():
            plan.append(PARCEL_DE)
        if self._setting("api_key") and (not self._paused("unified_paused_until") or not self._public_enabled()):
            plan.append(UNIFIED)
        if self._public_enabled():
            plan.append(PUBLIC)
        return plan

    def credentials_status(self) -> str:
        """Ohne API-Key genügt die öffentliche Sendungsverfolgung; nur wenn sie aus ist, fehlt der Key."""
        if self._setting("api_key"):
            return "ok"
        if self._mode() in (UNIFIED, PARCEL_DE) or not self._public_enabled():
            return "missing"
        return "none"

    def _missing_credentials(self) -> str:
        return ("DHL: API-Key nicht hinterlegt und öffentliche Sendungsverfolgung ausgeschaltet "
                "(Einstellungen → DHL)")

    def interval_minutes(self, shipment=None) -> int:
        """Öffentliche Abfrage: Abstand nach Status (angekündigt selten, in Zustellung häufiger)."""
        self.ADAPTIVE_INTERVALS = (self._plan() or [""])[0] == PUBLIC
        return super().interval_minutes(shipment)

    def live_details(self) -> dict:
        mode = self._mode()
        missing = []
        if not self._setting("api_key"):
            missing.append("api_key")
        if mode == PARCEL_DE and not self._setting("api_secret"):
            missing.append("api_secret")
        if bool(self._setting("tracking_user")) != bool(self._setting("tracking_password")):
            missing.append("tracking_password" if self._setting("tracking_user") else "tracking_user")
        plan = self._plan()
        if plan and plan[0] == PUBLIC:
            missing = [m for m in missing if m != "api_key"]
        api = plan[0] if plan and "api_key" not in missing and "api_secret" not in missing else ""
        show_parcel = mode != UNIFIED and bool(self._setting("api_secret"))
        last = self.state.get("last_api_success") if isinstance(self.state.get("last_api_success"), dict) else {}
        return {
            "live_api": api,
            "live_api_label": API_LABELS.get(api, ""),
            # erst nach einer erfolgreichen Antwort dieser Schnittstelle gilt sie als aktiv
            "live_api_confirmed": bool(api and last.get(api)),
            "live_api_mode": mode,
            "live_missing": missing,
            "parcel_de_configured": self.parcel_configured(),
            "parcel_de_error": str(self.state.get("parcel_de_error") or "") if show_parcel else "",
            "parcel_de_paused_until": str(self.state.get("parcel_de_paused_until") or "")
            if show_parcel and self._parcel_paused() else "",
        }

    def _api_success(self, api: str) -> None:
        self.state.setdefault("last_api_success", {})[api] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if api == PARCEL_DE:
            self.state.pop("parcel_de_error", None)
            self.state.pop("parcel_de_paused_until", None)

    def _pause_parcel(self, message: str) -> None:
        until = datetime.now(timezone.utc) + self.PARCEL_AUTH_PAUSE
        self.state["parcel_de_error"] = message[:300]
        self.state["parcel_de_paused_until"] = until.isoformat(timespec="seconds")

    # --- Abfrage -----------------------------------------------------------

    def _fetch(self, tracking_number: str, postal_code: str = "") -> Shipment:
        plan = self._plan()
        self._postal_code = postal_code if re.fullmatch(r"\d{5}", postal_code or "") else ""
        try:
            for index, api in enumerate(plan):
                try:
                    if api == PARCEL_DE:
                        shipment = self._fetch_parcel(tracking_number)
                    elif api == UNIFIED:
                        shipment = self._fetch_unified(tracking_number)
                    else:
                        shipment = self._fetch_public(tracking_number)
                except _AuthError as exc:
                    if api == PARCEL_DE:
                        self.state["parcel_de_error"] = str(self._redact(exc))[:300]
                    if index + 1 < len(plan):
                        if api == PARCEL_DE:
                            self._pause_parcel(str(self._redact(exc)))
                        else:
                            until = datetime.now(timezone.utc) + self.PARCEL_AUTH_PAUSE
                            self.state["unified_paused_until"] = until.isoformat(timespec="seconds")
                        self.log.warning("%s – %s pausiert, verwende %s", self._redact(exc), API_LABELS[api],
                                         API_LABELS[plan[index + 1]])
                        continue
                    raise
                self._api_success(api)
                return shipment
        finally:
            self._postal_code = ""
        raise ProviderError("DHL: keine Schnittstelle verfügbar (API-Key fehlt, öffentliche Sendungsverfolgung aus)",
                            abort=True, level=logging.INFO)

    def _recipient_postal_code(self) -> str:
        """PLZ der Sendung (manuell erfasst) vor der allgemeinen Einstellung – nur für die offiziellen APIs."""
        code = getattr(self, "_postal_code", "") or self._setting("recipient_postal_code")
        return code if re.fullmatch(r"\d{5}", code) else ""

    def _request(self, tracking_number: str) -> urllib.request.Request:
        """Request an Shipment Tracking – Unified."""
        params = {"trackingNumber": tracking_number, "language": self.settings.get("language") or "de"}
        postal_code = self._recipient_postal_code()
        if postal_code:
            params["recipientPostalCode"] = postal_code
        return urllib.request.Request(
            f"{self.API_URL}?{urllib.parse.urlencode(params)}",
            headers={
                "DHL-API-Key": self._setting("api_key"),
                "Accept": "application/json",
                "User-Agent": f"LoxBerry-Pakettracker/{__version__}",
            },
        )

    def _fetch_unified(self, tracking_number: str) -> Shipment:
        self._reserve_call()
        try:
            body = self._send(self._request(tracking_number))
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc, tracking_number) from None
        # Ab hier gilt die Sendung als abgefragt (auch wenn die Antwort unbrauchbar ist)
        self._mark_checked(tracking_number)
        shipment = self._parse(body, tracking_number)
        self._log_success(tracking_number, shipment, UNIFIED)
        return shipment

    def _log_success(self, tracking_number: str, shipment: Shipment, api: str) -> None:
        usage = self.state["usage"]
        self.log.info("%s abgefragt (%s): %s (heute %d/%d Abfragen)", tracking_number, API_LABELS[api],
                      shipment.status.label, usage["count"], self.settings.get("daily_limit", 250))

    # --- Parcel DE Tracking -----------------------------------------------------

    def parcel_xml(self, tracking_number: str) -> str:
        """XML der public-Abfrage wie in der DHL-Doku; Werte werden von ElementTree maskiert."""
        outer = ET.Element("data", {"request": "get-status-for-public-user"})
        user, password = self._setting("tracking_user"), self._setting("tracking_password")
        if user and password:
            outer.set("appname", user)
            outer.set("password", password)
        outer.set("language-code", self._setting("language") or "de")
        inner = ET.SubElement(outer, "data", {"piece-code": tracking_number})
        postal_code = self._recipient_postal_code()
        if postal_code:
            inner.set("zip-code", postal_code)
        return '<?xml version="1.0" encoding="UTF-8" standalone="no"?>' + ET.tostring(outer, encoding="unicode")

    def _parcel_request(self, tracking_number: str) -> urllib.request.Request:
        key, secret = self._setting("api_key"), self._setting("api_secret")
        token = base64.b64encode(f"{key}:{secret}".encode()).decode("ascii")
        return urllib.request.Request(
            f"{self.PARCEL_URL}?{urllib.parse.urlencode({'xml': self.parcel_xml(tracking_number)})}",
            headers={
                "Authorization": f"Basic {token}",
                "dhl-api-key": key,
                "Accept": "application/xml, text/xml",
                "User-Agent": f"LoxBerry-Pakettracker/{__version__}",
            },
        )

    def _parcel_preconditions(self) -> None:
        if not self._setting("api_secret"):
            raise ProviderError("DHL Parcel DE Tracking: API-Secret nicht hinterlegt (Einstellungen → DHL)",
                                abort=True, level=logging.INFO)
        if bool(self._setting("tracking_user")) != bool(self._setting("tracking_password")):
            raise ProviderError("DHL Parcel DE Tracking: Tracking-Benutzerkennung und Tracking-Passwort nur "
                                "gemeinsam angeben (Einstellungen → DHL)", abort=True, level=logging.INFO)

    def _fetch_parcel(self, tracking_number: str) -> Shipment:
        self._parcel_preconditions()
        self._reserve_call()
        try:
            body = self._send(self._parcel_request(tracking_number))
        except urllib.error.HTTPError as exc:
            raise self._parcel_http_error(exc, tracking_number) from None
        self._mark_checked(tracking_number)
        shipment = self.parse_parcel(body, tracking_number)
        self._log_success(tracking_number, shipment, PARCEL_DE)
        return shipment

    def _parcel_http_error(self, exc: urllib.error.HTTPError, tracking_number: str) -> ProviderError:
        code = exc.code
        detail = self._problem_detail(exc)
        if code in (401, 403):
            verb = "abgelehnt" if code == 401 else "verweigert"
            return _AuthError(
                f"DHL Parcel DE Tracking: Zugang {verb} (HTTP {code}){detail}. Bitte prüfen: API-Key und "
                "API-Secret derselben App korrekt, App unter developer.dhl.com → My Apps für „Parcel DE Tracking“ "
                "(Produktion) freigegeben – die produktive Nutzung muss DHL freischalten.")
        return self._http_error(exc, tracking_number, PARCEL_DE)

    @classmethod
    def _xml_root(cls, body: bytes) -> ET.Element:
        if not body or not body.strip():
            raise ProviderError("Leere Antwort von DHL (Parcel DE Tracking)")
        head = body[:4096].upper()
        if b"<!DOCTYPE" in head or b"<!ENTITY" in body.upper():
            raise ProviderError("Antwort von DHL (Parcel DE Tracking) abgelehnt: DTD/Entities sind nicht erlaubt")
        if len(body) > cls.MAX_XML_BYTES:
            raise ProviderError("Antwort von DHL (Parcel DE Tracking) ist zu groß")
        try:
            return ET.fromstring(body)
        except ET.ParseError:
            raise ProviderError("Ungültige Antwort von DHL (Parcel DE Tracking, kein gültiges XML)") from None

    def parse_parcel(self, body: bytes, tracking_number: str) -> Shipment:
        root = self._xml_root(body)
        status_el = next((e for e in root.iter() if e.get("code") not in (None, "")), None)
        if status_el is None:
            raise ProviderError("Unerwartetes Antwortformat von DHL (Parcel DE Tracking, kein Statuscode)")
        try:
            code = int(status_el.get("code"))
        except ValueError:
            raise ProviderError("Unerwartetes Antwortformat von DHL (Parcel DE Tracking)") from None
        if code != 0:
            raise self._parcel_code_error(code, status_el.get("error") or "")
        pieces = [e for e in root.iter() if e.get("piece-code") is not None
                  and (e.get("status") is not None or e.get("delivery-event-flag") is not None)]
        if not pieces:
            raise ProviderError("Antwort von DHL (Parcel DE Tracking) enthält keine Sendungsdaten")
        number = tracking_number.upper()
        piece = next((e for e in pieces if number in (str(e.get("piece-code", "")).upper(),
                                                      str(e.get("searched-piece-code", "")).upper())), pieces[0])
        error_status = (piece.get("error-status") or "0").strip()
        if error_status not in ("", "0"):
            try:
                raise self._parcel_code_error(int(error_status), piece.get("status") or "")
            except ValueError:
                raise ProviderError(f"DHL Parcel DE Tracking: Fehlerstatus {error_status[:20]}") from None
        events = [e for e in root.iter() if e.get("event-timestamp")]
        return self.map_parcel_piece(dict(piece.attrib), [dict(e.attrib) for e in events], tracking_number)

    def _parcel_code_error(self, code: int, text: str) -> ProviderError:
        message, kind = self._PARCEL_CODES.get(code, (text or "Fehler", "technical" if code < 0 else "other"))
        prefix = f"DHL Parcel DE Tracking: {message} (Code {code})"
        if kind == "auth":
            hint = (" – Tracking-Benutzerkennung/-Passwort prüfen bzw. bei DHL erfragen; die public-Abfrage in der "
                    "Produktion schaltet DHL frei." if code in (5, 6) else " – Berechtigung bei DHL klären.")
            return _AuthError(prefix + hint)
        if kind == "not_found":
            return ProviderError(f"{prefix} – Sendung (noch) nicht bekannt, bisherige Daten bleiben erhalten",
                                 level=logging.INFO)
        if kind == "zip":
            return ProviderError(f"{prefix} – Postleitzahl in den Einstellungen prüfen")
        if kind == "number":
            return ProviderError(f"{prefix} – Sendungsnummer prüfen")
        if kind == "technical":
            return ProviderError(f"{prefix} – DHL-Sendungsverfolgung vorübergehend gestört, neuer Versuch im "
                                 "nächsten Lauf", abort=True)
        return ProviderError(prefix)

    @classmethod
    def map_parcel_piece(cls, piece: dict, events: list[dict], tracking_number: str) -> Shipment:
        """Wandelt piece-status-public (bzw. pieceshipment) samt Ereignissen in eine Sendung um."""
        history = sorted(
            (TrackingEvent(timestamp=_local_iso(e.get("event-timestamp", "")),
                           description=(e.get("event-text") or e.get("event-status") or "").strip(),
                           location=(e.get("event-location") or "").strip())
             for e in events),
            key=lambda e: e.timestamp, reverse=True)
        latest_raw = max(events, key=lambda e: _local_iso(e.get("event-timestamp", "")), default={})
        text = (piece.get("status") or piece.get("short-status") or
                (history[0].description if history else "")).strip()
        timestamp = _local_iso(piece.get("last-event-timestamp") or piece.get("status-timestamp") or "") or \
            (history[0].timestamp if history else "")
        ice = (piece.get("ice") or latest_raw.get("ice") or "").strip().upper()
        standard = (piece.get("standard-event-code") or latest_raw.get("standard-event-code") or "").strip().upper()

        if (piece.get("delivery-event-flag") or "").strip() == "1":
            status = Status.DELIVERED
        elif (piece.get("ruecksendung") or "").strip().lower() == "true":
            status = Status.RETURNED
        else:
            status = (cls._ICE_STATUS.get(ice) or status_from_keywords(text, cls._TEXT_RULES)
                      or cls._STANDARD_EVENT_STATUS.get(standard)
                      or (Status.IN_TRANSIT if timestamp else Status.UNKNOWN))

        eta = _local_day(piece.get("delivery-date") or "")
        window = ""
        start, finish = (piece.get("delivery-timeframe-from") or "").strip(), \
            (piece.get("delivery-timeframe-to") or "").strip()
        if eta and re.fullmatch(r"\d{1,2}:\d{2}", start) and re.fullmatch(r"\d{1,2}:\d{2}", finish):
            window = f"{start.zfill(5)}–{finish.zfill(5)}"
        elif start and finish:
            day, window = local_window(_local_iso(start), _local_iso(finish))
            eta = eta or day
        return Shipment(
            provider=cls.id,
            tracking_number=tracking_number,
            status=status,
            status_text=text,
            eta=eta if status != Status.DELIVERED else "",
            eta_window=window if status != Status.DELIVERED else "",
            last_update=timestamp,  # ohne Zeitstempel keine Statusübernahme
            events=history,
        )

    # --- Öffentliche Sendungsverfolgung (dhl.de) -----------------------------------

    _LIVE_ACTIVE = ("ok", "reduced")
    _LIVE_UNAVAILABLE = ("notavailable", "invalid", "n/a")
    _EXACT_STOPS = ("CD01", "CD02")    # „Nur noch 1 / {0} Zustellstopps“; CD10…CD50 = „mehr als 10…50“

    def _public_request(self, tracking_number: str) -> urllib.request.Request:
        params = {"piececode": tracking_number, "noRedirect": "true", "language": self._setting("language") or "de"}
        return urllib.request.Request(
            f"{self.PUBLIC_URL}?{urllib.parse.urlencode(params)}",
            headers={"Accept": "application/json", "User-Agent": f"LoxBerry-Pakettracker/{__version__}"},
        )

    def _fetch_public(self, tracking_number: str) -> Shipment:
        if self._paused("public_blocked_until"):
            until = parse_ts(self.state.get("public_blocked_until"))
            raise ProviderError(f"[PAKETTRACKER][DHL] Öffentliche Sendungsverfolgung pausiert bis "
                                f"{until.astimezone():%H:%M} Uhr (DHL hatte die Abfrage abgelehnt)",
                                abort=True, level=logging.INFO, kind="temporary_provider_error")
        self._reserve_call()
        self.log.debug("[PAKETTRACKER][DHL] Tracking %s", mask(tracking_number))
        try:
            body = self._send(self._public_request(tracking_number))
        except urllib.error.HTTPError as exc:
            raise self._public_http_error(exc, tracking_number) from None
        self._mark_checked(tracking_number)
        self.log.debug("[PAKETTRACKER][DHL] Public tracking request successful")
        shipment = self.parse_public(body, tracking_number)
        usage = self.state["usage"]
        self.log.info("[PAKETTRACKER][DHL] %s: %s%s (öffentliche Sendungsverfolgung, heute %d/%d Abfragen)",
                      mask(tracking_number), shipment.status.key,
                      f", Zeitfenster {shipment.eta_window}" if shipment.eta_window else "",
                      usage["count"], self.settings.get("daily_limit", 250))
        if shipment.live_tracking == "active":
            self.log.info("[PAKETTRACKER][DHL] Live tracking available%s", f", remaining stops: {shipment.remaining_stops}"
                          if shipment.remaining_stops is not None else "")
        elif shipment.live_tracking == "verification_required":
            self.log.info("[PAKETTRACKER][DHL] Live-Daten erfordern zusätzliche Verifikation (Empfänger-PLZ im Browser)")
        return shipment

    def _public_http_error(self, exc: urllib.error.HTTPError, tracking_number: str) -> ProviderError:
        code = exc.code
        if code == 404:
            self._mark_checked(tracking_number)
            return ProviderError("[PAKETTRACKER][DHL] Sendung (noch) nicht gefunden – bisherige Daten bleiben erhalten",
                                 level=logging.INFO, kind="tracking_not_found")
        if code == 429:
            return self._rate_limited(exc, "")
        if code in (401, 403, 406):
            until = datetime.now(timezone.utc) + self.PUBLIC_BLOCK_PAUSE
            self.state["public_blocked_until"] = until.isoformat(timespec="seconds")
            return ProviderError(f"[PAKETTRACKER][DHL] Öffentliche Sendungsverfolgung verweigert die Abfrage (HTTP {code}) "
                                 f"– Pause bis {until.astimezone():%H:%M} Uhr, bisherige Daten bleiben erhalten",
                                 abort=True, kind="temporary_provider_error")
        if code >= 500:
            return ProviderError(f"[PAKETTRACKER][DHL] Temporary provider error (HTTP {code}) – neuer Versuch im nächsten "
                                 "Lauf", abort=True, kind="temporary_provider_error")
        return ProviderError(f"[PAKETTRACKER][DHL] Unerwartete Antwort der Sendungsverfolgung (HTTP {code})",
                             kind="temporary_provider_error")

    def parse_public(self, body: bytes, tracking_number: str) -> Shipment:
        data = self._load_json(body)
        if not isinstance(data, dict):
            raise ProviderError("[PAKETTRACKER][DHL] Ungültige Antwort der Sendungsverfolgung (kein JSON) – "
                                "Format evtl. geändert", kind="parsing_error")
        if data.get("rateLimited") or data.get("isRateLimited"):
            until = datetime.now(timezone.utc) + timedelta(minutes=self.RATE_LIMIT_PAUSE)
            self.state["cooldown_until"] = until.isoformat(timespec="seconds")
            raise ProviderError(f"[PAKETTRACKER][DHL] Rate-Limit der Sendungsverfolgung – Pause bis "
                                f"{until.astimezone():%H:%M} Uhr", abort=True, kind="rate_limited")
        items = [x for x in data.get("sendungen") or [] if isinstance(x, dict)] if isinstance(data.get("sendungen"), list) else None
        if items is None:
            raise ProviderError("[PAKETTRACKER][DHL] Unbekannte Antwortstruktur (keine Sendungsliste) – Format evtl. "
                                "geändert, bisherige Daten bleiben erhalten", kind="parsing_error")
        number = tracking_number.upper()
        item = next((x for x in items if str(x.get("id", "")).upper() == number), items[0] if items else None)
        if item is None or item.get("sendungNichtGefunden"):
            raise ProviderError("[PAKETTRACKER][DHL] Sendung (noch) nicht gefunden – bisherige Daten bleiben erhalten",
                                level=logging.INFO, kind="tracking_not_found")
        if not isinstance(item.get("sendungsdetails"), dict):
            raise ProviderError("[PAKETTRACKER][DHL] Unbekannte Antwortstruktur (keine Sendungsdetails)",
                                kind="parsing_error")
        try:
            return self.map_public(item, tracking_number)
        except (AttributeError, TypeError, ValueError, KeyError):
            raise ProviderError("[PAKETTRACKER][DHL] Antwort der Sendungsverfolgung nicht auswertbar – Format evtl. "
                                "geändert", kind="parsing_error") from None

    @classmethod
    def map_public(cls, item: dict, tracking_number: str) -> Shipment:
        details = _dict(item.get("sendungsdetails"))
        course = _dict(details.get("sendungsverlauf"))
        delivery = _dict(details.get("zustellung"))
        live = _dict(details.get("liveTracking"))
        events = sorted(
            (TrackingEvent(timestamp=str(e.get("datum") or ""), description=str(e.get("status") or "").strip(),
                           location=str(e.get("ort") or "").strip())
             for e in course.get("events") or [] if isinstance(e, dict)),
            key=lambda e: e.timestamp, reverse=True)
        text = str(course.get("status") or course.get("kurzStatus") or (events[0].description if events else "")).strip()
        timestamp = str(course.get("datumAktuellerStatus") or (events[0].timestamp if events else ""))
        progress = course.get("fortschritt") if isinstance(course.get("fortschritt"), int) else 0

        if details.get("istZugestellt"):
            status = Status.DELIVERED
        elif details.get("ruecksendung"):
            status = Status.RETURNED
        elif delivery.get("benachrichtigtInFiliale") or delivery.get("abholcodeAvailable"):
            status = Status.PICKUP_READY
        else:
            status = (status_from_keywords(text, cls._TEXT_RULES)
                      or status_from_keywords(text, ((Status.ANNOUNCED, ("elektronisch angekündigt",
                                                                          "elektronisch an dhl übermittelt",
                                                                          "auftragsdaten")),))
                      or (Status.IN_TRANSIT if progress >= 1 or events else Status.ANNOUNCED if text else Status.UNKNOWN))
            if str(live.get("state") or "").lower() in cls._LIVE_ACTIVE and status in (Status.IN_TRANSIT, Status.ANNOUNCED):
                status = Status.OUT_FOR_DELIVERY

        eta, window = "", ""
        frame = _dict(live.get("timeframe"))
        if frame.get("from"):   # Live-Zeitfenster am Zustelltag hat Vorrang
            eta, window = local_window(str(frame.get("from")), str(frame.get("to") or ""))
        if not eta:
            start, end = str(delivery.get("zustellzeitfensterVon") or ""), str(delivery.get("zustellzeitfensterBis") or "")
            if start and end and start != end:
                eta, window = local_window(start, end)
            elif start or end:
                eta = local_window(start or end, "")[0]
        if not eta and delivery.get("wunschtag"):
            eta = _local_day(str(delivery.get("wunschtag"))[:10])

        state = str(live.get("state") or "").lower()
        live_tracking, stops = "", None
        if state in cls._LIVE_ACTIVE:
            live_tracking = "active"
            key = str(live.get("countdownTextKey") or "").upper()
            if key in cls._EXACT_STOPS and isinstance(live.get("countdown"), int):
                stops = live["countdown"]
            elif key == "CD01":
                stops = 1
        elif state == "finished":
            live_tracking = "finished"
        elif state in cls._LIVE_UNAVAILABLE:
            live_tracking = "unavailable"
        elif status == Status.OUT_FOR_DELIVERY and (details.get("mehrInformationenVerfuegbar") or not live):
            live_tracking = "verification_required"   # DHL zeigt Live-Daten nur nach PLZ-Eingabe im Browser

        return Shipment(
            provider=cls.id,
            tracking_number=tracking_number,
            status=status,
            status_text=text,
            eta=eta if status != Status.DELIVERED else "",
            eta_window=window if status != Status.DELIVERED else "",
            last_update=timestamp,                    # ohne Zeitstempel keine Statusübernahme
            delivered_at=timestamp if status == Status.DELIVERED else "",
            events=events,
            live_tracking=live_tracking,
            remaining_stops=stops,
            last_location=events[0].location if events else "",
        )

    # --- Verbindungstest -------------------------------------------------------

    def _test_api(self, api: str, number: str) -> tuple[bool, str]:
        label = API_LABELS[api]
        if api == PUBLIC:
            try:
                self._reserve_call()
                try:
                    body = self._send(self._public_request(number))
                except urllib.error.HTTPError as exc:
                    raise self._public_http_error(exc, number) from None
                try:
                    shipment = self.parse_public(body, number)
                except ProviderError as exc:
                    if exc.kind == "tracking_not_found":
                        return True, f"{label}: ✓ erreichbar (ohne Konto/API-Key) · Sendung unbekannt"
                    raise
                self._api_success(api)
                return True, f"{label}: ✓ erreichbar (ohne Konto/API-Key) · ✓ Sendungsdaten ({shipment.status.label})"
            except ProviderError as exc:
                return False, f"{label}: ✗ {exc}"
        try:
            if api == PARCEL_DE:
                self._parcel_preconditions()
            self._reserve_call()
            request = self._parcel_request(number) if api == PARCEL_DE else self._request(number)
            try:
                body = self._send(request)
            except urllib.error.HTTPError as exc:
                if api == UNIFIED and exc.code in (400, 404):
                    return True, f"{label}: ✓ API erreichbar · ✓ Authentifizierung erfolgreich · Sendung unbekannt"
                raise (self._parcel_http_error(exc, number) if api == PARCEL_DE
                       else self._http_error(exc, number)) from None
            if api == PARCEL_DE:
                try:
                    shipment = self.parse_parcel(body, number)
                except ProviderError as exc:
                    if isinstance(exc, _AuthError) or exc.abort:
                        raise
                    return True, f"{label}: ✓ API erreichbar · ✓ Authentifizierung erfolgreich · {exc}"
            else:
                shipment = self._parse(body, number)
            self._api_success(api)
            return True, (f"{label}: ✓ API erreichbar · ✓ Authentifizierung erfolgreich · ✓ Sendungsdaten "
                          f"empfangen ({shipment.status.label})")
        except ProviderError as exc:
            return False, f"{label}: ✗ {self._redact(exc)}"

    def test_connection(self, tracking_number: str = "") -> str:
        """Testet jede konfigurierte Schnittstelle (je 1 Abfrage). Mit tracking_number (aktive eigene Sendung)
        werden echte Sendungsdaten geprüft, sonst eine nicht existierende Testnummer."""
        if self.credentials_status() == "missing":
            raise ProviderError(self._missing_credentials())
        number = tracking_number or _TEST_NUMBER
        mode = self._mode()
        apis = ([PARCEL_DE] if self._setting("api_secret") or mode == PARCEL_DE else []) + \
            ([UNIFIED] if mode not in (PARCEL_DE, PUBLIC) and (self._setting("api_key") or mode == UNIFIED) else []) + \
            ([PUBLIC] if mode == PUBLIC or (mode == "auto" and self._public_enabled()) else [])
        results = [self._test_api(api, number) for api in apis]
        message = " | ".join(text for _, text in results)
        used = (self._plan() or [apis[0]])[0]
        ok = dict(zip(apis, (r[0] for r in results)))
        if not ok.get(used, False) and not (self._mode() == "auto" and any(ok.values())):
            raise ProviderError(message)
        return message

    def _problem_detail(self, exc: urllib.error.HTTPError) -> str:
        """Kurzer Text aus einer RFC-7807-Fehlerantwort (title/detail), ohne Header."""
        data = self._read_json_error(exc)
        if not isinstance(data, dict):
            return ""
        return self._short(" – ".join(str(data[k]) for k in ("title", "detail") if data.get(k)))

    def _http_error(self, exc: urllib.error.HTTPError, tracking_number: str, api: str = UNIFIED) -> ProviderError:
        code = exc.code
        detail = self._problem_detail(exc)
        if code in (401, 403):
            # Der Gateway-Fehler sagt nicht, ob der Key falsch oder die App nicht freigeschaltet ist – nicht raten
            verb = "abgelehnt" if code == 401 else "verweigert"
            return _AuthError(f"DHL hat die Authentifizierung mit HTTP {code} {verb}{detail}. Bitte prüfen: API-Key "
                              "korrekt kopiert (Produktions-Key, kein Sandbox-Key) und App unter developer.dhl.com → "
                              "My Apps für „Shipment Tracking – Unified“ freigegeben.")
        if code == 404:
            self._mark_checked(tracking_number)
            return ProviderError(f"Sendung bei DHL (noch) nicht gefunden{detail} – bisherige Daten bleiben erhalten",
                                 level=logging.INFO)
        if code == 400:
            self._mark_checked(tracking_number)
            return ProviderError(f"DHL lehnt die Anfrage ab (HTTP 400){detail} – Sendungsnummer prüfen")
        if code == 429:
            return self._rate_limited(exc, detail)
        if code >= 500:
            return ProviderError(f"DHL-Serverfehler (HTTP {code}, {API_LABELS[api]}) – neuer Versuch im nächsten "
                                 "Lauf", abort=True)
        return ProviderError(f"Unerwartete Antwort von DHL (HTTP {code}, {API_LABELS[api]}){detail}")

    def _parse(self, body: bytes, tracking_number: str) -> Shipment:
        data = self._load_json(body)
        if data is None:
            raise ProviderError("Ungültige Antwort von DHL (kein gültiges JSON)")
        shipments = data.get("shipments") if isinstance(data, dict) else None
        if not isinstance(shipments, list) or not any(isinstance(s, dict) for s in shipments):
            raise ProviderError("Antwort von DHL enthält keine Sendungsdaten")
        candidates = [s for s in shipments if isinstance(s, dict)]
        match = next((s for s in candidates if str(s.get("id", "")).upper() == tracking_number.upper()),
                     candidates[0])
        try:
            return self.map_api_shipment(match, tracking_number)
        except (AttributeError, TypeError, ValueError):
            raise ProviderError("Unerwartetes Antwortformat von DHL") from None

    @classmethod
    def map_api_shipment(cls, data: dict, tracking_number: str) -> Shipment:
        """Wandelt ein Element aus `shipments[]` der Unified-API-Antwort um."""
        st = data.get("status") if isinstance(data.get("status"), dict) else {}
        status = cls._API_STATUS.get(st.get("statusCode", ""), Status.UNKNOWN)
        text = str(st.get("description") or st.get("status") or "")
        # Die API kennt kein eigenes "in Zustellung"/"abholbereit" – aus dem Text ableiten
        if status == Status.IN_TRANSIT:
            status = status_from_keywords(text, cls._TEXT_RULES) or status
        elif status == Status.EXCEPTION:
            status = status_from_keywords(text, cls._TEXT_RULES[:1]) or status  # Rücksendung statt "Problem"
        events = [
            TrackingEvent(
                timestamp=e.get("timestamp", ""),
                description=e.get("description") or e.get("status", ""),
                location=((e.get("location") or {}).get("address") or {}).get("addressLocality", ""),
            )
            for e in data.get("events") or []
            if isinstance(e, dict)
        ]
        eta = data.get("estimatedTimeOfDelivery")
        eta = eta[:10] if isinstance(eta, str) else ""
        frame = data.get("estimatedDeliveryTimeFrame")
        window = ""
        if isinstance(frame, dict):
            day, window = local_window(str(frame.get("estimatedFrom") or ""), str(frame.get("estimatedThrough") or ""))
            eta = day or eta
        return Shipment(
            provider=cls.id,
            tracking_number=tracking_number,
            status=status,
            status_text=text,
            eta=eta,
            eta_window=window if status != Status.DELIVERED else "",
            # Ohne Zeitstempel keine Statusübernahme – sonst würde "unbekannt" bessere Daten überschreiben
            last_update=st.get("timestamp") or "",
            events=events,
        )

    # --- E-Mail --------------------------------------------------------------

    def parse_email(self, mail: Mail) -> list[Shipment]:
        if not self.handles_sender(mail.sender):
            return []
        shipments = parse_carrier_email(self, mail)
        station = station_number(f"{mail.subject}\n{mail.text}")
        for shipment in shipments:
            if station and shipment.status == Status.PICKUP_READY:
                shipment.pickup_station = station
                if shipment.has_generic_description:  # „Ihre Sendung ist abholbereit“ sagt in Loxone nichts aus
                    shipment.description = f"{DHL_LABEL} {station}"
        return shipments
