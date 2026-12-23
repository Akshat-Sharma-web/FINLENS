"""FINLENS | Local, read-only financial vulnerability research dashboard.

Save as dashboard/finlens_dashboard.py in the FINLENS repository.
Run: python -m streamlit run dashboard/finlens_dashboard.py
Requires: streamlit, plotly, pandas, python-dotenv
Reads the verified CSV export, not database credentials or live market data.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parents[1]
PALETTE = {
    "navy": "#243B56", "blue": "#356DA4", "teal": "#16827D",
    "red": "#B74848", "muted": "#758398", "amber": "#B78129",
    "light": "#E8EFF5", "grid": "#E3E9EF",
}

PERCENT_METRICS = {
    "gross_margin", "operating_margin", "net_profit_margin",
    "operating_cash_flow_margin", "free_cash_flow_margin",
    "equity_ratio", "liabilities_to_assets", "earnings_cash_divergence",
    "accrual_ratio", "debt_to_assets",
}

REQUIRED = {
    "companies.csv", "fiscal_periods.csv", "metric_definitions.csv",
    "financial_concepts.csv", "metric_snapshot.csv", "financial_snapshot.csv",
    "vulnerability_rules.csv", "vulnerability_signals.csv",
    "vulnerability_domains.csv", "vulnerability_index.csv",
    "peer_benchmark_summary.csv", "peer_benchmark_observations.csv",
    "stress_scenarios.csv", "reverse_stress.csv", "forward_stress.csv",
    "financial_history.csv", "metric_history.csv", "metric_lineage.csv",
    "financial_lineage.csv", "latest_metric_coverage.csv",
}
SCENARIO_LABELS = {
    "revenue_decline_fixed_cost": "Revenue decline · fixed costs",
    "revenue_decline_offset_50": "Revenue decline · 50% cost offset",
    "revenue_decline_offset_75": "Revenue decline · 75% cost offset",
    "cost_of_revenue_increase": "Cost of revenue increase",
    "operating_cash_flow_decline": "Operating cash flow decline",
    "current_asset_haircut": "Current asset haircut",
    "total_asset_haircut": "Total asset haircut",
    "interest_expense_increase": "Interest expense increase",
}


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_export_root():
    # Only this non-secret .env setting is used; the dashboard never connects to SQL.
    config = dotenv_values(ROOT / ".env")
    path = Path(config.get("EXPORT_DATA_DIR") or "data/exports")
    return (path if path.is_absolute() else ROOT / path) / "dashboard"


def read_pointer(root):
    pointer = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    snapshot_id = pointer["snapshot_id"]
    digest = pointer["manifest_sha256"]
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z_[0-9a-f]{12}", snapshot_id):
        raise ValueError("Invalid snapshot identifier.")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid manifest checksum.")
    return snapshot_id, digest


@st.cache_data(show_spinner=False)
def load_bundle(root_str, snapshot_id, manifest_digest):
    folder = Path(root_str) / snapshot_id
    manifest_path = folder / "manifest.json"
    if sha256_file(manifest_path) != manifest_digest:
        raise ValueError("Manifest checksum mismatch.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["snapshot_id"] != snapshot_id:
        raise ValueError("Snapshot identity mismatch.")
    if manifest["evaluation_cutoff"] != "period_end_plus_90_calendar_days":
        raise ValueError("Unexpected evaluation cutoff convention.")
    if set(manifest["files"]) != REQUIRED:
        raise ValueError("Dashboard bundle does not contain exactly the expected files.")

    frames = {}
    for name, meta in manifest["files"].items():
        path = folder / name
        if path.stat().st_size != meta["size_bytes"] or sha256_file(path) != meta["sha256"]:
            raise ValueError(f"Integrity check failed: {name}")
        # Keep original decimal strings, hashes, dates, CIKs and missing fields.
        frame = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")
        if len(frame) != meta["rows"] or list(frame.columns) != meta["columns"]:
            raise ValueError(f"Schema/row count mismatch: {name}")
        frames[name.removesuffix(".csv")] = frame
    return manifest, frames


def num(value):
    """Display-oriented float conversion only. Source strings remain exact."""
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (ValueError, TypeError, OverflowError):
        return None


def numeric(series):
    return pd.to_numeric(series, errors="coerce").replace([float("inf"), -float("inf")], float("nan"))


def truth(value):
    return str(value).lower() in {"true", "t", "1"}


def label(value):
    return str(value).replace("_", " ").replace("-", " ").capitalize()


def period_label(year, quarter):
    return f"FY{year} Q{quarter}"


def scoped(frame, mode, ticker=None, year=None, quarter=None, target=False):
    """Scope every analytical view by one mode and optional target quarter."""
    out = frame[frame["dataset_mode"].eq(mode)]
    ticker_col = "target_ticker" if target else "ticker"
    if ticker is not None:
        out = out[out[ticker_col].eq(ticker)]
    if year is not None:
        out = out[out["fiscal_year"].eq(str(year))]
    if quarter is not None:
        out = out[out["fiscal_quarter"].eq(str(quarter))]
    return out.copy()


def unique_row(frame, description):
    if len(frame) != 1:
        raise ValueError(f"Expected exactly one {description}; found {len(frame)}.")
    return frame.iloc[0]


def display_value(value, code="", unit=""):
    x = num(value)
    if x is None:
        return "Unavailable"
    if code in PERCENT_METRICS:
        return f"{x * 100:,.2f}%"
    if unit.upper() == "USD":
        sign = "-" if x < 0 else ""
        magnitude = abs(x)
        if magnitude >= 1e9:
            return f"{sign}${magnitude / 1e9:,.2f}B"
        if magnitude >= 1e6:
            return f"{sign}${magnitude / 1e6:,.2f}M"
        return f"{sign}${magnitude:,.2f}"
    if unit.lower() in {"ratio", "multiple", "times", "x"}:
        return f"{x:,.2f}×"
    if unit.lower() in {"day", "days"}:
        return f"{x:,.2f} d"
    return f"{x:,.4g}"


def plot_values(series, code, unit):
    x = numeric(series)
    if code in PERCENT_METRICS:
        return x * 100, "%"
    if unit.upper() == "USD":
        return x / 1e9, "USD billions"
    return x, unit or "Reported metric units"


def fig_layout(fig, y_title="", height=330, x_title=""):
    fig.update_layout(
        template="plotly_white", height=height,
        margin=dict(l=12, r=18, t=15, b=12),
        font=dict(family="Arial, sans-serif", color=PALETTE["navy"], size=12),
        paper_bgcolor="white", plot_bgcolor="white",
        legend=dict(orientation="h", y=1.08, x=0),
        yaxis_title=y_title, xaxis_title=x_title,
        hovermode="closest",
    )
    fig.update_yaxes(gridcolor=PALETTE["grid"], zerolinecolor="#BAC7D4")
    fig.update_xaxes(gridcolor=PALETTE["grid"])
    return fig


def chart(fig):
    st.plotly_chart(fig, width="stretch", config={"displaylogo": False})


def table(frame, columns=None, height=None):
    if frame.empty:
        st.info("No records for this selection.")
        return
    cols = columns if columns is not None else list(frame.columns)
    shown = frame.loc[:, cols].copy()
    shown.columns = [label(c) for c in shown.columns]
    kwargs = {"width": "stretch", "hide_index": True}
    if height:
        kwargs["height"] = height
    st.dataframe(shown, **kwargs)


def subset_download(frame, filename):
    st.download_button("Export selected records", frame.to_csv(index=False).encode("utf-8"),
                       file_name=filename, mime="text/csv", key=filename)


def evidence_caption(row, flag_field="contains_provisional_inputs", quality_field="quality_status"):
    quality = row.get(quality_field, "")
    provenance = ("Representative-sample provisional inputs"
                  if truth(row.get(flag_field, "")) else "No provisional input flag")
    return f"{provenance} · {label(quality) if quality else 'Quality unavailable'}"


def financial_trace(frames, financial_ids, mode):
    ids = {str(x) for x in financial_ids if x}
    if not ids:
        st.info("No source financial versions were available for this selection.")
        return
    selected = frames["financial_history"]
    selected = selected[selected["financial_id"].isin(ids) & selected["dataset_mode"].eq(mode)]
    if set(selected["financial_id"]) != ids:
        st.error("Selected financial lineage does not reconcile to the current mode.")
        return
    st.markdown("**Standardized financial inputs**")
    table(selected, ["financial_id", "concept_code", "fiscal_year", "fiscal_quarter",
                     "standardized_value", "unit", "available_from", "available_until",
                     "calculation_method", "quality_status", "mapping_status", "evidence_level"])
    lineage = frames["financial_lineage"]
    lineage = lineage[lineage["financial_id"].isin(ids) & lineage["dataset_mode"].eq(mode)]
    st.markdown("**Underlying SEC filing observations**")
    st.caption("Exact reported values, signs, filing dates and source hashes are preserved.")
    table(lineage, ["financial_id", "fact_id", "accession_number", "filing_date",
                    "taxonomy", "xbrl_tag", "reported_value", "unit",
                    "raw_period_start", "raw_period_end", "contribution_multiplier",
                    "source_record_hash", "source_file_hash"], height=310)
    if not lineage.empty:
        subset_download(lineage, "finlens_selected_financial_lineage.csv")


def metric_detail(frames, snapshot_row, mode):
    if not snapshot_row["metric_value_id"]:
        st.info("This metric was not available at the evaluation cutoff. No value is imputed.")
        return
    mid = snapshot_row["metric_value_id"]
    st.caption(f"Version {snapshot_row['version_number']} · available from "
               f"{snapshot_row['available_from']} · {evidence_caption(snapshot_row)}")
    st.write(snapshot_row["methodology_note"])
    links = frames["metric_lineage"]
    links = links[links["metric_value_id"].eq(mid) & links["dataset_mode"].eq(mode)]
    if links.empty:
        st.error("No metric lineage links found.")
        return
    table(links, ["metric_value_id", "input_name", "financial_id"])
    financial_trace(frames, links["financial_id"], mode)


def overview(frames, mode, ticker, year, quarter, period):
    idx = unique_row(scoped(frames["vulnerability_index"], mode, ticker, year, quarter),
                     "vulnerability index row")
    metrics = scoped(frames["metric_snapshot"], mode, ticker, year, quarter)
    count = int(metrics["snapshot_status"].eq("available").sum())
    score = num(idx["observed_domain_index"])
    low = num(idx["missingness_lower_bound"])
    high = num(idx["missingness_upper_bound"])

    st.subheader("Financial vulnerability")
    cols = st.columns(4)
    cols[0].metric("Observed domain index", "—" if score is None else f"{score:.2f}/100")
    cols[1].metric("Screening rules assessed", f"{idx['assessed_rules']}/{idx['expected_rules']}")
    cols[2].metric("Triggered rules", f"{idx['triggered_rules']}")
    cols[3].metric("Metrics available", f"{count}/{len(metrics)}")
    st.caption("The index is an exploratory share of assessed vulnerability domains with a trigger; "
               "it is not a probability of default. Missingness bounds are not confidence intervals.")
    if score is None:
        st.warning("Index withheld: insufficient rule/domain coverage. Unassessed domains are not safe domains.")
        st.caption(f"Missingness bounds across all six domains: {low:.2f}–{high:.2f}%.")
    else:
        st.info(f"Missingness bounds across all six domains: {low:.2f}–{high:.2f}%. "
                f"Status: {label(idx['index_status'])}.")
    st.markdown("##### Historical index and missingness")
    hist = scoped(frames["vulnerability_index"], mode, ticker).sort_values("period_end")
    hist = hist[hist["period_end"].le(period["period_end"])]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=hist["period_end"], y=numeric(hist["missingness_upper_bound"]),
                             mode="lines", line=dict(width=0), showlegend=False,
                             hovertemplate="Upper bound %{y:.2f}%<extra></extra>"))
    fig.add_trace(go.Scatter(x=hist["period_end"], y=numeric(hist["missingness_lower_bound"]),
                             mode="lines", fill="tonexty", fillcolor="rgba(53,109,164,0.16)",
                             line=dict(width=0), name="Missingness bounds",
                             hovertemplate="Lower bound %{y:.2f}%<extra></extra>"))
    fig.add_trace(go.Scatter(x=hist["period_end"], y=numeric(hist["observed_domain_index"]),
                             mode="lines+markers", connectgaps=False, name="Observed index",
                             line=dict(color=PALETTE["blue"], width=2),
                             marker=dict(size=4), hovertemplate="%{y:.2f}/100<extra></extra>"))
    fig.update_yaxes(range=[0, 100])
    chart(fig_layout(fig, "Index / missingness bound (%)", 330))

    st.markdown("##### Selected-quarter metrics")
    wanted = ["operating_margin", "net_profit_margin", "current_ratio",
              "free_cash_flow", "liabilities_to_assets", "interest_coverage"]
    available_map = metrics.set_index("metric_code")
    cols = st.columns(3)
    for i, code in enumerate(wanted):
        with cols[i % 3]:
            if code not in available_map.index:
                st.metric(label(code), "Unavailable")
                continue
            r = available_map.loc[code]
            st.metric(label(code), display_value(r["metric_value"], code, r["metric_unit"]))
            st.caption(evidence_caption(r) if r["snapshot_status"] == "available" else "Missing at cutoff")

    st.markdown("##### Research coverage across companies")
    peers = scoped(frames["vulnerability_index"], mode, year=year, quarter=quarter)
    peers = peers.sort_values("ticker")
    fig2 = go.Figure(go.Bar(x=peers["ticker"], y=numeric(peers["rule_coverage_pct"]),
                           marker_color=[PALETTE["blue"] if x == ticker else "#A8BBD0" for x in peers["ticker"]],
                           text=peers["assessed_rules"] + "/" + peers["expected_rules"],
                           textposition="outside", hovertext=peers["period_end"]))
    fig2.update_yaxes(range=[0, 115])
    chart(fig_layout(fig2, "Rule coverage (%)", 280))
    st.caption("Same fiscal-year/quarter labels, each company's own reporting date and cutoff. "
               "Coverage is not a company risk ranking.")


def trends(frames, mode, ticker, year, quarter, period):
    st.subheader("Financial metrics")
    hist = scoped(frames["metric_snapshot"], mode, ticker).sort_values("period_end")
    hist = hist[hist["period_end"].le(period["period_end"])]
    choices = sorted(hist["metric_code"].unique())
    default = choices.index("operating_margin") if "operating_margin" in choices else 0
    code = st.selectbox("Metric", choices, index=default, format_func=label, key="trend_metric")
    trend = hist[hist["metric_code"].eq(code)].copy()
    r = unique_row(trend[trend["period_id"].eq(period["period_id"])], "metric snapshot row")
    values, unit = plot_values(trend["metric_value"], code, r["metric_unit"])
    st.metric(label(code), display_value(r["metric_value"], code, r["metric_unit"]))
    st.caption(f"Selected quarter · {r['snapshot_status'].replace('_', ' ')}")
    st.write(r["methodology_note"])
    fig = go.Figure(go.Scatter(x=trend["period_end"], y=values,
                              mode="lines+markers", connectgaps=False,
                              line=dict(color=PALETTE["blue"], width=2.5),
                              marker=dict(size=5),
                              customdata=trend[["snapshot_status", "quality_status",
                                                "contains_provisional_inputs", "evaluation_date"]],
                              hovertemplate="%{x}<br>Value: %{y:,.3f}"
                              "<br>Status: %{customdata[0]}<br>Quality: %{customdata[1]}"
                              "<br>Provisional: %{customdata[2]}<br>Cutoff: %{customdata[3]}<extra></extra>"))
    chart(fig_layout(fig, unit, 380))
    st.caption("Each historical quarter uses its own 90-day evaluation cutoff, not retrospectively latest values. "
               "Blank observations are chart gaps.")
    with st.expander("Inspect selected metric and original SEC lineage", expanded=False):
        metric_detail(frames, r, mode)

    st.markdown("##### Statement observations")
    fins = scoped(frames["financial_snapshot"], mode, ticker, year, quarter)
    table(fins[["concept_code", "standardized_value", "unit", "calculation_method",
                "mapping_status", "evidence_level", "quality_status", "available_from"]],
          height=340)
    subset_download(trend, "finlens_selected_metric_history.csv")


def screening(frames, mode, ticker, year, quarter):
    st.subheader("Vulnerability screening")
    rules = scoped(frames["vulnerability_signals"], mode, ticker, year, quarter)
    domains = scoped(frames["vulnerability_domains"], mode, ticker, year, quarter)
    assessed = int(rules["assessed"].map(truth).sum())
    triggered = int(rules["triggered"].map(truth).sum())
    cols = st.columns(3)
    cols[0].metric("Triggered", triggered)
    cols[1].metric("Assessed without trigger", assessed - triggered)
    cols[2].metric("Unassessed", len(rules) - assessed)
    domain_names = domains["domain"].map(label)
    trig = numeric(domains["triggered_rules"])
    ass = numeric(domains["assessed_rules"])
    total = numeric(domains["expected_rules"])
    fig = go.Figure()
    for values, name, color in [(trig, "Triggered", PALETTE["red"]),
                                (ass - trig, "No trigger", PALETTE["teal"]),
                                (total - ass, "Unassessed", "#D0D8E1")]:
        fig.add_trace(go.Bar(y=domain_names, x=values, orientation="h", name=name,
                             marker_color=color, hovertemplate="%{x} rules<extra></extra>"))
    fig.update_layout(barmode="stack")
    chart(fig_layout(fig, height=315, x_title="Number of rules"))
    st.caption("Rules use fixed research thresholds. They are not empirically calibrated distress predictions.")
    selected_status = st.radio("Show rules", ["All", "Triggered", "Unassessed"],
                               horizontal=True, key="screen_status")
    shown = rules
    if selected_status == "Triggered":
        shown = shown[shown["triggered"].map(truth)]
    elif selected_status == "Unassessed":
        shown = shown[~shown["assessed"].map(truth)]
    table(shown, ["rule_code", "domain", "rule_description", "assessment_status",
                  "observed_value", "threshold", "current_metric_value", "prior_metric_value",
                  "contains_provisional_inputs", "contains_flagged_inputs"], height=420)
    subset_download(shown, "finlens_selected_vulnerability_rules.csv")


def benchmarking(frames, mode, ticker, year, quarter):
    st.subheader("Point-in-time peer comparison")
    targets = scoped(frames["peer_benchmark_summary"], mode, ticker, year, quarter, target=True)
    choices = sorted(targets["metric_code"].unique())
    default = choices.index("operating_margin") if "operating_margin" in choices else 0
    code = st.selectbox("Comparable metric", choices, default, format_func=label, key="peer_metric")
    row = unique_row(targets[targets["metric_code"].eq(code)], "benchmark target")
    observations = scoped(frames["peer_benchmark_observations"], mode, ticker, year, quarter, target=True)
    observations = observations[observations["metric_code"].eq(code)]
    cols = st.columns(3)
    cols[0].metric(f"{ticker} · {label(code)}", display_value(row["target_value"], code, row["metric_unit"]))
    cols[1].metric("Matched peer median", display_value(row["peer_median_value"], code, row["metric_unit"]))
    cols[2].metric("Comparable peers", row["peer_count"])
    st.caption("Matches use the same sector, quarter-end distance no greater than 45 days, "
               "quarter duration difference no greater than 14 days, and the target's evaluation date.")
    if observations.empty:
        st.warning(f"No comparison available: {label(row['comparison_status'])}.")
    else:
        names = [ticker] + observations["peer_ticker"].tolist()
        raw = pd.Series([row["target_value"]] + observations["peer_value"].tolist(), dtype=str)
        vals, unit = plot_values(raw, code, row["metric_unit"])
        fig = go.Figure(go.Bar(x=names, y=vals, marker_color=[PALETTE["blue"]] + [PALETTE["teal"]] * len(observations),
                               text=[display_value(x, code, row["metric_unit"]) for x in raw],
                               textposition="auto"))
        chart(fig_layout(fig, unit, 300))
        st.caption(f"Comparison: {label(row['comparison_status'])} · {label(row['comparison_quality'])}. "
                   "A single matched peer is not an industry benchmark.")
        table(observations, ["target_ticker", "peer_ticker", "target_period_end", "peer_period_end",
                             "reporting_date_gap_days", "target_value", "peer_value",
                             "peer_available_from", "peer_quality_status", "peer_contains_provisional"])
    subset_download(targets, "finlens_selected_peer_benchmark.csv")


def stress(frames, mode, ticker, year, quarter):
    st.subheader("Financial stress testing")
    reverse = scoped(frames["reverse_stress"], mode, ticker, year, quarter)
    forward = scoped(frames["forward_stress"], mode, ticker, year, quarter)
    usable = reverse["input_status"].eq("valid")
    cols = st.columns(3)
    cols[0].metric("Assessable scenarios", f"{int(usable.sum())}/{len(reverse)}")
    cols[1].metric("Thresholds within range", int(reverse["reverse_status"].eq("threshold_found").sum()))
    cols[2].metric("Baseline already breached", int(reverse["reverse_status"].eq("already_breached").sum()))
    code = st.selectbox("Stress scenario", list(SCENARIO_LABELS), format_func=SCENARIO_LABELS.get,
                        key="stress_scenario")
    row = unique_row(reverse[reverse["scenario_code"].eq(code)], "reverse stress assessment")
    st.write(row["assumption_note"])
    st.caption(f"Threshold: {row['threshold_label']} · {label(row['model_quality'])}. "
               "Independent, deterministic shocks; all other modeled inputs held fixed.")
    r = num(row["reverse_shock_fraction"])
    st.metric("Required shock to exhaust the buffer", "Unavailable" if r is None else f"{r*100:.2f}%")
    status = row["reverse_status"]
    if status == "beyond_model_range":
        st.info(f"Threshold outside the modeled range (maximum {float(row['max_shock_fraction'])*100:.0f}% shock).")
    elif status == "already_breached":
        st.warning("The selected financial buffer is already at or below zero before applying any shock.")
    elif status != "threshold_found":
        st.warning(f"Threshold not assessable: {label(status)}.")
    selected = forward[forward["scenario_code"].eq(code)].copy()
    selected["shock_percent"] = numeric(selected["shock_fraction"]) * 100
    selected["buffer_billions"] = numeric(selected["stressed_buffer_usd"]) / 1e9
    selected = selected.sort_values("shock_percent")
    # Select among the precomputed scenario points, without interpolating
    # missing data or silently changing the SQL model assumptions.
    shock_options = selected["shock_percent"].dropna().tolist()
    if shock_options:
        amount = st.select_slider(
            "Hypothetical shock magnitude", options=shock_options,
            value=20.0 if 20.0 in shock_options else shock_options[0],
            format_func=lambda x: f"{x:g}%", key=f"shock_{code}",
        )
        simulation = unique_row(selected[selected["shock_percent"].eq(amount)], "forward stress simulation")
        a, b = st.columns(2)
        a.metric("Stressed financial buffer", display_value(simulation["stressed_buffer_usd"], unit="USD"))
        b.metric("Simulation status", label(simulation["simulation_status"]))
        st.caption("Shock choices are the exact simulated grid points stored in the verified database export.")
    if selected["buffer_billions"].notna().any():
        fig = go.Figure(go.Scatter(x=selected["shock_percent"], y=selected["buffer_billions"],
                                 mode="lines+markers", connectgaps=False,
                                 line=dict(color=PALETTE["blue"], width=2.5),
                                 name="Modeled buffer"))
        fig.add_hline(y=0, line=dict(color=PALETTE["red"], dash="dash", width=1.5))
        if r is not None and status == "threshold_found":
            fig.add_vline(x=r*100, line=dict(color=PALETTE["amber"], dash="dot"))
        if shock_options and num(simulation["stressed_buffer_usd"]) is not None:
            fig.add_trace(go.Scatter(x=[amount], y=[float(simulation["stressed_buffer_usd"])/1e9],
                                     mode="markers", marker=dict(size=12, color=PALETTE["teal"]),
                                     name="Selected shock"))
        chart(fig_layout(fig, "Financial buffer (USD billions)", 350, "Hypothetical shock (%)"))
    else:
        st.info("No valid forward simulation values for this scenario.")
    st.markdown("##### Compare all modeled scenarios")
    visible = reverse[["scenario_code", "reverse_status", "reverse_shock_fraction",
                       "baseline_buffer_usd", "model_quality"]].copy()
    visible["scenario_code"] = visible["scenario_code"].map(SCENARIO_LABELS)
    visible["required_shock_pct"] = visible["reverse_shock_fraction"].map(
        lambda v: f"{float(v)*100:.2f}%" if num(v) is not None else "Unavailable")
    visible["baseline_buffer_usd"] = visible["baseline_buffer_usd"].map(lambda v: display_value(v, unit="USD"))
    table(visible, ["scenario_code", "reverse_status", "required_shock_pct", "baseline_buffer_usd", "model_quality"])
    with st.expander("Inspect stress-test inputs and source lineage"):
        ids = [row["input_a_financial_id"], row["input_b_financial_id"]]
        financial_trace(frames, ids, mode)
    subset_download(forward, "finlens_selected_stress_simulations.csv")


def audit(frames, manifest, mode, ticker, year, quarter):
    st.subheader("Data quality and traceability")
    rows = scoped(frames["metric_snapshot"], mode, ticker, year, quarter)
    flags = rows["quality_status"].eq("flagged")
    avail = rows["snapshot_status"].eq("available")
    prov = rows["contains_provisional_inputs"].map(truth)
    cols = st.columns(4)
    cols[0].metric("Available", int(avail.sum()))
    cols[1].metric("Missing at cutoff", int((~avail).sum()))
    cols[2].metric("Flagged available", int((avail & flags).sum()))
    cols[3].metric("Provisional available", int((avail & prov).sum()))
    st.caption("Quality flags and provisional status may overlap; neither is inferred from missing data.")
    table(rows, ["metric_code", "snapshot_status", "metric_value", "metric_unit",
                 "quality_status", "quality_reasons", "contains_provisional_inputs",
                 "available_from", "available_until"], height=360)
    available = rows[avail]
    if not available.empty:
        selected = st.selectbox("Trace an available metric", sorted(available["metric_code"].unique()),
                                format_func=label, key="audit_metric")
        metric_detail(frames, unique_row(available[available["metric_code"].eq(selected)], "audit metric"), mode)

    st.markdown("##### Export integrity")
    st.success("All 20 CSV files matched their manifest checksums, column schemas and row counts on snapshot load.")
    st.caption(f"Snapshot: {manifest['snapshot_id']} · exported {manifest['created_at_utc']}")
    rows_count = pd.DataFrame([{"file": name, "rows": meta["rows"], "sha256": meta["sha256"]}
                               for name, meta in manifest["files"].items()])
    table(rows_count)
    with st.expander("Research scope and limitations"):
        st.markdown("""
