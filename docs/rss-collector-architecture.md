# Arquitectura e ingeniería del recolector RSS de Hemeroteca (v2)

Este documento describe el diseño técnico, la política ética de acceso automatizado, los controles de seguridad, la gestión de almacenamiento, las métricas y los procedimientos operativos del recolector RSS de Hemeroteca (`scripts/rss_engine/` + `scripts/update_news.py`).

## 1. Arquitectura general

El sistema separa de forma estricta **configuración**, **estado operativo persistente**, **datos públicos particionados** y **despliegue estático**:

```text
config/collector.json                 → Parámetros de concurrencia, fases, frecuencias y límites
src/data/news-sources.json            → Catálogo tipado de canales RSS verificados
state/
  ├── collector-state.json            → ETag, Last-Modified, next_check_at, circuit breaker por dominio
  ├── robots-cache.json               → Caché RFC 9309 de robots.txt por origen (TTL 24 h)
  └── last-run-metrics.json           → Métricas técnicas de la última comprobación (no dispara deploy)
src/data/
  ├── news/days/YYYY-MM-DD.json       → Particiones diarias compactas (ventana pública de 90 días)
  ├── news/index.json                 → Índice ligero de días activos
  ├── news.json                       → Portada optimizada (≤1,500 noticias) para /noticias/
  ├── news-status.json                → Salud agregada por canal
  └── news-metrics.json               → Métricas del último corte publicado para /estado/
```

### Módulos de `scripts/rss_engine/`

- [`security.py`](../scripts/rss_engine/security.py): validación SSRF (bloqueo de esquemas no HTTP/HTTPS, loopback, RFC 1918, link-local, CGNAT `100.64.0.0/10`, metadatos cloud `169.254.169.254`, mitigación de DNS rebinding), lectura streaming acotada contra zip/gzip bombs, rechazo de declaraciones `<!DOCTYPE>`/`<!ENTITY>` (anti XXE / Billion Laughs), sanitización de URLs de artículos (bloqueo de `javascript:`, `data:`, `vbscript:`) y prevención de path traversal.
- [`robots.py`](../scripts/rss_engine/robots.py): cumplimiento persistente de RFC 9309 con bloqueo *single-flight* por origen (garantiza una sola descarga de `robots.txt` por host aunque varios hilos consulten feeds del mismo periódico), caché de 24 horas, soporte de `Crawl-delay`, interpretación correcta de `204`/`404`/`410` (permitido), `401`/`403` (prohibición total) y `5xx`/red (suspensión prudente de 1 hora).
- [`scheduler.py`](../scripts/rss_engine/scheduler.py): agrupación de infraestructura editorial (`bbc`, `theguardian`, `nytimes`, `oem`, `elmundo`, etc.), limitador de concurrencia y espaciado por dominio basado en reloj monotónico, circuit breaker persistible de 3 estados (`CLOSED`, `OPEN`, `HALF_OPEN`), parser RFC 9110 de `Retry-After` (segundos y fecha HTTP), parser RFC 9111 de `Cache-Control: max-age` y frecuencia adaptativa con histéresis.
- [`http_client.py`](../scripts/rss_engine/http_client.py): pool de sesiones `requests.Session` aisladas por hilo (*thread-local* keep-alive), envío condicional de `If-None-Match` e `If-Modified-Since`, seguimiento manual de redirecciones validando cada salto contra SSRF y `robots.txt`, máquina de estados HTTP explícita y detección de páginas HTML/CAPTCHA devueltas con HTTP 200.
- [`storage.py`](../scripts/rss_engine/storage.py): escrituras atómicas (`tempfile` en el mismo directorio → `fsync` → re-lectura y validación → `os.replace`) y particionado diario que omite reescribir días sin cambios.
- [`metrics.py`](../scripts/rss_engine/metrics.py): contadores completos por ejecución y por dominio, más generación automática de informe en `$GITHUB_STEP_SUMMARY`.

## 2. Política de acceso automatizado

