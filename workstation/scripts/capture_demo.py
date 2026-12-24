"""Project a bounded public fixture from the accepted Synthetic PCA test replay."""

import json
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import cast

from threadpoolctl import threadpool_limits

from machinarch.learning.detectors import DetectorId
from machinarch.streaming.alarms import Alarm
from machinarch.streaming.engine import Cursor, telemetry_snapshot
from machinarch.streaming.registry import Registry

RUN = "471e52d9fcb44435a00a6982e70d69c6"
SIGNALS = ("tp3", "oil_temperature", "motor_current")
ROOT = Path(__file__).resolve().parents[2]


def capture() -> dict[str, object]:
    registry = Registry(ROOT / "data", ROOT / "runs", ROOT / "artifacts" / "streaming")
    with threadpool_limits(limits=1):
        loaded = registry.load("synthetic", RUN, DetectorId.PCA, "cpu")
        with closing(Cursor(loaded, "test")) as cursor:
            rows: list[dict[str, object]] = []
            alarm: Alarm | None = None
            while (frame := cursor.advance()) is not None:
                snapshot = telemetry_snapshot(frame.scored, False)
                values = cast(dict[str, object], snapshot["measurements"])
                codes = cast(dict[str, object], snapshot["quality_codes"])
                rows.append(
                    {
                        "clock": snapshot["clock_s"],
                        "stamp": snapshot["source_timestamp"],
                        "ordinal": snapshot["source_row"],
                        "values": [values[key] for key in SIGNALS],
                        "quality": [codes[key] for key in SIGNALS],
                        "score": frame.scored.score,
                        "reason": frame.scored.reason,
                        "regime": snapshot["regime"],
                        "flatline_mask": snapshot["flatline_mask"],
                        "gap": frame.gap,
                        "state": cursor.alarm.state,
                    }
                )
                for update in frame.incidents:
                    if update.state == "finalized" and alarm is None:
                        alarm = update
                if alarm and frame.scored.observation.clock >= alarm.end + 220:
                    break
    assert alarm is not None and loaded.threshold is not None
    excerpt = [
        row for row in rows if alarm.start - 250 <= cast(int, row["clock"]) <= alarm.end + 220
    ]
    assert len(excerpt) <= 128 and excerpt[0]["state"] == "normal"
    assert sum(row["clock"] == alarm.start for row in excerpt) == 1
    return {
        "dataset": "Synthetic compressor",
        "partition": "test",
        "device": "cpu",
        "run": RUN,
        "detector": "PCA",
        "threshold": loaded.threshold,
        "protocol": loaded.protocol_hash,
        "run_manifest": loaded.run_digest.sha256,
        "channels": [
            {"name": "TP3 pressure", "unit": "bar"},
            {"name": "Oil temperature", "unit": "°C"},
            {"name": "Motor current", "unit": "A"},
        ],
        "incident": asdict(alarm),
        "rows": excerpt,
    }


if __name__ == "__main__":
    fixture = json.dumps(capture(), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    print("export default " + fixture + ";")
