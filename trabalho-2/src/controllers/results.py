"""Persistência e apresentação das evidências de uma execução (I-08)."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, is_dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from models.entities import Event
from models.enums import EventType


def _json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, dict) or hasattr(value, "items"):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def event_record(event: Event, config_hash: str, master_seed: int) -> dict[str, Any]:
    """Converte evento canônico no formato JSONL versionado da I-08."""
    return {
        "sequence": event.sequence,
        "run_id": event.run_id,
        "round": event.round_number,
        "round_number": event.round_number,
        "type": event.event_type.value,
        "event_type": event.event_type.value,
        "occurred_at": event.occurred_at,
        "seed": master_seed,
        "config_hash": config_hash,
        "account_id": event.account_id,
        "payload": _json_value(event.payload),
    }


def write_run_artifacts(run, output_dir: str | Path) -> Path:
    """Grava JSONL, CSVs e gráfico exclusivamente a partir dos eventos."""
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)
    records = [
        event_record(event, run.config.hash, run.config.seeds.master)
        for event in run.result.state.events
    ]
    if run.config.outputs.events_jsonl:
        with (target / "events.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for record in records:
                stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    round_records = [
        record for record in records
        if record["event_type"] == EventType.ROUND_CLOSED.value
    ]
    bot_attempt_ids = {entry.attempt_id for entry in run.result.state.attack_ledger.entries}
    bot_approvals: dict[int, int] = {}
    for record in records:
        if record["event_type"] != EventType.REDEMPTION_COMPLETED.value:
            continue
        if record["payload"].get("attempt_id") in bot_attempt_ids:
            round_number = int(record["round_number"])
            bot_approvals[round_number] = bot_approvals.get(round_number, 0) + 1
    rows: list[dict[str, Any]] = []
    for record in round_records:
        payload = record["payload"]
        response = payload.get("response", {})
        action = payload.get("action", {}).get("bot", {})
        adaptation = payload.get("adaptation", {})
        rows.append({
            "run_id": run.run_id,
            "round": record["round_number"],
            "tactic": action.get("tactic", ""),
            "volume": action.get("volume", 0),
            "attempts": response.get("attempts", 0),
            "accepted": response.get("accepted", 0),
            "redemptions": response.get("redemptions", 0),
            "bot_approvals": bot_approvals.get(int(record["round_number"]), 0),
            "budget_consumed": response.get("budget_consumed", 0),
            "bot_spend": response.get("bot_spend", 0),
            "cost_per_approval": (
                round(response["bot_spend"] / bot_approvals.get(int(record["round_number"]), 0), 2)
                if bot_approvals.get(int(record["round_number"]), 0) else ""
            ),
            "policy_changed": adaptation.get("policy_changed", False),
            "stable": payload.get("stable", False),
            "stop_reason": payload.get("stop_reason", ""),
        })

    if run.config.outputs.metrics_csv:
        _write_csv(target / "metrics.csv", rows)
    if run.config.outputs.attempts_csv:
        attempt_rows = [
            {"run_id": r["run_id"], "round": r["round_number"], "event_type": r["event_type"],
             "account_id": r["account_id"], **r["payload"]}
            for r in records if r["event_type"] == EventType.COUPON_DECIDED.value
        ]
        _write_csv(target / "attempts.csv", attempt_rows)
    if run.config.outputs.redemptions_csv:
        redemption_rows = [
            {"run_id": r["run_id"], "round": r["round_number"], "account_id": r["account_id"], **r["payload"]}
            for r in records if r["event_type"] == EventType.REDEMPTION_COMPLETED.value
        ]
        _write_csv(target / "redemptions.csv", redemption_rows)
    if run_records := rows:
        write_metrics_chart(run_records, target / "metrics.png")
    return target


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields or ["run_id"], extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_metrics_chart(rows: list[dict[str, Any]], path: str | Path) -> Path:
    """Gráfico de resgates e custo por resgate aprovado em cada rodada."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    target = Path(path)
    rounds = [row["round"] for row in rows]
    approvals = [row["bot_approvals"] for row in rows]
    costs = [row["cost_per_approval"] if row["cost_per_approval"] != "" else float("nan") for row in rows]
    figure, left = plt.subplots(figsize=(9, 5))
    left.bar(rounds, approvals, color="#3977b8", alpha=0.85, label="Resgates")
    left.set_xlabel("Rodada")
    left.set_ylabel("Resgates do bot aprovados")
    left.set_xticks(rounds)
    right = left.twinx()
    right.plot(rounds, costs, color="#d85843", marker="o", linewidth=2, label="Custo por aprovada")
    right.set_ylabel("Custo por conta aprovada (R$)")
    left.set_title("Aprovações e custo por rodada")
    figure.tight_layout()
    figure.savefig(target, dpi=150)
    plt.close(figure)
    return target


def print_round_summary(run) -> None:
    """Imprime os quatro elos da cadeia causal registrados em cada rodada."""
    for event in run.result.round_events:
        payload = event.payload
        action = payload.get("action", {}).get("bot", {})
        response = payload.get("response", {})
        observation = payload.get("observation", {})
        adaptation = payload.get("adaptation", {})
        print(f"Rodada {event.round_number}")
        print(f"  Ação: {action.get('tactic')} · volume {action.get('volume')} — {action.get('reason')}")
        print(
            "  Resposta: "
            f"{response.get('redemptions', 0)} resgates; "
            f"{response.get('accepted', 0)} aceitos; "
            f"R$ {response.get('bot_spend', 0):.2f} gastos pelo bot"
        )
        policy_events = [
            candidate for candidate in run.result.state.events
            if candidate.event_type is EventType.POLICY_CHANGED
            and candidate.round_number == event.round_number
        ]
        if policy_events:
            trigger = policy_events[-1].payload
            observation_text = (
                f"gatilho {trigger.get('observed_trigger')} = {trigger.get('observed_value')}"
            )
        else:
            observation_text = (
                f"política v{observation.get('policy_version')}; sem gatilho de mudança"
            )
        print(f"  Observação: {observation_text}")
        print(
            "  Adaptação: "
            f"política {'alterada' if adaptation.get('policy_changed') else 'mantida'}; "
            f"{payload.get('stop_reason', 'continue')}"
        )


def configure_agno_file_logging(path: str | Path) -> None:
    """Direciona logs de agente e workflow do Agno ao arquivo da execução."""
    import logging

    from agno.utils.log import configure_agno_logging

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"agno.run.{target.parent.name}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    handler = logging.FileHandler(target, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(handler)
    configure_agno_logging(
        custom_default_logger=logger,
        custom_agent_logger=logger,
        custom_workflow_logger=logger,
        enable_log_tracebacks=True,
    )
