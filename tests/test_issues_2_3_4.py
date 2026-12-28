"""Gemeldete Fehler aus den GitHub-Issues #2, #3 und #4 (Zitate aus den Issues, Nummern erfunden)."""
import json
import logging
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime

import pytest

from pakettracker import config, engine, registry
from pakettracker.models import Shipment, Status
from pakettracker.outputs import mqtt, snapshot
from pakettracker.packstation import split_duplicates, station_number
from pakettracker.providers.base import status_from_keywords
from pakettracker.sources.mail import Mail, html_to_text

log = logging.getLogger("test")
ORDER = "Bestellnummer 302-0000000-0000009"
UPS_LINK = "\nhttps://www.ups.com/track?tracknum=1Z999AA10123456784"
UPS_NOTICE = "UPS Versandbenachrichtigung, Kontrollnummer 1Z999AA10123456784"
UPS_UPDATE = "UPS Update: Neues planmäßiges Zustellungsdatum und geschätzte Zustellzeit"
MOVED = ("Ihre Zustellung wurde verschoben. Von NORDFOTO VERSAND\n"
         "Neuer Termin für Zustellung Donnerstag 10/12/2026 13:45 - 15:45")


def parse(provider_id, sender, subject, text, day="2026-12-10T08:00:00+01:00"):
    provider = registry.get(provider_id)({"sender_domains": "amazon.de"}, False, log)
    return provider.parse_email(Mail(sender, subject, day, text))


def amazon(subject, text=ORDER):
    [s] = parse("amazon", "pickup-point@amazon.de", subject, text)
    return s


def ups(subject, text, **kw):
    [s] = parse("ups", "mcinfo@ups.com", subject, text + UPS_LINK, **kw)
    return s


# --- #2: „Abgeholt: …“ ---------------------------------------------------------

@pytest.mark.parametrize("subject, status", [
    ("Paket zur Abholung bereit: DHL Packstation 191", Status.PICKUP_READY),
    ("Abgeholt: Kaffeemaschine", Status.DELIVERED),
    ("Abgeholt: Buch Das Problem der Zeit", Status.DELIVERED),
    ("Ihr Paket wurde noch nicht abgeholt", Status.ANNOUNCED),
    ("Ihr Paket kann abgeholt werden", Status.ANNOUNCED),
])
def test_amazon_collected(subject, status):
    assert amazon(subject).status == status


@pytest.mark.parametrize("text", [
    "Ihre Sendung kann ab sofort in der Filiale abgeholt werden.",
    "Ihre Sendung wurde noch nicht abgeholt.",
    "Ihr Paket wurde beim Absender abgeholt.",
])
def test_collected_is_no_global_keyword(text):
    assert status_from_keywords(text) != Status.DELIVERED


# --- #4 Ergänzung 5: Zukunftsform ist nicht „zugestellt“ --------------------------

@pytest.mark.parametrize("text, status", [
    ("Benachrichtigungen zu Paketen, die an Ihre Privatadresse zugestellt werden.", None),
    ("Ihr Paket ist unterwegs und soll morgen zugestellt werden.", Status.IN_TRANSIT),
    ("Ihr Paket soll heute an Ihre Adresse zugestellt werden.", Status.OUT_FOR_DELIVERY),
    ("Ihr Paket wird heute zwischen 10 und 12 Uhr zugestellt.", Status.OUT_FOR_DELIVERY),
    ("Ihr Paket wird heute leider nicht zugestellt.", Status.EXCEPTION),
    ("Ihr Paket konnte nicht zugestellt werden.", Status.EXCEPTION),
    ("Ihr Paket kann nicht zugestellt werden.", Status.EXCEPTION),
    ("Ihr Paket konnte zugestellt werden.", Status.DELIVERED),
    ("Ihr Paket wurde zugestellt.", Status.DELIVERED),
    ("Ihr Paket wird morgen an eine Abholstation geliefert.", None),
    ("Ihr Paket wurde zugestellt. Künftig können Pakete auch samstags zugestellt werden.", Status.DELIVERED),
])
def test_future_wording(text, status):
    assert status_from_keywords(text) == status


def test_keyword_search_is_fast_on_long_lines():
    start = datetime.now()
    status_from_keywords("wort " * 60_000)
    assert datetime.now() - start < timedelta(seconds=5)


# --- #4 und Kommentar in #2: UPS --------------------------------------------------

def test_ups_notice_is_not_delivered():
    s = ups(UPS_NOTICE, "Ihnen wird ein Paket zugestellt. Geplantes Zustelldatum: Freitag, 11/12/2026\n"
                        "Erhalten Sie kostenfrei Benachrichtigungen zu UPS Paketen, die an Ihre Privatadresse "
                        "zugestellt werden.")
    assert (s.status, s.eta, s.eta_window) == (Status.ANNOUNCED, "2026-12-11", "")


