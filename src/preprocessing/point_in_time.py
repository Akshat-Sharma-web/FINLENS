
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum


class SelectionMode(str, Enum):

    ORIGINAL = "original"
    LATEST = "latest"
    AS_OF = "as_of"


class SelectionStatus(str, Enum):

    SELECTED = "selected"
    NO_OBSERVATIONS = "no_observations"
    NOT_YET_AVAILABLE = "not_yet_available"
    AMBIGUOUS = "ambiguous"
    INCOMPATIBLE_GROUP = "incompatible_group"


@dataclass(frozen=True)
class SelectionResult:

    status: SelectionStatus
    observation: dict | None
    equivalent_observations: tuple
    reason: str


class PointInTimeSelector:

    GROUP_FIELDS = (
        "cik",
        "concept_code",
        "unit",
        "period_start",
        "period_end",
    )

    REQUIRED_FIELDS = (
        *GROUP_FIELDS,
        "filing_date",
        "accession_number",
        "mapping_priority",
        "standardized_candidate_value",
        "source_record_hash",
        "source_file_hash",
    )

    @classmethod
    def group_key(cls, observation):

        return tuple(
            observation[field]
            for field in cls.GROUP_FIELDS
        )

    @classmethod
    def validate_observation(cls, observation):

        missing = [
            field
            for field in cls.REQUIRED_FIELDS
            if field not in observation
        ]

        if missing:
            raise ValueError(
                f"Missing required fields: {missing}"
            )

        value = observation[
            "standardized_candidate_value"
        ]

        if (
            not isinstance(value, Decimal)
            or not value.is_finite()
        ):
            raise ValueError(
                "Candidate value must be a finite Decimal."
            )

        start = observation["period_start"]
        end = observation["period_end"]
        filed = observation["filing_date"]

        if type(end) is not date:
            raise ValueError(
                "Invalid reporting period end."
            )

        if type(filed) is not date:
            raise ValueError(
                "Invalid filing date."
            )

        if start is not None:

            if type(start) is not date:
                raise ValueError(
                    "Invalid reporting period start."
                )

            if start > end:
                raise ValueError(
                    "Reporting period start exceeds end."
                )

        if filed < end:
            raise ValueError(
                "Filing date precedes reporting period end."
            )

        priority = observation["mapping_priority"]

        if type(priority) is not int or priority < 1:
            raise ValueError(
                "Invalid mapping priority."
            )

    def select(
        self,
        observations,
        *,
        mode=SelectionMode.LATEST,
        as_of=None,
    ):

        mode = SelectionMode(mode)

        if mode == SelectionMode.AS_OF:

            if type(as_of) is not date:
                raise ValueError(
                    "AS_OF mode requires a valid date."
                )

        elif as_of is not None:

            raise ValueError(
                "as_of is only permitted in AS_OF mode."
            )

        observations = tuple(observations)

        if not observations:

            return SelectionResult(
                SelectionStatus.NO_OBSERVATIONS,
                None,
                (),
                "No observations supplied.",
            )

        for observation in observations:

            self.validate_observation(
                observation
            )

        group_keys = {
            self.group_key(observation)
            for observation in observations
        }

        if len(group_keys) != 1:

            return SelectionResult(
                SelectionStatus.INCOMPATIBLE_GROUP,
                None,
                (),
                "Observations belong to different groups.",
            )

        eligible = observations

        if mode == SelectionMode.AS_OF:

            eligible = tuple(
                observation
                for observation in observations
                if observation["filing_date"] <= as_of
            )

            if not eligible:

                return SelectionResult(
                    SelectionStatus.NOT_YET_AVAILABLE,
                    None,
                    (),
                    "No observations available by cutoff.",
                )

        filing_dates = [
            observation["filing_date"]
            for observation in eligible
        ]

        if mode == SelectionMode.ORIGINAL:

            selected_date = min(filing_dates)

        else:

            selected_date = max(filing_dates)

        same_date = tuple(
            observation
            for observation in eligible
            if observation["filing_date"]
            == selected_date
        )

        distinct_values = {
            observation[
                "standardized_candidate_value"
            ]
            for observation in same_date
        }

        if len(distinct_values) > 1:

            return SelectionResult(
                SelectionStatus.AMBIGUOUS,
                None,
                (),
                "Conflicting values on selected filing date.",
            )

        ordered = sorted(
            same_date,
            key=lambda observation: (
                observation["mapping_priority"],
                observation["accession_number"],
                observation["source_record_hash"],
                observation["source_file_hash"],
            ),
        )

        selected = ordered[0]

        return SelectionResult(
            SelectionStatus.SELECTED,
            selected,
            tuple(ordered),
            f"Selected eligible filing dated {selected_date}.",
        )


