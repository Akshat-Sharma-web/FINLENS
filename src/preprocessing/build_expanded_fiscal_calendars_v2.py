"""FINLENS: construct evidence-led, isolated fiscal calendars for 120 issuers.

Run with --expanded-run and --raw-audit-dir (both completed snapshots).
No original pilot files or database records are changed. Complete fiscal
years use observed annual and cumulative quarterly boundaries, not guessed
calendar quarters. Partial-year evidence is separately retained for review.

Version 2 retains all completed version-1 calendars and attempts evidence-backed
recovery of extended first quarters.

New issuers' fiscal-year labels are inferred only from current-period annual
filing evidence, not comparative observations or a present-day ticker.
The six pilots reproduce the existing validated calendar methodology.
"""
import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from src.preprocessing.flatten_facts import (
    PROJECT_ROOT, load_expanded_snapshot, flatten_dataset, file_sha, require_hash,
)

ANCHOR_TAGS = {
    "Assets", "OperatingIncomeLoss", "NetIncomeLoss", "ProfitLoss",
    "NetCashProvidedByUsedInOperatingActivities",
}
ANNUAL_FORMS = {"10-K", "10-K/A"}
QUARTER_FORMS = {"10-Q", "10-Q/A"}
PERIODIC_FORMS = ANNUAL_FORMS | QUARTER_FORMS
SECTORS = ("Technology", "Retail", "Manufacturing")
YEARS = range(2015, 2026)
MAX_CURRENT_FILING_LAG_DAYS = 180
EXTENDED_FIRST_QUARTER_DAYS = {112, 119}
QUARTER_TYPES = {1: "quarter_duration", 2: "six_month_duration", 3: "nine_month_duration"}
PILOT_DIR = PROJECT_ROOT / "data" / "processed" / "fiscal_calendars"
OUT_ROOT = PROJECT_ROOT / "data" / "processed" / "fiscal_calendars_expanded"


def classify_duration(days):
    if 75 <= days <= 105:
        return "quarter_duration"
    if 165 <= days <= 200:
        return "six_month_duration"
    if 255 <= days <= 295:
        return "nine_month_duration"
    if 350 <= days <= 380:
        return "annual_duration"
    return "other_duration"


def classify_calendar(days):
    if days == 364:
        return "52_week"
    if days == 371:
        return "53_week"
    if days in (365, 366):
        return "calendar_length"
    return "irregular"


def day_count(start, end):
    return (end - start).days + 1


def eligible(observation):
    start, end, filed = observation["period_start"], observation["period_end"], observation["filing_date"]
    return (
        observation["taxonomy"] == "us-gaap"
        and observation["xbrl_tag"] in ANCHOR_TAGS
        and observation["unit"] == "USD"
        and observation["form_type"] in PERIODIC_FORMS
        and 2014 <= end.year <= 2026
        and start is not None and start <= end <= filed
    )


def summarize_group(company, key, rows, annual=False):
    start, end = key
    first = min(rows, key=lambda r: (r["filing_date"], r["accession_number"]))
    tags = sorted({r["xbrl_tag"] for r in rows})
    output = {
        "ticker": company["ticker"], "cik": company["cik"],
        "period_start": start, "period_end": end, "duration_days": day_count(start, end),
        "observation_count": len(rows), "distinct_tags": len(tags),
        "first_filing_date": first["filing_date"], "first_accession": first["accession_number"],
    }
    if annual:
        output.update(calendar_end_year=end.year, end_month=end.month,
                      end_weekday=end.strftime("%A"), anchor_tags=";".join(tags),
                      reported_fiscal_year=first["reported_fiscal_year"],
                      reported_fiscal_period=first["reported_fiscal_period"],
                      filing_lag_days=(first["filing_date"] - end).days)
    else:
        output["duration_type"] = classify_duration(output["duration_days"])
    return output


def valid_fy(value, end):
    # SEC Company Facts fy is filing-level metadata. It must be coupled with
    # current-period evidence before being used as a period year label.
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        year = int(value)
    except ValueError:
        return None
    return year if 2013 <= year <= 2027 and abs(year - end.year) <= 1 else None