- **Identificación transparente:** `HemerotecaBot/2.0 (+https://mhalberto.github.io/Hemeroteca/bot/; RSS aggregator)`.
- **Página pública de información y exclusión:** [`/Hemeroteca/bot/`](https://mhalberto.github.io/Hemeroteca/bot/) (`src/pages/bot.astro`).
- **Principios estrictos:**
  - Solo se consultan canales RSS/Atom públicos y se guardan metadatos mínimos (título, enlace canónico, fecha UTC y extracto breve provisto por el propio feed).
  - No se descargan artículos HTML completos, imágenes masivas, PDFs ni contenido tras muro de pago.
  - Nunca se falsifican User-Agents de navegadores ni de Googlebot, no se rotan proxies ni se eluden CAPTCHAs, WAF o bloqueos `401`/`403`.

## 3. Horario, frecuencias adaptativas y despliegue progresivo

- **Ventana de noticias ([`update-news.yml`](../.github/workflows/update-news.yml)):** `cron: '13 6-22 * * *'` con `timezone: 'America/Mexico_City'` (17 ejecuciones diarias, de 06:13 a 22:13 hora CDMX).
- **Revistas académicas ([`update-articles.yml`](../.github/workflows/update-articles.yml)):** `cron: '17 5 * * *'` con `timezone: 'America/Mexico_City'` (1 ejecución diaria independiente a las 05:17 AM CDMX).

### Frecuencias iniciales configurables (`config/collector.json`)

| Tipo de fuente / tema | Intervalo base | Máximo adaptativo |
| --- | ---: | ---: |
| Local (Guerrero/Acapulco), Nacional (MX), Global | 60 min | 720 min (12 h) |
| Geopolítica, Guerras y conflictos, Economía | 120 min | 720 min (12 h) |
| Ciencia, Tecnología, Inteligencia artificial | 240 min | 720 min (12 h) |
| Cultura y análisis | 360 min | 720 min (12 h) |
| Revistas académicas | 1,440 min (24 h) | — |

Tras 3 comprobaciones consecutivas sin cambios (`unchanged_threshold: 3`), el intervalo crece por un factor de `1.5×`; cuando vuelven a aparecer noticias nuevas, disminuye suavemente (`0.75×`) sin bajar nunca del mínimo editorial ni de `Cache-Control: max-age`.

### Despliegue progresivo de escala (Fases 1 a 5)

Controlado por `rollout_phase` en `config/collector.json` (y sobrescribible con `--phase N`):

| Fase | Límite de canales | Prioridad de selección | Criterios para avanzar de fase |
| --- | ---: | --- | --- |
| Fase 1 | 25 | Guerrero/Acapulco → México → grandes medios | Duración < 2 min, tasa 429 = 0 %, integridad 100 % |
| Fase 2 | 50 | Misma prioridad determinista | Duración < 3 min, tasa error < 3 %, 0 bloqueos persistentes nuevos |
| Fase 3 | 100 | Misma prioridad determinista | Duración < 5 min, 304 activo, crecimiento diario < 300 KiB |
| Fase 4 | 200 | Catálogo activo actual (187 canales) | Duración < 8 min, tasa 429 < 2 %, deploys estables |
| Fase 5 | 500+ | Escala ampliada tras auditoría de fuentes | Evaluar almacenamiento histórico externo/rama de datos si supera 500 canales |

## 4. Concurrencia y límites por dominio

Configuración conservadora inicial en `config/collector.json`:

- `global_workers: 8`
- `max_concurrent_per_domain: 1`
- `min_delay_per_domain_seconds: 3.0` (con jitter moderado de hasta `0.35 s` solo para evitar ráfagas sincronizadas; siempre se respeta `Crawl-delay` si exige más)
- `connect_timeout_seconds: 6`, `read_timeout_seconds: 12`, `max_retries: 1`
- Agrupación de subdominios de un mismo grupo editorial (`feeds.bbci.co.uk` + `bbc.com` → `bbc`; `oem.com.mx` + `elsoldeacapulco.com.mx` → `oem`, etc.) para no consultar varios canales de un mismo periódico simultáneamente.

## 5. Máquina de estados HTTP y circuit breaker

| Respuesta / condición | Acción del recolector |
| --- | --- |
| `HTTP 200 OK` | Lectura acotada → detección anti-HTML/CAPTCHA → validación anti-XXE → parseo RSS/Atom. Solo si el parseo es válido se actualizan `etag`/`last_modified` y `last_success_at`. |
| `HTTP 304 Not Modified` | Éxito sin descarga ni parseo XML (`bytes_downloaded = 0`), historial intacto, incrementa `consecutive_unchanged`. |
| `HTTP 301 / 308` | Valida el destino contra SSRF y `robots.txt`; registra `suggested_redirect_url` en estado operativo para revisión. |
| `HTTP 401 / 403` | Suspende consultas automáticas (`requires_manual_review: true`). Sin reintentos ni evasión. |
| `HTTP 404` | Marca `possibly_removed_404` y reintenta en 24 h; tras 3 respuestas `404` consecutivas desactiva (`disabled_404`). |
| `HTTP 410 Gone` | Desactiva permanentemente (`disabled_410`, `requires_manual_review: true`). |
| `HTTP 429` | Respeta `Retry-After` (segundos o fecha HTTP), abre el circuit breaker del dominio y persiste `blocked_until`. |
| `HTTP 5xx` / red | Hasta 1 reintento si no hay espera larga; backoff exponencial acotado y circuit breaker por dominio (`CLOSED` → `OPEN` tras 3 fallos → `HALF_OPEN` tras vencer `blocked_until`). |
| HTML / CAPTCHA con 200 | Detectado y suspendido (`suspended_protection`, `requires_manual_review: true`). |

## 6. Persistencia entre ejecuciones efímeras y separación de despliegue

Los runners de GitHub Actions son efímeros y GitHub Actions Cache puede purgarse en cualquier momento. Por ello:

1. **Estado operativo durable (`state/`):** `collector-state.json`, `robots-cache.json` y `last-run-metrics.json` se persisten en el repositorio en cada ejecución con cambios.
2. **Aislamiento de despliegues:** `.github/workflows/deploy.yml` ignora `state/**`, `config/**` y `docs/**` en `paths-ignore`. Cuando una ejecución horaria solo actualiza `state/` (sin artículos nuevos ni cambios en particiones públicas), `deploy_needed=false` omite por completo la compilación de Astro y el despliegue en GitHub Pages.
3. **Serialización de escrituras Git:** Tanto `update-news.yml` como `update-articles.yml` comparten el grupo de concurrencia `repo-data-write` (`cancel-in-progress: false`) y escriben en rutas disjuntas (`src/data/news*` + `state/` vs `src/data/articles.json` + `src/data/updates.json`), eliminando carreras al hacer `push` sobre `main`.

## 7. Estimación de crecimiento del almacenamiento

### Medición real actual (base empírica del repositorio)

- Antes de v2: archivo monolítico `src/data/news-history.json` = **`3.996 MB`** (`3,231` artículos, reescrito completo en cada ejecución con novedades).
- Después de v2: particiones diarias compactas en `src/data/news/days/YYYY-MM-DD.json` = **`3.308 MB`** distribuidos en 59 archivos diarios; cada artículo serializado ocupa en promedio **`~1.00 KiB`** sin comprimir (y **`~260 B`** en objetos delta/zlib de Git).
- En cada ejecución con novedades solo se reescribe el archivo del día activo (y el índice ligero `index.json`), no los 89 días anteriores.

### Simulación de crecimiento (estimación analítica)

Supuestos conservadores basados en la medición real anterior (`~12` artículos nuevos/canal/día promedio, `~1.0 KiB`/artículo JSON compacto sin comprimir, `~300 B`/artículo en packfile Git, política de ventana pública de 90 días):

| Escala | Artículos nuevos / día | Tamaño JSON árbol activo (90 días) | Crecimiento bruto 30 días | Crecimiento bruto 1 año | Crecimiento bruto 3 años | Packfile Git estimado a 1 año (con particionado diario) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **200 canales** | ~2,400 | ~216 MB (sin compresión) / ~54 MB gzip | ~72 MB JSON | ~876 MB JSON | ~2.6 GB JSON | **~90–140 MB** |
| **500 canales** | ~6,000 | ~540 MB (sin compresión) / ~135 MB gzip | ~180 MB JSON | ~2.19 GB JSON | ~6.5 GB JSON | **~225–350 MB** |
| **1,000 canales** | ~12,000 | ~1.08 GB (sin compresión) / ~270 MB gzip | ~360 MB JSON | ~4.38 GB JSON | ~13.1 GB JSON | **~450–700 MB** |

> **Recomendación de escala:** GitHub recomienda mantener los repositorios por debajo de **1 GB** (límite estricto de archivo individual: 100 MB; límite publicado de sitio GitHub Pages: 1 GB). Con **200 canales** y particionado diario + retención de 90 días, el repositorio es sostenible durante 1–3 años sin intervención; al superar **350–500 canales**, conviene activar compresión `.json.gz` en particiones históricas mayores a 7 días y mover el estado/archivo histórico a una rama huérfana dedicada (`data-archive`) o almacenamiento de objetos externo.

## 8. Procedimientos operativos

### Desactivar o excluir un medio

1. Editar `src/data/news-sources.json` cambiando `"enabled": false`, `"status": "blocked"` (o `"inactive"`) y documentando `"status_note"`.
2. Alternativamente, si el medio añade `User-agent: HemerotecaBot` + `Disallow: /` en su `/robots.txt`, el recolector lo detecta y suspende automáticamente en el siguiente vencimiento del caché (≤24 h).

### Reactivar una fuente suspendida tras revisión manual

1. Verificar manualmente que el feed volvió a ser accesible y cumple términos de uso.
2. En `state/collector-state.json`, restablecer para ese `source_id`: `"status": "pending"`, `"requires_manual_review": false`, `"consecutive_errors": 0`, `"consecutive_404": 0`, `"blocked_until": null`, `"next_check_at": null`.

### Recuperar datos ante corrupción o fallo

- Todas las escrituras usan `write_json_atomic` (si falla la serialización o validación, el archivo previo queda intacto).
- Un RSS vacío o caído nunca borra artículos existentes en las particiones diarias.
- Si una partición diaria se corrompiera manualmente, restaurarla desde el commit anterior de Git (`git checkout <commit> -- src/data/news/days/YYYY-MM-DD.json`) y ejecutar `python scripts/update_news.py --validate-only`.

## 9. Referencias oficiales

- **RFC 9110 — HTTP Semantics** (`ETag`, `If-None-Match`, `If-Modified-Since`, `Retry-After`, códigos de estado): https://www.rfc-editor.org/rfc/rfc9110.html
- **RFC 9111 — HTTP Caching** (`Cache-Control`, revalidación condicional `304`): https://www.rfc-editor.org/rfc/rfc9111.html
- **RFC 9309 — Robots Exclusion Protocol** (`robots.txt`, caché 24 h, manejo de 4xx/5xx): https://www.rfc-editor.org/rfc/rfc9309.html
- **GitHub Actions — Uso, límites y cron con zona horaria**: https://docs.github.com/en/actions
- **GitHub Pages — Límites oficiales (1 GB sitio, 100 GB/mes transferencia, 10 builds/hora)**: https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits
