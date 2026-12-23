"""Load validated FINLENS expanded artifacts into a separate PostgreSQL database.

No pilot writes or truncation. Existing pilot migrations are reused. All data
loads and analytical-view validation occur inside one transaction. Raw facts
are staged one issuer at a time and only required lineage keys are indexed in
Python. Full-cohort readiness retains missing/partial calendar labels.
"""
import argparse
import csv
import io
import json
import re
from collections import Counter
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path

# Imports requiring the project's installed dependencies are deferred to main.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
MODES = ("strict","provisional")
STAGE_COLUMNS = """company_id, accession_number, form_type, filing_date,
 taxonomy, xbrl_tag, unit, reported_value, period_start, period_end,
 reported_fiscal_year, reported_fiscal_period, frame, source_record,
 source_record_hash, source_file_hash"""
SOURCE_KEYS = ("cik","accession_number","taxonomy","xbrl_tag","unit","source_record_hash","source_file_hash")


def validate_database_name(name, pilot_name):
    if (not re.fullmatch(r"[a-z][a-z0-9_]{0,62}",name)
            or name == pilot_name or name in {"postgres","template0","template1"}
            or not name.endswith("_expanded")):
        raise ValueError("Target must be a distinct dedicated database ending in _expanded.")
    return name


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig",newline="") as f:
        return list(csv.DictReader(f))


def parse_date(value):
    return value if isinstance(value,date) else date.fromisoformat(str(value)) if value not in (None,"") else None


def parse_bool(value):
    if str(value).lower() not in ("true","false"):
        raise ValueError("Invalid boolean value.")
    return str(value).lower()=="true"


def parse_array(value):
    result=json.loads(value or "[]")
    if not isinstance(result,list):raise ValueError("Expected JSON array.")
    return result


def decimal_value(value):
    d=Decimal(str(value))
    if not d.is_finite():raise ValueError("Nonfinite numeric value.")
    return d


def period_key(row):
    return row["cik"],int(row["fiscal_year"]),int(row["fiscal_quarter"])


def fact_key(source):
    return tuple(source[k] for k in SOURCE_KEYS)


def collect_needed_keys(inputs):
    result=set()
    for _,path in inputs:
        for r in read_csv(path):
            for field in ("source_lineage","comparison_lineage"):
                for s in parse_array(r.get(field)):
                    result.add(fact_key(s))
    if not result:raise ValueError("No financial lineage source identities.")
    return result


def csv_copy_buffer(rows):
    """CSV COPY with explicit NULL sentinel; retain empty strings distinctly."""
    buf=io.StringIO(newline="")
    writer=csv.writer(buf,lineterminator="\n")
    for row in rows:
        if any(v is not None and str(v)==r"\N" for v in row):
            raise ValueError("Literal COPY NULL sentinel in input.")
        writer.writerow([r"\N" if v is None else v for v in row])
    buf.seek(0)
    return buf


def require(condition, message):
    if not condition:raise ValueError(message)


def copy_rows(cursor,table,columns,rows):
    with csv_copy_buffer(rows) as buf:
        cursor.copy_expert(f"COPY {table} ({columns}) FROM STDIN WITH (FORMAT CSV, NULL '\\N')",buf)


def init_database(config,name,manifest_hash,schemas):
    import psycopg2
    from psycopg2 import sql
    kwargs=dict(host=config["DB_HOST"],port=config["DB_PORT"],user=config["DB_USER"],
                password=config["DB_PASSWORD"],connect_timeout=10)
    admin=psycopg2.connect(dbname=config["DB_NAME"],**kwargs)
    try:
        admin.autocommit=True
        with admin.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname=%s",(name,))
            if cur.fetchone() is None:
                cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                print(f"Created dedicated database: {name}",flush=True)
    finally:admin.close()
    conn=psycopg2.connect(dbname=name,**kwargs)
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database(), to_regclass('audit.expanded_bootstrap')")
                current,marker=cur.fetchone()
                require(current==name and current!=config["DB_NAME"],"Wrong database connection.")
                if marker is None:
                    cur.execute("""SELECT COUNT(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                        WHERE n.nspname NOT IN ('pg_catalog','information_schema')
                          AND n.nspname NOT LIKE 'pg_%' AND c.relkind IN ('r','p','v','m','S','f')""")
                    require(cur.fetchone()[0]==0,"Target has unrecognized objects; refusing to reuse it.")
                    for path in schemas:
                        print(f"Applying {path.name} to {name}",flush=True)
                        cur.execute(path.read_text(encoding="utf-8-sig"))
                    cur.execute(SUPPORT_DDL)
                    cur.execute("INSERT INTO audit.expanded_bootstrap(singleton,source_audit_sha256) VALUES (1,%s)",(manifest_hash,))
                else:
                    cur.execute("SELECT source_audit_sha256 FROM audit.expanded_bootstrap WHERE singleton=1")
                    row=cur.fetchone()
                    require(row is not None and row[0]==manifest_hash,"Expanded database initialized for another snapshot.")
                    print("Recognized expanded schema; checking it is empty before retry.",flush=True)
                ensure_empty_database(cur)
                for table in ("reference.cohort_quarters","analytics.expanded_metric_readiness","audit.expanded_load_receipt"):
                    cur.execute(f"SELECT COUNT(*) FROM {table}")
                    require(cur.fetchone()[0]==0,f"{table} is not empty; refusing overwrite.")
        return conn
    except BaseException:
        conn.close()
        raise


