"""DHL: öffentliche Sendungsverfolgung von dhl.de (1.1.0) gegen einen lokalen Testserver – kein Zugriff auf DHL.

Nur erfundene Sendungsnummern. Die Antworten bilden die Struktur der öffentlichen JSON-Abfrage nach
(…/int-verfolgen/data/search: sendungen[].sendungsdetails.sendungsverlauf/zustellung/liveTracking).
"""
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from pakettracker import config
from pakettracker.models import Shipment, Status
from pakettracker.outputs import mqtt, snapshot
from pakettracker.providers.base import ProviderError
from pakettracker.providers.dhl import PUBLIC, UNIFIED, DhlProvider, mask

import test_dhl_api as dhl
from test_dhl_api import FakeDhl, respond, server_url

NUMBER = "00340434000000000001"
OTHER = "00340434000000000002"


def public_url() -> str:
    return server_url().replace("/track/shipments", "/int-verfolgen/data/search")


def sendung(number=NUMBER, text="Die Sendung wurde im Ziel-Paketzentrum bearbeitet.", ts="2026-10-07T07:00:00+02:00",
            progress=3, delivered=False, events=None, zustellung=None, live=None, more=True):
    details = {
        "sendungsnummern": {"sendungsnummer": number},
        "sendungsverlauf": {"datumAktuellerStatus": ts, "status": text, "fortschritt": progress, "maximalFortschritt": 5,
                            "events": events if events is not None else [
                                {"datum": "2026-10-06T19:20:59+02:00", "ort": "Start-Paketzentrum",
                                 "status": "Die Sendung ist im Start-Paketzentrum eingetroffen."},
                                {"datum": ts, "ort": "Musterstadt", "status": text}]},
        "istZugestellt": delivered, "ruecksendung": False, "retoure": False, "quelle": "PAKET",
        "mehrInformationenVerfuegbar": more,
        "zustellung": zustellung or {"benachrichtigtInFiliale": False, "abholcodeAvailable": False,
                                     "empfaenger": {"name": "Empfänger:in"}},
    }
    if live is not None:
        details["liveTracking"] = live
    return {"sendungen": [{"id": number, "hasCompleteDetails": True, "sendungsdetails": details}],
            "mergedAnonymousShipmentListIds": [], "rateLimited": False}


def not_found(number=NUMBER):
    return {"sendungen": [{"id": number, "sendungsdetails": {"sendungsverlauf": {"events": []}},
                           "sendungNichtGefunden": {"keineDatenVerfuegbar": True}}], "rateLimited": False}


def make_provider(**settings) -> DhlProvider:
    base = {"api_key": "", "language": "de", "recipient_postal_code": "", "check_interval_minutes": 60,
            "daily_limit": 250, "public_tracking": True, "api": "auto"}
    base.update(settings)
    provider = DhlProvider(base, mock=False, log=logging.getLogger("test.dhl.public"), state={})
    provider.API_URL = server_url()
    provider.PUBLIC_URL = public_url()
    provider._sleep = lambda s: None
    return provider


def error_of(provider, number=NUMBER, **kw) -> ProviderError:
    with pytest.raises(ProviderError) as info:
        provider.track(number, **kw)
    return info.value


# --- Erfolgreiche Abfragen -----------------------------------------------------------------------------------------
def test_public_tracking_without_account_or_api_key():
    provider = make_provider()
    assert provider.credentials_status() == "none" and provider._plan() == [PUBLIC]
    respond((200, sendung()))
    s = provider.track(NUMBER)
    [request] = FakeDhl.requests
    assert request["path"] == "/int-verfolgen/data/search"
    assert request["query"]["piececode"] == [NUMBER] and request["query"]["noRedirect"] == ["true"]
    assert "DHL-API-Key" not in request["headers"] and "Authorization" not in request["headers"]
    assert "Cookie" not in request["headers"] and request["headers"]["User-Agent"].startswith("LoxBerry-Pakettracker/")
    assert s.status == Status.IN_TRANSIT and s.status_text.startswith("Die Sendung wurde im Ziel-Paketzentrum")
    assert s.last_update == "2026-10-07T07:00:00+02:00" and s.last_location == "Musterstadt"
    assert [e.location for e in s.events] == ["Musterstadt", "Start-Paketzentrum"]
    assert s.live_tracking == "" and s.remaining_stops is None and s.eta == ""        # nichts erfunden


