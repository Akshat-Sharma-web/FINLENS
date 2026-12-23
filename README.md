# FINLENS

**Corporate Financial Vulnerability & Early Warning Analytics**

FINLENS investigates whether financial warning signals observed in quarterly financial statements precede subsequent accounting deterioration. It combines an evidence-aware SEC filing pipeline, PostgreSQL financial analytics, matched-peer benchmarking, deterministic stress testing and historical research in an interactive Power BI report.

The project preserves missing evidence, historical revisions and company-specific fiscal periods rather than reducing financial health to a single unqualified score.

## Research scope

| Scope | Completed implementation |
|---|---|
| Universe | 120 selected U.S.-listed companies |
| Sectors | Technology, retail and manufacturing; 40 companies per sector |
| Financial history | FY2015–FY2025, quarterly |
| Historical research | FY2015–FY2024 signals matched to subsequent-year fiscal-quarter outcomes |
| Data source | SEC EDGAR Company Facts and archived XBRL filing evidence |
| Initial pilot | Apple, Microsoft, Walmart, Target, Caterpillar and Deere |
| Analysis | 26 metric definitions, 13 screening rules, 6 vulnerability domains, 15 benchmark metrics and 8 stress scenarios |

The expanded cohort is selected using historical listing evidence from 2014 filings and associated eligibility checks. It is not a complete census of U.S. listings or a survivorship-bias-free sample.

### Validated expanded snapshot

| Measure | Result |
|---|---:|
| SEC US-GAAP raw observations | 2,093,231 |
| Intended company-quarters | 5,280 |
| Complete fiscal periods | 3,404 |
| Fiscal-period coverage | 64.47% |
| Historical quarterly financial versions | 125,307 |
| Historical metric versions | 57,548 |

Raw observations include repeated disclosures and observations outside the target window. Historical financial and metric versions include revisions; these counts are not counts of unique financial statements.

## Power BI report

Open [FINLENS.pbix](dashboards/FINLENS.pbix) in Power BI Desktop. The saved report contains five analytical pages.

| Report page | Analysis |
|---|---|
| Executive Overview | Cohort coverage, evidence eligibility, sector-level rule coverage and historical analytical coverage |
| Company Financial Intelligence | Profitability, cash flow, liquidity, liabilities and historical vulnerability with logical missingness bounds |
| Sector & Peer Benchmarking | Company versus comparable-peer median, benchmark differences, peer counts and evidence quality |
| Financial Stress Testing | Baseline and stressed financial buffers, shock simulations, reverse breach thresholds and scenario assessment |
| Early-Warning Research | Historical outcome rates, signal groups, missingness bounds and full-study statistical robustness |

The report distinguishes strict and provisional evidence modes. A blank value can indicate unavailable evidence and should not be interpreted as zero. See the [reproduction guide](docs/REPRODUCIBILITY.md) before attempting to refresh local data connections.

A separate Streamlit dashboard provides evidence inspection and simulation views for the validated six-company pilot. The expanded Power BI report is the main presentation deliverable; expanded Streamlit functionality has not been independently validated.

## Analytical workflow

```mermaid
flowchart TD
    A[SEC Company Facts and filing archives] --> B[Raw observations and source lineage]
    B --> C[Fiscal calendars, accounting scope and evidence rules]
    C --> D[Strict and provisional historical financial versions]
    D --> E[Standalone quarterly values and financial metrics]
    E --> F[PostgreSQL analytical views]
    F --> G[Coverage and vulnerability screening]
    F --> H[Peer benchmarking]
    F --> I[Forward and reverse stress testing]
    F --> J[Historical early-warning research]
    G --> K[Power BI report]
    H --> K
    I --> K
    J --> K
```

1. **Ingestion and validation:** CIK-based company identification, source manifests, cached payloads, XBRL context and unit verification, accounting-scope checks and reconciliation.
2. **Financial standardisation:** actual fiscal dates, reported versus derived standalone-quarter flows, historical version intervals and source lineage.
3. **Evidence-aware analysis:** a uniform evaluation date of fiscal quarter-end plus 90 calendar days; selection of eligible financial versions at the cutoff.
4. **Screening:** fixed rules across profitability, liquidity, cash flow, leverage, earnings quality and efficiency. The domain index is withheld when coverage is insufficient.
5. **Benchmarking and stress testing:** dated, comparable peer metrics and transparent single-factor shock scenarios with explicit financial thresholds.
6. **Historical research:** matched fiscal-period outcomes, observed event rates, missingness sensitivity, within-company comparisons and company-cluster bootstrap intervals.

