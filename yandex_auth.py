"""
Авторизация и облачные запросы Яндекса для Glagol/Quasar API.

Используется OAuth-токен (`x_token`), а не cookie `Session_id` из браузера.
`x_token` можно получить QR-входом через приложение «Яндекс» (без пароля и
без копирования cookie) либо вставить вручную.

Схема:
    QR-вход -> x_token (долгоживущий OAuth) -> music_token (OAuth Яндекс.Музыки)
            -> conversationToken для локального Glagol API колонки.

Модуль намеренно написан только на стандартной библиотеке Python, чтобы
работать в лёгком окружении (роутер/OpenWrt, chroot).
"""

import http.cookiejar
import ipaddress
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

GLAGOL_HOST = "https://quasar.yandex.net"
PASSPORT_HOST = "https://passport.yandex.ru"
PASSPORT_DOMAIN = "passport.yandex.ru"
PWL_URL = PASSPORT_HOST + "/pwl-yandex"
PWL_API = PASSPORT_HOST + "/pwl-yandex/api/passport"
SESSION_EXCHANGE_URL = "https://mobileproxy.passport.yandex.net/1/bundle/oauth/token_by_sessionid"
MUSIC_TOKEN_URL = "https://oauth.mobile.yandex.net/1/token"

# OAuth-клиенты мобильных приложений Яндекса. Через них Session_id/QR-сессия
# обменивается на долгоживущий x_token, а x_token — на токен для Glagol.
SESSION_CLIENT_ID = "c0ebe342af7d48fbbbfcf2d2eedb8f9e"
SESSION_CLIENT_SECRET = "ad0a908f0aa341a182a37ecd75bc319e"
MUSIC_CLIENT_ID = "23cabbbdc6cd418abb4b39c32c41195d"
MUSIC_CLIENT_SECRET = "53bc75238f0c4d08a118e51fe9203300"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Устройства, которые не умеют проигрывать аудио через Glagol.
NON_SPEAKER_PLATFORMS = {
    "saturn", "mike", "cherry", "yandexmodule", "yandexmodule_2",
}
# Мобильные приложения и прочие клиенты, которые попадают в device_list.
APP_PLATFORM_PREFIXES = (
    "alice_app", "iot_app", "maps_", "search_app", "browser_",
)

CSRF_RE = re.compile(r'__CSRF__ = "([^"]+)')