def main():

    selector = PointInTimeSelector()

    base = {
        "cik": "0000315189",
        "concept_code": "operating_cash_flow",
        "unit": "USD",
        "period_start": date(2020, 1, 1),
        "period_end": date(2020, 3, 31),
        "mapping_priority": 1,
        "source_file_hash": "a" * 64,
    }

    observations = [
        {
            **base,
            "filing_date": date(2020, 4, 30),
            "accession_number": (
                "0000315189-20-000001"
            ),
            "standardized_candidate_value": (
                Decimal("100000000")
            ),
            "source_record_hash": "b" * 64,
        },
        {
            **base,
            "filing_date": date(2021, 4, 30),
            "accession_number": (
                "0000315189-21-000001"
            ),
            "standardized_candidate_value": (
                Decimal("95000000")
            ),
            "source_record_hash": "c" * 64,
        },
    ]

    scenarios = [
        (
            "Original disclosure",
            SelectionMode.ORIGINAL,
            None,
            Decimal("100000000"),
        ),
        (
            "Latest disclosure",
            SelectionMode.LATEST,
            None,
            Decimal("95000000"),
        ),
        (
            "As of 2020-12-31",
            SelectionMode.AS_OF,
            date(2020, 12, 31),
            Decimal("100000000"),
        ),
        (
            "As of 2021-12-31",
            SelectionMode.AS_OF,
            date(2021, 12, 31),
            Decimal("95000000"),
        ),
        (
            "Before original disclosure",
            SelectionMode.AS_OF,
            date(2020, 4, 29),
            None,
        ),
    ]

    print("=" * 70)
    print("POINT-IN-TIME FINANCIAL SELECTION ENGINE")
    print("=" * 70)

    for label, mode, cutoff, expected in scenarios:

        result = selector.select(
            observations,
            mode=mode,
            as_of=cutoff,
        )

        actual = (
            result.observation[
                "standardized_candidate_value"
            ]
            if result.observation is not None
            else None
        )

        if actual != expected:

            raise AssertionError(
                f"Unexpected result for {label}"
            )

        if expected is None:

            assert (
                result.status
                == SelectionStatus.NOT_YET_AVAILABLE
            )

        else:

            assert (
                result.status
                == SelectionStatus.SELECTED
            )

        print(f"\n{label}")
        print(f"Status: {result.status.value}")
        print(f"Selected value: {actual}")
        print(f"Reason: {result.reason}")

    conflict = {
        **observations[1],
        "standardized_candidate_value": (
            Decimal("97000000")
        ),
        "source_record_hash": "d" * 64,
    }

    result = selector.select(
        [*observations, conflict],
        mode=SelectionMode.LATEST,
    )

    assert result.status == SelectionStatus.AMBIGUOUS

    print("\nSame-day conflicting disclosure")
    print(f"Status: {result.status.value}")
    print(f"Reason: {result.reason}")

    print("\nVALIDATION SUMMARY")
    print("Original selection: PASSED")
    print("Latest selection: PASSED")
    print("Historical cutoff enforcement: PASSED")
    print("Unavailable observation handling: PASSED")
    print("Same-day conflict handling: PASSED")
    print("Database records modified: 0")

    print("\nPoint-in-time selection engine: PASSED")


if __name__ == "__main__":
    main()