Strict mode uses eligible direct and specifically approved evidence. Provisional mode also admits rule-governed recoveries, with quality flags retained. These modes are not independent datasets and must not be pooled.

## Evidence availability

| Coverage measure | Strict | Provisional |
|---|---:|---:|
| Core metric coverage | 16.09% | 24.04% |
| Assessable screening-rule coverage | 24.31% | 40.23% |
| Index-eligible quarters | 0 | 739 |

Core coverage uses 5,280 intended quarters × 22 core metrics; screening coverage uses 3,404 complete periods × 13 rules. The observed vulnerability index requires at least eight assessable rules and four assessable domains, subject to the complete expected rule/domain grid.

These results quantify analytical evidence, not financial risk. Missing inputs remain unavailable; they are not imputed as zero.

## Historical early-warning research

Two retrospective studies compare explicitly defined warning and comparison groups. Future outcomes are paired to the same fiscal quarter one year later, subject to 330–400-day period separation and evidence availability.

- **Cash-flow warning:** negative free cash flow among initially operating-profitable observations; outcome is a subsequent negative operating margin.
- **Vulnerability index:** at least one-third of assessed domains triggered among observations with nonnegative baseline free cash flow; outcome is subsequent negative free cash flow. Insufficient index coverage results in a withheld classification.

### Results — provisional evidence mode

| Measure | Cash-flow warning | Vulnerability index |
|---|---:|---:|
| Observed warning event rate | 15.58% (12/77) | 18.18% (12/66) |
| Observed comparison event rate | 6.69% (22/329) | 16.29% (43/264) |
| Pooled difference | +8.90 pp | +1.89 pp |
| Company-cluster bootstrap 95% percentile interval | −0.11 to +20.51 pp | −12.73 to +17.09 pp |
| Companies with observed outcomes in both groups | 20 | 19 |
| Equal-weight within-company difference | +1.40 pp | −6.87 pp |

Bootstrap: 5,000 company-level resamples per available comparison, random seed 42. Intervals apply to the pooled difference, not the within-company estimate. Rates use known outcomes only.

The cash-flow warning group had higher observed subsequent operating-loss rates, but the contrast narrowed substantially within companies. Both pooled bootstrap intervals and the logical missing-outcome contrast bounds include zero. The vulnerability index did not establish reliable predictive separation. In strict mode, all index-study observations were withheld from warning/comparison classification.

**Conclusion:** the historical associations are exploratory. FINLENS is an auditable screening and research system, not a validated forecasting model, default-probability model or investment recommendation system.

## Technical implementation

| Layer | Tools |
|---|---|
| Ingestion and transformation | Python 3.12, Requests, pandas, NumPy, PyArrow, XBRL/XML parsing |
| Database | PostgreSQL, SQL, psycopg2; separated reference, raw, standardized, analytics and audit schemas |
| Analytics | SQL views, financial ratio calculations, empirical group comparison and cluster resampling |
| Business intelligence | Power BI Desktop, Power Query, dimensional model, DAX |
| Companion dashboard | Streamlit, Plotly (validated pilot) |
| Data interchange and testing | Parquet, CSV, pytest, Git |

## Repository structure

```text
FINLENS/
├── config/              # Company registry and evidence/mapping policies
├── data/                # Local raw, processed and exported snapshots
├── src/
│   ├── ingestion/       # SEC ingestion, cohort selection and XBRL evidence
│   ├── preprocessing/   # Fiscal alignment, versions, recovery and metrics
│   └── database/        # Database loading and dashboard exports
├── database/schema/     # SQL migrations 001–010 and analytical views
├── dashboard/           # Streamlit pilot interface
├── dashboards/          # Power BI report and theme
├── research/            # Methodology, research script, SQL and papers
├── reports/             # Research CSVs and curated publication evidence
│   ├── research/         # Historical study observations and robustness results
│   └── published/        # Selected cohort and data-quality summaries
├── docs/                # Technical and reproduction documentation
├── tests/               # Regression and validation tests
├── notebooks/           # Exploratory work
└── requirements.txt
```

