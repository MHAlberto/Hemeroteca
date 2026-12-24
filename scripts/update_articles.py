#!/usr/bin/env python3
"""
Hemeroteca — Sistema automático de detección diaria de nuevos artículos.

Consulta las fuentes verificadas en src/data/feeds.json siguiendo el orden de prioridad:
1. RSS / Atom (feedparser)
2. APIs públicas (JSON / WordPress REST API)
3. Sitemaps XML
4. Scraping HTML específico permitido (BeautifulSoup)

Intervalo diario estricto en zona horaria America/Mexico_City:
    [ayer 06:00:00, hoy 06:00:00)
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from zoneinfo import ZoneInfo

import feedparser
import requests
from bs4 import BeautifulSoup

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "src" / "data"
PUBLICATIONS_PATH = DATA_DIR / "publications.json"
FEEDS_PATH = DATA_DIR / "feeds.json"
ARTICLES_PATH = DATA_DIR / "articles.json"
UPDATES_PATH = DATA_DIR / "updates.json"

MEXICO_TZ = ZoneInfo("America/Mexico_City")
MAX_WORKERS = 8
REQUEST_TIMEOUT = (6, 12)  # (connect, read) seconds
MAX_RETRIES = 2
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
HISTORY_RETENTION_DAYS = 90

TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "ref",
    "ref_src",
    "source",
    "s",
}

DEFAULT_HEADERS = {
    "User-Agent": "HemerotecaBot/1.0 (+https://mhalberto.github.io/Hemeroteca/; academic directory updater)",
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, application/json, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}

BROWSER_FALLBACK_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, application/json, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}


def compute_daily_window(reference_iso: str | None = None) -> tuple[datetime, datetime]:
    """
    Calcula el intervalo diario estricto [inicio, fin) en America/Mexico_City:
    - inicio: ayer a las 06:00:00 (incluido)
    - fin: hoy a las 06:00:00 (excluido)

    Si el script se ejecuta antes de las 06:00 locales sin fecha de referencia,
    toma el último ciclo diario completo cerrado a las 06:00 del día anterior.
    """
    if reference_iso:
        if len(reference_iso) == 10:
            base = datetime.strptime(reference_iso, "%Y-%m-%d").replace(
                hour=6, minute=0, second=0, microsecond=0, tzinfo=MEXICO_TZ
            )
        else:
            parsed = datetime.fromisoformat(reference_iso.replace("Z", "+00:00"))
            base = parsed.astimezone(MEXICO_TZ) if parsed.tzinfo else parsed.replace(tzinfo=MEXICO_TZ)
        window_end = base.replace(hour=6, minute=0, second=0, microsecond=0)
        if base < window_end:
            window_end -= timedelta(days=1)
    else:
        now_mx = datetime.now(MEXICO_TZ)
        today_06 = now_mx.replace(hour=6, minute=0, second=0, microsecond=0)
        window_end = today_06 if now_mx >= today_06 else today_06 - timedelta(days=1)

    window_start = window_end - timedelta(days=1)
    return window_start, window_end


def normalize_url(raw_url: str, base_url: str | None = None) -> str:
    """Normaliza una URL eliminando fragmentos, parámetros de rastreo y barras finales redundantes."""
    cleaned = raw_url.strip()
    if base_url and not cleaned.startswith(("http://", "https://")):
        cleaned = urljoin(base_url, cleaned)
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    filtered_query.sort()
    query = urlencode(filtered_query, doseq=True)
    return urlunparse((scheme, netloc, path, "", query, ""))


def stable_article_id(pub_id: str, normalized_url: str) -> str:
    """Genera un identificador estable y determinista por publicación + URL normalizada."""
    digest = hashlib.sha256(f"{pub_id}|{normalized_url}".encode("utf-8")).hexdigest()
    return digest[:16]


def clean_title(raw_title: str | None) -> str:
    """Limpia entidades HTML y espacios redundantes en el título de un artículo."""
    if not raw_title:
        return ""
    text = BeautifulSoup(html_lib.unescape(raw_title), "html.parser").get_text(" ", strip=True)
    return " ".join(text.split())


def parse_verifiable_datetime(
    raw_value: str | None = None,
    struct_time_val: time.struct_time | None = None,
    assume_utc_if_naive: bool = True,
) -> datetime | None:
    """
    Convierte una fecha de publicación en datetime con zona horaria America/Mexico_City.
    Devuelve None si no hay una fecha real y verificable.
    """
    if raw_value:
        val = raw_value.strip()
        if val:
            # Ignorar cadenas sin día verificable (ej. solo año "2026" o "2026-12")
            if len(val) < 10:
                return None
            # 1. Intentar ISO-8601 (con hora y zona horaria o fecha completa YYYY-MM-DD)
            try:
                iso_candidate = val.replace("Z", "+00:00")
                dt = datetime.fromisoformat(iso_candidate)
                if dt.tzinfo is None:
                    # Fecha sin hora o sin zona horaria explícita
                    if "T" not in val and " " not in val:
                        # Fecha YYYY-MM-DD: solo considerar verificable si es fecha exacta completa
                        dt = dt.replace(hour=12, minute=0, second=0, tzinfo=MEXICO_TZ)
                    else:
                        dt = dt.replace(tzinfo=timezone.utc if assume_utc_if_naive else MEXICO_TZ)
                return dt.astimezone(MEXICO_TZ)
            except ValueError:
                pass

            # 2. Intentar RFC 2822 / formato RSS estándar
            try:
                dt = parsedate_to_datetime(val)
                if dt is not None:
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc if assume_utc_if_naive else MEXICO_TZ)
                    return dt.astimezone(MEXICO_TZ)
            except (TypeError, ValueError):
                pass

    if struct_time_val is not None:
        try:
            dt = datetime(
                struct_time_val.tm_year,
                struct_time_val.tm_mon,
                struct_time_val.tm_mday,
                struct_time_val.tm_hour,
                struct_time_val.tm_min,
                struct_time_val.tm_sec,
                tzinfo=timezone.utc,
            )
            return dt.astimezone(MEXICO_TZ)
        except (TypeError, ValueError):
            return None

    return None


def http_get_with_retries(
    session: requests.Session,
    url: str,
    use_browser_headers: bool = False,
) -> requests.Response:
    """Realiza GET con reintentos limitados y tiempos de espera acotados."""
    headers = BROWSER_FALLBACK_HEADERS if use_browser_headers else DEFAULT_HEADERS
    last_exc: Exception | None = None
    last_resp: requests.Response | None = None

    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = session.get(url, headers=headers, timeout=REQUEST_TIMEOUT, allow_redirects=True)
            last_resp = resp
            if resp.status_code == 200:
                return resp
            if resp.status_code == 403 and not use_browser_headers:
                # Reintentar una vez con cabecera estándar de navegador si el servidor rechaza bots genéricos
                resp = session.get(
                    url, headers=BROWSER_FALLBACK_HEADERS, timeout=REQUEST_TIMEOUT, allow_redirects=True
                )
                last_resp = resp
                if resp.status_code == 200:
                    return resp
            if resp.status_code not in RETRY_STATUS_CODES or attempt == MAX_RETRIES:
                resp.raise_for_status()
        except requests.RequestException as exc:
            last_exc = exc
            if attempt == MAX_RETRIES:
                raise
        time.sleep(1.0 * (attempt + 1))

    if last_resp is not None:
        last_resp.raise_for_status()
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Error desconocido al consultar {url}")


def collect_rss_or_atom(
    session: requests.Session,
    pub_id: str,
    feed_cfg: dict[str, Any],
    base_url: str,
) -> list[dict[str, Any]]:
    resp = http_get_with_retries(session, feed_cfg["feed_url"], feed_cfg.get("browser_headers", False))
    parsed = feedparser.parse(resp.content)
    if getattr(parsed, "bozo", False) and not parsed.entries:
        raise ValueError(f"Feed XML malformado: {parsed.bozo_exception}")

    items: list[dict[str, Any]] = []
    for entry in parsed.entries:
        raw_link = entry.get("link") or entry.get("id")
        if not raw_link or not isinstance(raw_link, str):
            continue
        if not raw_link.startswith(("http://", "https://", "/")):
            continue
        title = clean_title(entry.get("title"))
        if not title:
            continue

        # Priorizar fecha real de publicación sobre fecha de modificación
        pub_dt = parse_verifiable_datetime(
            entry.get("published"),
            entry.get("published_parsed"),
        )
        if pub_dt is None:
            # Solo usar updated cuando el feed no provee campo published (común en Atom)
            pub_dt = parse_verifiable_datetime(
                entry.get("updated"),
                entry.get("updated_parsed"),
            )
        if pub_dt is None:
            continue

        norm_url = normalize_url(raw_link, base_url)
        items.append(
            {
                "id": stable_article_id(pub_id, norm_url),
                "title": title,
                "url": norm_url,
                "published_at": pub_dt,
            }
        )
    return items


def collect_wp_api(
    session: requests.Session,
    pub_id: str,
    feed_cfg: dict[str, Any],
    base_url: str,
) -> list[dict[str, Any]]:
    resp = http_get_with_retries(session, feed_cfg["feed_url"], feed_cfg.get("browser_headers", False))
    data = resp.json()
    if not isinstance(data, list):
        raise ValueError("Respuesta API inesperada (se esperaba una lista JSON)")

    items: list[dict[str, Any]] = []
    for post in data:
        if not isinstance(post, dict):
            continue
        raw_link = post.get("link") or post.get("url")
        raw_title = post.get("title")
        if isinstance(raw_title, dict):
            raw_title = raw_title.get("rendered")
        title = clean_title(raw_title)
        if not raw_link or not title:
            continue

        date_gmt = post.get("date_gmt")
        if date_gmt and isinstance(date_gmt, str):
            pub_dt = parse_verifiable_datetime(f"{date_gmt}Z" if not date_gmt.endswith("Z") else date_gmt)
        else:
            pub_dt = parse_verifiable_datetime(post.get("date"))
        if pub_dt is None:
            continue

        norm_url = normalize_url(str(raw_link), base_url)
        items.append(
            {
                "id": stable_article_id(pub_id, norm_url),
                "title": title,
                "url": norm_url,
                "published_at": pub_dt,
            }
        )
    return items


def fetch_html_article_meta(session: requests.Session, url: str) -> tuple[str, datetime | None]:
    """
    Obtiene el título real y la fecha real de publicación (si existe en meta/JSON-LD)
    de un artículo candidato proveniente de un sitemap.
    """
    title = ""
    real_pub_dt: datetime | None = None
    try:
        resp = http_get_with_retries(session, url, use_browser_headers=True)
        soup = BeautifulSoup(resp.text[:100000], "html.parser")

        og = soup.find("meta", property="og:title")
        if og and og.get("content"):
            title = clean_title(str(og["content"]))
        if not title:
            h1 = soup.find("h1")
            if h1:
                title = clean_title(h1.get_text(" ", strip=True))
        if not title and soup.title and soup.title.string:
            title = clean_title(soup.title.string)

        # Verificar fecha real de publicación para no confundir lastmod (edición) con publicación
        pub_meta = soup.find("meta", property="article:published_time") or soup.find(
            "meta", attrs={"name": "pubdate"}
        )
        if pub_meta and pub_meta.get("content"):
            real_pub_dt = parse_verifiable_datetime(str(pub_meta["content"]))

        if real_pub_dt is None:
            for script in soup.find_all("script", type="application/ld+json"):
                raw_json = script.string or script.get_text()
                if not raw_json or "datePublished" not in raw_json:
                    continue
                try:
                    payload = json.loads(raw_json)
                    nodes = payload if isinstance(payload, list) else [payload]
                    expanded: list[dict[str, Any]] = []
                    for n in nodes:
                        if isinstance(n, dict):
                            if isinstance(n.get("@graph"), list):
                                expanded.extend(g for g in n["@graph"] if isinstance(g, dict))
                            expanded.append(n)
                    for node in expanded:
                        dp = node.get("datePublished")
                        if isinstance(dp, str):
                            parsed_dp = parse_verifiable_datetime(dp)
                            if parsed_dp is not None:
                                real_pub_dt = parsed_dp
                                break
                    if real_pub_dt is not None:
                        break
                except Exception:
                    continue
    except Exception:
        pass

    if not title:
        slug = urlparse(url).path.rstrip("/").split("/")[-1]
        title = clean_title(slug.replace("-", " ").replace("_", " ").capitalize())
    return title, real_pub_dt


def collect_sitemap(
    session: requests.Session,
    pub_id: str,
    feed_cfg: dict[str, Any],
    base_url: str,
    window_start: datetime,
    window_end: datetime,
) -> list[dict[str, Any]]:
    resp = http_get_with_retries(session, feed_cfg["feed_url"], feed_cfg.get("browser_headers", False))
    root = ET.fromstring(resp.content)

    # Si es un sitemapindex, resolver el primer sub-sitemap relevante
    if root.tag.lower().endswith("sitemapindex"):
        child_urls: list[str] = []
        for node in root:
            for el in node:
                if el.tag.lower().endswith("loc") and el.text:
                    child_urls.append(el.text.strip())
        preferred = [
            u
            for u in child_urls
            if any(k in u.lower() for k in ("news", "post", "article", "blog", "story"))
        ]
        target = (preferred or child_urls)[:1]
        if not target:
            return []
        resp = http_get_with_retries(session, target[0], feed_cfg.get("browser_headers", False))
        root = ET.fromstring(resp.content)

    # Extraer todas las entradas del sitemap y detectar si incluye bloques <news:news>
    raw_rows: list[tuple[str, str | None, str | None, str | None]] = []
    has_news_entries = False
    lastmod_counts: dict[str, int] = {}

    for url_el in root:
        if not url_el.tag.lower().endswith("url"):
            continue
        loc: str | None = None
        lastmod: str | None = None
        news_date: str | None = None
        news_title: str | None = None

        for child in url_el:
            tag = child.tag.lower()
            if tag.endswith("loc") and child.text:
                loc = child.text.strip()
            elif tag.endswith("lastmod") and child.text:
                lastmod = child.text.strip()
            elif tag.endswith("news"):
                has_news_entries = True
                for nchild in child:
                    ntag = nchild.tag.lower()
                    if ntag.endswith("publication_date") and nchild.text:
                        news_date = nchild.text.strip()
                    elif ntag.endswith("title") and nchild.text:
                        news_title = nchild.text.strip()

        if not loc:
            continue
        if lastmod:
            lastmod_counts[lastmod] = lastmod_counts.get(lastmod, 0) + 1
        raw_rows.append((loc, lastmod, news_date, news_title))

    candidates: list[tuple[str, datetime, str | None, bool]] = []
    for loc, lastmod, news_date, news_title in raw_rows:
        # Si el sitemap incluye bloque de noticias, usar únicamente fechas de publicación de noticias
        if has_news_entries:
            if not news_date:
                continue
            pub_dt = parse_verifiable_datetime(news_date)
            if pub_dt is None or not (window_start <= pub_dt < window_end):
                continue
            candidates.append((loc, pub_dt, news_title, True))
            continue

        # Para sitemaps genéricos: exigir timestamp completo y descartar regeneraciones masivas del CMS
        if not lastmod or ("T" not in lastmod and " " not in lastmod):
            continue
        if lastmod_counts.get(lastmod, 0) >= 4:
            continue
        pub_dt = parse_verifiable_datetime(lastmod)
        if pub_dt is None or not (window_start <= pub_dt < window_end):
            continue
        candidates.append((loc, pub_dt, None, False))

    candidates.sort(key=lambda row: row[1], reverse=True)
    items: list[dict[str, Any]] = []

    for loc, pub_dt, news_title, is_news_item in candidates[:15]:
        norm_url = normalize_url(loc, base_url)
        if urlparse(norm_url).path in ("", "/"):
            continue

        if is_news_item and news_title:
            title = clean_title(news_title)
            final_dt = pub_dt
        else:
            title, verified_pub_dt = fetch_html_article_meta(session, norm_url)
            # Si el HTML declara fecha real de publicación distinta a lastmod, usar la fecha real
            if verified_pub_dt is not None:
                if not (window_start <= verified_pub_dt < window_end):
                    continue
                final_dt = verified_pub_dt
            else:
                final_dt = pub_dt

        if not title:
            continue

        items.append(
            {
                "id": stable_article_id(pub_id, norm_url),
                "title": title,
                "url": norm_url,
                "published_at": final_dt,
            }
        )
    return items


def collect_html(
    session: requests.Session,
    pub_id: str,
    feed_cfg: dict[str, Any],
    base_url: str,
) -> list[dict[str, Any]]:
    """Extracción HTML conservadora únicamente basada en <time datetime> o JSON-LD datePublished."""
    resp = http_get_with_retries(session, feed_cfg["feed_url"], feed_cfg.get("browser_headers", True))
    soup = BeautifulSoup(resp.text, "html.parser")
    items: list[dict[str, Any]] = []

    selector = feed_cfg.get("article_selector", "article")
    for block in soup.select(selector):
        time_el = block.find("time", attrs={"datetime": True})
        if not time_el:
            continue
        pub_dt = parse_verifiable_datetime(str(time_el["datetime"]))
        if pub_dt is None:
            continue
        link_el = block.find("a", href=True)
        if not link_el:
            continue
        heading = block.find(["h1", "h2", "h3", "h4"])
        title = clean_title(heading.get_text(" ", strip=True) if heading else link_el.get_text(" ", strip=True))
        if not title:
            continue
        norm_url = normalize_url(str(link_el["href"]), base_url)
        items.append(
            {
                "id": stable_article_id(pub_id, norm_url),
                "title": title,
                "url": norm_url,
                "published_at": pub_dt,
            }
        )
    return items


def dedupe_articles(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    unique: list[dict[str, Any]] = []
    for item in items:
        aid = item["id"]
        url = item["url"]
        if aid in seen_ids or url in seen_urls:
            continue
        seen_ids.add(aid)
        seen_urls.add(url)
        unique.append(item)
    return unique


def process_publication(
    pub: dict[str, Any],
    feed_cfg: dict[str, Any] | None,
    previous_update: dict[str, Any] | None,
    window_start: datetime,
    window_end: datetime,
    run_timestamp_iso: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    pub_id = pub["id"]
    base_url = pub["url"]
    prev_success = previous_update.get("last_success_at") if previous_update else None

    if not feed_cfg or feed_cfg.get("method") == "none" or not feed_cfg.get("feed_url"):
        return (
            {
                "id": pub_id,
                "new_count": 0,
                "new_articles": [],
                "last_success_at": prev_success,
                "status": "unsupported",
                "method": "none",
                "error_message": (feed_cfg or {}).get("reason", "Fuente sin canal compatible verificado"),
            },
            [],
        )

    method = feed_cfg["method"]
    session = requests.Session()
    try:
        if method in ("rss", "atom"):
            raw_items = collect_rss_or_atom(session, pub_id, feed_cfg, base_url)
        elif method == "api":
            raw_items = collect_wp_api(session, pub_id, feed_cfg, base_url)
        elif method == "sitemap":
            raw_items = collect_sitemap(session, pub_id, feed_cfg, base_url, window_start, window_end)
        elif method == "html":
            raw_items = collect_html(session, pub_id, feed_cfg, base_url)
        else:
            raise ValueError(f"Método no reconocido: {method}")

        deduped_all = dedupe_articles(raw_items)

        # Filtrar estrictamente al intervalo diario [ayer 06:00, hoy 06:00) America/Mexico_City
        in_window = [
            a for a in deduped_all if window_start <= a["published_at"] < window_end
        ]
        in_window.sort(key=lambda a: a["published_at"], reverse=True)

        serialized_new = [
            {
                "id": a["id"],
                "title": a["title"],
                "url": a["url"],
                "published_at": a["published_at"].isoformat(),
            }
            for a in in_window
        ]

        # Guardar artículos recientes (últimos 30 días) en el historial
        history_cutoff = window_end - timedelta(days=30)
        serialized_history = [
            {
                "id": a["id"],
                "publication_id": pub_id,
                "title": a["title"],
                "url": a["url"],
                "published_at": a["published_at"].isoformat(),
            }
            for a in deduped_all
            if a["published_at"] >= history_cutoff
        ]

        status = "ok_with_new" if serialized_new else "ok_no_new"
        return (
            {
                "id": pub_id,
                "new_count": len(serialized_new),
                "new_articles": serialized_new,
                "last_success_at": run_timestamp_iso,
                "status": status,
                "method": method,
                "error_message": None,
            },
            serialized_history,
        )
    except Exception as exc:
        return (
            {
                "id": pub_id,
                "new_count": 0,
                "new_articles": [],
                "last_success_at": prev_success,
                "status": "error",
                "method": method,
                "error_message": str(exc)[:240],
            },
            [],
        )
    finally:
        session.close()


def merge_article_history(
    existing_history: list[dict[str, Any]],
    new_records: list[dict[str, Any]],
    window_end: datetime,
) -> list[dict[str, Any]]:
    """Fusiona el historial eliminando duplicados por ID y URL normalizada, reteniendo 90 días."""
    retention_cutoff = window_end - timedelta(days=HISTORY_RETENTION_DAYS)
    by_id: dict[str, dict[str, Any]] = {}
    seen_pub_urls: set[tuple[str, str]] = set()

    for rec in existing_history + new_records:
        dt = parse_verifiable_datetime(rec.get("published_at"))
        if dt is None or dt < retention_cutoff:
            continue
        pub_id = rec.get("publication_id", "")
        norm_url = normalize_url(rec.get("url", ""))
        aid = rec.get("id") or stable_article_id(pub_id, norm_url)
        key = (pub_id, norm_url)
        if aid in by_id or key in seen_pub_urls:
            continue
        seen_pub_urls.add(key)
        by_id[aid] = {
            "id": aid,
            "publication_id": pub_id,
            "title": rec["title"],
            "url": norm_url,
            "published_at": dt.isoformat(),
        }

    merged = list(by_id.values())
    merged.sort(key=lambda r: (r["published_at"], r["publication_id"], r["id"]), reverse=True)
    return merged


def validate_outputs() -> None:
    """Valida la integridad completa de publications.json, feeds.json, updates.json y articles.json."""
    pubs = json.loads(PUBLICATIONS_PATH.read_text(encoding="utf-8"))
    feeds = json.loads(FEEDS_PATH.read_text(encoding="utf-8"))
    updates = json.loads(UPDATES_PATH.read_text(encoding="utf-8"))
    articles = json.loads(ARTICLES_PATH.read_text(encoding="utf-8"))

    pub_ids = {p["id"] for p in pubs}
    feed_ids = set(feeds.keys())
    update_pubs = updates.get("publications", {})
    summary = updates.get("summary", {})

    if pub_ids != feed_ids:
        missing = pub_ids - feed_ids
        extra = feed_ids - pub_ids
        raise AssertionError(f"Desajuste entre publications.json y feeds.json: missing={missing}, extra={extra}")

    if pub_ids != set(update_pubs.keys()):
        raise AssertionError("Desajuste entre publications.json y updates.json")

    window_start = datetime.fromisoformat(summary["window_start"])
    window_end = datetime.fromisoformat(summary["window_end"])
    assert window_end - window_start == timedelta(days=1), "La ventana diaria debe durar exactamente 24 horas"
    assert window_start.hour == 6 and window_end.hour == 6, "La ventana debe iniciar y terminar a las 06:00"

    valid_statuses = {"ok_with_new", "ok_no_new", "error", "unsupported"}
    counts = {s: 0 for s in valid_statuses}
    total_new = 0

    for pid, entry in update_pubs.items():
        status = entry["status"]
        assert status in valid_statuses, f"Estado inválido en {pid}: {status}"
        counts[status] += 1
        new_articles = entry["new_articles"]
        assert entry["new_count"] == len(new_articles), f"Conteo inconsistente en {pid}"
        if status == "ok_with_new":
            assert entry["new_count"] > 0, f"{pid} marcado ok_with_new con 0 artículos"
        else:
            assert entry["new_count"] == 0, f"{pid} marcado {status} no debe tener artículos nuevos"

        seen_ids: set[str] = set()
        seen_urls: set[str] = set()
        for art in new_articles:
            assert art["id"] not in seen_ids, f"Artículo duplicado por ID en {pid}: {art['id']}"
            assert art["url"] not in seen_urls, f"Artículo duplicado por URL en {pid}: {art['url']}"
            seen_ids.add(art["id"])
            seen_urls.add(art["url"])
            assert art["title"].strip(), f"Título vacío en {pid}"
            assert art["url"].startswith(("http://", "https://")), f"URL inválida en {pid}"
            dt = datetime.fromisoformat(art["published_at"])
            assert window_start <= dt < window_end, (
                f"Artículo fuera de ventana en {pid}: {dt.isoformat()} fuera de "
                f"[{window_start.isoformat()}, {window_end.isoformat()})"
            )
            total_new += 1

    assert summary["sources_total"] == len(pubs)
    assert summary["sources_with_new"] == counts["ok_with_new"]
    assert summary["sources_no_new"] == counts["ok_no_new"]
    assert summary["sources_error"] == counts["error"]
    assert summary["sources_unsupported"] == counts["unsupported"]
    assert summary["sources_succeeded"] == counts["ok_with_new"] + counts["ok_no_new"]
    assert summary["total_new_articles"] == total_new

    # Verificar cero duplicados en articles.json
    hist_ids: set[str] = set()
    hist_keys: set[tuple[str, str]] = set()
    for rec in articles.get("articles", []):
        assert rec["id"] not in hist_ids, f"ID duplicado en articles.json: {rec['id']}"
        key = (rec["publication_id"], rec["url"])
        assert key not in hist_keys, f"URL duplicada en articles.json: {key}"
        hist_ids.add(rec["id"])
        hist_keys.add(key)

    print(
        f"Validación exitosa: {summary['sources_total']} publicaciones | "
        f"{summary['sources_succeeded']} consultadas correctamente | "
        f"{summary['sources_with_new']} con artículos nuevos ({total_new} artículos) | "
        f"{summary['sources_error']} errores | {summary['sources_unsupported']} sin fuente compatible | "
        f"{len(articles.get('articles', []))} artículos en historial."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Actualizador diario de artículos de Hemeroteca")
    parser.add_argument(
        "--reference-date",
        help="Fecha de referencia YYYY-MM-DD (America/Mexico_City) para pruebas deterministas",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Valida los archivos JSON existentes sin consultar fuentes externas",
    )
    args = parser.parse_args()

    if args.validate_only:
        validate_outputs()
        return 0

    window_start, window_end = compute_daily_window(args.reference_date)
    run_timestamp_iso = datetime.now(MEXICO_TZ).replace(microsecond=0).isoformat()

    pubs: list[dict[str, Any]] = json.loads(PUBLICATIONS_PATH.read_text(encoding="utf-8"))
    feeds: dict[str, dict[str, Any]] = json.loads(FEEDS_PATH.read_text(encoding="utf-8"))

    prev_updates_map: dict[str, Any] = {}
    if UPDATES_PATH.exists():
        try:
            prev_updates_map = json.loads(UPDATES_PATH.read_text(encoding="utf-8")).get("publications", {})
        except Exception:
            prev_updates_map = {}

    existing_history: list[dict[str, Any]] = []
    if ARTICLES_PATH.exists():
        try:
            existing_history = json.loads(ARTICLES_PATH.read_text(encoding="utf-8")).get("articles", [])
        except Exception:
            existing_history = []

    print(
        f"Consultando {len(pubs)} publicaciones para la ventana "
        f"[{window_start.isoformat()} -> {window_end.isoformat()})..."
    )

    updates_by_id: dict[str, dict[str, Any]] = {}
    new_history_records: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(
                process_publication,
                pub,
                feeds.get(pub["id"]),
                prev_updates_map.get(pub["id"]),
                window_start,
                window_end,
                run_timestamp_iso,
            ): pub["id"]
            for pub in pubs
        }
        for future in as_completed(futures):
            update_entry, hist_items = future.result()
            updates_by_id[update_entry["id"]] = update_entry
            new_history_records.extend(hist_items)

    # Orden estable por ID de publicación en el archivo JSON
    ordered_updates = {pid: updates_by_id[pid] for pid in sorted(updates_by_id.keys())}

    sources_with_new = sum(1 for u in ordered_updates.values() if u["status"] == "ok_with_new")
    sources_no_new = sum(1 for u in ordered_updates.values() if u["status"] == "ok_no_new")
    sources_error = sum(1 for u in ordered_updates.values() if u["status"] == "error")
    sources_unsupported = sum(1 for u in ordered_updates.values() if u["status"] == "unsupported")
    sources_monitored = len(pubs) - sources_unsupported
    sources_succeeded = sources_with_new + sources_no_new
    total_new_articles = sum(u["new_count"] for u in ordered_updates.values())

    updates_payload = {
        "summary": {
            "updated_at": run_timestamp_iso,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "timezone": "America/Mexico_City",
            "sources_total": len(pubs),
            "sources_monitored": sources_monitored,
            "sources_succeeded": sources_succeeded,
            "sources_with_new": sources_with_new,
            "sources_no_new": sources_no_new,
            "sources_error": sources_error,
            "sources_unsupported": sources_unsupported,
            "total_new_articles": total_new_articles,
        },
        "publications": ordered_updates,
    }

    merged_history = merge_article_history(existing_history, new_history_records, window_end)
    articles_payload = {
        "updated_at": run_timestamp_iso,
        "retention_days": HISTORY_RETENTION_DAYS,
        "count": len(merged_history),
        "articles": merged_history,
    }

    UPDATES_PATH.write_text(
        json.dumps(updates_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    ARTICLES_PATH.write_text(
        json.dumps(articles_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    validate_outputs()
    return 0


if __name__ == "__main__":
    sys.exit(main())