def current_period_evidence(company, by_accession):
    """Use latest anchor end, coherent FY/FP, and a bounded filing lag.

    Comparative prior-year facts in the same accession cannot label their
    own period from the filing's FY metadata. Keep only ordinary 10-K/10-Q
    current-period periods supported by appropriate duration classes.
    """
    evidence = []
    for accn, observations in sorted(by_accession.items()):
        forms = {r["form_type"] for r in observations}
        dates = {r["filing_date"] for r in observations}
        if len(forms) != 1 or len(dates) != 1:
            continue
        form, filed = next(iter(forms)), next(iter(dates))
        latest_end = max(r["period_end"] for r in observations)
        if not 0 <= (filed - latest_end).days <= MAX_CURRENT_FILING_LAG_DAYS:
            continue
        latest = [r for r in observations if r["period_end"] == latest_end]
        labels = {(valid_fy(r["reported_fiscal_year"], latest_end),
                   str(r["reported_fiscal_period"]).upper())
                  for r in latest}
        if len(labels) != 1:
            continue
        fy, fp = next(iter(labels))
        if fy is None:
            continue
        if form in ANNUAL_FORMS and fp == "FY":
            q, kind = 4, "annual_duration"
        elif form in QUARTER_FORMS and fp in {"Q1", "Q2", "Q3"}:
            q = int(fp[1])
            kind = QUARTER_TYPES[q]
        else:
            continue
        groups = defaultdict(list)
        for r in latest:
            start = r["period_start"]
            duration = day_count(start, latest_end)
            if (classify_duration(duration) == kind
                    or (q == 1 and duration in EXTENDED_FIRST_QUARTER_DAYS)):
                groups[(start, latest_end)].append(r)
        for (start, end), rows in sorted(groups.items()):
            evidence.append({
                "ticker": company["ticker"], "cik": company["cik"],
                "fiscal_year": fy, "fiscal_quarter": q,
                "period_start": start, "period_end": end,
                "duration_type": ("extended_first_quarter" if q == 1
                                  and day_count(start, end) in EXTENDED_FIRST_QUARTER_DAYS else kind),
                "filing_date": filed, "accession": accn,
                "form_type": form, "anchor_observations": len(rows),
                "anchor_tags": ";".join(sorted({r["xbrl_tag"] for r in rows})),
            })
    return evidence


def discover_periods(company, observations):
    annual_groups, duration_groups, by_accession = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in observations:
        if not eligible(r):
            continue
        key = (r["period_start"], r["period_end"])
        duration_groups[key].append(r)
        by_accession[r["accession_number"]].append(r)
        if (r["form_type"] in ANNUAL_FORMS
                and classify_duration(day_count(*key)) == "annual_duration"):
            annual_groups[key].append(r)
    annual = [summarize_group(company, key, values, annual=True)
              for key, values in sorted(annual_groups.items())]
    periods = [summarize_group(company, key, values)
               for key, values in sorted(duration_groups.items())]
    return annual, periods, current_period_evidence(company, by_accession)


def select_annual(company, annual, evidence, pilot):
    """Preserve every annual candidate; withhold ambiguous year labels."""
    direct = defaultdict(list)
    for row in evidence:
        if row["fiscal_quarter"] == 4:
            direct[(row["period_start"], row["period_end"])].append(row)
    by_year = defaultdict(list)
    unresolved, alternatives, selected = [], [], []
    for original in annual:
        row = dict(original)
        row["calendar_type"] = classify_calendar(row["duration_days"])
        if pilot:
            # Exactly reproduce original validated pilot label convention.
            fy = row["period_end"].year - (1 if company["ticker"] == "TGT" else 0)
            row.update(fiscal_year=fy, fiscal_year_label_method="legacy_pilot_calendar",
                       fiscal_year_label_available_from=row["first_filing_date"],
                       fiscal_year_label_accession=row["first_accession"])
        else:
            matches = direct[(row["period_start"], row["period_end"])]
            labels = {r["fiscal_year"] for r in matches}
            if len(labels) != 1:
                row.update(fiscal_year="", fiscal_year_label_method="",
                           fiscal_year_label_available_from="", fiscal_year_label_accession="",
                           selection_status=("conflicting_current_annual_fiscal_year_labels"
                                             if labels else "no_current_annual_fiscal_year_label"),
                           candidate_fiscal_years=";".join(str(y) for y in sorted(labels)))
                unresolved.append(row)
                continue
            first = min(matches, key=lambda r: (r["filing_date"], r["accession"]))
            row.update(fiscal_year=first["fiscal_year"],
                       fiscal_year_label_method="current_annual_filing_metadata",
                       fiscal_year_label_available_from=first["filing_date"],
                       fiscal_year_label_accession=first["accession"])
        by_year[row["fiscal_year"]].append(row)

    for fy, group in sorted(by_year.items()):
        ordered = sorted(group, key=lambda r: (r["first_filing_date"],
                                                -r["distinct_tags"], -r["observation_count"],
                                                r["period_start"], r["period_end"]))
        first = ordered[0]
        same_day = sum(r["first_filing_date"] == first["first_filing_date"] for r in ordered)
        # On expansion, do not silently choose between materially different
        # annual windows given the same fiscal year label. Near-identical
        # later boundaries are retained as alternatives, as in the pilot.
        material_conflict = (not pilot and any(
            abs((r["period_start"]-first["period_start"]).days) > 7
            or abs((r["period_end"]-first["period_end"]).days) > 7
            for r in ordered[1:]))
        if same_day > 1 or material_conflict:
            for r in ordered:
                unresolved.append(dict(r, selection_status="ambiguous_annual_boundary"))
            continue
        selected.append(dict(first, candidate_count=len(ordered),
                             selection_method="earliest_observed_annual_disclosure",
                             calendar_status="provisional",
                             calendar_available_from=max(first["first_filing_date"],
                                                         first["fiscal_year_label_available_from"])))
        for r in ordered[1:]:
            alternatives.append(dict(r, selected_period_start=first["period_start"],
                                     selected_period_end=first["period_end"],
                                     selection_reason="later_observed_annual_boundary"))
    if len(annual) != len(selected)+len(alternatives)+len(unresolved):
        raise ValueError("Annual candidate reconciliation failed.")
    return selected, alternatives, unresolved