- Evaluation uses each quarter-end plus 90 calendar days; this is a research convention.
- Strict and provisional datasets are separate. Provisional mappings are based on representative verification, not individual approval of every historical record.
- Strict source-scope metadata may be unavailable on legacy records; strict does not mean every observation has individually verified evidence.
- Unavailable metrics and unassessed rules are never converted to zeros. Index scores require minimum coverage.
- Peer comparisons are limited to the pilot companies and period comparability constraints.
- Shock tests are deterministic, single-factor hypothetical models. The debt proxies are not comprehensive interest-bearing debt.
- No prediction of default, bankruptcy, security prices or investment returns is made.
""")


def main():
    st.set_page_config(page_title="FINLENS | Financial research", page_icon="📊",
                       layout="wide", initial_sidebar_state="expanded")
    # Static styling; no interpolated user or database values enter HTML.
    st.markdown("""
    <style>
    .block-container {max-width: 1440px; padding-top: 2rem; padding-bottom: 2rem;}
    [data-testid="stMetric"] {border: 1px solid rgba(110,130,150,.24);
        border-radius: 12px; padding: 14px 16px; min-height: 104px;}
    [data-testid="stMetricValue"] {font-weight: 680; letter-spacing: -0.035em;}
    [data-testid="stSidebar"] {border-right: 1px solid rgba(110,130,150,.18);}
    </style>
    """, unsafe_allow_html=True)
    export_root = resolve_export_root()
    try:
        snapshot, digest = read_pointer(export_root)
        with st.spinner("Verifying and loading the dashboard snapshot…"):
            manifest, frames = load_bundle(str(export_root), snapshot, digest)
    except Exception as exc:
        st.error(f"Unable to load the dashboard export: {exc}")
        st.code("python -m src.database.export_dashboard_data")
        st.stop()

    companies = frames["companies"].sort_values("ticker")
    with st.sidebar:
        st.title("FINLENS")
        st.caption("Financial vulnerability research")
        mode = st.radio("Evidence mode", ["provisional", "strict"],
                        format_func=lambda x: x.capitalize(), key="dataset_mode")
        ticker = st.selectbox("Company", companies["ticker"].tolist(), key="company")
        company = unique_row(companies[companies["ticker"].eq(ticker)], "company")
        periods = frames["fiscal_periods"]
        periods = periods[periods["company_id"].eq(company["company_id"])].sort_values("period_end")
        years = sorted(periods["fiscal_year"].unique(), reverse=True)
        year = st.selectbox("Fiscal year", years, key="fiscal_year")
        quarters = sorted(periods.loc[periods["fiscal_year"].eq(year), "fiscal_quarter"].unique(), reverse=True)
        quarter = st.selectbox("Fiscal quarter", quarters, format_func=lambda q: "Q" + q, key="fiscal_quarter")
        selected_period = unique_row(periods[periods["fiscal_year"].eq(year) &
                                             periods["fiscal_quarter"].eq(quarter)], "fiscal period")
        st.divider()
        page = st.radio("Workspace", ["Overview", "Financial metrics", "Vulnerability",
                         "Peer comparison", "Stress testing", "Evidence & quality"], key="page")
        st.divider()
        st.caption(f"{manifest['counts']['companies']} companies · "
                   f"{manifest['counts']['periods']} company-quarters")
        if st.button("Reload verified snapshot", width="stretch"):
            st.cache_data.clear()
            st.rerun()

    scope = unique_row(scoped(frames["vulnerability_index"], mode, ticker, year, quarter),
                       "selected period and dataset")
    st.title(f"{company['company_name']} · {period_label(year, quarter)}")
    st.caption(f"{company['ticker']}  |  {company['sector']}  |  Quarter ended {scope['period_end']}  |  "
               f"Evaluated {scope['evaluation_date']}  |  {mode.upper()} evidence mode")
    if mode == "provisional":
        st.warning("Exploratory provisional dataset: representative verification does not establish individual "
                   "approval of every historical observation.", icon="⚠️")
    else:
        st.info("Strict dataset: conditional mappings without approved evidence are excluded. "
                "Missing and unverified legacy scope metadata remain visible.")

    if page == "Overview":
        overview(frames, mode, ticker, year, quarter, selected_period)
    elif page == "Financial metrics":
        trends(frames, mode, ticker, year, quarter, selected_period)
    elif page == "Vulnerability":
        screening(frames, mode, ticker, year, quarter)
    elif page == "Peer comparison":
        benchmarking(frames, mode, ticker, year, quarter)
    elif page == "Stress testing":
        stress(frames, mode, ticker, year, quarter)
    else:
        audit(frames, manifest, mode, ticker, year, quarter)
    st.divider()
    st.caption("FINLENS · SEC filing-derived research · Read-only, point-in-time snapshot · "
               "No predictive risk rating or investment recommendation")


if __name__ == "__main__":
    main()
