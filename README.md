# Hemeroteca

**Una ventana al conocimiento humano.**

[![Astro](https://img.shields.io/badge/Astro-5-111111?style=flat-square)](https://astro.build)
[![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-4-111111?style=flat-square)](https://tailwindcss.com)
[![GitHub Pages](https://img.shields.io/badge/GitHub_Pages-En_vivo-111111?style=flat-square)](https://mhalberto.github.io/Hemeroteca/)

Hemeroteca es un directorio digital estático, minimalista y de estética académica construido principalmente con **Astro**, **Tailwind CSS** y **TypeScript**. Reúne **100 revistas y publicaciones abiertas** en distintas disciplinas del conocimiento humano y funciona como un periódico intelectual personal con **detección diaria automática de nuevos artículos**.

- **Sitio en vivo:** https://mhalberto.github.io/Hemeroteca/
- **Autor y mantenedor:** [M.H. Alberto (@MHAlberto)](https://github.com/MHAlberto)

## Características

- **Estática y veloz:** generada por completo con Astro (sin React, sin backend, sin bases de datos externas ni autenticación).
- **Diseño académico a pantalla completa:** fondo blanco puro, tipografía **Lora**, bordes discretos, sin líneas horizontales ni distracciones visuales, optimizado tanto para monitores amplios como para iPhone.
- **100 publicaciones verificadas en 25 categorías:** con búsqueda instantánea insensible a acentos y filtros combinables por categoría e idioma.
- **Actualización diaria automática (06:00 AM, hora del centro de México):**
  - Consulta diariamente todas las fuentes verificadas en el intervalo estricto `[ayer 06:00, hoy 06:00)` (`America/Mexico_City`).
  - Prioriza automáticamente al inicio del directorio las publicaciones con artículos nuevos (de mayor a menor cantidad, desempate alfabético), seguidas por las revistas sin novedades en orden alfabético y, al final, las fuentes sin monitorización o con error.
  - Muestra una burbuja circular roja en la esquina superior derecha con la cantidad exacta de artículos nuevos; al pulsarla se abre un panel con el título, fecha real de publicación y enlace directo a cada artículo.

## Arquitectura de archivos

```text
├── .github/workflows/deploy.yml   # Recopilación diaria (12:00 UTC) + compilación Astro + GitHub Pages
├── scripts/
│   ├── requirements.txt           # Dependencias Python (feedparser, requests, beautifulsoup4, tzdata)
│   └── update_articles.py         # Recolector diario y validador de integridad
└── src/
    ├── components/PublicationCard.astro
    ├── data/
    │   ├── publications.json      # Catálogo de publicaciones
    │   ├── feeds.json             # Fuentes verificadas (RSS, Atom, API pública, Sitemap o HTML)
    │   ├── articles.json          # Historial deduplicado de artículos detectados
    │   └── updates.json           # Resultado del último corte diario
    ├── layouts/Layout.astro
    ├── pages/index.astro
    ├── scripts/directory.ts       # Búsqueda, filtros y panel de artículos nuevos
    └── styles/global.css
```

## Instalación y ejecución local

Requisitos: Node.js 20+ y Python 3.11+.

```bash
# 1. Clonar el repositorio
git clone https://github.com/MHAlberto/Hemeroteca.git
cd Hemeroteca

# 2. Instalar dependencias web
npm install

# 3. Iniciar servidor de desarrollo
npm run dev
```

Disponible localmente en `http://localhost:4321/Hemeroteca/`.

### Ejecutar la actualización diaria manualmente

```bash
# Instalar dependencias de Python
pip install -r scripts/requirements.txt

# Ejecutar recopilación para la ventana diaria actual (America/Mexico_City)
python scripts/update_articles.py

# Validar integridad de los archivos JSON sin consultar internet
python scripts/update_articles.py --validate-only
```

### Compilación y verificación

```bash
npm run check
npm run build
npm run preview
```

## Cómo agregar una nueva publicación y su fuente

1. **Registra la publicación** en [`src/data/publications.json`](src/data/publications.json):

```json
{
  "id": "identificador-unico",
  "name": "Nombre de la publicación",
  "url": "https://ejemplo.org",
  "favicon": "https://www.google.com/s2/favicons?domain=ejemplo.org&sz=64",
  "description": "Descripción breve en español sobre el enfoque editorial.",
  "categories": ["Historia", "Filosofía"],
  "language": "Español",
  "access": "Gratuito"
}
```

2. **Configura su fuente verificada** en [`src/data/feeds.json`](src/data/feeds.json) siguiendo el orden de prioridad (`rss`, `atom`, `api`, `sitemap`, `html` o `none` si no dispone de fuente compatible):

```json
"identificador-unico": {
  "method": "rss",
  "feed_url": "https://ejemplo.org/feed/"
}
```

   Si la publicación no ofrece un feed, API pública ni sitemap verificable, regístrala explícitamente como no compatible:

```json
"identificador-unico": {
  "method": "none",
  "feed_url": null,
  "reason": "Sin feed RSS/Atom ni fechas estructuradas verificables"
}
```

3. Ejecuta `python scripts/update_articles.py` para comprobar la lectura y validar todos los archivos JSON antes de hacer `push` a `main`.

## Despliegue automático en GitHub Pages

El flujo [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) se ejecuta automáticamente todos los días a las **12:00 UTC** (**06:00 AM en `America/Mexico_City`**), en cada `push` a `main` y mediante ejecución manual (`workflow_dispatch`). En un único flujo actualiza y valida los JSON, guarda los cambios en el repositorio, compila Astro y despliega directamente en GitHub Pages.