class YandexAuthError(Exception):
    """Ошибка авторизации/запроса к Яндексу."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _make_opener():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    return opener, jar


def _request(opener, url, method="GET", data=None, json_data=None,
             headers=None, timeout=15):
    """Выполняет запрос и возвращает распарсенный JSON (или текст)."""
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
    }
    if headers:
        hdrs.update(headers)

    body = None
    if json_data is not None:
        body = json.dumps(json_data).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    elif data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"

    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8", "replace")
        except Exception:
            raw = ""
        raise YandexAuthError(
            f"{url}: HTTP {e.code} {raw[:300]}".strip(), status=e.code
        ) from e
    except urllib.error.URLError as e:
        raise YandexAuthError(f"{url}: {e.reason}") from e

    text = raw.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except ValueError:
        return text


class QrLoginSession:
    """Состояние незавершённого QR-входа."""

    def __init__(self, opener, jar, csrf, auth_json, link):
        self.opener = opener
        self.jar = jar
        self.csrf = csrf
        self.auth_json = auth_json
        self.link = link

    def _headers(self):
        return {
            "X-CSRF-Token": self.csrf,
            "Origin": PASSPORT_HOST,
            "Referer": PWL_URL,
        }

    def poll(self):
        """Проверяет статус входа. Возвращает x_token или None."""
        resp = _request(
            self.opener,
            PWL_API + "/auth/magic/code/status",
            method="POST",
            json_data=self.auth_json,
            headers=self._headers(),
        )
        if not isinstance(resp, dict) or resp.get("state") != "otp_auth_finished":
            return None

        _request(
            self.opener,
            PWL_API + "/sessions/get_session",
            method="POST",
            data={"track_id": resp["trackId"]},
            headers=self._headers(),
        )
        return self._exchange_cookies()

    def _exchange_cookies(self):
        cookies = "; ".join(
            f"{c.name}={c.value}"
            for c in self.jar
            if c.domain and c.domain.endswith("yandex.ru")
        )
        if not cookies:
            raise YandexAuthError("QR-вход завершён, но cookies не получены")
        return _exchange_cookie_header(cookies, PASSPORT_DOMAIN)


def _validate_exchange(resp):
    if not isinstance(resp, dict):
        raise YandexAuthError("Неожиданный ответ Passport при обмене токена")
    token = resp.get("access_token") or resp.get("x_token")
    if not token:
        err = resp.get("errors") or resp
        raise YandexAuthError(f"Passport не вернул x_token: {err}")
    return token


def _request_plain(url, method="GET", data=None, json_data=None, headers=None,
                   timeout=15):
    """Запрос без cookie jar (для обмена Session_id/QR-cookies на x_token)."""
    hdrs = {"User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)

    body = None
    if json_data is not None:
        body = json.dumps(json_data).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    elif data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"

    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8", "replace")
        except Exception:
            raw = ""
        raise YandexAuthError(
            f"{url}: HTTP {e.code} {raw[:300]}".strip(), status=e.code
        ) from e
    except urllib.error.URLError as e:
        raise YandexAuthError(f"{url}: {e.reason}") from e

    text = raw.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except ValueError:
        return text


def _exchange_cookie_header(cookie_header, host):
    resp = _request_plain(
        SESSION_EXCHANGE_URL,
        method="POST",
        data={
            "client_id": SESSION_CLIENT_ID,
            "client_secret": SESSION_CLIENT_SECRET,
        },
        headers={
            "Ya-Client-Host": host,
            "Ya-Client-Cookie": cookie_header,
        },
    )
    return _validate_exchange(resp)


def start_qr_login(timeout=15):
    """Начинает QR-вход. Возвращает QrLoginSession со ссылкой для QR/открытия."""
    opener, jar = _make_opener()

    html = _request(opener, PWL_URL, timeout=timeout)
    if not isinstance(html, str):
        raise YandexAuthError("Passport вернул неожиданный ответ для QR-входа")
    m = CSRF_RE.search(html)
    if not m:
        raise YandexAuthError("Не удалось получить CSRF-токен Passport (изменился API)")
    csrf = m.group(1)

    auth_json = _request(
        opener,
        PWL_API + "/auth/password/submit",
        method="POST",
        json_data={"retpath": PASSPORT_HOST + "/"},
        headers={
            "X-CSRF-Token": csrf,
            "Origin": PASSPORT_HOST,
            "Referer": PWL_URL,
        },
        timeout=timeout,
    )
    if not isinstance(auth_json, dict) or "track_id" not in auth_json:
        raise YandexAuthError(f"Passport не начал сессию входа: {auth_json}")

    resp = _request(
        opener,
        PWL_API + "/auth/magic/code",
        method="POST",
        data={
            "location_id": "0",
            "magic_track_id": auth_json["track_id"],
            "track_id": "",
        },
        headers={
            "X-CSRF-Token": csrf,
            "Origin": PASSPORT_HOST,
            "Referer": PWL_URL,
        },
        timeout=timeout,
    )
    link = resp.get("link") if isinstance(resp, dict) else None
    if not link:
        raise YandexAuthError(f"Passport не вернул ссылку для QR-кода: {resp}")

    return QrLoginSession(opener, jar, csrf, auth_json, link)


def wait_qr_login(session, timeout=180, interval=2.0, on_wait=None):
    """Ожидает подтверждения QR-входа и возвращает x_token."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        token = session.poll()
        if token:
            return token
        if on_wait:
            on_wait()
        time.sleep(interval)
    raise YandexAuthError("Время ожидания QR-входа истекло")


def exchange_session_id(session_id):
    """Одноразовая миграция старого cookie Session_id в OAuth x_token."""
    if not session_id:
        raise YandexAuthError("Пустой Session_id")
    return _exchange_cookie_header(f"Session_id={session_id}", PASSPORT_DOMAIN)


def get_music_token(x_token):
    """Обменивает x_token на OAuth-токен, принимаемый Glagol/Quasar."""
    if not x_token:
        raise YandexAuthError("Пустой x_token")
    resp = _request_plain(
        MUSIC_TOKEN_URL,
        method="POST",
        data={
            "client_secret": MUSIC_CLIENT_SECRET,
            "client_id": MUSIC_CLIENT_ID,
            "grant_type": "x-token",
            "access_token": x_token,
        },
    )
    if not isinstance(resp, dict) or not resp.get("access_token"):
        raise YandexAuthError(f"Не удалось получить music_token: {resp}")
    return resp["access_token"]


