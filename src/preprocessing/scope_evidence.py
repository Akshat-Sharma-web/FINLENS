
import re

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from urllib.parse import urlparse

import pandas as pd

from src.preprocessing.flatten_facts import PROJECT_ROOT


EVIDENCE_PATH = (
    PROJECT_ROOT
    / "config"
    / "scope_verification_evidence.csv"
)

REQUIRED_COLUMNS = [
    "evidence_id",
    "cik",
    "concept_code",
    "taxonomy",
    "xbrl_tag",
    "period_start",
    "period_end",
    "accession_number",
    "source_record_hash",
    "evidence_filing_date",
    "evidence_url",
    "evidence_excerpt",
    "verification_status",
    "reviewed_at_utc",
    "review_notes",
]

KEY_COLUMNS = [
    "cik",
    "concept_code",
    "taxonomy",
    "xbrl_tag",
    "period_start",
    "period_end",
    "accession_number",
    "source_record_hash",
]


class EvidenceStatus(str, Enum):
    APPROVED = "approved"
    REJECTED = "rejected"
    NOT_FOUND = "not_found"
    NOT_YET_AVAILABLE = "not_yet_available"


@dataclass(frozen=True)
class EvidenceDecision:
    status: EvidenceStatus
    evidence_id: str | None
    reason: str

    @property
    def verified(self):
        return self.status == EvidenceStatus.APPROVED


class ScopeEvidenceRegistry:

    def __init__(self, path=EVIDENCE_PATH):
        evidence = pd.read_csv(
            path,
            dtype=str,
            keep_default_na=False,
        )

        self._validate(evidence)

        self.records = {
            tuple(row[column] for column in KEY_COLUMNS): row
            for row in evidence.to_dict("records")
        }

    @staticmethod
    def _validate(evidence):
        if list(evidence.columns) != REQUIRED_COLUMNS:
            raise ValueError("Invalid evidence registry columns.")

        required = [
            c for c in REQUIRED_COLUMNS
            if c != "period_start"
        ]

        if evidence[required].apply(
            lambda col: col.str.strip().eq("")
        ).any().any():
            raise ValueError("Empty required evidence field.")

        if evidence["evidence_id"].duplicated().any():
            raise ValueError("Duplicate evidence IDs.")

        if evidence.duplicated(KEY_COLUMNS).any():
            raise ValueError("Duplicate observation evidence.")

        for row in evidence.to_dict("records"):

            if not re.fullmatch(
                r"EV[0-9]{6}", row["evidence_id"]
            ):
                raise ValueError("Invalid evidence ID.")

            if not re.fullmatch(
                r"[0-9]{10}", row["cik"]
            ) or int(row["cik"]) == 0:
                raise ValueError("Invalid company CIK.")

            if not re.fullmatch(
                r"[0-9]{10}-[0-9]{2}-[0-9]{6}",
                row["accession_number"],
            ):
                raise ValueError("Invalid accession number.")

            if not re.fullmatch(
                r"[0-9a-f]{64}",
                row["source_record_hash"],
            ):
                raise ValueError("Invalid source record hash.")

            if row["verification_status"] not in {
                "approved", "rejected"
            }:
                raise ValueError("Invalid verification status.")

            end = date.fromisoformat(row["period_end"])

            filed = date.fromisoformat(
                row["evidence_filing_date"]
            )

            if row["period_start"]:
                start = date.fromisoformat(
                    row["period_start"]
                )

                if start > end:
                    raise ValueError("Invalid reporting period.")

            if filed < end:
                raise ValueError("Invalid evidence filing date.")

            reviewed = datetime.fromisoformat(
                row["reviewed_at_utc"]
            )

            if reviewed.utcoffset() is None:
                raise ValueError(
                    "Review timestamp must include timezone."
                )

            if reviewed.date() < filed:
                raise ValueError(
                    "Review predates evidence filing."
                )

            url = urlparse(row["evidence_url"])

            if (
                url.scheme != "https"
                or url.netloc not in {
                    "www.sec.gov", "sec.gov"
                }
            ):
                raise ValueError("Invalid SEC evidence URL.")

            expected_path = (
                "/Archives/edgar/data/"
                f"{int(row['cik'])}/"
                f"{row['accession_number'].replace('-', '')}/"
            )

            if not url.path.startswith(expected_path):
                raise ValueError(
                    "Evidence URL does not match filing."
                )

    def evaluate(
        self,
        concept_code,
        observation,
        *,
        as_of: date,
    ):
        start = observation["period_start"]

        key = (
            observation["cik"],
            concept_code,
            observation["taxonomy"],
            observation["xbrl_tag"],
            start.isoformat() if start else "",
            observation["period_end"].isoformat(),
            observation["accession_number"],
            observation["source_record_hash"],
        )

        row = self.records.get(key)

        if row is None:
            return EvidenceDecision(
                EvidenceStatus.NOT_FOUND,
                None,
                "No exact observation evidence found.",
            )

        evidence_id = row["evidence_id"]

        evidence_date = date.fromisoformat(
            row["evidence_filing_date"]
        )

        if (
            evidence_date != observation["filing_date"]
        ):
            raise ValueError(
                "Evidence and observation filing dates differ."
            )

        if evidence_date > as_of:
            return EvidenceDecision(
                EvidenceStatus.NOT_YET_AVAILABLE,
                evidence_id,
                "Evidence filing was unavailable at cutoff.",
            )

        if row["verification_status"] == "rejected":
            return EvidenceDecision(
                EvidenceStatus.REJECTED,
                evidence_id,
                row["review_notes"],
            )

        return EvidenceDecision(
            EvidenceStatus.APPROVED,
            evidence_id,
            row["review_notes"],
        )


