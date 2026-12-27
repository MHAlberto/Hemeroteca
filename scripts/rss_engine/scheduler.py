"""
Planificación, control de concurrencia por dominio, circuit breaker y frecuencia adaptativa:
- Agrupación de subdominios relacionados que comparten infraestructura.
- Rate limiter thread-safe basado en reloj monotónico (inyectable en pruebas).
- Circuit breaker de 3 estados (CLOSED, OPEN, HALF_OPEN) con backoff exponencial acotado.
- Parser RFC 9110 de Retry-After (segundos enteros y fecha HTTP) y Cache-Control (max-age).
- Algoritmo de frecuencia adaptativa con histéresis y respeto a restricciones del servidor.
"""

from __future__ import annotations

import ipaddress
import math
import random
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterator
from urllib.parse import urlparse

# Agrupación de dominios relacionados que comparten infraestructura editorial
INFRASTRUCTURE_GROUPS: dict[str, str] = {
    "bbci.co.uk": "bbc",
    "bbc.co.uk": "bbc",
    "bbc.com": "bbc",
    "theguardian.com": "theguardian",
    "nytimes.com": "nytimes",
    "dw.com": "dw",
    "france24.com": "france24",
    "euronews.com": "euronews",
    "elpais.com": "elpais",
    "elmundo.es": "elmundo",
    "uecdn.es": "elmundo",
    "oem.com.mx": "oem",
    "elsoldemexico.com.mx": "oem",
    "elsoldeacapulco.com.mx": "oem",
    "arstechnica.com": "condenast",
    "wired.com": "condenast",
    "washingtonpost.com": "washingtonpost",
    "dj.com": "wsj",
    "wsj.com": "wsj",
    "folha.uol.com.br": "folha",
    "uol.com.br": "folha",
}


def root_domain(hostname: str) -> str:
    host = hostname.lower().strip()
    if host.startswith("www."):
        host = host[4:]
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("com", "co", "org", "net", "gob", "gov", "edu", "ac", "ne", "or"):
        return ".".join(parts[-3:])
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def domain_group_key(url: str) -> str:
    """Devuelve la clave de grupo de dominio para limitar concurrencia y tasa conjuntamente."""
    host = (urlparse(url).hostname or "").lower().strip()
    if not host:
        return "unknown"
    rdom = root_domain(host)
    if rdom in INFRASTRUCTURE_GROUPS:
        return INFRASTRUCTURE_GROUPS[rdom]
    for suffix, group in INFRASTRUCTURE_GROUPS.items():
        if host == suffix or host.endswith(f".{suffix}"):
            return group
    return rdom


def parse_retry_after(header_value: str | None, now_utc: datetime) -> datetime | None:
    """Parsea Retry-After en segundos o como fecha HTTP (RFC 9110 §10.2.3)."""
    if not header_value:
        return None
    val = header_value.strip()
    if not val:
        return None
    if val.isdigit():
        seconds = max(0, int(val))
        return now_utc + timedelta(seconds=seconds)
    try:
        dt = parsedate_to_datetime(val)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass
    return None


def parse_cache_control_max_age(header_value: str | None) -> int | None:
    """Extrae max-age en segundos desde Cache-Control (RFC 9111)."""
    if not header_value:
        return None
    m = re.search(r"max-age\s*=\s*(\d+)", header_value, re.IGNORECASE)
    if not m:
        return None
    return int(m.group(1))


