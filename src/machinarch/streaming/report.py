"""Offline printable projection of verified incident evidence."""

from html import escape

from machinarch.streaming.contract import TelemetryFrame
from machinarch.streaming.evidence import Metadata
from machinarch.telemetry.metropt import CHANNELS, Quality

CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"


def score_plot(rows: list[TelemetryFrame], confirmation: int) -> str:
    values = [value for row in rows for value in (row.score, row.threshold) if value is not None]
    if not any(row.score is not None for row in rows):
        return "<p>No scored observations in the recorded interval.</p>"
    lo, hi = min(values), max(values)
    duration = max(row.clock_s for row in rows) - confirmation
    path = []
    connected = False
    for row in rows:
        if row.score is None:
            connected = False
            continue
        x = 70 + 610 * (row.clock_s - confirmation) / max(1, duration)
        y = 110 - 90 * (row.score - lo) / (hi - lo or 1)
        command = "L" if connected and not row.gap and not row.acquisition_clock_regression else "M"
        path.append(f"{command}{x:.2f} {y:.2f}" + ("h0.5" if command == "M" else ""))
        connected = True
    threshold = rows[0].threshold
    rule = ""
    if threshold is not None:
        y = 110 - 90 * (threshold - lo) / (hi - lo or 1)
        rule = f'<path d="M70 {y:.2f}H680" stroke="#945206" stroke-dasharray="5 4"/>'
    return (
        '<svg viewBox="0 0 700 145" role="img" aria-label="Score over elapsed source seconds">'
        '<path d="M70 20V110H680" stroke="#788591" fill="none"/>'
        f'{rule}<path d="{" ".join(path)}" stroke="#275980" fill="none" stroke-width="2"/>'
        f'<text x="4" y="24">{hi:.5g}</text><text x="4" y="110">{lo:.5g}</text>'
        '<text x="70" y="133">0 s</text>'
        f'<text x="680" y="133" text-anchor="end">{duration} s</text>'
        "</svg><p>Dashed line: frozen threshold. Breaks denote unavailable scores or acquisition "
        "discontinuities. Zero is incident confirmation.</p>"
    )


def render_report(
    meta: Metadata, digest: str, rows: list[TelemetryFrame], review: dict[str, object]
) -> str:
    def text(value: object) -> str:
        return escape("Unavailable" if value is None else str(value))

    first = rows[0]
    confirmation = next(
        (
            row
            for row in rows
            if (row.clock_s, row.source_row) == (meta.incident.start, meta.incident.first_row)
        ),
        None,
    )
    details = {
        "Bundle": meta.id,
        "Manifest SHA-256": digest,
        "Evidence version": meta.version,
        "Session / generation": f"{meta.session} / {meta.generation}",
        "Clock basis": "Synthetic UTC" if meta.source_clock == "synthetic_utc" else "Unzoned civil",
        "Detector confirmation": confirmation.source_timestamp if confirmation else None,
        "Annotated fault onset": "Not established by this bundle",
        "Last recorded timestamp": rows[-1].source_timestamp,
        "Detector / run": f"{first.detector} / {first.model_run}",
        "Frozen threshold": first.threshold,
        "Source rows / scored": f"{len(rows)} / {sum(row.score is not None for row in rows)}",
        "Protocol SHA-256": meta.protocol_sha256,
        "Configuration SHA-256": meta.configuration_sha256,
        "Recorded annotation assumption": meta.annotation_assumption,
    }
    summary = "".join(
        f"<dt>{text(key)}</dt><dd>{text(value)}</dd>" for key, value in details.items()
    )
    triage = "".join(f"<dt>{text(key)}</dt><dd>{text(value)}</dd>" for key, value in review.items())
    signals = []
    for channel in CHANNELS:
        if confirmation is None or channel.name not in confirmation.measurements:
            continue
        code = confirmation.quality_codes.get(channel.name)
        reading = confirmation.measurements[channel.name]
        validity = next(
            (flag.name.lower().replace("_", " ") for flag in Quality if flag.value == code), None
        )
        signals.append(
            f"<tr><th scope='row'>{text(channel.name)}</th><td>{text(channel.unit)}</td>"
            f"<td>{text(f'{reading:.6g}' if reading is not None and code == 0 else None)}</td>"
            f"<td>{text(validity)}</td></tr>"
        )
    table = (
        "<table><thead><tr><th>Channel</th><th>Unit</th><th>Value</th><th>Validity</th></tr></thead>"
        f"<tbody>{''.join(signals)}</tbody></table>"
        if signals
        else "<p>Confirmation row unavailable.</p>"
    )
    disposition = text(meta.incident.state)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Machinarch engineering report · Incident {meta.incident.id}</title>
<style>
body {{max-width: 48rem; margin: 2rem auto; padding: 0 1rem; color: #182431;
font: 15px/1.45 system-ui, sans-serif;}}
h1,h2 {{line-height: 1.2;}} dl {{display: grid; grid-template-columns: 13rem 1fr; gap: .3rem;}}
dd {{margin:0; overflow-wrap:anywhere; white-space:pre-wrap;}}
table {{border-collapse:collapse; width:100%;}} td,th {{text-align:left;
border-bottom:1px solid #aab4be; padding:.25rem;}} svg {{display:block; width:100%;}}
@media (max-width: 520px) {{dl {{display:block;}} dd {{margin-bottom:.5rem;}}}}
@media print {{body {{margin:0; padding:0; font-size:10pt;}} tr,figure {{break-inside:avoid;}}}}
</style></head><body><main>
<h1>Machinarch engineering report</h1><p>Incident {meta.incident.id} · {disposition}</p>
<h2>Recorded evidence</h2><dl>{summary}</dl>
<h2>Anomaly score</h2><figure>{score_plot(rows, meta.incident.start)}</figure>
<h2>Signals at confirmation</h2>{table}
<h2>Local engineering review</h2><dl>{triage}</dl>
<h2>Verification</h2><p>Run <code>machinarch incident verify BUNDLE_DIRECTORY</code> on the
original bundle. This printable report is a derived view; operator assessments and detector
scores do not establish physical onset, causality, or equipment safety.</p>
</main></body></html>
"""