def test_delivered_shipment():
    respond((200, sendung(text="Die Sendung wurde erfolgreich zugestellt.", progress=5, delivered=True)))
    s = make_provider().track(NUMBER)
    assert s.status == Status.DELIVERED and s.delivered_at == "2026-10-07T07:00:00+02:00" and s.eta == ""


def test_out_for_delivery_without_live_data_needs_verification():
    respond((200, sendung(text="Die Sendung wurde in das Zustellfahrzeug geladen.", progress=4)))
    s = make_provider().track(NUMBER)
    assert s.status == Status.OUT_FOR_DELIVERY
    assert s.live_tracking == "verification_required" and s.remaining_stops is None


def test_delivery_window_from_public_data():
    respond((200, sendung(zustellung={"zustellzeitfensterVon": "2026-10-07T10:30:00+02:00",
                                      "zustellzeitfensterBis": "2026-10-07T12:00:00+02:00"})))
    s = make_provider().track(NUMBER)
    assert s.eta == "2026-10-07" and s.eta_window == "10:30–12:00"


def test_live_tracking_available_in_public_answer():
    live = {"state": "ok", "countdownTextKey": "CD02", "countdown": 8,
            "timeframe": {"from": "2026-10-07T11:20:00+02:00", "to": "2026-10-07T12:50:00+02:00"}}
    respond((200, sendung(text="Die Sendung wurde in das Zustellfahrzeug geladen.", progress=4, live=live)))
    s = make_provider().track(NUMBER)
    assert s.status == Status.OUT_FOR_DELIVERY and s.live_tracking == "active" and s.remaining_stops == 8
    assert s.eta == "2026-10-07" and s.eta_window == "11:20–12:50"


def test_live_tracking_rough_countdown_is_not_a_number():
    live = {"state": "ok", "countdownTextKey": "CD20", "countdown": 20}     # „noch etwas mehr als 20“
    respond((200, sendung(text="Die Sendung wurde in das Zustellfahrzeug geladen.", progress=4, live=live)))
    s = make_provider().track(NUMBER)
    assert s.live_tracking == "active" and s.remaining_stops is None


@pytest.mark.parametrize("state,expected", [("notavailable", "unavailable"), ("invalid", "unavailable"),
                                            ("finished", "finished")])
def test_live_tracking_not_available(state, expected):
    respond((200, sendung(text="Die Sendung wurde in das Zustellfahrzeug geladen.", progress=4, live={"state": state})))
    assert make_provider().track(NUMBER).live_tracking == expected


def test_announced_and_pickup_ready():
    respond((200, sendung(text="Die Sendung wurde elektronisch angekündigt.", progress=0, events=[])))
    assert make_provider().track(NUMBER).status == Status.ANNOUNCED
    respond((200, sendung(text="Die Sendung liegt in der Filiale zur Abholung bereit.",
                          zustellung={"benachrichtigtInFiliale": True})))
    assert make_provider().track(NUMBER).status == Status.PICKUP_READY


# --- Fehlerfälle --------------------------------------------------------------------------------------------------
def test_unknown_tracking_number():
    provider = make_provider()
    respond((200, not_found()))
    exc = error_of(provider)
    assert exc.kind == "tracking_not_found" and exc.level == logging.INFO and not exc.abort
    assert NUMBER in provider.state["last_checked"]      # nicht in jedem Lauf erneut


def test_provider_unreachable():
    provider = make_provider()
    provider.PUBLIC_URL = "http://127.0.0.1:9/nicht-erreichbar"
    exc = error_of(provider)
    assert exc.kind == "provider_unreachable" and exc.abort


def test_temporary_server_error():
    respond((503, b"Service Unavailable"))
    exc = error_of(make_provider())
    assert exc.kind == "temporary_provider_error" and exc.abort


def test_refused_public_query_pauses_without_retry():
    provider = make_provider()
    respond((406, {"error": "An error occurred processing the request."}))
    exc = error_of(provider)
    assert exc.kind == "temporary_provider_error" and exc.abort and provider.state["public_blocked_until"]
    respond((200, sendung()))
    exc = error_of(provider)                              # Pause: kein weiterer Request an DHL
    assert FakeDhl.requests == [] and exc.level == logging.INFO


def test_rate_limited():
    provider = make_provider()
    respond((200, {"sendungen": [], "rateLimited": True}))
    exc = error_of(provider)
    assert exc.kind == "rate_limited" and exc.abort and provider.state["cooldown_until"]
    respond((429, b""))
    assert error_of(make_provider()).kind == "rate_limited"


