# -*- coding: utf-8 -*-
"""
Panel wtyczki: trzy kroki (co pobrać → skąd → jak zapisać), przycisk Pobierz
aktywny dopiero przy pełnym wyborze, kolejka zadań na dole.

Panel tylko zbiera wybór i uruchamia zadania z core.tasks; cała praca
sieciowa dzieje się w tle.
"""
import os

from qgis.core import (
    Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsGeometry,
    QgsPointCloudLayer, QgsProject, QgsRasterLayer, QgsSettings,
)
from qgis.PyQt.QtCore import Qt, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDockWidget, QFileDialog, QLabel, QListWidget,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from . import eziudp, tr
from .admin_units import AdminUnits
from .map_tools import PolygonMapTool, RectangleMapTool, make_band, show_geometry
from .widgets import (
    OutputPicker, ScopePicker, SourcePicker, TasksPanel, hint_label, set_state, step_box,
)
from ..core import catalog, filters, layers, log, net, tasks
from ..core import scope as scope_mod
from ..qt_compat import GEOM_POLYGON
from .sheets import SheetsDialog, already_downloaded, format_size

EPSG2180 = "EPSG:2180"
# Powyżej tylu obiektów w jednym zapytaniu wtyczka pyta, zanim zacznie pobierać
LARGE_DOWNLOAD = 100_000
# Tyle plików skorowidza / paczek pobiera się naraz
PARALLEL_FILES = 3
STYLE_SHEET = os.path.join(os.path.dirname(os.path.abspath(__file__)), "style.qss")