SUPPORT_DDL = """
CREATE TABLE audit.expanded_bootstrap (
    singleton integer PRIMARY KEY CHECK (singleton=1),
    source_audit_sha256 text NOT NULL
);
CREATE TABLE audit.expanded_load_receipt (
    singleton integer PRIMARY KEY CHECK (singleton=1),
    loaded_at timestamptz NOT NULL DEFAULT now(),
    source_audit_sha256 text NOT NULL,
    source_metric_sha256 text NOT NULL,
    receipt jsonb NOT NULL
);
ALTER TABLE standardized.quarterly_financials
    ADD COLUMN contains_provisional_comparison_inputs boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT expanded_financial_comparison_mode
        CHECK (dataset_mode <> 'strict' OR NOT contains_provisional_comparison_inputs);
ALTER TABLE analytics.financial_metric_versions
    ADD COLUMN contains_provisional_comparison_inputs boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT expanded_metric_comparison_mode
        CHECK (dataset_mode <> 'strict' OR NOT contains_provisional_comparison_inputs);
ALTER TABLE reference.companies
    ADD COLUMN ticker_label_type text,
    ADD COLUMN is_pilot boolean NOT NULL DEFAULT false;
CREATE TABLE reference.cohort_quarters (
    company_id bigint NOT NULL REFERENCES reference.companies(company_id),
    fiscal_year integer NOT NULL CHECK (fiscal_year BETWEEN 2015 AND 2025),
    fiscal_quarter integer NOT NULL CHECK (fiscal_quarter BETWEEN 1 AND 4),
    period_id bigint UNIQUE REFERENCES standardized.fiscal_periods(period_id),
    calendar_coverage_status text NOT NULL CHECK (calendar_coverage_status IN
       ('complete','partial_calendar_not_integrated','missing_complete_calendar')),
    CHECK ((period_id IS NOT NULL) = (calendar_coverage_status='complete')),
    PRIMARY KEY(company_id,fiscal_year,fiscal_quarter)
);
CREATE TABLE analytics.expanded_metric_readiness (
    company_id bigint NOT NULL,
    fiscal_year integer NOT NULL,
    fiscal_quarter integer NOT NULL,
    metric_definition_id bigint NOT NULL REFERENCES analytics.metric_definitions(metric_definition_id),
    dataset_mode text NOT NULL CHECK (dataset_mode IN ('strict','provisional')),
    status text NOT NULL,
    historical_versions integer NOT NULL CHECK (historical_versions>=0),
    available boolean NOT NULL,
    evaluation_date date,
    available_at_cutoff boolean NOT NULL,
    cutoff_metric_value_id bigint REFERENCES analytics.financial_metric_versions(metric_value_id),
    cutoff_status text NOT NULL,
    CHECK ((cutoff_metric_value_id IS NOT NULL)=available_at_cutoff),
    CHECK ((status='available')=available),
    CHECK ((cutoff_status='available')=available_at_cutoff),
    FOREIGN KEY(company_id,fiscal_year,fiscal_quarter) REFERENCES reference.cohort_quarters(company_id,fiscal_year,fiscal_quarter),
    PRIMARY KEY(company_id,fiscal_year,fiscal_quarter,metric_definition_id,dataset_mode)
);
"""