def find_boundary(periods, evidence, annual, quarter, pilot):
    start, end, fy = annual["period_start"], annual["period_end"], annual["fiscal_year"]
    candidates = [r for r in periods if r["period_start"] == start and r["period_end"] < end
                  and r["duration_type"] == QUARTER_TYPES[quarter]]
    ends = {r["period_end"] for r in candidates}
    if not ends:
        return None, "missing_boundary", candidates, None, None
    labeled = [r for r in evidence if r["fiscal_quarter"] == quarter
               and r["period_start"] == start and r["period_end"] in ends]
    direct = [r for r in labeled if r["fiscal_year"] == fy]
    if not pilot and any(r["fiscal_year"] != fy for r in labeled):
        return None, "conflicting_current_quarter_year_labels", candidates, None, None
    direct_ends = {r["period_end"] for r in direct}
    if not pilot and len(direct_ends) > 1:
        return None, "conflicting_current_quarter_boundaries", candidates, None, None
    if not pilot and len(direct_ends) == 1:
        chosen_end = next(iter(direct_ends))
    elif len(ends) == 1:
        chosen_end = next(iter(ends))
    else:
        return None, "ambiguous_boundary", candidates, None, None
    chosen = min((r for r in candidates if r["period_end"] == chosen_end),
                 key=lambda r: r["first_filing_date"])
    if pilot:
        return chosen, "identified", candidates, chosen["first_filing_date"], chosen["first_accession"]
    matching = [r for r in direct if r["period_end"] == chosen_end]
    if matching:
        first = min(matching, key=lambda r: (r["filing_date"], r["accession"]))
        date_available, accession = first["filing_date"], first["accession"]
    else:
        # Without contemporaneous quarter-label evidence, the annual FY
        # label only becomes available with its own dated annual filing.
        date_available, accession = annual["fiscal_year_label_available_from"], annual["fiscal_year_label_accession"]
    return chosen, "identified", candidates, max(chosen["first_filing_date"], date_available), accession


def construct_regular_year(annual, periods, evidence, pilot):
    ticker, cik, fy = annual["ticker"], annual["cik"], annual["fiscal_year"]
    start, end = annual["period_start"], annual["period_end"]
    boundaries, failures, alternatives = {}, [], []
    for q in (1, 2, 3):
        selected, status, candidates, available, label_accession = find_boundary(
            periods, evidence, annual, q, pilot)
        if selected is None:
            failures.append(dict(ticker=ticker, cik=cik, fiscal_year=fy, fiscal_quarter=q,
                                 status=status, candidate_count=len(candidates),
                                 candidate_ends=";".join(sorted({str(r["period_end"]) for r in candidates}))))
            continue
        boundaries[q] = dict(selected, available=available, label_accession=label_accession)
        for r in candidates:
            if r["period_end"] != selected["period_end"]:
                alternatives.append(dict(ticker=ticker, cik=cik, fiscal_year=fy, fiscal_quarter=q,
                                         candidate_end=r["period_end"], selected_end=selected["period_end"],
                                         candidate_first_filing_date=r["first_filing_date"],
                                         candidate_first_accession=r["first_accession"]))
    if failures:
        return [], failures, alternatives
    boundaries[4] = dict(period_end=end, first_filing_date=annual["first_filing_date"],
                         first_accession=annual["first_accession"],
                         available=(annual["first_filing_date"] if pilot else annual["calendar_available_from"]),
                         label_accession=annual["fiscal_year_label_accession"])
    rows = []
    quarter_start = start
    # Legacy pilot uses only current/previous boundary dates. New issuers
    # need dated quarter-label evidence or the confirmed annual label.
    for q in (1, 2, 3, 4):
        b = boundaries[q]
        quarter_end = b["period_end"]
        days = day_count(quarter_start, quarter_end)
        if not 75 <= days <= 105:
            failures.append(dict(ticker=ticker, cik=cik, fiscal_year=fy, fiscal_quarter=q,
                                 status="invalid_quarter_duration", candidate_count=1,
                                 candidate_ends=str(quarter_end)))
            return [], failures, alternatives
        available = b["available"]
        if q > 1:
            available = max(available, boundaries[q-1]["available"])
        standalone = any(r["period_start"] == quarter_start and r["period_end"] == quarter_end
                         and r["duration_type"] == "quarter_duration" for r in periods)
        rows.append(dict(
            ticker=ticker, cik=cik, fiscal_year=fy, fiscal_quarter=q,
            period_start=quarter_start, period_end=quarter_end,
            duration_days=days, fiscal_year_start=start, fiscal_year_end=end,
            cumulative_duration_days=day_count(start, quarter_end),
            boundary_source="annual_period" if q == 4 else QUARTER_TYPES[q],
            boundary_available_from=available,
            annual_calendar_available_from=(annual["first_filing_date"] if pilot
                                            else annual["calendar_available_from"]),
            standalone_boundary_confirmed=standalone,
            calendar_status="provisional",
            boundary_source_accession=b["first_accession"],
            fiscal_year_label_accession=b["label_accession"],
            calendar_method="legacy_pilot_calendar" if pilot else "expanded_evidence_calendar",
        ))
        quarter_start = quarter_end + timedelta(days=1)
    if rows[0]["period_start"] != start or rows[-1]["period_end"] != end:
        raise ValueError("Annual to quarter boundary reconciliation failed.")
    if sum(r["duration_days"] for r in rows) != day_count(start, end):
        raise ValueError("Annual to quarter duration reconciliation failed.")
    return rows, failures, alternatives


