
import re
import json

from pathlib import Path
from hashlib import sha256
from collections import defaultdict
from zipfile import ZipFile

import pandas as pd

from defusedxml.ElementTree import fromstring

from src.ingestion.filing_archive import FilingArchiveClient
from src.ingestion.xbrl_package import XBRLPackage


PROJECT_ROOT = Path(__file__).resolve().parents[2]

WORKLIST_DIR = (
    PROJECT_ROOT
    / "reports/data_quality/mapping_verification"
)

INPUT_PATH = (
    WORKLIST_DIR
    / "batch_verification/full_observation_results.csv"
)

OUTPUT_DIR = WORKLIST_DIR / "presentation_scope"

LINK = "{http://www.xbrl.org/2003/linkbase}"
XLINK = "{http://www.w3.org/1999/xlink}"


EXPECTED_STATEMENTS = {
    "revenue": "income_statement",
    "cost_of_revenue": "income_statement",
    "interest_expense": "income_statement",
    "cash_and_equivalents": "balance_sheet",
    "short_term_investments": "balance_sheet",
    "accounts_receivable": "balance_sheet",
    "accounts_payable": "balance_sheet",
    "short_term_debt": "balance_sheet",
    "long_term_debt": "balance_sheet",
}


def classify_role(role):

    name = role.rstrip("/").rsplit("/", 1)[-1]

    normalized = re.sub(
        r"[^a-z0-9]", "", name.lower()
    )

    excluded = (
        "detail",
        "disclosure",
        "schedule",
        "parenthetical",
        "segment",
        "supplemental",
        "policy",
        "policies",
        "table",
        "note",
        "unauditedsupplementary",
    )

    if any(term in normalized for term in excluded):
        return "supplementary"

    if "cashflow" in normalized:
        return "cash_flow_statement"

    if any(
        term in normalized
        for term in (
            "balancesheet",
            "financialposition",
            "financialcondition",
        )
    ):
        return "balance_sheet"

    income_patterns = (
        "statementsofoperations",
        "statementofoperations",
        "statementsofincome",
        "statementofincome",
        "statementsofearnings",
        "statementofearnings",
        "incomestatement",
        "statementsofprofit",
        "statementofprofit",
        "resultsofoperations",
    )

    if any(
        term in normalized
        for term in income_patterns
    ):
        return "income_statement"

    return "other"


def parse_xml(content):

    return fromstring(
        content,
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )


