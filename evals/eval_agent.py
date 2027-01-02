"""Resumable evaluation of retrieval baselines, single-shot RAG, and the agent."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path
from statistics import mean, median

import anyio
from dotenv import load_dotenv
from mcp import Client
from openai import OpenAI

from evals import eval_retrieval
from evals.baseline_llm import run_baseline_llm
from oncall.agent import investigate
from oncall.config import DATA_DIR, GENERATED_DIR, INCIDENTS_INDEX, RUNBOOKS_INDEX
from oncall.corpus import read_jsonl
from oncall.mcp_server import build_server
from oncall.search.base import hybrid
from oncall.search.factory import make_backend

CONFIGS = ("single_shot", "two_step", "baseline_llm", "agent", "agent_no_memory")
LLM_CONFIGS = {"baseline_llm", "agent", "agent_no_memory"}
ALERT_FIELDS = ("id", "title", "service", "alert_at", "severity")


def root_cause_correct(report: dict | None, truth: dict) -> bool:
    return bool(
        report
        and report.get("root_cause_category") == truth.get("runbook_id")
    )


def cause_service_correct(report: dict | None, truth: dict) -> bool | None:
    if report is None:
        return False
    if "cause_service" not in report:
        return None
    return report["cause_service"] == truth.get("cause_service")


def evidence_precision(report: dict | None, truth: dict) -> float | None:
    if report is None:
        return 0.0
    if "evidence" not in report:
        return None
    cited_ids = [
        entry.get("log_id")
        for entry in report["evidence"]
        if isinstance(entry, dict) and isinstance(entry.get("log_id"), str)
    ]
    if not cited_ids:
        return 0.0
    signals = set(truth.get("signal_log_ids", []))
    return sum(log_id in signals for log_id in cited_ids) / len(cited_ids)


def evidence_hit(report: dict | None, truth: dict) -> bool | None:
    if report is None:
        return False
    if "evidence" not in report:
        return None
    signals = set(truth.get("signal_log_ids", []))
    return any(
        isinstance(entry, dict) and entry.get("log_id") in signals
        for entry in report["evidence"]
    )


def hallucinated_count(hallucinated_ids: list[str]) -> int:
    return len(set(hallucinated_ids))


def load_saved_rows(path: Path) -> tuple[list[dict], set[tuple[str, int, str]]]:
    rows = []
    completed = set()
    if not path.exists():
        return rows, completed
    with path.open(encoding="utf-8") as result_file:
        for line_number, line in enumerate(result_file, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError(f"Evaluation row {line_number} must be a JSON object")
            key = (row["config"], int(row["run"]), row["incident_id"])
            rows.append(row)
            completed.add(key)
    return rows, completed


def remove_saved_rows(path: Path, incident_ids: set[str], configs: set[str]) -> int:
    """Remove only selected config/incident rows so a rerun replaces prior results."""
    rows, _ = load_saved_rows(path)
    remaining = [
        row
        for row in rows
        if not (
            row["config"] in configs and row["incident_id"] in incident_ids
        )
    ]
    removed = len(rows) - len(remaining)
    if removed:
        temporary_path = path.with_name(path.name + ".tmp")
        temporary_path.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in remaining),
            encoding="utf-8",
        )
        temporary_path.replace(path)
    return removed


def pending_cases(incidents, configs, runs, completed):
    for config in configs:
        for run in range(1, runs + 1):
            for incident in incidents:
                key = (config, run, incident["id"])
                if key not in completed:
                    yield config, run, incident


def _retrieval_result(backend, incident, config) -> dict:
    started_at = time.perf_counter()
    strategy = "title" if config == "single_shot" else "title+logs"
    query = eval_retrieval._query(backend, incident, strategy)
    hits = eval_retrieval._search(
        backend, "hybrid", RUNBOOKS_INDEX, query, 40
    )
    ranked = eval_retrieval._dedupe_runbooks(hits)
    report = {"root_cause_category": ranked[0][0]} if ranked else None
    return {
        "report": report,
        "seen_ids": set(),
        "violations": [],
        "hallucinated_ids": [],
        "tool_calls_used": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "seconds": time.perf_counter() - started_at,
        "cost": None,
    }


def _score(config, report, truth, cited_hallucinations):
    retrieval_only = config in {"single_shot", "two_step"}
    return {
        "root_cause_correct": root_cause_correct(report, truth),
        "cause_service_correct": (
            None if retrieval_only else cause_service_correct(report, truth)
        ),
        "evidence_precision": (
            None if retrieval_only else evidence_precision(report, truth)
        ),
        "evidence_hit": None if retrieval_only else evidence_hit(report, truth),
        "hallucinated_count": hallucinated_count(cited_hallucinations),
    }


def _evaluation_row(config, run, incident, truth, result, error=None) -> dict:
    report = result.get("report")
    hallucinations = result.get("hallucinated_ids", [])
    return {
        "config": config,
        "run": run,
        "incident_id": incident["id"],
        "report": report,
        "metrics": _score(config, report, truth, hallucinations),
        "seen_ids": sorted(result.get("seen_ids", set())),
        "violations": result.get("violations", []),
        "hallucinated_ids": hallucinations,
        "tool_calls_used": result.get("tool_calls_used", 0),
        "input_tokens": result.get("input_tokens", 0),
        "output_tokens": result.get("output_tokens", 0),
        "seconds": result.get("seconds", 0.0),
        "cost": result.get("cost"),
        "error": error,
    }


def _run_metric(rows, name):
    values = [
        row["metrics"][name]
        for row in rows
        if row["metrics"].get(name) is not None
    ]
    return mean(values) if values else None


def _run_summary(rows):
    return {
        "root_cause_accuracy": _run_metric(rows, "root_cause_correct"),
        "cause_service_accuracy": _run_metric(rows, "cause_service_correct"),
        "evidence_precision": _run_metric(rows, "evidence_precision"),
        "hallucinated_citations_per_report": _run_metric(
            rows, "hallucinated_count"
        ),
        "median_tool_calls": median(row["tool_calls_used"] for row in rows)
        if rows
        else None,
        "median_input_tokens": median(row["input_tokens"] for row in rows)
        if rows
        else None,
        "median_seconds": median(row["seconds"] for row in rows) if rows else None,
        "median_cost": median(
            [row["cost"] for row in rows if row.get("cost") is not None]
        )
        if any(row.get("cost") is not None for row in rows)
        else None,
    }


def _across_runs(run_summaries, metric, runs):
    values = [
        summary[metric]
        for summary in run_summaries
        if summary.get(metric) is not None
    ]
    if not values:
        return None
    result = {"mean": mean(values)}
    if runs > 1:
        result["min"] = min(values)
        result["max"] = max(values)
    return result


def summarize(rows, configs, runs, incidents, model):
    selected_incident_ids = {incident["id"] for incident in incidents}
    relevant = [
        row
        for row in rows
        if row["config"] in configs
        and row["run"] <= runs
        and row["incident_id"] in selected_incident_ids
    ]
    per_config = {}
    wrong_incidents = {}
    metric_names = (
        "root_cause_accuracy",
        "cause_service_accuracy",
        "evidence_precision",
        "hallucinated_citations_per_report",
        "median_tool_calls",
        "median_input_tokens",
        "median_seconds",
        "median_cost",
    )

    for config in configs:
        config_rows = [row for row in relevant if row["config"] == config]
        run_summaries = [
            _run_summary(
                [row for row in config_rows if row["run"] == run]
            )
            for run in range(1, runs + 1)
        ]
        per_config[config] = {
            "runs": run_summaries,
            "metrics": {
                name: _across_runs(run_summaries, name, runs)
                for name in metric_names
            },
        }
        wrong_incidents[config] = [
            {
                "incident_id": incident_id,
                "runs": sorted(
                    row["run"]
                    for row in config_rows
                    if row["incident_id"] == incident_id
                    and not row["metrics"]["root_cause_correct"]
                ),
            }
            for incident_id in sorted(selected_incident_ids)
            if any(
                row["incident_id"] == incident_id
                and not row["metrics"]["root_cause_correct"]
                for row in config_rows
            )
        ]

    return {
        "model": model,
        "configs": list(configs),
        "runs": runs,
        "incidents": sorted(selected_incident_ids),
        "per_config": per_config,
        "wrong_incidents": wrong_incidents,
    }


def _format_metric(value):
    if value is None:
        return "n/a"
    if "min" in value:
        return f"{value['mean']:.3f} ({value['min']:.3f}-{value['max']:.3f})"
    return f"{value['mean']:.3f}"


def print_summary(summary):
    columns = (
        ("root_cause_accuracy", "root cause"),
        ("cause_service_accuracy", "cause service"),
        ("evidence_precision", "evidence precision"),
        ("hallucinated_citations_per_report", "halluc./report"),
        ("median_tool_calls", "median calls"),
        ("median_input_tokens", "median input"),
        ("median_seconds", "median seconds"),
    )
    print(
        f"{'config':<14}"
        + "".join(f"{label:>24}" for _, label in columns)
    )
    for config, values in summary["per_config"].items():
        print(
            f"{config:<14}"
            + "".join(
                f"{_format_metric(values['metrics'][key]):>24}"
                for key, _ in columns
            )
        )
    print("\nIncidents scored wrong:")
    for config, wrong in summary["wrong_incidents"].items():
        rendered = ", ".join(
            f"{item['incident_id']} (runs {','.join(map(str, item['runs']))})"
            for item in wrong
        )
        print(f"  {config}: {rendered or 'none'}")


async def run_evaluation(
    incidents,
    truth,
    configs,
    runs,
    llm,
    model,
    backend,
    server,
    result_path,
    out_dir,
):
    result_path = Path(result_path)
    result_path.parent.mkdir(parents=True, exist_ok=True)
    saved_rows, completed = load_saved_rows(result_path)
    for config, run, incident in pending_cases(
        incidents, configs, runs, completed
    ):
        started_at = time.perf_counter()
        error = None
        try:
            if config in {"single_shot", "two_step"}:
                result = _retrieval_result(backend, incident, config)
            elif config == "baseline_llm":
                result = run_baseline_llm(incident, backend, llm, model)
            else:
                trace_path = (
                    Path(out_dir)
                    / "traces"
                    / re.sub(r"[^A-Za-z0-9._-]+", "_", config)
                    / f"run-{run}-{incident['id']}.jsonl"
                )
                async with Client(server) as client:
                    result = await investigate(
                        incident,
                        llm,
                        model,
                        client,
                        trace_path,
                        hide_tools=(
                            {"find_similar_incidents"}
                            if config == "agent_no_memory"
                            else set()
                        ),
                    )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            result = {
                "report": None,
                "seen_ids": set(),
                "violations": [],
                "hallucinated_ids": [],
                "tool_calls_used": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "seconds": time.perf_counter() - started_at,
                "cost": None,
            }
            print(f"Failed {config} {incident['id']} run {run}: {error}")
        row = _evaluation_row(
            config, run, incident, truth[incident["id"]], result, error
        )
        with result_path.open("a", encoding="utf-8") as result_file:
            result_file.write(json.dumps(row, ensure_ascii=False) + "\n")
            result_file.flush()
        saved_rows.append(row)
        completed.add((config, run, incident["id"]))

    summary = summarize(saved_rows, configs, runs, incidents, model)
    summary_path = result_path.with_suffix(".json")
    summary_path.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print_summary(summary)
    print(f"\nSaved results: {result_path}")
    print(f"Saved summary: {summary_path}")
    return summary


def _select_incidents(open_incidents, requested_ids, limit):
    by_id = {incident["id"]: incident for incident in open_incidents}
    if requested_ids:
        missing = [incident_id for incident_id in requested_ids if incident_id not in by_id]
        if missing:
            raise ValueError(f"Open incidents not found: {', '.join(missing)}")
        selected = [by_id[incident_id] for incident_id in requested_ids]
    else:
        selected = open_incidents
    if limit is not None:
        selected = selected[:limit]
    return [
        {key: incident[key] for key in ALERT_FIELDS}
        for incident in selected
    ]


def main():
    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--configs",
        default=",".join(CONFIGS),
        help="Comma-separated configs: " + ",".join(CONFIGS),
    )
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--incidents")
    parser.add_argument(
        "--rerun",
        help="Rerun these incidents for the selected configs, replacing their saved rows",
    )
    parser.add_argument("--out-dir", type=Path, default=Path("evals/results"))
    parser.add_argument(
        "--backend",
        choices=["local", "es"],
        default=os.getenv("ONCALL_BACKEND", "es"),
    )
    args = parser.parse_args()

    configs = list(dict.fromkeys(value.strip() for value in args.configs.split(",") if value.strip()))
    unknown_configs = sorted(set(configs) - set(CONFIGS))
    if unknown_configs:
        parser.error(f"Unknown configs: {', '.join(unknown_configs)}")
    if not configs:
        parser.error("At least one config is required")
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    if args.rerun and (args.incidents or args.limit is not None):
        parser.error("--rerun cannot be combined with --incidents or --limit")
    requested_ids = args.rerun or args.incidents
    requested_ids = (
        list(dict.fromkeys(value.strip() for value in requested_ids.split(",") if value.strip()))
        if requested_ids
        else None
    )

    open_incidents = read_jsonl(GENERATED_DIR / "open_incidents.jsonl")
    incidents = _select_incidents(
        open_incidents,
        requested_ids,
        None if args.rerun else args.limit,
    )
    truth = {
        row["id"]: row
        for row in read_jsonl(GENERATED_DIR / "ground_truth.jsonl")
    }
    missing_truth = [incident["id"] for incident in incidents if incident["id"] not in truth]
    if missing_truth:
        raise ValueError(f"Ground truth missing for: {', '.join(missing_truth)}")

    model = os.getenv("ONCALL_MODEL") or "retrieval-only"
    if set(configs) & LLM_CONFIGS and not os.getenv("ONCALL_MODEL"):
        parser.error("Set ONCALL_MODEL to evaluate baseline_llm or agent")
    llm = (
        OpenAI(
            base_url=os.getenv("ONCALL_LLM_BASE_URL"),
            api_key=os.getenv("ONCALL_LLM_API_KEY"),
        )
        if set(configs) & LLM_CONFIGS
        else None
    )
    backend = make_backend(args.backend)
    server = build_server(backend, DATA_DIR / "tickets.jsonl")
    safe_model = re.sub(r"[^A-Za-z0-9._-]+", "_", model)
    result_path = args.out_dir / f"agent_eval_{safe_model}.jsonl"
    if args.rerun:
        removed = remove_saved_rows(
            result_path,
            {incident["id"] for incident in incidents},
            set(configs),
        )
        print(f"Removed {removed} saved rows for requested reruns.")
    anyio.run(
        run_evaluation,
        incidents,
        truth,
        configs,
        args.runs,
        llm,
        model,
        backend,
        server,
        result_path,
        args.out_dir,
    )


if __name__ == "__main__":
    main()
