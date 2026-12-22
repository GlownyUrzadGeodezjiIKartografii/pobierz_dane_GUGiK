# -*- coding: utf-8 -*-
"""
ULDK (uldk.gugik.gov.pl):
  – aktualna lista obrębów jednostki ewidencyjnej
    ?request=GetRegionById&id=022602_1&result=id,commune,region
    →  0
       022602_1.0001|Złotoryja (miasto)|Obręb 1
       …
  – identyfikator działki w punkcie (EPSG:2180, kolejność X=E, Y=N)
    ?request=GetParcelByXY&xy=637000,486000,2180&result=id
    →  0
       146510_8.0503.139/1
Pierwsza linia to status (0 = OK, -1 = brak wyników / błąd).
ULDK służy tylko do znalezienia identyfikatora – dane działki (pełne atrybuty)
pobiera się potem z usługi zbiorczej EGiB.
"""
from . import net
from .i18n import tr

ULDK_URL = "https://uldk.gugik.gov.pl/"
ENABLED = True      # testy wyłączają zapytania do prawdziwej usługi


def parse_regions(text: str) -> list:
    """[(kod obrębu, nazwa obrębu, nazwa jednostki)]; pusta lista dla „-1 …”."""
    lines = [line.strip() for line in (text or "").replace("\r", "").split("\n") if line.strip()]
    if not lines:
        raise RuntimeError(tr("Pusta odpowiedź ULDK"))
    status = lines[0].split()[0]
    if status == "-1":
        return []
    if status != "0":
        raise RuntimeError(tr("Nieoczekiwana odpowiedź ULDK: ") + lines[0][:120])
    out = []
    for line in lines[1:]:
        parts = line.split("|")
        if len(parts) >= 3 and "." in parts[0]:
            out.append((parts[0].strip(), parts[2].strip(), parts[1].strip()))
    return out


def regions(session, jednostka: str, url: str = ULDK_URL, timeout: int = 30) -> list:
    resp = net.get(session, url, {"request": "GetRegionById", "id": jednostka,
                                  "result": "id,commune,region"}, timeout=timeout)
    return parse_regions(resp.text)


def parse_parcel_id(text: str) -> str:
    """Identyfikator działki z odpowiedzi GetParcelByXY; '' gdy w punkcie nie ma działki."""
    lines = [line.strip() for line in (text or "").replace("\r", "").split("\n") if line.strip()]
    if not lines:
        raise RuntimeError(tr("Pusta odpowiedź ULDK"))
    status = lines[0].split()[0]
    if status == "-1":
        return ""
    if status != "0":
        raise RuntimeError(tr("Nieoczekiwana odpowiedź ULDK: ") + lines[0][:120])
    return lines[1].split("|")[0].strip() if len(lines) > 1 else ""


def parcel_id_at(session, x: float, y: float, url: str = ULDK_URL, timeout: int = 30) -> str:
    """Identyfikator działki w punkcie (x=E, y=N w EPSG:2180); '' gdy brak."""
    resp = net.get(session, url, {"request": "GetParcelByXY", "xy": f"{x:.2f},{y:.2f},2180",
                                  "result": "id"}, timeout=timeout)
    return parse_parcel_id(resp.text)
