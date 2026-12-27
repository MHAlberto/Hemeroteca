"""
Observabilidad y métricas de ejecución del recolector RSS + resumen para GitHub Actions Job Summary.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class RunMetrics:
    checked_at: str
    last_success_at: str | None = None
    last_content_change_at: str | None = None
    sources_registered: int = 0
    sources_active: int = 0
    sources_pending: int = 0
    sources_queried: int = 0
    sources_skipped_frequency: int = 0
    sources_skipped_rollout: int = 0
    sources_suspended: int = 0
    http_200: int = 0
    http_304: int = 0
    http_403: int = 0
    http_404: int = 0
    http_410: int = 0
    http_429: int = 0
    network_errors: int = 0
    security_errors: int = 0
    robots_disallowed: int = 0
    circuit_open_skips: int = 0
    articles_new: int = 0
    articles_duplicate: int = 0
    bytes_downloaded: int = 0
    robots_fetches: int = 0
    duration_seconds: float = 0.0
    avg_ms_per_source: float = 0.0
    deploy_needed: bool = False
    domain_stats: dict[str, dict[str, Any]] = field(default_factory=dict)

    def record_domain(self, group: str, *, status: str, bytes_dl: int, elapsed_ms: int) -> None:
        d = self.domain_stats.setdefault(
            group,
            {"queries": 0, "http_200": 0, "http_304": 0, "errors": 0, "bytes": 0, "total_ms": 0},
        )
        d["queries"] += 1
        d["bytes"] += bytes_dl
        d["total_ms"] += elapsed_ms
        if status == "ok_200":
            d["http_200"] += 1
        elif status == "not_modified_304":
            d["http_304"] += 1
        else:
            d["errors"] += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "last_success_at": self.last_success_at,
            "last_content_change_at": self.last_content_change_at,
            "sources_registered": self.sources_registered,
            "sources_active": self.sources_active,
            "sources_pending": self.sources_pending,
            "sources_queried": self.sources_queried,
            "sources_skipped_frequency": self.sources_skipped_frequency,
            "sources_skipped_rollout": self.sources_skipped_rollout,
            "sources_suspended": self.sources_suspended,
            "http_200": self.http_200,
            "http_304": self.http_304,
            "http_403": self.http_403,
            "http_404": self.http_404,
            "http_410": self.http_410,
            "http_429": self.http_429,
            "network_errors": self.network_errors,
            "security_errors": self.security_errors,
            "robots_disallowed": self.robots_disallowed,
            "circuit_open_skips": self.circuit_open_skips,
            "articles_new": self.articles_new,
            "articles_duplicate": self.articles_duplicate,
            "bytes_downloaded": self.bytes_downloaded,
            "robots_fetches": self.robots_fetches,
            "duration_seconds": round(self.duration_seconds, 2),
            "avg_ms_per_source": round(self.avg_ms_per_source, 1),
            "deploy_needed": self.deploy_needed,
            "top_domains": dict(
                sorted(
                    self.domain_stats.items(),
                    key=lambda kv: (-kv[1]["queries"], kv[0]),
                )[:20]
            ),
        }

    def to_markdown_summary(self) -> str:
        kb = self.bytes_downloaded / 1024.0
        lines = [
            "## Hemeroteca — Informe de recolección RSS",
            "",
            f"- **Última comprobación (UTC):** `{self.checked_at}`",
            f"- **Duración total:** `{self.duration_seconds:.2f} s` (promedio `{self.avg_ms_per_source:.0f} ms/fuente`)",
            f"- **Despliegue necesario:** `{'Sí' if self.deploy_needed else 'No (sin cambios visibles)'}`",
            "",
            "| Métrica | Valor |",
            "| --- | ---: |",
            f"| Fuentes registradas | {self.sources_registered} |",
            f"| Fuentes activas | {self.sources_active} |",
            f"| Fuentes consultadas | {self.sources_queried} |",
            f"| Omitidas por frecuencia adaptativa | {self.sources_skipped_frequency} |",
            f"| Fuentes suspendidas | {self.sources_suspended} |",
            f"| HTTP 200 OK | {self.http_200} |",
            f"| HTTP 304 Not Modified (ahorro de ancho de banda) | {self.http_304} |",
            f"| HTTP 401/403 (restringidas) | {self.http_403} |",
            f"| HTTP 429 (límite de tasa) | {self.http_429} |",
            f"| Errores de red / 5xx | {self.network_errors} |",
            f"| Artículos nuevos | {self.articles_new} |",
            f"| Artículos duplicados omitidos | {self.articles_duplicate} |",
            f"| Bytes descargados | {kb:.1f} KiB |",
            f"| Consultas robots.txt (caché 24 h) | {self.robots_fetches} |",
            "",
        ]
        return "\n".join(lines)

    def write_github_step_summary(self) -> None:
        summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_file:
            with Path(summary_file).open("a", encoding="utf-8") as fh:
                fh.write(self.to_markdown_summary() + "\n")