def construct_extended_first_quarter_year(annual, periods, evidence):
    """Recover only a full 52/53-week year with four observed boundaries.

    The annual start and end are unchanged. Every Q1-Q3 cumulative window
    must be independently labelled by a compatible current-period filing.
    No quarter boundary is extrapolated from expected week counts.
    """
    start, end, fy = annual["period_start"], annual["period_end"], annual["fiscal_year"]
    if annual["duration_days"] not in (364, 371):
        return None
    selected = {}
    for q in (1, 2, 3):
        labeled = [
            r for r in evidence
            if r["fiscal_quarter"] == q
            and r["period_start"] == start and start <= r["period_end"] < end
        ]
        if not labeled or any(r["fiscal_year"] != fy for r in labeled):
            return None
        ends = {r["period_end"] for r in labeled}
        if len(ends) != 1:
            return None
        boundary_end = next(iter(ends))
        duration = day_count(start, boundary_end)
        if q == 1:
            if duration not in EXTENDED_FIRST_QUARTER_DAYS:
                return None
        elif classify_duration(duration) != QUARTER_TYPES[q]:
            return None
        # Independently require the actual duration anchor in the inventory.
        matching = [r for r in periods
                    if r["period_start"] == start and r["period_end"] == boundary_end]
        if len(matching) != 1:
            return None
        # Any standard-length competing Q1 supported by a current filing
        # already causes len(ends) > 1 above; unlabeled windows are retained
        # in the existing inventory rather than treated as decisive evidence.
        first = min(labeled, key=lambda r: (r["filing_date"], r["accession"]))
        selected[q] = {
            "period_end": boundary_end,
            "available": max(first["filing_date"], matching[0]["first_filing_date"]),
            "first_accession": matching[0]["first_accession"],
            "label_accession": first["accession"],
        }
    selected[4] = {
        "period_end": end, "available": annual["calendar_available_from"],
        "first_accession": annual["first_accession"],
        "label_accession": annual["fiscal_year_label_accession"],
    }
    result = []
    quarter_start = start
    for q in (1, 2, 3, 4):
        boundary = selected[q]
        quarter_end = boundary["period_end"]
        days = day_count(quarter_start, quarter_end)
        if (q == 1 and days not in EXTENDED_FIRST_QUARTER_DAYS) or (
            q > 1 and not 75 <= days <= 105
        ):
            return None
        available = boundary["available"]
        if q > 1:
            available = max(available, selected[q-1]["available"])
        standalone = any(r["period_start"] == quarter_start and r["period_end"] == quarter_end
                         for r in periods)
        result.append(dict(
            ticker=annual["ticker"], cik=annual["cik"], fiscal_year=fy,
            fiscal_quarter=q, period_start=quarter_start, period_end=quarter_end,
            duration_days=days, fiscal_year_start=start, fiscal_year_end=end,
            cumulative_duration_days=day_count(start, quarter_end),
            boundary_source=("extended_first_quarter" if q == 1 else
                             "annual_period" if q == 4 else QUARTER_TYPES[q]),
            boundary_available_from=available,
            annual_calendar_available_from=annual["calendar_available_from"],
            standalone_boundary_confirmed=standalone, calendar_status="provisional",
            boundary_source_accession=boundary["first_accession"],
            fiscal_year_label_accession=boundary["label_accession"],
            calendar_method="extended_first_quarter_evidence",
        ))
        quarter_start = quarter_end + timedelta(days=1)
    if result[0]["period_start"] != start or result[-1]["period_end"] != end:
        raise ValueError("Recovered year boundary reconciliation failed.")
    if sum(r["duration_days"] for r in result) != annual["duration_days"]:
        raise ValueError("Recovered year duration reconciliation failed.")
    return result