def extract_presentation_index(
    client,
    cik,
    accession,
):

    package_path, metadata = (
        client.get_xbrl_package(
            cik, accession
        )
    )

    package_hash = metadata["sha256"]

    package = XBRLPackage(
        package_path,
        expected_sha256=package_hash,
    )

    with ZipFile(package_path) as archive:

        filenames = archive.namelist()

    candidates = sorted({
        name
        for name in filenames
        if name.lower().endswith(
            (".xml", ".xsd")
        )
    })

    presentation_documents = []

    index = defaultdict(list)

    for filename in candidates:

        content = package.read_document(
            filename
        )

        root = parse_xml(content)

        links = root.findall(
            f".//{LINK}presentationLink"
        )

        if not links:
            continue

        document_hash = sha256(
            content
        ).hexdigest()

        retrieval_type = (
            "embedded_schema"
            if filename.lower().endswith(".xsd")
            else "standalone_linkbase"
        )

        presentation_documents.append({
            "filename": filename,
            "sha256": document_hash,
            "retrieval_type": retrieval_type,
            "role_count": len(links),
        })

        for link in links:

            role = link.attrib.get(
                f"{XLINK}role", ""
            )

            statement_type = classify_role(role)

            locations = defaultdict(list)

            for loc in link.findall(
                f"{LINK}loc"
            ):

                label = loc.attrib.get(
                    f"{XLINK}label", ""
                )

                href = loc.attrib.get(
                    f"{XLINK}href", ""
                )

                fragment = href.rsplit(
                    "#", 1
                )[-1]

                locations[label].append(
                    fragment
                )

            for arc in link.findall(
                f"{LINK}presentationArc"
            ):

                if arc.attrib.get(
                    "use"
                ) == "prohibited":
                    continue

                parent_label = arc.attrib.get(
                    f"{XLINK}from", ""
                )

                child_label = arc.attrib.get(
                    f"{XLINK}to", ""
                )

                for child in locations.get(
                    child_label, []
                ):

                    if not child.startswith(
                        "us-gaap_"
                    ):
                        continue

                    tag = child.removeprefix(
                        "us-gaap_"
                    )

                    for parent in locations.get(
                        parent_label, [""]
                    ):

                        evidence = {
                            "role": role,
                            "statement_type": (
                                statement_type
                            ),
                            "parent": parent,
                            "order": arc.attrib.get(
                                "order", ""
                            ),
                            "preferred_label": (
                                arc.attrib.get(
                                    "preferredLabel",
                                    "",
                                )
                            ),
                            "document_filename": (
                                filename
                            ),
                            "document_sha256": (
                                document_hash
                            ),
                            "retrieval_type": (
                                retrieval_type
                            ),
                        }

                        if evidence not in index[tag]:

                            index[tag].append(
                                evidence
                            )

    if not presentation_documents:

        raise ValueError(
            "No presentation relationships found."
        )

    return {
        "documents": presentation_documents,
        "package_sha256": package_hash,
        "package_source_url": metadata["source_url"],
        "index": index,
    }


def assess_observation(row, presentation):

    result = dict(row)

    expected = EXPECTED_STATEMENTS.get(
        row["concept_code"], ""
    )

    entries = presentation["index"].get(
        row["xbrl_tag"], []
    )

    primary_candidates = [
        entry
        for entry in entries
        if entry["statement_type"] == expected
    ]

    documents = presentation["documents"]

    result.update({
        "expected_statement": expected,

        "presentation_filename": (
            ";".join(
                document["filename"]
                for document in documents
            )
        ),

        "presentation_sha256": (
            documents[0]["sha256"]
            if len(documents) == 1
            else ""
        ),

        "presentation_documents": json.dumps(
            documents
        ),

        "presentation_package_sha256": (
            presentation["package_sha256"]
        ),

        "presentation_package_source_url": (
            presentation["package_source_url"]
        ),

        "presentation_role_count": len({
            entry["role"]
            for entry in entries
        }),

        "primary_role_count": len({
            entry["role"]
            for entry in primary_candidates
        }),

        "presentation_evidence": json.dumps(
            entries
        ),

        "primary_statement_evidence": json.dumps(
            primary_candidates
        ),

        "semantic_verification_status": "pending",
    })

    if row["match_status"] != "exact_match":

        status = "technical_review_required"

    elif primary_candidates:

        status = "primary_statement_candidate"

    elif entries:

        status = "other_role_only"

    else:

        status = "presentation_tag_not_found"

    result["scope_status"] = status

    return result


