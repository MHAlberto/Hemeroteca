interface FrontPageItem {
  id: string;
  kind: 'revista' | 'noticia';
  title: string;
  summary: string;
  url: string;
  sourceKey: string;
  sourceName: string;
  favicon: string;
  primaryCategory: string;
  categories: string[];
  language: string;
  locationLabel: string;
  publishedAt: string;
  timeLabel: string;
  isGuerrero: boolean;
  isMexico: boolean;
  isGeopolitics: boolean;
  searchBlob: string;
}

interface FrontPagePayload {
  items: FrontPageItem[];
}

const PAGE_SIZE = 48;

function normalizeText(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '');
}

export function initFrontPage(): void {
  const dataEl = document.getElementById('hoy-data') as HTMLScriptElement | null;
  if (!dataEl?.textContent) return;

  let payload: FrontPagePayload;
  try {
    payload = JSON.parse(dataEl.textContent) as FrontPagePayload;
  } catch {
    return;
  }

  const kindButtons = Array.from(document.querySelectorAll<HTMLButtonElement>('[data-hoy-kind]'));
  const focusButtons = Array.from(document.querySelectorAll<HTMLButtonElement>('[data-hoy-focus]'));
  const searchInput = document.getElementById('hoy-search') as HTMLInputElement | null;
  const clearSearchBtn = document.getElementById('hoy-clear-search') as HTMLButtonElement | null;
  const sourceSelect = document.getElementById('hoy-source') as HTMLSelectElement | null;
  const categorySelect = document.getElementById('hoy-category') as HTMLSelectElement | null;
  const languageSelect = document.getElementById('hoy-language') as HTMLSelectElement | null;
  const layoutSelect = document.getElementById('hoy-layout') as HTMLSelectElement | null;
  const counterEl = document.getElementById('hoy-counter') as HTMLElement | null;
  const resetBtn = document.getElementById('hoy-reset') as HTMLButtonElement | null;
  const contentEl = document.getElementById('hoy-content') as HTMLElement | null;
  const loadMoreWrap = document.getElementById('hoy-load-more-wrap') as HTMLElement | null;
  const loadMoreBtn = document.getElementById('hoy-load-more') as HTMLButtonElement | null;
  const emptyState = document.getElementById('hoy-empty') as HTMLElement | null;
  const emptyResetBtn = document.getElementById('hoy-empty-reset') as HTMLButtonElement | null;

  const validSources = new Set(
    sourceSelect ? Array.from(sourceSelect.options).map((o) => o.value).filter((v) => v !== 'all') : []
  );
  const validCategories = new Set(
    categorySelect ? Array.from(categorySelect.options).map((o) => o.value).filter((v) => v !== 'all') : []
  );
  const validLanguages = new Set(
    languageSelect ? Array.from(languageSelect.options).map((o) => o.value).filter((v) => v !== 'all') : []
  );

  let activeKind: 'all' | 'revista' | 'noticia' = 'all';
  let activeFocus: '' | 'guerrero' | 'mexico' | 'geopolitica' = '';
  let activeSource = 'all';
  let activeCategory = 'all';
  let activeLanguage = 'all';
  let activeLayout: 'secciones' | 'cronologico' = 'secciones';
  let activeQuery = '';
  let visibleLimit = PAGE_SIZE;

  function loadStateFromUrl(): void {
    const params = new URLSearchParams(window.location.search);
    const tipo = params.get('tipo');
    if (tipo === 'revistas' || tipo === 'revista') activeKind = 'revista';
    else if (tipo === 'noticias' || tipo === 'noticia') activeKind = 'noticia';
    else activeKind = 'all';

    const enfoque = params.get('enfoque');
    activeFocus =
      enfoque === 'guerrero' || enfoque === 'mexico' || enfoque === 'geopolitica' ? enfoque : '';

    const fuente = params.get('fuente');
    activeSource = fuente && validSources.has(fuente) ? fuente : 'all';

    const cat = params.get('categoria');
    activeCategory = cat && validCategories.has(cat) ? cat : 'all';

    const lang = params.get('idioma');
    activeLanguage = lang && validLanguages.has(lang) ? lang : 'all';

    const vista = params.get('vista');
    activeLayout = vista === 'cronologico' ? 'cronologico' : 'secciones';

    activeQuery = params.get('q') ?? '';

    if (searchInput) searchInput.value = activeQuery;
    if (sourceSelect) sourceSelect.value = activeSource;
    if (categorySelect) categorySelect.value = activeCategory;
    if (languageSelect) languageSelect.value = activeLanguage;
    if (layoutSelect) layoutSelect.value = activeLayout;
  }

  function syncUrlWithState(): void {
    const url = new URL(window.location.href);
    if (activeKind === 'revista') url.searchParams.set('tipo', 'revistas');
    else if (activeKind === 'noticia') url.searchParams.set('tipo', 'noticias');
    else url.searchParams.delete('tipo');

    if (activeFocus) url.searchParams.set('enfoque', activeFocus);
    else url.searchParams.delete('enfoque');

    if (activeSource !== 'all') url.searchParams.set('fuente', activeSource);
    else url.searchParams.delete('fuente');

    if (activeCategory !== 'all') url.searchParams.set('categoria', activeCategory);
    else url.searchParams.delete('categoria');

    if (activeLanguage !== 'all') url.searchParams.set('idioma', activeLanguage);
    else url.searchParams.delete('idioma');

    if (activeLayout !== 'secciones') url.searchParams.set('vista', activeLayout);
    else url.searchParams.delete('vista');

    const q = activeQuery.trim();
    if (q) url.searchParams.set('q', q);
    else url.searchParams.delete('q');

    const nextHref = `${url.pathname}${url.search}${url.hash}`;
    const curHref = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (nextHref !== curHref) {
      window.history.replaceState(null, '', nextHref);
    }
  }

  function syncControls(): void {
    kindButtons.forEach((btn) => {
      const k = btn.dataset.hoyKind as 'all' | 'revista' | 'noticia';
      const active = k === activeKind;
      btn.setAttribute('aria-pressed', String(active));
      if (active) {
        btn.classList.add('bg-neutral-900', 'text-white', 'font-medium');
        btn.classList.remove('bg-white', 'text-neutral-700', 'hover:bg-neutral-50');
      } else {
        btn.classList.remove('bg-neutral-900', 'text-white', 'font-medium');
        btn.classList.add('bg-white', 'text-neutral-700', 'hover:bg-neutral-50');
      }
    });

    focusButtons.forEach((btn) => {
      const f = btn.dataset.hoyFocus ?? '';
      const active = f === activeFocus;
      btn.setAttribute('aria-pressed', String(active));
      if (active) {
        btn.classList.add('border-neutral-900', 'bg-neutral-900', 'text-white');
        btn.classList.remove('border-neutral-200', 'bg-white', 'text-neutral-700');
      } else {
        btn.classList.remove('border-neutral-900', 'bg-neutral-900', 'text-white');
        btn.classList.add('border-neutral-200', 'bg-white', 'text-neutral-700');
      }
    });
  }

  function buildCard(item: FrontPageItem): HTMLElement {
    const card = document.createElement('article');
    card.className =
      'flex flex-col justify-between border border-neutral-200 bg-white p-4 sm:p-5 hover:border-neutral-400';

    const top = document.createElement('div');

    // Cabecera: favicon + fuente + insignia Revista/Noticia
    const headerRow = document.createElement('div');
    headerRow.className = 'flex items-center justify-between gap-2 text-[12.5px] text-neutral-600';

    const sourceWrap = document.createElement('div');
    sourceWrap.className = 'flex min-w-0 items-center gap-2';

    const iconBox = document.createElement('span');
    iconBox.className =
      'flex h-5 w-5 shrink-0 items-center justify-center overflow-hidden border border-neutral-200 bg-[#fff] text-[10px] font-medium text-[#404040]';
    iconBox.setAttribute('aria-hidden', 'true');

    const initial =
      item.sourceName.replace(/^[^A-Za-zÁÉÍÓÚÑáéíóúñ0-9]+/, '').charAt(0).toUpperCase() || 'H';

    if (item.favicon) {
      const img = document.createElement('img');
      img.src = item.favicon;
      img.alt = '';
      img.width = 14;
      img.height = 14;
      img.loading = 'lazy';
      img.decoding = 'async';
      img.className = 'h-3.5 w-3.5 object-contain';
      img.addEventListener(
        'error',
        () => {
          img.remove();
          iconBox.textContent = initial;
        },
        { once: true }
      );
      iconBox.appendChild(img);
    } else {
      iconBox.textContent = initial;
    }

    const sourceLabel = document.createElement('span');
    sourceLabel.className = 'truncate font-medium text-neutral-800';
    sourceLabel.textContent = item.sourceName;

    sourceWrap.appendChild(iconBox);
    sourceWrap.appendChild(sourceLabel);

    const rightMeta = document.createElement('div');
    rightMeta.className = 'flex shrink-0 items-center gap-2';

    const kindBadge = document.createElement('span');
    kindBadge.className =
      item.kind === 'revista'
        ? 'border border-neutral-900 px-1.5 py-0.5 text-[10.5px] font-medium uppercase tracking-wider text-neutral-950'
        : 'border border-neutral-300 px-1.5 py-0.5 text-[10.5px] uppercase tracking-wider text-neutral-600';
    kindBadge.textContent = item.kind === 'revista' ? 'Revista' : 'Noticia';

    rightMeta.appendChild(kindBadge);

    headerRow.appendChild(sourceWrap);
    headerRow.appendChild(rightMeta);

    const titleEl = document.createElement('h3');
    titleEl.className = 'mt-3 text-[16px] leading-snug font-medium text-neutral-950';

    const titleLink = document.createElement('a');
    titleLink.href = item.url;
    titleLink.target = '_blank';
    titleLink.rel = 'noopener noreferrer';
    titleLink.className = 'hover:underline underline-offset-4 decoration-neutral-400';
    titleLink.textContent = item.title;
    titleEl.appendChild(titleLink);

    top.appendChild(headerRow);
    top.appendChild(titleEl);

    if (item.summary) {
      const summaryEl = document.createElement('p');
      summaryEl.className = 'mt-2 text-[13.5px] leading-relaxed text-neutral-600 line-clamp-3';
      summaryEl.textContent = item.summary;
      top.appendChild(summaryEl);
    }

    const footerRow = document.createElement('div');
    footerRow.className =
      'mt-4 flex flex-wrap items-center justify-between gap-2 text-[12px] text-neutral-500';

    const metaLeft = document.createElement('span');
    metaLeft.className = 'truncate max-w-[75%]';
    metaLeft.textContent = [item.primaryCategory, item.language, item.timeLabel]
      .filter(Boolean)
      .join(' · ');

    const readLink = document.createElement('a');
    readLink.href = item.url;
    readLink.target = '_blank';
    readLink.rel = 'noopener noreferrer';
    readLink.className =
      'shrink-0 text-neutral-900 hover:underline underline-offset-4 decoration-neutral-400';
    readLink.textContent = 'Leer ↗';

    footerRow.appendChild(metaLeft);
    footerRow.appendChild(readLink);

    card.appendChild(top);
    card.appendChild(footerRow);
    return card;
  }

  function renderSectionBlock(heading: string, subtitle: string, sectionItems: FrontPageItem[]): HTMLElement {
    const section = document.createElement('section');
    section.className = 'mb-11 last:mb-0';

    const head = document.createElement('div');
    head.className = 'mb-4 flex flex-wrap items-baseline justify-between gap-2';

    const h2 = document.createElement('h2');
    h2.className = 'text-xl font-medium tracking-tight text-neutral-950';
    h2.textContent = heading;

    const sub = document.createElement('span');
    sub.className = 'text-[12.5px] tabular-nums text-neutral-500';
    sub.textContent = subtitle;

    head.appendChild(h2);
    head.appendChild(sub);

    const grid = document.createElement('div');
    grid.className = 'grid grid-cols-1 gap-4 sm:gap-5 md:grid-cols-2 xl:grid-cols-3';
    for (const item of sectionItems) {
      grid.appendChild(buildCard(item));
    }

    section.appendChild(head);
    section.appendChild(grid);
    return section;
  }

  function render(syncUrl = true): void {
    if (!contentEl) return;
    const normQuery = normalizeText(activeQuery);
    const terms = normQuery ? normQuery.split(/\s+/).filter(Boolean) : [];

    const filtered = payload.items.filter((item) => {
      if (activeKind !== 'all' && item.kind !== activeKind) return false;
      if (activeFocus === 'guerrero' && !item.isGuerrero) return false;
      if (activeFocus === 'mexico' && !item.isMexico) return false;
      if (activeFocus === 'geopolitica' && !item.isGeopolitics) return false;
      if (activeSource !== 'all' && item.sourceKey !== activeSource) return false;
      if (activeCategory !== 'all' && !item.categories.includes(activeCategory)) return false;
      if (activeLanguage !== 'all' && item.language !== activeLanguage) return false;
      if (terms.length > 0 && !terms.every((t) => item.searchBlob.includes(t))) return false;
      return true;
    });

    const isFiltered =
      activeKind !== 'all' ||
      activeFocus !== '' ||
      activeSource !== 'all' ||
      activeCategory !== 'all' ||
      activeLanguage !== 'all' ||
      normQuery.length > 0;

    if (counterEl) {
      const rCount = filtered.filter((i) => i.kind === 'revista').length;
      const nCount = filtered.filter((i) => i.kind === 'noticia').length;
      if (activeKind === 'revista') {
        counterEl.textContent = `${rCount} ${rCount === 1 ? 'artículo de revistas' : 'artículos de revistas'}`;
      } else if (activeKind === 'noticia') {
        counterEl.textContent = `${nCount} ${nCount === 1 ? 'noticia de hoy' : 'noticias de hoy'}`;
      } else {
        counterEl.textContent = `${filtered.length} resultados (${rCount} revistas · ${nCount} noticias)`;
      }
    }

    if (clearSearchBtn) clearSearchBtn.hidden = activeQuery.length === 0;
    if (resetBtn) resetBtn.hidden = !isFiltered;
    if (emptyState) emptyState.hidden = filtered.length > 0;

    contentEl.innerHTML = '';
    const slice = filtered.slice(0, visibleLimit);
    const fragment = document.createDocumentFragment();

    if (activeLayout === 'cronologico') {
      if (slice.length > 0) {
        const grid = document.createElement('div');
        grid.className = 'grid grid-cols-1 gap-4 sm:gap-5 md:grid-cols-2 xl:grid-cols-3';
        for (const item of slice) grid.appendChild(buildCard(item));
        fragment.appendChild(grid);
      }
    } else if (activeKind === 'all' && !activeFocus && activeSource === 'all' && activeCategory === 'all') {
      // Portada editorial dividida limpiamente: primero Revistas académicas del día, luego Noticias por tema
      const journalSlice = slice.filter((i) => i.kind === 'revista');
      const newsSlice = slice.filter((i) => i.kind === 'noticia');

      if (journalSlice.length > 0) {
        fragment.appendChild(
          renderSectionBlock(
            'Revistas académicas — Edición del día',
            `${journalSlice.length} ${journalSlice.length === 1 ? 'artículo nuevo' : 'artículos nuevos'}`,
            journalSlice
          )
        );
      }

      const newsGroups = new Map<string, FrontPageItem[]>();
      for (const item of newsSlice) {
        const key = item.isGuerrero ? 'Noticias · Guerrero y Acapulco' : `Noticias · ${item.primaryCategory}`;
        const list = newsGroups.get(key);
        if (list) list.push(item);
        else newsGroups.set(key, [item]);
      }

      // Priorizar Guerrero y Acapulco y Geopolítica arriba en las secciones de noticias
      const orderedGroupEntries = Array.from(newsGroups.entries()).sort(([a], [b]) => {
        const rank = (k: string) =>
          k === 'Noticias · Guerrero y Acapulco'
            ? 0
            : k === 'Noticias · Geopolítica'
              ? 1
              : k === 'Noticias · Guerras y conflictos'
                ? 2
                : k === 'Noticias · Política'
                  ? 3
                  : 4;
        const ra = rank(a);
        const rb = rank(b);
        return ra !== rb ? ra - rb : a.localeCompare(b, 'es');
      });

      for (const [heading, groupItems] of orderedGroupEntries) {
        fragment.appendChild(
          renderSectionBlock(
            heading,
            `${groupItems.length} ${groupItems.length === 1 ? 'noticia' : 'noticias'}`,
            groupItems
          )
        );
      }
    } else {
      // Agrupado por categoría principal dentro del filtro activo
      const byCat = new Map<string, FrontPageItem[]>();
      for (const item of slice) {
        const list = byCat.get(item.primaryCategory);
        if (list) list.push(item);
        else byCat.set(item.primaryCategory, [item]);
      }
      for (const [cat, catItems] of Array.from(byCat.entries()).sort(([a], [b]) => a.localeCompare(b, 'es'))) {
        fragment.appendChild(
          renderSectionBlock(
            cat,
            `${catItems.length} ${catItems.length === 1 ? 'elemento' : 'elementos'}`,
            catItems
          )
        );
      }
    }

    contentEl.appendChild(fragment);

    const remaining = filtered.length - slice.length;
    if (loadMoreWrap && loadMoreBtn) {
      loadMoreWrap.hidden = remaining <= 0;
      if (remaining > 0) {
        const nextBatch = Math.min(PAGE_SIZE, remaining);
        loadMoreBtn.textContent = `Mostrar ${nextBatch} más (${remaining} restantes)`;
      }
    }

    syncControls();
    if (syncUrl) syncUrlWithState();
  }

  function resetAll(): void {
    activeKind = 'all';
    activeFocus = '';
    activeSource = 'all';
    activeCategory = 'all';
    activeLanguage = 'all';
    activeLayout = 'secciones';
    activeQuery = '';
    visibleLimit = PAGE_SIZE;
    if (searchInput) searchInput.value = '';
    if (sourceSelect) sourceSelect.value = 'all';
    if (categorySelect) categorySelect.value = 'all';
    if (languageSelect) languageSelect.value = 'all';
    if (layoutSelect) layoutSelect.value = 'secciones';
    render();
  }

  kindButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      const k = btn.dataset.hoyKind as 'all' | 'revista' | 'noticia';
      activeKind = k;
      if (k === 'revista' && (activeFocus === 'guerrero' || activeFocus === 'mexico')) {
        activeFocus = '';
      }
      visibleLimit = PAGE_SIZE;
      render();
    });
  });

  focusButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      const f = btn.dataset.hoyFocus as 'guerrero' | 'mexico' | 'geopolitica';
      activeFocus = activeFocus === f ? '' : f;
      if ((activeFocus === 'guerrero' || activeFocus === 'mexico') && activeKind === 'revista') {
        activeKind = 'all';
      }
      visibleLimit = PAGE_SIZE;
      render();
    });
  });

  searchInput?.addEventListener('input', () => {
    activeQuery = searchInput.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  clearSearchBtn?.addEventListener('click', () => {
    activeQuery = '';
    if (searchInput) {
      searchInput.value = '';
      searchInput.focus();
    }
    visibleLimit = PAGE_SIZE;
    render();
  });

  sourceSelect?.addEventListener('change', () => {
    activeSource = sourceSelect.value;
    if (activeSource.startsWith('revista:') && activeKind === 'noticia') activeKind = 'all';
    if (activeSource.startsWith('noticia:') && activeKind === 'revista') activeKind = 'all';
    visibleLimit = PAGE_SIZE;
    render();
  });

  categorySelect?.addEventListener('change', () => {
    activeCategory = categorySelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  languageSelect?.addEventListener('change', () => {
    activeLanguage = languageSelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  layoutSelect?.addEventListener('change', () => {
    activeLayout = layoutSelect.value === 'cronologico' ? 'cronologico' : 'secciones';
    render();
  });

  loadMoreBtn?.addEventListener('click', () => {
    visibleLimit += PAGE_SIZE;
    render(false);
  });

  resetBtn?.addEventListener('click', resetAll);
  emptyResetBtn?.addEventListener('click', resetAll);

  document.addEventListener('keydown', (event) => {
    if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) return;
    const target = event.target as HTMLElement | null;
    if (
      target &&
      (target.tagName === 'INPUT' ||
        target.tagName === 'TEXTAREA' ||
        target.tagName === 'SELECT' ||
        target.isContentEditable)
    ) {
      return;
    }
    event.preventDefault();
    searchInput?.focus();
  });

  window.addEventListener('popstate', () => {
    loadStateFromUrl();
    visibleLimit = PAGE_SIZE;
    render(false);
  });

  loadStateFromUrl();
  render(false);
}
