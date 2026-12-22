# -*- coding: utf-8 -*-
"""
Działka wskazana na mapie – osobna ikona na pasku narzędzi, bez otwierania panelu.

Kliknięcie: punkt → ULDK (tylko identyfikator działki) → usługa zbiorcza EGiB
(pełne atrybuty) → warstwa działek z ustawień zapisu panelu (krok 3). Kolejne
kliknięcia dopisują działki do tej samej warstwy; działka już obecna nie jest dublowana.
"""
from qgis.core import (
    Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsGeometry, QgsProject, QgsSettings,
)
from qgis.gui import QgsMapToolEmitPoint
from qgis.PyQt.QtCore import Qt

from . import tr
from ..core import catalog, filters, layers, log, net, tasks

EPSG2180 = "EPSG:2180"


def output_from_settings() -> layers.Output:
    """Zapis jak w kroku 3 panelu, ale zawsze do jednej warstwy (kolejne kliknięcia dopisują)."""
    load_style = QgsSettings().value(f"{layers.SETTINGS_PREFIX}/load_style", True, type=bool)
    out = layers.Output.from_settings(load_style)
    out.separate = False
    return out


def parcel_queries(source, parcel_ids: list) -> list:
    """Zapytanie po identyfikatorach działek (z ULDK) do usługi zbiorczej."""
    label = ", ".join(parcel_ids)
    return [tasks.Query(filters.ids(source.id_field, parcel_ids), label=label)]


class ParcelPointTool(QgsMapToolEmitPoint):
    """Klik lewym przyciskiem → `callback(QgsPointXY w układzie mapy)`; narzędzie zostaje aktywne."""

    def __init__(self, canvas, callback):
        super().__init__(canvas)
        self.callback = callback
        self.setCursor(Qt.CursorShape.CrossCursor)

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.callback(self.toMapCoordinates(e.pos()))


class QuickParcel:
    """Pobieranie działki wskazanej na mapie; używane przez ikonę na pasku narzędzi."""

    def __init__(self, iface):
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.tool = ParcelPointTool(self.canvas, self.at_point)
        self.running = []           # referencje do zadań do ich końca

    # ------------------------------------------------------------------ narzędzie

    def activate(self, action=None) -> None:
        if action is not None:
            self.tool.setAction(action)    # odznaczenie ikony przy zmianie narzędzia
        self.canvas.setMapTool(self.tool)
        self.notify(tr("Kliknij działkę na mapie – zostanie pobrana z usługi zbiorczej EGiB."),
                    Qgis.MessageLevel.Info, 4)

    def shutdown(self) -> None:
        for task in list(self.running):
            try:
                task.cancel()
            except RuntimeError:
                pass
        self.running.clear()
        if self.canvas.mapTool() is self.tool:
            self.canvas.unsetMapTool(self.tool)

    def notify(self, text: str, level=Qgis.MessageLevel.Info, duration: int = 6) -> None:
        self.iface.messageBar().pushMessage(tr("Pobierz dane GUGiK"), text, level=level, duration=duration)

    def _run(self, task, on_done) -> None:
        from qgis.core import QgsApplication
        self.running.append(task)

        def forget(*_):
            if task in self.running:
                self.running.remove(task)
        task.done.connect(on_done)
        task.taskCompleted.connect(forget)
        task.taskTerminated.connect(forget)
        QgsApplication.taskManager().addTask(task)

    # ------------------------------------------------------------------ punkt → id → dane

    def at_point(self, point) -> None:
        """Punkt w układzie mapy → identyfikator z ULDK → pobranie z usługi zbiorczej."""
        g = QgsGeometry.fromPointXY(point)
        crs = self.canvas.mapSettings().destinationCrs()
        target = QgsCoordinateReferenceSystem(EPSG2180)
        if crs.isValid() and crs != target:
            g.transform(QgsCoordinateTransform(crs, target, QgsProject.instance()))
        p = g.asPoint()
        task = tasks.parcel_at(p.x(), p.y())

        def done(parcel_id):
            if parcel_id is None:
                self.notify(tr("ULDK nie odpowiada: ") + net.friendly(task.error), Qgis.MessageLevel.Warning)
            elif not parcel_id:
                self.notify(tr("W tym miejscu nie ma działki ewidencyjnej."), Qgis.MessageLevel.Warning)
            else:
                self.download([parcel_id])
        self._run(task, done)

    def download(self, parcel_ids: list) -> None:
        source = catalog.egib_dzialki()
        out = output_from_settings()
        label = ", ".join(parcel_ids)
        writer = layers.StreamWriter(source, out, scope=tr("działka ") + label)
        task = tasks.WfsDownloadTask(source, parcel_queries(source, parcel_ids), stream=True,
                                     description=tr("Działka ") + label)
        geoms = []
        failure = []

        def batch(b):
            if failure:
                return
            try:
                writer.append(b.features, b.prepared)
            except Exception as exc:
                failure.append(str(exc))
                log.error(f"[Działka] zapis nieudany: {exc}")
                return
            for f in b.features:
                g = f["geom"]
                geoms.append(QgsGeometry(g) if isinstance(g, QgsGeometry) else QgsGeometry.fromWkt(g))
        task.batch_ready.connect(batch)

        def done(result):
            if failure:
                self.notify(tr("Nie udało się zapisać działki: ") + failure[0], Qgis.MessageLevel.Critical)
                return
            if result.features:
                batch(tasks.Batch(result.features, result.prepared))
            written = writer.finish()
            if result.errors and not result.count:
                self.notify(tr("Błąd usługi zbiorczej EGiB: ") + result.errors[0][1][:200],
                            Qgis.MessageLevel.Critical)
                return
            if not result.count:
                self.notify(tr("Działki {0} nie ma w usłudze zbiorczej EGiB (powiat mógł jej nie "
                               "udostępnić) – spróbuj usług powiatowych w panelu.").format(label),
                            Qgis.MessageLevel.Warning, 10)
                return
            names = ", ".join(lyr.name() for lyr in written)
            if writer.total:
                self.notify(tr("Działka {0} → {1}").format(label, names), Qgis.MessageLevel.Success)
            else:
                self.notify(tr("Działka {0} jest już w warstwie {1}.").format(label, names))
            self._flash(geoms)
        self._run(task, done)

    def _flash(self, geoms: list) -> None:
        """Mignięcie pobranej działki na mapie."""
        geoms = [g for g in geoms if not g.isNull() and not g.isEmpty()]
        if geoms:
            try:
                self.canvas.flashGeometries(geoms, QgsCoordinateReferenceSystem(EPSG2180))
            except (AttributeError, TypeError):
                pass
