
import pytest

from src.preprocessing.xbrl_context import (
    XBRLContextEngine,
)

from src.preprocessing.xbrl_units import (
    XBRLUnitEngine,
    USD_MEASURE,
    SHARES_MEASURE,
    PURE_MEASURE,
)


def document(units="", facts=""):
    return f"""
    <xbrli:xbrl
        xmlns:xbrli="http://www.xbrl.org/2003/instance"
        xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
        xmlns:custom="http://example.test/company"
        xmlns:us-gaap="http://fasb.org/us-gaap/2014-01-31">

        <xbrli:context id="D2015Q1">
            <xbrli:entity>
                <xbrli:identifier
                    scheme="http://www.sec.gov/CIK">
                    0000315189
                </xbrli:identifier>
            </xbrli:entity>

            <xbrli:period>
                <xbrli:startDate>2014-11-01</xbrli:startDate>
                <xbrli:endDate>2015-01-31</xbrli:endDate>
            </xbrli:period>
        </xbrli:context>

        {units}
        {facts}

    </xbrli:xbrl>
    """.encode("utf-8")


def simple_unit(unit_id, measure):
    return f"""
    <xbrli:unit id="{unit_id}">
        <xbrli:measure>{measure}</xbrli:measure>
    </xbrli:unit>
    """


def divided_unit():
    return """
    <xbrli:unit id="USDPerShare">
        <xbrli:divide>
            <xbrli:unitNumerator>
                <xbrli:measure>
                    iso4217:USD
                </xbrli:measure>
            </xbrli:unitNumerator>

            <xbrli:unitDenominator>
                <xbrli:measure>
                    xbrli:shares
                </xbrli:measure>
            </xbrli:unitDenominator>
        </xbrli:divide>
    </xbrli:unit>
    """


def build_engine(units="", facts=""):
    return XBRLUnitEngine(
        XBRLContextEngine(
            document(units, facts)
        )
    )


@pytest.fixture
def engine():
    units = (
        simple_unit("USD", "iso4217:USD")
        + simple_unit("Shares", "xbrli:shares")
        + simple_unit("Pure", "xbrli:pure")
        + simple_unit("Item", "custom:item")
        + divided_unit()
    )

    return build_engine(units)


def test_unit_inventory(engine):
    assert len(engine.units) == 5


@pytest.mark.parametrize(
    "unit_id,expected",
    [
        ("USD", "USD"),
        ("Shares", "shares"),
        ("Pure", "pure"),
        ("USDPerShare", "USD/shares"),
        ("Item", None),
    ],
)
def test_canonical_units(
    engine, unit_id, expected
):
    assert (
        engine.get_unit(unit_id).canonical_unit
        == expected
    )


def test_namespace_resolved_usd(engine):
    unit = engine.get_unit("USD")

    assert unit.numerator == (USD_MEASURE,)
    assert unit.denominator == ()
    assert unit.is_supported


def test_namespace_resolved_shares(engine):
    assert (
        engine.get_unit("Shares").numerator
        == (SHARES_MEASURE,)
    )


def test_namespace_resolved_pure(engine):
    assert (
        engine.get_unit("Pure").numerator
        == (PURE_MEASURE,)
    )


def test_divided_unit(engine):
    unit = engine.get_unit("USDPerShare")

    assert unit.is_divided
    assert unit.numerator == (USD_MEASURE,)
    assert unit.denominator == (SHARES_MEASURE,)


def test_custom_unit_preserved(engine):
    unit = engine.get_unit("Item")

    assert unit.numerator == (
        "{http://example.test/company}item",
    )

    assert not unit.is_supported


def test_expected_unit_match(engine):
    assert engine.matches_expected_unit(
        "USD", "USD"
    )


def test_expected_unit_mismatch(engine):
    assert not engine.matches_expected_unit(
        "Shares", "USD"
    )


def test_custom_unit_not_accepted(engine):
    assert not engine.matches_expected_unit(
        "Item", "USD"
    )


def test_misleading_unit_identifier():
    engine = build_engine(
        simple_unit("USD", "xbrli:shares")
    )

    assert (
        engine.get_unit("USD").canonical_unit
        == "shares"
    )

    assert not engine.matches_expected_unit(
        "USD", "USD"
    )


def test_custom_namespace_usd():
    engine = build_engine(
        simple_unit("USD", "custom:USD")
    )

    assert not engine.matches_expected_unit(
        "USD", "USD"
    )


def test_unknown_unit(engine):
    with pytest.raises(KeyError):
        engine.get_unit("missing")


def test_duplicate_unit_ids():
    units = (
        simple_unit("USD", "iso4217:USD")
        + simple_unit("USD", "xbrli:shares")
    )

    with pytest.raises(
        ValueError,
        match="Duplicate unit ID",
    ):
        build_engine(units)


def test_missing_unit_id():
    with pytest.raises(
        ValueError,
        match="Missing measurement unit ID",
    ):
        build_engine(
            simple_unit("", "iso4217:USD")
        )


def test_empty_unit():
    with pytest.raises(ValueError):
        build_engine(
            '<xbrli:unit id="empty"/>'
        )


def test_empty_measure():
    with pytest.raises(ValueError):
        build_engine(
            simple_unit("empty", "")
        )


def test_unknown_namespace():
    with pytest.raises(
        ValueError,
        match="Unknown namespace prefix",
    ):
        build_engine(
            simple_unit("USD", "unknown:USD")
        )


def test_missing_measure_namespace():
    with pytest.raises(
        ValueError,
        match="Measurement namespace is missing",
    ):
        build_engine(
            simple_unit("USD", "USD")
        )


def test_invalid_divided_unit():
    units = """
    <xbrli:unit id="invalid">
        <xbrli:divide>
            <xbrli:unitNumerator>
                <xbrli:measure>
                    iso4217:USD
                </xbrli:measure>
            </xbrli:unitNumerator>
        </xbrli:divide>
    </xbrli:unit>
    """

    with pytest.raises(
        ValueError,
        match="Invalid divided measurement unit",
    ):
        build_engine(units)


def test_compound_unit_preserved():
    units = """
    <xbrli:unit id="compound">
        <xbrli:measure>iso4217:USD</xbrli:measure>
        <xbrli:measure>xbrli:shares</xbrli:measure>
    </xbrli:unit>
    """

    engine = build_engine(units)
    unit = engine.get_unit("compound")

    assert len(unit.numerator) == 2
    assert not unit.is_supported


def test_valid_fact_reference():
    facts = """
    <us-gaap:Revenues
        contextRef="D2015Q1"
        unitRef="USD"
        decimals="-5">
        6383100000
    </us-gaap:Revenues>
    """

    engine = build_engine(
        simple_unit("USD", "iso4217:USD"),
        facts,
    )

    referenced, invalid = (
        engine.validate_fact_references()
    )

    assert referenced == 1
    assert invalid == ()


def test_invalid_fact_reference():
    facts = """
    <us-gaap:Revenues
        contextRef="D2015Q1"
        unitRef="missing"
        decimals="-5">
        6383100000
    </us-gaap:Revenues>
    """

    engine = build_engine(
        simple_unit("USD", "iso4217:USD"),
        facts,
    )

    referenced, invalid = (
        engine.validate_fact_references()
    )

    assert referenced == 1
    assert len(invalid) == 1
    assert invalid[0][1] == "missing"


def test_read_only_unit_registry(engine):
    with pytest.raises(TypeError):
        engine.units["new"] = None


def test_invalid_context_engine():
    with pytest.raises(TypeError):
        XBRLUnitEngine(None)
