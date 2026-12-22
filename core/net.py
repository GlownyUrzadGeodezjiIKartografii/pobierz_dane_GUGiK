# -*- coding: utf-8 -*-
"""
HTTP dla całej wtyczki.

Jedna sesja `requests` z ponawianiem. Jeśli w QGIS (Ustawienia → Opcje → Sieć)
włączono serwer proxy, sesja go używa.

Ponawianie jest w jednym miejscu – w adapterze sesji (urllib3 Retry): zerwane
połączenie, przekroczony czas odczytu oraz odpowiedzi 429/5xx. Wcześniej `get()`
miał jeszcze własną pętlę prób, więc oba mechanizmy mnożyły się (do 12 zapytań
po 180 s przy zawieszonym serwerze).
"""
import re
import time
import urllib.parse

import requests
from requests.adapters import HTTPAdapter

from . import log
from .i18n import tr

MAX_RETRIES = 3
USER_AGENT = "QGIS-PobierzDaneGUGiK"
CONNECT_TIMEOUT = 20     # s – nawiązanie połączenia; czas odczytu podaje wywołujący

try:
    from urllib3.util.retry import Retry
except ImportError:  # bardzo stare środowiska
    from requests.packages.urllib3.util.retry import Retry  # type: ignore


def _proxy_url(scheme: str, host: str, port, user: str, secret: str) -> str:
    auth = ""
    if user:
        auth = urllib.parse.quote(user, safe="")
        if secret:
            auth += ":" + urllib.parse.quote(secret, safe="")
        auth += "@"
    return f"{scheme}://{auth}{host}" + (f":{port}" if port else "")


def _qgis_proxies() -> dict:
    """
    Proxy z ustawień sieci QGIS w formacie `requests`; {} gdy wyłączone albo
    „systemowe” (wtedy `requests` sam czyta proxy systemu / zmiennych środowiska).
    Najpierw QgsNetworkAccessManager (tak samo w QGIS 3 i 4), a gdy go
    nie ma – wpisy proxy/* w ustawieniach.
    """
    try:
        from qgis.core import QgsNetworkAccessManager
        from qgis.PyQt.QtNetwork import QNetworkProxy
        nam = QgsNetworkAccessManager.instance()
        proxy = nam.fallbackProxy()
        kind = proxy.type()
        if kind in (QNetworkProxy.ProxyType.HttpProxy, QNetworkProxy.ProxyType.HttpCachingProxy,
                    QNetworkProxy.ProxyType.Socks5Proxy) and proxy.hostName():
            scheme = "socks5h" if kind == QNetworkProxy.ProxyType.Socks5Proxy else "http"
            if scheme == "socks5h":
                try:
                    import socks  # noqa: F401 – PySocks, potrzebny requests do SOCKS
                except ImportError:
                    log.warning("[NET] Proxy SOCKS5 w QGIS, ale brak modułu PySocks – "
                                "pobieranie bez proxy (zainstaluj pakiet pysocks).")
                    return {}
            url = _proxy_url(scheme, proxy.hostName(), proxy.port() or "", proxy.user(), proxy.password())
            proxies = {"http": url, "https": url}
            excluded = [u for u in nam.excludeList() if u]
            if excluded:
                hosts = [urllib.parse.urlparse(u).hostname or u for u in excluded]
                proxies["no_proxy"] = ",".join(hosts)
            return proxies
        return {}
    except Exception as exc:  # ustawienia nie mogą zablokować pobierania
        log.warning(f"[NET] Nie udało się odczytać proxy QGIS z menedżera sieci: {exc}")
    try:
        from qgis.core import QgsSettings
        s = QgsSettings()
        if not s.value("proxy/proxyEnabled", False, type=bool):
            return {}
        host = s.value("proxy/proxyHost", "", type=str)
        if not host:
            return {}
        url = _proxy_url("http", host, s.value("proxy/proxyPort", "", type=str),
                         s.value("proxy/proxyUser", "", type=str),
                         s.value("proxy/proxyPassword", "", type=str))
        return {"http": url, "https": url}
    except Exception as exc:
        log.warning(f"[NET] Nie udało się odczytać proxy z ustawień QGIS: {exc}")
        return {}


