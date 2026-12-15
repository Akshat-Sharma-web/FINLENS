# FINLENS - Research Methodology

Version: 1.0
Status: Initial research design

## 1. Research Objective

Investigate whether historical financial indicators can identify
emerging corporate financial vulnerabilities before significant
deterioration becomes evident through conventional profitability
analysis.

## 2. Research Questions

RQ1: Which financial indicators provide the strongest early warning
signals of corporate financial deterioration?

RQ2: Can earnings and cash flow divergence reveal vulnerabilities
that conventional profitability indicators overlook?

RQ3: Does sector-relative benchmarking improve the identification
of financially vulnerable companies?

RQ4: How much financial stress can a company withstand before
breaching predefined financial thresholds?

RQ5: Can statistical and machine learning models outperform
simple baselines in forecasting financial deterioration?

## 3. Research Scope

- Market: US-listed public companies
- Primary source: SEC EDGAR
- Historical period: 2015-2025
- Reporting frequency: Quarterly
- Target coverage: 100-150 companies
- Reporting currency: USD
- Initial sectors: Technology, Retail and Manufacturing

### Pilot Companies

| Company | Ticker | Sector |
|---|---|---|
| Apple | AAPL | Technology |
| Microsoft | MSFT | Technology |
| Walmart | WMT | Retail |
| Target | TGT | Retail |
| Caterpillar | CAT | Manufacturing |
| Deere & Company | DE | Manufacturing |

## 4. Data Collection

Primary financial statements:

- Income Statement
- Balance Sheet
- Cash Flow Statement

Data collection will use SEC EDGAR structured XBRL financial facts.

Each observation must retain its company identifier, fiscal period,
filing date, accession number, reporting unit and source taxonomy.

Original financial data must be preserved separately from
processed and standardized datasets.

## 5. Financial Indicators

### 5.1 Profitability

| Indicator | Formula |
|---|---|
| Gross Margin | Gross Profit / Revenue |
| Operating Margin | Operating Income / Revenue |
| Net Margin | Net Income / Revenue |
| Return on Assets | TTM Net Income / Average Assets |
| Return on Equity | TTM Net Income / Average Equity |

### 5.2 Liquidity

| Indicator | Formula |
|---|---|
| Current Ratio | Current Assets / Current Liabilities |
| Quick Ratio | (Cash + Short-Term Investments + Receivables) / Current Liabilities |
| Cash Ratio | (Cash + Cash Equivalents + Short-Term Investments) / Current Liabilities |
| Working Capital | Current Assets - Current Liabilities |

### 5.3 Solvency

| Indicator | Formula |
|---|---|
| Debt-to-Equity | Total Interest-Bearing Debt / Total Equity |
| Debt-to-Assets | Total Interest-Bearing Debt / Total Assets |
| Interest Coverage | TTM EBIT / TTM Interest Expense |
| Equity Ratio | Total Equity / Total Assets |

### 5.4 Cash Flow

| Indicator | Formula |
|---|---|
| Operating Cash Flow | Reported Operating Cash Flow |
| Free Cash Flow | Operating Cash Flow - Capital Expenditure |
| Cash Conversion Ratio | TTM Operating Cash Flow / TTM Net Income |
| OCF Margin | Operating Cash Flow / Revenue |
| FCF Margin | Free Cash Flow / Revenue |

### 5.5 Operational Efficiency

| Indicator | Formula |
|---|---|
| Asset Turnover | TTM Revenue / Average Total Assets |
| Inventory Turnover | TTM Cost of Goods Sold / Average Inventory |
| Receivables Turnover | TTM Revenue / Average Receivables |
| Cash Conversion Cycle | DIO + DSO - DPO |

Supporting calculations:

DIO = 365 / Inventory Turnover
DSO = 365 / Receivables Turnover
DPO = 365 x Average Accounts Payable / TTM Cost of Goods Sold

Revenue is used as a proxy when net credit sales are unavailable.
Cost of goods sold is used as a proxy when credit purchases are
unavailable.

### 5.6 Growth

| Indicator | Formula |
|---|---|
| Revenue Growth | (Current Revenue - Prior-Year Revenue) / Prior-Year Revenue |
| Net Income Growth | (Current Net Income - Prior-Year Net Income) / Prior-Year Net Income |
| OCF Growth | (Current OCF - Prior-Year OCF) / Prior-Year OCF |
| Asset Growth | (Current Assets Total - Prior-Year Assets Total) / Prior-Year Assets Total |

Growth comparisons use the equivalent fiscal quarter of the
previous year. Percentage growth is marked unavailable when
the prior-period denominator is zero or negative.

### 5.7 Financial Vulnerability

| Indicator | Formula |
|---|---|
| Accrual Ratio | (TTM Net Income - TTM OCF) / Average Total Assets |
| Altman Z-Score | Applicable sector-specific Altman model |
| Earnings-Cash Flow Divergence | (TTM Net Income - TTM OCF) / TTM Revenue |
| Working Capital Deterioration | Current Working Capital Ratio - Prior-Year Working Capital Ratio |

Working Capital Ratio = Working Capital / Total Assets

Negative working capital deterioration values indicate a decline
in working capital relative to total assets.