ANALYTICS_DDL = """
CREATE INDEX expanded_metric_asof_idx ON analytics.financial_metric_versions
    (period_id,metric_definition_id,dataset_mode,available_from,available_until);
CREATE INDEX expanded_financial_asof_idx ON standardized.quarterly_financials
    (period_id,concept_id,dataset_mode,available_from,available_until);
CREATE INDEX expanded_fiscal_company_end_idx ON standardized.fiscal_periods(company_id,period_end);
CREATE INDEX expanded_metric_readiness_mode_idx ON analytics.expanded_metric_readiness(dataset_mode,metric_definition_id);
CREATE VIEW analytics.v_expanded_metric_cutoff AS
SELECT c.cik,c.ticker,c.company_name,c.sector,c.ticker_label_type,c.is_pilot,
       r.fiscal_year,r.fiscal_quarter,q.calendar_coverage_status,p.period_start,p.period_end,
       r.evaluation_date,r.dataset_mode,d.metric_code,d.category,d.metric_unit,
       d.enabled,r.status AS latest_status,r.historical_versions,r.available AS latest_available,
       r.cutoff_status,r.available_at_cutoff,m.metric_value,m.version_number,
       m.available_from,m.available_until,m.quality_status,m.quality_reasons,
       m.contains_provisional_inputs,m.contains_provisional_comparison_inputs
FROM analytics.expanded_metric_readiness r
JOIN reference.cohort_quarters q USING(company_id,fiscal_year,fiscal_quarter)
JOIN reference.companies c ON c.company_id=r.company_id
JOIN analytics.metric_definitions d ON d.metric_definition_id=r.metric_definition_id
LEFT JOIN standardized.fiscal_periods p ON p.period_id=q.period_id
LEFT JOIN analytics.financial_metric_versions m ON m.metric_value_id=r.cutoff_metric_value_id;
CREATE VIEW analytics.v_expanded_cohort_coverage AS
SELECT c.sector,c.cik,c.ticker,c.is_pilot,
 COUNT(*) AS intended_quarters,
 COUNT(*) FILTER(WHERE q.calendar_coverage_status='complete') AS complete_quarters,
 COUNT(*) FILTER(WHERE q.calendar_coverage_status='partial_calendar_not_integrated') AS partial_quarters,
 COUNT(*) FILTER(WHERE q.calendar_coverage_status='missing_complete_calendar') AS missing_quarters
FROM reference.cohort_quarters q JOIN reference.companies c USING(company_id)
GROUP BY c.sector,c.cik,c.ticker,c.is_pilot;
CREATE VIEW analytics.v_expanded_sector_metric_coverage AS
SELECT dataset_mode,sector,metric_code,category,metric_unit,enabled,
 COUNT(*) AS intended_combinations,
 COUNT(*) FILTER(WHERE calendar_coverage_status='complete') AS complete_calendar_combinations,
 COUNT(*) FILTER(WHERE latest_available) AS latest_available_combinations,
 COUNT(*) FILTER(WHERE available_at_cutoff) AS cutoff_available_combinations,
 COUNT(*) FILTER(WHERE available_at_cutoff AND quality_status='flagged') AS flagged_cutoff_combinations,
 COUNT(*) FILTER(WHERE available_at_cutoff AND contains_provisional_inputs) AS provisional_cutoff_combinations,
 ROUND(100.0*COUNT(*) FILTER(WHERE available_at_cutoff)/NULLIF(COUNT(*),0),2) AS cutoff_coverage_pct
FROM analytics.v_expanded_metric_cutoff
GROUP BY dataset_mode,sector,metric_code,category,metric_unit,enabled;
"""


