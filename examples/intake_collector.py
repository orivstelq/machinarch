"""Send a deterministic synthetic collector trace to the authenticated local API."""

import argparse
import ipaddress
import json
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

_START = 1_700_000_000_000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def synthetic_trace() -> list[dict[str, Any]]:
    samples = []
    for step in [*range(18), *range(23, 40)]:
        readings: dict[str, float | None] = {
            "tp3": 7.25 + (step % 7) / 12,
            "motor_current": 8.4 + (step % 5) / 10,
            "comp": float(step > 28),
        }
        if step in {5, 6}:
            readings["motor_current"] = None
        if step == 10:
            readings["tp3"] = 140.0
        if 26 <= step <= 32:
            readings["tp3"] = 7.9
        samples.append(
            {"event_id": f"e{step:02}", "event_ms": _START + step * 1000, "values": readings}
        )
    return samples


def scored_trace() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from itertools import islice

    from machinarch.learning.protocol import frozen_protocol
    from machinarch.learning.synthetic import CADENCE, observations
    from machinarch.telemetry.metropt import CHANNELS

    protocol = frozen_protocol()
    first, last = protocol.synthetic_events[0]
    channels = CHANNELS[:9]
    samples = []
    rows = islice(observations(protocol, "test"), first - 64, last + 12)
    for index, row in enumerate(rows, first - 64):
        values = dict(
            zip(
                (channel.name for channel in channels),
                (*row.analog, row.comp, row.outlet),
                strict=True,
            )
        )
        if first <= index < last:
            # Deliberate pressure inconsistency for the live alarm demonstration.
            assert values["tp3"] is not None
            values["tp3"] += 20.0
        if index == last + 11:
            # An explicit missing measurement ends any remaining provisional alarm.
            values["tp3"] = None
        samples.append(
            {
                "event_id": f"process-{row.source_row}",
                "event_ms": row.clock * 1000,
                "values": values,
            }
        )
    return (
        {"cadence_ms": CADENCE * 1000, "signals": {c.name: {"unit": c.unit} for c in channels}},
        samples,
    )


def run(base: str, credential: Path, device: str, *, scored: bool = False) -> dict[str, Any]:
    url = urlsplit(base)
    if (
        url.scheme != "http"
        or not url.hostname
        or not ipaddress.ip_address(url.hostname).is_loopback
        or url.username is not None
        or url.password is not None
        or url.path not in {"", "/"}
        or url.query
        or url.fragment
        or not url.port
    ):
        raise ValueError("use an exact literal HTTP loopback address and port")
    with credential.open("r", encoding="ascii") as file:
        key = file.read(129).strip()
    if not 20 <= len(key) <= 128 or not all(c.isalnum() or c in "-_" for c in key):
        raise ValueError("the credential file does not contain a session token")
    client = build_opener(ProxyHandler({}), NoRedirect())

    def send(relative: str, payload: object | None = None) -> Any:
        body = json.dumps(payload, allow_nan=False).encode("utf-8") if payload is not None else None
        request = Request(
            base.rstrip("/") + "/api/v1/intake" + relative,
            data=body,
            headers={
                "Authorization": f"Bearer {key}",
                "X-Machinarch-Intent": "control",
                "Content-Type": "application/json",
            },
        )
        try:
            with client.open(request, timeout=10) as response:
                value: Any = json.loads(response.read(128 * 1024))
                return value
        except HTTPError as error:
            raise RuntimeError(f"local intake rejected the request (HTTP {error.code})") from None

    profile = {
        "id": device,
        "source": "synthetic",
        "cadence_ms": 1000,
        "lateness_ms": 2500,
        "flatline_after": 4,
        "signals": {
            "tp3": {"unit": "bar", "minimum": 0, "maximum": 20},
            "motor_current": {"unit": "A"},
            "comp": {"unit": "1"},
        },
    }
    samples = synthetic_trace()
    if scored:
        settings, samples = scored_trace()
        profile.update(settings)
    state = send("/devices", profile)
    endpoint = f"/devices/{state['profile']['id']}"
    if scored:
        send("/monitor", {"device": device, "dataset": "synthetic", "detector": "pca"})
    for index in range(0, len(samples), 8):
        # Reverse each group to exercise ordering without changing event time.
        state = send(endpoint + "/samples", {"items": samples[index : index + 8][::-1]})
    send(endpoint + "/flush", {"expected_revision": state["revision"]})
    history: dict[str, Any] = send(endpoint + "/samples?limit=48")
    return history


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8765")
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--device")
    parser.add_argument("--scored", action="store_true", help="Attach saved Synthetic PCA")
    args = parser.parse_args()
    try:
        device = args.device or ("scored-compressor" if args.scored else "synthetic-intake")
        result = run(args.api, args.credential_file, device, scored=args.scored)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"intake example failed: {error}\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
