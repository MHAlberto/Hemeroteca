"""
Cumplimiento persistente de robots.txt conforme a RFC 9309 + soporte pragmático de Crawl-delay.

- Caché persistente por origen (scheme://host) con TTL de 24 horas.
- Una sola descarga de robots.txt por origen (nunca por cada canal RSS individual).
- Respeta reglas aplicables a HemerotecaBot y User-agent: *.
- Interpreta Crawl-delay cuando existe y es numérico (acotado de forma segura).
- Ante 401/403 aplica prohibición total según RFC 9309; ante 5xx/error de red aplica
  suspensión temporal prudente de 1 hora sin saturar el origen.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests

from .security import UnsafeUrlError, read_bounded_response, validate_url_target

MAX_ROBOTS_BYTES = 512 * 1024  # RFC 9309: 500 KiB límite recomendado
MAX_CRAWL_DELAY_SECONDS = 60.0
UNAVAILABLE_TTL_HOURS = 1


def extract_crawl_delay(robots_text: str, bot_name: str) -> float | None:
    """Extrae Crawl-delay aplicable al bot específico o al comodín '*' siguiendo grupos RFC 9309."""
    bot_lower = bot_name.lower()
    specific_delay: float | None = None
    wildcard_delay: float | None = None
    current_agents: list[str] = []
    in_agent_header = False

    for raw_line in robots_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            in_agent_header = False
            continue
        if ":" not in line:
            continue
        key, val = [part.strip() for part in line.split(":", 1)]
        key_l = key.lower()
        if key_l == "user-agent":
            if not in_agent_header:
                current_agents = []
                in_agent_header = True
            current_agents.append(val.lower())
        else:
            in_agent_header = False
            if key_l == "crawl-delay":
                m = re.match(r"^(\d+(?:\.\d+)?)$", val)
                if not m:
                    continue
                delay = min(MAX_CRAWL_DELAY_SECONDS, max(0.0, float(m.group(1))))
                if any(a == bot_lower or bot_lower.startswith(a) for a in current_agents if a != "*"):
                    specific_delay = delay
                elif "*" in current_agents:
                    wildcard_delay = delay

    return specific_delay if specific_delay is not None else wildcard_delay


class PersistentRobotsCache:
    """Caché persistente y thread-safe de robots.txt por origen."""

    def __init__(
        self,
        *,
        bot_name: str = "HemerotecaBot",
        user_agent: str = "HemerotecaBot/2.0 (+https://mhalberto.github.io/Hemeroteca/bot/; RSS aggregator)",
        ttl_hours: int = 24,
        timeout: tuple[float, float] = (4.0, 6.0),
        allow_private_ips: bool = False,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.bot_name = bot_name
        self.user_agent = user_agent
        self.ttl_hours = ttl_hours
        self.timeout = timeout
        self.allow_private_ips = allow_private_ips
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._origin_locks: dict[str, threading.Lock] = {}
        self._entries: dict[str, dict[str, Any]] = {}
        self._parsers: dict[str, RobotFileParser | None] = {}
        self.fetched_this_run = 0

    @classmethod
    def load(cls, path: Path, **kwargs: Any) -> "PersistentRobotsCache":
        instance = cls(**kwargs)
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                entries = raw.get("origins", {}) if isinstance(raw, dict) else {}
                if isinstance(entries, dict):
                    instance._entries = entries
            except Exception:
                # Si el caché de robots está corrupto, regenerar limpiamente (no es historial)
                instance._entries = {}
        return instance

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "updated_at": self._now().replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                "ttl_hours": self.ttl_hours,
                "origins": dict(sorted(self._entries.items())),
            }

    def _is_entry_fresh(self, entry: dict[str, Any]) -> bool:
        expires_raw = entry.get("expires_at")
        if not expires_raw:
            return False
        try:
            exp = datetime.fromisoformat(str(expires_raw).replace("Z", "+00:00"))
            return self._now() < exp
        except ValueError:
            return False

    def _build_parser(self, origin: str, entry: dict[str, Any]) -> RobotFileParser | None:
        policy = entry.get("policy")
        if policy == "allow_all":
            return None
        parser = RobotFileParser()
        parser.set_url(f"{origin}/robots.txt")
        if policy in ("disallow_all", "temporary_suspend"):
            parser.parse(["User-agent: *", "Disallow: /"])
            return parser
        text = entry.get("raw_text") or ""
        parser.parse(text.splitlines())
        return parser

    def _fetch_origin(self, origin: str, session: requests.Session) -> dict[str, Any]:
        robots_url = f"{origin}/robots.txt"
        now = self._now()
        now_iso = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        normal_exp = (now + timedelta(hours=self.ttl_hours)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        short_exp = (now + timedelta(hours=UNAVAILABLE_TTL_HOURS)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

        resp: requests.Response | None = None
        try:
            validate_url_target(robots_url, allow_private_ips=self.allow_private_ips)
            resp = session.get(
                robots_url,
                headers={"User-Agent": self.user_agent},
                timeout=self.timeout,
                allow_redirects=True,
                stream=True,
                verify=True,
            )
            with self._lock:
                self.fetched_this_run += 1

            status = resp.status_code
            if status == 200:
                body_bytes, _ = read_bounded_response(
                    resp,
                    max_compressed_bytes=MAX_ROBOTS_BYTES,
                    max_decompressed_bytes=MAX_ROBOTS_BYTES,
                )
                text = body_bytes.decode("utf-8", errors="replace")
                delay = extract_crawl_delay(text, self.bot_name)
                return {
                    "policy": "rules",
                    "http_status": 200,
                    "crawl_delay": delay,
                    "raw_text": text,
                    "fetched_at": now_iso,
                    "expires_at": normal_exp,
                    "reason": None,
                }
            if status == 204:
                return {
                    "policy": "allow_all",
                    "http_status": 204,
                    "crawl_delay": None,
                    "raw_text": "",
                    "fetched_at": now_iso,
                    "expires_at": normal_exp,
                    "reason": None,
                }
            if status in (401, 403):
                return {
                    "policy": "disallow_all",
                    "http_status": status,
                    "crawl_delay": None,
                    "raw_text": "",
                    "fetched_at": now_iso,
                    "expires_at": normal_exp,
                    "reason": f"robots.txt devolvió HTTP {status} (restricción completa según RFC 9309)",
                }
            if status in (404, 410):
                return {
                    "policy": "allow_all",
                    "http_status": status,
                    "crawl_delay": None,
                    "raw_text": "",
                    "fetched_at": now_iso,
                    "expires_at": normal_exp,
                    "reason": None,
                }
            # 5xx u otro error temporal: suspensión prudente durante 1 hora
            return {
                "policy": "temporary_suspend",
                "http_status": status,
                "crawl_delay": None,
                "raw_text": "",
                "fetched_at": now_iso,
                "expires_at": short_exp,
                "reason": f"robots.txt no disponible temporalmente (HTTP {status}); suspensión prudente",
            }
        except UnsafeUrlError as exc:
            return {
                "policy": "disallow_all",
                "http_status": 0,
                "crawl_delay": None,
                "raw_text": "",
                "fetched_at": now_iso,
                "expires_at": normal_exp,
                "reason": str(exc),
            }
        except requests.RequestException as exc:
            return {
                "policy": "temporary_suspend",
                "http_status": 0,
                "crawl_delay": None,
                "raw_text": "",
                "fetched_at": now_iso,
                "expires_at": short_exp,
                "reason": f"Error de red al consultar robots.txt: {str(exc)[:120]}",
            }
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass

    def check(self, url: str, session: requests.Session) -> tuple[bool, float | None, str | None]:
        """
        Comprueba si la URL está permitida para HemerotecaBot.
        Devuelve (permitido, crawl_delay_segundos, motivo_de_exclusion).
        """
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return False, None, "URL inválida"
        origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"

        with self._lock:
            origin_lock = self._origin_locks.get(origin)
            if origin_lock is None:
                origin_lock = threading.Lock()
                self._origin_locks[origin] = origin_lock

        # Single-flight por origen: evita que varios hilos descarguen el mismo robots.txt a la vez
        with origin_lock:
            with self._lock:
                entry = self._entries.get(origin)
                if entry is not None and self._is_entry_fresh(entry):
                    parser = self._parsers.get(origin)
                    if origin not in self._parsers:
                        parser = self._build_parser(origin, entry)
                        self._parsers[origin] = parser
                    allowed = True if parser is None else parser.can_fetch(self.bot_name, url)
                    reason = None if allowed else (entry.get("reason") or f"Prohibido por {origin}/robots.txt")
                    return allowed, entry.get("crawl_delay"), reason

            new_entry = self._fetch_origin(origin, session)
            parser = self._build_parser(origin, new_entry)
            with self._lock:
                self._entries[origin] = new_entry
                self._parsers[origin] = parser
            allowed = True if parser is None else parser.can_fetch(self.bot_name, url)
            reason = None if allowed else (new_entry.get("reason") or f"Prohibido por {origin}/robots.txt")
            return allowed, new_entry.get("crawl_delay"), reason