class DomainRateLimiter:
    """
    Limitador thread-safe de concurrencia y espaciado mínimo por grupo de dominio,
    usando reloj monotónico inyectable para pruebas sin esperas reales.
    """

    def __init__(
        self,
        *,
        default_max_concurrent: int = 1,
        default_min_delay_seconds: float = 3.0,
        domain_overrides: dict[str, dict[str, Any]] | None = None,
        jitter_max_seconds: float = 0.35,
        monotonic_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.default_max_concurrent = max(1, default_max_concurrent)
        self.default_min_delay_seconds = max(0.0, default_min_delay_seconds)
        self.domain_overrides = domain_overrides or {}
        self.jitter_max_seconds = max(0.0, jitter_max_seconds)
        self._monotonic = monotonic_fn
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        self._semaphores: dict[str, threading.Semaphore] = {}
        self._next_allowed: dict[str, float] = {}

    def _get_domain_limits(self, group: str, crawl_delay: float | None = None) -> tuple[int, float]:
        override = self.domain_overrides.get(group, {})
        max_conc = int(override.get("max_concurrent", self.default_max_concurrent))
        min_delay = float(override.get("min_delay_seconds", self.default_min_delay_seconds))
        if crawl_delay is not None and crawl_delay > min_delay:
            min_delay = float(crawl_delay)
        return max(1, max_conc), max(0.0, min_delay)

    @contextmanager
    def acquire(self, domain_group: str, crawl_delay: float | None = None) -> Iterator[None]:
        max_conc, min_delay = self._get_domain_limits(domain_group, crawl_delay)
        with self._lock:
            sem = self._semaphores.get(domain_group)
            if sem is None:
                sem = threading.Semaphore(max_conc)
                self._semaphores[domain_group] = sem

        sem.acquire()
        try:
            wait_seconds = 0.0
            with self._lock:
                now = self._monotonic()
                allowed_at = self._next_allowed.get(domain_group, now)
                if allowed_at > now:
                    wait_seconds = allowed_at - now
                    scheduled_start = allowed_at
                else:
                    scheduled_start = now
                jitter = random.uniform(0.0, self.jitter_max_seconds) if self.jitter_max_seconds > 0 else 0.0
                self._next_allowed[domain_group] = scheduled_start + min_delay + jitter

            if wait_seconds > 0:
                self._sleep(wait_seconds)
            yield
        finally:
            sem.release()


class DomainCircuitBreaker:
    """
    Circuit breaker persistible por grupo de dominio:
    - CLOSED: tráfico normal.
    - OPEN: solicitudes suspendidas hasta `blocked_until`.
    - HALF_OPEN: permite una única comprobación de prueba tras vencer `blocked_until`.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        base_open_minutes: int = 60,
        max_open_minutes: int = 1440,
        initial_state: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.base_open_minutes = max(1, base_open_minutes)
        self.max_open_minutes = max(base_open_minutes, max_open_minutes)
        self._lock = threading.Lock()
        self._domains: dict[str, dict[str, Any]] = {
            k: dict(v) for k, v in (initial_state or {}).items()
        }
        self._half_open_in_flight: set[str] = set()

    def export_state(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in sorted(self._domains.items())}

    def get_state(self, group: str, now_utc: datetime) -> str:
        with self._lock:
            entry = self._domains.get(group)
            if not entry:
                return "CLOSED"
            state = entry.get("state", "CLOSED")
            if state == "OPEN":
                blocked_raw = entry.get("blocked_until")
                if blocked_raw:
                    try:
                        blocked_dt = datetime.fromisoformat(blocked_raw.replace("Z", "+00:00"))
                        if now_utc >= blocked_dt:
                            return "HALF_OPEN"
                    except ValueError:
                        return "HALF_OPEN"
                return "OPEN"
            return state

    def allow_request(self, group: str, now_utc: datetime) -> tuple[bool, str | None]:
        with self._lock:
            entry = self._domains.get(group)
            if not entry or entry.get("state", "CLOSED") == "CLOSED":
                return True, None
            blocked_raw = entry.get("blocked_until")
            if blocked_raw:
                try:
                    blocked_dt = datetime.fromisoformat(blocked_raw.replace("Z", "+00:00"))
                    if now_utc < blocked_dt:
                        return False, f"Circuit breaker OPEN para {group} hasta {blocked_raw}"
                except ValueError:
                    pass
            # Transición a HALF_OPEN: solo 1 solicitud de prueba concurrente
            if group in self._half_open_in_flight:
                return False, f"Circuit breaker HALF_OPEN en prueba para {group}"
            entry["state"] = "HALF_OPEN"
            self._half_open_in_flight.add(group)
            return True, None

    def record_success(self, group: str) -> None:
        with self._lock:
            self._half_open_in_flight.discard(group)
            self._domains[group] = {
                "state": "CLOSED",
                "consecutive_failures": 0,
                "blocked_until": None,
                "last_reason": None,
            }

    def record_failure(
        self,
        group: str,
        now_utc: datetime,
        *,
        retry_after_dt: datetime | None = None,
        force_open: bool = False,
        reason: str = "",
    ) -> str | None:
        """
        Registra fallo en el dominio. Si alcanza el umbral o `force_open=True` (p. ej. HTTP 429),
        abre el circuito aplicando backoff exponencial acotado y respetando Retry-After.
        """
        with self._lock:
            self._half_open_in_flight.discard(group)
            entry = self._domains.get(group, {"state": "CLOSED", "consecutive_failures": 0})
            failures = int(entry.get("consecutive_failures", 0)) + 1
            was_half_open = entry.get("state") == "HALF_OPEN"

            if force_open or was_half_open or failures >= self.failure_threshold:
                exp_minutes = min(
                    self.max_open_minutes,
                    self.base_open_minutes * (2 ** max(0, failures - 1)),
                )
                computed_until = now_utc + timedelta(minutes=exp_minutes)
                if retry_after_dt is not None and retry_after_dt > computed_until:
                    blocked_until = retry_after_dt
                else:
                    blocked_until = computed_until
                blocked_iso = blocked_until.replace(microsecond=0).isoformat().replace("+00:00", "Z")
                self._domains[group] = {
                    "state": "OPEN",
                    "consecutive_failures": failures,
                    "blocked_until": blocked_iso,
                    "last_reason": reason[:160],
                }
                return blocked_iso

            self._domains[group] = {
                "state": "CLOSED",
                "consecutive_failures": failures,
                "blocked_until": None,
                "last_reason": reason[:160],
            }
            return None


def compute_base_interval_minutes(source: dict[str, Any], config: dict[str, Any]) -> int:
    defaults = config.get("default_poll_intervals_minutes", {})
    scope = source.get("scope", "global")
    if scope == "local":
        return int(defaults.get("local", 60))
    cats = source.get("categories") or []
    if cats:
        primary = cats[0]
        if primary in defaults:
            return int(defaults[primary])
    return int(defaults.get(scope, 60))


def compute_adaptive_interval(
    *,
    current_interval: int,
    base_interval: int,
    consecutive_unchanged: int,
    consecutive_errors: int,
    had_new_content: bool,
    server_min_minutes: int | None = None,
    config: dict[str, Any] | None = None,
) -> int:
    """
    Calcula el próximo intervalo de consulta (en minutos) con suavizado e histéresis:
    - Crece gradualmente tras `unchanged_threshold` consultas sin cambios o ante errores transitorios.
    - Se reduce suavemente si vuelven a aparecer artículos nuevos (sin oscilar bruscamente).
    - Nunca cae por debajo del mínimo editorial ni de las restricciones del servidor (Cache-Control/Retry-After).
    """
    adaptive = (config or {}).get("adaptive_polling", {})
    min_iv = max(int(adaptive.get("min_interval_minutes", 60)), base_interval)
    max_iv = int(adaptive.get("max_interval_minutes", 720))
    unchanged_threshold = int(adaptive.get("unchanged_threshold", 3))
    backoff_factor = float(adaptive.get("backoff_factor", 1.5))
    speedup_factor = float(adaptive.get("speedup_factor", 0.75))

    if server_min_minutes is not None and server_min_minutes > min_iv:
        min_iv = min(max_iv, int(server_min_minutes))

    next_iv = max(min_iv, current_interval)

    if consecutive_errors > 0:
        next_iv = int(math.ceil(next_iv * min(4.0, 2.0 ** min(consecutive_errors, 3))))
    elif had_new_content:
        next_iv = int(round(next_iv * speedup_factor))
    elif consecutive_unchanged >= unchanged_threshold:
        # Incremento escalonado suave (evita oscilar en cada ejecución)
        if consecutive_unchanged % unchanged_threshold == 0:
            next_iv = int(math.ceil(next_iv * backoff_factor))

    return max(min_iv, min(max_iv, next_iv))
