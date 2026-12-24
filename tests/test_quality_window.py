from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import cast

from machinarch.learning.features import Feature, Observation
from machinarch.streaming.contract import QualityWindowReport
from machinarch.streaming.drift import MINIMUM, WINDOW, Drift, QualityWindow, Reference, _bins
from machinarch.streaming.engine import Frame, Scored
from machinarch.telemetry.metropt import CHANNEL_NAMES, Quality, Regime


def frame(i: int, *, bad: bool = False, gap: bool = False) -> Frame:
    codes = (int(Quality.VALID),) * len(CHANNEL_NAMES)
    analog: tuple[float | None, ...] = (0.0,) * 7
    if bad:
        codes = (int(Quality.MISSING), int(Quality.NON_FINITE), *codes[2:])
        analog = (None, None, *analog[2:])
    source = Observation(i, 3 * i, analog, 0.0, 1.0, quality_codes=codes)
    regime = Regime.UNKNOWN if bad else Regime.LOADED
    feature = Feature(i, source.clock, regime, 0, None, None, None)
    row = Scored(
        source, feature, None if bad else 0.0, "invalid_measurement" if bad else None, None
    )
    return Frame(i, row, 3, gap, "unscorable" if bad else "normal", ())


def report(window: QualityWindow) -> QualityWindowReport:
    return QualityWindowReport.model_validate(window.summary())


def test_exact_row_and_channel_denominators() -> None:
    window = QualityWindow()
    empty = report(window)
    assert (
        empty.first_position is None and empty.last_source_row is None and empty.observed_rows == 0
    )
    window.update(frame(1))
    window.update(frame(2, bad=True, gap=True))
    # Missing auxiliary channels in the compact synthetic path were never observed.
    third = frame(3)
    third = replace(
        third,
        scored=replace(
            third.scored,
            observation=replace(
                third.scored.observation,
                quality_codes=None,
                clock=6,
            ),
            score=None,
            reason="warmup",
        ),
    )
    window.update(third)
    sample = report(window)
    assert (
        sample.first_position,
        sample.last_position,
        sample.first_clock_s,
        sample.last_clock_s,
    ) == (1, 3, 3, 6)
    assert (sample.observed_rows, sample.scored_rows, sample.unscored_rows) == (3, 1, 2)
    assert sample.score_unavailable_reasons == {"invalid_measurement": 1, "warmup": 1}
    assert sample.regime_rows["loaded"] == 2 and sample.regime_rows["unknown"] == 1
    assert sample.gap_boundaries == 1
    assert sample.channels["tp2"].missing_rows == 1
    assert sample.channels["tp3"].invalid_by_reason["non_finite"] == 1
    assert sample.channels["tp3"].valid_rows == 2
    assert sample.channels["towers"].unreported_rows == 1
    for channel in sample.channels.values():
        assert channel.reported_rows + channel.unreported_rows == 3
        assert (
            channel.valid_rows + channel.missing_rows + channel.invalid_rows
            == channel.reported_rows
        )


def test_window_expiry_is_by_attempted_rows_without_a_profile() -> None:
    window = QualityWindow()
    drift = Drift(None)
    for i in range(1, WINDOW + 3):
        f = frame(i, bad=i >= 3)
        drift.update(f.scored)
        window.update(f)
    result = report(window)
    assert drift.summary()["available"] is False
    assert result.first_position == 3
    assert result.last_source_row == WINDOW + 2
    assert result.channels["tp2"].missing_rows == result.observed_rows == WINDOW
    assert result.scored_rows == 0
    assert len(window._rows) == WINDOW


def score_metrics(drift: Drift) -> dict[str, object]:
    groups = cast(dict[str, dict[str, dict[str, object]]], drift.summary()["by_regime"])
    return groups["loaded"]["score"]


def test_drift_retains_psi_and_reports_age_of_the_exact_population() -> None:
    bins = _bins([0.0] * MINIMUM)
    drift = Drift(
        Reference(
            binding="0" * 64,
            reference_input_sha256="1" * 64,
            regimes={
                Regime.LOADED: {
                    name: bins for name in ("tp3", "motor_current", "oil_temperature", "score")
                }
            },
        )
    )
    assert score_metrics(drift)["freshness"] == "never_observed"
    for i in range(1, MINIMUM + 1):
        drift.update(frame(i).scored)
    valid = score_metrics(drift)
    assert valid["psi"] == 0.0 and valid["freshness"] == "current"
    assert valid["contributing_rows_in_window"] == valid["observed_rows_in_window"] == MINIMUM
    for i in range(MINIMUM + 1, MINIMUM + WINDOW + 1):
        drift.update(frame(i, bad=True).scored)
        if i == MINIMUM + 1:
            assert score_metrics(drift)["freshness"] == "recent"
    stale = score_metrics(drift)
    assert stale["psi"] == valid["psi"]
    assert stale["freshness"] == "outside_window"
    assert stale["rows_since_contribution"] == stale["observed_rows_in_window"] == WINDOW
    assert stale["contributing_rows_in_window"] == 0
    assert stale["observations"] == MINIMUM
    assert (stale["last_source_row"], stale["last_clock_s"]) == (MINIMUM, MINIMUM * 3)
    drift.update(frame(MINIMUM + WINDOW + 1).scored)
    recovered = score_metrics(drift)
    assert recovered["contributing_rows_in_window"] == 1 and recovered["freshness"] == "current"


def test_live_window_accounting_stays_consistent_under_reads() -> None:
    window = QualityWindow()

    def produce() -> None:
        for i in range(1, WINDOW * 10):
            window.update(frame(i, bad=i % 4 == 0))

    def reads() -> Iterator[QualityWindowReport]:
        for _ in range(25):
            yield report(window)

    with ThreadPoolExecutor(max_workers=1) as pool:
        producer = pool.submit(produce)
        for snapshot in reads():
            assert snapshot.observed_rows == snapshot.scored_rows + snapshot.unscored_rows
            assert sum(snapshot.regime_rows.values()) == snapshot.observed_rows
            if snapshot.first_position is not None and snapshot.last_position is not None:
                assert (
                    snapshot.last_position - snapshot.first_position + 1 == snapshot.observed_rows
                )
        producer.result()