The original Altman Z-Score for publicly traded manufacturing
companies is:

Z = 1.2X1 + 1.4X2 + 3.3X3 + 0.6X4 + 1.0X5

X1 = Working Capital / Total Assets
X2 = Retained Earnings / Total Assets
X3 = TTM EBIT / Total Assets
X4 = Market Value of Equity / Total Liabilities
X5 = TTM Revenue / Total Assets

Alternative Altman models must be separately documented.
Market value of equity requires an additional reliable data source.
The score remains unavailable when required inputs are missing.

## 6. Calculation Standards

- TTM means trailing twelve months.
- TTM flow values use four consecutive standalone fiscal quarters.
- Average balance-sheet values use opening and closing balances
  for the relevant measurement period.
- Quarterly cash flow must be derived from cumulative year-to-date
  filings where necessary.
- Fourth-quarter flows may be derived from annual totals minus
  the first three quarters when the reporting basis is consistent.
- Balance-sheet values represent point-in-time observations.
- Capital expenditure is standardized as a positive cash outflow.
- Ratios with zero or invalid denominators are marked unavailable.
- Negative equity and negative earnings denominators are flagged
  where they make ratio interpretation misleading.
- Missing financial values must not automatically become zero.
- Ratios are stored as decimals and formatted appropriately
  in dashboards.
- Financial values must retain their original reporting units.
- No intermediate rounding during calculations.
- Fiscal periods must be aligned before comparisons.
- Original and restated financial facts must remain distinguishable.

## 7. Analytical Modules

### Module 1 - Financial Health Assessment

Calculate and interpret financial indicators across profitability,
liquidity, solvency, cash flow and operational efficiency.

### Module 2 - Hidden Financial Vulnerability Detection

Investigate:

- Earnings and cash flow divergence
- Declining cash generation
- Increasing debt burden
- Working capital deterioration
- Persistent negative free cash flow
- Unusual accrual patterns

These indicators are warning signals, not proof of fraud or
financial distress.

### Module 3 - Sector-Based Peer Benchmarking

Compare companies using:

- Sector medians
- Interquartile ranges
- Percentile rankings
- Robust standardized scores
- Historical sector-relative trends

Small peer groups and unavailable metrics must be flagged.

### Module 4 - Reverse Stress Testing

Evaluate hypothetical changes in:

- Revenue
- Operating margins
- Operating cash flow
- Interest expense
- Debt obligations

Estimate the magnitude of deterioration required to breach
defined financial thresholds.

Thresholds and scenario assumptions must be documented.
Threshold breaches do not automatically imply insolvency.

### Module 5 - Historical Early Warning Validation

Evaluate whether financial warning signals precede subsequently
observed deterioration.

Measure:

- Warning lead time
- Precision
- Recall
- False positive rate
- False negative rate
- F1-score

Financial deterioration must be defined independently of the
predictor variables before model development.

### Module 6 - Financial Deterioration Forecasting

Forecast financial indicators and estimate deterioration
probabilities over the next one to four fiscal quarters.

Candidate models:

- Naive and seasonal naive baselines
- Linear Regression
- Logistic Regression
- Random Forest
- Gradient Boosting

Regression evaluation:

- MAE
- RMSE
- R-squared

Classification evaluation:

- Precision
- Recall
- F1-score
- ROC-AUC
- PR-AUC
- Brier Score

Model interpretation:

- Permutation importance
- Feature contribution analysis where supported
- Prediction uncertainty and probability calibration

## 8. Validation Strategy

- Use chronological training, validation and testing periods.
- Use filing availability dates rather than only fiscal period dates.
- Prevent future financial information from entering historical features.
- Fit preprocessing transformations using training data only.
- Prevent overlapping forecast horizons from leaking target information.
- Compare all predictive models against appropriate baselines.
- Preserve a final untouched test period.
- Evaluate performance separately by sector and forecast horizon.
- Report unsuccessful models and negative findings transparently.

## 9. Data Quality Requirements

- Duplicate observation detection
- Missing value assessment
- Reporting unit consistency
- Fiscal period alignment
- XBRL taxonomy mapping validation
- Accounting identity reconciliation
- Filing amendment and restatement tracking
- Outlier detection without automatic deletion
- Source traceability

## 10. Research Limitations

- Survivorship bias in company selection
- Inconsistent XBRL reporting across companies
- Differences in fiscal calendars
- Missing or restated financial information
- Limited historical distress events
- Sector-specific accounting differences
- Potential macroeconomic and structural changes
- Market data availability for selected indicators
- Limited generalizability of the initial pilot

## 11. Expected Deliverables

- Reproducible financial data ingestion pipeline
- PostgreSQL financial analytics database
- Thirty documented financial indicators
- Six analytical modules
- Interactive Power BI dashboards
- Excel-based financial reports
- Historical validation and forecasting results
- Automated tests
- Final research report
- Technical documentation

## 12. Research Integrity

FINLENS must not fabricate financial observations, conceal
unsuccessful experiments or claim predictive effectiveness
without supporting evidence.

All analytical conclusions must be traceable to source data,
documented calculations and reproducible experiments.

FINLENS is an educational research project and does not
constitute financial or investment advice.
