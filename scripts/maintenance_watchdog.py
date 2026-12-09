"""Measure observation coverage from published maintenance-status artifacts."""
from datetime import datetime, timedelta, timezone
import json
import os
import sys

REPORT = "maintenance-status"
GAP = timedelta(minutes=60)
GRACE = timedelta(minutes=10)


def coverage(artifacts, now):
    if not isinstance(artifacts, list):
        raise ValueError("Artifact list expected")
    by_run = {}
    for artifact in artifacts:
        if artifact["name"] != REPORT or artifact["expired"]:
            continue
        run = artifact["workflow_run"]
        if not run or run["head_branch"] != "main":
            continue
        published = datetime.fromisoformat(artifact["created_at"].replace("Z", "+00:00"))
        if published > now:
            raise ValueError("Artifact timestamp is in the future")
        by_run[run["id"]] = min(published, by_run.get(run["id"], published))
    stamps = sorted(by_run.values())
    gaps = [(start, end) for start, end in zip(stamps, stamps[1:]) if end - start > GAP]
    age = now - stamps[-1] if stamps else None
    return stamps, gaps, age


def main():
    try:
        stamps, gaps, age = coverage(json.load(sys.stdin)["artifacts"], datetime.now(timezone.utc))
    except (KeyError, TypeError, ValueError, AttributeError):
        print("::error::Diagnóstico inconclusivo: inventário de artefactos inválido.")
        return 2

    lines = ["### Cobertura de manutenção", "",
             f"Observações efetivas na amostra: {len(stamps)}.",
             f"Intervalos concluídos superiores a 60 minutos: {len(gaps)}."]
    for start, end in gaps:
        lines.append(f"- {start.isoformat()} → {end.isoformat()} ({end - start})")
    if age is not None:
        lines.append(f"Última observação: {stamps[-1].isoformat()} (idade {age}).")
    if age is None:
        lines.append("Diagnóstico inconclusivo: nenhum relatório válido no inventário.")
    elif age > GAP + GRACE:
        lines.append("Falta uma observação recente após a tolerância de 10 minutos.")
        if output := os.getenv("GITHUB_OUTPUT"):
            with open(output, "a") as stream:
                stream.write(f"latest_overdue={int(stamps[-1].timestamp())}\n")
    elif age > GAP:
        lines.append("Lacuna em curso superior a 60 minutos, dentro da tolerância de alerta.")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
