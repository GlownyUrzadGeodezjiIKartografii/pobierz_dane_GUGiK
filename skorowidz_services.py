# -*- coding: utf-8 -*-
"""
Centralny rejestr usług skorowidzowych WFS GUGiK.

Żeby dodać nową usługę wystarczy dopisać jeden wpis do SKOROWIDZ_SERVICES.
Reszta kodu (dockwidget, update_ui, run_skorowidz) adaptuje się automatycznie.

Struktura wpisu:
    label       – nazwa na liście (unikalna; klucz zapisu wyboru – wyświetlana przez tr())
    url         – adres endpointu WFS
    layer_name  – pełna nazwa typenames (bez roku / sufiksu)
    layer_suffix– opcjonalny sufiks dopisywany po roku, domyślnie ""
    year_range  – (rok_od, rok_do) zakres comboboxa, None = brak filtra roku
    years       – roczniki podane wprost (gdy nie tworzą ciągłego zakresu)
    api         – "wfs" (warstwa na rocznik) albo "ogc" (OGC API Features, kolekcja
                  `layer_name` z „{year}” zamienianym na rocznik)
    link_field  – OGC API: pole z linkiem do pliku („{year}” → rocznik)
    package     – paczki danych dla powiatu/województwa (osobna grupa na liście)
    convert     – paczka ZIP z GML po pobraniu zamieniana na GeoPackage i wczytywana:
                  "layers" (tabela na klasę obiektów) albo "3d" (jedna warstwa MultiPolygonZ);
                  "" – plik tylko zapisywany (np. modele siatkowe OBJ, których QGIS nie wczyta)
"""
import datetime
from dataclasses import dataclass
from typing import Optional, Tuple

from .core.i18n import mark


@dataclass(frozen=True)
class SkorowidzService:
    label: str
    url: str
    layer_name: str               # prefix nazwy warstwy, np. "gugik:SkorowidzOrtofomapy"
    year_range: Optional[Tuple[int, int]] = None  # (max_rok, min_rok) włącznie
    layer_suffix: str = ""        # np. "" lub "_KRON86" – dopisywane po roku
    years: Optional[Tuple[str, ...]] = None   # roczniki wprost, od najnowszego
    api: str = "wfs"              # "wfs" | "ogc"
    link_field: str = ""          # OGC API: pole z linkiem, „{year}” → rocznik
    package: bool = False         # paczki dla jednostki (powiat, województwo)
    description: str = ""         # podpowiedź na liście
    convert: str = ""             # "" | "layers" | "3d" – zob. opis modułu

    def year_list(self) -> list:
        """Roczniki do wyboru, od najnowszego; pusta lista = usługa bez roczników."""
        if self.years:
            return list(self.years)
        if self.year_range is None:
            return []
        newest, oldest = self.year_range
        return [str(y) for y in range(newest, oldest - 1, -1)]

    def requests(self, years: list) -> list:
        """[(warstwa albo kolekcja, rocznik)] do odpytania; rocznik "" gdy usługa ich nie ma."""
        if not self.year_list():
            return [(self.layer_name, "")]
        if self.api == "ogc":
            return [(self.layer_name.format(year=y), y) for y in years]
        return [(f"{self.layer_name}{y}{self.layer_suffix}", y) for y in years]


# Najnowszy rocznik = bieżący rok (usługi dodają nowe warstwy w ciągu roku;
# brak warstwy dla danego roku jest zgłaszany jako ostrzeżenie, nie błąd).
CURRENT_YEAR = datetime.date.today().year
OGC_URL = "https://ogcapi.geoportal.gov.pl/res/sg"

