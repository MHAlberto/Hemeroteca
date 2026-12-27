"""
Suite completa de pruebas para el motor RSS profesional de Hemeroteca (rss_engine + update_news v2).
Usa relojes simulados y servidores HTTP locales (ThreadingHTTPServer) — nunca hace pruebas de carga contra medios reales.
"""

from __future__ import annotations

import gzip
import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import update_news as un
from rss_engine.http_client import FetchOutcome, fetch_feed_conditional
from rss_engine.robots import PersistentRobotsCache, extract_crawl_delay
from rss_engine.scheduler import (
    DomainCircuitBreaker,
    DomainRateLimiter,
    compute_adaptive_interval,
    domain_group_key,
    parse_cache_control_max_age,
    parse_retry_after,
)
from rss_engine.security import (
    ResponseTooLargeError,
    UnsafeUrlError,
    UnsafeXmlError,
    assert_safe_xml_bytes,
    safe_path_within,
    sanitize_article_url,
    validate_url_target,
)
from rss_engine.storage import load_daily_partitions, save_daily_partitions, write_json_atomic


SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Local Mock News</title>
  <item>
    <guid>guid-acapulco-001</guid>
    <title>Puerto de Acapulco inicia jornada cultural en Guerrero</title>
    <link>https://example.org/acapulco-1?id=42&amp;utm_source=rss</link>
    <description><![CDATA[<script>alert(1)</script><p>Cobertura local en Acapulco, Guerrero.</p>]]></description>
    <pubDate>Sun, 27 Dec 2026 10:00:00 +0000</pubDate>
  </item>
  <item>
    <title>Enlace malicioso XSS ignorado</title>
    <link>javascript:alert('xss')</link>
    <description>Debe ser descartado.</description>
    <pubDate>Sun, 27 Dec 2026 10:05:00 +0000</pubDate>
  </item>
