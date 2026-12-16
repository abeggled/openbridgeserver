"""go2rtc-Adapter (#1479) — Kamera-Stream-Quelle für das Kamera-Widget.

go2rtc liefert Kamerastreams per WebRTC und MSE über *einen* WebSocket-Endpunkt. Frigate
bringt go2rtc mit und reicht genau diesen Endpunkt unter ``/live/{webrtc,mse}/api/ws`` durch.
Ein einziger Adaptertyp deckt deshalb beide ab; ``server_type`` legt fest, wo Streamliste,
WebSocket und Snapshot liegen und wie sich der Adapter anmeldet:

* ``go2rtc``  — eigenständige go2rtc-Instanz, Standard-Port 1984, optional Basic Auth aus
  go2rtcs ``api.username``/``api.password``. Jeder Stream aus ``/api/streams`` erscheint als
  eigene „Kamera“ mit genau diesem einen Stream.
* ``frigate`` — Frigate-NVR, Standard-Port 5000 (interne API ohne Anmeldung). Für Port 8971
  (mit Anmeldung, meist HTTPS) ``username``/``password`` setzen: der Adapter meldet sich über
  ``POST /api/login`` an und schickt das Cookie ``frigate_token`` mit; bei 401 meldet er sich
  einmal neu an. Frigate gruppiert die Streams je Kamera (``cameras.<name>.live.streams`` in
  ``/api/config``, typischerweise Haupt- und Substream).

Der Adapter hat keine Bindings: er liefert dem Kamera-Widget die Streamliste und dem
Stream-Endpunkt (``obs/api/v1/camera_streams.py``) Ziel-URL und Anmeldedaten. Die
Zugangsdaten verlassen den Server nie. Videodaten laufen nie durch den Adapter —
WebRTC-Medien gehen direkt von go2rtc zum Browser, MSE nur dann über OBS, wenn die Instanz
``mse_mode = "proxy"`` gesetzt hat.

Ereignisse, Belegung und PTZ von Frigate brauchen keinen eigenen Adapter: Frigate
veröffentlicht sie per MQTT, sie lassen sich mit dem MQTT-Adapter binden.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import ssl as ssl_lib
import time
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, Field

from obs.adapters.base import AdapterBase
from obs.adapters.registry import register

logger = logging.getLogger(__name__)

StreamKind = Literal["webrtc", "mse"]
ServerType = Literal["go2rtc", "frigate"]

DEFAULT_PORTS: dict[str, int] = {"go2rtc": 1984, "frigate": 5000}
HEALTH_PATHS: dict[str, str] = {"go2rtc": "/api", "frigate": "/api/version"}
FRIGATE_TOKEN_COOKIE = "frigate_token"

HEALTH_INTERVAL = 60.0
CAMERA_CACHE_SECONDS = 30.0
HTTP_TIMEOUT = 10.0
_sleep = asyncio.sleep  # module seam: tests run the health loop without waiting


class Go2rtcAdapterConfig(BaseModel):
    server_type: ServerType = "go2rtc"
    host: str = ""
    # Leer = Standard-Port des Server-Typs (go2rtc 1984, Frigate 5000).
    port: int | None = Field(default=None, ge=1, le=65535)
    ssl: bool = False
    verify_tls: bool = True
    username: str = ""
    password: str = Field(default="", json_schema_extra={"format": "password"})
    # direct: der Browser holt MSE selbst bei go2rtc (keine Last auf OBS).
    # proxy:  OBS reicht den MSE-Stream durch (Fernzugriff, HTTPS-Visu, Login).
    mse_mode: Literal["direct", "proxy"] = "direct"

    @property
    def effective_port(self) -> int:
        return self.port if self.port is not None else DEFAULT_PORTS[self.server_type]


class Go2rtcBindingConfig(BaseModel):
    """Der go2rtc-Adapter hat keine Bindings."""


@dataclass(frozen=True)
class StreamInfo:
    label: str
    src: str


@dataclass(frozen=True)
class CameraInfo:
    name: str
    streams: tuple[StreamInfo, ...]


class StreamSourceError(Exception):
    """Der Kamera-Server ist nicht erreichbar oder lehnt die Anfrage ab."""


@register
class Go2rtcAdapter(AdapterBase):
    adapter_type = "GO2RTC"
    config_schema: type[BaseModel] = Go2rtcAdapterConfig
    binding_config_schema: type[BaseModel] = Go2rtcBindingConfig
    writes_values = False

    def __init__(self, event_bus: Any, config: dict | None = None, **kwargs: Any) -> None:
        super().__init__(event_bus, config, **kwargs)
        self._cfg = Go2rtcAdapterConfig(**(config or {}))
        self._health_task: asyncio.Task | None = None
        self._cameras: list[CameraInfo] = []
        self._cameras_at = 0.0
        self._cameras_lock = asyncio.Lock()
        self._frigate_token: str | None = None
        self._login_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Endpunkte
    # ------------------------------------------------------------------

    @property
    def cfg(self) -> Go2rtcAdapterConfig:
        return self._cfg

    @property
    def is_frigate(self) -> bool:
        return self._cfg.server_type == "frigate"

    @property
    def groups_cameras(self) -> bool:
        """Liefert die Quelle mehrere Streams je Kamera (Frigate) statt einer flachen Liste?"""
        return self.is_frigate

    def _origin(self, scheme_secure: str, scheme_plain: str) -> str:
        host = self._cfg.host.strip()
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"  # IPv6-Literal
        return f"{scheme_secure if self._cfg.ssl else scheme_plain}://{host}:{self._cfg.effective_port}"

    @property
    def http_base(self) -> str:
        return self._origin("https", "http")

    @property
    def ws_base(self) -> str:
        return self._origin("wss", "ws")

    def ws_path(self, kind: StreamKind) -> str:
        """Pfad des go2rtc-WebSockets für *kind* (ohne Query)."""
        if self.is_frigate:
            return f"/live/{kind}/api/ws"
        # go2rtc spricht WebRTC und MSE über denselben WebSocket.
        return "/api/ws"

    def ws_url(self, kind: StreamKind, src: str) -> str:
        return f"{self.ws_base}{self.ws_path(kind)}?{urlencode({'src': src})}"

    def mse_direct_url(self, src: str) -> str | None:
        """URL, unter der der Browser MSE selbst holen darf — nur im Modus ``direct``.

        Mit Anmeldedaten gibt es keinen direkten Weg: der Browser kennt sie nicht und soll
        sie auch nicht bekommen.
        """
        if self._cfg.mse_mode != "direct" or self._cfg.username:
            return None
        return self.ws_url("mse", src)

    def ssl_context(self) -> ssl_lib.SSLContext | None:
        if not self._cfg.ssl:
            return None
        ctx = ssl_lib.create_default_context()
        if not self._cfg.verify_tls:
            ctx.check_hostname = False
            ctx.verify_mode = ssl_lib.CERT_NONE
        return ctx

    # ------------------------------------------------------------------
    # HTTP und Anmeldung
    # ------------------------------------------------------------------

    def _http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.http_base,
            timeout=HTTP_TIMEOUT,
            verify=self._cfg.verify_tls,
            follow_redirects=False,
        )

    async def _frigate_login(self) -> None:
        async with self._http_client() as client:
            resp = await client.post("/api/login", json={"user": self._cfg.username, "password": self._cfg.password})
        token = resp.cookies.get(FRIGATE_TOKEN_COOKIE)
        if resp.status_code >= 400 or not token:
            raise StreamSourceError("login failed")
        self._frigate_token = token

    async def auth_headers(self) -> dict[str, str]:
        """Header, mit denen HTTP- und WebSocket-Anfragen sich anmelden."""
        if not self._cfg.username:
            return {}
        if self.is_frigate:
            async with self._login_lock:
                if self._frigate_token is None:
                    await self._frigate_login()
            return {"Cookie": f"{FRIGATE_TOKEN_COOKIE}={self._frigate_token}"}
        token = base64.b64encode(f"{self._cfg.username}:{self._cfg.password}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    async def _on_unauthorized(self) -> bool:
        """Auf eine 401-Antwort reagieren; True, wenn ein erneuter Versuch sinnvoll ist.

        Nur ein Frigate-Token kann ablaufen; Basic Auth wird durch Wiederholen nicht richtiger.
        """
        if not (self.is_frigate and self._cfg.username):
            return False
        async with self._login_lock:
            self._frigate_token = None
        return True

    async def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Anfrage mit Anmeldung; bei 401 genau ein erneuter Versuch, wenn sinnvoll."""
        async with self._http_client() as client:
            resp = await client.request(method, path, headers=await self.auth_headers(), **kwargs)
            if resp.status_code == 401 and await self._on_unauthorized():
                resp = await client.request(method, path, headers=await self.auth_headers(), **kwargs)
        if resp.status_code == 401:
            raise StreamSourceError("unauthorized")
        if resp.status_code >= 400:
            raise StreamSourceError(f"HTTP {resp.status_code}")
        return resp

    # ------------------------------------------------------------------
    # Kameras / Streams
    # ------------------------------------------------------------------

    async def _fetch_cameras(self) -> list[CameraInfo]:
        """Kamera- und Streamliste frisch vom Server holen."""
        if self.is_frigate:
            return await self._fetch_frigate_cameras()
        data = (await self.request("GET", "/api/streams")).json()
        if not isinstance(data, dict):
            return []
        return [CameraInfo(name=name, streams=(StreamInfo(label=name, src=name),)) for name in sorted(data) if isinstance(name, str) and name]

    async def _fetch_frigate_cameras(self) -> list[CameraInfo]:
        config = (await self.request("GET", "/api/config")).json()
        cameras = config.get("cameras") if isinstance(config, dict) else None
        if not isinstance(cameras, dict):
            return []
        go2rtc = config.get("go2rtc")
        restreams = go2rtc.get("streams") if isinstance(go2rtc, dict) else None
        known = set(restreams) if isinstance(restreams, dict) else set()

        result: list[CameraInfo] = []
        for name, cam in cameras.items():
            if not isinstance(cam, dict) or cam.get("enabled") is False:
                continue
            live = cam.get("live")
            mapping = live.get("streams") if isinstance(live, dict) else None
            streams: list[StreamInfo] = []
            if isinstance(mapping, dict):
                streams = [StreamInfo(label=str(label), src=src) for label, src in mapping.items() if isinstance(src, str) and src]
            if not streams and name in known:
                # Frigate < 0.15 / ohne live.streams: Restream unter dem Kameranamen.
                streams = [StreamInfo(label=name, src=name)]
            if streams:
                result.append(CameraInfo(name=name, streams=tuple(streams)))
        return result

    async def list_cameras(self, *, force: bool = False) -> list[CameraInfo]:
        async with self._cameras_lock:
            if force or not self._cameras_at or time.monotonic() - self._cameras_at > CAMERA_CACHE_SECONDS:
                self._cameras = await self._fetch_cameras()
                self._cameras_at = time.monotonic()
            return list(self._cameras)

    async def owns_src(self, src: str) -> bool:
        return any(s.src == src for cam in await self.list_cameras() for s in cam.streams)

    async def camera_of(self, src: str) -> str | None:
        for cam in await self.list_cameras():
            if any(s.src == src for s in cam.streams):
                return cam.name
        return None

    def snapshot_request(self, camera: str, src: str, height: int) -> tuple[str, dict[str, Any]]:
        """Pfad und Query-Parameter des Snapshots für *src* (Kamera *camera*)."""
        if self.is_frigate:
            return f"/api/{camera}/latest.jpg", {"h": height}
        return "/api/frame.jpeg", {"src": src, "h": height}

    async def fetch_snapshot(self, src: str, height: int) -> tuple[bytes, str]:
        camera = await self.camera_of(src)
        if camera is None:
            raise StreamSourceError("unknown stream")
        path, params = self.snapshot_request(camera, src, height)
        resp = await self.request("GET", path, params=params)
        content_type = resp.headers.get("content-type", "image/jpeg").split(";")[0].strip()
        if not content_type.startswith("image/"):
            raise StreamSourceError("snapshot is not an image")
        return resp.content, content_type

    # ------------------------------------------------------------------
    # Lebenszyklus
    # ------------------------------------------------------------------

    async def connect(self) -> None:
        if not self._cfg.host.strip():
            await self._publish_status(False, "Kein Host konfiguriert", "error", code="streamSourceNoHost")
            return
        self._health_task = asyncio.create_task(self._health_loop(), name=f"{self.adapter_type}-health-{self._instance_id}")

    async def disconnect(self) -> None:
        task, self._health_task = self._health_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self._publish_status(False, "Getrennt", code="streamSourceDisconnected")

    async def _health_loop(self) -> None:
        while True:
            await self.check_health()
            await _sleep(HEALTH_INTERVAL)

    async def check_health(self) -> None:
        """Einmal prüfen und den Status melden — nur bei einer Änderung."""
        try:
            await self.request("GET", HEALTH_PATHS[self._cfg.server_type])
        except (httpx.HTTPError, StreamSourceError) as exc:
            if self._connected or self._last_detail_code != "streamSourceUnreachable":
                logger.warning("%s %s nicht erreichbar: %s", self.adapter_type, self._instance_name, exc)
                await self._publish_status(
                    False,
                    f"Nicht erreichbar: {exc}",
                    "error",
                    code="streamSourceUnreachable",
                    params={"error": str(exc)},
                )
            return
        if not self._connected:
            await self._publish_status(True, "Verbunden", code="streamSourceConnected")

    # ------------------------------------------------------------------
    # Bindings (keine)
    # ------------------------------------------------------------------

    async def read(self, binding: Any) -> Any:
        return None

    async def write(self, binding: Any, value: Any) -> None:
        return None