@pytest.mark.parametrize("body", [b"<html>Wartung</html>", {"foo": "bar"}, {"sendungen": "x"},
                                  {"sendungen": [{"id": NUMBER}]},
                                  {"sendungen": [{"id": NUMBER, "sendungsdetails": {"sendungsverlauf": {"events": 5}}}]}])
def test_changed_or_unknown_structure_is_parsing_error(body):
    respond((200, body))
    exc = error_of(make_provider())
    assert exc.kind == "parsing_error" and not exc.abort


def test_postal_code_is_never_sent_to_public_endpoint():
    provider = make_provider(recipient_postal_code="12345")
    respond((200, sendung()))
    provider.track(NUMBER, postal_code="54321")
    [request] = FakeDhl.requests
    assert "54321" not in json.dumps(request["query"]) and "12345" not in json.dumps(request["query"])


# --- Auswahl der Quelle ---------------------------------------------------------------------------------------------
def test_api_key_keeps_official_api_first():
    provider = make_provider(api_key=dhl.API_KEY)
    assert provider._plan() == [UNIFIED, PUBLIC] and provider.credentials_status() == "ok"
    respond((200, dhl.api_shipment(NUMBER)))
    s = provider.track(NUMBER, postal_code="54321")
    [request] = FakeDhl.requests
    assert request["path"] == "/track/shipments" and request["headers"]["DHL-API-Key"] == dhl.API_KEY
    assert request["query"]["recipientPostalCode"] == ["54321"]      # PLZ der Sendung für die offizielle API
    assert s.status == Status.IN_TRANSIT


def test_rejected_api_key_falls_back_to_public():
    provider = make_provider(api_key=dhl.API_KEY)
    respond((401, dhl.problem(401, "Unauthorized")), (200, sendung()))
    s = provider.track(NUMBER)
    assert [r["path"] for r in FakeDhl.requests] == ["/track/shipments", "/int-verfolgen/data/search"]
    assert s.status == Status.IN_TRANSIT and provider.state["unified_paused_until"]
    respond((200, sendung()))
    provider.track(NUMBER)
    assert [r["path"] for r in FakeDhl.requests] == ["/int-verfolgen/data/search"]   # Unified pausiert


def test_public_off_and_no_key_means_no_source():
    provider = make_provider(public_tracking=False)
    assert provider.credentials_status() == "missing"
    respond()
    exc = error_of(provider)
    assert exc.abort and FakeDhl.requests == []


def test_explicit_public_mode_ignores_key():
    provider = make_provider(api_key=dhl.API_KEY, api=PUBLIC)
    assert provider._plan() == [PUBLIC]


def test_adaptive_intervals():
    provider = make_provider(check_interval_minutes=60)
    announced = Shipment("dhl", NUMBER, status=Status.ANNOUNCED, live_checked="2026-10-07T06:00:00+00:00")
    assert provider.interval_minutes(announced) == 180
    assert provider.interval_minutes(Shipment("dhl", NUMBER, status=Status.IN_TRANSIT)) == 60
    assert provider.interval_minutes(Shipment("dhl", NUMBER, status=Status.OUT_FOR_DELIVERY)) == 15
    official = make_provider(api_key=dhl.API_KEY, check_interval_minutes=60)        # offizielle API: wie bisher
    assert official.interval_minutes(Shipment("dhl", NUMBER, status=Status.OUT_FOR_DELIVERY)) == 60


def test_mask_for_logs():
    assert mask(NUMBER) == "0034…0001" and "0434000000000" not in mask(NUMBER)


# --- Engine: Cron-Lauf, letzter gültiger Status, keine Doppelabfragen, MQTT ----------------------------------------
def _setup(paths, numbers, postal=None):
    settings = config.defaults()
    settings["general"]["mock_mode"] = False
    settings["mqtt"]["enabled"] = False
    paths.settings_file.write_text(json.dumps(settings))
    entries = [{"provider": "dhl", "tracking_number": n} for n in numbers]
    if postal:
        entries[0]["postal_code"] = postal
    paths.tracked_file.write_text(json.dumps(entries))
    return config.load(paths)


def _run(paths, cfg):
    old = (DhlProvider.PUBLIC_URL, DhlProvider.MIN_SPACING)
    DhlProvider.PUBLIC_URL, DhlProvider.MIN_SPACING = public_url(), 0
    try:
        return dhl._run(paths, cfg)
    finally:
        DhlProvider.PUBLIC_URL, DhlProvider.MIN_SPACING = old


