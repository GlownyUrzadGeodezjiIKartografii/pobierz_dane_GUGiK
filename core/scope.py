# -*- coding: utf-8 -*-
"""
Zakres → zapytania WFS. Wspólne dla panelu i algorytmów Processing.

Wszystkie geometrie w EPSG:2180.
"""
import re
from typing import Optional

from qgis.core import QgsGeometry, QgsWkbTypes

from . import filters, log
from .catalog import Source
from .tasks import Query
from ..qt_compat import GEOM_POLYGON

ID_BATCH = 10            # identyfikatorów w jednym zapytaniu
MAX_EXACT_COORDS = 100   # do tylu wierzchołków filtr ma dokładny kształt
MIN_BUFFER = 0.01        # [m] punkt / linia bez bufora: wąski pas, w który trafiają przecinane obiekty
BUFFER_SEGMENTS = 8      # odcinków na ćwiartkę łuku bufora


def normalize_teryt(text: str) -> str:
    """'1465011' → '146501_1' (gmina wpisana bez podkreślenia); reszta bez zmian."""
    text = (text or "").strip()
    if len(text) == 7 and text.isdigit():
        return f"{text[:6]}_{text[6]}"
    return text


def split_ids(text: str) -> list:
    """Identyfikatory z tekstu: rozdzielone nową linią, przecinkiem, średnikiem lub spacją."""
    return [t for t in re.split(r"[\s,;]+", text or "") if t]


def id_queries(source: Source, ids: list) -> list:
    return [Query(filters.ids(source.id_field, ids[i:i + ID_BATCH]),
                  label=f"ID {i + 1}–{min(i + ID_BATCH, len(ids))}")
            for i in range(0, len(ids), ID_BATCH)]


def bounded_spatial(geom_field: str, g: QgsGeometry) -> str:
    """
    Filtr przestrzenny o ograniczonym rozmiarze: do MAX_EXACT_COORDS wierzchołków
    dokładny kształt, więcej – otoczka wypukła, a gdy i ona jest za duża – prostokąt.
    Zawsze obejmuje całą geometrię, więc razem z przycięciem po pobraniu
    (Query.clip_geom) daje dokładny wynik. Granica gminy czy powiatu z PRG ma
    tysiące wierzchołków – wpisana wprost do zapytania GET daje adres ponad 100 KB,
    który serwer odrzuca (zrywa połączenie).
    """
    if g.constGet().nCoordinates() <= MAX_EXACT_COORDS:
        return filters.spatial(geom_field, g.asWkt(), use_bbox=False)
    hull = g.convexHull()
    if hull.constGet().nCoordinates() <= MAX_EXACT_COORDS:
        return filters.spatial(geom_field, hull.asWkt(), use_bbox=False)
    return filters.spatial(geom_field, g.asWkt(), use_bbox=True)


def scope_geometries(geoms: list, distance: float = 0.0) -> list:
    """
    Geometrie zakresu z obiektów warstwy (EPSG:2180) z buforem `distance` metrów.
    Punkty i linie bez bufora dostają bufor MIN_BUFFER – zapytanie i przycięcie
    zawsze działają na poligonach, a wynik to obiekty, które punkt / linia przecina.
    Puste geometrie są pomijane.
    """
    out = []
    for g in geoms:
        if g is None or g.isNull() or g.isEmpty():
            continue
        polygon = QgsWkbTypes.geometryType(g.wkbType()) == GEOM_POLYGON
        d = distance if distance > 0 else (0.0 if polygon else MIN_BUFFER)
        if d > 0:
            g = g.buffer(d, BUFFER_SEGMENTS)
        if g is not None and not g.isNull() and not g.isEmpty():
            out.append(g)
    return out


def geometry_queries(source: Source, geoms: list, label: str) -> list:
    """
    Zapytanie na każdą geometrię (filtr jak w bounded_spatial), zawsze
    z przycięciem po pobraniu, więc wynik odpowiada dokładnie geometrii.
    """
    queries = []
    for i, g in enumerate(geoms):
        name = f"{label} #{i + 1}" if len(geoms) > 1 else label
        queries.append(Query(bounded_spatial(source.geom_field, g), clip_geom=g, label=name,
                             rect=g.boundingBox()))
    return queries


def teryt_query(source: Source, teryt: str, boundary: QgsGeometry, precise: bool = False,
                touching: bool = False) -> Query:
    """
    Jednostka administracyjna: granica PRG + (gdy źródło ma pole TERYT) filtr po kodzie.

    Źródła przycinane lokalnie (PRG, PRNG, adresy): prostokąt otaczający + przycięcie do
    granicy – domyślnie zostają obiekty mające część wewnątrz jednostki; touching=True
    dołącza też obiekty tylko styczne do granicy (np. sąsiednie gminy z warstwy gmin).

    Źródła z polem TERYT (EGiB, RCN): kod wybiera dokładnie obiekty jednostki
      precise=False – prostokąt otaczający + kod,
      precise=True  – zapytanie zawężone do kształtu jednostki (bounded_spatial) + kod;
                      przycięcie tylko z „dotyka” – o przynależności decyduje kod, a granice
                      działek i PRG nie są uzgodnione co do centymetra.
    touching=True dla EGiB/RCN: bez filtra po kodzie (kod zawsze wyklucza sąsiadów) –
    obiekty jednostki i sąsiadów stycznych do granicy lub na nią nachodzących.
    """
    rect = boundary.boundingBox()
    if source.clip_locally:
        return Query(filters.spatial(source.geom_field, boundary.asWkt(), use_bbox=True),
                     clip_geom=boundary, label=teryt, rect=rect, touching=touching)
    if touching:
        return Query(bounded_spatial(source.geom_field, boundary), clip_geom=boundary, label=teryt,
                     rect=rect, touching=True)
    code = filters.attribute(source.teryt_field, teryt, like=True)
    if not precise:
        return Query(filters.combine([filters.spatial(source.geom_field, boundary.asWkt()), code]),
                     label=teryt, rect=rect, extra_filter=code)
    return Query(filters.combine([bounded_spatial(source.geom_field, boundary), code]),
                 clip_geom=boundary, label=teryt, rect=rect, extra_filter=code, touching=True)


def rect_query(source: Source, geom: QgsGeometry, label: str) -> Query:
    """Prostokąt (widok mapy, narysowany prostokąt) – z zasięgiem do dzielenia na kafle."""
    return Query(filters.spatial(source.geom_field, geom.asWkt()), label=label, rect=geom.boundingBox())


def boundary(teryt: str) -> Optional[QgsGeometry]:
    """Granica jednostki z PRG, synchronicznie (do użycia w wątku roboczym)."""
    from .tasks import _close
    from ..prg_client import PRGClient
    client = PRGClient()
    try:
        geom = client.get_boundary_geometry(teryt)
    except Exception as exc:
        log.warning(f"[PRG] {teryt}: {exc}")
        geom = None
    finally:
        _close(client.session)
    return geom if geom is not None and not geom.isEmpty() else None
