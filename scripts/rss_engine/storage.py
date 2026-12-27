"""
Almacenamiento seguro, atómico y particionado por día para Hemeroteca Noticias:
- Escrituras atómicas: archivo temporal en el mismo directorio → validación → os.replace().
- Particionado diario en src/data/news/days/YYYY-MM-DD.json + índice src/data/news/index.json
  (evita reescribir archivos monolíticos gigantes en cada ejecución horaria).
- Retención configurable de 90 días para noticias directamente accesibles en el sitio.
- Protección frente a borrado accidental del historial ante feeds vacíos o corrupción.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .security import safe_path_within


def write_json_atomic(
    path: Path,
    payload: Any,
    *,
    validator: Callable[[Any], None] | None = None,
    compact: bool = False,
) -> None:
    """
    Escribe un JSON de forma atómica:
    1. Valida el payload antes de escribir.
    2. Serializa a un archivo temporal en el mismo directorio.
    3. Re-lee el archivo temporal para asegurar JSON íntegro.
    4. Reemplaza el destino con os.replace().
    """
    if validator is not None:
        validator(payload)

    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        if compact
        else json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    )

    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
            fh.flush()
            os.fsync(fh.fileno())
        # Verificar que el temporal se puede parsear limpiamente antes de reemplazar
        json.loads(tmp_path.read_text(encoding="utf-8"))
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def load_daily_partitions(days_dir: Path) -> list[dict[str, Any]]:
    """Carga todas las particiones diarias YYYY-MM-DD.json existentes. Falla si alguna está dañada."""
    if not days_dir.exists():
        return []
    records: list[dict[str, Any]] = []
    for fpath in sorted(days_dir.glob("????-??-??.json")):
        data = json.loads(fpath.read_text(encoding="utf-8"))
        items = data.get("articles")
        if not isinstance(items, list):
            raise ValueError(f"Partición diaria inválida (falta lista 'articles'): {fpath}")
        records.extend(items)
    return records


def save_daily_partitions(
    days_dir: Path,
    index_path: Path,
    all_articles: list[dict[str, Any]],
    *,
    updated_at_iso: str,
    retention_days: int = 90,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """
    Persiste artículos particionados por día UTC (YYYY-MM-DD.json), reescribiendo ÚNICAMENTE
    los días cuyo contenido realmente cambió. Conserva la ventana de `retention_days` días
    en el índice público sin tocar días anteriores inalterados.
    """
    days_dir.mkdir(parents=True, exist_ok=True)
    ref_now = now_utc or datetime.now(timezone.utc)
    cutoff_day = (ref_now - timedelta(days=retention_days)).strftime("%Y-%m-%d")

    grouped: dict[str, list[dict[str, Any]]] = {}
    for art in all_articles:
        day_key = str(art.get("published_at", ""))[:10]
        if len(day_key) != 10 or day_key < cutoff_day:
            continue
        grouped.setdefault(day_key, []).append(art)

    written_days = 0
    days_meta: list[dict[str, Any]] = []

    for day_key in sorted(grouped.keys(), reverse=True):
        day_articles = sorted(
            grouped[day_key],
            key=lambda r: (r["published_at"], r["source_id"], r["id"]),
            reverse=True,
        )
        day_file = safe_path_within(days_dir, f"{day_key}.json")

        # Evitar reescrituras innecesarias en Git si los artículos del día no cambiaron
        existing_ids_sig: list[tuple[str, str]] | None = None
        if day_file.exists():
            try:
                old = json.loads(day_file.read_text(encoding="utf-8"))
                existing_ids_sig = [(a["id"], a.get("title", "")) for a in old.get("articles", [])]
            except Exception:
                existing_ids_sig = None

        new_sig = [(a["id"], a.get("title", "")) for a in day_articles]
        if existing_ids_sig != new_sig:
            write_json_atomic(
                day_file,
                {"day": day_key, "count": len(day_articles), "articles": day_articles},
                compact=True,
            )
            written_days += 1

        days_meta.append({"day": day_key, "count": len(day_articles), "file": f"days/{day_key}.json"})

    index_payload = {
        "updated_at": updated_at_iso,
        "retention_days": retention_days,
        "days_count": len(days_meta),
        "total_articles": sum(d["count"] for d in days_meta),
        "days": days_meta,
    }
    write_json_atomic(index_path, index_payload)
    return {"written_days": written_days, "days_count": len(days_meta), "total_articles": index_payload["total_articles"]}