def load_raw_expanded(cursor, snapshot, company_ids, needed):
    from src.preprocessing.flatten_facts import flatten_company
    cursor.execute("""CREATE TEMP TABLE stage_raw_facts(
        company_id bigint NOT NULL,accession_number text NOT NULL,form_type text NOT NULL,
        filing_date date NOT NULL,taxonomy text NOT NULL,xbrl_tag text NOT NULL,unit text NOT NULL,
        reported_value numeric NOT NULL,period_start date,period_end date NOT NULL,
        reported_fiscal_year integer,reported_fiscal_period text,frame text,source_record jsonb NOT NULL,
        source_record_hash text NOT NULL,source_file_hash text NOT NULL) ON COMMIT DROP""")
    total=0; filings=0
    for i,company in enumerate(snapshot.manifest,1):
        cik=company["cik"]
        require(company["status"]=="SUCCESS","Unavailable raw issuer in selected run.")
        records=flatten_company(company,raw_dir=snapshot.raw_dir)
        require(len(records)==int(company["raw_observations"]),"Raw manifest count differs.")
        def iter_rows():
            for r in records:
                require(r["cik"]==cik and r["source_file_hash"]==company["sha256"]
                        and sha256(r["source_record"].encode("utf-8")).hexdigest()==r["source_record_hash"],
                        "Raw observation identity/hash mismatch.")
                yield (company_ids[cik],r["accession_number"],r["form_type"],r["filing_date"],r["taxonomy"],
                       r["xbrl_tag"],r["unit"],decimal_value(r["reported_value"]),r["period_start"],r["period_end"],
                       r["reported_fiscal_year"],r["reported_fiscal_period"],r["frame"],r["source_record"],
                       r["source_record_hash"],r["source_file_hash"])
        cursor.execute("TRUNCATE stage_raw_facts")
        copy_rows(cursor,"stage_raw_facts",STAGE_COLUMNS,iter_rows())
        cursor.execute("ANALYZE stage_raw_facts")
        cursor.execute("""SELECT accession_number FROM stage_raw_facts GROUP BY accession_number
                          HAVING COUNT(DISTINCT (form_type,filing_date))>1 LIMIT 1""")
        require(cursor.fetchone() is None,"Conflicting filing metadata within issuer.")
        cursor.execute("""INSERT INTO raw.filings(company_id,accession_number,form_type,filing_date)
                          SELECT DISTINCT company_id,accession_number,form_type,filing_date FROM stage_raw_facts""")
        filings+=cursor.rowcount
        cursor.execute("""INSERT INTO raw.raw_financial_facts(
            filing_id,taxonomy,xbrl_tag,unit,reported_value,period_start,period_end,reported_fiscal_year,
            reported_fiscal_period,frame,source_record,source_record_hash,source_file_hash)
            SELECT f.filing_id,s.taxonomy,s.xbrl_tag,s.unit,s.reported_value,s.period_start,s.period_end,
                   s.reported_fiscal_year,s.reported_fiscal_period,s.frame,s.source_record,s.source_record_hash,s.source_file_hash
            FROM stage_raw_facts s JOIN raw.filings f ON f.company_id=s.company_id AND f.accession_number=s.accession_number""")
        require(cursor.rowcount==len(records),"Raw facts inserted count differs.")
        validate_raw_observations(cursor)
        total+=len(records)
        print(f"[{i}/{len(snapshot.manifest)}] {company['ticker']}: {len(records):,} facts reconciled",flush=True)
        del records
    # Load only keys referenced by primary OR comparison lineage, not 2M raw facts into RAM.
    cursor.execute("""CREATE TEMP TABLE needed_raw(cik text,accession_number text,taxonomy text,xbrl_tag text,
                      unit text,source_record_hash text,source_file_hash text) ON COMMIT DROP""")
    copy_rows(cursor,"needed_raw",",".join(SOURCE_KEYS),needed)
    cursor.execute("ANALYZE needed_raw")
    cursor.execute("""SELECT n.cik,n.accession_number,n.taxonomy,n.xbrl_tag,n.unit,n.source_record_hash,n.source_file_hash,
                           r.fact_id,r.reported_value,r.period_start,r.period_end,f.filing_date
                    FROM needed_raw n JOIN reference.companies c ON c.cik=n.cik
                    JOIN raw.filings f ON f.company_id=c.company_id AND f.accession_number=n.accession_number
                    JOIN raw.raw_financial_facts r ON r.filing_id=f.filing_id AND r.taxonomy=n.taxonomy
                     AND r.xbrl_tag=n.xbrl_tag AND r.unit=n.unit AND r.source_record_hash=n.source_record_hash
                     AND r.source_file_hash=n.source_file_hash""")
    raw_index={tuple(r[:7]):dict(fact_id=r[7],reported_value=r[8],period_start=r[9],period_end=r[10],filing_date=r[11]) for r in cursor}
    require(raw_index.keys()==needed,"Some financial or comparison lineage keys do not resolve.")
    print(f"Raw facts: {total:,} | SEC filings: {filings:,} | Required lineage facts: {len(raw_index):,}")
    return raw_index,total,filings


def insert_cohort_grid(cursor,registry,company_ids,periods,partial):
    result=[]
    for cik in registry:
        for year in range(2015,2026):
            for q in (1,2,3,4):
                k=(cik,year,q)
                period=periods.get(k)
                state="complete" if period is not None else "partial_calendar_not_integrated" if k in partial else "missing_complete_calendar"
                result.append((company_ids[cik],year,q,period["period_id"] if period else None,state))
    insert_rows(cursor,"reference.cohort_quarters","company_id,fiscal_year,fiscal_quarter,period_id,calendar_coverage_status",result)
    return len(result)