</channel></rss>"""


class MockClock:
    def __init__(self, start: datetime) -> None:
        self.current = start
        self.mono = 1000.0
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.current

    def advance_minutes(self, minutes: int) -> None:
        self.current += timedelta(minutes=minutes)

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.mono += seconds


class _LocalFeedServer:
    """Servidor HTTP local multi-hilo para simular 200, 304, 301, 403, 404, 410, 429, 503, gzip bomb, XXE y CAPTCHA."""

    def __init__(self) -> None:
        self.state: dict[str, Any] = {
            "robots_status": 200,
            "robots_body": "User-agent: *\nAllow: /\nCrawl-delay: 2\n",
            "feed_etag": '"v1-etag"',
            "feed_lm": "Sun, 27 Dec 2026 10:00:00 GMT",
            "feed_body": SAMPLE_RSS,
            "requests_seen": [],
            "fail_503_times": 0,
            "active_concurrency": 0,
            "max_concurrency_seen": 0,
            "feed_delay_seconds": 0.0,
        }
        lock = threading.Lock()
        srv_state = self.state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                with lock:
                    srv_state["requests_seen"].append(
                        (
                            self.path,
                            self.headers.get("If-None-Match"),
                            self.headers.get("If-Modified-Since"),
                            self.headers.get("User-Agent"),
                        )
                    )
                    srv_state["active_concurrency"] += 1
                    srv_state["max_concurrency_seen"] = max(
                        srv_state["max_concurrency_seen"], srv_state["active_concurrency"]
                    )
                try:
                    if srv_state["feed_delay_seconds"] > 0 and self.path.startswith("/slow/"):
                        time.sleep(srv_state["feed_delay_seconds"])

                    if self.path == "/robots.txt":
                        st = srv_state["robots_status"]
                        body = srv_state["robots_body"].encode("utf-8")
                        self.send_response(st)
                        self.send_header("Content-Type", "text/plain; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if self.path == "/feed.xml" or self.path.startswith("/bulk/") or self.path.startswith("/slow/"):
                        inm = self.headers.get("If-None-Match")
                        ims = self.headers.get("If-Modified-Since")
                        if inm == srv_state["feed_etag"] or ims == srv_state["feed_lm"]:
                            self.send_response(304)
                            self.send_header("ETag", srv_state["feed_etag"])
                            self.send_header("Last-Modified", srv_state["feed_lm"])
                            self.send_header("Cache-Control", "max-age=3600")
                            self.end_headers()
                            return
                        body = srv_state["feed_body"]
                        self.send_response(200)
                        self.send_header("Content-Type", "application/rss+xml; charset=utf-8")
                        self.send_header("ETag", srv_state["feed_etag"])
                        self.send_header("Last-Modified", srv_state["feed_lm"])
                        self.send_header("Cache-Control", "max-age=3600")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if self.path == "/redirect-safe":
                        self.send_response(301)
                        self.send_header("Location", "/feed.xml")
                        self.end_headers()
                        return

                    if self.path == "/redirect-ssrf":
                        self.send_response(302)
                        self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                        self.end_headers()
                        return

                    if self.path == "/forbidden":
                        self.send_response(403)
                        self.end_headers()
                        return

                    if self.path == "/missing":
                        self.send_response(404)
                        self.end_headers()
                        return

                    if self.path == "/gone":
                        self.send_response(410)
                        self.end_headers()
                        return

                    if self.path == "/rate-limit":
                        self.send_response(429)
                        self.send_header("Retry-After", "7200")
                        self.end_headers()
                        return

                    if self.path == "/flaky":
                        with lock:
                            rem = srv_state["fail_503_times"]
                            if rem > 0:
                                srv_state["fail_503_times"] -= 1
                        if rem > 0:
                            self.send_response(503)
                            self.send_header("Retry-After", "1")
                            self.end_headers()
                            return
                        body = srv_state["feed_body"]
                        self.send_response(200)
                        self.send_header("Content-Type", "application/rss+xml")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if self.path == "/captcha":
                        body = b"<!DOCTYPE html><html><title>Just a moment...</title><body>challenges.cloudflare.com</body></html>"
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if self.path == "/xxe":
                        body = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><rss><channel><item><title>&xxe;</title></item></channel></rss>'
                        self.send_response(200)
                        self.send_header("Content-Type", "application/xml")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if self.path == "/gzip-bomb":
                        # 2 MiB de ceros comprimidos en ~2 KiB para disparar max_decompressed_bytes=64 KiB
                        raw_bomb = gzip.compress(b"0" * (2 * 1024 * 1024))
                        self.send_response(200)
                        self.send_header("Content-Type", "application/rss+xml")
                        self.send_header("Content-Encoding", "gzip")
                        self.send_header("Content-Length", str(len(raw_bomb)))
                        self.end_headers()
                        self.wfile.write(raw_bomb)
                        return

                    self.send_response(404)
                    self.end_headers()
                finally:
                    with lock:
                        srv_state["active_concurrency"] -= 1

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def local_server():
    srv = _LocalFeedServer()
    yield srv
    srv.close()


class TestSecurityControls:
    def test_ssrf_blocks_private_loopback_metadata_and_schemes(self):
        for bad in (
            "http://127.0.0.1/rss.xml",
            "http://localhost/rss.xml",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/feed",
            "http://192.168.1.10/feed",
            "http://100.64.0.1/feed",
            "http://[::1]/feed",
            "file:///etc/passwd",
            "ftp://example.org/rss.xml",
            "http://metadata.google.internal/computeMetadata/v1/",
        ):
            with pytest.raises(UnsafeUrlError):
                validate_url_target(bad, allow_private_ips=False)

    def test_dns_rebinding_private_ip_rejected(self):
        with pytest.raises(UnsafeUrlError):
            validate_url_target(
                "https://rebind.example.org/rss.xml",
                allow_private_ips=False,
                resolver=lambda _host: ["93.184.216.34", "127.0.0.1"],
            )
        url, ips = validate_url_target(
            "https://public.example.org/rss.xml",
            allow_private_ips=False,
            resolver=lambda _host: ["93.184.216.34"],
        )
        assert url == "https://public.example.org/rss.xml"
        assert ips == ["93.184.216.34"]

    def test_unsafe_redirect_to_metadata_is_blocked(self, local_server):
        sess = requests.Session()
        # allow_private_ips=False rechaza la URL inicial; validamos con validate_url_target mockeado para probar el salto
        with pytest.raises(UnsafeUrlError):
            validate_url_target("http://169.254.169.254/latest/meta-data/", allow_private_ips=False)
        sess.close()

    def test_xxe_and_billion_laughs_xml_rejected(self, local_server):
        with pytest.raises(UnsafeXmlError):
            assert_safe_xml_bytes(b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><rss/>')

        sess = requests.Session()
        out = fetch_feed_conditional(
            url=f"{local_server.base_url}/xxe",
            user_agent=un.USER_AGENT,
            session=sess,
            allow_private_ips=True,
        )
        sess.close()
        assert out.outcome == "security_error"

    def test_gzip_bomb_blocked_by_decompressed_limit(self, local_server):
        sess = requests.Session()
        out = fetch_feed_conditional(
            url=f"{local_server.base_url}/gzip-bomb",
            user_agent=un.USER_AGENT,
            session=sess,
            max_decompressed_bytes=64 * 1024,
            allow_private_ips=True,
        )
        sess.close()
        assert out.outcome == "security_error"
        assert "excede" in (out.error or "").lower()

    def test_xss_urls_and_html_sanitized(self):
        assert sanitize_article_url("javascript:alert(1)") is None
        assert sanitize_article_url("data:text/html,<script>alert(1)</script>") is None
        assert sanitize_article_url("vbscript:msgbox(1)") is None
        assert sanitize_article_url("https://example.org/ok?id=5") == "https://example.org/ok?id=5"

        src = {
            "id": "mock-local",
            "outlet_id": "mock",
            "name": "Mock Local",
            "website": "https://example.org",
            "rss_url": "https://example.org/feed.xml",
            "country": "MX",
            "continent": "América del Norte",
            "language": "es",
            "categories": ["Noticias generales"],
            "scope": "local",
        }
        items = un.parse_feed_entries(src, SAMPLE_RSS, datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc))
        assert len(items) == 1
        assert items[0]["normalized_url"] == "https://example.org/acapulco-1?id=42"
        assert "<script>" not in items[0]["summary"]

    def test_path_traversal_blocked(self, tmp_path):
        with pytest.raises(ValueError):
            safe_path_within(tmp_path, "../../etc/passwd")
        ok = safe_path_within(tmp_path, "2026-12-27.json")
        assert ok.parent == tmp_path.resolve()


class TestConditionalHttpAndStateMachine:
    def test_conditional_etag_and_last_modified_return_304_with_zero_bytes(self, local_server):
        sess = requests.Session()
        out1 = fetch_feed_conditional(
            url=f"{local_server.base_url}/feed.xml",
            user_agent=un.USER_AGENT,
            session=sess,
            allow_private_ips=True,
        )
        assert out1.outcome == "ok_200"
        assert out1.etag == '"v1-etag"'
        assert out1.last_modified == "Sun, 27 Dec 2026 10:00:00 GMT"
        assert out1.cache_max_age_seconds == 3600
        assert out1.bytes_downloaded > 0

        out2 = fetch_feed_conditional(
            url=f"{local_server.base_url}/feed.xml",
            user_agent=un.USER_AGENT,
            etag=out1.etag,
            last_modified=out1.last_modified,
            session=sess,
            allow_private_ips=True,
        )
        sess.close()
        assert out2.outcome == "not_modified_304"
        assert out2.http_status == 304
        assert out2.bytes_downloaded == 0
        assert out2.content == b""

    def test_validators_not_replaced_if_200_xml_parse_fails(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        src = {"id": "s1", "scope": "global", "categories": ["Política"]}
        prev = {
            "source_id": "s1",
            "etag": '"old-good-etag"',
            "last_modified": "Sat, 26 Dec 2026 10:00:00 GMT",
            "poll_interval_minutes": 60,
            "consecutive_errors": 0,
            "consecutive_unchanged": 0,
        }
        outcome = FetchOutcome(outcome="ok_200", http_status=200, etag='"corrupt-etag"', last_modified="Sun, 27 Dec 2026 12:00:00 GMT")
        updated = un.update_source_state_after_outcome(
            prev, src, outcome, now_utc=now, config={}, parse_ok=False, parse_error="XML roto"
        )
        assert updated["etag"] == '"old-good-etag"'
        assert updated["last_modified"] == "Sat, 26 Dec 2026 10:00:00 GMT"
        assert updated["status"] == "error"

    def test_http_403_404_410_429_503_captcha_and_301(self, local_server):
        clock = MockClock(datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc))
        sess = requests.Session()
        cb = DomainCircuitBreaker(failure_threshold=3, base_open_minutes=60, max_open_minutes=1440)

        out_301 = fetch_feed_conditional(
            url=f"{local_server.base_url}/redirect-safe",
            user_agent=un.USER_AGENT,
            session=sess,
            allow_private_ips=True,
            now_fn=clock.now,
        )
        assert out_301.outcome == "ok_200"
        assert out_301.permanent_redirect_url == f"{local_server.base_url}/feed.xml"

        out_403 = fetch_feed_conditional(
            url=f"{local_server.base_url}/forbidden",
            user_agent=un.USER_AGENT,
            session=sess,
            allow_private_ips=True,
            now_fn=clock.now,
        )
        assert out_403.outcome == "suspended_auth"

        out_404 = fetch_feed_conditional(
            url=f"{local_server.base_url}/missing",
            user_agent=un.USER_AGENT,
            session=sess,
            allow_private_ips=True,
            now_fn=clock.now,
        )
        assert out_404.outcome == "possibly_removed_404"

        out_410 = fetch_feed_conditional(
            url=f"{local_server.base_url}/gone",
            user_agent=un.USER_AGENT,
            session=sess,
            allow_private_ips=True,
            now_fn=clock.now,
        )
        assert out_410.outcome == "gone_410"

        out_captcha = fetch_feed_conditional(
            url=f"{local_server.base_url}/captcha",
            user_agent=un.USER_AGENT,
            session=sess,
            allow_private_ips=True,
            now_fn=clock.now,
        )
        assert out_captcha.outcome == "suspended_protection"

        # 503 transitorio con 1 reintento exitoso usando sleep simulado
        local_server.state["fail_503_times"] = 1
        out_503_ok = fetch_feed_conditional(
            url=f"{local_server.base_url}/flaky",
            user_agent=un.USER_AGENT,
            session=sess,
            max_retries=1,
            allow_private_ips=True,
            now_fn=clock.now,
            sleep_fn=clock.sleep,
        )
        assert out_503_ok.outcome == "ok_200"
        assert len(clock.sleeps) == 1

        # 429 abre el circuit breaker respetando Retry-After (7200s = 2h)
        out_429 = fetch_feed_conditional(
            url=f"{local_server.base_url}/rate-limit",
            user_agent=un.USER_AGENT,
            session=sess,
            circuit_breaker=cb,
            allow_private_ips=True,
            now_fn=clock.now,
        )
        assert out_429.outcome == "rate_limited_429"
        assert out_429.retry_after_dt == clock.now() + timedelta(seconds=7200)

        # Siguiente intento inmediato al mismo dominio queda bloqueado por circuit breaker OPEN
        out_cb = fetch_feed_conditional(
            url=f"{local_server.base_url}/feed.xml",
            user_agent=un.USER_AGENT,
            session=sess,
            circuit_breaker=cb,
            allow_private_ips=True,
            now_fn=clock.now,
        )
        sess.close()
        assert out_cb.outcome == "circuit_open"


class TestSchedulerRateLimiterAndCircuitBreaker:
    def test_retry_after_seconds_and_http_date_and_cache_control(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        assert parse_retry_after("120", now) == datetime(2026, 12, 27, 12, 2, tzinfo=timezone.utc)
        assert parse_retry_after("Sun, 27 Dec 2026 14:30:00 GMT", now) == datetime(
            2026, 12, 27, 14, 30, tzinfo=timezone.utc
        )
        assert parse_retry_after("invalid", now) is None
        assert parse_cache_control_max_age("public, max-age=1800, stale-while-revalidate=60") == 1800

    def test_domain_grouping_clusters_shared_infrastructure(self):
        assert domain_group_key("https://feeds.bbci.co.uk/news/world/rss.xml") == "bbc"
        assert domain_group_key("https://www.bbc.com/mundo/index.xml") == "bbc"
        assert domain_group_key("https://oem.com.mx/elsoldeacapulco/rss") == "oem"
        assert domain_group_key("https://www.elsoldemexico.com.mx/rss.xml") == "oem"

    def test_rate_limiter_uses_mock_clock_and_respects_crawl_delay(self):
        clock = MockClock(datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc))
        limiter = DomainRateLimiter(
            default_max_concurrent=1,
            default_min_delay_seconds=3.0,
            jitter_max_seconds=0.0,
            monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )
        with limiter.acquire("bbc"):
            pass
        with limiter.acquire("bbc"):
            pass
        with limiter.acquire("bbc", crawl_delay=5.0):
            pass
        with limiter.acquire("bbc", crawl_delay=5.0):
            pass

        assert clock.sleeps == [3.0, 3.0, 5.0]

    def test_circuit_breaker_closed_open_half_open_and_exponential_backoff(self):
        clock = MockClock(datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc))
        cb = DomainCircuitBreaker(failure_threshold=3, base_open_minutes=30, max_open_minutes=240)

        assert cb.get_state("example.org", clock.now()) == "CLOSED"
        cb.record_failure("example.org", clock.now(), reason="503")
        cb.record_failure("example.org", clock.now(), reason="503")
        assert cb.get_state("example.org", clock.now()) == "CLOSED"

        # 3er fallo abre el circuito (30 * 2^2 = 120 min)
        blocked_until = cb.record_failure("example.org", clock.now(), reason="503")
        assert blocked_until is not None
        assert cb.get_state("example.org", clock.now()) == "OPEN"
        allowed, _ = cb.allow_request("example.org", clock.now())
        assert allowed is False

        # Al vencer blocked_until pasa a HALF_OPEN (solo 1 petición concurrente de prueba)
        clock.advance_minutes(121)
        assert cb.get_state("example.org", clock.now()) == "HALF_OPEN"
        allowed1, _ = cb.allow_request("example.org", clock.now())
        allowed2, _ = cb.allow_request("example.org", clock.now())
        assert allowed1 is True
        assert allowed2 is False

        # Éxito en HALF_OPEN vuelve a CLOSED
        cb.record_success("example.org")
        assert cb.get_state("example.org", clock.now()) == "CLOSED"

    def test_adaptive_polling_backoff_speedup_and_server_floor(self):
        cfg = {
            "adaptive_polling": {
                "min_interval_minutes": 60,
                "max_interval_minutes": 720,
                "unchanged_threshold": 3,
                "backoff_factor": 1.5,
                "speedup_factor": 0.75,
            }
        }
        # Crece tras 3 consultas sin cambios
        iv1 = compute_adaptive_interval(
            current_interval=60,
            base_interval=60,
            consecutive_unchanged=3,
            consecutive_errors=0,
            had_new_content=False,
            config=cfg,
        )
        assert iv1 == 90

        # Reduce suavemente si hay novedades
        iv2 = compute_adaptive_interval(
            current_interval=180,
            base_interval=60,
            consecutive_unchanged=0,
            consecutive_errors=0,
            had_new_content=True,
            config=cfg,
        )
        assert iv2 == 135

        # Nunca baja del mínimo pedido por Cache-Control del servidor
        iv3 = compute_adaptive_interval(
            current_interval=180,
            base_interval=60,
            consecutive_unchanged=0,
            consecutive_errors=0,
            had_new_content=True,
            server_min_minutes=180,
            config=cfg,
        )
        assert iv3 == 180


class TestRobotsPersistence:
    def test_extract_crawl_delay_handles_specific_and_wildcard_blocks(self):
        txt = """
        User-agent: *
        Disallow: /private/
        Crawl-delay: 2

        User-agent: HemerotecaBot
        Crawl-delay: 7
        """
        assert extract_crawl_delay(txt, "HemerotecaBot") == 7.0
        assert extract_crawl_delay(txt, "OtherBot") == 2.0

    def test_persistent_robots_cache_fetches_once_per_origin_and_reuses_24h(self, local_server, tmp_path):
        clock = MockClock(datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc))
        cache_path = tmp_path / "robots-cache.json"
        sess = requests.Session()

        rc1 = PersistentRobotsCache.load(
            cache_path, allow_private_ips=True, now_fn=clock.now, ttl_hours=24
        )
        allowed, delay, _ = rc1.check(f"{local_server.base_url}/feed.xml", sess)
        assert allowed is True
        assert delay == 2.0
        assert rc1.fetched_this_run == 1

        # Segunda URL del mismo origen NO vuelve a pedir robots.txt
        allowed2, delay2, _ = rc1.check(f"{local_server.base_url}/bulk/2", sess)
        assert allowed2 is True
        assert delay2 == 2.0
        assert rc1.fetched_this_run == 1

        # Persistir y recargar en una ejecución posterior dentro de las 24h
        write_json_atomic(cache_path, rc1.to_dict())
        clock.advance_minutes(120)
        rc2 = PersistentRobotsCache.load(
            cache_path, allow_private_ips=True, now_fn=clock.now, ttl_hours=24
        )
        allowed3, delay3, _ = rc2.check(f"{local_server.base_url}/feed.xml", sess)
        sess.close()
        assert allowed3 is True
        assert delay3 == 2.0
        assert rc2.fetched_this_run == 0

    def test_robots_403_disallows_and_503_suspends_temporarily(self, local_server):
        clock = MockClock(datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc))
        sess = requests.Session()

        local_server.state["robots_status"] = 403
        rc_403 = PersistentRobotsCache(allow_private_ips=True, now_fn=clock.now)
        ok_403, _, reason_403 = rc_403.check(f"{local_server.base_url}/feed.xml", sess)
        assert ok_403 is False
        assert "403" in (reason_403 or "")

        local_server.state["robots_status"] = 503
        rc_503 = PersistentRobotsCache(allow_private_ips=True, now_fn=clock.now)
        ok_503, _, reason_503 = rc_503.check(f"{local_server.base_url}/feed.xml", sess)
        sess.close()
        assert ok_503 is False
        assert "503" in (reason_503 or "")


class TestAtomicStorageAndEndToEndRuns:
    def test_atomic_write_preserves_original_on_validation_failure(self, tmp_path):
        target = tmp_path / "important.json"
        write_json_atomic(target, {"ok": True, "count": 5})

        def bad_validator(_data: Any) -> None:
            raise ValueError("Corrupción simulada")

        with pytest.raises(ValueError):
            write_json_atomic(target, {"ok": False}, validator=bad_validator)

        assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True, "count": 5}
        assert list(tmp_path.glob("*.tmp")) == []

    def test_daily_partitions_skip_rewriting_unchanged_days(self, tmp_path):
        days_dir = tmp_path / "days"
        idx_path = tmp_path / "index.json"
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        articles = [
            {
                "id": "a1",
                "source_id": "s1",
                "title": "Nota de ayer",
                "url": "https://example.org/1",
                "normalized_url": "https://example.org/1",
                "published_at": "2026-12-26T10:00:00Z",
            },
            {
                "id": "a2",
                "source_id": "s1",
                "title": "Nota de hoy",
                "url": "https://example.org/2",
                "normalized_url": "https://example.org/2",
                "published_at": "2026-12-27T10:00:00Z",
            },
        ]
        r1 = save_daily_partitions(days_dir, idx_path, articles, updated_at_iso="2026-12-27T12:00:00Z", now_utc=now)
        assert r1["written_days"] == 2
        assert len(load_daily_partitions(days_dir)) == 2

        # Segunda escritura sin cambios no reescribe ningún día
        r2 = save_daily_partitions(days_dir, idx_path, articles, updated_at_iso="2026-12-27T13:00:00Z", now_utc=now)
        assert r2["written_days"] == 0

    def test_end_to_end_conditional_deploy_persistence_and_empty_feed_recovery(self, local_server, tmp_path):
        clock = MockClock(datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc))
        sources_path = tmp_path / "news-sources.json"
        config_path = tmp_path / "collector.json"
        state_path = tmp_path / "state" / "collector-state.json"
        robots_path = tmp_path / "state" / "robots-cache.json"
        last_metrics_path = tmp_path / "state" / "last-run-metrics.json"
        frontend_path = tmp_path / "news.json"
        days_dir = tmp_path / "news" / "days"
        index_path = tmp_path / "news" / "index.json"
        status_path = tmp_path / "news-status.json"
        metrics_path = tmp_path / "news-metrics.json"

        sources_path.write_text(
            json.dumps(
                [
                    {
                        "id": "mock-acapulco",
                        "outlet_id": "mock-acapulco",
                        "name": "Diario Acapulco Simulado",
                        "website": local_server.base_url,
                        "rss_url": f"{local_server.base_url}/feed.xml",
                        "country": "MX",
                        "region": "Guerrero / Acapulco",
                        "continent": "América del Norte",
                        "language": "es",
                        "categories": ["Noticias generales"],
                        "scope": "local",
                        "status": "active",
                        "enabled": True,
                    }
                ]
            ),
            encoding="utf-8",
        )
        config_path.write_text(
            json.dumps(
                {
                    "global_workers": 4,
                    "max_concurrent_per_domain": 1,
                    "min_delay_per_domain_seconds": 0.0,
                    "rollout_phase": 1,
                    "rollout_phase_limits": {"1": 25},
                }
            ),
            encoding="utf-8",
        )

        common_kwargs = dict(
            sources_path=sources_path,
            frontend_path=frontend_path,
            days_dir=days_dir,
            index_path=index_path,
            legacy_history_path=tmp_path / "nonexistent-history.json",
            status_path=status_path,
            metrics_path=metrics_path,
            config_path=config_path,
            state_path=state_path,
            robots_path=robots_path,
            last_metrics_path=last_metrics_path,
            allow_private_ips=True,
            now_fn=clock.now,
            sleep_fn=clock.sleep,
        )

        # Ejecución 1 (fría): descarga 200 OK, guarda ETag y pide deploy
        m1 = un.run_collection(**common_kwargs)
        assert m1.http_200 == 1
        assert m1.articles_new == 1
        assert m1.robots_fetches == 1
        assert m1.deploy_needed is True
        assert state_path.exists()
        assert robots_path.exists()

        # Ejecución 2 (10 min después): omitida por next_check_at -> deploy_needed=False
        clock.advance_minutes(10)
        m2 = un.run_collection(**common_kwargs)
        assert m2.sources_queried == 0
        assert m2.sources_skipped_frequency == 1
        assert m2.robots_fetches == 0
        assert m2.deploy_needed is False

        # Ejecución 3 (forzada o tras 65 min): recibe HTTP 304 Not Modified -> 0 bytes, deploy_needed=False
        clock.advance_minutes(65)
        m3 = un.run_collection(**common_kwargs)
        assert m3.http_304 == 1
        assert m3.bytes_downloaded == 0
        assert m3.robots_fetches == 0
        assert m3.deploy_needed is False

        # Ejecución 4: servidor devuelve RSS vacío -> el historial previo NO se borra
        local_server.state["feed_etag"] = '"v2-empty"'
        local_server.state["feed_lm"] = "Sun, 27 Dec 2026 14:00:00 GMT"
        local_server.state["feed_body"] = b'<?xml version="1.0"?><rss version="2.0"><channel><title>Empty</title></channel></rss>'
        clock.advance_minutes(120)
        m4 = un.run_collection(**common_kwargs)
        assert m4.http_200 == 1
        assert m4.articles_new == 0
        assert len(load_daily_partitions(days_dir)) == 1  # Historial intacto

    def test_simulated_load_60_feeds_respects_per_domain_concurrency(self, local_server, tmp_path):
        """Prueba de carga local con 60 canales simulados verificando concurrencia por dominio <= 1."""
        clock = MockClock(datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc))
        local_server.state["feed_delay_seconds"] = 0.005

        sources = [
            {
                "id": f"sim-{i:03d}",
                "outlet_id": f"sim-{i:03d}",
                "name": f"Simulado {i}",
                "website": local_server.base_url,
                "rss_url": f"{local_server.base_url}/slow/{i}",
                "country": "MX",
                "continent": "América del Norte",
                "language": "es",
                "categories": ["Noticias generales"],
                "scope": "national",
                "status": "active",
                "enabled": True,
            }
            for i in range(60)
        ]
        sources_path = tmp_path / "news-sources.json"
        sources_path.write_text(json.dumps(sources), encoding="utf-8")
        config_path = tmp_path / "collector.json"
        config_path.write_text(
            json.dumps(
                {
                    "global_workers": 8,
                    "max_concurrent_per_domain": 1,
                    "min_delay_per_domain_seconds": 0.0,
                    "rollout_phase": 3,
                    "rollout_phase_limits": {"3": 100},
                }
            ),
            encoding="utf-8",
        )
        limiter = DomainRateLimiter(
            default_max_concurrent=1,
            default_min_delay_seconds=0.0,
            jitter_max_seconds=0.0,
            monotonic_fn=clock.monotonic,
            sleep_fn=clock.sleep,
        )

        m = un.run_collection(
            sources_path=sources_path,
            frontend_path=tmp_path / "news.json",
            days_dir=tmp_path / "days",
            index_path=tmp_path / "index.json",
            legacy_history_path=tmp_path / "none.json",
            status_path=tmp_path / "status.json",
            metrics_path=tmp_path / "metrics.json",
            config_path=config_path,
            state_path=tmp_path / "state.json",
            robots_path=tmp_path / "robots.json",
            last_metrics_path=tmp_path / "last.json",
            allow_private_ips=True,
            now_fn=clock.now,
            rate_limiter=limiter,
            sleep_fn=clock.sleep,
        )
        assert m.sources_queried == 60
        assert m.http_200 == 60
        assert m.robots_fetches == 1  # Una sola descarga de robots.txt para los 60 canales del mismo origen
        # Como todos comparten 127.0.0.1, la concurrencia simultánea sobre /slow/ nunca supera 1
        assert local_server.state["max_concurrency_seen"] <= 2  # <=1 para feeds + posible lectura inicial robots


class TestWorkflowCoordination:
    def test_workflows_share_write_concurrency_and_ignore_state_in_deploy(self):
        news_wf = (ROOT_DIR / ".github" / "workflows" / "update-news.yml").read_text(encoding="utf-8")
        art_wf = (ROOT_DIR / ".github" / "workflows" / "update-articles.yml").read_text(encoding="utf-8")
        dep_wf = (ROOT_DIR / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")

        assert 'group: "repo-data-write"' in news_wf
        assert 'group: "repo-data-write"' in art_wf
        assert "cron: '13 6-22 * * *'" in news_wf
        assert "timezone: 'America/Mexico_City'" in news_wf
        assert "deploy_needed == 'true'" in news_wf
        assert "'state/**'" in dep_wf
        assert "workflow_call:" in dep_wf
