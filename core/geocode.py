# -*- coding: utf-8 -*-
"""
Usługa geokodowania GUGiK (UUG, services.gugik.gov.pl/uug) – punkt adresowy z PRG
dla adresu wpisanego tekstem, np. „Warszawa, Wspólna 2”.

    ?request=GetAddress&address=Warszawa, Wspólna 2
    → {"results": {"1": {"city": …, "street": …, "number": …, "x": "637933.2", "y": "486653.98", …}}}
Współrzędne w EPSG:2180 (x = E, y = N). Brak wyniku: "results": null.
"""
import json
from dataclasses import dataclass

from . import net
from .i18n import tr

UUG_URL = "https://services.gugik.gov.pl/uug/"


@dataclass
class Address:
    label: str          # „Warszawa, ulica Wspólna 2 (00-505)”
    x: float            # EPSG:2180, E
    y: float            # EPSG:2180, N
    teryt: str = ""     # gmina
    unit: str = ""      # „mazowieckie, Warszawa” – do rozróżnienia jednakowych adresów


def _unit(jednostka: str) -> str:
    """'{Polska,mazowieckie,Warszawa,Warszawa}' → 'mazowieckie, Warszawa'."""
    parts = [p.strip() for p in (jednostka or "").strip("{}").split(",") if p.strip()]
    parts = parts[1:] if parts and parts[0].lower() == "polska" else parts
    out = []
    for p in parts:
        if not out or out[-1] != p:
            out.append(p)
    return ", ".join(out[:3])


def parse(text: str) -> list:
    """Lista Address z odpowiedzi UUG (pusta, gdy adresu nie znaleziono)."""
    try:
        data = json.loads(text or "")
    except ValueError as exc:
        raise RuntimeError(tr("Nieoczekiwana odpowiedź usługi geokodowania")) from exc
    results = data.get("results") if isinstance(data, dict) else None
    if not results:
        return []
    items = results.values() if isinstance(results, dict) else results
    out = []
    for r in items:
        try:
            x, y = float(r["x"]), float(r["y"])
        except (KeyError, TypeError, ValueError):
            continue
        place = r.get("city") or ""
        street = r.get("street") or ""
        number = r.get("number") or ""
        label = ", ".join(p for p in (place, f"{street} {number}".strip()) if p)
        if r.get("code"):
            label += f" ({r['code']})"
        out.append(Address(label, x, y, str(r.get("teryt") or ""), _unit(r.get("jednostka") or "")))
    return out


def find(session, address: str, url: str = UUG_URL, timeout: int = 30) -> list:
    """Punkty adresowe dla tekstu adresu (miejscowość, ulica numer)."""
    resp = net.get(session, url, {"request": "GetAddress", "address": address.strip()}, timeout=timeout)
    return parse(resp.text)