def construct_full_year(annual, periods, evidence, pilot):
    # All successful version-1 calendars follow exactly the original path.
    regular_evidence = [r for r in evidence if r["duration_type"] != "extended_first_quarter"]
    rows, failures, alternatives = construct_regular_year(annual, periods, regular_evidence, pilot)
    if rows or pilot:
        return rows, failures, alternatives
    # Recovery is deliberately restricted to missing Q1, not conflicting
    # fiscal year labels or other ambiguity in the original selection.
    if not failures or any(
        failure["fiscal_quarter"] != 1 or failure["status"] != "missing_boundary"
        for failure in failures
    ):
        return rows, failures, alternatives
    recovered = construct_extended_first_quarter_year(annual, periods, evidence)
    if recovered is None:
        return rows, failures, alternatives
    return recovered, [], alternatives


def partial_quarters(company, evidence, complete_years, annual_by_year):
    """Audit partial-year Q1-Q3 evidence without promoting to full calendars."""
    result = []
    grouped = defaultdict(list)
    for r in evidence:
        if r["duration_type"] == "extended_first_quarter":
            continue
        if r["fiscal_year"] in YEARS and r["fiscal_year"] not in complete_years and r["fiscal_quarter"] < 4:
            grouped[(r["fiscal_year"], r["fiscal_quarter"])].append(r)
    for fy in sorted({k[0] for k in grouped}):
        cumulative = {}
        for q in (1, 2, 3):
            items = grouped[(fy, q)]
            windows = {(r["period_start"], r["period_end"]) for r in items}
            if len(windows) == 1:
                cumulative[q] = min(items, key=lambda r: (r["filing_date"], r["accession"]))
        for q in (1, 2, 3):
            if q not in cumulative or (q > 1 and q-1 not in cumulative):
                continue
            row = cumulative[q]
            previous = cumulative.get(q-1)
            if previous and previous["period_start"] != row["period_start"]:
                continue
            quarter_start = row["period_start"] if q == 1 else previous["period_end"]+timedelta(days=1)
            days = day_count(quarter_start, row["period_end"])
            if not 75 <= days <= 105:
                continue
            annual = annual_by_year.get(fy)
            if annual and (annual["period_start"] != row["period_start"]
                           or row["period_end"] >= annual["period_end"]):
                continue
            result.append(dict(ticker=company["ticker"], cik=company["cik"],
                               fiscal_year=fy, fiscal_quarter=q, period_start=quarter_start,
                               period_end=row["period_end"], duration_days=days,
                               fiscal_year_start=row["period_start"],
                               boundary_available_from=max(row["filing_date"], previous["filing_date"]) if previous else row["filing_date"],
                               current_accession=row["accession"],
                               previous_accession=previous["accession"] if previous else "",
                               status="partial_year_evidence_not_integrated"))
    return result