def _oauth_request(url, music_token, timeout=15):
    if not music_token:
        raise YandexAuthError("Пустой music_token")
    return _request_plain(
        url,
        headers={"Authorization": f"OAuth {music_token}"},
        timeout=timeout,
    )


def list_devices(music_token):
    """Возвращает список устройств из облака Яндекса."""
    resp = _oauth_request(GLAGOL_HOST + "/glagol/device_list", music_token)
    if not isinstance(resp, dict):
        raise YandexAuthError("Неожиданный ответ device_list")
    if resp.get("status") not in (None, "ok") or "devices" not in resp:
        raise YandexAuthError(f"device_list вернул ошибку: {resp}")
    return resp["devices"]


def get_glagol_token(music_token, device_id, platform):
    """Получает conversationToken для локального Glagol API колонки."""
    url = GLAGOL_HOST + "/glagol/token?" + urllib.parse.urlencode({
        "device_id": device_id,
        "platform": platform,
    })
    resp = _oauth_request(url, music_token)
    if not isinstance(resp, dict) or not resp.get("token"):
        raise YandexAuthError(f"Не удалось получить Glagol token: {resp}")
    return resp["token"]


class YandexCredentials:
    """Потокобезопасный кэш x_token/music_token для bridge.py."""

    def __init__(self, x_token="", session_id=""):
        self.x_token = (x_token or "").strip()
        self.session_id = (session_id or "").strip()
        self._music_token = None
        self._lock = threading.RLock()

    def get_x_token(self):
        if self.x_token:
            return self.x_token
        with self._lock:
            if not self.x_token:
                if not self.session_id:
                    raise YandexAuthError(
                        "Не задан x_token. Запустите setup.py и войдите по QR-коду."
                    )
                self.x_token = exchange_session_id(self.session_id)
            return self.x_token

    def get_music_token(self, force=False):
        with self._lock:
            if force:
                self._music_token = None
            if not self._music_token:
                self._music_token = get_music_token(self.get_x_token())
            return self._music_token

    def get_glagol_token(self, device_id, platform):
        try:
            return get_glagol_token(
                self.get_music_token(), device_id, platform
            )
        except YandexAuthError as e:
            if e.status == 403:
                return get_glagol_token(
                    self.get_music_token(force=True), device_id, platform
                )
            raise

    def get_devices(self):
        try:
            return list_devices(self.get_music_token())
        except YandexAuthError as e:
            if e.status == 403:
                return list_devices(self.get_music_token(force=True))
            raise


def is_station_device(device):
    """Отсекает мобильные приложения и не-аудио устройства из device_list."""
    platform = str(device.get("platform") or "")
    if platform in NON_SPEAKER_PLATFORMS:
        return False
    if platform.startswith(APP_PLATFORM_PREFIXES):
        return False
    return True


def discover_local_speakers(timeout=4.0):
    """
    Ищет колонки в локальной сети по mDNS (_yandexio._tcp.local.).

    Возвращает список словарей с id/device_id/platform/host/port/name.
    Если пакет zeroconf не установлен — возвращает пустой список.
    """
    try:
        from zeroconf import ServiceBrowser, ServiceStateChange, Zeroconf
    except ImportError:
        return []

    found = {}

    def on_change(zeroconf, service_type, name, state_change, **_kwargs):
        if state_change is not ServiceStateChange.Added:
            return
        try:
            try:
                info = zeroconf.get_service_info(service_type, name, timeout=2000)
            except TypeError:
                info = zeroconf.get_service_info(service_type, name)
            if not info or len(info.addresses) != 1:
                return
            props = {
                (k.decode() if isinstance(k, bytes) else k):
                (v.decode() if isinstance(v, bytes) else v)
                for k, v in (info.properties or {}).items()
            }
            device_id = props.get("deviceId")
            if not device_id:
                return
            found[device_id] = {
                "id": device_id,
                "device_id": device_id,
                "platform": props.get("platform", ""),
                "host": str(ipaddress.ip_address(info.addresses[0])),
                "port": info.port,
                "name": props.get("name") or props.get("deviceName") or device_id,
            }
        except Exception:
            return

    try:
        zc = Zeroconf()
    except Exception:
        return []
    try:
        browser = ServiceBrowser(zc, "_yandexio._tcp.local.", handlers=[on_change])
    except Exception:
        try:
            zc.close()
        except Exception:
            pass
        return []
    try:
        time.sleep(timeout)
    finally:
        try:
            browser.cancel()
        except Exception:
            pass
        try:
            zc.close()
        except Exception:
            pass

    return list(found.values())
