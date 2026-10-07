"""Amazon-/Mail-Datumslogik: Status und Liefertermin werden getrennt behandelt (Regression 06.10.2026).

Beobachtet: Amazon-Mails am Abend („Versendet“, Lieferung am Folgetag) wurden als „In Zustellung“ geführt bzw.
konnten als „kommt heute“ erscheinen. Regeln:
- „kommt heute“ nur, wenn der Termin dem heutigen Tag (Europe/Berlin) entspricht, „kommt morgen“ bei +1 Tag
- relative Angaben („morgen“) werden sofort anhand des Mailzeitpunkts in ein festes Datum umgerechnet
- „In Zustellung“ ohne Datum setzt keinen Termin und überschreibt keinen bekannten zukünftigen Termin
"""
import logging
from datetime import date

from pakettracker.models import Shipment, Status
from pakettracker.outputs import snapshot
from pakettracker.providers.amazon import AmazonProvider
from pakettracker.providers.base import extract_eta, status_from_keywords
from pakettracker.providers.mailparse import parse_carrier_email
from pakettracker.providers.dpd import DpdProvider
from pakettracker.sources.mail import Mail

EVENING = "2026-10-06T21:30:00+02:00"      # 06.10.2026, 21:30 Europe/Berlin
EVENING_UTC = "2026-10-06T22:30:00+00:00"  # 07.10.2026, 00:30 Europe/Berlin – schon der Folgetag
DAY1, DAY2 = date(2026, 10, 6), date(2026, 10, 7)


def amazon(subject: str, text: str, when: str = EVENING, order: str = "302-1234567-7654321") -> Shipment:
    provider = AmazonProvider({"sender_domains": "amazon.de"}, False, logging.getLogger("test.amazon"))
    [shipment] = provider.parse_email(Mail(sender="versandbestaetigung@amazon.de", subject=subject,
                                           text=f"{text}\nBestellnr. {order}", date=when, message_id=subject + text))
    return shipment


def slot_text(shipment: Shipment, today: date) -> str:
    snap = snapshot.build([shipment], ["amazon"], 1, False, today=today)
    return snap["slots"][0]["eta_text"]


# --- 1.–3.: Anzeige hängt nur am Termin, nicht am Status ------------------------------------------------------
def test_out_for_delivery_with_date_today_shows_today():
    s = amazon("In Zustellung: „Kaffeebecher“", "Ihr Paket wird heute zugestellt.", when="2026-10-07T08:10:00+02:00")
    assert s.status == Status.OUT_FOR_DELIVERY and s.eta == "2026-10-07"
    assert slot_text(s, DAY2) == "kommt heute"


def test_out_for_delivery_with_date_tomorrow_shows_tomorrow():
    s = amazon("In Zustellung: „Kaffeebecher“", "Ihr Paket ist in Zustellung.\nLieferung morgen")
    assert s.status == Status.OUT_FOR_DELIVERY and s.eta == "2026-10-07"
    assert slot_text(s, DAY1) == "kommt morgen"
    assert slot_text(s, DAY2) == "kommt heute"            # am Folgetag automatisch „heute“


def test_evening_mail_for_next_day_never_shows_today():
    s = amazon("In Zustellung: „Kaffeebecher“", "Heute in Zustellung? Zustellung voraussichtlich Mittwoch, 7. Oktober")
    assert s.eta == "2026-10-07"                          # ausdrückliches Datum schlägt das Wort „heute“
    assert slot_text(s, DAY1) == "kommt morgen"
    assert s.eta_text(DAY1) != "kommt heute"


def test_evening_mail_in_utc_uses_berlin_day():
    """Mail 22:30 UTC = 00:30 Berlin am 07.10.: „morgen“ meint dann den 08.10."""
    s = amazon("Versendet: „Kaffeebecher“", "Lieferung morgen", when=EVENING_UTC)
    assert s.eta == "2026-10-08"


# --- 4.: Status überschreibt keinen bekannten zukünftigen Termin ------------------------------------------------
def test_out_for_delivery_without_date_keeps_known_future_eta():
    known = amazon("Versendet: „Kaffeebecher“", "Zustellung voraussichtlich: Freitag, 9. Oktober", when="2026-10-05T18:00:00+02:00")
    assert known.eta == "2026-10-09"
    later = amazon("In Zustellung: „Kaffeebecher“", "Ihr Paket ist unterwegs zu Ihnen.")
    assert later.status == Status.OUT_FOR_DELIVERY and later.eta == ""     # kein blindes „heute“
    known.merge(later)
    assert known.status == Status.OUT_FOR_DELIVERY and known.eta == "2026-10-09"


def test_carrier_mail_in_delivery_without_date_sets_no_eta():
    provider = DpdProvider({}, False, logging.getLogger("test.dpd"))
    [s] = parse_carrier_email(provider, Mail(sender="noreply@dpd.de", subject="Ihr Paket ist in Zustellung",
                                             text="Paketnummer: 01234567890123", date=EVENING, message_id="x"))
    assert s.status == Status.OUT_FOR_DELIVERY and s.eta == ""
    [s] = parse_carrier_email(provider, Mail(sender="noreply@dpd.de", subject="Ihr Paket kommt heute",
                                             text="Paketnummer: 01234567890123", date="2026-10-07T07:00:00+02:00",
                                             message_id="y"))
    assert s.eta == "2026-10-07"                          # ausdrücklich „heute“ bleibt heute


# --- 5.: relative Angaben werden sofort absolut ------------------------------------------------------------------
def test_relative_tomorrow_becomes_absolute_date():
    s = amazon("Versendet: „Kaffeebecher“", "Lieferung morgen")
    assert s.eta == "2026-10-07" and "morgen" not in s.eta
    assert extract_eta("Lieferung morgen", DAY1) == "2026-10-07"
    assert extract_eta("Ihr Paket wird morgen zugestellt.", DAY1) == "2026-10-07"


# --- Status aus dem Mailtext ------------------------------------------------------------------------------------
def test_shipped_mail_with_future_delivery_hint_is_in_transit():
    """Real beobachtet: „Versendet“ + „Wir benachrichtigen Sie, sobald Ihr Paket in Zustellung ist“."""
    s = amazon("Versendet: „Kaffeebecher“", "Ihr Paket wurde versendet.\nLieferung morgen\n"
                                        "Wir benachrichtigen Sie, sobald Ihr Paket in Zustellung ist.")
    assert s.status == Status.IN_TRANSIT and s.eta == "2026-10-07"


def test_future_delivery_sentence_is_not_delivered():
    assert status_from_keywords("Ihr Paket wird morgen zugestellt.") is None
    assert status_from_keywords("Ihr Paket wird heute zugestellt.") == Status.OUT_FOR_DELIVERY
    assert status_from_keywords("Ihr Paket wurde zugestellt.") == Status.DELIVERED
    assert status_from_keywords("Versendet: Ihre Bestellung") == Status.IN_TRANSIT


def test_delivered_mail_unchanged():
    s = amazon("Geliefert: „Kaffeebecher“", "Ihr Paket wurde zugestellt.", when="2026-10-07T11:42:00+02:00")
    assert s.status == Status.DELIVERED
