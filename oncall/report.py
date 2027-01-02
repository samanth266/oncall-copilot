"""Report schema and citation validation (T11)."""

from dataclasses import dataclass

from oncall.datagen.scenarios import SERVICES
from oncall.runbooks import load_all

CURRENT_RUNBOOK_IDS = sorted(
    {
        chunk.runbook_id
        for chunk in load_all()
        if chunk.status == "current"
    }
)

# @dataclass Report:
#   incident_id: str
#   root_cause_category: str      # a runbook id, e.g. "thread-pool-rejection"
#   cause_service: str
#   summary: str                  # 1-3 sentences
#   evidence: list[dict]          # cause-side log lines: [{"log_id": ..., "why": ...}], 2-3 of them
#   impact: list[dict]            # downstream symptom log lines: [{"log_id": ..., "why": ...}]
#   runbook: str                  # "runbook_id#section", prefer #mitigation
#   similar_incidents: list[str]  # INC ids
#   confidence: str               # "high" | "medium" | "low"
#   next_steps: list[str]
@dataclass
class Report:
    incident_id: str
    root_cause_category: str
    cause_service: str
    summary: str
    evidence: list[dict]
    impact: list[dict]
    runbook: str
    similar_incidents: list[str]
    confidence: str
    next_steps: list[str]

# REPORT_TOOL: an OpenAI-format tool definition named "submit_report" whose parameters match the Report fields,
#   so the agent submits its final answer by calling this tool instead of writing free text.
REPORT_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_report",
        "description": "Submit the final incident investigation report with only tool-grounded citations.",
        "parameters": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string"},
                "root_cause_category": {
                    "type": "string",
                    "description": (
                        "The runbook_id whose Symptoms match the evidence, "
                        "e.g. thread-pool-rejection"
                    ),
                    "enum": CURRENT_RUNBOOK_IDS,
                },
                "cause_service": {
                    "type": "string",
                    "description": (
                        "The one of OUR services whose logs contain the cause evidence. "
                        "External providers (e.g. a third-party API) belong in the summary, not here."
                    ),
                    "enum": SERVICES,
                },
                "summary": {"type": "string"},
                "evidence": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "log_id": {"type": "string"},
                            "why": {"type": "string"},
                        },
                        "required": ["log_id", "why"],
                        "additionalProperties": False,
                    },
                    "minItems": 2,
                    "maxItems": 3,
                },
                "impact": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "log_id": {"type": "string"},
                            "why": {"type": "string"},
                        },
                        "required": ["log_id", "why"],
                        "additionalProperties": False,
                    },
                },
                "runbook": {"type": "string"},
                "similar_incidents": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "confidence": {
                    "type": "string",
                    "enum": ["high", "medium", "low"],
                },
                "next_steps": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": [
                "incident_id",
                "root_cause_category",
                "cause_service",
                "summary",
                "evidence",
                "impact",
                "runbook",
                "similar_incidents",
                "confidence",
                "next_steps",
            ],
            "additionalProperties": False,
        },
    },
}

# def validate_report(report: Report, seen_ids: set[str], runbook_ids: set[str]) -> list[str]:
#   returns a list of violations (empty = valid):
#   - root_cause_category must be in runbook_ids (current runbooks only)
#   - every evidence/impact log_id, the runbook chunk id, and every similar incident id must be in seen_ids
#     (a cited id the tools never returned = hallucinated citation)
#   - at least one evidence log_id
#   - confidence must be high/medium/low
def validate_report(report: Report, seen_ids: set[str], runbook_ids: set[str]) -> list[str]:
    violations = []
    if report.cause_service not in SERVICES:
        violations.append(
            f"Unknown cause service: {report.cause_service}. "
            f"Allowed service names: {', '.join(SERVICES)}"
        )

    if report.root_cause_category not in runbook_ids:
        violations.append(
            f"Unknown current runbook category: {report.root_cause_category}. "
            f"Allowed runbook ids: {', '.join(sorted(runbook_ids))}"
        )

    runbook_id = report.runbook.partition("#")[0]
    if runbook_id != report.root_cause_category:
        violations.append(
            "Runbook id does not match root_cause_category: "
            f"{runbook_id} != {report.root_cause_category}"
        )

    for label, entries in (("evidence", report.evidence), ("impact", report.impact)):
        for entry in entries:
            log_id = entry.get("log_id")
            if not isinstance(log_id, str) or not log_id:
                violations.append(f"{label} entries must include a non-empty log_id")
            elif log_id not in seen_ids:
                violations.append(f"{label} log_id was not returned by a tool: {log_id}")

    if report.runbook not in seen_ids:
        violations.append(f"Runbook chunk was not returned by a tool: {report.runbook}")

    for incident_id in report.similar_incidents:
        if incident_id not in seen_ids:
            violations.append(
                f"Similar incident was not returned by a tool: {incident_id}"
            )

    if not any(
        isinstance(entry.get("log_id"), str) and entry["log_id"]
        for entry in report.evidence
    ):
        violations.append("Report must cite at least one evidence log_id")

    if report.confidence not in {"high", "medium", "low"}:
        violations.append(f"Invalid confidence value: {report.confidence}")

    return violations

# def hallucinated_ids(report, seen_ids) -> list[str]: the cited ids not in seen_ids (for the eval to count)
def hallucinated_ids(report: Report, seen_ids: set[str]) -> list[str]:
    cited_ids = [
        *(entry.get("log_id") for entry in report.evidence),
        *(entry.get("log_id") for entry in report.impact),
        report.runbook,
        *report.similar_incidents,
    ]
    return list(
        dict.fromkeys(
            cited_id
            for cited_id in cited_ids
            if isinstance(cited_id, str) and cited_id not in seen_ids
        )
    )