def make_session() -> requests.Session:
    """
    Sesja z ponawianiem (MAX_RETRIES razy: błąd połączenia, przekroczony czas,
    429/5xx – z rosnącą przerwą) i proxy z ustawień QGIS. Połączenia są
    utrzymywane między zapytaniami (keep-alive) – setki kafli jednego pobrania
    nie nawiązują za każdym razem nowego połączenia TLS. Połączenie zerwane
    przez serwer w czasie bezczynności jest po prostu ponawiane.
    """
    session = requests.Session()
    try:
        retry = Retry(total=MAX_RETRIES, backoff_factor=1,
                      status_forcelist=[429, 500, 502, 503, 504],
                      allowed_methods=["GET", "POST"])
    except TypeError:  # urllib3 < 1.26
        retry = Retry(total=MAX_RETRIES, backoff_factor=1,
                      status_forcelist=[429, 500, 502, 503, 504],
                      method_whitelist=["GET", "POST"])
    adapter = HTTPAdapter(max_retries=retry, pool_connections=10, pool_maxsize=10)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    # Content-Type zostaje jak w 1.3 (zgodność z dotychczasowymi serwerami)
    session.headers.update({"User-Agent": USER_AGENT, "Content-Type": "application/xml"})
    proxies = _qgis_proxies()
    if proxies:
        session.proxies.update(proxies)
    return session


def get(session: requests.Session, url: str, params: dict = None,
        timeout: int = 180) -> requests.Response:
    """GET; ponawianie robi adapter sesji (make_session). `timeout` – czas odczytu w s."""
    full_url = f"{url}?{urllib.parse.urlencode(params)}" if params else url
    log.info(f"[NET] GET {full_url}")
    t0 = time.monotonic()
    try:
        resp = session.get(full_url, timeout=(min(CONNECT_TIMEOUT, timeout), timeout))
        resp.raise_for_status()
    except requests.RequestException as exc:
        log.error(f"[NET] Błąd po {time.monotonic() - t0:.1f}s: {exc}")
        raise
    log.info(f"[NET] {resp.status_code} {time.monotonic() - t0:.1f}s {len(resp.content)}B")
    return resp


def friendly(exc: BaseException) -> str:
    """
    Komunikat błędu dla użytkownika: co się stało i co zrobić.
    Pełna treść wyjątku zostaje w dzienniku.
    """
    text = str(exc)
    proxy_hint = tr("sprawdź połączenie z internetem i proxy (QGIS: Ustawienia → Opcje → Sieć)")
    if isinstance(exc, requests.exceptions.ProxyError) or "ProxyError" in text:
        return tr("Serwer proxy odrzucił połączenie – sprawdź adres, port i hasło proxy "
                  "(QGIS: Ustawienia → Opcje → Sieć).")
    if isinstance(exc, requests.exceptions.SSLError) or "CERTIFICATE_VERIFY_FAILED" in text:
        return tr("Błąd certyfikatu SSL serwera – sieć firmowa może podmieniać certyfikaty; "
                  "skontaktuj się z administratorem sieci.")
    if isinstance(exc, requests.Timeout) or "timed out" in text.lower():
        return tr("Serwer nie odpowiedział w wyznaczonym czasie – spróbuj mniejszego zakresu "
                  "albo ponów później.")
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        code = exc.response.status_code
        if code == 429:
            return tr("Serwer ogranicza liczbę zapytań (429) – odczekaj chwilę i ponów.")
        if code >= 500:
            return tr("Usługa jest chwilowo niedostępna (błąd serwera {0}) – ponów później.").format(code)
        if code in (401, 403):
            return tr("Serwer odmówił dostępu ({0}) – usługa może wymagać logowania.").format(code)
        if code == 404:
            return tr("Nie znaleziono usługi pod tym adresem (404) – adres mógł się zmienić.")
        return tr("Serwer odrzucił zapytanie (kod {0}).").format(code)
    m = re.search(r"too many (\d{3}) error", text)
    if m:
        code = int(m.group(1))
        return (tr("Usługa jest chwilowo niedostępna (błąd serwera {0}) – ponów później.").format(code)
                if code >= 500 else tr("Serwer ogranicza liczbę zapytań – odczekaj chwilę i ponów."))
    if isinstance(exc, (requests.ConnectionError, ConnectionError)) or \
            "Max retries exceeded" in text or "NameResolutionError" in text:
        return tr("Brak połączenia z serwerem – ") + proxy_hint + "."
    if text.startswith(tr("Serwer zwrócił błąd: ")):
        return text[:300]
    return text[:200] or type(exc).__name__
