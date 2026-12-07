"""Integration test of the open-loop load generator against a local fake server that speaks the
WasmBox HTTP contract (no cluster). Fake data stays in a temp dir, never in results/."""
import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from wasabi_exp import loadgen, stats  # noqa: E402

GOLDEN = {"ok-in": "app=hello result=hello-wasabi", "wrong-in": "app=prime n=1 count=0 checksum=0",
          "slow-in": "app=hello result=hello-wasabi", "err-in": "x"}
INPUTS = {k: {"param": k} for k in GOLDEN}


def start_server(port_box: list, seen: list):
    async def handle(req: web.Request):
        body = await req.json()
        p = body["parameter"]
        seen.append((time.monotonic(), req.headers.get("Memory-Request"), req.headers.get("cpu_quota"),
                     req.headers.get("Host")))
        if p == "slow-in":
            await asyncio.sleep(1.5)
        if p == "err-in":
            return web.Response(status=503, text="queue full", headers={"Pod": "pod-1"})
        out = GOLDEN["ok-in"] if p in ("ok-in", "slow-in") else "app=prime n=1 count=9 checksum=9"
        return web.Response(text=f"WASM output: {out}\n", headers={"Pod": "pod-1", "Execution-Time": "3",
                                                                    "Wasmbox-Recv-Unix-Us": str(int(time.time() * 1e6))})

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        app = web.Application()
        app.router.add_post("/{m}", handle)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, "127.0.0.1", 0)
        loop.run_until_complete(site.start())
        port_box.append(site._server.sockets[0].getsockname()[1])
        loop.run_forever()
    threading.Thread(target=run, daemon=True).start()
    while not port_box:
        time.sleep(0.01)


@pytest.fixture(scope="module")
def server():
    port, seen = [], []
    start_server(port, seen)
    return f"http://127.0.0.1:{port[0]}", seen


def test_open_loop_classification_and_conservation(server, tmp_path):
    url, seen = server
    routing = {"a": {"service": "s", "path": "/a.cwasm", "host": "s.wasabi-exp.wasabi.local"}}
    sched = [loadgen.Req(i * 50.0, "a", "c", inp, 64, 500)
             for i, inp in enumerate(["ok-in"] * 10 + ["wrong-in", "slow-in", "err-in"])]
    lg = loadgen.LoadGen(routing, INPUTS, GOLDEN, tmp_path, timeout_s=1.0)
    s = asyncio.run(lg.run(sched))
    df = stats.load_requests(tmp_path / "requests.csv")
    assert s["offered"] == 13 and s["conservation_ok"]
    assert df["correct"].sum() == 10
    assert (df["error"] == "timeout").sum() == 1                       # slow-in > 1 s timeout
    assert df["error"].str.startswith("wrong_output").sum() == 1
    assert df["error"].str.startswith("http_503").sum() == 1
    rs = stats.run_summary(df, duration_s=0.65)
    assert rs["conservation_ok"] and rs["correct"] == 10
    # headers forwarded
    assert all(h[1] == "64" and h[2] == "500" and h[3] == "s.wasabi-exp.wasabi.local" for h in seen[-13:])


def test_open_loop_does_not_wait_for_slow_responses(server, tmp_path):
    """Open loop: a slow response must not delay later sends (no closed-loop queue hiding)."""
    url, _ = server
    routing = {"a": {"service": "s", "path": "/a.cwasm", "host": "h"}}
    sched = [loadgen.Req(0.0, "a", "c", "slow-in")] + [loadgen.Req(100.0 + i * 100.0, "a", "c", "ok-in") for i in range(5)]
    lg = loadgen.LoadGen(routing, INPUTS, GOLDEN, tmp_path, timeout_s=5.0)
    asyncio.run(lg.run(sched))
    df = stats.load_requests(tmp_path / "requests.csv").sort_values("scheduled_ms")
    lag = (df["send_ms"] - df["scheduled_ms"]).iloc[1:]
    assert lag.max() < 50, f"sends were delayed by outstanding requests: {lag.tolist()}"


def test_generator_lag_is_recorded_as_drop(server, tmp_path):
    url, _ = server
    routing = {"a": {"service": "s", "path": "/a.cwasm", "host": "h"}}
    lg = loadgen.LoadGen(routing, INPUTS, GOLDEN, tmp_path, timeout_s=2.0, max_lag_ms=-1.0)  # every send counts as late
    s = asyncio.run(lg.run([loadgen.Req(0.0, "a", "c", "ok-in"), loadgen.Req(10.0, "a", "c", "ok-in")]))
    assert s["dropped"] == 2 and s["sent"] == 0 and s["conservation_ok"]


def test_safety_stop_drops_remaining(server, tmp_path):
    url, _ = server
    routing = {"a": {"service": "s", "path": "/a.cwasm", "host": "h"}}
    ev = threading.Event()
    ev.set()
    lg = loadgen.LoadGen(routing, INPUTS, GOLDEN, tmp_path, timeout_s=2.0, stop_event=ev)
    s = asyncio.run(lg.run([loadgen.Req(0.0, "a", "c", "ok-in")]))
    df = stats.load_requests(tmp_path / "requests.csv")
    assert s["dropped"] == 1 and df["error"].iloc[0] == "dropped:safety_stop"


@pytest.fixture(autouse=True)
def _ingress(server, monkeypatch):
    url, _ = server
    orig = loadgen.LoadGen.__init__

    def init(self, *a, **kw):
        kw.setdefault("ingress_url", url)
        orig(self, *a, **kw)
    monkeypatch.setattr(loadgen.LoadGen, "__init__", init)


def test_multiprocess_replay_merges_shards(server, tmp_path):
    """procs > 1: shards share one time origin; merged output keeps conservation and schedule timing."""
    url, _ = server
    routing = {"a": {"service": "s", "path": "/a.cwasm", "host": "h"}}
    sched = [loadgen.Req(i * 20.0, "a", "c", "ok-in", 64, 500) for i in range(40)]
    s = loadgen.replay(sched, routing, tmp_path, procs=2, inputs=INPUTS, golden=GOLDEN,
                       timeout_s=2.0, ingress_url=url)
    df = stats.load_requests(tmp_path / "requests.csv")
    assert s["client_procs"] == 2 and s["offered"] == 40 and s["conservation_ok"]
    assert len(df) == 40 and df["correct"].sum() == 40
    assert sorted(df["scheduled_ms"].tolist()) == [i * 20.0 for i in range(40)]
    assert (df["send_ms"] - df["scheduled_ms"]).abs().max() < 100   # shards honour the shared origin
    saved = json.loads((tmp_path / "loadgen-summary.json").read_text())
    assert saved["client_procs"] == 2


@pytest.mark.skipif(sys.platform == "win32", reason="RLIMIT_NOFILE is POSIX-only")
def test_client_fd_limit_raised_to_hard(server, tmp_path):
    """Regression (runbook 15): the client must not run with the 1024 soft fd limit, otherwise
    >1k outstanding requests fail in the client as ClientConnectorError (EMFILE)."""
    import resource
    _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    routing = {"a": {"service": "s", "path": "/a.cwasm", "host": "h"}}
    lg = loadgen.LoadGen(routing, INPUTS, GOLDEN, tmp_path, timeout_s=2.0)
    s = asyncio.run(lg.run([loadgen.Req(0.0, "a", "c", "ok-in")]))
    expect = hard if hard != resource.RLIM_INFINITY else 1048576
    assert s["client_nofile_soft"] == expect