def validate_expanded_sql(cursor,metric_meta,audit_meta,quarter_meta,raw_count,filings):
    counts=validate_database(cursor)
    expected={"reference.companies":120,"raw.raw_financial_facts":raw_count,"raw.filings":filings,
              "standardized.fiscal_periods":metric_meta["complete_quarters"],"analytics.metric_definitions":26,
              "standardized.quarterly_financials":sum(c["financial_input_versions"] for c in metric_meta["mode_counts"].values()),
              "analytics.financial_metric_versions":sum(c["historical_metric_versions"] for c in metric_meta["mode_counts"].values()),
              "analytics.metric_readiness":sum(c["complete_calendar_combinations"] for c in metric_meta["mode_counts"].values())}
    require(all(counts[k]==v for k,v in expected.items()),"Database table counts differ from verified manifests.")
    cursor.execute("SELECT dataset_mode,COUNT(*) FROM standardized.quarterly_financials GROUP BY dataset_mode")
    require(dict(cursor.fetchall())=={m:metric_meta["mode_counts"][m]["financial_input_versions"] for m in MODES},
            "Financial evidence-mode counts differ from manifest.")
    cursor.execute("SELECT dataset_mode,COUNT(*) FROM analytics.financial_metric_versions GROUP BY dataset_mode")
    require(dict(cursor.fetchall())=={m:metric_meta["mode_counts"][m]["historical_metric_versions"] for m in MODES},
            "Metric version evidence-mode counts differ from manifest.")
    cursor.execute("SELECT COUNT(*) FROM reference.cohort_quarters")
    require(cursor.fetchone()[0]==metric_meta["expected_quarters"],"Full cohort quarter count mismatch.")
    cursor.execute("""SELECT dataset_mode,COUNT(*),COUNT(*) FILTER(WHERE available),
                            COUNT(*) FILTER(WHERE available_at_cutoff)
                       FROM analytics.expanded_metric_readiness GROUP BY dataset_mode""")
    for mode,n,latest,pit in cursor.fetchall():
        m=metric_meta["mode_counts"][mode]
        require((n,latest,pit)==(m["expected_metric_combinations"],m["latest_metric_observations"],m["available_at_cutoff"]),
                f"Full metric readiness count mismatch: {mode}")
    cursor.execute("""SELECT COUNT(*) FROM analytics.expanded_metric_readiness r
        JOIN reference.cohort_quarters q USING(company_id,fiscal_year,fiscal_quarter)
        LEFT JOIN standardized.fiscal_periods p ON p.period_id=q.period_id
        LEFT JOIN analytics.financial_metric_versions m ON m.metric_value_id=r.cutoff_metric_value_id
        WHERE (q.period_id IS NULL AND (r.evaluation_date IS NOT NULL OR r.available OR r.available_at_cutoff OR r.historical_versions<>0))
           OR (q.period_id IS NOT NULL AND r.evaluation_date IS DISTINCT FROM (p.period_end+90))
           OR (r.available_at_cutoff AND (m.period_id IS DISTINCT FROM q.period_id
                 OR m.metric_definition_id IS DISTINCT FROM r.metric_definition_id OR m.dataset_mode IS DISTINCT FROM r.dataset_mode
                 OR m.available_from > r.evaluation_date OR m.available_until < r.evaluation_date))""")
    require(cursor.fetchone()[0]==0,"Invalid full-grid cutoff selection.")
    # Independently reconstruct every active metric at the exact cutoff from database versions.
    cursor.execute("""SELECT COUNT(*) FROM analytics.expanded_metric_readiness r
        JOIN reference.cohort_quarters q USING(company_id,fiscal_year,fiscal_quarter)
        LEFT JOIN analytics.financial_metric_versions m ON m.period_id=q.period_id AND m.metric_definition_id=r.metric_definition_id
             AND m.dataset_mode=r.dataset_mode AND m.available_from<=r.evaluation_date
             AND (m.available_until IS NULL OR m.available_until>=r.evaluation_date)
        WHERE m.metric_value_id IS DISTINCT FROM r.cutoff_metric_value_id""")
    require(cursor.fetchone()[0]==0,"DB cutoff metric version differs from audited selection.")
    cursor.execute("""SELECT dataset_mode,COUNT(*) FROM analytics.v_quarterly_vulnerability_signals
                      GROUP BY dataset_mode ORDER BY dataset_mode""")
    rule_total=metric_meta["complete_quarters"]*13
    require(dict(cursor.fetchall())=={"strict":rule_total,"provisional":rule_total},"Vulnerability rule grid count mismatch.")
    cursor.execute("""SELECT dataset_mode,COUNT(*) FILTER(WHERE assessment_status IN ('triggered','not_triggered'))
                      FROM analytics.v_quarterly_vulnerability_signals GROUP BY dataset_mode""")
    require(dict(cursor.fetchall())=={m:audit_meta["mode_counts"][m]["assessable_screening_rules"] for m in MODES},
            "SQL screening assessability differs from Python audit.")
    cursor.execute("SELECT COUNT(*) FROM analytics.v_benchmark_targets")
    require(cursor.fetchone()[0]==metric_meta["complete_quarters"]*2*15,"Benchmark target count mismatch.")
    cursor.execute("SELECT COUNT(*) FROM analytics.v_reverse_stress_results")
    require(cursor.fetchone()[0]==metric_meta["complete_quarters"]*2*8,"Reverse stress count mismatch.")
    cursor.execute("SELECT COUNT(*) FROM analytics.v_forward_stress_results")
    require(cursor.fetchone()[0]==metric_meta["complete_quarters"]*2*60,"Forward stress count mismatch.")
    counts["reference.cohort_quarters"]=metric_meta["expected_quarters"]
    counts["analytics.expanded_metric_readiness"]=sum(c["expected_metric_combinations"] for c in metric_meta["mode_counts"].values())
    return counts