# -----------------------------------------------------------------------
# REJESTR – dodaj nowy wpis tutaj
# -----------------------------------------------------------------------
SKOROWIDZ_SERVICES: list[SkorowidzService] = [

    SkorowidzService(
        label=mark("ortofotomapa"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/ORTO/WFS/Skorowidze",
        layer_name="gugik:SkorowidzOrtofomapy",
        year_range=(CURRENT_YEAR, 1995),
    ),

    SkorowidzService(
        label=mark("prawdziwa ortofotomapa"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/ORTO/WFS/SkorowidzPrawdziwejOrtofotomapy",
        layer_name="gugik:SkorowidzPrawdziwejOrtofomapy",
        year_range=None,   # Ta usługa nie ma podziału rocznikowego
    ),

    # SkorowidzService(
    #     label="zdjęcia lotnicze – środki rzutów (ZDJ)",
    #     url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/ZDJ/WFS/Skorowidze_Srodki_Rzutow_Zdjec",
    #     layer_name="gugik:SkorowidzZdjecLotniczych",
    #     year_range=(CURRENT_YEAR, 2000),
    # ),

    SkorowidzService(
        label=mark("LIDAR KRON86"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/DanePomiaroweLidarKRON86/WFS/Skorowidze",
        layer_name="gugik:SkorowidzDanychPomiarowychLIDAR",
        year_range=(2019, 2010),
    ),

    SkorowidzService(
        label=mark("LIDAR EVRF2007"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/DanePomiaroweLidarEVRF2007/WFS/Skorowidze",
        layer_name="gugik:SkorowidzDanychPomiarowychLIDAR",
        year_range=(CURRENT_YEAR, 2018),
    ),

    SkorowidzService(
        label=mark("NMT KRON86"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/NumerycznyModelTerenuKRON86/WFS/Skorowidze",
        layer_name="gugik:SkorowidzNMT",
        year_range=(2019, 2000),
    ),

    SkorowidzService(
        label=mark("NMT EVRF2007"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/NumerycznyModelTerenuEVRF2007/WFS/Skorowidze",
        layer_name="gugik:SkorowidzNMT",
        year_range=(CURRENT_YEAR, 2018),
    ),

    SkorowidzService(
        label=mark("NMPT KRON86"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/NumerycznyModelPokryciaTerenuKRON86/WFS/Skorowidze",
        layer_name="gugik:SkorowidzNMPT",
        year_range=(2019, 2010),
    ),

    SkorowidzService(
        label=mark("NMPT EVRF2007"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/NumerycznyModelPokryciaTerenuEVRF2007/WFS/Skorowidze",
        layer_name="gugik:SkorowidzNMPT",
        year_range=(CURRENT_YEAR, 2019),
    ),

    SkorowidzService(
        label=mark("obrazy intensywności"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/OI/WFS/SkorowidzeObrazowIntensywnosci",
        layer_name="gugik:SkorowidzeOIWfs",
    ),

    SkorowidzService(
        label=mark("modele siatkowe 3D (mesh)"),
        url="https://mapy.geoportal.gov.pl/wss/service/PZGIK/NMT/WFS/ModeleSiatkowe3D",
        layer_name="gugik:SkorowidzModeleSiatkowe3D",
        description=mark("Pliki ZIP z modelem OBJ – zapisywane w folderze, bez wczytywania na mapę"),
    ),

    # Skorowidz BDOT10k w WFS nie przyjmuje filtrów przestrzennych – paczki BDOT10k
    # są wyszukiwane przez OGC API (niżej). Skorowidz zdjęć lotniczych ma linki tylko
    # do miniatur – pominięty.

    # ------------------------------------------------------------------ paczki (OGC API)
    SkorowidzService(
        label=mark("BDOT10k (GML, powiat)"),
        url=f"{OGC_URL}/topo_pobieranie_bdot10k/ogc/features/v1",
        layer_name="topo_pobieranie_bdot10k",
        api="ogc", link_field="url_gml", package=True, convert="layers",
    ),

    SkorowidzService(
        label=mark("BDOO (GML, województwo)"),
        url=f"{OGC_URL}/topo_bdoo/ogc/features/v1",
        layer_name="topo_bdoo_wojewodztwa",
        years=("2025", "2024", "2023", "2022", "2021", "2015"),
        api="ogc", link_field="url_{year}", package=True, convert="layers",
    ),

    SkorowidzService(
        label=mark("modele 3D budynków LoD1 (powiat)"),
        url=f"{OGC_URL}/foto_modele_budynkow_3d/ogc/features/v1",
        layer_name="foto_modele_budynkow_3d_modele_3d_budynkow_lod1_{year}",
        years=("2024", "2022", "2021", "2019"),
        api="ogc", link_field="lod1_{year}_link", package=True, convert="3d",
    ),

    SkorowidzService(
        label=mark("modele 3D budynków LoD2 (powiat)"),
        url=f"{OGC_URL}/foto_modele_budynkow_3d/ogc/features/v1",
        layer_name="foto_modele_budynkow_3d_modele_3d_budynkow_lod2_2017",
        api="ogc", link_field="lod2_2017_link", package=True, convert="3d",
    ),

    SkorowidzService(
        label=mark("modele 3D drzew LoD1 (powiat)"),
        url=f"{OGC_URL}/foto_modele_drzew_3d/ogc/features/v1",
        layer_name="foto_modele_drzew_3d_modele_3d_drzew_lod1_2023",
        api="ogc", link_field="lod1_2023_link", package=True, convert="3d",
    ),
]

# Słownik label → SkorowidzService do szybkiego wyszukiwania
SKOROWIDZ_BY_LABEL: dict[str, SkorowidzService] = {
    s.label: s for s in SKOROWIDZ_SERVICES
}