def main():

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    observations = pd.read_csv(
        INPUT_PATH,
        dtype=str,
        keep_default_na=False,
    )

    results = []
    filing_results = []

    groups = observations.groupby(
        ["ticker", "cik", "accession_number"],
        sort=True,
    )

    print("=" * 70)
    print("UNIFIED PRESENTATION SCOPE EXTRACTION")
    print("=" * 70)

    print(f"Filings: {groups.ngroups}")
    print(f"Observations: {len(observations)}")

    with FilingArchiveClient() as client:

        for number, (key, rows) in enumerate(
            groups, start=1
        ):

            ticker, cik, accession = key

            try:

                presentation = (
                    extract_presentation_index(
                        client,
                        cik,
                        accession,
                    )
                )

                filing_observations = [
                    assess_observation(
                        row, presentation
                    )
                    for row in rows.to_dict(
                        "records"
                    )
                ]

                results.extend(
                    filing_observations
                )

                documents = presentation[
                    "documents"
                ]

                retrieval_types = sorted({
                    document["retrieval_type"]
                    for document in documents
                })

                filing_results.append({
                    "ticker": ticker,
                    "cik": cik,
                    "accession_number": accession,
                    "status": "completed",
                    "presentation_documents": (
                        len(documents)
                    ),
                    "retrieval_type": (
                        ";".join(retrieval_types)
                    ),
                    "presentation_roles": sum(
                        document["role_count"]
                        for document in documents
                    ),
                    "error": "",
                })

            except Exception as exc:

                filing_results.append({
                    "ticker": ticker,
                    "cik": cik,
                    "accession_number": accession,
                    "status": "failed",
                    "error": str(exc),
                })

                for row in rows.to_dict(
                    "records"
                ):

                    results.append({
                        **row,
                        "scope_status": (
                            "presentation_failed"
                        ),
                        "scope_error": str(exc),
                        "semantic_verification_status": (
                            "pending"
                        ),
                    })

                print(
                    f"FAILED: {ticker} | "
                    f"{accession} | {exc}"
                )

            if number % 25 == 0:

                print(
                    f"Processed {number}/"
                    f"{groups.ngroups} filings"
                )

        network_requests = client.network_requests
        cache_hits = client.cache_hits

    result_df = pd.DataFrame(results)

    filing_df = pd.DataFrame(filing_results)

    if len(result_df) != len(observations):

        raise ValueError(
            "Observation count mismatch."
        )

    if result_df["review_id"].duplicated().any():

        raise ValueError(
            "Duplicate review IDs."
        )

    concept_summary = pd.crosstab(
        result_df["concept_code"],
        result_df["scope_status"],
        margins=True,
    )

    company_summary = pd.crosstab(
        result_df["ticker"],
        result_df["scope_status"],
        margins=True,
    )

    result_df.to_csv(
        OUTPUT_DIR
        / "presentation_observation_results.csv",
        index=False,
    )

    filing_df.to_csv(
        OUTPUT_DIR
        / "presentation_filing_results.csv",
        index=False,
    )

    concept_summary.to_csv(
        OUTPUT_DIR
        / "presentation_concept_summary.csv"
    )

    company_summary.to_csv(
        OUTPUT_DIR
        / "presentation_company_summary.csv"
    )

    print("\nSCOPE STATUS SUMMARY")

    print(
        result_df["scope_status"]
        .value_counts()
        .to_string()
    )

    print("\nCONCEPT SUMMARY")
    print(concept_summary.to_string())

    print("\nCOMPANY SUMMARY")
    print(company_summary.to_string())

    print("\nFILING SUMMARY")

    print(
        filing_df["status"]
        .value_counts()
        .to_string()
    )

    print("\nPRESENTATION RETRIEVAL METHODS")

    if "retrieval_type" in filing_df.columns:

        print(
            filing_df["retrieval_type"]
            .value_counts()
            .to_string()
        )

    print("\nREPORTS GENERATED")

    for path in sorted(
        OUTPUT_DIR.glob("*.csv")
    ):
        print(path)

    print("\nVALIDATION SUMMARY")
    print("Observation count validation: PASSED")
    print("Review ID uniqueness: PASSED")
    print(f"Network requests: {network_requests}")
    print(f"Cache hits: {cache_hits}")
    print("Evidence approvals: 0")
    print("Database modifications: 0")

    completed = (
        filing_df["status"] == "completed"
    ).sum()

    print(
        f"\nCompleted filings: "
        f"{completed}/{len(filing_df)}"
    )

    print(
        "\nUnified presentation scope extraction: "
        + (
            "COMPLETED"
            if completed == len(filing_df)
            else "PARTIAL"
        )
    )


if __name__ == "__main__":
    main()