def validate_artifacts(args):
    from src.preprocessing.flatten_facts import load_expanded_snapshot,file_sha,require_hash
    from src.preprocessing.audit_expanded_mapping_coverage import load_calendar
    from src.preprocessing.audit_expanded_metric_quality import verify_inputs
    snapshot=load_expanded_snapshot(args.expanded_run)
    md=args.metric_dir.resolve()
    aq=args.audit_dir.resolve()
    cd,cal,partial,cm=load_calendar(args.calendar_dir,snapshot)
    mm=json.loads((md/"metric_manifest.json").read_text(encoding="utf-8"))
    am=json.loads((aq/"metric_quality_manifest.json").read_text(encoding="utf-8"))
    verify_inputs(PROJECT_ROOT,md,snapshot,cd,cm,mm)
    require(am["methodology"]=="expanded_metric_quality_audit_v1" and am["source_metric_manifest_sha256"]==file_sha(md/"metric_manifest.json")
            and am["source_snapshot_manifest_sha256"]==mm["source_snapshot_manifest_sha256"]
            and am["calendar_manifest_sha256"]==mm["calendar_manifest_sha256"]
            and am["quarterly_conversion_manifest_sha256"]==mm["quarterly_conversion_manifest_sha256"]
            and am["issuer_count"]==120 and am["complete_quarters"]==len(cal)
            and am["expected_quarters"]==5280 and am["screening_rules"]==13
            and all(am[k]==0 for k in ("missing_values_imputed","evidence_approvals","database_modifications","network_requests")),
            "Metric quality audit incompatible with selected run.")
    for name,h in am["output_sha256"].items():require_hash(aq/name,h,name)
    qd=Path(mm["quarterly_dir"])
    if not qd.is_absolute():qd=PROJECT_ROOT/qd
    require_hash(qd/"quarterly_conversion_manifest.json",mm["quarterly_conversion_manifest_sha256"],"quarterly conversion manifest")
    qm=json.loads((qd/"quarterly_conversion_manifest.json").read_text(encoding="utf-8"))
    for name,h in qm["output_sha256"].items():require_hash(qd/name,h,name)
    inputs=[(mode,qd/mode/"quarterly_financial_versions.csv") for mode in MODES]+[("provisional",md/"provisional"/"pilot_supplemental_debt_versions.csv")]
    require("provisional/pilot_supplemental_debt_versions.csv" in mm["output_sha256"],"Missing archived supplemental data checksum.")
    return snapshot,cal,partial,mm,am,qm,inputs


def load_dependencies():
    """Reuse the original pilot's tested database and exact lineage helpers."""
    global Json,insert_rows,ensure_empty_database,validate_raw_observations,validate_database
    global legacy_financial_format,resolve_financial_lineage
    from psycopg2.extras import Json
    from src.database.load_financial_data import (insert_rows,ensure_empty_database,validate_raw_observations,validate_database,
                                                   legacy_financial_format,resolve_financial_lineage)


