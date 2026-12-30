"""Run with the installed wheel. Argument is the preserved data/runs parent."""

import asyncio
import json
import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path
from threading import Event

from threadpoolctl import threadpool_limits

from machinarch.config import load_config
from machinarch.learning.detectors import DetectorId
from machinarch.neural.model import execution
from machinarch.streaming.controller import OpenSession, Session
from machinarch.streaming.drift import reference
from machinarch.streaming.registry import Registry
from machinarch.telemetry.ingest import peak_rss
from machinarch.telemetry.intake import Batch, DeviceProfile, Intake, Sample, Signal
from machinarch.telemetry.local import import_local, query_local, verify_local
from machinarch.telemetry.profile import ChannelSpec, ClockPolicy, EquipmentProfile

now = time.perf_counter


def emit(**kw):
    print(json.dumps(dict(version=version("machinarch"), rss=peak_rss(), **kw)), flush=True)


def ingest(work, limits):
    p = EquipmentProfile(
        schema_version=1,
        equipment_id="pump",
        display_name="Bench pump",
        cadence_s=1,
        gap_factor=1.5,
        clock=ClockPolicy(column="time", basis="offset"),
        channels=(
            ChannelSpec(name="inlet", unit="bar", subsystem="pump", column="inlet", kind="analog"),
        ),
        model_inputs=("inlet",),
    )
    start = datetime(2026, 1, 1, tzinfo=UTC)

    def iso(i):
        return (start + timedelta(seconds=i)).isoformat()

    csv = work / "pump.csv"
    with csv.open("w") as f:
        f.write("time,inlet\n")
        for i in range(8192):
            f.write(f"{iso(i)},{'NaN' if i % 128 == 0 else i % 31}\n")
    t = now()
    m = import_local(work, "pump", csv, p, limits, origin="Synthetic qualification")
    duration = now() - t
    assert verify_local(work, "pump", limits) == m
    t = now()
    rows = list(query_local(work, "pump", limits, iso(6500), iso(6756)))
    assert len(rows) == 256 and sum(r["values"]["inlet"] is None for r in rows) == 2
    emit(
        task="ingest",
        rows=m.rows,
        seconds=duration,
        query_ms=(now() - t) * 1000,
        parquet=sum(x.content.bytes for x in m.parts),
        sha=m.logical_sha256,
    )


def collector(work):
    store = Intake(work)
    store.register(
        DeviceProfile(
            id="pump",
            source="synthetic",
            cadence_ms=1000,
            lateness_ms=1500,
            signals={"tp3": Signal(unit="bar")},
        )
    )
    times = []
    for offset in range(0, 8192, 16):
        batch = Batch(
            items=[
                Sample(event_id=f"n{i}", event_ms=1700000000000 + i * 1000, values={"tp3": i % 17})
                for i in reversed(range(offset, offset + 16))
            ]
        )
        t = now()
        receipt = store.append("pump", batch)
        times.append((now() - t) * 1000)
        assert receipt.accepted == 16 and receipt.finalized == (14 if offset == 0 else 16)
    t = now()
    page = store.history("pump", None, 48)
    assert page.device.finalized == 8190 and page.items[-1].event_id == "n8189"
    emit(
        task="collector",
        batch_ms=times,
        tail_read_ms=(now() - t) * 1000,
        sqlite=sqlite3.sqlite_version,
    )
    with store.connect(write=False) as conn:
        for floor in (0, page.device.last_ms):
            ops = []
            conn.set_progress_handler(lambda ops=ops: ops.append(1) or 0, 100)
            rows = conn.execute(
                "SELECT event_id,event_ms,payload FROM observation "
                "WHERE device=? AND event_ms>? AND event_ms<=? "
                "AND quality IS NULL ORDER BY event_ms",
                ("pump", floor, 1700008191000),
            ).fetchall()
            assert len(rows) == 2
            conn.set_progress_handler(None, 0)
            emit(task="scan_probe", lower=floor, vm_hundreds=len(ops))


async def model(root, work, pool):
    loaded = Registry(root / "data", root / "runs", work).load(
        "synthetic", None, DetectorId.TCN, "cpu"
    )
    emit(task="inference", run=loaded.run, **loaded.model.latency(loaded.model_load_seconds))
    ref = reference(loaded, work, lambda: False)
    session = Session(loaded, OpenSession("synthetic", detector=DetectorId.TCN), ref, pool, Event())
    for pos in (4320, 4337, 4320, 4365, 4300):
        session.rate = -float("inf")
        t = now()
        await session.seek(pos)
        elapsed = now() - t
        assert session.playback.cursor.position == pos
        await session.control("step")
        assert session.last_frame["position"] == pos + 1
        emit(
            task="seek",
            pos=pos,
            ms=elapsed * 1000,
            step_score=session.last_frame["score"],
            digest=session.frame_digest.hexdigest(),
        )
    await session.close()


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    root = Path(sys.argv[1]).resolve()
    limits = load_config(Path("machinarch.toml")).resources
    with (
        tempfile.TemporaryDirectory() as temp,
        ThreadPoolExecutor(1) as pool,
        execution("cpu", 1),
        threadpool_limits(limits=1),
    ):
        work = Path(temp).resolve()
        ingest(work, limits)
        collector(work)
        asyncio.run(model(root, work, pool))
