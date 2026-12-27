"""
Cliente HTTP profesional para RSS/Atom con:
- Sesiones reutilizables aisladas por hilo trabajador (thread-local).
- Peticiones condicionales RFC 9110/9111 (ETag / Last-Modified / If-None-Match / If-Modified-Since / 304).
- Máquina de estados explícita para 200, 304, 301/308, 401/403, 404, 410, 429, 5xx y páginas CAPTCHA.
- Seguimiento manual de redirecciones validando cada salto contra SSRF.
- Descarga acotada contra bombas de compresión y verificación anti-XXE antes de devolver XML.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urljoin

import requests

from .robots import PersistentRobotsCache
from .scheduler import (
    DomainCircuitBreaker,
    DomainRateLimiter,
    domain_group_key,
    parse_cache_control_max_age,
    parse_retry_after,
)
from .security import (
    ResponseTooLargeError,
    UnsafeUrlError,
    UnsafeXmlError,
    assert_safe_xml_bytes,
    read_bounded_response,
    validate_url_target,
)

REDIRECT_STATUSES = {301, 302, 303, 307, 308}
PERMANENT_REDIRECTS = {301, 308}
TRANSIENT_SERVER_ERRORS = {500, 502, 503, 504}

_PROTECTION_PATTERNS = re.compile(
    r"(cf-browser-verification|challenges\.cloudflare\.com|just a moment\.\.\.|"
    r"captcha|g-recaptcha|hcaptcha|px-captcha|access denied|attention required! \| cloudflare)",
    re.IGNORECASE,
)


@dataclass
class FetchOutcome:
    outcome: str  # "ok_200" | "not_modified_304" | "suspended_auth" | "possibly_removed_404" | "gone_410" | "rate_limited_429" | "suspended_protection" | "robots_disallowed" | "circuit_open" | "transient_error" | "security_error"
    http_status: int | None = None
    content: bytes = b""
    bytes_downloaded: int = 0
    elapsed_ms: int = 0
    etag: str | None = None
    last_modified: str | None = None
    cache_max_age_seconds: int | None = None
    retry_after_dt: datetime | None = None
    permanent_redirect_url: str | None = None
    final_url: str | None = None
    error: str | None = None


def looks_like_protection_or_html(content: bytes, content_type: str) -> tuple[bool, str | None]:
    """Detecta páginas CAPTCHA/Cloudflare o HTML no-RSS devueltas con HTTP 200."""
    head = content[:8192].decode("utf-8", errors="ignore")
    head_l = head.lstrip().lower()
    is_xml_start = any(tok in head_l[:400] for tok in ("<?xml", "<rss", "<feed", "<rdf:rdf"))
    if is_xml_start:
        return False, None
    if _PROTECTION_PATTERNS.search(head):
        return True, "Página de protección anti-bot / CAPTCHA detectada en lugar de RSS"
    ct = (content_type or "").lower()
    if "text/html" in ct or head_l.startswith(("<!doctype html", "<html")):
        return True, "El servidor devolvió HTML en lugar de un canal RSS/Atom válido"
    return False, None


class ThreadLocalSessionPool:
    """Mantiene una sesión requests.Session aislada por cada hilo trabajador para reusar keep-alive."""

    def __init__(self) -> None:
        self._local = threading.local()
        self._lock = threading.Lock()
        self._all_sessions: list[requests.Session] = []

    def get(self) -> requests.Session:
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            self._local.session = sess
            with self._lock:
                self._all_sessions.append(sess)
        return sess

    def close_all(self) -> None:
        with self._lock:
            for sess in self._all_sessions:
                try:
                    sess.close()
                except Exception:
                    pass
            self._all_sessions.clear()


def fetch_feed_conditional(
    *,
    url: str,
    user_agent: str,
    etag: str | None = None,
    last_modified: str | None = None,
    session: requests.Session,
    robots: PersistentRobotsCache | None = None,
    rate_limiter: DomainRateLimiter | None = None,
    circuit_breaker: DomainCircuitBreaker | None = None,
    connect_timeout: float = 6.0,
    read_timeout: float = 12.0,
    max_retries: int = 1,
    max_redirects: int = 5,
    max_compressed_bytes: int = 5 * 1024 * 1024,
    max_decompressed_bytes: int = 10 * 1024 * 1024,
    allow_private_ips: bool = False,
    now_fn: Callable[[], datetime] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> FetchOutcome:
    """
    Ejecuta una solicitud condicional segura de un canal RSS/Atom siguiendo la máquina de estados HTTP.
    """
    now_utc = (now_fn or (lambda: datetime.now(timezone.utc)))()
    group = domain_group_key(url)

    # 1. Circuit breaker del dominio
    if circuit_breaker is not None:
        allowed_cb, cb_reason = circuit_breaker.allow_request(group, now_utc)
        if not allowed_cb:
            return FetchOutcome(outcome="circuit_open", error=cb_reason)

    # 2. Validación de URL inicial contra SSRF
    try:
        current_url, _ = validate_url_target(url, allow_private_ips=allow_private_ips)
    except UnsafeUrlError as exc:
        return FetchOutcome(outcome="security_error", error=str(exc))

    # 3. Verificación robots.txt (RFC 9309 + Crawl-delay)
    crawl_delay: float | None = None
    if robots is not None:
        allowed_robots, crawl_delay, robots_reason = robots.check(current_url, session)
        if not allowed_robots:
            return FetchOutcome(outcome="robots_disallowed", error=robots_reason)

    req_headers: dict[str, str] = {
        "User-Agent": user_agent,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
    }
    if etag:
        req_headers["If-None-Match"] = etag
    if last_modified:
        req_headers["If-Modified-Since"] = last_modified

    t0 = time.monotonic()
    permanent_redirect_url: str | None = None

    def _single_attempt() -> FetchOutcome:
        nonlocal permanent_redirect_url
        target_url = current_url
        redirects_followed = 0

        while True:
            ctx = rate_limiter.acquire(domain_group_key(target_url), crawl_delay=crawl_delay) if rate_limiter else None
            if ctx is not None:
                ctx.__enter__()
            try:
                resp = session.get(
                    target_url,
                    headers=req_headers,
                    timeout=(connect_timeout, read_timeout),
                    allow_redirects=False,
                    stream=True,
                    verify=True,
                )
            finally:
                if ctx is not None:
                    ctx.__exit__(None, None, None)

            status = resp.status_code
            elapsed = int((time.monotonic() - t0) * 1000)

            # Manejo manual y validado de redirecciones
            if status in REDIRECT_STATUSES:
                location = resp.headers.get("Location")
                resp.close()
                if not location:
                    return FetchOutcome(
                        outcome="transient_error",
                        http_status=status,
                        elapsed_ms=elapsed,
                        error=f"HTTP {status} sin cabecera Location",
                    )
                redirects_followed += 1
                if redirects_followed > max_redirects:
                    return FetchOutcome(
                        outcome="security_error",
                        http_status=status,
                        elapsed_ms=elapsed,
                        error=f"Límite de {max_redirects} redirecciones excedido",
                    )
                next_url = urljoin(target_url, location.strip())
                try:
                    next_url, _ = validate_url_target(next_url, allow_private_ips=allow_private_ips)
                except UnsafeUrlError as exc:
                    return FetchOutcome(
                        outcome="security_error",
                        http_status=status,
                        elapsed_ms=elapsed,
                        error=f"Redirección insegura bloqueada: {exc}",
                    )
                if robots is not None:
                    ok_r, _, reason_r = robots.check(next_url, session)
                    if not ok_r:
                        return FetchOutcome(
                            outcome="robots_disallowed",
                            http_status=status,
                            elapsed_ms=elapsed,
                            error=reason_r,
                        )
                if status in PERMANENT_REDIRECTS and redirects_followed == 1:
                    permanent_redirect_url = next_url
                target_url = next_url
                continue

            # HTTP 304 Not Modified — éxito sin descargar ni reprocesar XML
            if status == 304:
                resp.close()
                if circuit_breaker is not None:
                    circuit_breaker.record_success(group)
                return FetchOutcome(
                    outcome="not_modified_304",
                    http_status=304,
                    bytes_downloaded=0,
                    elapsed_ms=elapsed,
                    etag=resp.headers.get("ETag") or etag,
                    last_modified=resp.headers.get("Last-Modified") or last_modified,
                    cache_max_age_seconds=parse_cache_control_max_age(resp.headers.get("Cache-Control")),
                    permanent_redirect_url=permanent_redirect_url,
                    final_url=target_url,
                )

            # HTTP 200 OK
            if status == 200:
                try:
                    body, wire_bytes = read_bounded_response(
                        resp,
                        max_compressed_bytes=max_compressed_bytes,
                        max_decompressed_bytes=max_decompressed_bytes,
                    )
                except ResponseTooLargeError as exc:
                    return FetchOutcome(
                        outcome="security_error",
                        http_status=200,
                        elapsed_ms=elapsed,
                        error=str(exc),
                    )
                finally:
                    resp.close()

                is_prot, prot_reason = looks_like_protection_or_html(body, resp.headers.get("Content-Type", ""))
                if is_prot:
                    return FetchOutcome(
                        outcome="suspended_protection",
                        http_status=200,
                        bytes_downloaded=wire_bytes,
                        elapsed_ms=elapsed,
                        error=prot_reason,
                        final_url=target_url,
                    )

                try:
                    assert_safe_xml_bytes(body)
                except UnsafeXmlError as exc:
                    return FetchOutcome(
                        outcome="security_error",
                        http_status=200,
                        bytes_downloaded=wire_bytes,
                        elapsed_ms=elapsed,
                        error=str(exc),
                        final_url=target_url,
                    )

                if circuit_breaker is not None:
                    circuit_breaker.record_success(group)
                return FetchOutcome(
                    outcome="ok_200",
                    http_status=200,
                    content=body,
                    bytes_downloaded=wire_bytes,
                    elapsed_ms=elapsed,
                    etag=resp.headers.get("ETag"),
                    last_modified=resp.headers.get("Last-Modified"),
                    cache_max_age_seconds=parse_cache_control_max_age(resp.headers.get("Cache-Control")),
                    permanent_redirect_url=permanent_redirect_url,
                    final_url=target_url,
                )

            # HTTP 401 / 403 — suspender para revisión manual, sin reintentos ni evasión
            if status in (401, 403):
                resp.close()
                return FetchOutcome(
                    outcome="suspended_auth",
                    http_status=status,
                    elapsed_ms=elapsed,
                    error=f"Acceso restringido (HTTP {status}); requiere revisión manual",
                    final_url=target_url,
                )

            # HTTP 404 — posiblemente eliminada
            if status == 404:
                resp.close()
                return FetchOutcome(
                    outcome="possibly_removed_404",
                    http_status=404,
                    elapsed_ms=elapsed,
                    error="Recurso no encontrado (HTTP 404)",
                    final_url=target_url,
                )

            # HTTP 410 Gone — desactivar definitivamente
            if status == 410:
                resp.close()
                return FetchOutcome(
                    outcome="gone_410",
                    http_status=410,
                    elapsed_ms=elapsed,
                    error="Recurso eliminado permanentemente (HTTP 410 Gone)",
                    final_url=target_url,
                )

            # HTTP 429 Too Many Requests — respetar Retry-After y abrir circuit breaker del dominio
            if status == 429:
                retry_after = parse_retry_after(resp.headers.get("Retry-After"), now_utc)
                resp.close()
                if circuit_breaker is not None:
                    circuit_breaker.record_failure(
                        group,
                        now_utc,
                        retry_after_dt=retry_after,
                        force_open=True,
                        reason="HTTP 429 Too Many Requests",
                    )
                return FetchOutcome(
                    outcome="rate_limited_429",
                    http_status=429,
                    elapsed_ms=elapsed,
                    retry_after_dt=retry_after,
                    error="Límite de solicitudes excedido (HTTP 429)",
                    final_url=target_url,
                )

            # HTTP 5xx u otro error transitorio
            retry_after = parse_retry_after(resp.headers.get("Retry-After"), now_utc)
            resp.close()
            return FetchOutcome(
                outcome="transient_error",
                http_status=status,
                elapsed_ms=elapsed,
                retry_after_dt=retry_after,
                error=f"Error HTTP {status}",
                final_url=target_url,
            )

    last_outcome: FetchOutcome | None = None
    for attempt in range(max_retries + 1):
        try:
            outcome = _single_attempt()
            last_outcome = outcome
            # Solo reintentar errores transitorios 5xx cuando Retry-After no pide espera larga
            should_retry = (
                outcome.outcome == "transient_error"
                and (outcome.http_status in TRANSIENT_SERVER_ERRORS)
                and attempt < max_retries
                and (
                    outcome.retry_after_dt is None
                    or (outcome.retry_after_dt - now_utc).total_seconds() <= 5
                )
            )
            if not should_retry:
                if outcome.outcome == "transient_error" and circuit_breaker is not None:
                    circuit_breaker.record_failure(
                        group,
                        now_utc,
                        retry_after_dt=outcome.retry_after_dt,
                        reason=outcome.error or "Error transitorio",
                    )
                return outcome
            sleep_fn(1.5 * (attempt + 1))
        except requests.RequestException as exc:
            elapsed = int((time.monotonic() - t0) * 1000)
            last_outcome = FetchOutcome(
                outcome="transient_error",
                http_status=None,
                elapsed_ms=elapsed,
                error=f"Error de red: {str(exc)[:180]}",
            )
            if attempt >= max_retries:
                if circuit_breaker is not None:
                    circuit_breaker.record_failure(group, now_utc, reason=last_outcome.error or "Red")
                return last_outcome
            sleep_fn(1.5 * (attempt + 1))

    return last_outcome or FetchOutcome(outcome="transient_error", error="Error desconocido")
