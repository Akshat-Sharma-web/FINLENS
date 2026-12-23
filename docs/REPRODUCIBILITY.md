# FINLENS — Reproducibility guide

This guide describes the validated snapshot and the existing local workflow. It separates viewing the final report, reproducing the research from the loaded database, loading retained audited artifacts, and reconstructing the upstream data pipeline. It is not a claim that a fresh public clone contains every source or intermediate artifact.

## 1. Requirements and configuration

- Windows with Power BI Desktop for the PBIX report.
- Python 3.12 in the `finlens` Conda environment.
- Local PostgreSQL (the development environment used PostgreSQL 19).
- The repository's `requirements.txt`, configuration CSVs, SQL migrations and retained snapshot inputs.
- An SEC contact-bearing user agent for any new requests to EDGAR.

From the project root, use the existing environment if available:

```powershell
conda activate finlens
python --version
psql --version
pg_isready
python -m pytest tests -q
```

For a new environment, the declared dependency file can be installed as follows. A fresh-environment installation was not independently tested at this checkpoint; record exact installed versions when reproducing a snapshot.

```powershell
conda create -n finlens python=3.12 -y
conda activate finlens
python -m pip install -r requirements.txt
```

Do not recreate an existing working environment unnecessarily. The optional Streamlit pilot additionally requires `streamlit` and `plotly`, which are not in the supplied requirements file.

Create a local `.env` using the project's existing template and configuration. The relevant settings used by the recovered code are:

```dotenv
DB_HOST=localhost
DB_PORT=5432
DB_NAME=your_pilot_database
DB_USER=your_local_database_user
DB_PASSWORD=your_local_database_password
SEC_USER_AGENT=Your Name contact@example.com
SEC_REQUESTS_PER_SECOND=2
SEC_REQUEST_TIMEOUT=30
```

Replace placeholders locally. `DB_NAME` identifies the original pilot database, **not** the expanded target. The expanded loader receives a different database name explicitly and uses the existing connection settings. Never publish `.env`, real credentials or private connection details. Use the SEC contact settings only if retrieving new data.

## 2. Reproduce the reported research (existing database)

This is the shortest path to reproduce the working paper's empirical tables. It assumes that the compatible expanded database already exists and contains the audited snapshot.

First preserve the original research exports if you want to compare new results. Then run:

```powershell
conda activate finlens
python research/run_early_warning_research.py
```

The script uses `analytics.v_expanded_metric_cutoff` and `analytics.v_vulnerability_index` in `finlens_expanded`. It runs its query in a read-only database session, checks duplicate research keys and the study cohort counts, and performs a 5,000-replicate company-cluster bootstrap with seed 42. The 2.5th and 97.5th percentiles refer to the pooled group-rate contrast.

Expected output files:

| File | Contents |
|---|---|
| `reports/research/early_warning_observations.csv` | 3,011 study/mode observations including withheld classifications and missing outcomes |
| `reports/research/early_warning_robustness.csv` | Two available warning/comparison assessments, both provisional |

The script overwrites these CSVs. Strict-mode index rows are retained in the observations export as withheld, not classified as comparison rows.

Expected counts and selected results:

| Check | Expected |
|---|---:|
| Cash-flow observations | 455 |
| Vulnerability-index observations | 2,556 |
| Cash-flow known outcomes / events | 406 / 34 |
| Strict index observations / withheld | 1,278 / 1,278 |
| Provisional index observations / withheld | 1,278 / 920 |
| Cash-flow pooled difference | +8.90 pp |
| Index pooled difference | +1.89 pp |
| Cash-flow bootstrap bounds | −0.11, +20.51 pp |
| Index bootstrap bounds | −12.73, +17.09 pp |

Compare full-precision exports and check cohort/mode counts rather than relying on displayed rounding. Do not modify the code's validated count assertions to force a new snapshot to pass.

## 3. Load the retained expanded snapshot

The expanded loader is separate from the original pilot and loads a dedicated PostgreSQL database ending in `_expanded`. Preserve the pilot database, configuration and raw/processed source manifests. A PostgreSQL login with permission to create the new database, or an empty dedicated target owned by that login, is required.

The audited loader command from the original integration documentation is:

