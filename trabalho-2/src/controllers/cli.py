"""CLI headless do simulador PedeJá (I-08; ADR-013)."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from controllers.execution import run_simulation
from controllers.results import (
    configure_agno_file_logging,
    print_round_summary,
    write_run_artifacts,
)
from models.config import ConfigError, load_config


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Executa o simulador adversarial do cupom BEMVINDO.")
    parser.add_argument("--rounds", type=int, help="número de rodadas (de 3 ao máximo configurado)")
    parser.add_argument("--seed", type=int, help="seed mestra da simulação")
    parser.add_argument("--config", default="config/scenarios.json", help="caminho da configuração JSON")
    parser.add_argument("--mode", choices=("llm", "rules"), default="rules", help="modo dos agentes")
    return parser


def _load_effective_config(path: Path, rounds: int | None, seed: int | None):
    """Aplica overrides por arquivo temporário para preservar hash/config efetivos."""
    if rounds is None and seed is None:
        return load_config(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"{path}: não foi possível ler a configuração ({exc})") from None
    if rounds is not None:
        raw.setdefault("rounds", {})["count"] = rounds
        raw["rounds"]["min"] = min(raw["rounds"].get("min", 3), rounds)
    if seed is not None:
        raw.setdefault("seeds", {})["master"] = seed
    with NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as stream:
        temp_path = Path(stream.name)
        json.dump(raw, stream, ensure_ascii=False)
    try:
        config = load_config(temp_path)
        return config.__class__(**{**config.__dict__, "source_path": str(path)})
    except ConfigError as exc:
        raise ConfigError(str(exc).replace(str(temp_path), str(path), 1)) from None
    finally:
        temp_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    config_path = Path(args.config)
    try:
        config = _load_effective_config(config_path, args.rounds, args.seed)
    except (ConfigError, OSError, ValueError) as exc:
        print(f"Erro de configuração: {exc}", file=sys.stderr)
        return 2
    if args.rounds is not None and args.rounds < 3:
        print("Erro de configuração: --rounds deve ser pelo menos 3", file=sys.stderr)
        return 2
    if args.rounds is not None and args.rounds > 5:
        print("Erro de configuração: --rounds não pode exceder o máximo de 5", file=sys.stderr)
        return 2

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = f"run_{timestamp}_{uuid.uuid4().hex[:8]}"
    output_dir = Path("saidas") / "runs" / run_id
    output_dir.mkdir(parents=True, exist_ok=False)
    if args.mode == "llm":
        configure_agno_file_logging(output_dir / "agno.log")
    try:
        run = run_simulation(config, args.mode, run_id=run_id)
        write_run_artifacts(run, output_dir)
        print_round_summary(run)
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"Falha na execução: {exc}", file=sys.stderr)
        return 1
    print(f"\nExecução: {run_id}")
    print(f"Evidências: {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