def main():
    from dotenv import dotenv_values
    from src.preprocessing.flatten_facts import file_sha,require_hash
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run",type=Path,required=True)
    parser.add_argument("--calendar-dir",type=Path,required=True)
    parser.add_argument("--metric-dir",type=Path,required=True)
    parser.add_argument("--audit-dir",type=Path,required=True)
    parser.add_argument("--database",required=True)
    args=parser.parse_args()
    config=dotenv_values(PROJECT_ROOT/".env")
    name=validate_database_name(args.database,config["DB_NAME"])
    load_dependencies()
    print("="*70)
    print("FINLENS EXPANDED POSTGRESQL INTEGRATION")
    print("="*70)
    snapshot,cal,partial,mm,am,qm,inputs=validate_artifacts(args)
    audit_hash=file_sha(args.audit_dir/"metric_quality_manifest.json")
    metric_hash=file_sha(args.metric_dir/"metric_manifest.json")
    registry={r["cik"]:r for r in snapshot.registry}
    pilots=set(snapshot.pilot_manifest)
    calendar=[dict(r,fiscal_year=int(r["fiscal_year"]),fiscal_quarter=int(r["fiscal_quarter"]),
                   **{k:parse_date(r[k]) for k in ("period_start","period_end","fiscal_year_start","fiscal_year_end","boundary_available_from","annual_calendar_available_from")}) for r in cal]
    partial_keys={period_key(r) for r in partial}
    schema_dir=PROJECT_ROOT/"database"/"schema"
    migrations=[]
    for i in range(1,11):
        paths=list(schema_dir.glob(f"{i:03d}_*.sql"))
        require(len(paths)==1,f"Expected one original migration {i:03d}.")
        migrations.append(paths[0])
    print(f"Target database: {name} | Pilot database preserved: {config['DB_NAME']}")
    print("Resolving required raw fact lineage keys from validated quarterly datasets...",flush=True)
    needed=collect_needed_keys(inputs)
    conn=init_database(config,name,audit_hash,migrations[:7])
    try:
        with conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",("finlens_expanded_load:"+name,))
                ensure_empty_database(cursor)
                company_ids,concept_ids=load_reference_data(cursor,snapshot.registry)
                cursor.executemany("UPDATE reference.companies SET ticker_label_type=%s,is_pilot=%s WHERE company_id=%s",
                                   [(r["ticker_label_type"],r["cik"] in pilots,company_ids[r["cik"]]) for r in snapshot.registry])
                raw_index,raw_count,filings=load_raw_expanded(cursor,snapshot,company_ids,needed)
                require(raw_count==sum(int(r["raw_observations"]) for r in snapshot.manifest),"Raw count differs from expanded manifest.")
                periods=load_fiscal_calendar(cursor,company_ids,calendar)
                require(insert_cohort_grid(cursor,registry,company_ids,periods,partial_keys)==5280,"Cohort grid count mismatch.")
                financial_index=load_financial_versions(cursor,periods,concept_ids,raw_index,inputs)
                del raw_index,needed
                load_metrics(cursor,periods,financial_index,args.metric_dir,registry,company_ids)
                del financial_index
                print("Installing expanded coverage views and original analytical engines...",flush=True)
                cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
                cursor.execute(ANALYTICS_DDL)
                cursor.execute("ANALYZE")
                for path in migrations[7:]:
                    print(f"Applying {path.name}",flush=True)
                    cursor.execute(path.read_text(encoding="utf-8-sig"))
                counts=validate_expanded_sql(cursor,mm,am,qm,raw_count,filings)
                require_hash(args.audit_dir/"metric_quality_manifest.json",audit_hash,"audit manifest")
                require_hash(args.metric_dir/"metric_manifest.json",metric_hash,"metric manifest")
                for relative,h in mm["output_sha256"].items():
                    require_hash(args.metric_dir/relative,h,relative)
                qd=Path(mm["quarterly_dir"])
                if not qd.is_absolute():qd=PROJECT_ROOT/qd
                for relative,h in qm["output_sha256"].items():
                    require_hash(qd/relative,h,relative)
                receipt=dict(database=name,pilot_database_unchanged=True,source_run=str(snapshot.run_dir),
                             raw_observations=raw_count,filings=filings,table_counts=counts,
                             missing_values_imputed=0,evidence_approvals=0,analytical_views_installed=True)
                cursor.execute("INSERT INTO audit.expanded_load_receipt(singleton,source_audit_sha256,source_metric_sha256,receipt) VALUES(1,%s,%s,%s)",
                               (audit_hash,metric_hash,Json(receipt)))
                print("\nFIRST ANALYTICAL RESULT — SCREENING COVERAGE BY SECTOR")
                cursor.execute("""SELECT dataset_mode,sector,COUNT(*) FILTER(WHERE assessment_status IN ('triggered','not_triggered')) AS assessed,
                                         COUNT(*) FILTER(WHERE assessment_status='triggered') AS triggered,COUNT(*) AS complete_calendar_rules
                                    FROM analytics.v_quarterly_vulnerability_signals GROUP BY dataset_mode,sector ORDER BY dataset_mode,sector""")
                for row in cursor.fetchall():print(*row,sep=" | ")
        print("\nVALIDATION SUMMARY")
        print("Raw source reconciliation, financial reconstruction, metric lineage and cutoff selection: PASSED")
        print("Full 5,280-quarter readiness and SQL/Python screening reconciliation: PASSED")
        print("Original vulnerability, peer and stress views: INSTALLED")
        print("Pilot database modified: NO")
        print("Data transaction committed: YES")
        print(f"Database: {name}")
        print("Expanded PostgreSQL integration: COMPLETED")
    except BaseException:
        conn.rollback()
        print("Expanded load failed; data transaction rolled back. Dedicated schema may remain.",flush=True)
        raise
    finally:conn.close()


# The following functions are adapted from the user's validated pilot loader,
# with explicit expanded input paths rather than hardcoded pilot folders.
def load_reference_data(cursor, companies):
    print("\n[1/6] Loading reference data...")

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

def load_fiscal_calendar(cursor, company_ids, calendar):
    print("\n[3/6] Loading fiscal calendars...")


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

