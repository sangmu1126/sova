from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

import pytest

from sova.adapters.haproxy_map_route import HAProxyMapRoute
from sova.domain.contracts import ContractError


@pytest.fixture
def edge(tmp_path, monkeypatch):
    directory = tmp_path / "edge"
    directory.mkdir(mode=0o700)
    route_file = directory / "active.map"
    route_file.write_text("active source_app\n")
    selected = ["source_app"]
    replies = ["source", "source"]
    commands = []

    def exchange(command):
        commands.append(command)
        if command.startswith("show map "):
            return "0xc1 active " + selected[0]
        selected[0] = command.rsplit(" ", 1)[-1]
        assert route_file.read_text() == f"active {selected[0]}\n"
        return ""

    route = HAProxyMapRoute(
        map_file=str(route_file), runtime_map="/run/sova-route/active.map",
        socket_path="/run/sova-route/edge.sock",
        sides={"source": "source_app", "target": "target_app"},
        observe=lambda: replies.pop(0),
    )
    monkeypatch.setattr(route, "_exchange", exchange)
    return route, route_file, selected, replies, commands


def test_durable_switch_precedes_runtime_and_readback_checks_requests(edge):
    route, route_file, _, replies, commands = edge
    assert route.get() == "source"
    route.set("target")
    assert route_file.read_text() == "active target_app\n"
    replies[:] = ["target", "source"]
    assert route.get() is None
    replies[:] = ["target", "target"]
    assert route.get() == "target"
    route.set("target")
    assert sum(command.startswith("set map ") for command in commands) == 1


def test_ambiguous_route_outcome_is_never_reapplied(edge, monkeypatch):
    route, route_file, _, _, commands = edge
    exchange = route._exchange

    def lost(command):
        if command.startswith("set map "):
            raise OSError("lost before delivery")
        return exchange(command)

    monkeypatch.setattr(route, "_exchange", lost)
    with pytest.raises(OSError, match="lost before delivery"):
        route.set("target")
    assert route_file.read_text() == "active target_app\n"
    assert route.get() is None
    before = len(commands)
    with pytest.raises(ContractError, match="disagree"):
        route.set("source")
    assert len(commands) == before + 1 and commands[-1].startswith("show map ")


def test_symlink_and_unknown_backend_are_refused(edge):
    route, route_file, _, _, commands = edge
    with pytest.raises(ContractError, match="Unregistered"):
        route.set("unknown route")
    assert not commands
    route_file.rename(route_file.parent / "original.map")
    route_file.symlink_to(Path("original.map"))
    assert route.get() is None


def test_replacing_the_directory_during_runtime_verification_does_not_publish(edge, monkeypatch):
    route, route_file, _, _, commands = edge
    exchange = route._exchange
    parked = route_file.parent.with_name("detached")

    def replace_directory(command):
        if command.startswith("show map ") and not parked.exists():
            route_file.parent.rename(parked)
            route_file.parent.mkdir(mode=0o700)
            route_file.write_text("active source_app\n")
        return exchange(command)

    monkeypatch.setattr(route, "_exchange", replace_directory)
    with pytest.raises(ContractError, match="directory changed"):
        route.set("target")
    assert route_file.read_text() == (parked / route_file.name).read_text() == "active source_app\n"
    assert len(commands) == 1 and commands[0].startswith("show map ")
    assert list(parked.glob(".sova-route-*")) == []


def test_slow_partial_runtime_reply_cannot_extend_the_exchange_deadline(monkeypatch):
    monkeypatch.setattr("sova.adapters.haproxy_map_route._RUNTIME_TIMEOUT", .2)
    with TemporaryDirectory(dir="/tmp", prefix="sova-edge-test-") as temp:
        root = Path(temp).resolve()
        path = root / "edge.sock"
        route = HAProxyMapRoute(map_file=str(root / "active.map"), runtime_map="/run/sova-route/active.map",
                                socket_path=str(path), sides={"source": "source_app", "target": "target_app"},
                                observe=lambda: "source")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(path))
            path.chmod(0o600)
            server.listen()
            contacted = Event()

            def slow_peer():
                peer, _ = server.accept()
                with peer:
                    assert peer.recv(256).startswith(b"show map ")
                    contacted.set()
                    try:
                        for part in (b"0x", b"ab", b"c1 ", b"active ", b"source_app\n"):
                            peer.sendall(part)
                            time.sleep(.06)
                    except BrokenPipeError:
                        pass

            listener = Thread(target=slow_peer, daemon=True)
            listener.start()
            started = time.monotonic()
            try:
                with pytest.raises(TimeoutError):
                    route._runtime()
                assert contacted.is_set()
                assert time.monotonic() - started < 1
            finally:
                listener.join(1)
