"""FINLENS portable dashboard export.

Run from the project root: python -m src.database.export_dashboard_data
Reads a single repeatable-read PostgreSQL snapshot. Publishes a new,
immutable CSV bundle with a manifest; never rewrites financial data.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values
import psycopg2


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MODES = {"strict", "provisional"}
EXPORT_VERSION = "1.0"


METRIC_SNAPSHOT = """
SELECT
    p.period_id, p.company_id, c.cik, c.ticker, c.company_name, c.sector,
    p.fiscal_year, p.fiscal_quarter, p.period_start, p.period_end,
    p.period_end + 90 AS evaluation_date,
    p.calendar_status, p.boundary_available_from,
    r.dataset_mode, d.metric_definition_id, d.metric_code,
    d.category AS metric_category, d.metric_unit, d.methodology_note,
    d.methodology_version,
    m.metric_value_id, m.metric_value, m.version_number,
    m.available_from, m.available_until, m.quality_status, m.quality_reasons,
    m.contains_provisional_inputs, m.source_count,
    CASE WHEN m.metric_value_id IS NULL THEN 'missing_at_cutoff'
         ELSE 'available' END AS snapshot_status
FROM analytics.metric_readiness r
JOIN standardized.fiscal_periods p ON p.period_id = r.period_id
JOIN reference.companies c ON c.company_id = p.company_id
JOIN analytics.metric_definitions d
    ON d.metric_definition_id = r.metric_definition_id
LEFT JOIN analytics.financial_metric_versions m
    ON m.period_id = r.period_id
    AND m.metric_definition_id = r.metric_definition_id
    AND m.dataset_mode = r.dataset_mode
    AND m.available_from <= p.period_end + 90
    AND (m.available_until IS NULL OR m.available_until >= p.period_end + 90)
ORDER BY p.period_id, r.dataset_mode, d.metric_definition_id
"""

FINANCIAL_SNAPSHOT = """
SELECT h.*, h.period_end + 90 AS evaluation_date
FROM analytics.v_financial_history h
WHERE h.available_from <= h.period_end + 90
  AND (h.available_until IS NULL OR h.available_until >= h.period_end + 90)
ORDER BY h.period_id, h.dataset_mode, h.concept_code, h.unit
"""

FINANCIAL_LINEAGE = """
SELECT
    l.financial_id, l.fact_id, q.dataset_mode,
    l.source_role, l.contribution_multiplier, l.source_notes,
    c.cik, c.ticker, f.accession_number, f.form_type, f.filing_date,
    r.taxonomy, r.xbrl_tag, r.unit, r.reported_value,
    r.period_start AS raw_period_start, r.period_end AS raw_period_end,
    r.source_record_hash, r.source_file_hash