## Published evidence

The public repository includes selected outputs from the audited expanded snapshot:

| File | Purpose |
|---|---|
| [Company cohort](reports/published/company_cohort.csv) | Historical issuer identifiers, sectors, listing evidence references and selection status for the 120-company cohort |
| [Metric coverage review](reports/published/metric_coverage_review.csv) | Metric availability by evidence mode and metric definition |
| [Metric missingness](reports/published/metric_missingness.csv) | Reasons and counts for unavailable metric observations |
| [Cohort coverage](reports/published/cohort_sector_company_year_coverage.csv) | Evidence coverage by cohort, sector, company and fiscal year |
| [Screening rule readiness](reports/published/screening_rule_input_readiness.csv) | Input eligibility for the screening rules |
| [Evidence-mode comparison](reports/published/core_mode_comparison.csv) | Transitions between strict and provisional availability for core metrics |
| [Early-warning observations](reports/research/early_warning_observations.csv) | Historical study observations, including withheld classifications and missing outcomes |
| [Early-warning robustness](reports/research/early_warning_robustness.csv) | Observed event rates, missingness bounds, within-company comparisons and bootstrap intervals |

Detailed intermediate data-quality audits, raw SEC caches and processed financial snapshots are retained locally and excluded from the public repository. The published summaries support inspection of the documented findings; they are not a complete substitute for the audited artifacts needed to rebuild the exact snapshot.

## Run and reproduce

**View the report:** open the saved PBIX in Power BI Desktop. Viewing its saved data does not require rerunning the pipeline.

**Reproduce the historical results:** use the compatible, populated `finlens_expanded` PostgreSQL database and the existing Python environment. From the project root:

```powershell
conda activate finlens
python -m pytest tests -q
python research/run_early_warning_research.py
```

The research script reads the database without modifying it, checks row uniqueness and cohort counts, and writes `reports/research/early_warning_observations.csv` and `reports/research/early_warning_robustness.csv`. Running it replaces these two CSV files; preserve the original exports if comparing runs.

For environment configuration, the exact audited database-loader command, upstream stages and Power BI refresh limitations, see [Reproducibility](docs/REPRODUCIBILITY.md) and [Expanded database integration](docs/expanded_database_integration.md). Reconstructing the exact reported snapshot requires retained source bytes, configuration, manifests and audited intermediate artifacts; a new SEC download is not guaranteed to recreate the same results. No clean-room installation from a public clone is claimed.

## Research deliverables

- [Executive research report](research/FINLENS_Executive_Research_Report.docx)
- [Research working paper](research/FINLENS_Research_Working_Paper.pdf)
- [Analytical methodology (pilot)](research/methodology.md)
- [Historical robustness analysis](research/run_early_warning_research.py)
- [Expanded database reconciliation queries](research/sql/expanded_first_analysis.sql)
- [SEC EDGAR API documentation](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)

**Regression status (23 December 2026):** 482 automated tests passed in 13.29 seconds using `python -m pytest tests -q`. The existing environment also passed `python -m pip check` with no broken requirements. The six-company pilot passed a functional Streamlit acceptance test. The expanded database was reconciled against the audited preprocessing outputs, and selected Power BI values were checked against database/DAX results. A clean-room rebuild and second-machine Power BI refresh have not been independently verified.

## Limitations

- Historical listing evidence is an eligibility proxy; selection and survivorship bias remain possible.
- Accounting scope, missing filings, retrospective recovery rules and fiscal-date alignment constrain comparability.
- The 90-day cutoff limits later-restatement leakage in retained data; it is not a reconstruction of contemporaneous investor information or research decisions.
- Screening thresholds are design conventions, not fitted or calibrated default probabilities. No out-of-sample forecasting or causal validation is claimed.
- Single-factor stress scenarios do not model correlated shocks, management responses or refinancing feedback.

FINLENS is an educational financial analytics and research project developed by **Akshat Sharma**. It is not financial or investment advice.