@pytest.mark.parametrize("day, status", [
    ("2026-12-10T08:00:00+01:00", Status.OUT_FOR_DELIVERY),   # Zeitfenster gilt für den Tag der Mail
    ("2026-12-09T18:00:00+01:00", Status.IN_TRANSIT),
])
def test_ups_rescheduled(day, status):
    s = ups(UPS_UPDATE, MOVED, day=day)
    assert (s.status, s.eta, s.eta_window) == (status, "2026-12-10", "13:45–15:45")
    assert s.description == "NORDFOTO VERSAND"


def test_ups_term_across_html_tags_and_new_term_wins():
    text = html_to_text("<p>Geplantes Zustelldatum: Mittwoch, 09/12/2026</p><table><tr><td>Neuer Termin für "
                        "Zustellung</td></tr>\n<tr><td>Donnerstag</td><td>&nbsp;10/12/2026</td></tr></table>")
    assert ups(UPS_UPDATE, text, day="2026-12-08T08:00:00+01:00").eta == "2026-12-10"


@pytest.mark.parametrize("text", ["Scheduled Delivery Date: Tuesday, 12/15/2026",
                                  "Geplantes Zustelldatum: 31/02/2026"])
def test_ups_never_stores_wrong_date(text):
    assert ups(UPS_NOTICE, text).eta == ""


def test_ups_delivered_stays_delivered():
    s = ups("Ihr UPS Paket wurde zugestellt", "Geplantes Zustelldatum: 10/12/2026 10:00 - 12:00")
    assert (s.status, s.eta) == (Status.DELIVERED, "")


@pytest.mark.parametrize("text, name", [
    ("Diese Nachricht wurde an Sie geschickt auf Antrag von NORDFOTO VERSAND , um Sie darüber zu informieren",
     "NORDFOTO VERSAND"),
    ("Sendungsdetails Von: Dr. Müller GmbH\nKontrollnummer", "Dr. Müller GmbH"),
    ("Sendungsdetails\nVon:\nshop.example Kontrollnummer", "shop.example"),
    ("This message was sent on behalf of shop.example to notify you", UPS_NOTICE),
    ("Von: jemand@example.org", UPS_NOTICE),
])
def test_ups_shipper(text, name):
    assert ups(UPS_NOTICE, text).description == name


# --- #4: voraussichtliche Termine ---------------------------------------------------

def test_forecast_text_is_optional():
    today = date(2026, 12, 10)
    s = Shipment("ups", "1", status=Status.IN_TRANSIT, eta="2026-12-10")
    assert s.eta_text(today) == "kommt heute"
    assert s.eta_text(today, mark_forecast=True) == "kommt vorauss. heute"
    snap = snapshot.build([s], ["ups"], 1, False, today=today, mark_forecast=True)
    assert snap["slots"][0]["eta_text"] == snap["shipments"][0]["eta_text"] == "kommt vorauss. heute"
    s.status = Status.OUT_FOR_DELIVERY
    assert s.eta_text(today, mark_forecast=True) == "kommt heute"


# --- #4: DHL-Packstation als Beschreibung ---------------------------------------------

def dhl(subject, text="Ihre Sendung liegt in der Packstation 191, Musterweg 1"):
    [s] = parse("dhl", "packstation@dhl.de", subject, text + "\nSendungsnummer 00340434000000000001")
    return s


def test_dhl_packstation_description():
    s = dhl("Ihre Sendung ist abholbereit")
    assert (s.description, s.pickup_station) == ("DHL-Packstation 191", "191")
    named = dhl("Ihre Sendung von Zalando ist abholbereit")
    assert named.description == "Ihre Sendung von Zalando ist abholbereit"
    assert dhl("Ihre Sendung ist unterwegs", "Tipp: Packstation 191 nutzen").pickup_station == ""


def test_stored_generic_description_is_replaced_but_shop_name_kept():
    for old, expected in (("Ihre Sendung ist abholbereit", "DHL-Packstation 191"),
                          ("Ihre Sendung von Zalando ist unterwegs", "Ihre Sendung von Zalando ist unterwegs")):
        s = Shipment("dhl", "00340434000000000001", description=old)
        s.merge(dhl("Ihre Sendung ist abholbereit"))
        assert s.description == expected


# --- #3: Amazon und DHL doppelt ----------------------------------------------------------

NOON = "2026-12-10T12:00:00+01:00"


def pair(provider, number, station="191", at=NOON, **kw):
    kw.setdefault("description", f"DHL-Packstation {station}" if provider == "dhl" else "Kaffeemaschine")
    return Shipment(provider, number, status=Status.PICKUP_READY, last_update=at, pickup_station=station, **kw)


def ids(shipments):
    return [s.tracking_number for s in shipments]


def test_station_number():
    assert station_number("DHL Packstation 191") == station_number("PACKSTATION Nr. 191") == "191"
    assert station_number("in der Packstation") == ""


def test_duplicate_hidden_and_named():
    visible, hidden = split_duplicates([pair("amazon", "A"), pair("dhl", "D")], True)
    assert (ids(visible), ids(hidden)) == (["D"], ["A"])
    assert visible[0].description == "Amazon: Kaffeemaschine in DHL-Packstation 191"