def main():
    registry = ScopeEvidenceRegistry()

    observation = {
        "cik": "0000315189",
        "taxonomy": "us-gaap",
        "xbrl_tag": "Revenues",
        "period_start": date(2014, 11, 1),
        "period_end": date(2015, 1, 31),
        "filing_date": date(2015, 2, 26),
        "accession_number": "0001104659-15-014162",
        "source_record_hash": (
            "26924fc557aba852c3f3bd4c2bd9fbc249"
            "d17b46d54c5df8f889ba219fc6c8e6"
        ),
    }

    print("=" * 70)
    print("ACCOUNTING SCOPE EVIDENCE REGISTRY")
    print("=" * 70)

    approved = registry.evaluate(
        "revenue",
        observation,
        as_of=date(2015, 2, 26),
    )

    assert approved.verified
    assert approved.evidence_id == "EV000001"

    print("PASS | Exact observation evidence matched")

    early = registry.evaluate(
        "revenue",
        observation,
        as_of=date(2015, 2, 25),
    )

    assert early.status == (
        EvidenceStatus.NOT_YET_AVAILABLE
    )

    print("PASS | Historical availability enforced")

    modified = {
        **observation,
        "source_record_hash": "0" * 64,
    }

    unmatched = registry.evaluate(
        "revenue",
        modified,
        as_of=date(2015, 2, 26),
    )

    assert unmatched.status == EvidenceStatus.NOT_FOUND

    print("PASS | Different source observation blocked")

    wrong_company = {
        **observation,
        "cik": "0000320193",
    }

    unmatched = registry.evaluate(
        "revenue",
        wrong_company,
        as_of=date(2015, 2, 26),
    )

    assert not unmatched.verified

    print("PASS | Cross-company evidence reuse blocked")

    wrong_concept = registry.evaluate(
        "cost_of_revenue",
        observation,
        as_of=date(2015, 2, 26),
    )

    assert not wrong_concept.verified

    print("PASS | Cross-concept evidence reuse blocked")

    print("\nVALIDATION SUMMARY")
    print(f"Evidence records loaded: {len(registry.records)}")
    print(f"Matched evidence ID: {approved.evidence_id}")
    print(f"Verification status: {approved.status.value}")
    print("Scenarios passed: 5/5")
    print("Raw files modified: 0")
    print("Evidence registry modified: 0")
    print("Database records inserted: 0")
    print("\nScope evidence registry: PASSED")


if __name__ == "__main__":
    main()
