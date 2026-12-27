#!/usr/bin/env python3
"""
Hemeroteca — Recolector RSS/Atom para la sección Noticias.

Características:
- Consulta concurrente con límites y timeouts prudentes sobre fuentes activas en src/data/news-sources.json.
- Respeto a robots.txt y respuestas HTTP; un canal defectuoso nunca detiene la recolección.
- Fechas normalizadas en UTC (ISO-8601 con sufijo Z); localización delegada al frontend.
- Clasificación determinista multilingüe en 14 categorías (sin APIs de IA de pago).
- Distinción entre país de origen del medio (source_country) y países/regiones mencionados.
- Deduplicación exacta por ID/URL normalizada, detección conservadora de posibles duplicados por título
  y agrupación determinista de cobertura relacionada (sin eliminar perspectivas de distintos medios).
- Historial persistente en src/data/news-history.json y JSON optimizado para frontend en src/data/news.json.
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import os
import re
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import feedparser
import requests
from bs4 import BeautifulSoup

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from rss_engine.http_client import FetchOutcome, ThreadLocalSessionPool, fetch_feed_conditional
from rss_engine.metrics import RunMetrics
from rss_engine.robots import PersistentRobotsCache
from rss_engine.scheduler import (
    DomainCircuitBreaker,
    DomainRateLimiter,
    compute_adaptive_interval,
    compute_base_interval_minutes,
    domain_group_key,
)
from rss_engine.security import sanitize_article_url
from rss_engine.storage import load_daily_partitions, save_daily_partitions, write_json_atomic

ROOT_DIR = SCRIPTS_DIR.parent
DATA_DIR = ROOT_DIR / "src" / "data"
CONFIG_PATH = ROOT_DIR / "config" / "collector.json"
STATE_DIR = ROOT_DIR / "state"
COLLECTOR_STATE_PATH = STATE_DIR / "collector-state.json"
ROBOTS_CACHE_PATH = STATE_DIR / "robots-cache.json"
LAST_METRICS_PATH = STATE_DIR / "last-run-metrics.json"

NEWS_SOURCES_PATH = DATA_DIR / "news-sources.json"
NEWS_FRONTEND_PATH = DATA_DIR / "news.json"
NEWS_HISTORY_PATH = DATA_DIR / "news-history.json"
NEWS_DAYS_DIR = DATA_DIR / "news" / "days"
NEWS_INDEX_PATH = DATA_DIR / "news" / "index.json"
NEWS_STATUS_PATH = DATA_DIR / "news-status.json"
NEWS_METRICS_PATH = DATA_DIR / "news-metrics.json"

BOT_NAME = "HemerotecaBot"
USER_AGENT = f"{BOT_NAME}/2.0 (+https://mhalberto.github.io/Hemeroteca/bot/; RSS aggregator)"
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}

MAX_WORKERS = 8
REQUEST_TIMEOUT = (6, 12)
ROBOTS_TIMEOUT = (4, 6)
MAX_RETRIES = 1
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_ITEMS_PER_SOURCE = 20
MAX_FRONTEND_ARTICLES = 1500
NEW_BADGE_HOURS = 12
FUTURE_TOLERANCE_HOURS = 12

# Solo parámetros conocidamente de seguimiento/marketing (nunca eliminar parámetros identificadores como id, p, story)
TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "dclid",
    "mc_cid",
    "mc_eid",
    "igshid",
    "ref",
    "ref_src",
    "at_medium",
    "at_campaign",
    "cmpid",
    "ocid",
}

SUSPENDED_STATES = {
    "suspended_auth",
    "suspended_protection",
    "robots_disallowed",
    "disabled_404",
    "disabled_410",
}

PRIORITY_GLOBAL_OUTLETS = {
    "bbc",
    "bbc-mundo",
    "reuters",
    "ap",
    "the-guardian",
    "nytimes",
    "al-jazeera",
    "dw",
    "france24",
    "euronews",
    "el-pais",
    "foreign-affairs",
    "foreign-policy",
    "the-diplomat",
}

NEWS_CATEGORIES: tuple[str, ...] = (
    "Política",
    "Geopolítica",
    "Guerras y conflictos",
    "Economía",
    "Sociedad",
    "Derechos humanos",
    "Movimientos sociales",
    "Migración",
    "Ciencia",
    "Tecnología",
    "Inteligencia artificial",
    "Medioambiente",
    "Cultura",
    "Noticias generales",
)

# Reglas deterministas multilingües por categoría temática
CATEGORY_RULES: dict[str, tuple[str, ...]] = {
    "Guerras y conflictos": (
        "guerra", "war", "conflict", "conflicto", "airstrike", "bombardeo", "misil", "missile",
        "ceasefire", "alto el fuego", "tregua", "troops", "tropas", "ejercito", "military",
        "militar", "invasion", "invasión", "frontline", "frente de batalla", "artillery",
        "drones", "drone attack", "ataque aereo", "ataque armado", "guerre", "krieg",
        "hostages", "rehenes", "gaza", "donbas", "kharkiv", "sudan fighting", "militia",
        "milicia", "insurgent", "insurgencia", "battle", "batalla", "genocide", "genocidio",
    ),
    "Geopolítica": (
        "geopolitic", "geopolitica", "diplomacia", "diplomacy", "diplomat", "foreign policy",
        "politica exterior", "relaciones internacionales", "international relations", "nato",
        "otan", "un security council", "consejo de seguridad", "sanctions", "sanciones",
        "treaty", "tratado", "summit", "cumbre", "bilateral", "embassy", "embajada",
        "tariff", "arancel", "sovereignty", "soberania", "border dispute", "disputa territorial",
        "brics", "g7", "g20", "european union", "union europea", "indo-pacific", "south china sea",
        "mar de china", "taiwan strait", "estrecho de taiwan", "nuclear deal", "acuerdo nuclear",
        "espionage", "espionaje", "geopolitique", "außenpolitik",
    ),
    "Política": (
        "eleccion", "election", "elections", "president", "presidente", "presidenta", "parliament",
        "parlamento", "congreso", "congress", "senado", "senate", "gobierno", "government",
        "ministro", "minister", "primer ministro", "prime minister", "alcalde", "mayor",
        "gobernador", "gobernadora", "governor", "partido", "legislat", "reforma", "ley",
        "constitucion", "supreme court", "suprema corte", "tribunal", "votacion", "vote",
        "campaña", "campaign", "politique", "politik", "politica", "cabinet", "gabinete",
        "morena", "pan", "pri", "sheinbaum", "trump", "biden", "macron", "starmer",
    ),
    "Economía": (
        "economia", "economy", "economic", "inflacion", "inflation", "central bank",
        "banco central", "banxico", "federal reserve", "fed", "gdp", "pib", "recession",
        "recesion", "markets", "mercados", "stock", "bolsa", "peso mexicano", "dolar", "dollar",
        "euro", "debt", "deuda", "budget", "presupuesto", "trade", "comercio", "export",
        "import", "oil", "petroleo", "pemex", "imf", "fmi", "world bank", "banco mundial",
        "unemployment", "desempleo", "salario", "wage", "economie", "wirtschaft", "finanzas",
        "finance", "banking", "banca", "inversion", "investment", "fiscal", "impuestos", "tax",
    ),
    "Inteligencia artificial": (
        "inteligencia artificial", "artificial intelligence", "openai", "chatgpt", "claude",
        "anthropic", "gemini", "deepmind", "llm", "large language model", "machine learning",
        "aprendizaje automatico", "neural network", "red neuronal", "generative ai", "ia generativa",
        "deepseek", "nvidia ai", "agi", "autonomous agent", "chatbot", "ai model", "modelo de ia",
        "ai regulation", "regulacion de la ia", "ki-modell", "intelligence artificielle",
    ),
    "Tecnología": (
        "tecnologia", "technology", "software", "hardware", "cybersecurity", "ciberseguridad",
        "hack", "hacker", "ransomware", "smartphone", "iphone", "android", "semiconductor",
        "microchip", "chip", "apple", "google", "microsoft", "meta", "amazon", "tesla",
        "startup", "silicon valley", "internet", "5g", "telecom", "cloud computing", "nube",
        "quantum computing", "computacion cuantica", "robot", "robotics", "robotica",
        "privacy", "privacidad digital", "social media", "redes sociales", "tiktok",
    ),
    "Ciencia": (
        "ciencia", "science", "scientific", "cientific", "research", "investigacion", "study finds",
        "estudio revela", "nasa", "esa", "space", "espacio", "telescope", "telescopio", "jwst",
        "mars", "marte", "astronomy", "astronomia", "physics", "fisica", "biology", "biologia",
        "genome", "genoma", "dna", "adn", "vaccine", "vacuna", "cancer", "neuroscience",
        "neurociencia", "archaeology", "arqueologia", "fossil", "fosil", "evolution", "evolucion",
        "quantum", "cuantic", "planet", "planeta", "asteroid", "asteroide", "salud publica",
    ),
    "Medioambiente": (
        "cambio climatico", "climate change", "global warming", "calentamiento global",
        "medioambiente", "medio ambiente", "environment", "biodiversity", "biodiversidad",
        "deforestation", "deforestacion", "wildfire", "incendio forestal", "drought", "sequia",
        "hurricane", "huracan", "otis", "john", "flood", "inundacion", "renewable", "renovable",
        "solar", "emissions", "emisiones", "carbon", "carbono", "cop29", "cop30", "cop31",
        "pollution", "contaminacion", "ocean", "oceano", "glacier", "glaciar", "ecologia",
        "ecology", "conservation", "conservacion", "water crisis", "crisis hidrica",
    ),
    "Derechos humanos": (
        "derechos humanos", "human rights", "amnesty", "amnistia", "torture", "tortura",
        "detention", "detencion arbitraria", "press freedom", "libertad de prensa",
        "libertad de expresion", "free speech", "journalist killed", "periodista asesinado",
        "desaparicion forzada", "desaparecidos", "enforced disappearance", "ayotzinapa",
        "war crime", "crimen de guerra", "icc", "corte penal internacional", "censorship",
        "censura", "political prisoner", "preso politico", "indigenous rights", "pueblos indigenas",
        "gender violence", "violencia de genero", "feminicidio", "discrimination", "discriminacion",
    ),
    "Movimientos sociales": (
        "protest", "protesta", "manifestacion", "demonstration", "strike", "huelga", "paro",
        "union", "sindicato", "activist", "activista", "movimiento social", "social movement",
        "marcha", "rally", "grassroots", "colectivo", "student protest", "protesta estudiantil",
        "feminist", "feminismo", "blockade", "bloqueo carretero", "normalistas", "labor rights",
        "derechos laborales", "civil resistance", "resistencia civil",
    ),
    "Migración": (
        "migracion", "migration", "migrant", "migrante", "refugee", "refugiado", "asylum",
        "asilo", "deportation", "deportacion", "border wall", "frontera sur", "frontera norte",
        "caravana migrante", "displaced", "desplazado", "desplazamiento forzado", "unhcr",
        "acnur", "immigration", "inmigracion", "crossing", "cruce fronterizo", "mediterranean boat",
    ),
    "Cultura": (
        "cultura", "culture", "literature", "literatura", "libro", "book review", "novel",
        "novela", "cinema", "cine", "film", "pelicula", "music", "musica", "museum", "museo",
        "exhibition", "exposicion", "theater", "teatro", "art", "arte", "architecture",
        "arquitectura", "festival", "poetry", "poesia", "nobel de literatura", "patrimonio",
        "heritage", "history", "historia", "filosofia", "philosophy", "essay", "ensayo",
    ),
    "Sociedad": (
        "sociedad", "society", "educacion", "education", "school", "escuela", "universidad",
        "university", "housing", "vivienda", "poverty", "pobreza", "inequality", "desigualdad",
        "public health", "salud", "hospital", "seguridad", "crime", "violencia", "community",
        "comunidad", "urban", "transporte", "agua potable", "servicios publicos", "familia",
        "youth", "juventud", "aging", "envejecimiento", "demografia",
    ),
}

# Diccionario de alta confianza para países mencionados (distinto al país de origen del medio)
COUNTRY_PATTERNS: dict[str, tuple[str, ...]] = {
    "MX": ("mexico", "méxico", "mexican", "mexicano", "mexicana", "cdmx", "acapulco", "guerrero", "chilpancingo", "oaxaca", "chiapas", "jalisco", "monterrey", "sheinbaum"),
    "US": ("estados unidos", "united states", "u.s.", "ee.uu.", "washington", "white house", "casa blanca", "pentagon", "pentagono", "new york", "california", "texas"),
    "UA": ("ucrania", "ukraine", "ukrainian", "ucraniano", "kyiv", "kiev", "zelensky", "zelenski", "kharkiv", "odessa"),
    "RU": ("rusia", "russia", "russian", "ruso", "moscu", "moscú", "moscow", "kremlin", "putin"),
    "CN": ("china", "chinese", "chino", "pekin", "pekín", "beijing", "shanghai", "xi jinping"),
    "TW": ("taiwan", "taiwán", "taipei", "taiwanese"),
    "IL": ("israel", "israeli", "israelí", "jerusalen", "jerusalén", "jerusalem", "tel aviv", "netanyahu"),
    "PS": ("palestina", "palestine", "palestinian", "palestino", "gaza", "cisjordania", "west bank", "rafah"),
    "IR": ("iran", "irán", "iranian", "iraní", "teheran", "teherán", "tehran"),
    "LB": ("libano", "líbano", "lebanon", "lebanese", "beirut", "hezbollah"),
    "SY": ("siria", "syria", "syrian", "damasco", "damascus"),
    "TR": ("turquia", "turquía", "turkey", "turkiye", "ankara", "estambul", "istanbul", "erdogan"),
    "SA": ("arabia saudita", "arabia saudi", "saudi arabia", "riad", "riyadh"),
    "AE": ("emiratos arabes", "united arab emirates", "dubai", "abu dhabi"),
    "QA": ("catar", "qatar", "doha"),
    "IQ": ("irak", "iraq", "iraqi", "bagdad", "baghdad", "kurdistan"),
    "YE": ("yemen", "houthi", "huties", "sanaa"),
    "GB": ("reino unido", "united kingdom", "britain", "british", "londres", "london", "inglaterra", "england", "scotland"),
    "FR": ("francia", "france", "french", "frances", "paris", "parís", "macron"),
    "DE": ("alemania", "germany", "german", "aleman", "berlin", "berlín", "bundestag"),
    "ES": ("espana", "españa", "spain", "spanish", "madrid", "barcelona", "cataluna"),
    "IT": ("italia", "italy", "italian", "roma", "rome", "meloni"),
    "PL": ("polonia", "poland", "polish", "varsovia", "warsaw"),
    "JP": ("japon", "japón", "japan", "japanese", "tokio", "tokyo"),
    "KR": ("corea del sur", "south korea", "seul", "seúl", "seoul"),
    "KP": ("corea del norte", "north korea", "pyongyang", "kim jong"),
    "IN": ("india", "indian", "nueva delhi", "new delhi", "modi", "mumbai"),
    "PK": ("pakistan", "pakistán", "pakistani", "islamabad", "karachi"),
    "BD": ("banglades", "bangladés", "bangladesh", "dhaka"),
    "PH": ("filipinas", "philippines", "manila"),
    "ID": ("indonesia", "yakarta", "jakarta"),
    "VN": ("vietnam", "hanoi"),
    "TH": ("tailandia", "thailand", "bangkok"),
    "MM": ("myanmar", "birmania", "burma"),
    "AF": ("afganistan", "afganistán", "afghanistan", "kabul", "taliban"),
    "SG": ("singapur", "singapore"),
    "HK": ("hong kong",),
    "ZA": ("sudafrica", "sudáfrica", "south africa", "johannesburg", "pretoria"),
    "NG": ("nigeria", "nigerian", "lagos", "abuja"),
    "KE": ("kenia", "kenya", "nairobi"),
    "ET": ("etiopia", "etiopía", "ethiopia", "addis ababa"),
    "SD": ("sudan", "sudán", "khartoum", "jartum", "darfur"),
    "EG": ("egipto", "egypt", "egyptian", "el cairo", "cairo"),
    "MA": ("marruecos", "morocco", "rabat"),
    "CD": ("congo", "kinshasa", "drc"),
    "AR": ("argentina", "argentino", "buenos aires", "milei"),
    "BR": ("brasil", "brazil", "brazilian", "brasilia", "sao paulo", "lula"),
    "CL": ("chile", "chilean", "chileno", "santiago de chile"),
    "CO": ("colombia", "colombian", "colombiano", "bogota", "bogotá", "petro"),
    "PE": ("peru", "perú", "peruvian", "peruano", "lima"),
    "EC": ("ecuador", "ecuadorian", "quito", "guayaquil"),
    "VE": ("venezuela", "venezuelan", "venezolano", "caracas", "maduro"),
    "BO": ("bolivia", "bolivian", "la paz"),
    "UY": ("uruguay", "montevideo"),
    "PY": ("paraguay", "asuncion", "asunción"),
    "SV": ("el salvador", "bukele", "san salvador"),
    "GT": ("guatemala",),
    "NI": ("nicaragua", "managua"),
    "CR": ("costa rica",),
    "PA": ("panama", "panamá"),
    "CU": ("cuba", "cuban", "cubano", "la habana", "havana"),
    "HT": ("haiti", "haití", "port-au-prince"),
    "CA": ("canada", "canadá", "canadian", "ottawa", "toronto"),
    "AU": ("australia", "australian", "canberra", "sydney", "melbourne"),
    "NZ": ("nueva zelanda", "new zealand", "wellington", "auckland"),
}

REGION_PATTERNS: dict[str, tuple[str, ...]] = {
    "Acapulco": ("acapulco", "acapulqueno", "costera miguel aleman", "diamante acapulco"),
    "Guerrero": ("guerrero", "guerrerense", "chilpancingo", "iguala", "taxco", "zihuatanejo", "ayotzinapa", "tlapa", "costa grande", "costa chica", "tierra caliente"),
    "Oriente Medio": ("oriente medio", "medio oriente", "middle east", "gaza", "cisjordania", "israel", "palestina", "iran", "libano", "siria", "yemen"),
    "Unión Europea": ("union europea", "unión europea", "european union", "bruselas", "brussels"),
    "América Latina": ("america latina", "américa latina", "latinoamerica", "latin america"),
}

STOPWORDS = {
    "para", "como", "pero", "sobre", "entre", "desde", "hasta", "contra", "tras", "ante",
    "bajo", "hacia", "segun", "donde", "cuando", "quien", "cual", "unos", "unas", "este",
    "esta", "estos", "estas", "todo", "toda", "todos", "todas", "otro", "otra", "otros",
    "mas", "menos", "muy", "tambien", "solo", "puede", "pueden", "dice", "dicen", "seria",
    "that", "with", "from", "this", "have", "will", "into", "over", "after", "about",
    "their", "there", "which", "would", "could", "should", "what", "when", "where", "while",
    "says", "said", "amid", "more", "than", "they", "them", "been", "were", "have", "your",
    "pour", "dans", "avec", "plus", "sans", "sous", "entre", "apres", "avant", "cette",
    "uber", "nach", "auch", "noch", "mehr", "wird", "sind", "eine", "einen", "einem",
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


def strip_accents_lower(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text.lower())
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def normalize_url(raw_url: str, base_url: str | None = None) -> str:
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
    filtered_q = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    filtered_q.sort()
    return urlunparse((scheme, netloc, path, "", urlencode(filtered_q, doseq=True), ""))


def stable_news_id(source_id: str, normalized_url: str) -> str:
    return hashlib.sha256(f"{source_id}|{normalized_url}".encode("utf-8")).hexdigest()[:16]


def clean_plain_text(raw_html: str | None, max_chars: int = 260) -> str:
    if not raw_html:
        return ""
    text = BeautifulSoup(html_lib.unescape(raw_html), "html.parser").get_text(" ", strip=True)
    text = " ".join(text.split())
    if len(text) > max_chars:
        cut = text[: max_chars - 1].rsplit(" ", 1)[0]
        return f"{cut}…"
    return text


def parse_utc_datetime(
    raw_value: str | None = None,
    struct_time_val: time.struct_time | None = None,
) -> datetime | None:
    """Convierte cualquier fecha RSS/Atom verificable a datetime UTC."""
    if raw_value:
        val = raw_value.strip()
        if len(val) >= 10:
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

    if struct_time_val is not None:
        try:
            return datetime(
                struct_time_val.tm_year,
                struct_time_val.tm_mon,
                struct_time_val.tm_mday,
                struct_time_val.tm_hour,
                struct_time_val.tm_min,
                struct_time_val.tm_sec,
                tzinfo=timezone.utc,
            )
        except (TypeError, ValueError):
            return None
    return None


def to_utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _contains_term(haystack: str, term: str) -> bool:
    escaped = re.escape(term)
    return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", haystack) is not None


def classify_article(
    title: str,
    summary: str,
    rss_tags: list[str],
    source_categories: list[str],
) -> tuple[str, list[str]]:
    """
    Clasificación determinista en las 14 categorías temáticas usando título,
    etiquetas del RSS, resumen y categorías base del medio.
    """
    norm_title = strip_accents_lower(title)
    norm_tags = strip_accents_lower(" ".join(rss_tags))
    norm_summary = strip_accents_lower(summary)

    scores: dict[str, int] = {cat: 0 for cat in NEWS_CATEGORIES}
    for cat, terms in CATEGORY_RULES.items():
        score = 0
        for raw_term in terms:
            term = strip_accents_lower(raw_term)
            if _contains_term(norm_title, term):
                score += 3
            elif norm_tags and _contains_term(norm_tags, term):
                score += 2
            elif norm_summary and _contains_term(norm_summary, term):
                score += 1
        scores[cat] = score

    # Prior ligero según las categorías declaradas por el medio (excepto "Noticias generales")
    for idx, sc in enumerate(source_categories):
        if sc in scores and sc != "Noticias generales":
            scores[sc] += 2 if idx == 0 else 1

    ranked = sorted(
        ((sc, cat) for cat, sc in scores.items() if sc > 0 and cat != "Noticias generales"),
        key=lambda pair: (-pair[0], NEWS_CATEGORIES.index(pair[1])),
    )

    if not ranked:
        fallback = next((c for c in source_categories if c in NEWS_CATEGORIES), "Noticias generales")
        return fallback, [fallback]

    primary = ranked[0][1]
    selected = [primary]
    for score, cat in ranked[1:]:
        if score >= 2 and len(selected) < 4:
            selected.append(cat)

    return primary, selected


def extract_mentioned_places(title: str, summary: str) -> tuple[list[str], list[str]]:
    """
    Identifica países y regiones mencionados explícitamente en el texto con alta confianza.
    Se mantiene separado del país de origen del medio.
    """
    haystack = strip_accents_lower(f"{title} {summary}")
    countries: list[str] = []
    for iso_code, terms in COUNTRY_PATTERNS.items():
        if any(_contains_term(haystack, strip_accents_lower(t)) for t in terms):
            countries.append(iso_code)

    regions: list[str] = []
    for reg_name, terms in REGION_PATTERNS.items():
        if any(_contains_term(haystack, strip_accents_lower(t)) for t in terms):
            regions.append(reg_name)

    return countries[:5], regions[:4]


def title_tokens(title: str) -> set[str]:
    cleaned = strip_accents_lower(title)
    words = re.findall(r"[a-z0-9]{4,}", cleaned)
    return {w for w in words if w not in STOPWORDS}


def annotate_duplicates_and_clusters(articles: list[dict[str, Any]]) -> int:
    """
    1. Detecta posibles duplicados por título dentro del mismo medio (sin eliminar distintos medios).
    2. Agrupa cobertura relacionada entre distintos medios de forma conservadora (misma ventana de 24h
       y alta superposición léxica), preparando el esquema cluster_id para futuro ML.
    Devuelve la cantidad de clústeres multi-medio creados.
    """
    n = len(articles)
    tokens_list = [title_tokens(a["title"]) for a in articles]
    times_list = [parse_utc_datetime(a["published_at"]) for a in articles]

    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    # Limpiar anotaciones previas antes de recalcular sobre la ventana actual
    for a in articles:
        a.pop("cluster_id", None)
        a.pop("possible_duplicate_of", None)

    for i in range(n):
        ti = tokens_list[i]
        dti = times_list[i]
        if len(ti) < 3 or dti is None:
            continue
        # Como la lista está ordenada por fecha DESC, cortar al superar 24 horas
        for j in range(i + 1, n):
            dtj = times_list[j]
            if dtj is None:
                continue
            if abs((dti - dtj).total_seconds()) > 86400:
                if dti > dtj:
                    break
                continue
            tj = tokens_list[j]
            if len(tj) < 3:
                continue
            inter = len(ti & tj)
            if inter < 3:
                continue
            union_size = len(ti | tj)
            jaccard = inter / union_size if union_size else 0.0

            same_outlet = articles[i]["outlet_id"] == articles[j]["outlet_id"]
            if same_outlet:
                if jaccard >= 0.80 and "possible_duplicate_of" not in articles[j]:
                    articles[j]["possible_duplicate_of"] = articles[i]["id"]
            else:
                # Estrategia conservadora para evitar falsos positivos entre medios distintos
                shared_country = bool(
                    set(articles[i].get("mentioned_countries", []))
                    & set(articles[j].get("mentioned_countries", []))
                )
                if jaccard >= 0.50 or (shared_country and inter >= 3 and jaccard >= 0.42):
                    union(i, j)

    groups: dict[int, list[int]] = {}
    for idx in range(n):
        root = find(idx)
        groups.setdefault(root, []).append(idx)

    cluster_count = 0
    for idxs in groups.values():
        distinct_outlets = {articles[k]["outlet_id"] for k in idxs}
        if len(distinct_outlets) >= 2:
            seed = "|".join(sorted(articles[k]["id"] for k in idxs))
            cid = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
            for k in idxs:
                articles[k]["cluster_id"] = cid
            cluster_count += 1

    return cluster_count


def fetch_feed_with_retries(
    session: requests.Session,
    rss_url: str,
    robots: RobotsCache | None = None,
) -> requests.Response:
    if robots is not None and not robots.is_allowed(rss_url, session):
        raise PermissionError(f"Bloqueado por robots.txt: {rss_url}")

    last_exc: Exception | None = None
    last_resp: requests.Response | None = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = session.get(rss_url, headers=HEADERS, timeout=REQUEST_TIMEOUT, allow_redirects=True)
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
    raise RuntimeError(f"Error al consultar {rss_url}")


def parse_feed_entries(
    source: dict[str, Any],
    content: bytes,
    now_utc: datetime,
) -> list[dict[str, Any]]:
    """Parsea entradas RSS/Atom de una fuente y las normaliza al esquema de noticias."""
    parsed = feedparser.parse(content)
    if getattr(parsed, "bozo", False) and not parsed.entries:
        raise ValueError(f"Feed malformado: {parsed.bozo_exception}")

    now_iso = to_utc_iso(now_utc)
    future_limit = now_utc + timedelta(hours=FUTURE_TOLERANCE_HOURS)
    results: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    for entry in parsed.entries[: MAX_ITEMS_PER_SOURCE * 2]:
        if len(results) >= MAX_ITEMS_PER_SOURCE:
            break
        raw_link = entry.get("link") or entry.get("id")
        if not raw_link or not isinstance(raw_link, str):
            continue
        resolved_link = raw_link.strip()
        if resolved_link.startswith("/"):
            resolved_link = urljoin(source["website"], resolved_link)
        safe_link = sanitize_article_url(resolved_link)
        if not safe_link:
            continue

        title = clean_plain_text(entry.get("title"), max_chars=240)
        if not title:
            continue

        pub_dt = parse_utc_datetime(entry.get("published"), entry.get("published_parsed"))
        if pub_dt is None:
            pub_dt = parse_utc_datetime(entry.get("updated"), entry.get("updated_parsed"))
        if pub_dt is None or pub_dt > future_limit:
            continue

        norm_url = normalize_url(safe_link, source["website"])
        aid = stable_news_id(source["id"], norm_url)
        if aid in seen_ids or norm_url in seen_urls:
            continue
        seen_ids.add(aid)
        seen_urls.add(norm_url)

        summary = clean_plain_text(entry.get("summary") or entry.get("description"), max_chars=260)
        if summary.lower() == title.lower():
            summary = ""

        rss_tags = [
            str(t.get("term") or t.get("label") or "").strip()
            for t in (entry.get("tags") or [])
            if isinstance(t, dict) and (t.get("term") or t.get("label"))
        ]

        primary_cat, categories = classify_article(
            title=title,
            summary=summary,
            rss_tags=rss_tags,
            source_categories=source.get("categories") or [],
        )
        mentioned_countries, mentioned_regions = extract_mentioned_places(title, summary)
        raw_guid = entry.get("id") or entry.get("guid")
        rss_guid = str(raw_guid).strip()[:250] if isinstance(raw_guid, str) and raw_guid.strip() else None
        content_hash = hashlib.sha256(f"{title}|{summary}".encode("utf-8")).hexdigest()[:12]

        record: dict[str, Any] = {
            "id": aid,
            "url": safe_link,
            "normalized_url": norm_url,
            "title": title,
            "summary": summary,
            "source_id": source["id"],
            "outlet_id": source["outlet_id"],
            "source_name": source["name"],
            "source_country": source["country"],
            "source_region": source.get("region"),
            "source_continent": source["continent"],
            "source_subregion": source.get("subregion"),
            "source_scope": source["scope"],
            "mentioned_countries": mentioned_countries,
            "mentioned_regions": mentioned_regions,
            "primary_category": primary_cat,
            "categories": categories,
            "published_at": to_utc_iso(pub_dt),
            "detected_at": now_iso,
            "last_seen_at": now_iso,
            "language": source["language"],
            "content_hash": content_hash,
        }
        if rss_guid:
            record["rss_guid"] = rss_guid
        results.append(record)
    return results


def fetch_source(
    source: dict[str, Any],
    now_utc: datetime,
    prev_status: dict[str, Any] | None,
    robots: RobotsCache,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    session = requests.Session()
    now_iso = to_utc_iso(now_utc)
    prev_success = prev_status.get("last_success_at") if prev_status else None
    try:
        resp = fetch_feed_with_retries(session, source["rss_url"], robots=robots)
        items = parse_feed_entries(source, resp.content, now_utc)
        return (
            {
                "id": source["id"],
                "outlet_id": source["outlet_id"],
                "name": source["name"],
                "status": "ok",
                "http_status": resp.status_code,
                "items_fetched": len(items),
                "last_success_at": now_iso,
                "last_error": None,
            },
            items,
        )
    except Exception as exc:
        http_code = getattr(getattr(exc, "response", None), "status_code", None)
        return (
            {
                "id": source["id"],
                "outlet_id": source["outlet_id"],
                "name": source["name"],
                "status": "error",
                "http_status": http_code,
                "items_fetched": 0,
                "last_success_at": prev_success,
                "last_error": str(exc)[:220],
            },
            [],
        )
    finally:
        session.close()


def merge_news_history(
    existing: list[dict[str, Any]],
    fetched: list[dict[str, Any]],
    now_utc: datetime,
) -> tuple[list[dict[str, Any]], set[str]]:
    """
    Fusiona el historial de noticias sin borrar registros previos.
    Deduplica por ID estable, (source_id, normalized_url) y (source_id, rss_guid).
    Actualiza last_seen_at en artículos ya conocidos y conserva detected_at original.
    Devuelve (historial_fusionado, ids_nuevos_en_esta_ejecucion).
    """
    now_iso = to_utc_iso(now_utc)
    by_id: dict[str, dict[str, Any]] = {}
    url_to_id: dict[tuple[str, str], str] = {}
    guid_to_id: dict[tuple[str, str], str] = {}

    for rec in existing:
        aid = rec.get("id")
        norm_url = rec.get("normalized_url") or normalize_url(rec.get("url", ""))
        sid = rec.get("source_id", "")
        if not aid or not norm_url:
            continue
        by_id[aid] = dict(rec)
        url_to_id[(sid, norm_url)] = aid
        guid = rec.get("rss_guid")
        if isinstance(guid, str) and guid.strip():
            guid_to_id[(sid, guid.strip())] = aid

    newly_detected_ids: set[str] = set()
    for item in fetched:
        aid = item["id"]
        sid = item["source_id"]
        url_key = (sid, item["normalized_url"])
        guid = item.get("rss_guid")
        guid_key = (sid, guid.strip()) if isinstance(guid, str) and guid.strip() else None

        existing_id = aid if aid in by_id else url_to_id.get(url_key)
        if existing_id is None and guid_key is not None:
            existing_id = guid_to_id.get(guid_key)

        if existing_id is not None:
            by_id[existing_id]["last_seen_at"] = now_iso
            continue

        by_id[aid] = item
        url_to_id[url_key] = aid
        if guid_key is not None:
            guid_to_id[guid_key] = aid
        newly_detected_ids.add(aid)

    merged = list(by_id.values())
    merged.sort(key=lambda r: (r["published_at"], r["source_id"], r["id"]), reverse=True)
    return merged, newly_detected_ids


def load_collector_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "user_agent": USER_AGENT,
        "bot_name": BOT_NAME,
        "global_workers": MAX_WORKERS,
        "max_concurrent_per_domain": 1,
        "min_delay_per_domain_seconds": 3.0,
        "connect_timeout_seconds": 6,
        "read_timeout_seconds": 12,
        "max_retries": 1,
        "max_redirects": 5,
        "max_compressed_bytes": 5 * 1024 * 1024,
        "max_decompressed_bytes": 10 * 1024 * 1024,
        "robots_ttl_hours": 24,
        "news_retention_days": 90,
        "max_frontend_articles": MAX_FRONTEND_ARTICLES,
        "rollout_phase": 4,
        "rollout_phase_limits": {"1": 25, "2": 50, "3": 100, "4": 200, "5": 500},
        "default_poll_intervals_minutes": {"local": 60, "national": 60, "global": 60, "regional": 60},
        "adaptive_polling": {
            "min_interval_minutes": 60,
            "max_interval_minutes": 720,
            "unchanged_threshold": 3,
            "backoff_factor": 1.5,
            "speedup_factor": 0.75,
        },
        "circuit_breaker": {"failure_threshold": 3, "base_open_minutes": 60, "max_open_minutes": 1440},
        "domain_overrides": {},
    }


def select_rollout_sources(
    active_sources: list[dict[str, Any]],
    config: dict[str, Any],
    phase_override: int | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    """
    Aplica despliegue progresivo priorizando Guerrero/Acapulco -> México -> grandes medios -> resto.
    Devuelve (fuentes_seleccionadas, fase_activa, limite_de_fase).
    """
    phase = int(phase_override if phase_override is not None else config.get("rollout_phase", 4))
    limits = config.get("rollout_phase_limits", {})
    limit = int(limits.get(str(phase), 200))

    def priority_key(src: dict[str, Any]) -> tuple[int, str]:
        if src.get("scope") == "local":
            return (0, src["id"])
        if src.get("country") == "MX":
            return (1, src["id"])
        if src.get("outlet_id") in PRIORITY_GLOBAL_OUTLETS:
            return (2, src["id"])
        return (3, src["id"])

    ordered = sorted(active_sources, key=priority_key)
    return ordered[:limit], phase, limit


def load_collector_state(path: Path = COLLECTOR_STATE_PATH) -> dict[str, Any]:
    if not path.exists():
        return {"meta": {}, "sources": {}, "domains": {}}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Estado operativo inválido en {path}")
    return {
        "meta": dict(raw.get("meta") or {}),
        "sources": dict(raw.get("sources") or {}),
        "domains": dict(raw.get("domains") or {}),
    }


def default_source_state(source: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_id": source["id"],
        "etag": None,
        "last_modified": None,
        "last_checked_at": None,
        "last_success_at": None,
        "last_content_change_at": None,
        "next_check_at": None,
        "consecutive_errors": 0,
        "consecutive_unchanged": 0,
        "consecutive_404": 0,
        "average_response_ms": None,
        "average_update_interval_minutes": None,
        "status": "pending",
        "poll_interval_minutes": compute_base_interval_minutes(source, config),
        "blocked_until": None,
        "requires_manual_review": False,
        "last_error": None,
        "suggested_redirect_url": None,
    }


def is_source_due(
    state: dict[str, Any],
    now_utc: datetime,
    *,
    force_due: bool = False,
) -> tuple[bool, str]:
    """Determina si una fuente debe consultarse en esta ejecución."""
    if state.get("requires_manual_review") or state.get("status") in SUSPENDED_STATES:
        return False, "suspended"
    if force_due:
        return True, "forced"
    for field in ("blocked_until", "next_check_at"):
        raw_ts = state.get(field)
        if not raw_ts:
            continue
        dt = parse_utc_datetime(str(raw_ts))
        if dt is not None and now_utc < dt:
            return False, "not_due"
    return True, "due"


def update_source_state_after_outcome(
    prev_state: dict[str, Any],
    source: dict[str, Any],
    outcome: FetchOutcome,
    *,
    now_utc: datetime,
    config: dict[str, Any],
    parse_ok: bool = True,
    parse_error: str | None = None,
    new_items_count: int = 0,
) -> dict[str, Any]:
    """
    Máquina de estados persistente por fuente:
    Actualiza validadores HTTP, frecuencia adaptativa, backoff exponencial y suspensiones.
    Nunca sustituye ETag/Last-Modified si el parseo XML falló.
    """
    st = dict(prev_state)
    now_iso = to_utc_iso(now_utc)
    st["source_id"] = source["id"]
    st["last_checked_at"] = now_iso

    base_iv = compute_base_interval_minutes(source, config)
    cur_iv = int(st.get("poll_interval_minutes") or base_iv)
    server_min_minutes = (
        int(outcome.cache_max_age_seconds // 60)
        if outcome.cache_max_age_seconds and outcome.cache_max_age_seconds >= 60
        else None
    )

    # Media móvil exponencial del tiempo de respuesta
    if outcome.elapsed_ms > 0:
        prev_avg = st.get("average_response_ms")
        st["average_response_ms"] = (
            outcome.elapsed_ms
            if prev_avg is None
            else round(0.7 * float(prev_avg) + 0.3 * outcome.elapsed_ms, 1)
        )

    if outcome.permanent_redirect_url:
        st["suggested_redirect_url"] = outcome.permanent_redirect_url

    if outcome.outcome == "ok_200" and parse_ok:
        # Actualizar validadores únicamente tras parseo satisfactorio
        st["etag"] = outcome.etag
        st["last_modified"] = outcome.last_modified
        st["last_success_at"] = now_iso
        st["consecutive_errors"] = 0
        st["consecutive_404"] = 0
        st["blocked_until"] = None
        st["requires_manual_review"] = False
        st["last_error"] = None
        st["status"] = "ok"

        had_new = new_items_count > 0
        if had_new:
            prev_change_raw = st.get("last_content_change_at")
            if prev_change_raw:
                prev_change_dt = parse_utc_datetime(str(prev_change_raw))
                if prev_change_dt is not None:
                    delta_min = max(1.0, (now_utc - prev_change_dt).total_seconds() / 60.0)
                    prev_upd = st.get("average_update_interval_minutes")
                    st["average_update_interval_minutes"] = (
                        round(delta_min, 1)
                        if prev_upd is None
                        else round(0.7 * float(prev_upd) + 0.3 * delta_min, 1)
                    )
            st["last_content_change_at"] = now_iso
            st["consecutive_unchanged"] = 0
        else:
            st["consecutive_unchanged"] = int(st.get("consecutive_unchanged") or 0) + 1

        next_iv = compute_adaptive_interval(
            current_interval=cur_iv,
            base_interval=base_iv,
            consecutive_unchanged=st["consecutive_unchanged"],
            consecutive_errors=0,
            had_new_content=had_new,
            server_min_minutes=server_min_minutes,
            config=config,
        )
        st["poll_interval_minutes"] = next_iv
        st["next_check_at"] = to_utc_iso(now_utc + timedelta(minutes=next_iv))
        return st

    if outcome.outcome == "not_modified_304":
        if outcome.etag:
            st["etag"] = outcome.etag
        if outcome.last_modified:
            st["last_modified"] = outcome.last_modified
        st["last_success_at"] = now_iso
        st["consecutive_errors"] = 0
        st["consecutive_404"] = 0
        st["blocked_until"] = None
        st["requires_manual_review"] = False
        st["last_error"] = None
        st["status"] = "not_modified"
        st["consecutive_unchanged"] = int(st.get("consecutive_unchanged") or 0) + 1

        next_iv = compute_adaptive_interval(
            current_interval=cur_iv,
            base_interval=base_iv,
            consecutive_unchanged=st["consecutive_unchanged"],
            consecutive_errors=0,
            had_new_content=False,
            server_min_minutes=server_min_minutes,
            config=config,
        )
        st["poll_interval_minutes"] = next_iv
        st["next_check_at"] = to_utc_iso(now_utc + timedelta(minutes=next_iv))
        return st

    if outcome.outcome in ("suspended_auth", "suspended_protection", "robots_disallowed"):
        st["status"] = outcome.outcome
        st["requires_manual_review"] = True
        st["next_check_at"] = None
        st["blocked_until"] = None
        st["last_error"] = (outcome.error or outcome.outcome)[:220]
        return st

    if outcome.outcome == "gone_410":
        st["status"] = "disabled_410"
        st["requires_manual_review"] = True
        st["next_check_at"] = None
        st["blocked_until"] = None
        st["last_error"] = (outcome.error or "HTTP 410 Gone")[:220]
        return st

    if outcome.outcome == "possibly_removed_404":
        c404 = int(st.get("consecutive_404") or 0) + 1
        st["consecutive_404"] = c404
        st["consecutive_errors"] = int(st.get("consecutive_errors") or 0) + 1
        st["last_error"] = (outcome.error or "HTTP 404")[:220]
        if c404 >= 3:
            st["status"] = "disabled_404"
            st["requires_manual_review"] = True
            st["next_check_at"] = None
        else:
            st["status"] = "possibly_removed_404"
            st["next_check_at"] = to_utc_iso(now_utc + timedelta(hours=24))
        return st

    if outcome.outcome == "rate_limited_429":
        errs = int(st.get("consecutive_errors") or 0) + 1
        st["consecutive_errors"] = errs
        st["status"] = "rate_limited"
        st["last_error"] = (outcome.error or "HTTP 429")[:220]
        backoff_min = min(1440, 60 * (2 ** max(0, errs - 1)))
        wait_until = now_utc + timedelta(minutes=backoff_min)
        if outcome.retry_after_dt and outcome.retry_after_dt > wait_until:
            wait_until = outcome.retry_after_dt
        wait_iso = to_utc_iso(wait_until)
        st["blocked_until"] = wait_iso
        st["next_check_at"] = wait_iso
        return st

    # Errores transitorios, parseo XML fallido, circuit_open o security_error
    errs = int(st.get("consecutive_errors") or 0) + 1
    st["consecutive_errors"] = errs
    st["status"] = "error"
    st["last_error"] = (parse_error or outcome.error or "Error transitorio")[:220]
    next_iv = compute_adaptive_interval(
        current_interval=cur_iv,
        base_interval=base_iv,
        consecutive_unchanged=int(st.get("consecutive_unchanged") or 0),
        consecutive_errors=errs,
        had_new_content=False,
        config=config,
    )
    wait_until = now_utc + timedelta(minutes=next_iv)
    if outcome.retry_after_dt and outcome.retry_after_dt > wait_until:
        wait_until = outcome.retry_after_dt
    st["poll_interval_minutes"] = next_iv
    st["next_check_at"] = to_utc_iso(wait_until)
    return st


def build_frontend_slice(
    history: list[dict[str, Any]],
    now_utc: datetime,
    newly_detected_ids: set[str],
    max_items: int = MAX_FRONTEND_ARTICLES,
) -> list[dict[str, Any]]:
    """
    Construye el JSON optimizado para el frontend garantizando cobertura prioritaria
    de Guerrero/Acapulco y México aunque el volumen internacional sea elevado.
    """
    new_cutoff = now_utc - timedelta(hours=NEW_BADGE_HOURS)

    local_guerrero: list[dict[str, Any]] = []
    mexico_national: list[dict[str, Any]] = []

    for rec in history:
        is_guerrero = (
            rec.get("source_scope") == "local"
            or "Guerrero" in (rec.get("mentioned_regions") or [])
            or "Acapulco" in (rec.get("mentioned_regions") or [])
        )
        if is_guerrero:
            local_guerrero.append(rec)
        elif rec.get("source_country") == "MX" or "MX" in (rec.get("mentioned_countries") or []):
            mexico_national.append(rec)

    selected_ids: set[str] = set()
    selected: list[dict[str, Any]] = []

    def add_up_to(pool: list[dict[str, Any]], cap: int) -> None:
        count = 0
        for rec in pool:
            if count >= cap or len(selected) >= max_items:
                break
            if rec["id"] in selected_ids:
                continue
            selected_ids.add(rec["id"])
            selected.append(dict(rec))
            count += 1

    # Reservar espacio garantizado para cobertura local y nacional
    add_up_to(local_guerrero, min(200, max_items))
    add_up_to(mexico_national, min(350, max_items))
    add_up_to(history, max_items)

    selected.sort(key=lambda r: (r["published_at"], r["source_id"], r["id"]), reverse=True)

    for rec in selected:
        det_dt = parse_utc_datetime(rec.get("detected_at"))
        rec["is_new"] = rec["id"] in newly_detected_ids or (det_dt is not None and det_dt >= new_cutoff)

    return selected


def validate_news_outputs(
    sources_path: Path = NEWS_SOURCES_PATH,
    frontend_path: Path = NEWS_FRONTEND_PATH,
    history_path: Path | None = None,
    status_path: Path = NEWS_STATUS_PATH,
    days_dir: Path = NEWS_DAYS_DIR,
    index_path: Path = NEWS_INDEX_PATH,
) -> None:
    sources = json.loads(sources_path.read_text(encoding="utf-8"))
    frontend = json.loads(frontend_path.read_text(encoding="utf-8"))
    status = json.loads(status_path.read_text(encoding="utf-8"))

    valid_cats = set(NEWS_CATEGORIES)
    source_ids = {s["id"] for s in sources}

    seen_f_ids: set[str] = set()
    seen_f_urls: set[tuple[str, str]] = set()
    for art in frontend.get("articles", []):
        assert art["id"] not in seen_f_ids, f"ID duplicado en news.json: {art['id']}"
        key = (art["source_id"], art["normalized_url"])
        assert key not in seen_f_urls, f"URL duplicada en news.json: {key}"
        seen_f_ids.add(art["id"])
        seen_f_urls.add(key)
        assert art["source_id"] in source_ids, f"Fuente desconocida: {art['source_id']}"
        assert art["primary_category"] in valid_cats, f"Categoría inválida: {art['primary_category']}"
        assert all(c in valid_cats for c in art["categories"]), f"Etiqueta inválida en {art['id']}"
        assert art["published_at"].endswith("Z"), f"Fecha no UTC en {art['id']}: {art['published_at']}"
        assert sanitize_article_url(art["url"]) is not None, f"URL insegura en {art['id']}: {art['url']}"

    if history_path is not None and history_path.exists():
        history = json.loads(history_path.read_text(encoding="utf-8"))
        hist_articles = history.get("articles", [])
        assert history["count"] == len(hist_articles)
    elif index_path.exists():
        idx = json.loads(index_path.read_text(encoding="utf-8"))
        hist_articles = load_daily_partitions(days_dir)
        assert idx["total_articles"] == len(hist_articles), (
            f"Desajuste en índice diario: {idx['total_articles']} != {len(hist_articles)}"
        )
    elif NEWS_HISTORY_PATH.exists():
        history = json.loads(NEWS_HISTORY_PATH.read_text(encoding="utf-8"))
        hist_articles = history.get("articles", [])
        assert history["count"] == len(hist_articles)
    else:
        hist_articles = []

    seen_h_ids: set[str] = set()
    for art in hist_articles:
        assert art["id"] not in seen_h_ids, f"ID duplicado en historial: {art['id']}"
        seen_h_ids.add(art["id"])

    assert frontend["count"] == len(frontend["articles"])
    assert status["summary"]["sources_total"] == len(sources)

    s = status["summary"]
    print(
        f"Validación Noticias OK: {s['sources_succeeded']}/{s['sources_active']} canales activos OK | "
        f"{s['sources_failed']} errores | {frontend['count']} noticias en portada | "
        f"{s['new_articles_count']} nuevas | {s['clusters_count']} clústeres relacionados | "
        f"{len(hist_articles)} en particiones diarias."
    )


def run_collection(
    *,
    sources_path: Path = NEWS_SOURCES_PATH,
    frontend_path: Path = NEWS_FRONTEND_PATH,
    days_dir: Path = NEWS_DAYS_DIR,
    index_path: Path = NEWS_INDEX_PATH,
    legacy_history_path: Path = NEWS_HISTORY_PATH,
    status_path: Path = NEWS_STATUS_PATH,
    metrics_path: Path = NEWS_METRICS_PATH,
    config_path: Path = CONFIG_PATH,
    state_path: Path = COLLECTOR_STATE_PATH,
    robots_path: Path = ROBOTS_CACHE_PATH,
    last_metrics_path: Path = LAST_METRICS_PATH,
    force_due: bool = False,
    phase_override: int | None = None,
    allow_private_ips: bool = False,
    now_fn: Callable[[], datetime] | None = None,
    rate_limiter: DomainRateLimiter | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> RunMetrics:
    """
    Orquesta una ejecución completa del recolector RSS v2 con peticiones condicionales,
    robots.txt persistente, concurrencia por dominio, circuit breaker, particionado diario
    y separación entre estado operativo y despliegue público.
    """
    t_start = time.monotonic()
    clock = now_fn or (lambda: datetime.now(timezone.utc))
    now_utc = clock().replace(microsecond=0)
    now_iso = to_utc_iso(now_utc)

    config = load_collector_config(config_path)
    user_agent = str(config.get("user_agent") or USER_AGENT)
    bot_name = str(config.get("bot_name") or BOT_NAME)

    sources: list[dict[str, Any]] = json.loads(sources_path.read_text(encoding="utf-8"))
    active_sources = [s for s in sources if s.get("enabled") and s.get("rss_url")]
    rollout_sources, active_phase, phase_limit = select_rollout_sources(
        active_sources, config, phase_override=phase_override
    )

    state_doc = load_collector_state(state_path)
    source_states: dict[str, dict[str, Any]] = state_doc["sources"]
    cb_cfg = config.get("circuit_breaker", {})
    circuit_breaker = DomainCircuitBreaker(
        failure_threshold=int(cb_cfg.get("failure_threshold", 3)),
        base_open_minutes=int(cb_cfg.get("base_open_minutes", 60)),
        max_open_minutes=int(cb_cfg.get("max_open_minutes", 1440)),
        initial_state=state_doc.get("domains"),
    )

    robots = PersistentRobotsCache.load(
        robots_path,
        bot_name=bot_name,
        user_agent=user_agent,
        ttl_hours=int(config.get("robots_ttl_hours", 24)),
        allow_private_ips=allow_private_ips,
        now_fn=clock,
    )

    limiter = rate_limiter or DomainRateLimiter(
        default_max_concurrent=int(config.get("max_concurrent_per_domain", 1)),
        default_min_delay_seconds=float(config.get("min_delay_per_domain_seconds", 3.0)),
        domain_overrides=config.get("domain_overrides") or {},
        sleep_fn=sleep_fn,
    )

    # Cargar historial existente (particiones diarias, con migración sin pérdida desde news-history.json)
    existing_history = load_daily_partitions(days_dir)
    if not existing_history and legacy_history_path.exists():
        existing_history = json.loads(legacy_history_path.read_text(encoding="utf-8"))["articles"]

    existing_ids = {r["id"] for r in existing_history if r.get("id")}
    existing_urls = {
        (r.get("source_id", ""), r.get("normalized_url") or normalize_url(r.get("url", "")))
        for r in existing_history
    }

    metrics = RunMetrics(
        checked_at=now_iso,
        last_success_at=state_doc["meta"].get("last_success_at"),
        last_content_change_at=state_doc["meta"].get("last_content_change_at"),
        sources_registered=len(sources),
        sources_active=len(active_sources),
        sources_pending=sum(1 for s in sources if s.get("status") == "pending"),
        sources_skipped_rollout=max(0, len(active_sources) - len(rollout_sources)),
    )

    due_sources: list[dict[str, Any]] = []
    for src in rollout_sources:
        st = source_states.get(src["id"]) or default_source_state(src, config)
        source_states[src["id"]] = st
        due, reason = is_source_due(st, now_utc, force_due=force_due)
        if due:
            due_sources.append(src)
        elif reason == "suspended":
            metrics.sources_suspended += 1
        else:
            metrics.sources_skipped_frequency += 1

    print(
        f"Fase {active_phase} (límite {phase_limit}): consultando {len(due_sources)}/{len(rollout_sources)} "
        f"canales vencidos (omitidos por frecuencia: {metrics.sources_skipped_frequency}, "
        f"suspendidos: {metrics.sources_suspended})..."
    )

    session_pool = ThreadLocalSessionPool()
    fetched_articles: list[dict[str, Any]] = []
    total_elapsed_ms = 0

    def _worker(src: dict[str, Any]) -> tuple[dict[str, Any], FetchOutcome, list[dict[str, Any]], bool, str | None]:
        st = source_states[src["id"]]
        session = session_pool.get()
        outcome = fetch_feed_conditional(
            url=src["rss_url"],
            user_agent=user_agent,
            etag=st.get("etag"),
            last_modified=st.get("last_modified"),
            session=session,
            robots=robots,
            rate_limiter=limiter,
            circuit_breaker=circuit_breaker,
            connect_timeout=float(config.get("connect_timeout_seconds", 6)),
            read_timeout=float(config.get("read_timeout_seconds", 12)),
            max_retries=int(config.get("max_retries", 1)),
            max_redirects=int(config.get("max_redirects", 5)),
            max_compressed_bytes=int(config.get("max_compressed_bytes", 5 * 1024 * 1024)),
            max_decompressed_bytes=int(config.get("max_decompressed_bytes", 10 * 1024 * 1024)),
            allow_private_ips=allow_private_ips,
            now_fn=clock,
            sleep_fn=sleep_fn,
        )
        if outcome.outcome == "ok_200":
            try:
                parsed_items = parse_feed_entries(src, outcome.content, now_utc)
                return src, outcome, parsed_items, True, None
            except Exception as exc:
                return src, outcome, [], False, f"Error al parsear RSS/Atom: {str(exc)[:180]}"
        return src, outcome, [], True, None

    try:
        workers = max(1, int(config.get("global_workers", MAX_WORKERS)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_worker, src) for src in due_sources]
            for fut in as_completed(futs):
                src, outcome, parsed_items, parse_ok, parse_err = fut.result()
                metrics.sources_queried += 1
                metrics.bytes_downloaded += outcome.bytes_downloaded
                total_elapsed_ms += outcome.elapsed_ms

                group = domain_group_key(src["rss_url"])
                effective_status = outcome.outcome if parse_ok else "parse_error"
                metrics.record_domain(
                    group,
                    status=effective_status,
                    bytes_dl=outcome.bytes_downloaded,
                    elapsed_ms=outcome.elapsed_ms,
                )

                # Contabilizar nuevos vs duplicados para este canal
                new_for_source = 0
                dup_for_source = 0
                for item in parsed_items:
                    if item["id"] in existing_ids or (item["source_id"], item["normalized_url"]) in existing_urls:
                        dup_for_source += 1
                    else:
                        new_for_source += 1
                metrics.articles_duplicate += dup_for_source

                if outcome.outcome == "ok_200" and parse_ok:
                    metrics.http_200 += 1
                    fetched_articles.extend(parsed_items)
                elif outcome.outcome == "not_modified_304":
                    metrics.http_304 += 1
                elif outcome.outcome == "suspended_auth":
                    metrics.http_403 += 1
                    metrics.sources_suspended += 1
                elif outcome.outcome == "possibly_removed_404":
                    metrics.http_404 += 1
                elif outcome.outcome == "gone_410":
                    metrics.http_410 += 1
                    metrics.sources_suspended += 1
                elif outcome.outcome == "rate_limited_429":
                    metrics.http_429 += 1
                elif outcome.outcome == "robots_disallowed":
                    metrics.robots_disallowed += 1
                    metrics.sources_suspended += 1
                elif outcome.outcome == "suspended_protection":
                    metrics.sources_suspended += 1
                elif outcome.outcome == "circuit_open":
                    metrics.circuit_open_skips += 1
                elif outcome.outcome == "security_error":
                    metrics.security_errors += 1
                else:
                    metrics.network_errors += 1

                source_states[src["id"]] = update_source_state_after_outcome(
                    source_states[src["id"]],
                    src,
                    outcome,
                    now_utc=now_utc,
                    config=config,
                    parse_ok=parse_ok,
                    parse_error=parse_err,
                    new_items_count=new_for_source,
                )
    finally:
        session_pool.close_all()

    merged_history, newly_detected_ids = merge_news_history(existing_history, fetched_articles, now_utc)
    metrics.articles_new = len(newly_detected_ids)
    metrics.robots_fetches = robots.fetched_this_run
    metrics.duration_seconds = time.monotonic() - t_start
    if metrics.sources_queried > 0:
        metrics.avg_ms_per_source = total_elapsed_ms / metrics.sources_queried

    if metrics.http_200 > 0 or metrics.http_304 > 0:
        metrics.last_success_at = now_iso

    retention_days = int(config.get("news_retention_days", 90))
    part_info = save_daily_partitions(
        days_dir,
        index_path,
        merged_history,
        updated_at_iso=now_iso,
        retention_days=retention_days,
        now_utc=now_utc,
    )

    # Decidir si realmente hubo cambios visibles que justifiquen recompilar/desplegar Pages
    needs_initial_public = (
        not frontend_path.exists()
        or not status_path.exists()
        or not metrics_path.exists()
    )
    content_changed = len(newly_detected_ids) > 0 or part_info["written_days"] > 0 or needs_initial_public
    if len(newly_detected_ids) > 0 or not metrics.last_content_change_at:
        metrics.last_content_change_at = now_iso
    metrics.deploy_needed = content_changed

    # Persistir SIEMPRE el estado operativo y caché de robots.txt (aunque no haya despliegue)
    new_state_doc = {
        "meta": {
            "last_checked_at": now_iso,
            "last_success_at": metrics.last_success_at,
            "last_content_change_at": metrics.last_content_change_at,
            "rollout_phase": active_phase,
            "rollout_limit": phase_limit,
        },
        "sources": {k: source_states[k] for k in sorted(source_states.keys())},
        "domains": circuit_breaker.export_state(),
    }
    write_json_atomic(state_path, new_state_doc)
    write_json_atomic(robots_path, robots.to_dict())
    write_json_atomic(last_metrics_path, metrics.to_dict())

    # Solo actualizar artefactos públicos cuando haya cambios visibles (evita rebuilds innecesarios)
    if content_changed:
        max_fe = int(config.get("max_frontend_articles", MAX_FRONTEND_ARTICLES))
        frontend_articles = build_frontend_slice(
            merged_history, now_utc, newly_detected_ids, max_items=max_fe
        )
        clusters_count = annotate_duplicates_and_clusters(frontend_articles)
        new_in_frontend = sum(1 for a in frontend_articles if a.get("is_new"))

        frontend_payload = {
            "updated_at": metrics.last_content_change_at or now_iso,
            "last_checked_at": now_iso,
            "last_content_change_at": metrics.last_content_change_at or now_iso,
            "count": len(frontend_articles),
            "new_count": new_in_frontend,
            "clusters_count": clusters_count,
            "articles": frontend_articles,
        }

        by_catalog_status: dict[str, int] = {}
        for s in sources:
            st_cat = s.get("status", "pending")
            by_catalog_status[st_cat] = by_catalog_status.get(st_cat, 0) + 1

        public_sources_status: dict[str, dict[str, Any]] = {}
        succeeded_count = 0
        failed_count = 0
        for src in active_sources:
            sst = source_states.get(src["id"]) or default_source_state(src, config)
            raw_st = sst.get("status", "pending")
            if raw_st in ("ok", "not_modified"):
                pub_st = raw_st
                succeeded_count += 1
            elif raw_st in ("suspended_auth", "suspended_protection", "robots_disallowed"):
                pub_st = "suspended"
                failed_count += 1
            elif raw_st in ("disabled_404", "disabled_410"):
                pub_st = "disabled"
                failed_count += 1
            elif raw_st == "pending":
                pub_st = "skipped"
            else:
                pub_st = "error"
                failed_count += 1

            public_sources_status[src["id"]] = {
                "id": src["id"],
                "outlet_id": src["outlet_id"],
                "name": src["name"],
                "status": pub_st,
                "http_status": None,
                "items_fetched": 0,
                "last_success_at": sst.get("last_success_at"),
                "last_error": sst.get("last_error"),
                "next_check_at": sst.get("next_check_at"),
                "poll_interval_minutes": sst.get("poll_interval_minutes"),
            }

        status_payload = {
            "summary": {
                "updated_at": now_iso,
                "last_checked_at": now_iso,
                "last_success_at": metrics.last_success_at,
                "last_content_change_at": metrics.last_content_change_at,
                "rollout_phase": active_phase,
                "rollout_limit": phase_limit,
                "sources_total": len(sources),
                "sources_active": len(active_sources),
                "sources_queried": metrics.sources_queried,
                "sources_skipped_frequency": metrics.sources_skipped_frequency,
                "sources_skipped_rollout": metrics.sources_skipped_rollout,
                "sources_suspended": metrics.sources_suspended,
                "sources_succeeded": succeeded_count,
                "sources_failed": failed_count,
                "sources_inactive": by_catalog_status.get("inactive", 0),
                "sources_blocked": by_catalog_status.get("blocked", 0),
                "sources_not_found": by_catalog_status.get("not_found", 0),
                "sources_pending": by_catalog_status.get("pending", 0),
                "total_articles": len(frontend_articles),
                "history_articles": part_info["total_articles"],
                "new_articles_count": new_in_frontend,
                "newly_detected_this_run": len(newly_detected_ids),
                "clusters_count": clusters_count,
            },
            "sources": public_sources_status,
        }

        write_json_atomic(frontend_path, frontend_payload)
        write_json_atomic(status_path, status_payload)
        write_json_atomic(metrics_path, metrics.to_dict())

    metrics.write_github_step_summary()
    return metrics


def main() -> int:
    parser = argparse.ArgumentParser(description="Recolector RSS profesional de la sección Noticias de Hemeroteca")
    parser.add_argument("--validate-only", action="store_true", help="Valida los JSON de noticias sin consultar red")
    parser.add_argument("--force-due", action="store_true", help="Consulta todos los canales de la fase ignorando next_check_at")
    parser.add_argument("--phase", type=int, default=None, help="Sobrescribe la fase de despliegue progresivo (1-5)")
    args = parser.parse_args()

    if args.validate_only:
        validate_news_outputs()
        return 0

    metrics = run_collection(force_due=args.force_due, phase_override=args.phase)

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with Path(gh_out).open("a", encoding="utf-8") as fh:
            fh.write(f"deploy_needed={'true' if metrics.deploy_needed else 'false'}\n")
            fh.write(f"articles_new={metrics.articles_new}\n")

    print(
        f"Recolección completada en {metrics.duration_seconds:.2f}s | "
        f"consultadas={metrics.sources_queried} (200={metrics.http_200}, 304={metrics.http_304}, "
        f"403={metrics.http_403}, 429={metrics.http_429}, err={metrics.network_errors}) | "
        f"omitidas_freq={metrics.sources_skipped_frequency} | nuevas={metrics.articles_new} | "
        f"descarga={metrics.bytes_downloaded / 1024:.1f} KiB | robots_fetches={metrics.robots_fetches} | "
        f"deploy_needed={metrics.deploy_needed}"
    )

    if NEWS_FRONTEND_PATH.exists() and NEWS_STATUS_PATH.exists():
        validate_news_outputs()
    return 0


if __name__ == "__main__":
    sys.exit(main())
