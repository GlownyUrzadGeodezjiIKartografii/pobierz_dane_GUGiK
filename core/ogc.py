# -*- coding: utf-8 -*-
"""
Klient OGC API – Features (ogcapi.geoportal.gov.pl) dla skorowidzów paczek.

Zapytania i wyniki w EPSG:2180. Serwer GUGiK trzyma się kolejności osi z definicji
EPSG (północ, wschód) – zarówno w `bbox` z `bbox-crs`, jak i we współrzędnych
odpowiedzi – więc oba miejsca zamieniamy na kolejność QGIS (x = wschód, y = północ).
Filtry po atrybutach i `skipGeometry` usługa ignoruje; stronę ogranicza do 100 obiektów.
"""
import json

from qgis.core import QgsGeometry, QgsRectangle

from . import log, net

CRS_2180 = "http://www.opengis.net/def/crs/EPSG/0/2180"
PAGE_LIMIT = 100
MAX_PAGES = 50          # zabezpieczenie przed zapętlonym linkiem „next”


def bbox_param(rect: QgsRectangle) -> str:
    """Prostokąt QGIS (x = wschód) jako `bbox` w kolejności osi EPSG:2180 (północ, wschód)."""
    return ",".join(f"{v:.2f}" for v in (rect.yMinimum(), rect.xMinimum(),
                                         rect.yMaximum(), rect.xMaximum()))


def _swap(coords):
    if coords and isinstance(coords[0], (int, float)):
        return [coords[1], coords[0], *coords[2:]]
    return [_swap(c) for c in coords]


def geometry(geojson: dict) -> QgsGeometry:
    """Geometria GeoJSON z odpowiedzi (północ, wschód) → QgsGeometry (wschód, północ)."""
    if not geojson or not geojson.get("coordinates"):
        return QgsGeometry()
    from osgeo import ogr
    swapped = dict(geojson, coordinates=_swap(geojson["coordinates"]))
    g = ogr.CreateGeometryFromJson(json.dumps(swapped))
    return QgsGeometry.fromWkt(g.ExportToWkt()) if g is not None else QgsGeometry()


def items(session, url: str, collection: str, rect: QgsRectangle, is_canceled=lambda: False) -> list:
    """
    Wszystkie obiekty kolekcji przecinające prostokąt: [{'geom': QgsGeometry, 'attrs': dict}].
    Kolejne strony z linku „next”.
    """
    next_url = f"{url}/collections/{collection}/items"
    params = {"f": "json", "limit": PAGE_LIMIT, "bbox": bbox_param(rect),
              "bbox-crs": CRS_2180, "crs": CRS_2180}
    out = []
    for _ in range(MAX_PAGES):
        if is_canceled():
            break
        data = net.get(session, next_url, params, timeout=120).json()
        if "features" not in data:
            raise RuntimeError(data.get("description") or data.get("title") or str(data)[:200])
        for f in data["features"]:
            out.append({"geom": geometry(f.get("geometry")), "attrs": dict(f.get("properties") or {})})
        nxt = [lk["href"] for lk in data.get("links", []) if lk.get("rel") == "next"]
        if not nxt or not data["features"]:
            break
        next_url, params = nxt[0], None
    else:
        log.warning(f"[OGC] {collection}: przerwano po {MAX_PAGES} stronach")
    return out
