"""FINLENS initial database load with transactional integrity diagnostics."""

import csv
import json
from collections import Counter
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256

import psycopg2
from psycopg2.extras import execute_values, Json
from dotenv import dotenv_values

from src.preprocessing.flatten_facts import PROJECT_ROOT, flatten_dataset
from src.preprocessing.align_financial_periods import load_calendar


CONFIG_DIR = PROJECT_ROOT / "config"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

TABLES = [
    "reference.companies",
    "reference.financial_concepts",
    "reference.concept_mappings",
    "raw.filings",
    "raw.raw_financial_facts",
    "standardized.fiscal_periods",
    "standardized.quarterly_financials",
    "standardized.financial_lineage",
    "analytics.metric_definitions",
    "analytics.financial_metric_versions",
    "analytics.metric_lineage",
    "analytics.metric_readiness",
]

ALLOWED_ROLES = {
    "direct",
    "cumulative_current",
    "cumulative_prior",
    "annual_total",
    "quarter_component",
    "derived_input",
}


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def parse_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def parse_bool(value):
    normalized = str(value).strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ValueError(f"Invalid boolean value: {value}")


def parse_array(value):
    result = json.loads(value or "[]")
    if not isinstance(result, list):
        raise ValueError("Expected JSON array.")
    return result


def decimal_value(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Non-finite numeric value.")
    return result


def insert_rows(cursor, table, columns, rows, suffix="", fetch=False):
    if not rows:
        return []
    statement = f"INSERT INTO {table} ({columns}) VALUES %s {suffix}"
    return execute_values(
        cursor, statement, rows, page_size=1000, fetch=fetch
    )


def ensure_empty_database(cursor):
    for table in TABLES:
        cursor.execute(f"SELECT COUNT(*) FROM {table}")
        if cursor.fetchone()[0] != 0:
            raise ValueError(
                f"{table} already contains data. "
                "Initial loading requires empty tables."
            )


def load_reference_data(cursor):
    print("\n[1/6] Loading reference data...")

    companies = read_csv(CONFIG_DIR / "pilot_companies.csv")
    concepts = read_csv(CONFIG_DIR / "financial_concepts.csv")
    mappings = read_csv(CONFIG_DIR / "concept_mappings.csv")

    concepts.extend([
        {
            "concept_code": "reported_borrowings_proxy",
            "concept_name": "Reported Borrowings Proxy",
            "description": (
                "Sum of explicitly reported borrowing components. "
                "Not comprehensive debt."
            ),
            "statement_type": "supplementary",
            "period_type": "instant",
            "expected_unit": "USD",
        },
        {
            "concept_code": "reported_term_debt_and_leases_proxy",
            "concept_name": "Reported Term Debt and Leases Proxy",
            "description": (
                "Sum of reported current and noncurrent "
                "combined term debt and lease obligations."
            ),
            "statement_type": "supplementary",
            "period_type": "instant",
            "expected_unit": "USD",
        },
    ])

    company_rows = [
        (r["cik"], r["ticker"], r["company_name"], r["sector"])
        for r in companies
    ]

    company_ids = dict(insert_rows(
        cursor,
        "reference.companies",
        "cik, ticker, company_name, sector",
        company_rows,
        "RETURNING cik, company_id",
        fetch=True,
    ))

    concept_rows = [
        (
            r["concept_code"], r["concept_name"], r["description"],
            r["statement_type"], r["period_type"], r["expected_unit"],
        )
        for r in concepts
    ]

    concept_ids = dict(insert_rows(
        cursor,
        "reference.financial_concepts",
        """
        concept_code, concept_name, description,
        statement_type, period_type, expected_unit
        """,
        concept_rows,
        "RETURNING concept_code, concept_id",
        fetch=True,
    ))

    mapping_rows = [
        (
            concept_ids[r["concept_code"]], r["taxonomy"], r["xbrl_tag"],
            int(r["priority"]), int(r["sign_multiplier"]), r["mapping_notes"],
        )
        for r in mappings
    ]

    insert_rows(
        cursor,
        "reference.concept_mappings",
        """
        concept_id, taxonomy, xbrl_tag,
        priority, sign_multiplier, mapping_notes
        """,
        mapping_rows,
    )

    print(f"Companies: {len(company_ids):,}")
    print(f"Financial concepts: {len(concept_ids):,}")
    print(f"Concept mappings: {len(mapping_rows):,}")

    return company_ids, concept_ids


def validate_raw_observations(cursor):
    """Identify exact discrepancies rather than relaxing any equality check."""
    cursor.execute("""
        WITH discrepancies AS (

            SELECT
                ARRAY_REMOVE(
                    ARRAY[
                        CASE WHEN r.fact_id IS NULL
                            THEN 'missing_fact' END,
                        CASE WHEN r.reported_value
                            IS DISTINCT FROM s.reported_value
                            THEN 'reported_value' END,
                        CASE WHEN r.period_start
                            IS DISTINCT FROM s.period_start
                            THEN 'period_start' END,
                        CASE WHEN r.period_end
                            IS DISTINCT FROM s.period_end
                            THEN 'period_end' END,
                        CASE WHEN r.reported_fiscal_year
                            IS DISTINCT FROM s.reported_fiscal_year
                            THEN 'reported_fiscal_year' END,
                        CASE WHEN r.reported_fiscal_period
                            IS DISTINCT FROM s.reported_fiscal_period
                            THEN 'reported_fiscal_period' END,
                        CASE WHEN r.frame
                            IS DISTINCT FROM s.frame
                            THEN 'frame' END,
                        CASE WHEN r.source_record
                            IS DISTINCT FROM s.source_record
                            THEN 'source_record' END
                    ]::TEXT[],
                    NULL
                ) AS mismatched_fields,

                TO_JSONB(s) AS staged_record,
                TO_JSONB(r) AS stored_record

            FROM stage_raw_facts s

            LEFT JOIN raw.filings f
              ON f.company_id = s.company_id
             AND f.accession_number = s.accession_number

            LEFT JOIN raw.raw_financial_facts r
              ON r.filing_id = f.filing_id
             AND r.taxonomy = s.taxonomy
             AND r.xbrl_tag = s.xbrl_tag
             AND r.unit = s.unit
             AND r.source_record_hash = s.source_record_hash
             AND r.source_file_hash = s.source_file_hash

        ),

        ranked AS (

            SELECT
                *,
                COUNT(*) OVER (
                    PARTITION BY mismatched_fields
                ) AS mismatch_count,
                ROW_NUMBER() OVER (
                    PARTITION BY mismatched_fields
                ) AS sample_number

            FROM discrepancies
            WHERE CARDINALITY(mismatched_fields) > 0

        )

        SELECT
            mismatched_fields,
            mismatch_count,
            staged_record,
            stored_record

        FROM ranked
        WHERE sample_number <= 3
        ORDER BY mismatch_count DESC, sample_number
    """)

    discrepancies = cursor.fetchall()

    if discrepancies:
        print("\n" + "=" * 70)
        print("RAW OBSERVATION RECONCILIATION DIAGNOSTICS")
        print("=" * 70)

        for fields, count, staged, stored in discrepancies:
            print("\nMismatched fields:", fields)
            print("Affected observations:", count)
            print("XBRL tag:", staged["xbrl_tag"])
            print("Accession:", staged["accession_number"])
            print("Source hash:", staged["source_record_hash"])

            if stored is None:
                print("Stored record: NOT FOUND")
            else:
                for field in fields:
                    print(f"\nField: {field}")
                    print(f"Staged: {staged.get(field)!r}")
                    print(f"Stored: {stored.get(field)!r}")

            print("-" * 70)

        raise ValueError(
            "Raw observation reconciliation failed. "
            "Detailed discrepancies printed above."
        )


def load_raw_data(cursor, company_ids):
    print("\n[2/6] Loading raw SEC financial data...")

    cursor.execute("""
        CREATE TEMP TABLE stage_raw_facts (
            company_id BIGINT NOT NULL,
            accession_number TEXT NOT NULL,
            form_type TEXT NOT NULL,
            filing_date DATE NOT NULL,
            taxonomy TEXT NOT NULL,
            xbrl_tag TEXT NOT NULL,
            unit TEXT NOT NULL,
            reported_value NUMERIC NOT NULL,
            period_start DATE,
            period_end DATE NOT NULL,
            reported_fiscal_year INTEGER,
            reported_fiscal_period TEXT,
            frame TEXT,
            source_record JSONB NOT NULL,
            source_record_hash TEXT NOT NULL,
            source_file_hash TEXT NOT NULL
        ) ON COMMIT DROP
    """)

    raw_count = 0

    for company, records in flatten_dataset():
        cik = company["cik"]
        source_path = PROJECT_ROOT / company["file_path"]
        actual_file_hash = sha256(source_path.read_bytes()).hexdigest()

        if actual_file_hash != company["sha256"]:
            raise ValueError(f"Raw file checksum mismatch: {cik}")

        rows = []

        for row in records:
            if row["cik"] != cik:
                raise ValueError("Raw company identity mismatch.")

            source_record = row["source_record"]
            record_hash = sha256(source_record.encode("utf-8")).hexdigest()

            if record_hash != row["source_record_hash"]:
                raise ValueError("Raw record checksum mismatch.")

            if row["source_file_hash"] != actual_file_hash:
                raise ValueError("Raw source file hash mismatch.")

            rows.append((
                company_ids[cik],
                row["accession_number"],
                row["form_type"],
                row["filing_date"],
                row["taxonomy"],
                row["xbrl_tag"],
                row["unit"],
                decimal_value(row["reported_value"]),
                row["period_start"],
                row["period_end"],
                row["reported_fiscal_year"],
                row["reported_fiscal_period"],
                row["frame"],
                source_record,
                row["source_record_hash"],
                row["source_file_hash"],
            ))

        insert_rows(
            cursor,
            "stage_raw_facts",
            """
            company_id, accession_number, form_type, filing_date,
            taxonomy, xbrl_tag, unit, reported_value,
            period_start, period_end, reported_fiscal_year,
            reported_fiscal_period, frame,
            source_record, source_record_hash, source_file_hash
            """,
            rows,
        )

        raw_count += len(rows)
        print(f"{company['ticker']}: {len(rows):,} observations staged")

    cursor.execute("""
        SELECT company_id, accession_number
        FROM stage_raw_facts
        GROUP BY company_id, accession_number
        HAVING COUNT(DISTINCT (form_type, filing_date)) > 1
        LIMIT 10
    """)

    conflicts = cursor.fetchall()

    if conflicts:
        raise ValueError(f"Conflicting filing identities: {conflicts}")

    # is_amendment is a generated PostgreSQL column. Do not insert it.
    cursor.execute("""
        INSERT INTO raw.filings (
            company_id,
            accession_number,
            form_type,
            filing_date
        )
        SELECT DISTINCT
            company_id,
            accession_number,
            form_type,
            filing_date
        FROM stage_raw_facts
    """)

    filings_inserted = cursor.rowcount

    cursor.execute("""
        INSERT INTO raw.raw_financial_facts (
            filing_id, taxonomy, xbrl_tag, unit,
            reported_value, period_start, period_end,
            reported_fiscal_year, reported_fiscal_period, frame,
            source_record, source_record_hash, source_file_hash
        )
        SELECT DISTINCT
            f.filing_id, s.taxonomy, s.xbrl_tag, s.unit,
            s.reported_value, s.period_start, s.period_end,
            s.reported_fiscal_year, s.reported_fiscal_period, s.frame,
            s.source_record, s.source_record_hash, s.source_file_hash
        FROM stage_raw_facts s
        JOIN raw.filings f
          ON f.company_id = s.company_id
         AND f.accession_number = s.accession_number
        ON CONFLICT (
            filing_id, taxonomy, xbrl_tag, unit,
            source_record_hash, source_file_hash
        ) DO NOTHING
    """)

    facts_inserted = cursor.rowcount

    validate_raw_observations(cursor)

    print(f"SEC filings inserted: {filings_inserted:,}")
    print(f"Raw facts inserted: {facts_inserted:,}")
    print(f"Exact duplicate facts skipped: {raw_count - facts_inserted:,}")

    cursor.execute("""
        SELECT
            c.cik, f.accession_number, r.taxonomy, r.xbrl_tag,
            r.unit, r.source_record_hash, r.source_file_hash,
            r.fact_id, r.reported_value, r.period_start, r.period_end,
            f.filing_date

        FROM raw.raw_financial_facts r
        JOIN raw.filings f ON f.filing_id = r.filing_id
        JOIN reference.companies c ON c.company_id = f.company_id
    """)

    raw_index = {
        tuple(row[:7]): {
            "fact_id": row[7],
            "reported_value": row[8],
            "period_start": row[9],
            "period_end": row[10],
            "filing_date": row[11],
        }
        for row in cursor
    }

    if len(raw_index) != facts_inserted:
        raise ValueError("Raw fact identity reconciliation failed.")

    return raw_index, raw_count, facts_inserted


def load_fiscal_calendar(cursor, company_ids):
    print("\n[3/6] Loading fiscal calendars...")

    calendar = load_calendar()

    rows = [
        (
            company_ids[row["cik"]],
            row["fiscal_year"], row["fiscal_quarter"],
            row["period_start"], row["period_end"],
            row["fiscal_year_end"], row["fiscal_year_start"],
            row["boundary_available_from"],
            row["annual_calendar_available_from"],
            row["calendar_status"],
        )
        for row in calendar
    ]

    returned = insert_rows(
        cursor,
        "standardized.fiscal_periods",
        """
        company_id, fiscal_year, fiscal_quarter, period_start, period_end,
        fiscal_year_end, fiscal_year_start, boundary_available_from,
        annual_calendar_available_from, calendar_status
        """,
        rows,
        "RETURNING company_id, fiscal_year, fiscal_quarter, period_id",
        fetch=True,
    )

    cik_by_company_id = {
        company_id: cik for cik, company_id in company_ids.items()
    }

    calendar_index = {
        (r["cik"], r["fiscal_year"], r["fiscal_quarter"]): r
        for r in calendar
    }

    periods = {}

    for company_id, year, quarter, period_id in returned:
        key = (cik_by_company_id[company_id], year, quarter)
        periods[key] = {
            "period_id": period_id,
            **calendar_index[key],
        }

    if len(periods) != len(calendar):
        raise ValueError("Fiscal calendar reconciliation failed.")

    print(f"Fiscal periods: {len(periods):,}")
    return periods


def period_key(row):
    return (
        row["cik"],
        int(row["fiscal_year"]),
        int(row["fiscal_quarter"]),
    )


def legacy_financial_format(row, mode):
    """Only the older strict CSV may omit newer evidence metadata."""
    required = {
        "source_count", "mapping_status", "evidence_level",
        "provisional_source_count",
    }

    missing = required - row.keys()
    if mode == "strict" and missing == required:
        return True

    if missing:
        raise ValueError(f"Incomplete modern financial schema: {sorted(missing)}")

    if not row["mapping_status"] or not row["evidence_level"]:
        raise ValueError("Empty modern financial evidence metadata.")

    return False


def resolve_raw_fact(source, raw_index, legacy=False):
    key = (
        source["cik"],
        source["accession_number"],
        source["taxonomy"],
        source["xbrl_tag"],
        source["unit"],
        source["source_record_hash"],
        source["source_file_hash"],
    )

    raw = raw_index.get(key)

    if raw is None:
        raise ValueError(f"Unresolved source fact: {key}")

    # Older strict lineage records retain source_value but not the original
    # reported_value. The lookup is still exact on company, filing, taxonomy,
    # tag, unit and both hashes. Source transformation and reconstruction are
    # independently checked below for both formats.
    if "reported_value" in source:
        if raw["reported_value"] != decimal_value(source["reported_value"]):
            raise ValueError("Raw lineage value mismatch.")
    elif not legacy:
        raise ValueError("Modern lineage missing reported_value.")

    if raw["filing_date"] != parse_date(source["source_filing_date"]):
        raise ValueError("Raw lineage filing date mismatch.")

    if (
        raw["period_start"] != parse_date(source["source_period_start"])
        or raw["period_end"] != parse_date(source["source_period_end"])
    ):
        raise ValueError("Raw lineage period mismatch.")

    return raw


def resolve_financial_lineage(row, sources, raw_index, legacy=False):
    resolved = []
    seen = set()
    reconstructed = Decimal("0")

    for source in sources:
        if source["cik"] != row["cik"]:
            raise ValueError("Cross-company financial lineage.")

        if source["unit"] != row["unit"]:
            raise ValueError("Financial lineage unit mismatch.")

        row_from = parse_date(row["available_from"])
        row_until = parse_date(row["available_until"])

        # Do not invent per-source availability boundaries for legacy
        # records. The directly recorded filing date and the quarterly
        # version's availability interval remain enforced.
        if not legacy:
            if "source_available_from" not in source or "source_available_until" not in source:
                raise ValueError("Modern lineage missing source availability interval.")

        source_from = parse_date(source.get("source_available_from"))

        if source_from is not None:
            if source_from > row_from:
                raise ValueError("Future financial source detected.")
        elif not legacy:
            raise ValueError("Missing modern source availability start.")

        if parse_date(source["source_filing_date"]) > row_from:
            raise ValueError("Future source filing detected.")

        source_until = parse_date(source.get("source_available_until"))

        if source_until is not None:
            if row_until is None or row_until > source_until:
                raise ValueError("Financial version outlives source.")

        raw = resolve_raw_fact(source, raw_index, legacy=legacy)
        fact_id = raw["fact_id"]

        if fact_id in seen:
            raise ValueError("Duplicate financial lineage fact.")

        seen.add(fact_id)

        source_role = source["source_role"]
        if source_role not in ALLOWED_ROLES:
            raise ValueError(f"Unsupported lineage role: {source_role}")

        raw_value = raw["reported_value"]
        standardized_source_value = decimal_value(source["source_value"])
        multiplier = decimal_value(source["contribution_multiplier"])

        if standardized_source_value == raw_value:
            sign_multiplier = Decimal("1")
        elif standardized_source_value == -raw_value:
            sign_multiplier = Decimal("-1")
        else:
            raise ValueError("Unsupported source value transformation.")

        contribution = multiplier * sign_multiplier
        reconstructed += raw_value * contribution

        resolved.append((
            fact_id,
            source_role,
            contribution,
            json.dumps(source, sort_keys=True),
        ))

    if reconstructed != decimal_value(row["standardized_value"]):
        raise ValueError("Financial lineage reconstruction failed.")

    return resolved


def load_financial_versions(cursor, periods, concept_ids, raw_index):
    print("\n[4/6] Loading historical financial versions...")

    inputs = [
        (
            "strict",
            PROCESSED_DIR
            / "quarterly_financials"
            / "quarterly_financial_versions.csv",
        ),
        (
            "provisional",
            PROCESSED_DIR
            / "quarterly_financials_provisional"
            / "quarterly_financial_versions.csv",
        ),
        (
            "provisional",
            PROCESSED_DIR
            / "debt_recovery"
            / "historical_debt_versions.csv",
        ),
    ]

    financial_rows = []
    prepared = {}
    counts = Counter()
    legacy_count = 0

    for mode, path in inputs:
        print(f"Reading {mode}: {path.name}")

        for row in read_csv(path):
            period = periods[period_key(row)]

            if (
                parse_date(row["period_start"]) != period["period_start"]
                or parse_date(row["period_end"]) != period["period_end"]
            ):
                raise ValueError("Financial fiscal period mismatch.")

            concept_id = concept_ids[row["concept_code"]]
            version = int(row["version_number"])

            key = (period["period_id"], concept_id, mode, version)

            if key in prepared:
                raise ValueError(f"Duplicate financial version: {key}")

            available_from = parse_date(row["available_from"])
            available_until = parse_date(row["available_until"])
            sources = parse_array(row["source_lineage"])

            if not sources:
                raise ValueError("Empty financial source lineage.")

            legacy = legacy_financial_format(row, mode)

            if legacy:
                legacy_count += 1
                mapping_status = "strict_accepted"
                evidence_level = "legacy_scope_metadata_unavailable"
            else:
                if len(sources) != int(row["source_count"]):
                    raise ValueError("Financial source count mismatch.")

                mapping_status = row["mapping_status"]
                evidence_level = row["evidence_level"]

            if available_from is None or available_from < period["period_end"]:
                raise ValueError("Financial version available before reporting period end.")

            if available_until is not None and available_until < available_from:
                raise ValueError("Invalid financial availability interval.")

            with localcontext() as context:
                context.prec = 60
                lineage = resolve_financial_lineage(
                    row, sources, raw_index, legacy=legacy
                )

            provisional = (
                int(row.get("provisional_source_count", "0") or "0") > 0
                or "provisional" in mapping_status
                or any(
                    "provisional" in source.get("mapping_status", "")
                    for source in sources
                )
            )

            if mode == "strict" and provisional:
                raise ValueError("Provisional data in strict dataset.")

            source_quality = row["quality_status"]

            if source_quality == "clean":
                quality = "unverified"
            elif source_quality in {"validated", "flagged", "unverified"}:
                quality = source_quality
            else:
                raise ValueError(f"Unknown quality status: {source_quality}")

            calculation_method = row["calculation_method"]
            if calculation_method == "same_filing_component_sum":
                calculation_method = "derived"

            if calculation_method not in {
                "direct", "ytd_difference", "annual_difference", "derived"
            }:
                raise ValueError("Unsupported calculation method.")

            metadata = {
                "original_calculation_method": row["calculation_method"],
                "original_quality_status": source_quality,
                "quality_reasons": parse_array(row.get("quality_reasons")),
                "comparison_lineage": parse_array(row.get("comparison_lineage")),
                "comparison_difference": row.get("comparison_difference"),
                "recovery_rule_ids": parse_array(row.get("recovery_rule_ids")),
                "all_sources_individually_verified": row.get(
                    "all_sources_individually_verified"
                ),
                "source_count": len(lineage),
                "legacy_lineage_format": legacy,
                "source_availability_intervals_recorded": not legacy,
                "evidence_metadata_recorded": not legacy,
            }

            if legacy:
                metadata["legacy_metadata_limitation"] = (
                    "Original strict CSV omits per-source availability "
                    "intervals and individual evidence labels. Raw fact "
                    "identity, filing date, reported period, value "
                    "transformation and financial reconstruction checked."
                )

            value = decimal_value(row["standardized_value"])

            financial_rows.append((
                period["period_id"],
                concept_id,
                value,
                row["unit"],
                available_from,
                available_until,
                version,
                calculation_method,
                lineage[0][0],
                Json(metadata),
                quality,
                row["methodology_version"],
                mode,
                mapping_status,
                evidence_level,
                provisional,
            ))

            prepared[key] = {
                "row": row,
                "lineage": lineage,
                "value": value,
                "provisional": provisional,
            }

            counts[mode] += 1

    returned = insert_rows(
        cursor,
        "standardized.quarterly_financials",
        """
        period_id, concept_id, standardized_value, unit,
        available_from, available_until, version_number,
        calculation_method, primary_source_fact_id, transformation_details,
        quality_status, methodology_version, dataset_mode,
        mapping_status, evidence_level, contains_provisional_inputs
        """,
        financial_rows,
        """
        RETURNING
            financial_id, period_id, concept_id, dataset_mode,
            version_number, standardized_value
        """,
        fetch=True,
    )

    lineage_rows = []
    financial_index = {}

    for returned_row in returned:
        financial_id = returned_row[0]
        key = tuple(returned_row[1:5])
        prepared_row = prepared[key]

        if returned_row[5] != prepared_row["value"]:
            raise ValueError("Database financial value precision mismatch.")

        row = prepared_row["row"]
        mode = key[2]

        source_key = (
            mode, *period_key(row), row["concept_code"],
            int(row["version_number"]),
        )

        financial_index[source_key] = {
            "financial_id": financial_id,
            "row": row,
            "value": prepared_row["value"],
            "provisional": prepared_row["provisional"],
        }

        for fact_id, source_role, contribution, notes in prepared_row["lineage"]:
            lineage_rows.append((
                financial_id, fact_id, source_role, contribution, notes,
            ))

    insert_rows(
        cursor,
        "standardized.financial_lineage",
        """
        financial_id, fact_id, source_role,
        contribution_multiplier, source_notes
        """,
        lineage_rows,
    )

    if len(financial_index) != len(financial_rows):
        raise ValueError("Financial version reconciliation failed.")

    print(f"Strict versions: {counts['strict']:,}")
    print(f"Legacy strict records supported: {legacy_count:,}")
    print("Legacy source expiry and individual evidence labels: not inferred")
    print(f"Provisional dataset versions: {counts['provisional']:,}")
    print(f"Financial lineage links: {len(lineage_rows):,}")

    return financial_index


def load_metric_definitions(cursor):
    path = (
        PROCESSED_DIR
        / "financial_metrics_provisional"
        / "metric_definitions.csv"
    )

    rows = [
        (
            r["metric_code"],
            r["category"],
            r["unit"],
            Json(parse_array(r["required_inputs"])),
            r["methodology_note"],
            "1.0",
            parse_bool(r["enabled"]),
        )
        for r in read_csv(path)
    ]

    return dict(insert_rows(
        cursor,
        "analytics.metric_definitions",
        """
        metric_code, category, metric_unit, required_inputs,
        methodology_note, methodology_version, enabled
        """,
        rows,
        "RETURNING metric_code, metric_definition_id",
        fetch=True,
    ))


def load_metrics(cursor, periods, financial_index):
    print("\n[5/6] Loading calculated financial metrics...")

    definition_ids = load_metric_definitions(cursor)
    metric_rows = []
    prepared = {}

    modes = {
        "strict": "financial_metrics",
        "provisional": "financial_metrics_provisional",
    }

    counts = Counter()

    for mode, folder in modes.items():
        path = (
            PROCESSED_DIR
            / folder
            / "historical_financial_metrics.csv"
        )

        for row in read_csv(path):
            period = periods[period_key(row)]

            if (
                parse_date(row["period_start"]) != period["period_start"]
                or parse_date(row["period_end"]) != period["period_end"]
            ):
                raise ValueError("Metric reporting period mismatch.")

            if row["methodology_version"] != "1.0":
                raise ValueError("Unexpected metric methodology.")

            definition_id = definition_ids[row["metric_code"]]
            version = int(row["version_number"])
            key = (period["period_id"], definition_id, mode, version)

            if key in prepared:
                raise ValueError("Duplicate metric version.")

            sources = parse_array(row["source_lineage"])

            if not sources:
                raise ValueError("Empty metric source lineage.")

            if len(sources) != int(row["source_count"]):
                raise ValueError("Metric source count mismatch.")

            links = []
            metric_available = parse_date(row["available_from"])
            metric_until = parse_date(row["available_until"])

            for source in sources:
                if source["cik"] != row["cik"]:
                    raise ValueError("Cross-company metric lineage.")

                source_key = (
                    mode,
                    *period_key(source),
                    source["concept_code"],
                    int(source["version_number"]),
                )

                financial = financial_index.get(source_key)
                if financial is None:
                    raise ValueError(f"Unresolved metric input: {source_key}")

                financial_row = financial["row"]

                if financial["value"] != decimal_value(source["value"]):
                    raise ValueError("Metric input value mismatch.")

                if (
                    source["available_from"] != financial_row["available_from"]
                    or source["available_until"] != financial_row["available_until"]
                ):
                    raise ValueError("Metric input availability mismatch.")

                source_from = parse_date(financial_row["available_from"])
                source_until = parse_date(financial_row["available_until"])

                if source_from > metric_available:
                    raise ValueError("Future metric input detected.")

                if source_until is not None:
                    if metric_until is None or metric_until > source_until:
                        raise ValueError("Metric outlives financial input.")

                links.append((
                    financial["financial_id"],
                    source["input_name"],
                    financial["provisional"],
                ))

            provisional = any(link[2] for link in links)

            if provisional != parse_bool(row["contains_provisional_inputs"]):
                raise ValueError("Metric evidence label mismatch.")

            value = decimal_value(row["metric_value"])

            metric_rows.append((
                period["period_id"],
                definition_id,
                mode,
                value,
                version,
                metric_available,
                metric_until,
                row["quality_status"],
                Json(parse_array(row["quality_reasons"])),
                provisional,
                len(links),
            ))

            prepared[key] = {
                "links": links,
                "value": value,
            }

            counts[mode] += 1

    returned = insert_rows(
        cursor,
        "analytics.financial_metric_versions",
        """
        period_id, metric_definition_id, dataset_mode,
        metric_value, version_number, available_from, available_until,
        quality_status, quality_reasons, contains_provisional_inputs,
        source_count
        """,
        metric_rows,
        """
        RETURNING
            metric_value_id, period_id, metric_definition_id,
            dataset_mode, version_number, metric_value
        """,
        fetch=True,
    )

    lineage_rows = []

    for returned_row in returned:
        metric_value_id = returned_row[0]
        key = tuple(returned_row[1:5])
        prepared_row = prepared[key]

        if returned_row[5] != prepared_row["value"]:
            raise ValueError("Database metric precision mismatch.")

        for financial_id, input_name, _ in prepared_row["links"]:
            lineage_rows.append((
                metric_value_id, financial_id, key[2], input_name,
            ))

    insert_rows(
        cursor,
        "analytics.metric_lineage",
        "metric_value_id, financial_id, dataset_mode, input_name",
        lineage_rows,
    )

    readiness_rows = []

    for mode, folder in modes.items():
        path = PROCESSED_DIR / folder / "metric_readiness.csv"

        for row in read_csv(path):
            period = periods[period_key(row)]

            readiness_rows.append((
                period["period_id"],
                definition_ids[row["metric_code"]],
                mode,
                row["status"],
                int(row["historical_versions"]),
            ))

    insert_rows(
        cursor,
        "analytics.metric_readiness",
        """
        period_id, metric_definition_id, dataset_mode,
        status, historical_versions
        """,
        readiness_rows,
    )

    print(f"Metric definitions: {len(definition_ids):,}")
    print(f"Strict metric versions: {counts['strict']:,}")
    print(f"Provisional metric versions: {counts['provisional']:,}")
    print(f"Metric lineage links: {len(lineage_rows):,}")
    print(f"Metric readiness records: {len(readiness_rows):,}")


def validate_database(cursor):
    print("\n[6/6] Validating database integrity...")

    cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    cursor.execute("""
        SELECT COUNT(*)
        FROM (
            SELECT q.financial_id, q.standardized_value,
                   SUM(r.reported_value * l.contribution_multiplier)
                   AS reconstructed
            FROM standardized.quarterly_financials q
            LEFT JOIN standardized.financial_lineage l
              ON l.financial_id = q.financial_id
            LEFT JOIN raw.raw_financial_facts r
              ON r.fact_id = l.fact_id
            GROUP BY q.financial_id, q.standardized_value
            HAVING SUM(r.reported_value * l.contribution_multiplier)
                   IS DISTINCT FROM q.standardized_value
        ) invalid
    """)

    if cursor.fetchone()[0] != 0:
        raise ValueError("Database financial reconstruction failed.")

    cursor.execute("""
        SELECT COUNT(*)
        FROM (
            SELECT m.metric_value_id, m.source_count,
                   COUNT(l.financial_id) AS actual_count
            FROM analytics.financial_metric_versions m
            LEFT JOIN analytics.metric_lineage l
              ON l.metric_value_id = m.metric_value_id
            GROUP BY m.metric_value_id, m.source_count
            HAVING COUNT(l.financial_id) <> m.source_count
        ) invalid
    """)

    if cursor.fetchone()[0] != 0:
        raise ValueError("Database metric lineage count mismatch.")

    cursor.execute("""
        SELECT COUNT(*)
        FROM analytics.metric_lineage l
        JOIN analytics.financial_metric_versions m
          ON m.metric_value_id = l.metric_value_id
        JOIN standardized.quarterly_financials q
          ON q.financial_id = l.financial_id
        JOIN standardized.fiscal_periods mp
          ON mp.period_id = m.period_id
        JOIN standardized.fiscal_periods qp
          ON qp.period_id = q.period_id

        WHERE mp.company_id <> qp.company_id
           OR m.dataset_mode <> q.dataset_mode
           OR q.available_from > m.available_from
           OR (
                q.available_until IS NOT NULL
                AND (
                    m.available_until IS NULL
                    OR m.available_until > q.available_until
                )
           )
    """)

    if cursor.fetchone()[0] != 0:
        raise ValueError("Metric point-in-time integrity failed.")

    cursor.execute("""
        WITH version_counts AS (
            SELECT period_id, metric_definition_id, dataset_mode,
                   COUNT(*) AS historical_count,
                   COUNT(*) FILTER (
                       WHERE available_until IS NULL
                   ) AS latest_count
            FROM analytics.financial_metric_versions
            GROUP BY period_id, metric_definition_id, dataset_mode
        )
        SELECT COUNT(*)
        FROM analytics.metric_readiness r
        LEFT JOIN version_counts v
          ON v.period_id = r.period_id
         AND v.metric_definition_id = r.metric_definition_id
         AND v.dataset_mode = r.dataset_mode

        WHERE r.historical_versions <> COALESCE(v.historical_count, 0)
           OR COALESCE(v.latest_count, 0) <>
              CASE WHEN r.status = 'available' THEN 1 ELSE 0 END
    """)

    if cursor.fetchone()[0] != 0:
        raise ValueError("Metric readiness reconciliation failed.")

    print("\nDATABASE RECORD COUNTS")

    counts = {}

    for table in TABLES:
        cursor.execute(f"SELECT COUNT(*) FROM {table}")
        counts[table] = cursor.fetchone()[0]
        print(f"{table}: {counts[table]:,}")

    print("\nLATEST METRIC COVERAGE")

    cursor.execute("""
        SELECT dataset_mode, COUNT(*)
        FROM analytics.financial_metric_versions
        WHERE available_until IS NULL
        GROUP BY dataset_mode
        ORDER BY dataset_mode
    """)

    for mode, count in cursor.fetchall():
        print(f"{mode}: {count:,}")

    return counts


def main():
    config = dotenv_values(PROJECT_ROOT / ".env")

    print("=" * 70)
    print("FINLENS TRANSACTIONAL DATABASE LOADER")
    print("=" * 70)

    connection = psycopg2.connect(
        host=config["DB_HOST"],
        port=config["DB_PORT"],
        dbname=config["DB_NAME"],
        user=config["DB_USER"],
        password=config["DB_PASSWORD"],
        connect_timeout=10,
    )

    try:
        with connection:
            with connection.cursor() as cursor:
                ensure_empty_database(cursor)

                cursor.execute("""
                    INSERT INTO audit.pipeline_runs (
                        pipeline_name, pipeline_stage,
                        methodology_version, configuration
                    )
                    VALUES (%s, %s, %s, %s)
                    RETURNING run_id
                """, (
                    "finlens_initial_database_load",
                    "standardization",
                    "1.0",
                    Json({
                        "dataset_modes": ["strict", "provisional"],
                        "transactional": True,
                    }),
                ))

                run_id = cursor.fetchone()[0]

                company_ids, concept_ids = load_reference_data(cursor)

                raw_index, raw_count, facts_inserted = load_raw_data(
                    cursor, company_ids
                )

                periods = load_fiscal_calendar(cursor, company_ids)

                financial_index = load_financial_versions(
                    cursor, periods, concept_ids, raw_index
                )

                del raw_index

                load_metrics(cursor, periods, financial_index)

                counts = validate_database(cursor)

                cursor.execute("""
                    UPDATE audit.pipeline_runs
                    SET status = 'completed',
                        completed_at = NOW(),
                        records_read = %s,
                        records_inserted = %s,
                        records_skipped = %s,
                        execution_details = %s
                    WHERE run_id = %s
                """, (
                    raw_count,
                    sum(counts.values()),
                    raw_count - facts_inserted,
                    Json({
                        "records_read_scope": "raw_financial_observations",
                        "records_inserted_scope": "all_loaded_data_tables",
                        "table_counts": counts,
                    }),
                    run_id,
                ))

        print("\nVALIDATION SUMMARY")
        print("Raw file checksums: PASSED")
        print("Raw record checksums: PASSED")
        print("Raw observation reconciliation: PASSED")
        print("Financial lineage reconstruction: PASSED")
        print("Metric lineage reconciliation: PASSED")
        print("Dataset mode isolation: PASSED")
        print("Point-in-time lineage validation: PASSED")
        print("Metric readiness reconciliation: PASSED")
        print("Database constraints: PASSED")
        print("Transaction committed: YES")
        print(f"\nTotal data records inserted: {sum(counts.values()):,}")
        print("\nFINLENS DATABASE LOADING: COMPLETED")

    except Exception:
        connection.rollback()
        print("\nDATABASE LOADING FAILED")
        print("Transaction rolled back.")
        raise

    finally:
        connection.close()


if __name__ == "__main__":
    main()
