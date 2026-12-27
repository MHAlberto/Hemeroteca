# Hemeroteca

**Una ventana al conocimiento humano.**

[![Astro](https://img.shields.io/badge/Astro-7-111111?style=flat-square)](https://astro.build)
[![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-4-111111?style=flat-square)](https://tailwindcss.com)
[![GitHub Pages](https://img.shields.io/badge/GitHub_Pages-En_vivo-111111?style=flat-square)](https://mhalberto.github.io/Hemeroteca/)

Hemeroteca es un directorio digital estático, minimalista y de estética académica construido principalmente con **Astro**, **Tailwind CSS** y **TypeScript**. Reúne **100 revistas y publicaciones abiertas**, un **archivo histórico consultable por día**, un **feed RSS propio** y un sistema automático diario de detección de artículos nuevos.

- **Sitio en vivo:** https://mhalberto.github.io/Hemeroteca/
- **Portada del día:** https://mhalberto.github.io/Hemeroteca/hoy/
- **Archivo histórico:** https://mhalberto.github.io/Hemeroteca/archivo/
- **Feed RSS propio:** https://mhalberto.github.io/Hemeroteca/rss.xml
- **Autor y mantenedor:** [M.H. Alberto (@MHAlberto)](https://github.com/MHAlberto)

## Características

- **100 % estática y autosuficiente:** generada con Astro (sin React, sin backend, sin bases de datos externas), con la tipografía **Lora** (`@fontsource/lora`) y los **100 favicons hospedados localmente** en el repositorio.
- **Diseño académico a pantalla completa con modo oscuro automático:** adapta la paleta neutra según la preferencia del sistema (`prefers-color-scheme: dark`), alto contraste WCAG AA, filtro **Solo con novedades**, filtros sincronizados en la URL (`?categoria=Historia&idioma=Español&nuevos=1`) y optimizado para iPhone.
- **Detección robusta por IDs no vistos:** marca como nuevo lo que aún no estaba en el historial con hasta **3 días** de antigüedad (`detected_on`), sin perder novedades al repetir ejecuciones el mismo día. El historial nunca se borra y si `articles.json` está dañado el recolector falla de inmediato para evitar pérdida de datos.
- **Portada del día, archivo histórico y RSS propio:** vista [`/hoy/`](https://mhalberto.github.io/Hemeroteca/hoy/) con novedades agrupadas por categoría, vista [`/archivo/`](https://mhalberto.github.io/Hemeroteca/archivo/) agrupada por día con búsqueda por título, categoría, idioma y fecha, además de [`/rss.xml`](https://mhalberto.github.io/Hemeroteca/rss.xml).
- **Recolección respetuosa y probada:** verifica `robots.txt`, no suplanta navegadores ante bloqueos 403, lee múltiples sub-sitemaps recientes exigiendo fechas reales de publicación y cuenta con suite de pruebas en `pytest`.

## Arquitectura de archivos

```text
├── .github/
│   ├── dependabot.yml                 # Actualizaciones semanales de npm, pip y Actions
│   └── workflows/
│       ├── update-articles.yml        # Recolección diaria (11:17 UTC / 05:17 CDMX) + pytest + deploy
│       └── deploy.yml                 # Compilación Astro y despliegue a GitHub Pages (reutilizable)
├── public/favicons/                   # 100 favicons descargados localmente
├── scripts/
│   ├── requirements.txt               # feedparser, requests, beautifulsoup4, tzdata
│   ├── requirements-dev.txt           # pytest
│   └── update_articles.py             # Recolector diario y validador de integridad
├── tests/
│   └── test_update_articles.py        # Pruebas unitarias (fechas, URLs, IDs no vistos, sitemaps, robots.txt)
└── src/
    ├── components/PublicationCard.astro
    ├── data/
    │   ├── publications.json          # Catálogo de 100 publicaciones
    │   ├── feeds.json                 # Fuentes verificadas (RSS, Atom, API pública, Sitemap o HTML)
    │   ├── articles.json              # Historial deduplicado (90 días)
    │   └── updates.json               # Resultado del último corte diario
    ├── layouts/Layout.astro
    ├── pages/
    │   ├── index.astro                # Directorio principal
    │   ├── archivo.astro              # Archivo histórico por día
    │   └── rss.xml.ts                 # Feed RSS 2.0 propio
    ├── scripts/
    │   ├── directory.ts               # Búsqueda, filtros en URL y panel de artículos nuevos
    │   └── archive.ts                 # Búsqueda, filtros por día y paginación del archivo
    └── styles/global.css
```

## Instalación y ejecución local

Requisitos: Node.js 20+ y Python 3.11+.

```bash
git clone https://github.com/MHAlberto/Hemeroteca.git
cd Hemeroteca
npm install
npm run dev
```

Disponible en `http://localhost:4321/Hemeroteca/`.

### Pruebas y recolección local

```bash
pip install -r scripts/requirements.txt -r scripts/requirements-dev.txt
PYTHONPATH=. pytest -v tests/test_update_articles.py
python scripts/update_articles.py
python scripts/update_articles.py --validate-only
```

### Verificación y compilación web

```bash
npm run check
npm run build
npm run preview
```

## Cómo agregar una nueva publicación y su fuente

1. Añade la publicación en [`src/data/publications.json`](src/data/publications.json) (puedes guardar su favicon en `public/favicons/<id>.png` o indicar una URL externa).
2. Registra su fuente verificada en [`src/data/feeds.json`](src/data/feeds.json) siguiendo el orden `rss` → `atom` → `api` → `sitemap` → `html` (o `"method": "none"` si no dispone de fuente compatible).
3. Ejecuta `pytest` y `python scripts/update_articles.py` para validar los datos antes de subir a `main`.

## Automatización en GitHub Actions

- **Despliegue independiente ([`deploy.yml`](.github/workflows/deploy.yml)):** cada cambio de interfaz o contenido en `main` compila Astro y despliega en GitHub Pages sin ejecutar recolección Python.
- **Recolección diaria ([`update-articles.yml`](.github/workflows/update-articles.yml)):** corre diariamente a las **11:17 UTC (05:17 AM CDMX)** para evitar congestión en horas en punto, ejecuta `pytest`, recolecta y valida los JSON, guarda los cambios en `main` e invoca directamente `deploy.yml` para publicar la edición del día.
