# Expanded PostgreSQL integration

This package adds a new loader, ten safety/lineage tests, and five read-only exploratory SQL queries. It does not replace the original pilot loader, preprocessing scripts or database migrations.

## Setup and run

Extract the ZIP into the FINLENS project root (preserving directories). Activate the existing `finlens` Conda environment. Run:

```powershell
python -m pytest tests -q
python -m src.database.load_expanded_database `
  --database finlens_expanded `
  --expanded-run "data/raw/companyfacts_expanded/c9c631a23fd414d2/runs/20261220T085700466310Z" `
  --calendar-dir "data/processed/fiscal_calendars_expanded/c9c631a23fd414d2/20261222T041540290416Z" `
  --metric-dir "data/processed/financial_metrics_expanded/c9c631a23fd414d2/20261222T063159541611Z" `
  --audit-dir "reports/data_quality/expanded_metric_quality/c9c631a23fd414d2/20261223T052025807105Z"
```

The new database name must end in `_expanded` and must differ from the database configured in the existing .env. Leave .env unchanged. The loader uses the existing local PostgreSQL credential settings and the project's migrations 001–010. The PostgreSQL account needs permission to create the dedicated database, or an administrator can create an empty `finlens_expanded` database owned by that same user. No existing database contents are dropped or truncated. The only TRUNCATE statement clears a connection-local temporary staging table.

The data load is transactional, including installation and validation of analytical views. The loader creates the dedicated database and its schema before the data transaction, so on a failed load the empty database/schema may remain. Its marker permits retry of the exact same audited snapshot when all destination tables are still empty; it refuses foreign or populated targets. Do not delete the pilot database or edit the original migrations to resolve errors.

The run can take several minutes or longer: it stages and reconciles about 2.09 million SEC observations, loads historical financial and metric versions and their normalized lineage, and validates stress and screening results. Keep the terminal open. Disk usage depends on PostgreSQL indexes and WAL; allow substantial free disk space. If a failure occurs, capture the full error/output instead of attempting destructive cleanup.

## Expected checks

- 120 reference companies; 5,280 intended company quarters, 3,404 integrated calendar periods.
- 2,093,231 raw facts; 125,307 quarterly financial versions including pilot-only supplemental debt.
- 57,548 historical metric versions; 253,440 full intended metric readiness rows; 163,392 readiness rows for complete periods.
- 18,688 strict and 28,189 provisional metrics available at the 90-day cutoff.
- 10,756 strict and 17,802 provisional assessable screening rules, reconciled to the Python quality audit.
- Read-only analytical views installed for 13 screening rules, six domains, 15 benchmark metrics, eight stress scenarios.
- Existing pilot reconciliation and source manifests retained, no imputation or new approvals.

The existing pilot analytics views only operate on actual fiscal periods. The expanded cohort grid and `analytics.v_expanded_metric_cutoff` are separate full-denominator views. They deliberately do not invent period dates for missing calendar labels. `contains_provisional_inputs` and `contains_provisional_comparison_inputs` are distinct. Representative-sample recovery is retrospective and does not mean every source was individually approved or that the mapping decision was known at the cutoff. The exploratory index is not a predictive risk rating.

## First SQL analysis

Use pgAdmin or psql connected to `finlens_expanded` to run `research/sql/expanded_first_analysis.sql`. This query file is read-only and returns actual coverage, conditional screening incidence, index availability and stress assessability. Screened triggers are not distress predictions. The loader prints a sector-level screening summary automatically.

No live PostgreSQL server was available during package preparation. The Python tests exercise guards, exact numeric and NULL handling, lineage, and full-grid logic; the database-side constraints and end-to-end integration are verified on your local PostgreSQL instance.