def test_manual_number_without_key_updates_in_cron_run(plugin_root):
    cfg = _setup(plugin_root, [NUMBER])
    respond((200, sendung()))
    state, lines = _run(plugin_root, cfg)
    [s] = state["shipments"]
    assert s["status"] == "in_transit" and s["live_checked"] and s["last_location"] == "Musterstadt"
    assert len(FakeDhl.requests) == 1
    assert state["providers"]["dhl"]["live_api"] == "public" and state["providers"]["dhl"]["health"] == "ok"
    assert any("[PAKETTRACKER][DHL]" in line and "0034…0001" in line for line in lines)
    assert not any(NUMBER in line for line in lines if "[PAKETTRACKER][DHL]" in line)

    respond((200, sendung()))
    _run(plugin_root, cfg)                                  # innerhalb des Abstands: keine zweite Abfrage
    assert FakeDhl.requests == []


def test_temporary_error_keeps_last_valid_status(plugin_root):
    cfg = _setup(plugin_root, [NUMBER])
    respond((200, sendung(text="Die Sendung wurde in das Zustellfahrzeug geladen.", progress=4)))
    before, _ = _run(plugin_root, cfg)
    ps = json.loads(plugin_root.provider_state_file.read_text())
    ps["dhl"]["last_checked"] = {}
    plugin_root.provider_state_file.write_text(json.dumps(ps))
    respond((503, b""))
    after, _ = _run(plugin_root, cfg)
    keep = ("status", "status_text", "last_update", "events", "live_checked")
    assert {k: after["shipments"][0][k] for k in keep} == {k: before["shipments"][0][k] for k in keep}
    assert after["shipments"][0]["tracking_error"] == "temporary_provider_error"
    assert after["slots"][0]["status"] == "out_for_delivery" and after["slots"][0]["tracking_error"] == "temporary_provider_error"


def test_parser_error_does_not_stop_other_shipments(plugin_root):
    cfg = _setup(plugin_root, [NUMBER, OTHER])
    respond((200, {"unerwartet": True}), (200, sendung(OTHER)))
    state, _ = _run(plugin_root, cfg)
    by = {s["tracking_number"]: s for s in state["shipments"]}
    assert by[NUMBER]["tracking_error"] == "parsing_error" and by[NUMBER]["status"] == "unknown"
    assert by[OTHER]["status"] == "in_transit" and by[OTHER]["tracking_error"] == ""


def test_postal_code_stays_out_of_state_and_outputs(plugin_root):
    cfg = _setup(plugin_root, [NUMBER], postal="54321")
    respond((200, sendung()))
    state, lines = _run(plugin_root, cfg)
    dump = json.dumps(state) + plugin_root.provider_state_file.read_text() + "\n".join(lines)
    assert "54321" not in dump
    assert "54321" not in json.dumps(dict(mqtt.messages(state, "pakettracker")))


def test_mqtt_keeps_existing_topics_and_adds_optional_fields(plugin_root):
    cfg = _setup(plugin_root, [NUMBER])
    live = {"state": "ok", "countdownTextKey": "CD02", "countdown": 8,
            "timeframe": {"from": "2026-10-07T11:20:00+02:00", "to": "2026-10-07T12:50:00+02:00"}}
    respond((200, sendung(text="Die Sendung wurde in das Zustellfahrzeug geladen.", progress=4, live=live,
                          ts=datetime.now(timezone.utc).isoformat())))
    state, _ = _run(plugin_root, cfg)
    topics = dict(mqtt.messages(state, "pakettracker"))
    for old in ("used", "provider", "tracking_number", "description", "status", "status_code", "status_label",
                "status_text", "eta", "eta_window", "eta_text"):
        assert f"pakettracker/slot/1/{old}" in topics
    assert topics["pakettracker/slot/1/status_code"] == "3"
    assert topics["pakettracker/slot/1/live_tracking"] == "active" and topics["pakettracker/slot/1/remaining_stops"] == "8"
    assert topics["pakettracker/slot/1/eta_window"] == "11:20–12:50" and topics["pakettracker/slot/1/last_checked"]
    empty = dict(mqtt.messages(snapshot.build([], ["dhl"], len(state["slots"]), False), "pakettracker"))
    assert {t for t in topics if t.startswith("pakettracker/slot/")} <= set(empty)       # leere Slots löschen alles
    assert empty["pakettracker/slot/1/remaining_stops"] == "" and empty["pakettracker/slot/1/live_tracking"] == ""


def test_old_state_files_stay_readable():
    old = {"provider": "dhl", "tracking_number": NUMBER, "status": "in_transit", "events": []}
    s = Shipment.from_dict(old)
    assert s.live_tracking == "" and s.remaining_stops is None and s.tracking_error == ""