FROM standardized.financial_lineage l
JOIN standardized.quarterly_financials q ON q.financial_id = l.financial_id
JOIN raw.raw_financial_facts r ON r.fact_id = l.fact_id
JOIN raw.filings f ON f.filing_id = r.filing_id
JOIN reference.companies c ON c.company_id = f.company_id
ORDER BY l.financial_id, l.fact_id, l.source_role
"""


def scalar(cursor, query):
    cursor.execute(query)
    return cursor.fetchone()[0]


def checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_csv(path, expected, keys=(), intervals=(), strict_flag=None):
    """Validate exported rows, not just database COUNT(*) results."""
    seen = set()
    count = 0
    with path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        fields = reader.fieldnames or []
        required = set(keys)
        if intervals:
            required.add("evaluation_date")
            for start, end in intervals:
                required.update((start, end))
        if strict_flag:
            required.update(("dataset_mode", strict_flag))
        if not required.issubset(fields):
            raise ValueError(f"{path.name}: missing columns {required - set(fields)}")

        for row in reader:
            count += 1
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"{path.name}: malformed CSV row {count}")
            if keys:
                key = tuple(row[k] for k in keys)
                if not all(key) or key in seen:
                    raise ValueError(f"{path.name}: empty or duplicate key {key}")
                seen.add(key)
            if "dataset_mode" in row and row["dataset_mode"] not in MODES:
                raise ValueError(f"{path.name}: invalid dataset mode")
            if strict_flag and row["dataset_mode"] == "strict":
                if row[strict_flag].lower() in {"t", "true", "1"}:
                    raise ValueError(f"{path.name}: provisional input in strict mode")
            for start, end in intervals:
                cutoff = row["evaluation_date"]
                if not cutoff:
                    raise ValueError(f"{path.name}: missing evaluation date")
                # PostgreSQL exports ISO dates; all comparisons are inclusive.
                if row[start] and row[start] > cutoff:
                    raise ValueError(f"{path.name}: future observation at row {count}")
                if row[end] and row[end] < cutoff:
                    raise ValueError(f"{path.name}: expired observation at row {count}")
    if expected is not None and count != expected:
        raise ValueError(f"{path.name}: expected {expected:,}, found {count:,}")
    return {
        "rows": count,
        "columns": fields,
        "sha256": checksum(path),
        "size_bytes": path.stat().st_size,
    }


def export_csv(cursor, directory, name, query, expected=None,
               keys=(), intervals=(), strict_flag=None):
    path = directory / name
    # Database COPY preserves NUMERIC precision and JSON text without
    # round-tripping through Python floats. NULL is an empty CSV field.
    with path.open("wb") as file:
        cursor.copy_expert(
            "COPY (" + query.strip().rstrip(";") +
            ") TO STDOUT WITH (FORMAT CSV, HEADER TRUE, ENCODING 'UTF8')",
            file,
        )
    info = validate_csv(path, expected, keys, intervals, strict_flag)
    print(f"{name:<40} {info['rows']:>8,} rows", flush=True)
    return info


def export_all(cursor, directory):
    periods = scalar(cursor, "SELECT COUNT(*) FROM standardized.fiscal_periods")
    companies = scalar(cursor, "SELECT COUNT(*) FROM reference.companies")
    metrics = scalar(cursor, "SELECT COUNT(*) FROM analytics.metric_definitions")
    enabled = scalar(cursor, "SELECT COUNT(*) FROM analytics.metric_definitions WHERE enabled")
    readiness = scalar(cursor, "SELECT COUNT(*) FROM analytics.metric_readiness")
    rules = scalar(cursor, "SELECT COUNT(*) FROM analytics.v_vulnerability_rules")
    scenarios = scalar(cursor, "SELECT COUNT(*) FROM analytics.v_stress_scenario_definitions")
    benchmarks = scalar(cursor, "SELECT COUNT(*) FROM analytics.v_benchmark_metric_definitions")
    if not all((periods, companies, metrics, enabled, readiness, rules, scenarios, benchmarks)):
        raise ValueError("Required FINLENS data or analytical definitions are missing.")
    if readiness != periods * 2 * enabled:
        raise ValueError("Metric readiness grid does not match enabled definitions.")

    pair = ("period_id", "dataset_mode")
    metric_key = (*pair, "metric_definition_id")
    financial_key = (*pair, "concept_code", "unit")
    scenario_key = (*pair, "scenario_code")
    target_key = ("target_period_id", "dataset_mode", "metric_definition_id")
    ordinary_interval = (("available_from", "available_until"),)
    signal_intervals = (("current_available_from", "current_available_until"),
                        ("prior_available_from", "prior_available_until"))
    stress_intervals = (("input_a_available_from", "input_a_available_until"),
                        ("input_b_available_from", "input_b_available_until"))
    peer_interval = (("target_available_from", "target_available_until"),)
    files = {}

    def add(name, sql, size=None, keys=(), intervals=(), flag=None):
        files[name] = export_csv(cursor, directory, name, sql, size,
                                 keys, intervals, flag)

    add("companies.csv", """
        SELECT company_id, cik, ticker, company_name, sector
        FROM reference.companies ORDER BY ticker
    """, companies, ("company_id",))
    add("fiscal_periods.csv",
        "SELECT * FROM standardized.fiscal_periods ORDER BY period_id",
        periods, ("period_id",))
    add("metric_definitions.csv",
        "SELECT * FROM analytics.metric_definitions ORDER BY metric_definition_id",
        metrics, ("metric_definition_id",))
    add("financial_concepts.csv",
        "SELECT * FROM reference.financial_concepts ORDER BY concept_id",
        scalar(cursor, "SELECT COUNT(*) FROM reference.financial_concepts"), ("concept_id",))

    # Default dashboard observations use the historical evaluation cutoff,
    # not the latest retrospectively restated values.
    add("metric_snapshot.csv", METRIC_SNAPSHOT, readiness,
        metric_key, ordinary_interval, "contains_provisional_inputs")
    add("financial_snapshot.csv", FINANCIAL_SNAPSHOT, None,
        financial_key, ordinary_interval, "contains_provisional_inputs")
    add("vulnerability_rules.csv",
        "SELECT * FROM analytics.v_vulnerability_rules ORDER BY rule_code",
        rules, ("rule_code",))
    add("vulnerability_signals.csv", """
        SELECT * FROM analytics.v_quarterly_vulnerability_signals
        ORDER BY period_id, dataset_mode, rule_code
    """, periods * 2 * rules, (*pair, "rule_code"), signal_intervals,
        "contains_provisional_inputs")
    add("vulnerability_domains.csv", """
        SELECT * FROM analytics.v_vulnerability_domain_assessment
        ORDER BY period_id, dataset_mode, domain
    """, periods * 2 * 6, (*pair, "domain"))
    add("vulnerability_index.csv", """
        SELECT * FROM analytics.v_vulnerability_index
        ORDER BY period_id, dataset_mode
    """, periods * 2, pair)

    add("peer_benchmark_summary.csv", """
        SELECT * FROM analytics.v_peer_benchmark_summary
        ORDER BY target_period_id, dataset_mode, metric_definition_id
    """, periods * 2 * benchmarks, target_key, peer_interval,
        "target_contains_provisional")
    add("peer_benchmark_observations.csv", """
        SELECT * FROM analytics.v_peer_benchmark_observations
        ORDER BY target_period_id, dataset_mode, metric_definition_id, peer_company_id
    """, None, (*target_key, "peer_company_id"),
        (*peer_interval, ("peer_available_from", "peer_available_until")),
        "peer_contains_provisional")

    add("stress_scenarios.csv", """
        SELECT * FROM analytics.v_stress_scenario_definitions ORDER BY scenario_code
    """, scenarios, ("scenario_code",))
    add("reverse_stress.csv", """
        SELECT * FROM analytics.v_reverse_stress_results
        ORDER BY period_id, dataset_mode, scenario_code
    """, periods * 2 * scenarios, scenario_key, stress_intervals,
        "contains_provisional_inputs")
    shock_grid_size = scalar(cursor, """
        SELECT COUNT(*) FROM analytics.v_stress_scenario_definitions d
        CROSS JOIN (VALUES (0.00), (0.05), (0.10), (0.20), (0.30),
                           (0.50), (1.00), (1.50), (2.00)) s(shock)
        WHERE s.shock <= d.max_shock_fraction
    """)
    add("forward_stress.csv", """
        SELECT * FROM analytics.v_forward_stress_results
        ORDER BY period_id, dataset_mode, scenario_code, shock_fraction
    """, periods * 2 * shock_grid_size, (*scenario_key, "shock_fraction"),
        stress_intervals, "contains_provisional_inputs")

    # History tables are separate from point-in-time snapshot tables.
    # Use explicit version IDs when drilling down to source observations.
    add("financial_history.csv",
        "SELECT * FROM analytics.v_financial_history ORDER BY financial_id",
        scalar(cursor, "SELECT COUNT(*) FROM standardized.quarterly_financials"),
        ("financial_id",), (), "contains_provisional_inputs")
    add("metric_history.csv",
        "SELECT * FROM analytics.v_metric_history ORDER BY metric_value_id",
        scalar(cursor, "SELECT COUNT(*) FROM analytics.financial_metric_versions"),
        ("metric_value_id",), (), "contains_provisional_inputs")
    add("metric_lineage.csv", """
        SELECT metric_value_id, financial_id, dataset_mode, input_name
        FROM analytics.metric_lineage
        ORDER BY metric_value_id, financial_id, input_name
    """, scalar(cursor, "SELECT COUNT(*) FROM analytics.metric_lineage"))
    add("financial_lineage.csv", FINANCIAL_LINEAGE,
        scalar(cursor, "SELECT COUNT(*) FROM standardized.financial_lineage"))

    # Latest readiness is a dataset inventory, not historical information.
    add("latest_metric_coverage.csv", """
        SELECT * FROM analytics.v_metric_coverage
        ORDER BY ticker, dataset_mode, metric_code
    """, None, ("ticker", "dataset_mode", "metric_code"))

    return files, {"companies": companies, "periods": periods,
                   "metric_definitions": metrics, "enabled_metrics": enabled,
                   "screening_rules": rules, "stress_scenarios": scenarios,
                   "benchmark_metrics": benchmarks}


def main():
    config = dotenv_values(PROJECT_ROOT / ".env")
    required = ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD")
    missing = [key for key in required if config.get(key) is None]
    if missing:
        raise ValueError(f"Missing database configuration keys: {missing}")

    root = Path(config.get("EXPORT_DATA_DIR") or "data/exports")
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    root = root / "dashboard"
    root.mkdir(parents=True, exist_ok=True)
    snapshot_id = (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        + "_" + uuid4().hex[:12]
    )
    staging = root / (".staging_" + snapshot_id)
    destination = root / snapshot_id
    pointer_temp = root / (".latest_" + snapshot_id + ".json")
    staging.mkdir()
    connection = None

    print("=" * 70)
    print("FINLENS DASHBOARD DATA EXPORT")
    print("=" * 70)

    try:
        connection = psycopg2.connect(
            host=config["DB_HOST"], port=config["DB_PORT"],
            dbname=config["DB_NAME"], user=config["DB_USER"],
            password=config["DB_PASSWORD"], connect_timeout=10,
        )
        connection.set_client_encoding("UTF8")
        connection.set_session(isolation_level="REPEATABLE READ",
                               readonly=True, autocommit=False)
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL DateStyle TO 'ISO, YMD'")
                if scalar(cursor, "SHOW transaction_read_only") != "on":
                    raise ValueError("Database transaction is not read-only.")
                files, counts = export_all(cursor, staging)

        manifest = {
            "export_version": EXPORT_VERSION,
            "snapshot_id": snapshot_id,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "evaluation_cutoff": "period_end_plus_90_calendar_days",
            "database_transaction": "repeatable_read_read_only",
            "dataset_modes": sorted(MODES),
            "counts": counts,
            "files": files,
            "notes": [
                "Default dashboard data is a historical point-in-time snapshot.",
                "Blank values are not zero; inspect status fields.",
                "Strict and provisional rows must not be aggregated together.",
                "History tables are for version-aware source inspection only.",
                "Latest metric coverage is retrospective dataset inventory.",
                "Vulnerability and stress results are exploratory research models.",
            ],
        }
        manifest_path = staging / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        # Publish only a completely validated, immutable directory.
        staging.rename(destination)
        pointer = {"snapshot_id": snapshot_id,
                   "manifest_sha256": checksum(destination / "manifest.json")}
        pointer_temp.write_text(json.dumps(pointer, indent=2), encoding="utf-8")
        os.replace(pointer_temp, root / "latest.json")

        print("\nVALIDATION SUMMARY")
        print(f"Companies: {counts['companies']}")
        print(f"Fiscal quarters: {counts['periods']}")
        print(f"CSV files: {len(files)}")
        print(f"Total exported rows: {sum(f['rows'] for f in files.values()):,}")
        print("Read-only database snapshot: PASSED")
        print("Export row counts and key checks: PASSED")
        print("Point-in-time availability checks: PASSED")
        print("Strict/provisional isolation checks: PASSED")
        print("SHA-256 manifest generated: YES")
        print("Database records modified: 0")
        print(f"\nSnapshot directory: {destination}")
        print(f"Latest snapshot pointer: {root / 'latest.json'}")
        print("\nDashboard data export: COMPLETED")

    except Exception:
        if connection is not None and not connection.closed:
            connection.rollback()
        if staging.exists():
            shutil.rmtree(staging)
        pointer_temp.unlink(missing_ok=True)
        print("\nExport failed. Existing published snapshots preserved.")
        raise
    finally:
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    csv.field_size_limit(10 * 1024 * 1024)
    main()