def load_financial_versions(cursor, periods, concept_ids, raw_index, inputs):
    print("\n[4/6] Loading historical financial versions...")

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
                context.prec = 100
                lineage = resolve_financial_lineage(
                    row, sources, raw_index, legacy=legacy
                )

            comparison = parse_array(row.get("comparison_lineage"))
            comparison_provisional = any(s.get("mapping_status") == "provisional_candidate" for s in comparison)
            if parse_bool(row.get("comparison_contains_provisional_inputs", str(comparison_provisional))) != comparison_provisional:
                raise ValueError("Comparison evidence flag mismatch.")
            if comparison:
                if row.get("comparison_difference") in (None, ""):
                    raise ValueError("Comparison lineage has no difference.")
                with localcontext() as context:
                    context.prec = 100
                    comparison_row = dict(row, standardized_value=str(decimal_value(row["standardized_value"]) - decimal_value(row["comparison_difference"])))
                    resolve_financial_lineage(comparison_row, comparison, raw_index, legacy=legacy)
            elif row.get("comparison_difference") not in (None, ""):
                raise ValueError("Comparison difference has no lineage.")
            if mode == "strict" and comparison_provisional:
                raise ValueError("Provisional comparison in strict dataset.")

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
                "comparison_contains_provisional_inputs": comparison_provisional,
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
                comparison_provisional,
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
        mapping_status, evidence_level, contains_provisional_inputs,
        contains_provisional_comparison_inputs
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
            "row": {k: row[k] for k in ("available_from", "available_until")},
            "value": prepared_row["value"],
            "provisional": prepared_row["provisional"],
            "comparison_provisional": parse_bool(row.get("comparison_contains_provisional_inputs", "False")),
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

def load_metric_definitions(cursor, path):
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

def load_metrics(cursor, periods, financial_index, metric_dir, registry, company_ids):
    print("\n[5/6] Loading calculated financial metrics...")

    definition_ids = load_metric_definitions(cursor, metric_dir / "provisional" / "metric_definitions.csv")
    metric_rows = []
    prepared = {}

    modes = {"strict": "strict", "provisional": "provisional"}

    counts = Counter()

    for mode, folder in modes.items():
        path = (
            metric_dir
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
                    financial["comparison_provisional"],
                ))

            provisional = any(link[2] for link in links)

            if provisional != parse_bool(row["contains_provisional_inputs"]):
                raise ValueError("Metric evidence label mismatch.")

            comparison_provisional = any(link[3] for link in links)
            if comparison_provisional != parse_bool(row["contains_provisional_comparison_inputs"]):
                raise ValueError("Metric comparison evidence mismatch.")
            if mode == "strict" and (provisional or comparison_provisional):
                raise ValueError("Strict metric has provisional evidence.")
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
                comparison_provisional,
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
        source_count, contains_provisional_comparison_inputs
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

    metric_ids = {}
    for returned_row in returned:
        metric_value_id = returned_row[0]
        key = tuple(returned_row[1:5])
        prepared_row = prepared[key]
        metric_ids[key] = metric_value_id

        if returned_row[5] != prepared_row["value"]:
            raise ValueError("Database metric precision mismatch.")

        for financial_id, input_name, _, _ in prepared_row["links"]:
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
    full_readiness = []
    for mode, folder in modes.items():
        for row in read_csv(metric_dir / folder / "metric_readiness.csv"):
            ck = period_key(row)
            period = periods.get(ck)
            state = row["calendar_coverage_status"]
            definition_id = definition_ids[row["metric_code"]]
            history_count = int(row["historical_versions"])
            available = parse_bool(row["available"])
            cutoff = parse_bool(row["available_at_cutoff"])
            cutoff_id = None
            if period is None:
                if state == "complete" or history_count or available or cutoff:
                    raise ValueError("Metric readiness outside validated calendar.")
            else:
                if state != "complete":
                    raise ValueError("Metric readiness calendar mismatch.")
                readiness_rows.append((period["period_id"], definition_id, mode, row["status"], history_count))
                if cutoff:
                    cutoff_id = metric_ids[(period["period_id"],definition_id,mode,int(row["cutoff_version_number"]))]
            full_readiness.append((company_ids[ck[0]],ck[1],ck[2],definition_id,mode,row["status"],
                history_count,available,parse_date(row["evaluation_date"]),cutoff,cutoff_id,row["cutoff_status"]))
    insert_rows(cursor,"analytics.metric_readiness",
                "period_id, metric_definition_id, dataset_mode, status, historical_versions",readiness_rows)
    insert_rows(cursor,"analytics.expanded_metric_readiness",
                "company_id, fiscal_year, fiscal_quarter, metric_definition_id, dataset_mode, status, historical_versions, available, evaluation_date, available_at_cutoff, cutoff_metric_value_id, cutoff_status",full_readiness)
    print(f"Metric versions: {dict(counts)}")
    print(f"Metric lineage links: {len(lineage_rows):,}")
    print(f"Full readiness combinations: {len(full_readiness):,}")
    return len(full_readiness)


if __name__ == "__main__":
    main()