```powershell
python -m src.database.load_expanded_database `
  --database finlens_expanded `
  --expanded-run "data/raw/companyfacts_expanded/c9c631a23fd414d2/runs/20261220T085700466310Z" `
  --calendar-dir "data/processed/fiscal_calendars_expanded/c9c631a23fd414d2/20261222T041540290416Z" `
  --metric-dir "data/processed/financial_metrics_expanded/c9c631a23fd414d2/20261222T063159541611Z" `
  --audit-dir "reports/data_quality/expanded_metric_quality/c9c631a23fd414d2/20261223T052025807105Z"
```

Use this command only if the exact audited directories and their required supporting artifacts exist and the target is new or permitted by the loader's safety checks. **Do not rerun it against an already populated target.** Substitute only a distinct dedicated name ending in `_expanded` for a new reproduction database. The recovered research script is configured for `finlens_expanded`; if a separate reproduction name is used, run the analysis against that database in a separately reviewed copy of the script.

The loader executes the schema migrations, verifies the selected manifests and reconciles counts. See [expanded_database_integration.md](expanded_database_integration.md) for database safety behavior, permissions, reconciliation checks and the retained snapshot paths.

From psql or pgAdmin connected to the expanded database, execute the read-only reconciliation queries:

```powershell
psql -d finlens_expanded -f research/sql/expanded_first_analysis.sql
```

Use your configured host, port and database user if they differ from psql defaults. Enter credentials locally rather than embedding passwords in commands. The expanded inventory should match 120 companies, 5,280 intended quarters, 3,404 complete periods, 2,093,231 raw facts, 125,307 historical financial versions and 57,548 historical metric versions.

Availability differs by metric inventory. In the loader's wider readiness grid, there are 18,688 strict and 28,189 provisional available metrics at the cutoff; the report's core-only coverage instead uses 18,688 and 27,923 against 116,160 intended core measures. The two denominators/inventories are not interchangeable.

## 4. Reconstruct upstream artifacts when needed

Prefer restoring the retained snapshot rather than downloading again. The source is versioned and retrospective. The expanded downloader requires the original six-company pilot registry and cached raw facts with their download manifest; it copies those pilot bytes into the expanded snapshot and validates their identity. Preserve the pilot's audited inputs and configuration as well as the expanded run. Reconstructing the entire original pipeline from live SEC data alone is not a verified exact reproduction.

The following is the actual dependency order for the expanded source modules. Run each module from the project root using `python -m <module>`. For flags requiring directories, use the **specific successfully completed artifact directory printed by the preceding stage**, not an arbitrary latest directory. Preserve all referenced manifests and do not mix runs. The complete scripts contain additional guard and audit logic.

| Stage | Module | Required inputs or flags |
|---|---|---|
| Historical candidate frame | `src.ingestion.inspect_historical_universe` | Optional `--archive` for retained 2014 Q4 SEC archive |
| Historical listing evidence | `src.ingestion.verify_historical_listings` | `--universe-dir` for completed candidate report |
| Select cohort | `src.ingestion.build_company_cohort` | `--pilot-dir` for listing-pilot report |
| Download expanded facts | `src.ingestion.download_expanded_facts` | `--cohort-dir` for selected cohort; retained pilot cache |
| Audit raw extraction | `src.preprocessing.flatten_facts` | `--expanded-run` |
| Baseline fiscal calendars | `src.preprocessing.build_expanded_fiscal_calendars` | `--expanded-run --raw-audit-dir` |
| Revised fiscal calendars | `src.preprocessing.build_expanded_fiscal_calendars_v2` | `--expanded-run --raw-audit-dir --baseline-calendar-dir` |
| Audit mapping coverage | `src.preprocessing.audit_expanded_mapping_coverage` | `--expanded-run --calendar-dir` |
| Baseline financial versions | `src.preprocessing.generate_expanded_financial_versions` | `--expanded-run --calendar-dir --mapping-audit-dir` |
| Filing worklist | `src.preprocessing.build_expanded_verification_worklist` | `--expanded-run --calendar-dir --version-dir` |
| Verify representative filings | `src.preprocessing.verify_expanded_filing_samples` | Same run/calendar/version; `--worklist-dir`, review `--pilot` and completed batch results before full verification |
| Build reviewed recovery rules | `src.preprocessing.build_expanded_recovery_rules` | `--worklist-dir` with completed verification evidence |
| Recover financial versions | `src.preprocessing.generate_recovered_financial_versions` | `--expanded-run --calendar-dir --baseline-version-dir --semantic-rule-dir` |
| Align historical versions | `src.preprocessing.align_expanded_financial_periods` | `--expanded-run --calendar-dir --version-dir` (recovered versions) |
| Convert to standalone quarterly values | `src.preprocessing.convert_expanded_quarterly_financials` | `--expanded-run --calendar-dir --alignment-dir` |
| Calculate financial metrics | `src.preprocessing.calculate_expanded_financial_metrics` | `--expanded-run --calendar-dir --quarterly-dir` |
| Audit metric quality | `src.preprocessing.audit_expanded_metric_quality` | `--expanded-run --calendar-dir --metric-dir` |
| Load and reconcile | `src.database.load_expanded_database` | `--expanded-run --calendar-dir --metric-dir --audit-dir --database` |

Here is an example of one upstream transition, with the validated source location and a placeholder for a verified audit directory:

```powershell
$run = "data/raw/companyfacts_expanded/c9c631a23fd414d2/runs/20261220T085700466310Z"
python -m src.preprocessing.flatten_facts --expanded-run "$run"
# Assign the exact successful audit output directory printed above before proceeding.
$audit = "REPLACE_WITH_COMPLETED_RAW_AUDIT_DIRECTORY"
python -m src.preprocessing.build_expanded_fiscal_calendars --expanded-run "$run" --raw-audit-dir "$audit"
```

This list describes the existing script interfaces and sequencing; it is not an automated clean-room setup script. The source, audit and mapping evidence may require review. Revalidate any changed snapshot and report revised counts rather than treating the original numbers as targets to manufacture.

## 5. Dashboard use and refresh

### Power BI Desktop — expanded analytical report

1. Open `dashboards/FINLENS.pbix`.
2. Review the five report pages and select strict or provisional mode as appropriate. The saved report can be inspected using its saved model without rebuilding the data pipeline.
3. To refresh, inspect the existing Power Query sources and Data source settings in Power BI Desktop. Repoint the relevant local database/CSV sources to the equivalent reproduced sources on your own machine and supply local credentials. Preserve the query logic, relationships, fiscal keys and evidence-mode filters.
4. Check the Executive Overview against the expanded inventory, and the Early-Warning Research page against the regenerated CSVs. The press of Refresh alone is not a validation test.

The report's actual Power Query connection definitions have not been exported and independently inspected for this guide; machine-specific paths or credentials may require adjustment. A refresh on a second machine has not been verified. The PBIX and theme are separate from the PostgreSQL database and CSV files.

### Optional Streamlit companion — six-company pilot

The pilot's verified export script uses the database identified by `DB_NAME` in the local `.env`. The pilot has its own manifest and validation expectations.

```powershell
python -m src.database.export_dashboard_data
python -m streamlit run dashboard/finlens_dashboard.py
```

The pilot interface reads the verified export bundle under `data/exports` (or the configured `EXPORT_DATA_DIR`). Do not change the pilot configuration to point to the expanded database in an attempt to reuse the pilot exporter. The expanded Streamlit export has not been validated.

## 6. Preservation and publication checklist

For reproducible research, retain:

- Exact SEC source snapshots and their manifests, including pilot bytes; cohort audit and selected registry.
- Fiscal calendars, mapping/verification receipts, rule configuration, financial versions, snapshots, metric-quality reports and manifests.
- The SQL migrations, source code, research script and recorded dependency versions.
- The final research CSVs, working paper, executive report and saved Power BI file.
- A dated test and database reconciliation log.

Before sharing a repository, inspect the actual staged files and git diff. Exclude `.env`, passwords, private contact details, local PostgreSQL dumps containing credentials, unnecessary raw caches, temporary files and any unreviewed report connection metadata. Large local raw/derived snapshots may need separate documented distribution rather than public Git storage. Record which reproducibility inputs are retained locally versus included in the repository.

No independently executed clean-room build or second-machine Power BI refresh has been completed. The confirmed empirical results refer to the audited local December 2026 snapshot, not to a continuously updated dataset.
