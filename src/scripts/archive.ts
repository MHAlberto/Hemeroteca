interface ArchiveSourceMeta {
  kind: 'revista' | 'noticia';
  name: string;
  favicon: string;
  language: string;
}

interface ArchiveEntry {
  id: string;
  kind: 'revista' | 'noticia';
  sourceKey: string;
  title: string;
  url: string;
  categories: string[];
  language: string;
  publishedAt: string;
  dayKey: string;
  timeLabel: string;
  searchBlob: string;
}

interface ArchivePayload {
  baseUrl: string;
  sources: Record<string, ArchiveSourceMeta>;
  dayLabels: Record<string, string>;
  articles: ArchiveEntry[];
}

const PAGE_SIZE = 60;

function normalizeText(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '');
}

export function initArchive(): void {
  const dataEl = document.getElementById('archive-data') as HTMLScriptElement | null;
  if (!dataEl?.textContent) return;

  let payload: ArchivePayload;
  try {
    payload = JSON.parse(dataEl.textContent) as ArchivePayload;
  } catch {
    return;
  }

  const kindButtons = Array.from(document.querySelectorAll<HTMLButtonElement>('[data-archive-kind]'));
  const searchInput = document.getElementById('archive-search') as HTMLInputElement | null;
  const clearSearchBtn = document.getElementById('archive-clear-search') as HTMLButtonElement | null;
  const mobileCategorySelect = document.getElementById('archive-mobile-category') as HTMLSelectElement | null;
  const sourceSelect = document.getElementById('archive-source') as HTMLSelectElement | null;
  const languageSelect = document.getElementById('archive-language') as HTMLSelectElement | null;
  const daySelect = document.getElementById('archive-day') as HTMLSelectElement | null;
  const resultsCounter = document.getElementById('archive-counter') as HTMLElement | null;
  const resetFiltersBtn = document.getElementById('archive-reset') as HTMLButtonElement | null;
  const container = document.getElementById('archive-groups') as HTMLElement | null;
  const loadMoreWrap = document.getElementById('archive-load-more-wrap') as HTMLElement | null;
  const loadMoreBtn = document.getElementById('archive-load-more') as HTMLButtonElement | null;
  const emptyState = document.getElementById('archive-empty') as HTMLElement | null;
  const emptyResetBtn = document.getElementById('archive-empty-reset') as HTMLButtonElement | null;

  const desktopCategoryButtons = Array.from(
    document.querySelectorAll<HTMLButtonElement>('[data-archive-category]')
  );

  const validCategories = new Set(
    desktopCategoryButtons
      .map((btn) => btn.dataset.archiveCategory || '')
      .filter((c) => c && c !== 'all')
  );
  const validSources = new Set(
    sourceSelect ? Array.from(sourceSelect.options).map((o) => o.value).filter((v) => v !== 'all') : []
  );
  const validLanguages = new Set(
    languageSelect
      ? Array.from(languageSelect.options).map((opt) => opt.value).filter((v) => v !== 'all')
      : []
  );
  const validDays = new Set(
    daySelect
      ? Array.from(daySelect.options).map((opt) => opt.value).filter((v) => v !== 'all')
      : []
  );

  const totalCount = payload.articles.length;
  let activeKind: 'all' | 'revista' | 'noticia' = 'all';
  let activeCategory = 'all';
  let activeSource = 'all';
  let activeLanguage = 'all';
  let activeDay = 'all';
  let activeQuery = '';
  let visibleLimit = PAGE_SIZE;

  function loadStateFromUrl(): void {
    const params = new URLSearchParams(window.location.search);
    const tipo = params.get('tipo');
    if (tipo === 'revistas' || tipo === 'revista') activeKind = 'revista';
    else if (tipo === 'noticias' || tipo === 'noticia') activeKind = 'noticia';
    else activeKind = 'all';

    const urlCat = params.get('categoria');
    const urlSource = params.get('fuente');
    const urlLang = params.get('idioma');
    const urlDay = params.get('dia');
    const urlQuery = params.get('q');

    activeCategory = urlCat && validCategories.has(urlCat) ? urlCat : 'all';
    activeSource = urlSource && validSources.has(urlSource) ? urlSource : 'all';
    activeLanguage = urlLang && validLanguages.has(urlLang) ? urlLang : 'all';
    activeDay = urlDay && validDays.has(urlDay) ? urlDay : 'all';
    activeQuery = urlQuery ?? '';

    if (searchInput) searchInput.value = activeQuery;
    if (sourceSelect) sourceSelect.value = activeSource;
    if (languageSelect) languageSelect.value = activeLanguage;
    if (mobileCategorySelect) mobileCategorySelect.value = activeCategory;
    if (daySelect) daySelect.value = activeDay;
  }

  function syncUrlWithState(): void {
    const url = new URL(window.location.href);
    if (activeKind === 'revista') url.searchParams.set('tipo', 'revistas');
    else if (activeKind === 'noticia') url.searchParams.set('tipo', 'noticias');
    else url.searchParams.delete('tipo');

    if (activeCategory !== 'all') url.searchParams.set('categoria', activeCategory);
    else url.searchParams.delete('categoria');

    if (activeSource !== 'all') url.searchParams.set('fuente', activeSource);
    else url.searchParams.delete('fuente');

    if (activeLanguage !== 'all') url.searchParams.set('idioma', activeLanguage);
    else url.searchParams.delete('idioma');

    if (activeDay !== 'all') url.searchParams.set('dia', activeDay);
    else url.searchParams.delete('dia');

    const trimmed = activeQuery.trim();
    if (trimmed) url.searchParams.set('q', trimmed);
    else url.searchParams.delete('q');

    const nextHref = `${url.pathname}${url.search}${url.hash}`;
    const currentHref = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (nextHref !== currentHref) {
      window.history.replaceState(null, '', nextHref);
    }
  }

  function syncControls(): void {
    kindButtons.forEach((btn) => {
      const k = btn.dataset.archiveKind as 'all' | 'revista' | 'noticia';
      const isActive = k === activeKind;
      btn.setAttribute('aria-pressed', String(isActive));
      if (isActive) {
        btn.classList.add('bg-neutral-900', 'text-white', 'font-medium');
        btn.classList.remove('bg-white', 'text-neutral-700', 'hover:bg-neutral-50');
      } else {
        btn.classList.remove('bg-neutral-900', 'text-white', 'font-medium');
        btn.classList.add('bg-white', 'text-neutral-700', 'hover:bg-neutral-50');
      }
    });

    if (mobileCategorySelect) {
      mobileCategorySelect.value = activeCategory;
    }

    desktopCategoryButtons.forEach((button) => {
      const cat = button.dataset.archiveCategory || 'all';
      const isActive = cat === activeCategory;
      button.setAttribute('aria-pressed', String(isActive));

      if (isActive) {
        button.classList.add('border-l-2', 'border-neutral-900', 'pl-3', 'font-medium', 'text-neutral-950');
        button.classList.remove('border-l', 'border-transparent', 'text-neutral-600');
      } else {
        button.classList.remove('border-l-2', 'border-neutral-900', 'font-medium', 'text-neutral-950');
        button.classList.add('border-l', 'border-transparent', 'pl-3', 'text-neutral-600');
      }
    });
  }

  function buildArticleCard(art: ArchiveEntry): HTMLElement {
    const src = payload.sources[art.sourceKey];
    const sourceName = src?.name ?? art.sourceKey;
    const faviconSrc = src?.favicon ?? '';
    const initial = sourceName.replace(/^[^A-Za-zÁÉÍÓÚÑáéíóúñ0-9]+/, '').charAt(0).toUpperCase() || 'H';

    const card = document.createElement('article');
    card.className = 'flex flex-col justify-between border border-neutral-200 bg-white p-4 sm:p-5 hover:border-neutral-400';

    const top = document.createElement('div');

    // Cabecera: favicon + fuente + insignia Revista/Noticia
    const headerRow = document.createElement('div');
    headerRow.className = 'flex items-center justify-between gap-2 text-[12.5px] text-neutral-600';

    const pubWrap = document.createElement('div');
    pubWrap.className = 'flex min-w-0 items-center gap-2';

    const iconBox = document.createElement('span');
    iconBox.className = 'flex h-5 w-5 shrink-0 items-center justify-center overflow-hidden border border-neutral-200 bg-[#fff] text-[10px] font-medium text-[#404040]';
    iconBox.setAttribute('aria-hidden', 'true');

    if (faviconSrc) {
      const img = document.createElement('img');
      img.src = faviconSrc;
      img.alt = '';
      img.width = 14;
      img.height = 14;
      img.loading = 'lazy';
      img.decoding = 'async';
      img.className = 'h-3.5 w-3.5 object-contain';
      img.addEventListener('error', () => {
        img.remove();
        iconBox.textContent = initial;
      }, { once: true });
      iconBox.appendChild(img);
    } else {
      iconBox.textContent = initial;
    }

    const pubLabel = document.createElement('span');
    pubLabel.className = 'truncate font-medium text-neutral-800';
    pubLabel.textContent = sourceName;

    pubWrap.appendChild(iconBox);
    pubWrap.appendChild(pubLabel);

    const kindBadge = document.createElement('span');
    kindBadge.className =
      art.kind === 'revista'
        ? 'shrink-0 border border-neutral-900 px-1.5 py-0.5 text-[10.5px] font-medium uppercase tracking-wider text-neutral-950'
        : 'shrink-0 border border-neutral-300 px-1.5 py-0.5 text-[10.5px] uppercase tracking-wider text-neutral-600';
    kindBadge.textContent = art.kind === 'revista' ? 'Revista' : 'Noticia';

    headerRow.appendChild(pubWrap);
    headerRow.appendChild(kindBadge);

    // Título con enlace directo
    const titleEl = document.createElement('h3');
    titleEl.className = 'mt-3 text-[15.5px] leading-snug font-medium text-neutral-950';

    const titleLink = document.createElement('a');
    titleLink.href = art.url;
    titleLink.target = '_blank';
    titleLink.rel = 'noopener noreferrer';
    titleLink.className = 'hover:underline underline-offset-4 decoration-neutral-400';
    titleLink.textContent = art.title;

    titleEl.appendChild(titleLink);
    top.appendChild(headerRow);
    top.appendChild(titleEl);

    // Pie: categoría + idioma + hora + enlace
    const footerRow = document.createElement('div');
    footerRow.className = 'mt-4 flex flex-wrap items-center justify-between gap-2 text-[12px] text-neutral-500';

    const metaLeft = document.createElement('span');
    metaLeft.className = 'truncate max-w-[74%]';
    const catPreview = art.categories.slice(0, 2).join(', ');
    metaLeft.textContent = [catPreview, art.language, art.timeLabel].filter(Boolean).join(' · ');

    const readLink = document.createElement('a');
    readLink.href = art.url;
    readLink.target = '_blank';
    readLink.rel = 'noopener noreferrer';
    readLink.className = 'shrink-0 text-neutral-900 hover:underline underline-offset-4 decoration-neutral-400';
    readLink.textContent = 'Leer ↗';

    footerRow.appendChild(metaLeft);
    footerRow.appendChild(readLink);

    card.appendChild(top);
    card.appendChild(footerRow);
    return card;
  }

  function render(syncUrl = true): void {
    if (!container) return;
    const normalizedQuery = normalizeText(activeQuery);
    const terms = normalizedQuery ? normalizedQuery.split(/\s+/).filter(Boolean) : [];

    const filtered = payload.articles.filter((art) => {
      if (activeKind !== 'all' && art.kind !== activeKind) return false;
      if (activeCategory !== 'all' && !art.categories.includes(activeCategory)) return false;
      if (activeSource !== 'all' && art.sourceKey !== activeSource) return false;
      if (activeLanguage !== 'all' && art.language !== activeLanguage) return false;
      if (activeDay !== 'all' && art.dayKey !== activeDay) return false;
      if (terms.length > 0 && !terms.every((t) => art.searchBlob.includes(t))) return false;
      return true;
    });

    const isFiltered =
      activeKind !== 'all' ||
      activeCategory !== 'all' ||
      activeSource !== 'all' ||
      activeLanguage !== 'all' ||
      activeDay !== 'all' ||
      normalizedQuery.length > 0;

    if (resultsCounter) {
      if (!isFiltered) {
        resultsCounter.textContent = `${totalCount} registros en archivo`;
      } else {
        const rCount = filtered.filter((i) => i.kind === 'revista').length;
        const nCount = filtered.filter((i) => i.kind === 'noticia').length;
        resultsCounter.textContent = `${filtered.length} de ${totalCount} archivados (${rCount} revistas · ${nCount} noticias)`;
      }
    }

    if (clearSearchBtn) clearSearchBtn.hidden = activeQuery.length === 0;
    if (resetFiltersBtn) resetFiltersBtn.hidden = !isFiltered;
    if (emptyState) emptyState.hidden = filtered.length > 0;

    container.innerHTML = '';

    const slice = filtered.slice(0, visibleLimit);
    const grouped = new Map<string, ArchiveEntry[]>();
    for (const art of slice) {
      const list = grouped.get(art.dayKey);
      if (list) list.push(art);
      else grouped.set(art.dayKey, [art]);
    }

    const fragment = document.createDocumentFragment();
    for (const [dayKey, dayArticles] of grouped.entries()) {
      const section = document.createElement('section');
      section.className = 'mb-10 last:mb-0';

      const headingWrap = document.createElement('div');
      headingWrap.className = 'mb-4 flex flex-wrap items-baseline justify-between gap-2';

      const h2 = document.createElement('h2');
      h2.className = 'text-lg font-medium text-neutral-950';
      const rawDayLabel = payload.dayLabels[dayKey] ?? dayKey;
      h2.textContent = rawDayLabel.charAt(0).toUpperCase() + rawDayLabel.slice(1);

      const countSpan = document.createElement('span');
      countSpan.className = 'text-[12.5px] tabular-nums text-neutral-500';
      countSpan.textContent =
        dayArticles.length === 1 ? '1 registro' : `${dayArticles.length} registros`;

      headingWrap.appendChild(h2);
      headingWrap.appendChild(countSpan);

      const grid = document.createElement('div');
      grid.className = 'grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3';
      for (const art of dayArticles) {
        grid.appendChild(buildArticleCard(art));
      }

      section.appendChild(headingWrap);
      section.appendChild(grid);
      fragment.appendChild(section);
    }

    container.appendChild(fragment);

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
    activeCategory = 'all';
    activeSource = 'all';
    activeLanguage = 'all';
    activeDay = 'all';
    activeQuery = '';
    visibleLimit = PAGE_SIZE;
    if (searchInput) searchInput.value = '';
    if (sourceSelect) sourceSelect.value = 'all';
    if (languageSelect) languageSelect.value = 'all';
    if (mobileCategorySelect) mobileCategorySelect.value = 'all';
    if (daySelect) daySelect.value = 'all';
    render();
  }

  kindButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      activeKind = btn.dataset.archiveKind as 'all' | 'revista' | 'noticia';
      visibleLimit = PAGE_SIZE;
      render();
    });
  });

  searchInput?.addEventListener('input', () => {
    activeQuery = searchInput.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  searchInput?.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && activeQuery.length > 0) {
      activeQuery = '';
      searchInput.value = '';
      visibleLimit = PAGE_SIZE;
      render();
    }
  });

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

  clearSearchBtn?.addEventListener('click', () => {
    activeQuery = '';
    visibleLimit = PAGE_SIZE;
    if (searchInput) {
      searchInput.value = '';
      searchInput.focus();
    }
    render();
  });

  sourceSelect?.addEventListener('change', () => {
    activeSource = sourceSelect.value;
    if (activeSource.startsWith('revista:') && activeKind === 'noticia') activeKind = 'all';
    if (activeSource.startsWith('noticia:') && activeKind === 'revista') activeKind = 'all';
    visibleLimit = PAGE_SIZE;
    render();
  });

  mobileCategorySelect?.addEventListener('change', () => {
    activeCategory = mobileCategorySelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  languageSelect?.addEventListener('change', () => {
    activeLanguage = languageSelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  daySelect?.addEventListener('change', () => {
    activeDay = daySelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  desktopCategoryButtons.forEach((button) => {
    button.addEventListener('click', () => {
      activeCategory = button.dataset.archiveCategory || 'all';
      visibleLimit = PAGE_SIZE;
      render();
    });
  });

  loadMoreBtn?.addEventListener('click', () => {
    visibleLimit += PAGE_SIZE;
    render(false);
  });

  resetFiltersBtn?.addEventListener('click', resetAll);
  emptyResetBtn?.addEventListener('click', resetAll);

  window.addEventListener('popstate', () => {
    loadStateFromUrl();
    visibleLimit = PAGE_SIZE;
    render(false);
  });

  loadStateFromUrl();
  render(false);
}
