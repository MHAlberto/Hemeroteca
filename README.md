# Hemeroteca

**Una ventana al conocimiento humano.**

[![Astro](https://img.shields.io/badge/Astro-7-111111?style=flat-square)](https://astro.build)
[![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-4-111111?style=flat-square)](https://tailwindcss.com)
[![GitHub Pages](https://img.shields.io/badge/GitHub_Pages-En_vivo-111111?style=flat-square)](https://mhalberto.github.io/Hemeroteca/)

Hemeroteca es un directorio académico estático y agregador internacional de noticias RSS construido principalmente con **Astro**, **Tailwind CSS** y **TypeScript**, alojado de forma gratuita en **GitHub Pages**.

- **Directorio de revistas:** https://mhalberto.github.io/Hemeroteca/
- **Sección Noticias (RSS):** https://mhalberto.github.io/Hemeroteca/noticias/
- **Portada del día (revistas):** https://mhalberto.github.io/Hemeroteca/hoy/
- **Archivo histórico (revistas):** https://mhalberto.github.io/Hemeroteca/archivo/
- **Estado del agregador:** https://mhalberto.github.io/Hemeroteca/estado/
- **Política de HemerotecaBot:** https://mhalberto.github.io/Hemeroteca/bot/
- **Feed RSS propio:** https://mhalberto.github.io/Hemeroteca/rss.xml
- **Documentación técnica del recolector:** [`docs/rss-collector-architecture.md`](docs/rss-collector-architecture.md)
- **Autor y mantenedor:** [M.H. Alberto (@MHAlberto)](https://github.com/MHAlberto)

## Características principales

### Revistas y publicaciones académicas (`/`, `/hoy/`, `/archivo/`)

- **100 publicaciones verificadas** en 25 disciplinas con detección diaria automática por ID no visto (límite de 3 días, `detected_on`), historial permanente y panel de artículos nuevos.
- **100 % estática y autosuficiente:** tipografía **Lora** (`@fontsource/lora`) y favicons hospedados localmente en el repositorio, modo oscuro automático según el sistema y contraste WCAG AA.

### Nueva sección Noticias (`/noticias/`)

- **Agregador editorial internacional vía RSS/Atom** con datos completamente separados del catálogo de revistas (`src/data/news-*.json`).
- **Cobertura priorizada en 4 niveles:**
  1. **Local (Guerrero y Acapulco):** 4 canales RSS activos verificados (*El Sur de Acapulco*, *El Sol de Acapulco*, *Enfoque Informativo* y *Digital Guerrero*). *Quadratín Guerrero* fue detectado pero desactivado por presentar inyección de spam de terceros (1xbet/1win) en su feed.
  2. **Nacional (México):** 16 medios nacionales verificados (*La Jornada*, *Reforma*, *Excélsior*, *El Financiero*, *El Economista*, *Expansión*, *El Sol de México*, *El Heraldo de México*, *Contralínea*, *Pie de Página*, *ZonaDocs*, *Letras Libres*, *Nexos*, *Vanguardia*, *El Siglo de Torreón*, *Xataka México*).
  3. **Internacional y Geopolítica:** *BBC News/Mundo*, *The Guardian*, *The New York Times*, *The Washington Post*, *The Wall Street Journal*, *Al Jazeera*, *Deutsche Welle*, *France 24*, *Euronews*, *Sky News*, *Agencia EFE*, *Foreign Affairs*, *Foreign Policy*, *The Diplomat*, *War on the Rocks*, *Brookings*, *RAND*, *CSIS*, *SIPRI*, *El Orden Mundial*, *Descifrando la Guerra*, *Bellingcat*, *Middle East Eye*, *Global Voices*, entre otros.
  4. **Continentes:** cobertura verificada en América del Norte, América Central, América del Sur, Europa, Asia (incluyendo Oriente Medio), África y Oceanía.
- **14 categorías temáticas deterministas** (sin APIs de IA de pago): Política, Geopolítica, Guerras y conflictos, Economía, Sociedad, Derechos humanos, Movimientos sociales, Migración, Ciencia, Tecnología, Inteligencia artificial, Medioambiente, Cultura y Noticias generales.
- **Distinción geográfica explícita:** separa el país de origen del medio (`source_country`) de los países y regiones mencionados en la noticia (`mentioned_countries`, `mentioned_regions`).
- **Secciones editoriales y filtros combinables sincronizados en URL:** Últimas noticias, Guerrero y Acapulco, México, El mundo, Geopolítica, búsqueda de texto, continente, país, medio, idioma, categoría, fecha y *Solo nuevas*, con carga progresiva de 40 noticias por bloque.
- **Cobertura relacionada (preparado para ML):** agrupación determinista y conservadora (`cluster_id`) que enlaza titulares de distintos medios sobre un mismo acontecimiento sin eliminar ninguna perspectiva.

## Arquitectura de archivos

```text
├── .github/
│   ├── dependabot.yml                     # Actualizaciones mensuales agrupadas
│   └── workflows/
│       ├── deploy.yml                     # Compilación Astro y despliegue a GitHub Pages (ignora state/, docs/, config/)
│       ├── update-articles.yml            # Recolección diaria de revistas (05:17 AM America/Mexico_City)
│       └── update-news.yml                # Recolección horaria de noticias RSS (06:13–22:13 America/Mexico_City)
├── config/
│   └── collector.json                     # Concurrencia, frecuencias adaptativas, circuit breaker y fases 1–5
├── docs/
│   └── rss-collector-architecture.md      # Documentación técnica completa, seguridad y estimaciones de escala
├── state/
│   ├── collector-state.json               # Validadores ETag/Last-Modified, next_check_at y circuit breaker
│   ├── robots-cache.json                  # Caché persistente RFC 9309 de robots.txt por origen (24 h)
│   └── last-run-metrics.json              # Métricas operativas de la última comprobación
├── public/
│   ├── favicons/                          # 100 favicons locales de revistas
│   └── news-favicons/                     # Favicons locales de medios de noticias
├── scripts/
│   ├── rss_engine/                        # Motor modular: security, robots, scheduler, http_client, storage, metrics
│   ├── requirements.txt                   # feedparser, requests, beautifulsoup4, tzdata
│   ├── requirements-dev.txt               # pytest
│   ├── update_articles.py                 # Recolector diario de revistas
│   ├── discover_news_feeds.py             # Descubridor y validador reutilizable de canales RSS
│   ├── news_candidates.json               # Catálogo semilla de 264 medios candidatos
│   └── update_news.py                     # Recolector RSS profesional v2, clasificador y agrupador
├── tests/
│   ├── test_update.py                     # Pruebas del historial de revistas
│   ├── test_update_articles.py            # Pruebas de fechas, URLs, sitemaps y robots.txt
│   ├── test_news.py                       # Pruebas de RSS/Atom, clasificación, duplicados y clústeres
│   └── test_rss_engine.py                 # Pruebas de HTTP 304, SSRF, XXE, gzip bomb, circuit breaker y carga local
└── src/
    ├── data/
    │   ├── publications.json / feeds.json / articles.json / updates.json  # Revistas
    │   ├── news-sources.json              # Catálogo estructurado y estado de canales RSS
    │   ├── news.json                      # Noticias optimizadas para /noticias/
    │   ├── news/days/YYYY-MM-DD.json      # Particiones diarias compactas (ventana 90 días)
    │   ├── news/index.json                # Índice ligero de particiones diarias
    │   ├── news-status.json               # Salud y última consulta por canal RSS
    │   ├── news-metrics.json              # Métricas del último corte publicado para /estado/
    │   └── news-discovery-report.json     # Informe del último descubrimiento de fuentes
    ├── lib/
    │   ├── articles.ts
    │   └── news.ts
    ├── pages/
    │   ├── index.astro                    # Directorio de revistas
    │   ├── noticias.astro                 # Agregador de noticias RSS (/noticias/)
    │   ├── hoy.astro                      # Portada del día de revistas
    │   ├── archivo.astro                  # Archivo histórico de revistas
    │   ├── estado.astro                   # Salud pública del agregador (/estado/)
    │   ├── bot.astro                      # Política de HemerotecaBot/2.0 y exclusión (/bot/)
    │   └── rss.xml.ts                     # Feed RSS 2.0 propio
    ├── scripts/
    │   ├── directory.ts
    │   ├── archive.ts
    │   └── news.ts
    └── types/
        ├── publication.ts
        └── news.ts
```

## Instalación y desarrollo local

Requisitos: Node.js 20+ y Python 3.11+.

```bash
git clone https://github.com/MHAlberto/Hemeroteca.git
cd Hemeroteca
npm install
npm run dev
```

Disponible en `http://localhost:4321/Hemeroteca/` y `http://localhost:4321/Hemeroteca/noticias/`.

### Comandos útiles

```bash
# Instalar dependencias Python y ejecutar toda la suite de pruebas
pip install -r scripts/requirements.txt -r scripts/requirements-dev.txt
PYTHONPATH=. python -m pytest -v tests

# Recolectar y validar revistas
python scripts/update_articles.py
python scripts/update_articles.py --validate-only

# Descubrir o validar nuevos medios RSS de noticias
python scripts/discover_news_feeds.py --domains https://ejemplo.com https://otro-diario.mx
python scripts/discover_news_feeds.py --download-favicons

# Recolectar y validar noticias RSS
python scripts/update_news.py
python scripts/update_news.py --validate-only

# Verificar tipos y compilar sitio estático
npm run check
npm run build
npm run preview
```

## Cómo agregar nuevos medios a Noticias

1. Prueba los dominios candidatos con el script reutilizable:

```bash
python scripts/discover_news_feeds.py --domains https://nuevo-periodico.com
```

2. Si el feed resulta `active` (XML RSS/Atom real con entradas recientes del dominio), añade la entrada al catálogo [`scripts/news_candidates.json`](scripts/news_candidates.json) y/o a [`src/data/news-sources.json`](src/data/news-sources.json) siguiendo el esquema:

```json
{
  "id": "bbc-world",
  "outlet_id": "bbc",
  "name": "BBC News",
  "website": "https://www.bbc.com/news",
  "rss_url": "https://feeds.bbci.co.uk/news/world/rss.xml",
  "country": "GB",
  "continent": "Europa",
  "language": "en",
  "categories": ["Geopolítica", "Noticias generales"],
  "scope": "global",
  "status": "active",
  "enabled": true
}
```

   Un mismo medio puede registrar múltiples canales compartiendo el mismo `outlet_id`.

## Automatización y frecuencia sostenible en GitHub Actions

- **Revistas ([`update-articles.yml`](.github/workflows/update-articles.yml)):** se ejecuta diariamente a las **05:17 AM (`America/Mexico_City`)**.
- **Noticias ([`update-news.yml`](.github/workflows/update-news.yml)):** se ejecuta **cada hora de 06:13 a 22:13 (`America/Mexico_City`)** —17 ejecuciones diarias—, consultando únicamente los canales cuyo `next_check_at` adaptativo haya vencido y reutilizando peticiones condicionales (`ETag`/`Last-Modified` → `HTTP 304`) y caché persistente de `robots.txt` (24 h).
- **Coordinación sin conflictos y despliegue condicional:** ambos workflows comparten el grupo de concurrencia `repo-data-write` (`cancel-in-progress: false`). El estado operativo (`state/`) se persiste sin disparar reconstrucciones (`deploy.yml` ignora `state/**`), y Astro solo compila y despliega a GitHub Pages cuando existen cambios visibles (`deploy_needed=true`). Ver detalles completos en [`docs/rss-collector-architecture.md`](docs/rss-collector-architecture.md).

## Estado actual de fuentes de Noticias y limitaciones conocidas

- **Catálogo semilla investigado:** `264` medios candidatos (`279` canales evaluados).
- **Fuentes verificadas activas:** `172` medios distintos / **`187` canales RSS activos** (`170+` favicons descargados localmente).
- **Fuentes no activadas (documentadas en [`src/data/news-discovery-report.json`](src/data/news-discovery-report.json)):** `45` bloqueadas por WAF/paywall/`robots.txt`/spam, `36` sin canal RSS público detectable y `11` con RSS desactualizado (`inactive`).
- **Límites conocidos:**
  - La página muestra la hora real de la última ejecución del recolector; no es un flujo en tiempo real.
  - Algunos medios relevantes (como *Reuters*, *AP*, *Bloomberg*, *Animal Político*, *SinEmbargo*, *El Universal* o *Bajo Palabra*) bloquean acceso automatizado o no exponen un RSS funcional actualmente; quedan registrados como `blocked` o `not_found` sin inventar rutas.
  - El archivo `src/data/news.json` mantiene hasta `1,500` noticias recientes optimizadas para carga rápida en el navegador (garantizando cupo prioritario para Guerrero, Acapulco y México), mientras `src/data/news/days/YYYY-MM-DD.json` particiona el historial por día (ventana de 90 días) para evitar reescrituras monolíticas en Git.
