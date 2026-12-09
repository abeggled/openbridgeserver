"""API Client: die DNS-Auflösung der Ziel-URL darf den Event-Loop nicht anhalten (#529).

Der künstliche Resolver blockiert, bis er freigegeben wird. Freigeben kann ihn nur
eine Koroutine auf dem Event-Loop. Läuft die Auflösung im Loop-Thread, kommt diese
Koroutine erst nach dem Timeout des Resolvers dran: die Freigabe fehlt, und der
Resolver meldet den Loop-Thread als seinen Thread.
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock, patch

from obs.logic.manager import LogicManager
from tests.unit._api_client_fakes import serve_via_request
from tests.unit.conftest import edge, node
from tests.unit.test_api_client import _flow, _make_manager, _mock_response

RESOLVER_TIMEOUT_S = 2.0


class _BlockingResolver:
    """Ersatz für ``socket.getaddrinfo``, der bis zur Freigabe blockiert."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.calls: list[tuple[int, bool]] = []  # (Thread-ID, rechtzeitig freigegeben)
        self.waiting = threading.Event()

    def __call__(self, host, port, *args, **kwargs):
        self.waiting.set()
        released = self.release.wait(timeout=RESOLVER_TIMEOUT_S)
        self.calls.append((threading.get_ident(), released))
        return [(None, None, None, None, ("93.184.216.34", port or 80))]


async def _run_while_releasing(manager: LogicManager, graph_id: str, flow, overrides: dict, resolver: _BlockingResolver) -> dict:
    loop_thread = threading.get_ident()
    task = asyncio.create_task(manager._execute_graph(graph_id, "test", flow, overrides))
    while not task.done():
        if resolver.waiting.is_set():
            resolver.release.set()
        await asyncio.sleep(0.005)
    outputs = await task
    assert resolver.calls, "resolver was never called"
    for thread_id, released in resolver.calls:
        assert thread_id != loop_thread, "DNS resolution ran on the event loop thread"
        assert released, "event loop was blocked while the resolver waited"
    return outputs


def _mock_http_client(mock_client_cls) -> AsyncMock:
    mock_client = AsyncMock()
    mock_client_cls.return_value.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)
    mock_client.request = AsyncMock(return_value=_mock_response(200, {"ok": True}))
    serve_via_request(mock_client)
    return mock_client


@patch("obs.logic.manager.httpx.AsyncClient")
def test_api_client_resolves_target_off_the_event_loop(mock_client_cls):
    mock_client = _mock_http_client(mock_client_cls)
    manager = _make_manager()
    flow = _flow([node("ac", "api_client", {"url": "http://slow-dns.example/api", "method": "GET"})])
    graph_id = "g-async-dns"
    manager._graphs[graph_id] = ("test", True, flow)
    manager._node_state[graph_id] = {}
    resolver = _BlockingResolver()

    with (
        patch("obs.security.url_targets.socket.getaddrinfo", side_effect=resolver),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
    ):
        outputs = asyncio.run(_run_while_releasing(manager, graph_id, flow, {"ac": {"trigger": True}}, resolver))

    assert outputs["ac"]["success"] is True
    assert mock_client.request.await_count == 1


@patch("obs.logic.manager.httpx.AsyncClient")
def test_api_client_after_host_check_resolves_target_off_the_event_loop(mock_client_cls):
    """Zweiter Pfad: API Client hinter einem Host-Check, der auf einen API Client folgt."""
    mock_client = _mock_http_client(mock_client_cls)
    manager = _make_manager()
    flow = _flow(
        [
            node("cv", "const_value", {"value": "true", "data_type": "bool"}),
            node("ac1", "api_client", {"url": "http://slow-dns.example/one", "method": "GET"}),
            node("hc", "host_check", {"host": "192.168.1.1", "timeout_s": 1, "count": 1}),
            node("ac2", "api_client", {"url": "http://slow-dns.example/two", "method": "GET"}),
        ],
        [
            edge("cv", "ac1", "value", "trigger"),
            edge("ac1", "hc", "success", "trigger"),
            edge("hc", "ac2", "reachable", "trigger"),
        ],
    )
    graph_id = "g-async-dns-post-hc"
    manager._graphs[graph_id] = ("test", True, flow)
    manager._node_state[graph_id] = {}
    resolver = _BlockingResolver()

    with (
        patch("obs.security.url_targets.socket.getaddrinfo", side_effect=resolver),
        patch("obs.api.v1.websocket.get_ws_manager", side_effect=RuntimeError("no ws")),
        patch("obs.logic.manager._ping_host", new_callable=AsyncMock, return_value=(True, 2.0)),
    ):
        outputs = asyncio.run(_run_while_releasing(manager, graph_id, flow, {}, resolver))

    assert outputs["ac2"]["success"] is True
    assert mock_client.request.await_count == 2
    assert len(resolver.calls) == 2
