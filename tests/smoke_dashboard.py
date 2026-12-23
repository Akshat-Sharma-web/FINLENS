"""FINLENS dashboard acceptance check.

Save as tests/smoke_dashboard.py. Run independently of pytest:
    python tests/smoke_dashboard.py

Uses the real exported CSVs and Streamlit AppTest. No database writes,
network requests, browser automation, or new dependencies are required.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path

import pandas as pd
from dotenv import dotenv_values
from streamlit.testing.v1 import AppTest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "dashboard" / "finlens_dashboard.py"
MODES = ("provisional", "strict")
PAGES = (
    "Financial metrics", "Vulnerability", "Peer comparison",
    "Stress testing", "Evidence & quality",
)
HEADINGS = {
    "Financial metrics": "Financial metrics",
    "Vulnerability": "Vulnerability screening",
    "Peer comparison": "Point-in-time peer comparison",
    "Stress testing": "Financial stress testing",
    "Evidence & quality": "Data quality and traceability",
}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def truth(value):
    return str(value).lower() in {"t", "true", "1"}


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_snapshot():
    config = dotenv_values(ROOT / ".env")
    directory = Path(config.get("EXPORT_DATA_DIR") or "data/exports")
    if not directory.is_absolute():
        directory = ROOT / directory
    directory = directory / "dashboard"
    pointer_path = directory / "latest.json"
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    sid = pointer["snapshot_id"]
    require(Path(sid).name == sid and sid not in {".", ".."}, "Invalid snapshot ID")
    folder = directory / sid
    manifest_path = folder / "manifest.json"
    require(digest(manifest_path) == pointer["manifest_sha256"], "Manifest checksum mismatch")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    require(manifest["snapshot_id"] == sid, "Snapshot ID mismatch")
    require(len(manifest["files"]) == 20, "Expected 20 export files")
    frames = {}
    for name, meta in manifest["files"].items():
        require(Path(name).name == name and name.endswith(".csv"), "Invalid export filename")
        path = folder / name
        require(digest(path) == meta["sha256"], f"Checksum failed: {name}")
        require(path.stat().st_size == meta["size_bytes"], f"Size mismatch: {name}")
        data = pd.read_csv(path, dtype=str, keep_default_na=False)
        require(len(data) == meta["rows"], f"Row count mismatch: {name}")
        require(list(data.columns) == meta["columns"], f"Column mismatch: {name}")
        frames[name.removesuffix(".csv")] = data
    print(f"PASS | verified {len(frames)} CSVs and {sum(len(f) for f in frames.values()):,} rows")
    return frames, pointer_path, digest(pointer_path)


def scope(frame, ticker, mode, year, quarter, target=False):
    ticker_field = "target_ticker" if target else "ticker"
    return frame[
        frame[ticker_field].eq(ticker)
        & frame["dataset_mode"].eq(mode)
        & frame["fiscal_year"].eq(str(year))
        & frame["fiscal_quarter"].eq(str(quarter))
    ]


def one(frame, name):
    require(len(frame) == 1, f"Expected one {name}, found {len(frame)}")
    return frame.iloc[0]


def check_availability(frame, pairs, description):
    cutoff = frame["evaluation_date"]
    require(cutoff.ne("").all(), f"{description}: empty cutoff")
    for start, end in pairs:
        require((frame[start].eq("") | frame[start].le(cutoff)).all(),
                f"{description}: future availability")
        require((frame[end].eq("") | frame[end].ge(cutoff)).all(),
                f"{description}: expired observation")


def pct(n, d):
    return (Decimal(int(n)) * 100 / Decimal(int(d))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def check_data(frames):
    ms = frames["metric_snapshot"]
    fs = frames["financial_snapshot"]
    idx = frames["vulnerability_index"]
    signals = frames["vulnerability_signals"]
    domains = frames["vulnerability_domains"]
    r = frames["reverse_stress"]
    f = frames["forward_stress"]
    ps = frames["peer_benchmark_summary"]
    po = frames["peer_benchmark_observations"]

    require(set(ms["dataset_mode"]) == set(MODES), "Metric mode mismatch")
    require(not ms.duplicated(["period_id", "dataset_mode", "metric_definition_id"]).any(),
            "Duplicate metric snapshot key")
    available = ms["snapshot_status"].eq("available")
    require(set(ms["snapshot_status"]) <= {"available","missing_at_cutoff"}, "Unknown metric state")
    require(available.eq(ms["metric_value"].ne("")).all(), "Missing value/status mismatch")
    require(available.eq(ms["metric_value_id"].ne("")).all(), "Missing version/status mismatch")
    for name, frame in (("metrics", ms), ("financials", fs), ("reverse stress", r), ("forward stress", f)):
        strict = frame[frame["dataset_mode"].eq("strict")]
        require(not strict["contains_provisional_inputs"].map(truth).any(), f"{name}: strict/provisional leakage")
    check_availability(ms, [("available_from", "available_until")], "metrics")
    check_availability(fs, [("available_from", "available_until")], "financials")
    check_availability(signals, [("current_available_from", "current_available_until"),
                                 ("prior_available_from", "prior_available_until")], "signals")
    check_availability(po, [("target_available_from", "target_available_until"),
                            ("peer_available_from", "peer_available_until")], "peers")
    check_availability(r, [("input_a_available_from", "input_a_available_until"),
                           ("input_b_available_from", "input_b_available_until")], "stress")
    print("PASS | missingness, point-in-time availability, and evidence-mode isolation")

    grouping = ["period_id", "dataset_mode"]
    sg = signals.groupby(grouping)
    dg = domains.groupby(grouping)
    for row in idx.itertuples(index=False):
        key = (row.period_id, row.dataset_mode)
        s = sg.get_group(key)
        d = dg.get_group(key)
        expected = len(s)
        assessed = int(s["assessed"].map(truth).sum())
        triggered = int(s["triggered"].map(truth).sum())
        assessed_domains = int((d["assessed_rules"].astype(int) > 0).sum())
        triggered_domains = int((d["triggered_rules"].astype(int) > 0).sum())
        require(expected == int(row.expected_rules), f"Rule count mismatch: {key}")
        require(assessed == int(row.assessed_rules), f"Assessed rules mismatch: {key}")
        require(triggered == int(row.triggered_rules), f"Triggered rules mismatch: {key}")
        require(Decimal(row.missingness_lower_bound) == pct(d["domain_lower_bound"].astype(int).sum(), len(d)),
                f"Index lower bound mismatch: {key}")
        require(Decimal(row.missingness_upper_bound) == pct(d["domain_upper_bound"].astype(int).sum(), len(d)),
                f"Index upper bound mismatch: {key}")
        enough = len(d) == 6 and expected == 13 and assessed_domains >= 4 and assessed >= 8
        require(truth(row.sufficient_coverage) == enough, f"Index coverage gate mismatch: {key}")
        if enough:
            require(Decimal(row.observed_domain_index) == pct(triggered_domains, assessed_domains),
                    f"Index formula mismatch: {key}")
        else:
            require(row.observed_domain_index == "", f"Index should be withheld: {key}")
    print(f"PASS | {len(idx):,} index assessments reconciled to rules and domains")

    pkey = ["target_period_id", "dataset_mode", "metric_definition_id"]
    actual = po.groupby(pkey).size().to_dict()
    for row in ps.itertuples(index=False):
        key = (row.target_period_id, row.dataset_mode, row.metric_definition_id)
        require(int(row.peer_count) == actual.get(key, 0), f"Peer count mismatch: {key}")
    require(po["target_company_id"].ne(po["peer_company_id"]).all(), "Self-benchmarking")
    require(po["reporting_date_gap_days"].astype(int).le(45).all(), "Peer date gap > 45 days")
    print(f"PASS | {len(ps):,} benchmark targets and {len(po):,} actual peer matches")

    with localcontext() as context:
        context.prec = 100
        for x in f.itertuples(index=False):
            shock = Decimal(x.shock_fraction)
            require(0 <= shock <= Decimal(x.max_shock_fraction), "Shock outside allowed range")
            if x.input_status != "valid":
                expected_buffer = None
            elif shock == 0:
                expected_buffer = Decimal(x.baseline_buffer_usd)
            elif Decimal(x.sensitivity_usd_per_unit_shock) > 0:
                expected_buffer = Decimal(x.baseline_buffer_usd) - Decimal(x.sensitivity_usd_per_unit_shock) * shock
            else:
                expected_buffer = None
            if expected_buffer is None:
                require(x.stressed_buffer_usd == "" and x.breached == "", "Missing stress data became a value")
            else:
                require(Decimal(x.stressed_buffer_usd) == expected_buffer, "Stress arithmetic mismatch")
                require(truth(x.breached) == (expected_buffer <= 0), "Breach flag mismatch")
    print(f"PASS | {len(f):,} forward stress calculations reconciled with exact Decimal arithmetic")

    fh = frames["financial_history"].set_index("financial_id")
    mh = frames["metric_history"].set_index("metric_value_id")
    links = frames["metric_lineage"]
    require(links["metric_value_id"].isin(mh.index).all(), "Orphan metric lineage")
    require(links["financial_id"].isin(fh.index).all(), "Orphan financial lineage")
    require(links["dataset_mode"].eq(links["metric_value_id"].map(mh["dataset_mode"])).all(),
            "Metric lineage mode mismatch")
    require(links["dataset_mode"].eq(links["financial_id"].map(fh["dataset_mode"])).all(),
            "Financial lineage mode mismatch")
    require(ms.loc[available, "metric_value_id"].isin(mh.index).all(), "Missing metric history ID")
    print(f"PASS | {len(links):,} metric source links resolve within their own dataset mode")


def rendered_metric(at, title):
    matches = [m.value for m in at.metric if m.label == title]
    require(len(matches) == 1, f"Missing/duplicate dashboard metric: {title}")
    return str(matches[0])


def check_run(at, context):
    at.run(timeout=120)
    if len(at.exception):
        raise AssertionError(f"{context}: app exception(s): " + "; ".join(str(e.message) for e in at.exception))
    if len(at.error):
        raise AssertionError(f"{context}: app error(s): " + "; ".join(str(e.value) for e in at.error))
    return at


def select_scope(at, ticker, mode, year, quarter):
    at.radio(key="page").set_value("Overview")
    at.radio(key="dataset_mode").set_value(mode)
    at.selectbox(key="company").set_value(ticker)
    check_run(at, f"Select {ticker} {mode}")
    if str(at.selectbox(key="fiscal_year").value) != str(year):
        at.selectbox(key="fiscal_year").set_value(str(year))
        check_run(at, f"Select {ticker} FY{year}")
    if str(at.selectbox(key="fiscal_quarter").value) != str(quarter):
        at.selectbox(key="fiscal_quarter").set_value(str(quarter))
        check_run(at, f"Select {ticker} FY{year} Q{quarter}")
    require(at.radio(key="dataset_mode").value == mode, "Mode control did not update")
    require(at.selectbox(key="company").value == ticker, "Company control did not update")


def check_overview(at, frames, ticker, mode, year, quarter):
    select_scope(at, ticker, mode, year, quarter)
    idx = one(scope(frames["vulnerability_index"], ticker, mode, year, quarter), "index row")
    ms = scope(frames["metric_snapshot"], ticker, mode, year, quarter)
    score = idx["observed_domain_index"]
    expected_index = "—" if not score else f"{float(score):.2f}/100"
    require(rendered_metric(at, "Observed domain index") == expected_index, "Displayed index mismatch")
    require(rendered_metric(at, "Screening rules assessed") == f"{idx['assessed_rules']}/{idx['expected_rules']}",
            "Displayed rule coverage mismatch")
    require(rendered_metric(at, "Triggered rules") == idx["triggered_rules"], "Displayed trigger count mismatch")
    expected_metrics = f"{int(ms['snapshot_status'].eq('available').sum())}/{len(ms)}"
    require(rendered_metric(at, "Metrics available") == expected_metrics, "Displayed metric coverage mismatch")
    print(f"PASS | overview {ticker} {mode} FY{year} Q{quarter} | {expected_index} | {expected_metrics}")


def check_page(at, frames, ticker, mode, year, quarter, name):
    at.radio(key="page").set_value(name)
    check_run(at, f"{ticker}/{mode}/{name}")
    require(any(h.value == HEADINGS[name] for h in at.subheader), f"Workspace heading missing: {name}")
    if name == "Financial metrics":
        metric = at.selectbox(key="trend_metric").value
        row = one(scope(frames["metric_snapshot"], ticker, mode, year, quarter)
                  .query("metric_code == @metric"), "metric row")
        value = rendered_metric(at, metric.replace("_", " ").replace("-", " ").capitalize())
        if row["snapshot_status"] != "available":
            require(value == "Unavailable", "Missing metric rendered as a number")
    elif name == "Vulnerability":
        expected = scope(frames["vulnerability_signals"], ticker, mode, year, quarter)
        require(rendered_metric(at, "Unassessed") == str(int((~expected["assessed"].map(truth)).sum())),
                "Unassessed rules mismatch")
        at.radio(key="screen_status").set_value("Unassessed")
        check_run(at, "Unassessed rule filter")
    elif name == "Peer comparison":
        metric = at.selectbox(key="peer_metric").value
        row = one(scope(frames["peer_benchmark_summary"], ticker, mode, year, quarter, target=True)
                  .query("metric_code == @metric"), "peer target")
        require(rendered_metric(at, "Comparable peers") == row["peer_count"], "UI peer count mismatch")
    elif name == "Stress testing":
        scenario = at.selectbox(key="stress_scenario").value
        row = one(scope(frames["reverse_stress"], ticker, mode, year, quarter)
                  .query("scenario_code == @scenario"), "stress scenario")
        shock = row["reverse_shock_fraction"]
        expected = "Unavailable" if not shock else f"{float(shock)*100:.2f}%"
        require(rendered_metric(at, "Required shock to exhaust the buffer") == expected, "UI stress threshold mismatch")
        at.select_slider(key=f"shock_{scenario}").set_value(0.0)
        check_run(at, "Zero-shock stress simulation")
        require(at.select_slider(key=f"shock_{scenario}").value == 0.0, "Shock slider failed to update")
        base = one(scope(frames["forward_stress"], ticker, mode, year, quarter)
                   .query("scenario_code == @scenario")
                   .loc[lambda x: x["shock_fraction"].map(Decimal).eq(Decimal(0))], "zero shock")
        require(rendered_metric(at, "Simulation status") == base["simulation_status"].replace("_", " ").capitalize(),
                "UI stress simulation status mismatch")
    elif name == "Evidence & quality":
        ms = scope(frames["metric_snapshot"], ticker, mode, year, quarter)
        require(rendered_metric(at, "Available") == str(int(ms["snapshot_status"].eq("available").sum())),
                "UI evidence coverage mismatch")
        require(any("manifest checksums" in s.value for s in at.success), "Integrity confirmation missing")
    print(f"PASS | workspace {name} | {ticker} {mode}")


def main():
    require(APP.is_file(), f"Dashboard missing: {APP}")
    print("=" * 70)
    print("FINLENS DASHBOARD ACCEPTANCE TEST")
    print("=" * 70)
    frames, pointer, pointer_digest = read_snapshot()
    check_data(frames)
    at = AppTest.from_file(str(APP), default_timeout=120)
    check_run(at, "Initial launch")
    # The final fiscal quarter is intentionally fixed for the current pilot.
    # Exercise every company in both evidence modes.
    for ticker in sorted(frames["companies"]["ticker"].unique()):
        for mode in MODES:
            check_overview(at, frames, ticker, mode, "2025", "4")

    # Both evidence modes across every analytical workspace, including
    # a company with known missing provisional metrics.
    for ticker, mode in (("AAPL", "provisional"), ("AAPL", "strict"), ("DE", "provisional")):
        select_scope(at, ticker, mode, "2025", "4")
        for page in PAGES:
            check_page(at, frames, ticker, mode, "2025", "4", page)
    # Verify older quarters can be selected and do not use latest values.
    check_overview(at, frames, "AAPL", "provisional", "2015", "1")
    require(digest(pointer) == pointer_digest, "Snapshot pointer changed during tests")
    print("\nVALIDATION SUMMARY")
    print("Export and analytical reconciliation: PASSED")
    print("All companies and both evidence modes: PASSED")
    print("Six workspaces and selected controls: PASSED")
    print("Historical period selection: PASSED")
    print("Snapshot pointer unchanged: PASSED")
    print("Browser visual rendering: NOT TESTED (AppTest is server-side)")
    print("\nDashboard acceptance test: COMPLETED")


if __name__ == "__main__":
    main()
