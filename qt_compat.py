# -*- coding: utf-8 -*-
"""
Wspólne stałe i drobne różnice QGIS 3.30+ (Qt5) ↔ QGIS 4 (Qt6).

Minimalna wersja to QGIS 3.30. Różnice, które trzeba tu wyrównać:
  • typ pola QgsField: QMetaType.Type od QGIS 3.38, wcześniej QVariant.Type
    (podanie QMetaType w 3.30–3.36 kończy się „QgsField(): unexpected type 'Type'”),
  • Qgis.LayerFilter od QGIS 3.34, wcześniej QgsMapLayerProxyModel.PolygonLayer,
  • miejsce QAction i sygnatura QDomDocument.setContent (Qt5 ↔ Qt6).
"""
from qgis.core import Qgis
from qgis.PyQt.QtCore import QMetaType
from qgis.PyQt.QtXml import QDomDocument

QGIS_338 = Qgis.QGIS_VERSION_INT >= 33800

# ---------------------------------------------------------------- QAction
try:  # Qt6 (oraz nowsze QGIS 3 udostępniające alias)
    from qgis.PyQt.QtGui import QAction  # noqa: F401
except ImportError:  # Qt5
    from qgis.PyQt.QtWidgets import QAction  # noqa: F401

# ------------------------------------------------------- typy pól (QgsField)
# QgsField(nazwa, typ) i QgsField.type(): od QGIS 3.38 QMetaType.Type, wcześniej QVariant.Type.
if QGIS_338:
    FIELD_STRING = QMetaType.Type.QString
    FIELD_DOUBLE = QMetaType.Type.Double
    FIELD_INT = QMetaType.Type.Int
    FIELD_LONGLONG = QMetaType.Type.LongLong
    FIELD_UINT = QMetaType.Type.UInt
    FIELD_ULONGLONG = QMetaType.Type.ULongLong
else:  # QGIS 3.30–3.36 (zawsze Qt5)
    from qgis.PyQt.QtCore import QVariant
    FIELD_STRING = QVariant.String
    FIELD_DOUBLE = QVariant.Double
    FIELD_INT = QVariant.Int
    FIELD_LONGLONG = QVariant.LongLong
    FIELD_UINT = QVariant.UInt
    FIELD_ULONGLONG = QVariant.ULongLong
FIELD_INTEGER_TYPES = (FIELD_INT, FIELD_LONGLONG, FIELD_UINT, FIELD_ULONGLONG)

# ------------------------------------------------------- geometrie i warstwy
GEOM_POLYGON = Qgis.GeometryType.Polygon
GEOM_LINE = Qgis.GeometryType.Line
GEOM_POINT = Qgis.GeometryType.Point
WKB_POLYGON = Qgis.WkbType.Polygon
WKB_MULTIPOLYGON = Qgis.WkbType.MultiPolygon
LAYER_VECTOR = Qgis.LayerType.Vector
if hasattr(Qgis, "LayerFilter"):  # QGIS 3.34+
    LAYER_FILTER_POLYGON = Qgis.LayerFilter.PolygonLayer
    LAYER_FILTER_GEOMETRY = Qgis.LayerFilter.HasGeometry
else:  # QGIS 3.30–3.32
    from qgis.core import QgsMapLayerProxyModel
    LAYER_FILTER_POLYGON = QgsMapLayerProxyModel.PolygonLayer
    LAYER_FILTER_GEOMETRY = QgsMapLayerProxyModel.HasGeometry


# ------------------------------------------------------------- QDomDocument
def dom_set_content(doc: QDomDocument, content) -> bool:
    """
    Wczytuje XML do QDomDocument z przetwarzaniem przestrzeni nazw.
    Zwraca True przy powodzeniu.

    PyQt5 / starsze Qt6: setContent(data, True) -> (bool, msg, line, col)
    Qt >= 6.5:           setContent(data, ParseOption) -> ParseResult
    """
    parse_option = getattr(QDomDocument, "ParseOption", None)
    if parse_option is not None and hasattr(parse_option, "UseNamespaceProcessing"):
        res = doc.setContent(content, parse_option.UseNamespaceProcessing)
    else:
        res = doc.setContent(content, True)
    if isinstance(res, tuple):
        return bool(res[0])
    if hasattr(res, "errorMessage"):
        return not res.errorMessage
    return bool(res)
