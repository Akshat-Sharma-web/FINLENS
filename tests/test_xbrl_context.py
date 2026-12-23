
from datetime import date

import pytest

from defusedxml.common import DTDForbidden

from src.preprocessing.xbrl_context import (
    XBRLContextEngine,
    SEC_CIK_SCHEME,
)


XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"
GAAP = "http://fasb.org/us-gaap/2014-01-31"
CUSTOM = "http://example.test/company"


DURATION = """
<xbrli:period>
    <xbrli:startDate>2014-11-01</xbrli:startDate>
    <xbrli:endDate>2015-01-31</xbrli:endDate>
</xbrli:period>
"""

INSTANT = """
<xbrli:period>
    <xbrli:instant>2015-01-31</xbrli:instant>
</xbrli:period>
"""

FOREVER = """
<xbrli:period>
    <xbrli:forever/>
</xbrli:period>
"""


def document(contexts):
    return f"""
    <xbrli:xbrl
        xmlns:xbrli="{XBRLI}"
        xmlns:xbrldi="{XBRLDI}"
        xmlns:us-gaap="{GAAP}"
        xmlns:custom="{CUSTOM}">
        {contexts}
    </xbrli:xbrl>
    """.encode("utf-8")


def context(
    context_id="D2015Q1",
    identifier="0000315189",
    scheme=SEC_CIK_SCHEME,
    period=DURATION,
    segment="",
    scenario="",
):
    return f"""
    <xbrli:context id="{context_id}">
        <xbrli:entity>
            <xbrli:identifier scheme="{scheme}">
                {identifier}
            </xbrli:identifier>
            {segment}
        </xbrli:entity>
        {period}
        {scenario}
    </xbrli:context>
    """


def explicit_dimension(
    dimension="custom:OperationsAxis",
    member="custom:EquipmentMember",
):
    return f"""
    <xbrldi:explicitMember dimension="{dimension}">
        {member}
    </xbrldi:explicitMember>
    """


def segment(content):
    return f"""
    <xbrli:segment>
        {content}
    </xbrli:segment>
    """


@pytest.fixture
def engine():
    return XBRLContextEngine(
        document(context())
    )


def test_duration_context(engine):
    result = engine.get_context("D2015Q1")

    assert result.period_type == "duration"
    assert result.period_start == date(2014, 11, 1)
    assert result.period_end == date(2015, 1, 31)


def test_instant_context():
    engine = XBRLContextEngine(
        document(context(period=INSTANT))
    )

    result = engine.get_context("D2015Q1")

    assert result.period_type == "instant"
    assert result.period_start is None
    assert result.period_end == date(2015, 1, 31)


def test_forever_context():
    engine = XBRLContextEngine(
        document(context(period=FOREVER))
    )

    result = engine.get_context("D2015Q1")

    assert result.period_type == "forever"
    assert result.period_start is None
    assert result.period_end is None


def test_reporting_entity(engine):
    result = engine.get_context("D2015Q1")

    assert result.entity_identifier == "0000315189"
    assert result.entity_scheme == SEC_CIK_SCHEME


def test_cik_normalization():
    engine = XBRLContextEngine(
        document(context(identifier="315189"))
    )

    assert (
        engine.get_context("D2015Q1").entity_identifier
        == "0000315189"
    )


@pytest.mark.parametrize(
    "identifier",
    [
        "",
        "abc",
        "0000000000",
        "12345678901",
    ],
)
def test_invalid_entity_identifier(identifier):
    with pytest.raises(ValueError):
        XBRLContextEngine(
            document(context(identifier=identifier))
        )


def test_missing_entity_scheme():
    with pytest.raises(
        ValueError,
        match="Incomplete reporting entity",
    ):
        XBRLContextEngine(
            document(context(scheme=""))
        )


def test_nondimensional_context(engine):
    result = engine.get_context("D2015Q1")

    assert not result.is_dimensional
    assert not result.has_segment
    assert not result.has_scenario
    assert result.is_nondimensional_candidate


