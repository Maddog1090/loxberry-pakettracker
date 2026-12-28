"""Amazon-Pakete an DHL-Packstationen nur einmal anzeigen (Einstellung „Nur DHL anzeigen“, seit 1.1.1).

Amazon („Paket zur Abholung bereit: DHL Packstation 191“) nennt keine DHL-Sendungsnummer, DHL nennt weder
Amazon noch die Bestellnummer. Zugeordnet wird deshalb nur, wenn beide Sendungen abholbereit sind, an einer
Packstation liegen (bei bekannter Nummer: an derselben) und die Meldungen zeitlich nah beieinander liegen.

Jede DHL-Sendung verdeckt höchstens eine Amazon-Sendung. Die Zuordnung wird gespeichert (`duplicate_of`), damit
das Amazon-Paket nicht wieder auftaucht, sobald die DHL-Sendung zugestellt oder bereits aufgeräumt ist.
"""
from __future__ import annotations

import re
from datetime import timedelta

from .models import Shipment, Status, parse_ts

_STATION = re.compile(r"\bPackstation\b(?:\s*(?:Nr\.?\s*)?(\d{2,4})\b)?", re.I)
MAX_DISTANCE = timedelta(days=3)
DHL_LABEL = "DHL-Packstation"


def station_number(text: str) -> str:
    """Nummer der ersten Packstation im Text, sonst leer."""
    return next((m.group(1) for m in _STATION.finditer(text or "") if m.group(1)), "")


def _station(s: Shipment) -> str | None:
    """Packstationsnummer, "" = Packstation ohne bekannte Nummer, None = keine Packstation."""
    text = f"{s.status_text}\n{s.description}"
    number = s.pickup_station or station_number(text)
    return number if number or _STATION.search(text) else None


def _waiting(s: Shipment) -> bool:
    return s.status == Status.PICKUP_READY and _station(s) is not None


def _distance(a: Shipment, b: Shipment) -> timedelta:
    first, second = parse_ts(a.last_update), parse_ts(b.last_update)
    return abs(first - second) if first and second else timedelta(0)


def _matches(amazon: Shipment, dhl: Shipment) -> bool:
    a, d = _station(amazon), _station(dhl)
    return (not a or not d or a == d) and _distance(amazon, dhl) <= MAX_DISTANCE


def _name_dhl(dhl: Shipment, amazon: Shipment) -> None:
    """Artikelname in die DHL-Sendung übernehmen – eigene Beschreibungen bleiben unangetastet."""
    if dhl.description and not dhl.description.startswith(DHL_LABEL) and not dhl.has_generic_description:
        return
    name = amazon.description
    if not name or _STATION.search(name):
        return
    if not name.startswith("Amazon"):
        name = f"Amazon: {name}"
    station = _station(dhl) or _station(amazon)
    dhl.description = f"{name} in {DHL_LABEL}{' ' + station if station else ''}"


def split_duplicates(shipments: list[Shipment], enabled: bool) -> tuple[list[Shipment], list[Shipment]]:
    """(sichtbare, verdeckte) Sendungen. enabled=False hebt bestehende Zuordnungen auf."""
    amazon = [s for s in shipments if s.provider == "amazon"]
    if not enabled:
        for s in amazon:
            s.duplicate_of = ""
        return shipments, []

    waiting_dhl = [s for s in shipments if s.provider == "dhl" and _waiting(s)]
    waiting_amazon = [s for s in amazon if _waiting(s)]
    taken = {s.duplicate_of for s in amazon if s.duplicate_of}
    for s in sorted(waiting_amazon, key=lambda x: x.last_update):
        if s.duplicate_of:
            continue
        candidates = [d for d in waiting_dhl if _matches(s, d)]
        free = [d for d in candidates if d.id not in taken]
        if not free:
            continue
        partner = min(free, key=lambda d: _distance(s, d))
        s.duplicate_of = partner.id
        taken.add(partner.id)
        # Nur bei eindeutiger Zuordnung: ein geratener Artikelname wäre schlimmer als keiner
        if len(candidates) == 1 and sum(_matches(a, partner) for a in waiting_amazon) == 1:
            _name_dhl(partner, s)
    return [s for s in shipments if not s.duplicate_of], [s for s in shipments if s.duplicate_of]
