#!/usr/bin/env python3
"""
Hemeroteca — Sistema automático de detección diaria de nuevos artículos.

Consulta las fuentes verificadas en src/data/feeds.json siguiendo el orden de prioridad:
1. RSS / Atom (feedparser)
2. APIs públicas (JSON / WordPress REST API)
3. Sitemaps XML (leyendo sub-sitemaps más recientes y verificando fecha real de publicación)
4. Scraping HTML específico permitido (BeautifulSoup)

Detección robusta por IDs no vistos (sin perder artículos por retrasos del feed o del cron):
- Un artículo es nuevo si su identificador estable no existía en src/data/articles.json
  (o si ya fue detectado en la edición diaria en curso, haciendo reintentos idempotentes).
- Se exige una fecha real de publicación verificable dentro del límite de antigüedad
  (7 días para fuentes existentes, 24 horas para fuentes recién añadidas).
- Se respeta robots.txt y no se suplanta User-Agent ante bloqueos 403.
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser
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
ROBOTS_TIMEOUT = (4, 6)
MAX_RETRIES = 2
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
HISTORY_RETENTION_DAYS = 90
NEW_ARTICLE_MAX_AGE_DAYS = 7
NEW_SOURCE_INITIAL_MAX_AGE_DAYS = 1
FUTURE_TOLERANCE_HOURS = 12
MAX_CHILD_SITEMAPS = 3
MAX_SITEMAP_CANDIDATES = 15

BOT_NAME = "HemerotecaBot"
USER_AGENT = f"{BOT_NAME}/1.0 (+https://mhalberto.github.io/Hemeroteca/; academic directory updater)"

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
    "User-Agent": USER_AGENT,
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, application/json, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}


class RobotsDisallowedError(PermissionError):
    """Indica que robots.txt prohíbe explícitamente consultar la URL solicitada."""


class RobotsCache:
    """Caché thread-safe de reglas robots.txt por origen (RFC 9309)."""

    def __init__(self, user_agent: str = BOT_NAME) -> None:
        self._user_agent = user_agent
        self._lock = threading.Lock()
        self._parsers: dict[str, RobotFileParser | None] = {}

    def _load_parser(self, origin: str, session: requests.Session) -> RobotFileParser | None:
        robots_url = f"{origin}/robots.txt"
        try:
            resp = session.get(
                robots_url,
                headers={"User-Agent": USER_AGENT},
                timeout=ROBOTS_TIMEOUT,
                allow_redirects=True,
            )
            if resp.status_code == 200:
                parser = RobotFileParser()
                parser.set_url(robots_url)
                parser.parse(resp.text.splitlines())
                return parser
            if resp.status_code in (401, 403):
                # Según RFC 9309, un 403 en robots.txt indica restricción completa
                parser = RobotFileParser()
                parser.set_url(robots_url)
                parser.parse(["User-agent: *", "Disallow: /"])
                return parser
            return None
        except requests.RequestException:
            return None

    def is_allowed(self, url: str, session: requests.Session) -> bool:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return True
        origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        with self._lock:
            if origin in self._parsers:
                parser = self._parsers[origin]
                return True if parser is None else parser.can_fetch(self._user_agent, url)

        parser = self._load_parser(origin, session)
        with self._lock:
            self._parsers[origin] = parser
        return True if parser is None else parser.can_fetch(self._user_agent, url)


def compute_edition_context(reference_iso: str | None = None) -> tuple[datetime, str, datetime, datetime]:
    """
    Calcula la marca temporal de referencia, la fecha de edición diaria (YYYY-MM-DD)
    y la ventana de referencia [ayer 06:00, hoy 06:00) en America/Mexico_City.
    """
    if reference_iso:
        if len(reference_iso) == 10:
            now_mx = datetime.strptime(reference_iso, "%Y-%m-%d").replace(
                hour=6, minute=0, second=0, microsecond=0, tzinfo=MEXICO_TZ
            )
        else:
            parsed = datetime.fromisoformat(reference_iso.replace("Z", "+00:00"))
            now_mx = parsed.astimezone(MEXICO_TZ) if parsed.tzinfo else parsed.replace(tzinfo=MEXICO_TZ)
    else:
        now_mx = datetime.now(MEXICO_TZ).replace(microsecond=0)

    edition_date = now_mx.strftime("%Y-%m-%d")
    window_end = now_mx.replace(hour=6, minute=0, second=0, microsecond=0)
    window_start = window_end - timedelta(days=1)
    return now_mx, edition_date, window_start, window_end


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
            if len(val) < 10:
                return None
            try:
                iso_candidate = val.replace("Z", "+00:00")
                dt = datetime.fromisoformat(iso_candidate)
                if dt.tzinfo is None:
                    if "T" not in val and " " not in val:
                        dt = dt.replace(hour=12, minute=0, second=0, tzinfo=MEXICO_TZ)
                    else:
                        dt = dt.replace(tzinfo=timezone.utc if assume_utc_if_naive else MEXICO_TZ)
                return dt.astimezone(MEXICO_TZ)
            except ValueError:
                pass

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
    robots: RobotsCache | None = None,
) -> requests.Response:
    """
    Realiza GET respetando robots.txt, con reintentos limitados solo ante errores
    transitorios (429/5xx/red). No suplanta User-Agent ante respuestas 403.
    """
    if robots is not None and not robots.is_allowed(url, session):
        raise RobotsDisallowedError(f"Bloqueado por robots.txt: {url}")

    last_exc: Exception | None = None
    last_resp: requests.Response | None = None

    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = session.get(
                url,
                headers=DEFAULT_HEADERS,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=True,
            )
            last_resp = resp
            if resp.status_code == 200:
                return resp
            if resp.status_code not in RETRY_STATUS_CODES or attempt == MAX_RETRIES:
                resp.raise_for_status()
        except requests.HTTPError:
            raise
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
    robots: RobotsCache | None = None,
) -> list[dict[str, Any]]:
    resp = http_get_with_retries(session, feed_cfg["feed_url"], robots=robots)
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

        pub_dt = parse_verifiable_datetime(
            entry.get("published"),
            entry.get("published_parsed"),
        )
        if pub_dt is None:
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
    robots: RobotsCache | None = None,
) -> list[dict[str, Any]]:
    resp = http_get_with_retries(session, feed_cfg["feed_url"], robots=robots)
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


def fetch_html_article_meta(
    session: requests.Session,
    url: str,
    robots: RobotsCache | None = None,
) -> tuple[str, datetime | None]:
    """
    Obtiene el título real y la fecha real de publicación (meta/JSON-LD/<time>)
    de un artículo candidato proveniente de un sitemap.
    """
    title = ""
    real_pub_dt: datetime | None = None
    try:
        resp = http_get_with_retries(session, url, robots=robots)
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

        if real_pub_dt is None:
            time_el = soup.find("time", attrs={"datetime": True})
            if time_el:
                real_pub_dt = parse_verifiable_datetime(str(time_el["datetime"]))
    except Exception:
        pass

    return title, real_pub_dt


def _numeric_sort_key(url: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", urlparse(url).path)]
    return tuple(nums) if nums else (0,)


def select_recent_child_sitemaps(root: ET.Element, limit: int = MAX_CHILD_SITEMAPS) -> list[str]:
    """
    De un <sitemapindex>, selecciona hasta `limit` sub-sitemaps más recientes,
    priorizando sitemaps de noticias/artículos y ordenando por <lastmod> DESC
    y sufijo numérico/año DESC.
    """
    entries: list[tuple[str, datetime | None]] = []
    for node in root:
        if not node.tag.lower().endswith("sitemap"):
            continue
        loc: str | None = None
        lastmod: datetime | None = None
        for el in node:
            tag = el.tag.lower()
            if tag.endswith("loc") and el.text:
                loc = el.text.strip()
            elif tag.endswith("lastmod") and el.text:
                lastmod = parse_verifiable_datetime(el.text.strip())
        if loc:
            entries.append((loc, lastmod))

    if not entries:
        return []

    keywords = ("news", "post", "article", "blog", "story")
    preferred = [e for e in entries if any(k in e[0].lower() for k in keywords)]
    pool = preferred if preferred else entries

    epoch_min = datetime(1970, 1, 1, tzinfo=MEXICO_TZ)
    pool.sort(key=lambda item: (item[1] or epoch_min, _numeric_sort_key(item[0]), item[0]), reverse=True)
    return [loc for loc, _ in pool[:limit]]


def _parse_urlset_rows(
    root: ET.Element,
    recency_cutoff: datetime,
    upper_bound: datetime,
) -> tuple[bool, list[tuple[str, datetime, str | None, bool]]]:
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
        if has_news_entries:
            if not news_date:
                continue
            pub_dt = parse_verifiable_datetime(news_date)
            if pub_dt is None or not (recency_cutoff <= pub_dt <= upper_bound):
                continue
            candidates.append((loc, pub_dt, news_title, True))
            continue

        if not lastmod or ("T" not in lastmod and " " not in lastmod):
            continue
        if lastmod_counts.get(lastmod, 0) >= 4:
            continue
        lm_dt = parse_verifiable_datetime(lastmod)
        if lm_dt is None or not (recency_cutoff <= lm_dt <= upper_bound):
            continue
        candidates.append((loc, lm_dt, None, False))

    return has_news_entries, candidates


def collect_sitemap(
    session: requests.Session,
    pub_id: str,
    feed_cfg: dict[str, Any],
    base_url: str,
    recency_cutoff: datetime,
    upper_bound: datetime,
    robots: RobotsCache | None = None,
) -> list[dict[str, Any]]:
    resp = http_get_with_retries(session, feed_cfg["feed_url"], robots=robots)
    root = ET.fromstring(resp.content)

    urlset_roots: list[ET.Element] = []
    if root.tag.lower().endswith("sitemapindex"):
        child_urls = select_recent_child_sitemaps(root, limit=MAX_CHILD_SITEMAPS)
        for child_url in child_urls:
            try:
                cresp = http_get_with_retries(session, child_url, robots=robots)
                urlset_roots.append(ET.fromstring(cresp.content))
            except Exception:
                continue
    else:
        urlset_roots.append(root)

    all_candidates: list[tuple[str, datetime, str | None, bool]] = []
    for uroot in urlset_roots:
        _, rows = _parse_urlset_rows(uroot, recency_cutoff, upper_bound)
        all_candidates.extend(rows)

    all_candidates.sort(key=lambda row: row[1], reverse=True)
    items: list[dict[str, Any]] = []

    for loc, pub_dt, news_title, is_news_item in all_candidates[:MAX_SITEMAP_CANDIDATES]:
        norm_url = normalize_url(loc, base_url)
        if urlparse(norm_url).path in ("", "/"):
            continue

        if is_news_item and news_title:
            title = clean_title(news_title)
            final_dt = pub_dt
        else:
            # Exigir fecha real de publicación en el HTML; nunca usar lastmod como fecha de publicación
            title, verified_pub_dt = fetch_html_article_meta(session, norm_url, robots=robots)
            if verified_pub_dt is None:
                continue
            final_dt = verified_pub_dt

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
    robots: RobotsCache | None = None,
) -> list[dict[str, Any]]:
    """Extracción HTML conservadora únicamente basada en <time datetime> verificable."""
    resp = http_get_with_retries(session, feed_cfg["feed_url"], robots=robots)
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


def select_new_articles_by_unseen_id(
    pub_id: str,
    deduped_items: list[dict[str, Any]],
    existing_by_id: dict[str, dict[str, Any]],
    existing_pub_urls: set[tuple[str, str]],
    pub_has_history: bool,
    now_mx: datetime,
    edition_date: str,
) -> list[dict[str, Any]]:
    """
    Determina los artículos nuevos de una publicación sin perder artículos retrasados:
    - Nuevo si su ID/URL no existía en el historial previo (articles.json), dentro de
      `NEW_ARTICLE_MAX_AGE_DAYS` (7 días) para fuentes ya conocidas o `NEW_SOURCE_INITIAL_MAX_AGE_DAYS`
      (24h) para fuentes recién incorporadas.
    - Idempotente dentro del mismo día: si un artículo ya fue marcado en la misma
      `edition_date`, se conserva en los nuevos de hoy.
    """
    max_age_days = NEW_ARTICLE_MAX_AGE_DAYS if pub_has_history else NEW_SOURCE_INITIAL_MAX_AGE_DAYS
    recency_cutoff = now_mx - timedelta(days=max_age_days)
    upper_bound = now_mx + timedelta(hours=FUTURE_TOLERANCE_HOURS)

    selected: list[dict[str, Any]] = []
    for item in deduped_items:
        pub_dt = item["published_at"]
        if not (recency_cutoff <= pub_dt <= upper_bound):
            continue

        aid = item["id"]
        norm_url = item["url"]
        prev_rec = existing_by_id.get(aid)

        if prev_rec is not None:
            # Conservar si pertenece a la edición diaria en curso (re-ejecución del mismo día)
            if prev_rec.get("edition_date") == edition_date:
                selected.append(item)
            continue

        if (pub_id, norm_url) in existing_pub_urls:
            continue

        selected.append(item)

    selected.sort(key=lambda a: a["published_at"], reverse=True)
    return selected


def process_publication(
    pub: dict[str, Any],
    feed_cfg: dict[str, Any] | None,
    previous_update: dict[str, Any] | None,
    existing_by_id: dict[str, dict[str, Any]],
    existing_pub_urls: set[tuple[str, str]],
    pub_has_history: bool,
    now_mx: datetime,
    edition_date: str,
    run_timestamp_iso: str,
    robots: RobotsCache,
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
    max_age_days = NEW_ARTICLE_MAX_AGE_DAYS if pub_has_history else NEW_SOURCE_INITIAL_MAX_AGE_DAYS
    recency_cutoff = now_mx - timedelta(days=max_age_days)
    upper_bound = now_mx + timedelta(hours=FUTURE_TOLERANCE_HOURS)

    try:
        if method in ("rss", "atom"):
            raw_items = collect_rss_or_atom(session, pub_id, feed_cfg, base_url, robots=robots)
        elif method == "api":
            raw_items = collect_wp_api(session, pub_id, feed_cfg, base_url, robots=robots)
        elif method == "sitemap":
            raw_items = collect_sitemap(
                session, pub_id, feed_cfg, base_url, recency_cutoff, upper_bound, robots=robots
            )
        elif method == "html":
            raw_items = collect_html(session, pub_id, feed_cfg, base_url, robots=robots)
        else:
            raise ValueError(f"Método no reconocido: {method}")

        deduped_all = dedupe_articles(raw_items)
        new_items = select_new_articles_by_unseen_id(
            pub_id=pub_id,
            deduped_items=deduped_all,
            existing_by_id=existing_by_id,
            existing_pub_urls=existing_pub_urls,
            pub_has_history=pub_has_history,
            now_mx=now_mx,
            edition_date=edition_date,
        )

        # Incluir artículos ya marcados en la edición de hoy aunque ya hayan salido del feed corto
        selected_ids = {a["id"] for a in new_items}
        for rec in existing_by_id.values():
            if rec.get("publication_id") == pub_id and rec.get("edition_date") == edition_date:
                if rec["id"] not in selected_ids:
                    parsed_dt = parse_verifiable_datetime(rec.get("published_at"))
                    if parsed_dt is not None:
                        new_items.append(
                            {
                                "id": rec["id"],
                                "title": rec["title"],
                                "url": rec["url"],
                                "published_at": parsed_dt,
                            }
                        )
                        selected_ids.add(rec["id"])
        new_items.sort(key=lambda a: a["published_at"], reverse=True)

        serialized_new = [
            {
                "id": a["id"],
                "title": a["title"],
                "url": a["url"],
                "published_at": a["published_at"].isoformat(),
            }
            for a in new_items
        ]
        new_id_set = {a["id"] for a in serialized_new}

        # Guardar artículos recientes (últimos 30 días) en el historial
        history_cutoff = now_mx - timedelta(days=30)
        serialized_history: list[dict[str, Any]] = []
        for a in deduped_all:
            if a["published_at"] < history_cutoff:
                continue
            record: dict[str, Any] = {
                "id": a["id"],
                "publication_id": pub_id,
                "title": a["title"],
                "url": a["url"],
                "published_at": a["published_at"].isoformat(),
                "detected_at": run_timestamp_iso,
            }
            if a["id"] in new_id_set:
                record["edition_date"] = edition_date
            serialized_history.append(record)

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
    except RobotsDisallowedError as exc:
        return (
            {
                "id": pub_id,
                "new_count": 0,
                "new_articles": [],
                "last_success_at": prev_success,
                "status": "unsupported",
                "method": method,
                "error_message": str(exc)[:240],
            },
            [],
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
    reference_now: datetime,
) -> list[dict[str, Any]]:
    """Fusiona el historial preservando metadatos previos y reteniendo 90 días sin duplicados."""
    retention_cutoff = reference_now - timedelta(days=HISTORY_RETENTION_DAYS)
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
        entry: dict[str, Any] = {
            "id": aid,
            "publication_id": pub_id,
            "title": rec["title"],
            "url": norm_url,
            "published_at": dt.isoformat(),
        }
        if rec.get("detected_at"):
            entry["detected_at"] = rec["detected_at"]
        if rec.get("edition_date"):
            entry["edition_date"] = rec["edition_date"]
        by_id[aid] = entry

    merged = list(by_id.values())
    merged.sort(key=lambda r: (r["published_at"], r["publication_id"], r["id"]), reverse=True)
    return merged


def validate_outputs(
    publications_path: Path = PUBLICATIONS_PATH,
    feeds_path: Path = FEEDS_PATH,
    updates_path: Path = UPDATES_PATH,
    articles_path: Path = ARTICLES_PATH,
) -> None:
    """Valida la integridad completa de publications.json, feeds.json, updates.json y articles.json."""
    pubs = json.loads(publications_path.read_text(encoding="utf-8"))
    feeds = json.loads(feeds_path.read_text(encoding="utf-8"))
    updates = json.loads(updates_path.read_text(encoding="utf-8"))
    articles = json.loads(articles_path.read_text(encoding="utf-8"))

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

    updated_at = datetime.fromisoformat(summary["updated_at"])
    max_age_days = int(summary.get("max_age_days", NEW_ARTICLE_MAX_AGE_DAYS))
    recency_floor = updated_at - timedelta(days=max_age_days + 1)
    future_ceiling = updated_at + timedelta(hours=FUTURE_TOLERANCE_HOURS + 1)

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
            assert recency_floor <= dt <= future_ceiling, (
                f"Artículo fuera de límite de antigüedad en {pid}: {dt.isoformat()}"
            )
            total_new += 1

    assert summary["sources_total"] == len(pubs)
    assert summary["sources_with_new"] == counts["ok_with_new"]
    assert summary["sources_no_new"] == counts["ok_no_new"]
    assert summary["sources_error"] == counts["error"]
    assert summary["sources_unsupported"] == counts["unsupported"]
    assert summary["sources_succeeded"] == counts["ok_with_new"] + counts["ok_no_new"]
    assert summary["total_new_articles"] == total_new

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

    now_mx, edition_date, window_start, window_end = compute_edition_context(args.reference_date)
    run_timestamp_iso = now_mx.isoformat()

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

    existing_by_id: dict[str, dict[str, Any]] = {}
    existing_pub_urls: set[tuple[str, str]] = set()
    pubs_with_history: set[str] = set()
    for rec in existing_history:
        aid = rec.get("id")
        pid = rec.get("publication_id", "")
        url = normalize_url(rec.get("url", ""))
        if aid:
            existing_by_id[aid] = rec
        if pid and url:
            existing_pub_urls.add((pid, url))
            pubs_with_history.add(pid)

    robots = RobotsCache()

    print(
        f"Consultando {len(pubs)} publicaciones para la edición {edition_date} "
        f"(detección por IDs no vistos, máx. {NEW_ARTICLE_MAX_AGE_DAYS} días)..."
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
                existing_by_id,
                existing_pub_urls,
                pub["id"] in pubs_with_history,
                now_mx,
                edition_date,
                run_timestamp_iso,
                robots,
            ): pub["id"]
            for pub in pubs
        }
        for future in as_completed(futures):
            update_entry, hist_items = future.result()
            updates_by_id[update_entry["id"]] = update_entry
            new_history_records.extend(hist_items)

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
            "edition_date": edition_date,
            "detection_mode": "unseen_id",
            "max_age_days": NEW_ARTICLE_MAX_AGE_DAYS,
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

    merged_history = merge_article_history(existing_history, new_history_records, now_mx)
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