def test_explicit_dimension():
    engine = XBRLContextEngine(
        document(
            context(
                segment=segment(
                    explicit_dimension()
                )
            )
        )
    )

    result = engine.get_context("D2015Q1")

    assert result.is_dimensional
    assert result.has_segment
    assert not result.is_nondimensional_candidate
    assert len(result.dimensions) == 1

    dimension = result.dimensions[0]

    assert dimension.dimension == (
        f"{{{CUSTOM}}}OperationsAxis"
    )

    assert dimension.member == (
        f"{{{CUSTOM}}}EquipmentMember"
    )

    assert dimension.dimension_type == "explicit"
    assert dimension.location == "segment"


def test_scenario_dimension():
    scenario = f"""
    <xbrli:scenario>
        {explicit_dimension()}
    </xbrli:scenario>
    """

    engine = XBRLContextEngine(
        document(context(scenario=scenario))
    )

    result = engine.get_context("D2015Q1")

    assert result.has_scenario
    assert result.is_dimensional
    assert not result.is_nondimensional_candidate

    assert result.dimensions[0].location == "scenario"


def test_typed_dimension():
    typed = """
    <xbrldi:typedMember
        dimension="custom:CustomerAxis">
        <custom:CustomerIdentifier>
            CUSTOMER001
        </custom:CustomerIdentifier>
    </xbrldi:typedMember>
    """

    engine = XBRLContextEngine(
        document(context(segment=segment(typed)))
    )

    result = engine.get_context("D2015Q1")

    assert result.is_dimensional

    dimension = result.dimensions[0]

    assert dimension.dimension_type == "typed"
    assert "CUSTOMER001" in dimension.member


def test_invalid_typed_dimension():
    typed = """
    <xbrldi:typedMember
        dimension="custom:CustomerAxis"/>
    """

    with pytest.raises(
        ValueError,
        match="Invalid typed dimension",
    ):
        XBRLContextEngine(
            document(context(segment=segment(typed)))
        )


def test_empty_segment_not_nondimensional():
    engine = XBRLContextEngine(
        document(context(segment=segment("")))
    )

    result = engine.get_context("D2015Q1")

    assert result.has_segment
    assert not result.is_dimensional
    assert not result.is_nondimensional_candidate


def test_nondimensional_context_filter():
    contexts = (
        context(context_id="consolidated")
        + context(
            context_id="segment",
            segment=segment(explicit_dimension()),
        )
    )

    engine = XBRLContextEngine(document(contexts))

    results = engine.find_nondimensional_contexts()

    assert len(results) == 1
    assert results[0].context_id == "consolidated"


def test_duplicate_context_ids():
    with pytest.raises(
        ValueError,
        match="Duplicate context ID",
    ):
        XBRLContextEngine(
            document(context() + context())
        )


def test_missing_context_id():
    with pytest.raises(
        ValueError,
        match="Missing accounting context ID",
    ):
        XBRLContextEngine(
            document(context(context_id=""))
        )


def test_unknown_context(engine):
    with pytest.raises(
        KeyError,
        match="Unknown accounting context",
    ):
        engine.get_context("missing")


def test_no_contexts():
    with pytest.raises(
        ValueError,
        match="No accounting contexts",
    ):
        XBRLContextEngine(document(""))


def test_invalid_root():
    with pytest.raises(
        ValueError,
        match="Not a standalone XBRL instance",
    ):
        XBRLContextEngine(b"<invalid/>")


def test_missing_period():
    with pytest.raises(
        ValueError,
        match="Expected exactly one reporting period",
    ):
        XBRLContextEngine(
            document(context(period=""))
        )


def test_duplicate_period():
    with pytest.raises(
        ValueError,
        match="Expected exactly one reporting period",
    ):
        XBRLContextEngine(
            document(
                context(period=DURATION + INSTANT)
            )
        )


