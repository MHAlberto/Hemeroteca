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
import re
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

import feedparser
import requests
from bs4 import BeautifulSoup

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "src" / "data"
NEWS_SOURCES_PATH = DATA_DIR / "news-sources.json"
NEWS_FRONTEND_PATH = DATA_DIR / "news.json"
NEWS_HISTORY_PATH = DATA_DIR / "news-history.json"
NEWS_STATUS_PATH = DATA_DIR / "news-status.json"

BOT_NAME = "HemerotecaBot"
USER_AGENT = f"{BOT_NAME}/1.0 (+https://mhalberto.github.io/Hemeroteca/; RSS news aggregator)"
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}

MAX_WORKERS = 16
REQUEST_TIMEOUT = (4, 9)
ROBOTS_TIMEOUT = (3, 5)
MAX_RETRIES = 1
RETRY_STATUS_CODES = {429, 500, 502, 503, 504}
MAX_ITEMS_PER_SOURCE = 20
MAX_FRONTEND_ARTICLES = 1500
NEW_BADGE_HOURS = 12
FUTURE_TOLERANCE_HOURS = 12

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
    "at_medium",
    "at_campaign",
    "cmpid",
    "ocid",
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
        if not raw_link.startswith(("http://", "https://", "/")):
            continue

        title = clean_plain_text(entry.get("title"), max_chars=240)
        if not title:
            continue

        pub_dt = parse_utc_datetime(entry.get("published"), entry.get("published_parsed"))
        if pub_dt is None:
            pub_dt = parse_utc_datetime(entry.get("updated"), entry.get("updated_parsed"))
        if pub_dt is None or pub_dt > future_limit:
            continue

        norm_url = normalize_url(raw_link, source["website"])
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

        results.append(
            {
                "id": aid,
                "url": raw_link.strip() if raw_link.startswith(("http://", "https://")) else norm_url,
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
            }
        )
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
    Actualiza last_seen_at en artículos ya conocidos y conserva detected_at original.
    Devuelve (historial_fusionado, ids_nuevos_en_esta_ejecucion).
    """
    now_iso = to_utc_iso(now_utc)
    by_id: dict[str, dict[str, Any]] = {}
    url_to_id: dict[tuple[str, str], str] = {}

    for rec in existing:
        aid = rec.get("id")
        norm_url = rec.get("normalized_url") or normalize_url(rec.get("url", ""))
        sid = rec.get("source_id", "")
        if not aid or not norm_url:
            continue
        by_id[aid] = dict(rec)
        url_to_id[(sid, norm_url)] = aid

    newly_detected_ids: set[str] = set()
    for item in fetched:
        aid = item["id"]
        key = (item["source_id"], item["normalized_url"])
        existing_id = aid if aid in by_id else url_to_id.get(key)
        if existing_id is not None:
            by_id[existing_id]["last_seen_at"] = now_iso
            continue
        by_id[aid] = item
        url_to_id[key] = aid
        newly_detected_ids.add(aid)

    merged = list(by_id.values())
    merged.sort(key=lambda r: (r["published_at"], r["source_id"], r["id"]), reverse=True)
    return merged, newly_detected_ids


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
    rest: list[dict[str, Any]] = []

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
        else:
            rest.append(rec)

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
    history_path: Path = NEWS_HISTORY_PATH,
    status_path: Path = NEWS_STATUS_PATH,
) -> None:
    sources = json.loads(sources_path.read_text(encoding="utf-8"))
    frontend = json.loads(frontend_path.read_text(encoding="utf-8"))
    history = json.loads(history_path.read_text(encoding="utf-8"))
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

    seen_h_ids: set[str] = set()
    for art in history.get("articles", []):
        assert art["id"] not in seen_h_ids, f"ID duplicado en news-history.json: {art['id']}"
        seen_h_ids.add(art["id"])

    assert frontend["count"] == len(frontend["articles"])
    assert history["count"] == len(history["articles"])
    assert status["summary"]["sources_total"] == len(sources)

    s = status["summary"]
    print(
        f"Validación Noticias OK: {s['sources_succeeded']}/{s['sources_active']} canales activos consultados | "
        f"{s['sources_failed']} errores | {frontend['count']} noticias en portada | "
        f"{s['new_articles_count']} nuevas | {s['clusters_count']} clústeres relacionados | "
        f"{history['count']} en historial."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Recolector RSS de la sección Noticias de Hemeroteca")
    parser.add_argument("--validate-only", action="store_true", help="Valida los JSON de noticias sin consultar red")
    args = parser.parse_args()

    if args.validate_only:
        validate_news_outputs()
        return 0

    now_utc = datetime.now(timezone.utc).replace(microsecond=0)
    now_iso = to_utc_iso(now_utc)

    sources: list[dict[str, Any]] = json.loads(NEWS_SOURCES_PATH.read_text(encoding="utf-8"))
    active_sources = [s for s in sources if s.get("enabled") and s.get("rss_url")]

    existing_history: list[dict[str, Any]] = []
    if NEWS_HISTORY_PATH.exists():
        # Si está dañado, fallar para no borrar el historial acumulado
        existing_history = json.loads(NEWS_HISTORY_PATH.read_text(encoding="utf-8"))["articles"]

    prev_status_map: dict[str, Any] = {}
    if NEWS_STATUS_PATH.exists():
        try:
            prev_status_map = json.loads(NEWS_STATUS_PATH.read_text(encoding="utf-8")).get("sources", {})
        except Exception:
            prev_status_map = {}

    robots = RobotsCache()
    print(f"Consultando {len(active_sources)} canales RSS activos de Noticias...")

    fetched_articles: list[dict[str, Any]] = []
    status_by_id: dict[str, dict[str, Any]] = {}

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futs = {
            pool.submit(fetch_source, src, now_utc, prev_status_map.get(src["id"]), robots): src["id"]
            for src in active_sources
        }
        for fut in as_completed(futs):
            src_status, items = fut.result()
            status_by_id[src_status["id"]] = src_status
            fetched_articles.extend(items)

    merged_history, newly_detected_ids = merge_news_history(existing_history, fetched_articles, now_utc)
    frontend_articles = build_frontend_slice(merged_history, now_utc, newly_detected_ids)
    clusters_count = annotate_duplicates_and_clusters(frontend_articles)

    sources_succeeded = sum(1 for st in status_by_id.values() if st["status"] == "ok")
    sources_failed = sum(1 for st in status_by_id.values() if st["status"] == "error")
    by_catalog_status: dict[str, int] = {}
    for s in sources:
        st = s.get("status", "pending")
        by_catalog_status[st] = by_catalog_status.get(st, 0) + 1

    new_in_frontend = sum(1 for a in frontend_articles if a.get("is_new"))

    frontend_payload = {
        "updated_at": now_iso,
        "count": len(frontend_articles),
        "new_count": new_in_frontend,
        "clusters_count": clusters_count,
        "articles": frontend_articles,
    }

    history_payload = {
        "updated_at": now_iso,
        "count": len(merged_history),
        "articles": merged_history,
    }

    status_payload = {
        "summary": {
            "updated_at": now_iso,
            "sources_total": len(sources),
            "sources_active": len(active_sources),
            "sources_succeeded": sources_succeeded,
            "sources_failed": sources_failed,
            "sources_inactive": by_catalog_status.get("inactive", 0),
            "sources_blocked": by_catalog_status.get("blocked", 0),
            "sources_not_found": by_catalog_status.get("not_found", 0),
            "sources_pending": by_catalog_status.get("pending", 0),
            "total_articles": len(frontend_articles),
            "history_articles": len(merged_history),
            "new_articles_count": new_in_frontend,
            "newly_detected_this_run": len(newly_detected_ids),
            "clusters_count": clusters_count,
        },
        "sources": {k: status_by_id[k] for k in sorted(status_by_id.keys())},
    }

    NEWS_FRONTEND_PATH.write_text(
        json.dumps(frontend_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    NEWS_HISTORY_PATH.write_text(
        json.dumps(history_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    NEWS_STATUS_PATH.write_text(
        json.dumps(status_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    validate_news_outputs()
    return 0


if __name__ == "__main__":
    sys.exit(main())
