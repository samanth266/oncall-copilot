from oncall.report import (
    CURRENT_RUNBOOK_IDS,
    REPORT_TOOL,
    Report,
    hallucinated_ids,
    validate_report,
)
from oncall.datagen.scenarios import SERVICES
from oncall.runbooks import load_all


SEEN_IDS = {
    "log-1",
    "log-2",
    "current-runbook#mitigation",
    "INC-1001",
}
RUNBOOK_IDS = {"current-runbook"}


def make_report(**overrides):
    fields = {
        "incident_id": "INC-TEST",
        "root_cause_category": "current-runbook",
        "cause_service": "search-svc",
        "summary": "A grounded summary of the incident.",
        "evidence": [
            {"log_id": "log-1", "why": "Cause-side error."},
            {"log_id": "log-2", "why": "Repeated cause-side error."},
        ],
        "impact": [],
        "runbook": "current-runbook#mitigation",
        "similar_incidents": ["INC-1001"],
        "confidence": "medium",
        "next_steps": ["Apply the mitigation."],
    }
    return Report(**(fields | overrides))


def test_valid_report_passes_validation():
    assert validate_report(make_report(), SEEN_IDS, RUNBOOK_IDS) == []


def test_unknown_runbook_category_fails_validation():
    violations = validate_report(
        make_report(root_cause_category="unknown-runbook"),
        SEEN_IDS,
        RUNBOOK_IDS,
    )

    assert any("Unknown current runbook category" in item for item in violations)
    assert "Allowed runbook ids: current-runbook" in violations[0]


def test_report_tool_category_enum_has_only_current_runbooks():
    chunks = load_all()
    current_ids = {chunk.runbook_id for chunk in chunks if chunk.status == "current"}
    deprecated_ids = {
        chunk.runbook_id for chunk in chunks if chunk.status == "deprecated"
    }
    category_schema = REPORT_TOOL["function"]["parameters"]["properties"][
        "root_cause_category"
    ]

    assert set(CURRENT_RUNBOOK_IDS) == current_ids
    assert set(category_schema["enum"]) == current_ids
    assert set(category_schema["enum"]).isdisjoint(deprecated_ids)
    assert category_schema["description"] == (
        "The runbook_id whose Symptoms match the evidence, "
        "e.g. thread-pool-rejection"
    )


def test_runbook_category_mismatch_fails_validation():
    report = make_report(runbook="other-runbook#mitigation")
    violations = validate_report(
        report,
        SEEN_IDS | {"other-runbook#mitigation"},
        RUNBOOK_IDS,
    )

    assert any("does not match root_cause_category" in item for item in violations)


def test_cause_service_tool_enum_matches_our_services():
    schema = REPORT_TOOL["function"]["parameters"]["properties"]["cause_service"]

    assert schema["enum"] == SERVICES
    assert schema["description"] == (
        "The one of OUR services whose logs contain the cause evidence. "
        "External providers (e.g. a third-party API) belong in the summary, not here."
    )


def test_unknown_cause_service_fails_validation():
    violations = validate_report(
        make_report(cause_service="external-payment-provider"),
        SEEN_IDS,
        RUNBOOK_IDS,
    )

    assert any("Unknown cause service" in item for item in violations)
    assert "external-payment-provider" in violations[0]


def test_hallucinated_log_id_fails_validation():
    report = make_report(
        evidence=[{"log_id": "invented-log", "why": "Not retrieved."}]
    )
    violations = validate_report(report, SEEN_IDS, RUNBOOK_IDS)

    assert any("invented-log" in item for item in violations)
    assert hallucinated_ids(report, SEEN_IDS) == ["invented-log"]


def test_empty_evidence_fails_validation():
    violations = validate_report(make_report(evidence=[]), SEEN_IDS, RUNBOOK_IDS)

    assert "Report must cite at least one evidence log_id" in violations


def test_bad_confidence_fails_validation():
    violations = validate_report(
        make_report(confidence="certain"),
        SEEN_IDS,
        RUNBOOK_IDS,
    )

    assert any("Invalid confidence value" in item for item in violations)
