"""MQTT adapter against a broker that forces the username as client ID (#1265).

Mosquitto with ``use_username_as_clientid true`` replaces every client ID by the username.
An adapter instance that opens one connection for publish and a second one for subscribe
then has both connections take each other over in a reconnect loop. With a single shared
connection, SOURCE and DEST traffic run side by side on one stable session.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import tempfile
import time
from unittest.mock import AsyncMock, MagicMock

import aiomqtt
import pytest

from obs.adapters.mqtt.adapter import MqttAdapter
from tests.adapters.conftest import make_binding

TAKEOVER = "already connected, closing old connection"
OBS_USER = "obs-user"
# One failed CONNECT costs the adapter aiomqtt's 10 s timeout plus its 5 s reconnect
# delay; waiting longer than that keeps a single lost attempt from failing the test.
CONNECT_TIMEOUT = 30
# MQTT 3.1.1 CONNECT (clean session, keepalive 10 s, client ID "probe"); any CONNACK
# shows the broker answers, even one refusing the probe for lacking a username.
_PROBE_CONNECT = bytes([0x10, 17, 0, 4]) + b"MQTT" + bytes([4, 2, 0, 10, 0, 5]) + b"probe"
_CONNACK_HEADER = bytes([0x20, 2])


def _broker_answers(port: int) -> bool:
    """True once the broker answers an MQTT CONNECT, not just once the port accepts TCP."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5) as sock:
            sock.settimeout(0.5)
            sock.sendall(_PROBE_CONNECT)
            return sock.recv(len(_CONNACK_HEADER)) == _CONNACK_HEADER
    except OSError:
        return False


@pytest.fixture(scope="module")
def username_clientid_broker():
    """A dedicated Mosquitto that enforces ``use_username_as_clientid true``."""
    image = os.environ.get("OBS_TEST_MOSQUITTO_IMAGE", "eclipse-mosquitto:2")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    with tempfile.NamedTemporaryFile(mode="w", suffix=".conf", delete=False, prefix="obs_test_mosquitto_uuc_") as cfg:
        cfg.write("listener 1883\nallow_anonymous true\nuse_username_as_clientid true\nconnection_messages true\nlog_dest stdout\n")

    cid = (
        subprocess.check_output(
            ["docker", "run", "-d", "-p", f"127.0.0.1:{port}:1883", "-v", f"{cfg.name}:/mosquitto/config/mosquitto.conf:ro", image],
        )
        .decode()
        .strip()
    )
    try:
        deadline = time.monotonic() + 15
        # A published Docker port can accept TCP before Mosquitto listens behind it.
        while not _broker_answers(port):
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Mosquitto test broker did not become ready on port {port}")
            time.sleep(0.1)
        yield port, cid
    finally:
        subprocess.run(["docker", "stop", cid], check=False, capture_output=True)
        subprocess.run(["docker", "rm", cid], check=False, capture_output=True)
        os.unlink(cfg.name)


def _broker_log(cid: str) -> str:
    logs = subprocess.run(["docker", "logs", cid], check=False, capture_output=True, text=True)
    return logs.stdout + logs.stderr


async def _wait_for(predicate, timeout: float) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.05)


async def test_source_and_dest_share_one_stable_connection(username_clientid_broker):
    port, cid = username_clientid_broker
    bus = MagicMock()
    bus.publish = AsyncMock()
    adapter = MqttAdapter(event_bus=bus, config={"host": "127.0.0.1", "port": port, "username": OBS_USER, "client_id": "obs-explicit"})
    source = make_binding({"topic": "regression/in", "source_data_type": "int"}, direction="SOURCE")
    dest = make_binding({"topic": "regression/out"}, direction="DEST")

    def received() -> list[int]:
        return [call.args[0].value for call in bus.publish.await_args_list if getattr(call.args[0], "binding_id", None) == source.id]

    outputs: list[str] = []
    await adapter.connect()
    try:
        await adapter.reload_bindings([source, dest])
        await _wait_for(lambda: adapter.connected, timeout=CONNECT_TIMEOUT)

        async with aiomqtt.Client(hostname="127.0.0.1", port=port, username="tester", identifier="tester") as tester:
            await tester.subscribe("regression/out")

            async def collect():
                async for message in tester.messages:
                    outputs.append(message.payload.decode())

            collector = asyncio.create_task(collect())
            try:
                # Longer than the adapter's 5 s reconnect delay, so a takeover loop shows up.
                for i in range(1, 61):
                    await tester.publish("regression/in", str(i))
                    await adapter.write(dest, i)
                    await asyncio.sleep(0.1)
                await _wait_for(lambda: len(outputs) >= 60 and len(received()) >= 60, timeout=5)
            finally:
                collector.cancel()
    finally:
        await adapter.disconnect()

    assert received() == list(range(1, 61))
    assert outputs == [str(i) for i in range(1, 61)]
    log = _broker_log(cid)
    assert TAKEOVER not in log
    # one session for the adapter, identified by its username as the broker enforces
    assert log.count(f"as {OBS_USER} ") == 1


async def test_new_binding_on_subscribed_topic_gets_the_retained_value(username_clientid_broker):
    """A second SOURCE binding on an already subscribed topic receives the retained
    value without a new publication: the adapter subscribes the topic again, and
    Mosquitto resends the retained message (review on PR #1498)."""
    port, _cid = username_clientid_broker
    bus = MagicMock()
    bus.publish = AsyncMock()
    adapter = MqttAdapter(event_bus=bus, config={"host": "127.0.0.1", "port": port, "username": "obs-retained"})
    first = make_binding({"topic": "regression/retained", "source_data_type": "int"}, direction="SOURCE")
    second = make_binding({"topic": "regression/retained", "source_data_type": "int"}, direction="SOURCE")

    def values(binding) -> list[int]:
        return [call.args[0].value for call in bus.publish.await_args_list if getattr(call.args[0], "binding_id", None) == binding.id]

    async with aiomqtt.Client(hostname="127.0.0.1", port=port, username="retainer", identifier="retainer") as tester:
        await tester.publish("regression/retained", "23", retain=True)

    await adapter.connect()
    try:
        await adapter.reload_bindings([first])
        await _wait_for(lambda: values(first) == [23], timeout=CONNECT_TIMEOUT)
        await adapter.reload_bindings([first, second])
        await _wait_for(lambda: values(second) == [23], timeout=5)
    finally:
        await adapter.disconnect()