@pytest.mark.parametrize("dhl_kwargs", [{"station": "77"}, {"at": "2026-12-01T12:00:00+01:00"}])
def test_other_station_or_time_is_no_duplicate(dhl_kwargs):
    visible, hidden = split_duplicates([pair("amazon", "A"), pair("dhl", "D", **dhl_kwargs)], True)
    assert len(visible) == 2 and not hidden


def test_live_status_text_provides_station():
    live = pair("dhl", "D", station="", description="", status_text="Die Sendung liegt in der PACKSTATION bereit.")
    assert ids(split_duplicates([pair("amazon", "A"), live], True)[1]) == ["A"]


def test_only_as_many_hidden_as_dhl_and_no_guessed_names():
    items = [pair("amazon", "A1"), pair("amazon", "A2", description="Buch"), pair("dhl", "D")]
    visible, hidden = split_duplicates(items, True)
    assert len(hidden) == 1 and len(visible) == 2
    assert next(s for s in visible if s.provider == "dhl").description == "DHL-Packstation 191"


def test_own_description_is_kept():
    visible, _ = split_duplicates([pair("amazon", "A"), pair("dhl", "D", description="Geschenk Oma")], True)
    assert visible[0].description == "Geschenk Oma"


def test_disabled_shows_both_again():
    items = [pair("amazon", "A", duplicate_of="dhl:D"), pair("dhl", "D")]
    visible, hidden = split_duplicates(items, False)
    assert len(visible) == 2 and not hidden and items[0].duplicate_of == ""


def _mail(box, name, sender, subject, body, when):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = sender, "max@example.org", subject, format_datetime(when)
    m.set_content(body)
    (box / name).write_bytes(bytes(m))


def _run(paths, box, hide):
    settings = config.defaults()
    settings["general"]["mock_mode"] = False
    settings["mqtt"]["enabled"] = False
    settings["email"].update({"enabled": True, "source": "eml_dir", "eml_dir": str(box)})
    settings["providers"]["amazon"]["hide_at_packstation"] = hide
    settings["providers"]["dhl"]["public_tracking"] = False
    paths.settings_file.write_text(json.dumps(settings))
    engine.run(paths, config.load(paths), force=True)
    return json.loads(paths.state_file.read_text())


def test_packstation_end_to_end(plugin_root, tmp_path):
    box = tmp_path / "inbox"
    box.mkdir()
    now = datetime.now(timezone.utc)
    _mail(box, "1.eml", "Amazon <pickup-point@amazon.de>", "Paket zur Abholung bereit: DHL Packstation 191", ORDER,
          now - timedelta(hours=5))
    _mail(box, "2.eml", "DHL <packstation@dhl.de>", "Ihre Sendung ist abholbereit",
          "Ihre Sendung liegt in der Packstation 191\nSendungsnummer 00340434000000000001", now - timedelta(hours=4))
    assert _run(plugin_root, box, False)["summary"]["pickup_ready"] == 2

    state = _run(plugin_root, box, True)
    assert state["summary"]["pickup_ready"] == state["summary"]["active"] == 1
    assert [s["provider"] for s in state["shipments"]] == ["dhl"]
    assert "302-0000000-0000009" not in str(dict(mqtt.messages(state, "p")).get("p/slot/2/tracking_number"))

    # DHL ist zugestellt, die „Abgeholt“-Mail von Amazon fehlt noch: Amazon darf nicht wieder auftauchen
    _mail(box, "3.eml", "DHL <noreply@dhl.de>", "Ihre Sendung wurde zugestellt",
          "Sendungsnummer 00340434000000000001", now - timedelta(hours=1))
    state = _run(plugin_root, box, True)
    assert (state["summary"]["active"], state["summary"]["delivered_today"] <= 1) == (0, True)
    state["shipments"] = []  # DHL-Sendung bereits aufgeräumt
    plugin_root.state_file.write_text(json.dumps(state))
    for name in ("2.eml", "3.eml"):
        (box / name).unlink()
    assert _run(plugin_root, box, True)["summary"]["active"] == 0

    assert _run(plugin_root, box, False)["summary"]["pickup_ready"] == 1  # Schalter aus: wieder sichtbar


def test_collected_mail_finishes_shipment(plugin_root, tmp_path):
    box = tmp_path / "inbox"
    box.mkdir()
    now = datetime.now(timezone.utc)
    _mail(box, "1.eml", "pickup-point@amazon.de", "Paket zur Abholung bereit: DHL Packstation 191", ORDER,
          now - timedelta(minutes=2))
    assert _run(plugin_root, box, False)["summary"]["active"] == 1
    _mail(box, "2.eml", "pickup-point@amazon.de", "Abgeholt: Kaffeemaschine", ORDER, now)
    state = _run(plugin_root, box, False)
    assert state["summary"]["active"] == 0 and state["shipments"][0]["status"] == "delivered"
