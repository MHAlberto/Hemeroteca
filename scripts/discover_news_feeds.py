#!/usr/bin/env python3
"""
Hemeroteca — Descubridor y validador reutilizable de canales RSS/Atom de noticias.

Uso:
  # Validar todo el catálogo semilla (scripts/news_candidates.json) y generar src/data/news-sources.json:
  python scripts/discover_news_feeds.py

  # Descubrir feeds para nuevos dominios puntuales:
  python scripts/discover_news_feeds.py --domains https://elpais.com https://suracapulco.mx

  # Descargar favicons locales de las fuentes activas:
  python scripts/discover_news_feeds.py --download-favicons
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import feedparser
import requests
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
import warnings

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "src" / "data"
CANDIDATES_PATH = ROOT_DIR / "scripts" / "news_candidates.json"
SOURCES_OUT_PATH = DATA_DIR / "news-sources.json"
REPORT_OUT_PATH = DATA_DIR / "news-discovery-report.json"
FAVICONS_DIR = ROOT_DIR / "public" / "news-favicons"

BOT_NAME = "HemerotecaBot"
USER_AGENT = f"{BOT_NAME}/1.0 (+https://mhalberto.github.io/Hemeroteca/; RSS news discovery)"
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}

REQUEST_TIMEOUT = (3.5, 7)
ROBOTS_TIMEOUT = (3, 5)
MAX_WORKERS = 24
ACTIVE_RECENCY_DAYS = 45

COMMON_FEED_PATHS = [
    "/feed/",
    "/rss.xml",
    "/rss/",
    "/atom.xml",
    "/feed.xml",
    "/arc/outboundfeeds/rss/",
]

# Dominios proxy/CDN legítimos usados por medios oficiales para servir sus feeds RSS
TRUSTED_FEED_HOSTS = {
    "feeds.bbci.co.uk": {"bbc.com", "bbc.co.uk"},
    "rss.nytimes.com": {"nytimes.com"},
    "rss.dw.com": {"dw.com"},
    "feeds.arstechnica.com": {"arstechnica.com"},
    "feeds.npr.org": {"npr.org"},
    "feeds.a.dj.com": {"wsj.com"},
    "feeds.washingtonpost.com": {"washingtonpost.com"},
    "feeds.reuters.com": {"reuters.com"},
    "feeds.skynews.com": {"sky.com", "news.sky.com"},
    "feeds.elpais.com": {"elpais.com"},
    "feeds.feedburner.com": set(),
    "rss.cnn.com": {"cnn.com"},
    "e00-elmundo.uecdn.es": {"elmundo.es"},
    "feeds.folha.uol.com.br": {"folha.uol.com.br", "uol.com.br"},
    "g1.globo.com": {"globo.com"},
}

EXT_BY_CT = {
    "image/png": ".png",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
    "image/svg+xml": ".svg",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


class RobotsCache:
    """Caché thread-safe de robots.txt."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[str, RobotFileParser | None] = {}

    def is_allowed(self, url: str, session: requests.Session) -> bool:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return True
        origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        with self._lock:
            if origin in self._cache:
                p = self._cache[origin]
                return True if p is None else p.can_fetch(BOT_NAME, url)

        parser: RobotFileParser | None = None
        try:
            r = session.get(
                f"{origin}/robots.txt",
                headers={"User-Agent": USER_AGENT},
                timeout=ROBOTS_TIMEOUT,
                allow_redirects=True,
            )
            if r.status_code == 200:
                parser = RobotFileParser()
                parser.set_url(f"{origin}/robots.txt")
                parser.parse(r.text.splitlines())
            elif r.status_code in (401, 403):
                parser = RobotFileParser()
                parser.set_url(f"{origin}/robots.txt")
                parser.parse(["User-agent: *", "Disallow: /"])
        except requests.RequestException:
            parser = None

        with self._lock:
            self._cache[origin] = parser
        return True if parser is None else parser.can_fetch(BOT_NAME, url)


def root_domain(hostname: str) -> str:
    host = hostname.lower().strip().lstrip("www.")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("com", "co", "org", "net", "gob", "gov", "edu", "ac", "ne", "or"):
        return ".".join(parts[-3:])
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def parse_entry_date(entry: Any) -> datetime | None:
    for field in ("published", "updated", "created"):
        raw = entry.get(field)
        if isinstance(raw, str) and len(raw.strip()) >= 10:
            val = raw.strip()
            try:
                dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except ValueError:
                pass
            try:
                dt = parsedate_to_datetime(val)
                if dt is not None:
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    return dt.astimezone(timezone.utc)
            except (TypeError, ValueError):
                pass
    for field in ("published_parsed", "updated_parsed"):
        st = entry.get(field)
        if st is not None:
            try:
                return datetime(
                    st.tm_year, st.tm_mon, st.tm_mday, st.tm_hour, st.tm_min, st.tm_sec, tzinfo=timezone.utc
                )
            except (TypeError, ValueError):
                pass
    return None