@pytest.mark.parametrize(
    "period",
    [
        "<xbrli:period/>",
        """
        <xbrli:period>
            <xbrli:startDate>2015-01-01</xbrli:startDate>
        </xbrli:period>
        """,
        """
        <xbrli:period>
            <xbrli:instant>2015-01-31</xbrli:instant>
            <xbrli:forever/>
        </xbrli:period>
        """,
    ],
)
def test_invalid_period_structure(period):
    with pytest.raises(
        ValueError,
        match="Invalid or unsupported reporting period",
    ):
        XBRLContextEngine(
            document(context(period=period))
        )


def test_reversed_reporting_period():
    period = """
    <xbrli:period>
        <xbrli:startDate>2015-02-01</xbrli:startDate>
        <xbrli:endDate>2015-01-31</xbrli:endDate>
    </xbrli:period>
    """

    with pytest.raises(
        ValueError,
        match="Reporting period start exceeds end",
    ):
        XBRLContextEngine(
            document(context(period=period))
        )


@pytest.mark.parametrize(
    "value",
    [
        "",
        "2015-02-30",
        "20150131",
        "2015-01-31T00:00:00",
        "not-a-date",
    ],
)
def test_invalid_reporting_date(value):
    with pytest.raises(ValueError):
        XBRLContextEngine.parse_date(value)


def test_duplicate_dimensions():
    dimensions = (
        explicit_dimension()
        + explicit_dimension()
    )

    with pytest.raises(
        ValueError,
        match="Duplicate dimension",
    ):
        XBRLContextEngine(
            document(
                context(segment=segment(dimensions))
            )
        )


def test_unknown_namespace_prefix():
    dimension = explicit_dimension(
        dimension="unknown:OperationsAxis"
    )

    with pytest.raises(
        ValueError,
        match="Unknown namespace prefix",
    ):
        XBRLContextEngine(
            document(
                context(segment=segment(dimension))
            )
        )


def test_namespace_shadowing():
    dimension = """
    <xbrldi:explicitMember
        xmlns:custom="http://example.test/local"
        dimension="custom:OperationsAxis">
        custom:EquipmentMember
    </xbrldi:explicitMember>
    """

    engine = XBRLContextEngine(
        document(
            context(segment=segment(dimension))
        )
    )

    result = engine.get_context("D2015Q1")

    assert result.dimensions[0].dimension == (
        "{http://example.test/local}OperationsAxis"
    )

    assert result.dimensions[0].member == (
        "{http://example.test/local}EquipmentMember"
    )


def test_default_namespace_resolution():
    dimension = """
    <xbrldi:explicitMember
        xmlns="http://example.test/default"
        dimension="OperationsAxis">
        EquipmentMember
    </xbrldi:explicitMember>
    """

    engine = XBRLContextEngine(
        document(
            context(segment=segment(dimension))
        )
    )

    result = engine.get_context("D2015Q1")

    assert result.dimensions[0].dimension == (
        "{http://example.test/default}OperationsAxis"
    )

    assert result.dimensions[0].member == (
        "{http://example.test/default}EquipmentMember"
    )


@pytest.mark.parametrize(
    "name",
    [
        "",
        ":Axis",
        "custom:",
        "custom:Axis:Extra",
    ],
)
def test_invalid_qualified_name(engine, name):
    with pytest.raises(ValueError):
        engine.resolve_qname(name, engine.root)


def test_context_registry_is_read_only(engine):
    with pytest.raises(TypeError):
        engine.contexts["new"] = None


def test_dtd_rejected():
    content = b"""
    <!DOCTYPE xbrl [
        <!ENTITY test "unsafe">
    ]>
    <xbrl>&test;</xbrl>
    """

    with pytest.raises(DTDForbidden):
        XBRLContextEngine(content)


def test_external_entity_rejected():
    content = b"""
    <!DOCTYPE xbrl [
        <!ENTITY external SYSTEM "file:///test.txt">
    ]>
    <xbrl>&external;</xbrl>
    """

    with pytest.raises(DTDForbidden):
        XBRLContextEngine(content)