def load_style_sheet() -> str:
    """Arkusz stylów panelu (ui/style.qss); pusty, gdy pliku brak."""
    try:
        with open(STYLE_SHEET, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


POINT_CLOUD_EXT = (".copc.laz", ".laz", ".las", ".copc")
# ZIP bez konwersji (np. modele siatkowe OBJ) – tylko zapis w folderze; paczki GML zob. _open_package
SAVE_ONLY_EXT = (".zip",)


def loads_as_layer(path: str) -> bool:
    return not path.lower().endswith(SAVE_ONLY_EXT)


def package_gpkg(zip_path: str) -> str:
    """GeoPackage z warstwami paczki, zapisywany obok archiwum."""
    return os.path.splitext(zip_path)[0] + ".gpkg"


class PD_GUGiKDock(QDockWidget):
    closingPlugin = pyqtSignal()

    def __init__(self, iface=None, parent=None):
        super().__init__(tr("Pobierz dane GUGiK"), parent)
        if iface is None:
            from qgis.utils import iface as qgis_iface
            iface = qgis_iface
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.setObjectName("PD_GUGiKDock")

        self.units = AdminUnits.instance()

        self.running_tasks = []
        self._tag = ""                # fragment nazwy warstwy dla „osobnej warstwy”
        self.map_tool = None
        self._prev_tool = None
        self.band = make_band(self.canvas)
        self._shown = None            # co jest podświetlone: ("rect"|"polygon"|"unit", id)
        self._draw_tools = {}         # "rect" / "polygon" → narzędzie mapy
        self._raster_queue = []
        self._sheets = None           # otwarte okno arkuszy skorowidza
        self._batch = self._new_batch()   # podsumowanie serii zadań do komunikatu na końcu

        self._build()
        self._validate()

    # ================================================================== budowa

    def _build(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(6, 6, 6, 6)

        lay.setSpacing(8)
        self.source_box, bl = step_box(1, tr("Co pobrać"))
        self.sources = SourcePicker()
        bl.addWidget(self.sources)
        lay.addWidget(self.source_box)

        self.scope_box, bl = step_box(2, tr("Skąd"))
        self.scope = ScopePicker(self.units)
        bl.addWidget(self.scope)
        lay.addWidget(self.scope_box)

        self.output_box, bl = step_box(3, tr("Jak zapisać"))
        self.output = OutputPicker()
        bl.addWidget(self.output)
        lay.addWidget(self.output_box)

        self.hint = hint_label("status")
        lay.addWidget(self.hint)
        self.btn_download = QPushButton(tr("Pobierz"))
        self.btn_download.setObjectName("primary")
        self.btn_download.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_download.clicked.connect(self.start)
        lay.addWidget(self.btn_download)

        self.tasks = TasksPanel()
        self.tasks.open_log.connect(lambda: self.iface.openMessageLog())
        self.tasks.cancel_all_requested.connect(self._cancel_queues)
        lay.addWidget(self.tasks)
        lay.addStretch(1)

        # Listy rozwijane mogą się zwężać razem z panelem (długie nazwy jednostek)
        for combo in content.findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(8)
            pol = combo.sizePolicy()
            pol.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
            combo.setSizePolicy(pol)
            combo.setMinimumWidth(80)
        scroll.setWidget(content)
        self.setWidget(scroll)
        self.setStyleSheet(load_style_sheet())
        self.setMinimumWidth(300)

        self.sources.changed.connect(self._validate)
        self.scope.changed.connect(self._validate)
        self.output.changed.connect(self._validate)
        self.scope.draw_requested.connect(self._start_draw)
        self.scope.submit.connect(self._submit)
        self.scope.show_unit_requested.connect(self._show_unit)
        if self.canvas is not None:
            self.canvas.selectionChanged.connect(self._on_selection_changed)

    def _submit(self) -> None:
        """Enter w kroku 2: pobiera, gdy wybór jest kompletny (inaczej nic nie robi)."""
        if self.btn_download.isEnabled() and not self.btn_download.isHidden():
            self.start()

    def _on_selection_changed(self, *_):
        self.scope.refresh_layer_hint()
        self._validate()

    def closeEvent(self, event):
        self._stop_draw()
        self.band.reset(GEOM_POLYGON)
        self.closingPlugin.emit()
        event.accept()

    def shutdown(self) -> None:
        """
        Sprzątanie przy wyłączeniu/przeładowaniu wtyczki: przerywa zadania,
        zwalnia narzędzie mapy i podświetlenie, odłącza sygnały mapy.
        Po tym panel można bezpiecznie usunąć.
        """
        for task in list(self.running_tasks):
            try:
                task.cancel()
            except RuntimeError:  # zadanie już usunięte przez QGIS
                pass
        self.running_tasks.clear()
        self._raster_queue = []
        if self._sheets is not None:
            self._sheets.close()
        self.scope.cancel_tasks()
        self._stop_draw()
        for tool in self._draw_tools.values():
            tool.band.reset(GEOM_POLYGON)
            self.canvas.scene().removeItem(tool.band)
        self._draw_tools = {}
        self.map_tool = None
        self.band.reset(GEOM_POLYGON)
        self.canvas.scene().removeItem(self.band)
        if self.canvas is not None:
            try:
                self.canvas.selectionChanged.disconnect(self._on_selection_changed)
            except (TypeError, RuntimeError):
                pass

    def _cancel_queues(self) -> None:
        """„Anuluj wszystkie”: kolejka plików skorowidza nie startuje dalej."""
        self._raster_queue = []

    # ================================================================== komunikaty

    def notify(self, text: str, level=Qgis.MessageLevel.Info) -> None:
        """Komunikat na pasku QGIS – bez okienek blokujących pracę."""
        self.iface.messageBar().pushMessage(tr("Pobierz dane GUGiK"), text, level=level, duration=8)

    def ask(self, text: str) -> bool:
        reply = QMessageBox.question(self, tr("Pobierz dane GUGiK"), text,
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        return reply == QMessageBox.StandardButton.Yes

    # ================================================================== walidacja

    def _validate(self) -> bool:
        sel = self.sources.selection(with_years=False)
        n = len(sel.sources) + len(sel.eziudp)
        count = (tr("skorowidz") if sel.skorowidz is not None
                 else f"{n} " + (tr("warstwa") if n == 1 else tr("warstwy") if 2 <= n <= 4 else tr("warstw"))
                 + (tr(" · powiatowe") if sel.eziudp else ""))
        self.source_box.set_state("todo" if sel.empty else "done", "" if sel.empty else count)

        self.scope.set_id_fields(sel.sources)
        scope = self.scope.scope()
        self._sync_highlight(scope)
        step, problem = self._problem(sel, scope)
        self._package_context(sel, scope)
        self.scope_box.set_state("idle" if step == 1 else "todo" if step == 2 else "done",
                                 "" if step in (1, 2) else scope.describe())
        out_problem = self._output_problem()
        self.output_box.set_state("todo" if out_problem else "done",
                                  "" if out_problem else self._output_summary())
        problem = problem or out_problem
        self.btn_download.setEnabled(not problem)
        self.hint.setText(problem or tr("Gotowe: ") + f"{sel.names()} · {scope.describe()}")
        set_state(self.hint, "problem" if problem else "ready")
        return not problem

    def _output_problem(self) -> str:
        if self.output.rb_gpkg.isChecked() and not self.output.gpkg_path():
            return tr("Wskaż plik GeoPackage w kroku 3 albo wybierz warstwy tymczasowe.")
        return ""

    def _output_summary(self) -> str:
        path = self.output.gpkg_path() if self.output.rb_gpkg.isChecked() else ""
        text = os.path.basename(path) if path else tr("tymczasowe")
        prefix = layers.clean_prefix(self.output.ed_prefix.text())
        return f"{text} · {prefix}" if prefix else text

    def _problem(self, sel, scope) -> tuple:
        """(numer kroku, komunikat) pierwszego braku albo (0, '')."""
        if sel.empty:
            return 1, tr("Zaznacz w kroku 1, co chcesz pobrać.")
        msg = self._scope_problem(sel, scope)
        return (2, msg) if msg else (0, "")

    def _scope_problem(self, sel, scope) -> str:
        if scope.kind == "teryt" and not scope.teryt:
            return tr("Wybierz jednostkę albo wpisz kod TERYT.")
        if scope.kind == "teryt" and not self.units.check(scope.teryt)[0]:
            return self.units.check(scope.teryt)[1]
        if scope.kind == "rect" and scope.rect is None:
            return tr("Narysuj prostokąt na mapie (przycisk „Rysuj na mapie…”).")
        if scope.kind == "polygon" and scope.geom is None:
            return tr("Narysuj wielokąt na mapie (przycisk „Rysuj na mapie…”).")
        if scope.kind == "layer":
            if scope.layer is None:
                return tr("Wybierz warstwę z obiektami (poligony, linie lub punkty).")
            if scope.selected_only and scope.layer.selectedFeatureCount() == 0:
                return tr("Zaznacz obiekty na wybranej warstwie albo odznacz „Tylko zaznaczone”.")
        if sel.eziudp and eziudp.scope_problem(scope):
            return eziudp.scope_problem(scope)
        if scope.kind in ("ids", "obreb", "address") and sel.skorowidz is not None:
            return tr("Dla skorowidzów wybierz zakres: jednostkę, mapę albo warstwę.")
        if scope.kind == "ids" and not scope.ids:
            return tr("Wpisz identyfikatory albo wczytaj je z pliku.")
        if scope.kind == "obreb":
            if not scope.obreb or not scope.nr:
                return tr("Wpisz nazwę obrębu i numer działki.")
            if not self.units.find_obreby(scope.obreb):
                return tr("Nie znaleziono obrębu o tej nazwie – wpisz jego kod, np. 146501_1.0001.")
            if not self._parcel_sources(sel):
                return tr("Wyszukiwanie po obrębie i numerze dotyczy działek – zaznacz działki EGiB lub RCN.")
        if scope.kind == "address":
            if not scope.address:
                return tr("Wpisz adres, np. Warszawa, Wspólna 2.")
            if not self._parcel_sources(sel):
                return tr("Wyszukiwanie po adresie dotyczy działek – zaznacz działki EGiB lub RCN.")
        return ""

    @staticmethod
    def _parcel_sources(sel) -> list:
        return [s for s in sel.sources if s.label.startswith("dzialki")]

    def _package_context(self, sel, scope) -> None:
        packaged = [s for s in sel.sources if s.opendata]
        if scope.kind != "teryt" or not packaged or not scope.teryt:
            self.output.set_package_context(False)
            return
        if len(scope.teryt) < 4:
            self.output.set_package_context(False, tr(
                "Dla województwa dane EGiB/RCN pobierane są jako paczka GeoParquet z opendata "
                "(zapis pliku na dysk)."))
        else:
            self.output.set_package_context(len(scope.teryt) == 4)

    # ================================================================== mapa

    def _start_draw(self, kind: str = "rect") -> None:
        self._stop_draw()
        if kind not in self._draw_tools:
            self._draw_tools[kind] = (
                PolygonMapTool(self.canvas, self._on_polygon, self._on_draw_cancel)
                if kind == "polygon" else RectangleMapTool(self.canvas, self._on_rect))
        self.map_tool = self._draw_tools[kind]
        self._prev_tool = self.canvas.mapTool()
        self._clear_highlight()
        self.canvas.setMapTool(self.map_tool)
        self.canvas.setFocus()   # klawisze Esc / Backspace dla wielokąta

    def _stop_draw(self) -> None:
        if self.map_tool is not None and self.canvas.mapTool() is self.map_tool:
            self.canvas.unsetMapTool(self.map_tool)
            if self._prev_tool is not None and self._prev_tool is not self.map_tool:
                self.canvas.setMapTool(self._prev_tool)

    def _on_rect(self, rect) -> None:
        self._stop_draw()
        area = self._to_2180(QgsGeometry.fromRect(rect)).area()
        self.scope.set_drawn_rect(rect, area)      # → _validate → podświetlenie

    def _on_polygon(self, geom) -> None:
        self._stop_draw()
        self.scope.set_drawn_polygon(geom, self._to_2180(geom).area())

    def _on_draw_cancel(self) -> None:
        self._stop_draw()
        self.scope.draw_cancelled()

    # ------------------------------------------------------------------ podświetlenie

    def _highlight(self, key, geom_2180, zoom=False) -> None:
        show_geometry(self.band, geom_2180, self.canvas, zoom=zoom)
        self._shown = key

    def _clear_highlight(self) -> None:
        self.band.reset(GEOM_POLYGON)
        self._shown = None

    def _sync_highlight(self, scope) -> None:
        """
        Podświetla narysowany zakres, póki jest wybrany; znika po zmianie zakresu.
        Granica jednostki („Pokaż na mapie”) znika po przejściu do innej zakładki.
        """
        if scope.kind == "rect" and scope.rect is not None:
            key = ("rect", id(scope.rect))
            if self._shown != key:
                self._highlight(key, self._to_2180(QgsGeometry.fromRect(scope.rect)))
        elif scope.kind == "polygon" and scope.geom is not None:
            key = ("polygon", id(scope.geom))
            if self._shown != key:
                self._highlight(key, self._to_2180(scope.geom))
        elif self._shown is not None and not (self._shown[0] == "unit" and scope.kind == "teryt"):
            self._clear_highlight()

    def _to_2180(self, geom, crs=None) -> QgsGeometry:
        g = QgsGeometry(geom)
        crs = crs or self.canvas.mapSettings().destinationCrs()
        target = QgsCoordinateReferenceSystem(EPSG2180)
        if crs.isValid() and crs != target:
            g.transform(QgsCoordinateTransform(crs, target, QgsProject.instance()))
        return g

    def _show_unit(self, teryt: str) -> None:
        if not teryt:
            return
        row = self.tasks.add(tr("Granica PRG: ") + teryt)
        task = tasks.BoundaryTask(teryt)
        row.attach(task)

        def done(geom):
            if geom is None:
                row.finish(tr("Nie znaleziono granicy dla ") + teryt, ok=False)
                return
            self._highlight(("unit", teryt), geom, zoom=True)
            row.finish(tr("Granica podświetlona na mapie."))
        self._run(task, done)

    # ================================================================== uruchamianie

    @staticmethod
    def _new_batch() -> dict:
        return {"objects": 0, "layers": set(), "files": 0, "problems": 0}

    def _finish_batch(self) -> None:
        """Gdy skończyło się ostatnie zadanie serii – jeden komunikat z podsumowaniem."""
        b, self._batch = self._batch, self._new_batch()
        parts = []
        if b["layers"]:
            parts.append(f"{b['objects']:,}".replace(",", " ") + tr(" obiektów w warstwach: ")
                         + ", ".join(sorted(b["layers"])))
        if b["files"]:
            parts.append(tr("plików: ") + str(b["files"]))
        if not parts and not b["problems"]:
            return
        text = tr("Zakończono pobieranie. ") + "; ".join(parts) if parts else tr("Zakończono pobieranie.")
        if b["problems"]:
            text += tr(" Zadania z problemami: ") + str(b["problems"]) + tr(" – szczegóły w panelu.")
        self.notify(text, Qgis.MessageLevel.Warning if b["problems"] else Qgis.MessageLevel.Success)

    def _run(self, task, on_done) -> None:
        """Dodaje zadanie do menedżera QGIS i trzyma do niego referencję do końca."""
        self.running_tasks.append(task)

        def forget(*_):
            if task in self.running_tasks:
                self.running_tasks.remove(task)
            if not self.running_tasks and not self._raster_queue:
                self._finish_batch()
        task.done.connect(on_done)
        task.taskCompleted.connect(forget)
        task.taskTerminated.connect(forget)
        QgsApplication.taskManager().addTask(task)

    def start(self) -> None:
        if not self._validate():
            return
        sel = self.sources.selection()
        scope = self.scope.scope()
        out = self.output.output()
        self._tag = scope.tag()
        self._clear_highlight()   # zakres przyjęty – podświetlenie już niepotrzebne

        if sel.eziudp:
            eziudp.start(self, sel, scope, out)
            return
        if scope.kind == "teryt":
            self._start_teryt(sel, scope, out)
        elif scope.kind in ("extent", "rect"):
            rect = self.canvas.extent() if scope.kind == "extent" else scope.rect
            geom = self._to_2180(QgsGeometry.fromRect(rect))
            label = scope.describe()
            if sel.skorowidz is not None:
                self._search_skorowidz(sel, geom)
            for s in sel.sources:
                self._download(s, [scope_mod.rect_query(s, geom, label)], out, label)
        elif scope.kind == "polygon":
            geom = self._to_2180(scope.geom)
            if sel.skorowidz is not None:
                self._search_skorowidz(sel, geom)
            for s in sel.sources:
                self._download(s, self._geometry_queries(s, [geom], scope.describe()), out,
                               scope.describe())
        elif scope.kind == "layer":
            self._start_layer(sel, scope, out)
        elif scope.kind == "ids":
            for s in sel.sources:
                self._download(s, self._id_queries(s, scope.ids), out, scope.describe())
        elif scope.kind == "obreb":
            self._start_obreb(sel, scope, out)
        elif scope.kind == "address":
            self._start_address(sel, scope, out)

    # ------------------------------------------------------------------ po TERYT

    def _start_teryt(self, sel, scope, out) -> None:
        teryt = scope.teryt
        package = [s for s in sel.sources if s.opendata and
                   (len(teryt) < 4 or (len(teryt) == 4 and self.output.powiat_method() == "package"))]
        folder = self._ask_folder("package_dir", tr("Folder na paczki danych (opendata)")) if package else ""
        for s in package if folder else []:
            self._download_package(s, teryt, folder)
        wfs = [s for s in sel.sources if s not in package]
        if not wfs and sel.skorowidz is None:
            return

        rows = {s.label: self.tasks.add(f"{SourcePicker.display_name(s)} · TERYT {teryt}") for s in wfs}
        task = tasks.BoundaryTask(teryt)

        def got_boundary(geom):
            if geom is None:
                for r in rows.values():
                    r.finish(tr("Nie udało się pobrać granicy jednostki z PRG (sprawdź kod TERYT)."), ok=False)
                if sel.skorowidz is not None:
                    self.notify(tr("Nie udało się pobrać granicy jednostki z PRG."), Qgis.MessageLevel.Warning)
                return
            if sel.skorowidz is not None:
                self._search_skorowidz(sel, geom, teryt)
            for s in wfs:
                row = rows[s.label]
                if not row.running or row.canceled:   # anulowane przed pobraniem granicy
                    continue
                q = scope_mod.teryt_query(s, teryt, geom, precise=scope.precise,
                                         touching=scope.touching)
                self._download(s, [q], out, f"TERYT {teryt}", row=row)
        self._run(task, got_boundary)

    def _ask_folder(self, key: str, title: str) -> str:
        """Wybór folderu, zapamiętany między sesjami (QgsSettings)."""
        setting = f"{layers.SETTINGS_PREFIX}/{key}"
        folder = QFileDialog.getExistingDirectory(self, title, QgsSettings().value(setting, "", type=str))
        if folder:
            QgsSettings().setValue(setting, folder)
        return folder

    def _download_package(self, source, teryt, folder) -> None:
        url, name = catalog.opendata_package(source, teryt)
        path = os.path.join(folder, name)
        out = self.output.output()
        if already_downloaded(path, 0):
            # ta sama paczka pobrana wcześniej – tylko wczytanie
            added = layers.add_package(path, out.load_style, out)
            self.notify(tr("Paczka ") + name + tr(" jest już w folderze – wczytano warstw: ") + str(len(added)))
            return
        task = tasks.FileDownloadTask(url, path, f"{name}")
        row = self.tasks.add(tr("Paczka ") + name, task)

        def done(saved):
            if not saved:
                row.finish(tr("Nie udało się pobrać paczki: ") + net.friendly(task.error)
                           if task.error else tr("Nie udało się pobrać paczki."), ok=False)
                return
            try:
                added = layers.add_package(saved, out.load_style, out)
            except Exception as exc:
                row.finish(tr("Pobrano, ale nie wczytano: ") + str(exc), ok=False)
                return
            self._batch["files"] += 1
            row.finish(tr("Zapisano i wczytano warstw: ") + str(len(added)))
        self._run(task, done)

    # ------------------------------------------------------------------ po warstwie

    def _start_layer(self, sel, scope, out) -> None:
        layer = scope.layer
        feats = list(layer.getSelectedFeatures() if scope.selected_only else layer.getFeatures())
        if len(feats) > 100 and not self.ask(
                tr("Warstwa ma ") + str(len(feats)) + tr(" obiektów – każdy to osobne zapytanie. Kontynuować?")):
            return
        geoms = scope_mod.scope_geometries([self._to_2180(f.geometry(), layer.crs()) for f in feats
                                            if f.hasGeometry() and not f.geometry().isEmpty()],
                                           scope.buffer)
        if not geoms:
            self.notify(tr("Zakres jest pusty."), Qgis.MessageLevel.Warning)
            return
        if sel.skorowidz is not None:
            self._search_skorowidz(sel, QgsGeometry.unaryUnion(geoms))
        for s in sel.sources:
            self._download(s, self._geometry_queries(s, geoms, layer.name()), out, scope.describe())

    _geometry_queries = staticmethod(scope_mod.geometry_queries)

    # ------------------------------------------------------------------ po ID / obrębie

    _id_queries = staticmethod(scope_mod.id_queries)

    def _start_obreb(self, sel, scope, out) -> None:
        candidates = self.units.find_obreby(scope.obreb)
        teryt = candidates[0] if len(candidates) == 1 else self._choose_obreb(candidates)
        if not teryt:
            return
        parcel_id = f"{teryt}.{scope.nr}"
        log.info(f"[UI] Obręb {scope.obreb}, działka {scope.nr} → {parcel_id}")
        for s in self._parcel_sources(sel):
            self._download(s, [tasks.Query(filters.ids(s.id_field, [parcel_id]), label=parcel_id)],
                           out, parcel_id)

    def _choose_obreb(self, candidates) -> str:
        items = []
        for t in candidates:
            info = self.units.obreby_teryt_to_info.get(t, {})
            items.append(f"{info.get('nazwa', t)} ({t}) – {tr('gmina')} {self.units.gmina_name(t) or '?'}, "
                         f"{self.units.powiat_name(t) or '?'}")
        i = self._choose(tr("Wybierz obręb"), tr("Jest kilka obrębów o tej nazwie. Wybierz właściwy:"), items)
        return candidates[i] if i >= 0 else ""

    def _start_address(self, sel, scope, out) -> None:
        """Adres → punkt adresowy (geokodowanie GUGiK) → id działki (ULDK) → dane z usług zbiorczych."""
        sources = self._parcel_sources(sel)
        row = self.tasks.add(tr("Adres: ") + scope.address)
        task = tasks.address_search(scope.address)
        row.attach(task)

        def found(addresses):
            if not row.running or row.canceled:
                return
            if addresses is None:
                row.finish(tr("Usługa geokodowania nie odpowiada: ") + net.friendly(task.error)
                           if task.error else tr("Anulowano."), ok=False)
                return
            if not addresses:
                row.finish(tr("Nie znaleziono adresu – wpisz miejscowość, ulicę i numer, "
                              "np. Warszawa, Wspólna 2."), ok=False)
                return
            i = 0 if len(addresses) == 1 else self._choose(
                tr("Wybierz adres"), tr("Pasuje kilka adresów. Wybierz właściwy:"),
                [f"{a.label} – {a.unit}" if a.unit else a.label for a in addresses])
            if i < 0:
                row.finish(tr("Anulowano."), ok=False)
                return
            self._parcel_at_address(sources, addresses[i], out, row)
        self._run(task, found)

    def _parcel_at_address(self, sources, address, out, row) -> None:
        task = tasks.parcel_at(address.x, address.y)
        row.attach(task)

        def got(parcel_id):
            if not row.running or row.canceled:
                return
            if parcel_id is None:
                row.finish(tr("ULDK nie odpowiada: ") + net.friendly(task.error)
                           if task.error else tr("Anulowano."), ok=False)
                return
            if not parcel_id:
                row.finish(tr("Pod adresem {0} ULDK nie znalazło działki.").format(address.label), ok=False)
                return
            log.info(f"[UI] Adres {address.label} ({address.x:.2f}, {address.y:.2f}) → działka {parcel_id}")
            row.finish(address.label + " → " + tr("działka ") + parcel_id)
            for s in sources:
                self._download(s, [tasks.Query(filters.ids(s.id_field, [parcel_id]), label=parcel_id)],
                               out, parcel_id)
        self._run(task, got)

    def _choose(self, title: str, prompt: str, items: list) -> int:
        """Okno wyboru jednej pozycji z listy; numer pozycji albo -1 (anulowano)."""
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setMinimumWidth(420)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(prompt))
        lst = QListWidget()
        lst.addItems(items)
        lst.setCurrentRow(0)
        lst.itemDoubleClicked.connect(lambda *_: dlg.accept())
        lay.addWidget(lst)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            return lst.currentRow()
        return -1

    # ------------------------------------------------------------------ pobieranie WFS

    def _download(self, source, queries, out, scope_text, row=None, tag=None,
                  allow_large=False, writer=None) -> None:
        """
        Pobieranie WFS w tle; obiekty trafiają do warstw porcjami w trakcie (StreamWriter).
        `writer` – ponowienie / „pobierz mimo to” dopisuje do warstw tego samego pobrania.
        """
        if not queries:
            return
        tag = self._tag if tag is None else tag
        writer = writer or layers.StreamWriter(source, out, scope=scope_text, tag=tag)
        start_total = writer.total       # ponowienie liczy tylko to, co samo dodało
        task = tasks.WfsDownloadTask(source, queries, self.output.selected_attributes(),
                                     size_limit=0 if allow_large else LARGE_DOWNLOAD, stream=True)
        title = f"{SourcePicker.display_name(source)} · {scope_text}"
        if row is None:
            row = self.tasks.add(title, task)
        else:
            row.attach(task)
        task.count_changed.connect(row.set_count)
        failure = []

        def batch(b):
            if failure:
                return
            try:
                writer.append(b.features, b.prepared)
            except Exception as exc:      # np. zablokowany plik GPKG – dalsze pobieranie nie ma sensu
                failure.append(str(exc))
                log.error(f"[Warstwa] {source.label}: zapis porcji nieudany: {exc}")
                task.cancel()
        task.batch_ready.connect(batch)

        def done(result):
            if failure:
                row.finish(tr("Nie udało się zapisać wyników: ") + failure[0], ok=False)
                self._batch["problems"] += 1
                return
            if result.features:              # zadanie bez porcji (nie powinno się zdarzyć)
                batch(tasks.Batch(result.features, result.prepared))
            written = writer.finish()
            n = writer.total - start_total
            names = ", ".join(lyr.name() for lyr in written)
            if result.too_large:
                count = f"{result.too_large:,}".replace(",", " ")
                text = (tr("W tym zakresie jest ") + count
                        + tr(" obiektów – pobieranie potrwa długo i zajmie dużo pamięci."))
                if source.opendata:
                    text += tr(" Dla całego powiatu lub województwa szybsza jest paczka opendata "
                               "(zakładka „Jednostka”).")
                if result.failed:
                    text += " " + tr("„Pobierz mimo to” ponowi też wcześniejsze nieudane "
                                     "zapytania ({0}).").format(len(result.failed))
                row.finish(text, ok=False)
                # udane wcześniejsze zapytania są już w warstwie; nieudane idą jeszcze raz
                rest = list(result.failed) + queries[result.too_large_at:]
                row.offer_retry(lambda: self._download(source, rest, out, scope_text, tag=tag,
                                                       allow_large=True, writer=writer),
                                tr("Pobierz mimo to"), tr("Pobierz wszystkie obiekty z tego zakresu"))
                if written:
                    row.offer_show(lambda: self._zoom_to_layers(written))
                return
            self._batch["objects"] += n
            self._batch["layers"].update(lyr.name() for lyr in written)
            if result.canceled or result.errors:
                self._batch["problems"] += 1
            if result.canceled:
                row.finish(tr("Przerwano. Zapisano obiektów: ") + str(n), ok=False)
            elif not n and result.errors:
                row.finish(tr("Błąd: ") + result.errors[0][1][:200], ok=False)
            elif not n:
                row.finish(tr("Brak obiektów w tym zakresie.") if not result.count
                           else tr("Wszystkie obiekty były już w warstwie."), ok=True)
            elif result.errors:
                k = len(result.errors)
                failed_txt = (tr("1 zapytanie nie powiodło się") if k == 1 else
                              f"{k} " + (tr("zapytania nie powiodły się") if 2 <= k % 10 <= 4
                                         and not 12 <= k % 100 <= 14
                                         else tr("zapytań nie powiodło się")))
                row.finish(f"{n} " + tr("obiektów → ") + names + "; " + failed_txt + ": "
                           + result.errors[0][1], ok=False)
            else:
                row.finish(f"{n} " + tr("obiektów → ") + names)
            if result.failed and not result.canceled:
                failed = list(result.failed)
                row.offer_retry(lambda: self._download(
                    source, failed, out, scope_text + tr(" (ponowienie)"), tag=tag,
                    allow_large=allow_large, writer=writer))
            if written:
                row.offer_show(lambda: self._zoom_to_layers(written))
        self._run(task, done)

    def _zoom_to_layers(self, written) -> None:
        """Przybliża mapę do warstw wyniku (pomija warstwy usunięte w międzyczasie)."""
        rect = None
        for lyr in written:
            try:
                if QgsProject.instance().mapLayer(lyr.id()) is None or lyr.featureCount() == 0:
                    continue
                r = self.canvas.mapSettings().layerExtentToOutputExtent(lyr, lyr.extent())
            except RuntimeError:     # warstwa usunięta z projektu
                continue
            if rect is None:
                rect = r
            else:
                rect.combineExtentWith(r)
        if rect is None:
            self.notify(tr("Tej warstwy nie ma już w projekcie."), Qgis.MessageLevel.Warning)
            return
        rect.scale(1.1)
        self.canvas.setExtent(rect)
        self.canvas.refresh()

    # ================================================================== skorowidze

    def _search_skorowidz(self, sel, geom, code: str = "") -> None:
        svc = sel.skorowidz
        requests = svc.requests(sel.years)
        task = tasks.SkorowidzSearchTask(svc, requests, geom, code)
        row = self.tasks.add(tr("Skorowidz: ") + tr(svc.label), task)

        def done(features, errors):
            failed = [key for key, _ in errors if key in sel.years]
            note = (tr("; niedostępne roczniki: ") + ", ".join(failed)
                    + tr(" (mogą nie być jeszcze opublikowane)")) if failed else ""
            if not features:
                msg = tr("Brak arkuszy w tym zakresie.")
                if errors and len(errors) == len(requests):
                    msg = (tr("Brak rocznika w usłudze: ") + ", ".join(failed)
                           + tr(" (może nie być jeszcze opublikowany).")) if failed \
                        else tr("Błąd: ") + errors[0][1][:200]
                    note = ""
                row.finish(msg + note, ok=not errors or len(errors) < len(requests))
                return
            row.finish(tr("Znaleziono arkuszy: ") + str(len(features)) + note)
            self._show_sheets(features, tr(svc.label))
        self._run(task, done)

    def _show_sheets(self, features, title) -> SheetsDialog:
        """Okno wyboru arkuszy (niemodalne – w tym czasie można klikać na mapie)."""
        if self._sheets is not None:
            self._sheets.close()
        dlg = SheetsDialog(features, self.canvas, title, self)
        dlg.download_requested.connect(self._load_rasters)
        dlg.finished.connect(lambda *_: setattr(self, "_sheets", None))
        self._sheets = dlg
        dlg.show()
        return dlg

    def _load_file_as_layer(self, path_or_url: str, name: str) -> bool:
        lower = path_or_url.lower()
        if lower.endswith(POINT_CLOUD_EXT):
            if path_or_url.startswith("/vsicurl/") and ".copc" not in lower:
                log.warning(f"[LAZ] {name} nie jest w formacie COPC – strumieniowanie może nie działać.")
            layer = QgsPointCloudLayer(path_or_url, name, "pdal")
        else:
            layer = QgsRasterLayer(path_or_url, name)
        if layer.isValid():
            out = self.output.output()
            layer.setName(out.layer_name(name))
            layers.add_to_project(layer, subgroup=out.prefix)
            return True
        log.warning(f"Nie udało się wczytać: {path_or_url}")
        return False

    def _load_rasters(self, sheets, skip_existing=True, folder=None) -> None:
        """Pobiera wybrane arkusze do folderu; pliki już obecne tylko wczytuje."""
        folder = folder or self._ask_folder("sheets_dir", tr("Folder na pobrane pliki"))
        if not folder:
            return
        queue, present = [], []
        for s in sheets:
            path = os.path.join(folder, s.file_name)
            mode = str(s.attrs.get("konwersja") or "") if s.attrs else ""
            if mode and os.path.exists(package_gpkg(path)):
                present.append((path, mode))           # paczka już przygotowana – tylko wczytanie
            elif skip_existing and already_downloaded(path, s.size_mb):
                present.append((path, mode))
            else:
                queue.append((s.url, path, s.size_mb, mode))
        for path, mode in present:
            if mode:
                self._open_package(path, mode)
            elif loads_as_layer(path):
                self._load_file_as_layer(path, os.path.basename(path))
        if present:
            loaded = any(mode or loads_as_layer(p) for p, mode in present)
            self.notify(tr("Pominięto plików już obecnych w folderze: ") + str(len(present))
                        + (tr(" (wczytano je na mapę).") if loaded else "."))
        self._raster_queue.extend(queue)
        self._next_raster()

    def _open_package(self, zip_path: str, mode: str) -> None:
        """Paczka GML → GeoPackage obok archiwum (raz, w tle) → warstwy w podgrupie paczki."""
        gpkg = package_gpkg(zip_path)
        out = self.output.output()
        group = os.path.splitext(os.path.basename(zip_path))[0].removeprefix("InneDane_")

        def load(path, row=None):
            try:
                added = layers.add_package(path, out.load_style, out, group=group)
            except Exception as exc:
                added, err = [], str(exc)
            else:
                err = "" if added else tr("brak warstw do wczytania")
            if mode == "3d" and len(added) == 1:      # jedna warstwa – nazwa paczki, nie pliku .gpkg
                added[0].setName(out.layer_name(group))
            if row is not None:
                row.finish(tr("Wczytano warstw: ") + str(len(added)) if added
                           else tr("Nie wczytano: ") + err, ok=bool(added))
            elif not added:
                self.notify(tr("Nie wczytano paczki ") + os.path.basename(zip_path) + ": " + err,
                            Qgis.MessageLevel.Warning)

        if os.path.exists(gpkg):
            load(gpkg)
            return
        task = tasks.PackageConvertTask(zip_path, gpkg, mode, layer=group)
        row = self.tasks.add(tr("Warstwy z paczki ") + os.path.basename(zip_path), task)

        def done(path):
            if path:
                load(path, row)
            else:
                row.finish(tr("Nie przygotowano warstw: ") + net.friendly(task.error)
                           if task.error else tr("Przerwano."), ok=False)
        self._run(task, done)

    def _files_running(self) -> int:
        return sum(1 for t in self.running_tasks if isinstance(t, tasks.FileDownloadTask))

    def _next_raster(self) -> None:
        """Pliki skorowidza w tle, po PARALLEL_FILES naraz; każdy po pobraniu trafia na mapę."""
        while self._raster_queue and self._files_running() < PARALLEL_FILES:
            self._start_raster()

    def _start_raster(self) -> None:
        url, path, size_mb, mode = self._raster_queue.pop(0)
        task = tasks.FileDownloadTask(url, path, os.path.basename(path))
        size = format_size(size_mb)
        left = len(self._raster_queue)
        row = self.tasks.add(tr("Plik ") + os.path.basename(path) + (f" ({size})" if size else "")
                             + (tr(" · w kolejce: ") + str(left) if left else ""), task)

        def done(saved):
            if saved and mode:
                self._batch["files"] += 1
                row.finish(tr("Zapisano: ") + saved)
                self._open_package(saved, mode)
            elif saved and not loads_as_layer(saved):
                self._batch["files"] += 1
                row.finish(tr("Zapisano: ") + saved)
            elif saved:
                self._load_file_as_layer(saved, os.path.basename(saved))
                self._batch["files"] += 1
                row.finish(tr("Zapisano i wczytano."))
            else:
                row.finish(tr("Nie pobrano: ") + net.friendly(task.error)
                           if task.error else tr("Nie pobrano."), ok=False)
                self._batch["problems"] += 1
                if task.isCanceled():
                    self._raster_queue = []
            # kolejny plik dopiero po zdjęciu tego z listy trwających zadań
            QTimer.singleShot(0, self._next_raster)
        self._run(task, done)