def calendar_discontinuities(selected):
    result = []
    ordered = sorted(selected, key=lambda r:r["fiscal_year"])
    for previous, current in zip(ordered, ordered[1:]):
        expected = previous["period_end"] + timedelta(days=1)
        difference = (current["period_start"] - expected).days
        if difference:
            result.append(dict(ticker=current["ticker"], cik=current["cik"],
                               previous_fiscal_year=previous["fiscal_year"],
                               current_fiscal_year=current["fiscal_year"],
                               previous_period_end=previous["period_end"],
                               expected_period_start=expected,
                               actual_period_start=current["period_start"],
                               difference_days=difference,
                               discontinuity_type="gap" if difference>0 else "overlap"))
    return result


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path, rows, fields=None):
    if fields is None:
        fields = list(dict.fromkeys(k for row in rows for k in row))
        if not fields:
            fields = ["ticker", "cik", "fiscal_year", "status"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def compare_pilot(old_path, generated, identity_fields, compare_fields, pilot_ciks):
    old = read_csv(old_path)
    current = [r for r in generated if r["cik"] in pilot_ciks]
    def keyed(rows):
        result = {tuple(str(r[k]) for k in identity_fields):
                  tuple(str(r[k]) for k in compare_fields) for r in rows}
        if len(result) != len(rows):
            raise ValueError(f"Duplicate pilot comparison keys: {old_path.name}")
        return result
    a, b = keyed(old), keyed(current)
    if a != b:
        different = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        raise ValueError(f"Pilot calendar mismatch in {old_path.name}, examples: {different[:8]}")
    return len(current)


def verify_raw_audit(snapshot, audit_dir):
    path = Path(audit_dir)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    meta = json.loads((path/"audit_manifest.json").read_text(encoding="utf-8"))
    if (meta["source_snapshot_manifest_sha256"] != file_sha(snapshot.run_dir/"snapshot_manifest.json")
            or meta["cohort_sha256"] != snapshot.metadata["cohort_sha256"]
            or meta["issuer_count"] != 120 or meta["pilot_record_reconciliations"] != 6
            or meta["record_parse_gate_passed"] is not True
            or meta["totals"]["parsed_observations"] != snapshot.metadata["raw_observations"]):
        raise ValueError("Expanded raw audit does not match the selected valid snapshot.")
    for filename, digest in meta["output_sha256"].items():
        require_hash(path/filename, digest, filename)
    return path


def load_baseline(path, snapshot, audit_dir):
    path = Path(path)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    meta = json.loads((path / "calendar_manifest.json").read_text(encoding="utf-8"))
    if (meta["methodology"] != "expanded_fiscal_calendar_v1"
            or meta["source_snapshot_manifest_sha256"] != file_sha(snapshot.run_dir / "snapshot_manifest.json")
            or meta["raw_audit_manifest_sha256"] != file_sha(audit_dir / "audit_manifest.json")
            or meta["pilot_quarters_reconciled"] != 264
            or meta["pilot_annual_reconciled"] != 66):
        raise ValueError("Baseline does not reference the same validated raw/audit snapshot.")
    for name, digest in meta["output_sha256"].items():
        require_hash(path / name, digest, name)
    quarters = read_csv(path / "quarterly_fiscal_calendar.csv")
    if len(quarters) != meta["generated_quarters"]:
        raise ValueError("Baseline quarter count mismatch.")
    return path, quarters


def verify_baseline_quarters(baseline, new_rows):
    keys = ("cik", "fiscal_year", "fiscal_quarter")
    old = {tuple(str(r[k]) for k in keys): r for r in baseline}
    new = {tuple(str(r[k]) for k in keys): r for r in new_rows}
    if len(old) != len(baseline) or len(new) != len(new_rows):
        raise ValueError("Duplicate baseline or recovered quarter keys.")
    for key, row in old.items():
        if key not in new or any(str(new[key].get(k, "")) != str(v) for k, v in row.items()):
            raise ValueError(f"Previously resolved quarter changed: {key}")
    added = [r for key, r in new.items() if key not in old]
    if any(r["calendar_method"] != "extended_first_quarter_evidence" for r in added):
        raise ValueError("Unexpected non-recovery quarter addition.")
    return added


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expanded-run", type=Path, required=True)
    parser.add_argument("--raw-audit-dir", type=Path, required=True)
    parser.add_argument("--baseline-calendar-dir", type=Path, required=True)
    args = parser.parse_args()
    snapshot = load_expanded_snapshot(args.expanded_run)
    audit_dir = verify_raw_audit(snapshot, args.raw_audit_dir)
    baseline_path, baseline = load_baseline(args.baseline_calendar_dir, snapshot, audit_dir)
    pilot_ciks = set(snapshot.pilot_manifest)
    original_annual = PILOT_DIR / "target_annual_calendar.csv"
    original_quarter = PILOT_DIR / "quarterly_fiscal_calendar.csv"
    pilot_hashes = {str(path): file_sha(path) for path in (original_annual, original_quarter)}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = OUT_ROOT / snapshot.raw_dir.name / stamp
    output.mkdir(parents=True, exist_ok=False)

    print("="*70)
    print("FINLENS EXPANDED FISCAL CALENDAR CONSTRUCTION")
    print("="*70)
    print("Raw audit and source snapshot reconciliation: PASSED")
    print("Expected research grid: 120 companies × 11 fiscal years × 4 quarters = 5,280")
    all_annual, all_periods, all_evidence = [], [], []
    selected_all, alternatives_all, unresolved_all = [], [], []
    target_all, quarters_all, quarter_failures, quarter_alts = [], [], [], []
    partial_all, discontinuities_all, coverage, year_grid = [], [], [], []
    for index, (company, records) in enumerate(flatten_dataset(args.expanded_run), 1):
        cik, ticker = company["cik"], company["ticker"]
        pilot = cik in pilot_ciks
        annual, periods, evidence = discover_periods(company, records)
        selected, alternatives, unresolved = select_annual(company, annual, evidence, pilot)
        all_annual.extend(annual); all_periods.extend(periods); all_evidence.extend(evidence)
        selected_all.extend(selected); alternatives_all.extend(alternatives); unresolved_all.extend(unresolved)
        discontinuities_all.extend(calendar_discontinuities(selected))
        target = [r for r in selected if r["fiscal_year"] in YEARS]
        target_all.extend(target)
        annual_by_year = {r["fiscal_year"]:r for r in target}
        complete = set()
        unresolved_years = set()
        quarter_count = 0
        for annual_row in target:
            quarters, failures, alts = construct_full_year(annual_row, periods, evidence, pilot)
            quarter_failures.extend(failures)
            quarter_alts.extend(alts)
            if quarters:
                quarters_all.extend(quarters)
                quarter_count += len(quarters)
                complete.add(annual_row["fiscal_year"])
            else:
                unresolved_years.add(annual_row["fiscal_year"])
        partial = partial_quarters(company, evidence, complete, annual_by_year)
        partial_all.extend(partial)
        partial_counts = Counter(r["fiscal_year"] for r in partial)
        ambiguous_years = {r["fiscal_year"] for r in unresolved if isinstance(r.get("fiscal_year"), int)}
        for fy in YEARS:
            status = ("complete_four_quarter_calendar" if fy in complete else
                      "unresolved_quarter_boundaries" if fy in unresolved_years else
                      "unresolved_annual_boundary" if fy in ambiguous_years else
                      "annual_candidate_or_label_missing")
            year_grid.append(dict(ticker=ticker, cik=cik, sector=company["sector"],
                                  fiscal_year=fy, status=status,
                                  complete_calendar_quarters=4 if fy in complete else 0,
                                  partial_quarter_candidates=partial_counts[fy]))
        coverage.append(dict(ticker=ticker,cik=cik,sector=company["sector"],pilot=pilot,
                             expected_fiscal_years=len(YEARS),selected_target_annual_years=len(target),
                             complete_fiscal_years=len(complete),unresolved_quarter_years=len(unresolved_years),
                             missing_annual_years=len(YEARS)-len(target),
                             generated_quarters=quarter_count,expected_quarters=len(YEARS)*4,
                             missing_complete_calendar_quarters=len(YEARS)*4-quarter_count,
                             partial_quarter_candidates=len(partial),
                             coverage_pct=round(100*quarter_count/(len(YEARS)*4),2)))
        print(f"[{index:3d}/120] {ticker:10s} | {company['sector']:13s} | "
              f"{len(target):2d}/11 annual | {quarter_count:2d}/44 quarters | "
              f"{len(partial):2d} partial candidates", flush=True)

    expected_annual = 120 * len(YEARS)
    expected_quarters = expected_annual * 4
    if len(coverage) != 120 or len(year_grid) != expected_annual:
        raise ValueError("Cohort-year grid reconciliation failed.")
    if len(all_annual) != len(selected_all)+len(alternatives_all)+len(unresolved_all):
        raise ValueError("Dataset annual candidate reconciliation failed.")
    quarter_keys = {(r["cik"],r["fiscal_year"],r["fiscal_quarter"]) for r in quarters_all}
    if len(quarter_keys) != len(quarters_all) or len(quarters_all) != sum(r["generated_quarters"] for r in coverage):
        raise ValueError("Fiscal quarter key/count reconciliation failed.")
    if any(r["boundary_available_from"] < r["period_end"] for r in quarters_all):
        raise ValueError("Quarter boundary available before period end.")
    if sum(r["complete_fiscal_years"] for r in coverage)*4 != len(quarters_all):
        raise ValueError("Complete-year/quarter reconciliation failed.")
    if any(r["complete_fiscal_years"] + r["unresolved_quarter_years"] + r["missing_annual_years"] != len(YEARS)
           for r in coverage):
        raise ValueError("Year availability reconciliation failed.")
    annual_count = compare_pilot(original_annual,target_all,("cik","fiscal_year"),
                                 ("period_start","period_end","duration_days","calendar_type",
                                  "first_filing_date","first_accession","calendar_available_from"),
                                 pilot_ciks)
    quarter_count = compare_pilot(original_quarter,quarters_all,("cik","fiscal_year","fiscal_quarter"),
                                  ("period_start","period_end","duration_days","fiscal_year_start","fiscal_year_end",
                                   "cumulative_duration_days","boundary_source","boundary_available_from",
                                   "annual_calendar_available_from","standalone_boundary_confirmed","calendar_status"),
                                  pilot_ciks)
    if annual_count != 66 or quarter_count != 264:
        raise ValueError("Legacy pilot calendar cardinality mismatch.")
    if any(file_sha(Path(path)) != digest for path,digest in pilot_hashes.items()):
        raise ValueError("Original pilot calendar files changed during expansion.")

    added = verify_baseline_quarters(baseline, quarters_all)
    write_csv(output / "recovered_extended_quarters.csv", added,
              list(quarters_all[0]) if quarters_all else None)
    for filename, rows in (
        ("annual_period_candidates.csv",all_annual),("duration_period_inventory.csv",all_periods),
        ("current_period_evidence.csv",all_evidence),("annual_fiscal_calendar.csv",selected_all),
        ("target_annual_calendar.csv",target_all),("alternative_annual_boundaries.csv",alternatives_all),
        ("unresolved_annual_calendars.csv",unresolved_all),("quarterly_fiscal_calendar.csv",quarters_all),
        ("unresolved_quarter_boundaries.csv",quarter_failures),("alternative_quarter_boundaries.csv",quarter_alts),
        ("partial_quarter_candidates.csv",partial_all),("calendar_discontinuities.csv",discontinuities_all),
        ("company_calendar_coverage.csv",coverage),("company_fiscal_year_grid.csv",year_grid),
    ):
        write_csv(output/filename,rows)
    sector_summary = []
    print("\nSECTOR CALENDAR COVERAGE")
    for sector in SECTORS:
        group = [r for r in coverage if r["sector"]==sector]
        if len(group)!=40:
            raise ValueError(f"Sector identity mismatch: {sector}")
        row=dict(sector=sector,companies=len(group),expected_fiscal_years=len(group)*len(YEARS),
                 selected_annual_years=sum(r["selected_target_annual_years"] for r in group),
                 complete_fiscal_years=sum(r["complete_fiscal_years"] for r in group),
                 generated_quarters=sum(r["generated_quarters"] for r in group),
                 expected_quarters=len(group)*len(YEARS)*4,
                 partial_quarter_candidates=sum(r["partial_quarter_candidates"] for r in group))
        row["coverage_pct"]=round(100*row["generated_quarters"]/row["expected_quarters"],2)
        sector_summary.append(row)
        print(f"{sector:13s} | {row['selected_annual_years']:4d}/440 annual | "
              f"{row['generated_quarters']:4d}/1760 quarters | {row['coverage_pct']:.2f}% | "
              f"{row['partial_quarter_candidates']} partial")
    write_csv(output/"sector_calendar_coverage.csv",sector_summary)
    year_status = Counter(r["status"] for r in year_grid)
    unresolved_reason = Counter(r["selection_status"] for r in unresolved_all)
    quarter_reason = Counter(r["status"] for r in quarter_failures)
    meta=dict(methodology="expanded_fiscal_calendar_v2",source_run=str(snapshot.run_dir),
              baseline_calendar_manifest_sha256=file_sha(baseline_path / "calendar_manifest.json"),
              baseline_quarters_preserved=len(baseline),extended_quarters_recovered=len(added),
              extended_first_quarter_days=sorted(EXTENDED_FIRST_QUARTER_DAYS),
              source_snapshot_manifest_sha256=file_sha(snapshot.run_dir/"snapshot_manifest.json"),
              raw_audit_manifest_sha256=file_sha(audit_dir/"audit_manifest.json"),
              pilot_calendar_sha256=pilot_hashes,issuer_count=120,
              expected_fiscal_years=expected_annual,expected_quarters=expected_quarters,
              selected_target_annual_years=len(target_all),generated_quarters=len(quarters_all),
              partial_quarter_candidates_not_integrated=len(partial_all),
              year_status_counts=dict(year_status),unresolved_annual_reasons=dict(unresolved_reason),
              unresolved_quarter_reasons=dict(quarter_reason),
              pilot_annual_reconciled=annual_count,pilot_quarters_reconciled=quarter_count,
              maximum_current_filing_lag_days=MAX_CURRENT_FILING_LAG_DAYS,
              calendar_provisional=True,financial_coverage_verified=False,
              output_sha256={p.name:file_sha(p) for p in sorted(output.glob("*.csv"))})
    (output/"calendar_manifest.json").write_text(json.dumps(meta,indent=2),encoding="utf-8")
    print("\nFISCAL YEAR STATUS")
    for status,n in sorted(year_status.items()):
        print(f"{status}: {n:,}")
    print("\nUNRESOLVED ANNUAL CANDIDATE REASONS")
    for reason,n in sorted(unresolved_reason.items()):
        print(f"{reason}: {n:,}")
    print("\nUNRESOLVED QUARTER BOUNDARY REASONS")
    for reason,n in sorted(quarter_reason.items()):
        print(f"{reason}: {n:,}")
    print("\nVALIDATION SUMMARY")
    print(f"Company fiscal-year grid: {len(year_grid):,}/{expected_annual:,}")
    print(f"Target annual periods selected: {len(target_all):,}/{expected_annual:,}")
    print(f"Complete fiscal calendar quarters: {len(quarters_all):,}/{expected_quarters:,}")
    print(f"Complete calendar coverage: {len(quarters_all)/expected_quarters*100:.2f}%")
    print(f"Partial quarter candidates (not integrated): {len(partial_all):,}")
    print(f"Previously resolved quarters preserved: {len(baseline):,}/{len(baseline):,}")
    print(f"Extended-first-quarter recovery: {len(added):,} quarters")
    for ticker, count in sorted(Counter(r["ticker"] for r in added).items()):
        print(f"  {ticker}: {count} recovered quarterly boundaries")
    print(f"Annual candidate reconciliation: PASSED ({len(all_annual):,})")
    print(f"Calendar discontinuities (preserved): {len(discontinuities_all):,}")
    print(f"Legacy pilot calendar reconciliation: {annual_count}/66 annual, {quarter_count}/264 quarterly")
    print("Fiscal-period uniqueness, annual-quarter continuity and date availability: PASSED")
    print("Financial metric coverage: NOT YET VERIFIED")
    print("Original pilot files / raw files / database records modified: 0")
    print(f"Output: {output}")
    print("Expanded fiscal calendar construction: COMPLETED")


if __name__ == "__main__":
    main()