def is_html_response(resp: requests.Response) -> bool:
    ct = (resp.headers.get("content-type") or "").lower()
    head = resp.text[:400].lstrip().lower()
    if "text/html" in ct and not any(tok in head for tok in ("<?xml", "<rss", "<feed", "<rdf:rdf")):
        return True
    if head.startswith(("<!doctype html", "<html")):
        return True
    return False


def entries_match_outlet(entries: list[Any], website: str, feed_url: str) -> bool:
    site_root = root_domain(urlparse(website).netloc)
    feed_host = urlparse(feed_url).netloc.lower()
    feed_root = root_domain(feed_host)

    # Si el feed proviene de un host oficial conocido del mismo medio
    if feed_host in TRUSTED_FEED_HOSTS:
        allowed_roots = TRUSTED_FEED_HOSTS[feed_host]
        if not allowed_roots or site_root in allowed_roots:
            return True

    sample_links = [
        e.get("link", "")
        for e in entries[:10]
        if isinstance(e.get("link"), str) and e.get("link", "").startswith(("http://", "https://"))
    ]
    if not sample_links:
        return False

    matches = 0
    for link in sample_links:
        lroot = root_domain(urlparse(link).netloc)
        if lroot == site_root or lroot == feed_root:
            matches += 1
    return matches >= max(1, len(sample_links) // 3)


def validate_feed_url(
    session: requests.Session,
    feed_url: str,
    website: str,
    robots: RobotsCache,
) -> dict[str, Any]:
    """Valida una URL candidata de RSS/Atom y clasifica su estado."""
    if not robots.is_allowed(feed_url, session):
        return {"ok": False, "status": "blocked", "http_status": 403, "note": "Bloqueado por robots.txt"}

    try:
        resp = session.get(feed_url, headers=HEADERS, timeout=REQUEST_TIMEOUT, allow_redirects=True)
    except requests.RequestException as exc:
        return {"ok": False, "status": "not_found", "http_status": 0, "note": str(exc)[:140]}

    if resp.status_code in (401, 403, 406, 429):
        return {
            "ok": False,
            "status": "blocked",
            "http_status": resp.status_code,
            "note": f"Acceso restringido (HTTP {resp.status_code})",
        }
    if resp.status_code != 200:
        return {
            "ok": False,
            "status": "not_found",
            "http_status": resp.status_code,
            "note": f"HTTP {resp.status_code}",
        }
    if is_html_response(resp):
        return {
            "ok": False,
            "status": "not_found",
            "http_status": 200,
            "note": "Devuelve HTML en lugar de XML RSS/Atom",
        }

    parsed = feedparser.parse(resp.content)
    entries = parsed.entries or []
    version = (parsed.version or "").strip()
    if not entries or not version:
        return {
            "ok": False,
            "status": "not_found",
            "http_status": 200,
            "note": "XML sin entradas RSS/Atom válidas",
        }

    if not entries_match_outlet(entries, website, resp.url):
        return {
            "ok": False,
            "status": "not_found",
            "http_status": 200,
            "note": "Las entradas del feed no corresponden al dominio del medio",
        }

    now_utc = datetime.now(timezone.utc)
    dates = [d for d in (parse_entry_date(e) for e in entries[:25]) if d is not None]
    latest_date = max(dates) if dates else None

    is_recent = latest_date is not None and latest_date >= (now_utc - timedelta(days=ACTIVE_RECENCY_DAYS))
    status = "active" if is_recent else "inactive"
    note = (
        f"Verificado ({version}, {len(entries)} entradas)"
        if is_recent
        else (
            f"RSS válido pero desactualizado (última entrada: {latest_date.date().isoformat()})"
            if latest_date
            else "RSS válido pero sin fechas verificables recientes"
        )
    )
    return {
        "ok": True,
        "status": status,
        "http_status": 200,
        "feed_url": resp.url,
        "feed_format": "atom" if "atom" in version.lower() else "rss",
        "entries_count": len(entries),
        "latest_entry_at": latest_date.isoformat().replace("+00:00", "Z") if latest_date else None,
        "note": note,
    }


def extract_html_feed_links(html_text: str, page_url: str) -> tuple[list[str], list[str]]:
    """Extrae <link rel='alternate'> RSS/Atom y posibles páginas de directorio RSS."""
    soup = BeautifulSoup(html_text[:150000], "html.parser")
    direct_feeds: list[str] = []
    rss_directory_pages: list[str] = []

    for link in soup.find_all("link"):
        rel = link.get("rel") or []
        rel_str = " ".join(rel).lower() if isinstance(rel, list) else str(rel).lower()
        ltype = (link.get("type") or "").lower()
        href = link.get("href")
        if not href:
            continue
        if "alternate" in rel_str and any(k in ltype for k in ("rss", "atom", "xml")):
            full = urljoin(page_url, str(href).strip())
            if "comments" not in full.lower() and full not in direct_feeds:
                direct_feeds.append(full)

    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        text = a.get_text(" ", strip=True).lower()
        href_l = href.lower()
        if any(tok in href_l for tok in (".rss", ".xml", "/rss", "/feed", "atom")) or text in ("rss", "feeds", "rss feeds"):
            full = urljoin(page_url, href)
            if urlparse(full).scheme not in ("http", "https"):
                continue
            if "comments" in full.lower():
                continue
            if full.endswith((".xml", ".rss", "/feed/", "/feed", "/rss", "/rss/")) and full not in direct_feeds:
                direct_feeds.append(full)
            elif full not in rss_directory_pages and len(rss_directory_pages) < 3:
                rss_directory_pages.append(full)

    return direct_feeds[:8], rss_directory_pages[:3]


def discover_candidate(candidate: dict[str, Any], robots: RobotsCache) -> list[dict[str, Any]]:
    """
    Investiga un medio candidato y devuelve una o varias entradas estructuradas para news-sources.json.
    """
    session = requests.Session()
    website = candidate["website"]
    outlet_id = candidate["outlet_id"]
    name = candidate["name"]
    seed_channels: list[dict[str, Any]] = candidate.get("seed_channels") or []

    results: list[dict[str, Any]] = []
    blocked_seen = False
    last_note = "No se encontró canal RSS/Atom válido"

    try:
        # 1. Si trae canales semilla explícitos (p. ej. BBC World/Mundo/Asia, Guardian, DW, France 24)
        if seed_channels:
            for ch in seed_channels:
                res = validate_feed_url(session, ch["rss_url"], website, robots)
                status = res["status"]
                if status == "blocked":
                    blocked_seen = True
                results.append(
                    {
                        "id": ch["id"],
                        "outlet_id": outlet_id,
                        "name": ch.get("name", name),
                        "channel_label": ch.get("channel_label"),
                        "website": ch.get("website", website),
                        "rss_url": res.get("feed_url", ch["rss_url"]),
                        "country": ch.get("country", candidate["country"]),
                        "region": ch.get("region", candidate.get("region")),
                        "continent": ch.get("continent", candidate["continent"]),
                        "subregion": ch.get("subregion", candidate.get("subregion")),
                        "language": ch.get("language", candidate["language"]),
                        "categories": ch.get("categories", candidate["categories"]),
                        "scope": ch.get("scope", candidate["scope"]),
                        "status": status,
                        "enabled": status == "active",
                        "feed_format": res.get("feed_format"),
                        "latest_entry_at": res.get("latest_entry_at"),
                        "status_note": res.get("note", ""),
                    }
                )
            return results

        # 2. Auto-descubrimiento: hints → homepage <link rel="alternate"> → páginas RSS → rutas comunes
        tried: set[str] = set()
        hint_urls: list[str] = candidate.get("rss_hints") or []

        def try_list(urls: list[str]) -> dict[str, Any] | None:
            nonlocal blocked_seen, last_note
            best_inactive: dict[str, Any] | None = None
            for u in urls:
                if u in tried:
                    continue
                tried.add(u)
                res = validate_feed_url(session, u, website, robots)
                if res["status"] == "active":
                    return res
                if res["status"] == "inactive" and best_inactive is None:
                    best_inactive = res
                elif res["status"] == "blocked":
                    blocked_seen = True
                    last_note = res.get("note", last_note)
            return best_inactive

        found = try_list(hint_urls)
        unreachable = False

        # Inspeccionar portada si no se encontró activo en hints
        if not found or found["status"] != "active":
            if robots.is_allowed(website, session):
                try:
                    home_resp = session.get(website, headers=HEADERS, timeout=REQUEST_TIMEOUT, allow_redirects=True)
                    if home_resp.status_code in (401, 403, 406, 429):
                        blocked_seen = True
                        last_note = f"Portada bloqueada (HTTP {home_resp.status_code})"
                    elif home_resp.status_code == 200:
                        direct_links, dir_pages = extract_html_feed_links(home_resp.text, home_resp.url)
                        alt_found = try_list(direct_links)
                        if alt_found and (not found or alt_found["status"] == "active"):
                            found = alt_found

                        # Revisar página de directorio RSS si sigue sin activo
                        if (not found or found["status"] != "active") and dir_pages:
                            for dp in dir_pages[:1]:
                                if not robots.is_allowed(dp, session):
                                    continue
                                try:
                                    dr = session.get(dp, headers=HEADERS, timeout=REQUEST_TIMEOUT, allow_redirects=True)
                                    if dr.status_code == 200:
                                        sub_feeds, _ = extract_html_feed_links(dr.text, dr.url)
                                        sub_found = try_list(sub_feeds[:4])
                                        if sub_found and (not found or sub_found["status"] == "active"):
                                            found = sub_found
                                            break
                                except requests.RequestException:
                                    continue
                except requests.RequestException as exc:
                    unreachable = True
                    last_note = f"Error al consultar portada: {str(exc)[:100]}"
            else:
                blocked_seen = True
                last_note = "Portada bloqueada por robots.txt"

        # Probar rutas estándar habituales solo si el host respondió y no bloqueó
        if (not found or found["status"] != "active") and not unreachable and not blocked_seen:
            common_urls = [urljoin(website.rstrip("/") + "/", p.lstrip("/")) for p in COMMON_FEED_PATHS]
            common_found = try_list(common_urls)
            if common_found and (not found or common_found["status"] == "active"):
                found = common_found

        if found:
            status = found["status"]
            return [
                {
                    "id": outlet_id,
                    "outlet_id": outlet_id,
                    "name": name,
                    "channel_label": None,
                    "website": website,
                    "rss_url": found.get("feed_url"),
                    "country": candidate["country"],
                    "region": candidate.get("region"),
                    "continent": candidate["continent"],
                    "subregion": candidate.get("subregion"),
                    "language": candidate["language"],
                    "categories": candidate["categories"],
                    "scope": candidate["scope"],
                    "status": status,
                    "enabled": status == "active",
                    "feed_format": found.get("feed_format"),
                    "latest_entry_at": found.get("latest_entry_at"),
                    "status_note": found.get("note", ""),
                }
            ]

        final_status = "blocked" if blocked_seen else "not_found"
        return [
            {
                "id": outlet_id,
                "outlet_id": outlet_id,
                "name": name,
                "channel_label": None,
                "website": website,
                "rss_url": None,
                "country": candidate["country"],
                "region": candidate.get("region"),
                "continent": candidate["continent"],
                "subregion": candidate.get("subregion"),
                "language": candidate["language"],
                "categories": candidate["categories"],
                "scope": candidate["scope"],
                "status": final_status,
                "enabled": False,
                "feed_format": None,
                "latest_entry_at": None,
                "status_note": last_note,
            }
        ]
    finally:
        session.close()


def download_outlet_favicons(sources: list[dict[str, Any]]) -> dict[str, str]:
    """Descarga favicons locales para cada medio activo en public/news-favicons/."""
    FAVICONS_DIR.mkdir(parents=True, exist_ok=True)
    unique_outlets: dict[str, str] = {}
    for s in sources:
        if s.get("enabled") and s["outlet_id"] not in unique_outlets:
            unique_outlets[s["outlet_id"]] = s["website"]

    def fetch_icon(outlet_id: str, website: str) -> tuple[str, str | None]:
        host = urlparse(website).netloc
        g_url = f"https://www.google.com/s2/favicons?domain={host}&sz=64"
        sess = requests.Session()
        try:
            for url in (g_url, f"https://{host}/favicon.ico"):
                try:
                    r = sess.get(url, headers={"User-Agent": USER_AGENT}, timeout=(5, 8))
                    if r.status_code != 200 or len(r.content) < 32:
                        continue
                    ct = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
                    if ct.startswith("text/"):
                        continue
                    ext = EXT_BY_CT.get(ct, ".png")
                    dest = FAVICONS_DIR / f"{outlet_id}{ext}"
                    dest.write_bytes(r.content)
                    return outlet_id, f"news-favicons/{outlet_id}{ext}"
                except requests.RequestException:
                    continue
            return outlet_id, None
        finally:
            sess.close()

    favicon_map: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = [pool.submit(fetch_icon, oid, site) for oid, site in unique_outlets.items()]
        for fut in as_completed(futs):
            oid, rel = fut.result()
            if rel:
                favicon_map[oid] = rel

    for s in sources:
        if s["outlet_id"] in favicon_map:
            s["favicon"] = favicon_map[s["outlet_id"]]
        else:
            s.setdefault("favicon", None)
    return favicon_map


def slugify_host(url: str) -> str:
    host = urlparse(url).netloc.lower().lstrip("www.")
    return re.sub(r"[^a-z0-9]+", "-", host).strip("-")


def build_report(candidates_count: int, sources: list[dict[str, Any]]) -> dict[str, Any]:
    by_status: dict[str, int] = {}
    active_by_continent: dict[str, int] = {}
    active_by_country: dict[str, int] = {}
    active_by_scope: dict[str, int] = {}
    active_outlets: set[str] = set()
    discarded: list[dict[str, Any]] = []

    for s in sources:
        st = s["status"]
        by_status[st] = by_status.get(st, 0) + 1
        if st == "active":
            active_outlets.add(s["outlet_id"])
            c = s["continent"]
            active_by_continent[c] = active_by_continent.get(c, 0) + 1
            co = s["country"]
            active_by_country[co] = active_by_country.get(co, 0) + 1
            sc = s["scope"]
            active_by_scope[sc] = active_by_scope.get(sc, 0) + 1
        else:
            discarded.append(
                {
                    "id": s["id"],
                    "name": s["name"],
                    "website": s["website"],
                    "country": s["country"],
                    "region": s.get("region"),
                    "status": st,
                    "note": s.get("status_note", ""),
                }
            )

    return {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "candidates_investigated": candidates_count,
        "total_channels_evaluated": len(sources),
        "active_outlets": len(active_outlets),
        "active_channels": by_status.get("active", 0),
        "by_status": by_status,
        "active_by_continent": dict(sorted(active_by_continent.items(), key=lambda kv: (-kv[1], kv[0]))),
        "active_by_country": dict(sorted(active_by_country.items(), key=lambda kv: (-kv[1], kv[0]))),
        "active_by_scope": active_by_scope,
        "discarded": discarded,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Descubridor y validador de fuentes RSS para Hemeroteca Noticias")
    parser.add_argument("--input", type=Path, default=CANDIDATES_PATH, help="Archivo JSON de medios candidatos")
    parser.add_argument("--output", type=Path, default=SOURCES_OUT_PATH, help="Archivo JSON de salida de fuentes")
    parser.add_argument("--domains", nargs="+", help="Lista rápida de dominios/URLs nuevos a inspeccionar")
    parser.add_argument("--download-favicons", action="store_true", help="Descargar favicons locales de medios activos")
    args = parser.parse_args()

    robots = RobotsCache()

    if args.domains:
        candidates = [
            {
                "outlet_id": slugify_host(u if u.startswith(("http://", "https://")) else f"https://{u}"),
                "name": urlparse(u if u.startswith(("http://", "https://")) else f"https://{u}").netloc.lstrip("www."),
                "website": u if u.startswith(("http://", "https://")) else f"https://{u}",
                "country": "INT",
                "continent": "Global",
                "language": "es",
                "categories": ["Noticias generales"],
                "scope": "global",
            }
            for u in args.domains
        ]
        found_all: list[dict[str, Any]] = []
        for c in candidates:
            found_all.extend(discover_candidate(c, robots))
        print(json.dumps(found_all, indent=2, ensure_ascii=False))
        return 0

    candidates = json.loads(args.input.read_text(encoding="utf-8"))
    print(f"Investigando {len(candidates)} medios candidatos...")

    all_sources: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = [pool.submit(discover_candidate, c, robots) for c in candidates]
        for fut in as_completed(futs):
            all_sources.extend(fut.result())

    # Orden estable: primero local (Guerrero/Acapulco), luego nacional MX, luego alfabético
    scope_rank = {"local": 0, "national": 1, "regional": 2, "global": 3}
    all_sources.sort(
        key=lambda s: (
            0 if s["enabled"] else 1,
            scope_rank.get(s["scope"], 9),
            s["name"].lower(),
            s["id"],
        )
    )

    if args.download_favicons:
        print("Descargando favicons locales para fuentes activas...")
        fav_map = download_outlet_favicons(all_sources)
        print(f"Favicons descargados: {len(fav_map)}")

    report = build_report(len(candidates), all_sources)

    args.output.write_text(
        json.dumps(all_sources, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    REPORT_OUT_PATH.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    print(
        f"Descubrimiento finalizado: {report['candidates_investigated']} candidatos | "
        f"{report['active_outlets']} medios activos | {report['active_channels']} canales activos | "
        f"Estados: {report['by_status']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
