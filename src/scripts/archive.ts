interface ArchivePubMeta {
  name: string;
  url: string;
  favicon: string;
  categories: string[];
  language: string;
}

interface ArchiveEntry {
  id: string;
  pubId: string;
  title: string;
  url: string;
  publishedAt: string;
  dayKey: string;
  timeLabel: string;
  searchBlob: string;
}

interface ArchivePayload {
  baseUrl: string;
  publications: Record<string, ArchivePubMeta>;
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

  const searchInput = document.getElementById('archive-search') as HTMLInputElement | null;
  const clearSearchBtn = document.getElementById('archive-clear-search') as HTMLButtonElement | null;
  const mobileCategorySelect = document.getElementById('archive-mobile-category') as HTMLSelectElement | null;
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
  const validLanguages = new Set(
    languageSelect
      ? Array.from(languageSelect.options)
          .map((opt) => opt.value)
          .filter((v) => v !== 'all')
      : []
  );
  const validDays = new Set(
    daySelect
      ? Array.from(daySelect.options)
          .map((opt) => opt.value)
          .filter((v) => v !== 'all')
      : []
  );

  const totalCount = payload.articles.length;
  let activeCategory = 'all';
  let activeLanguage = 'all';
  let activeDay = 'all';
  let activeQuery = '';
  let visibleLimit = PAGE_SIZE;

  function loadStateFromUrl(): void {
    const params = new URLSearchParams(window.location.search);
    const urlCat = params.get('categoria');
    const urlLang = params.get('idioma');
    const urlDay = params.get('dia');
    const urlQuery = params.get('q');

    activeCategory = urlCat && validCategories.has(urlCat) ? urlCat : 'all';
    activeLanguage = urlLang && validLanguages.has(urlLang) ? urlLang : 'all';
    activeDay = urlDay && validDays.has(urlDay) ? urlDay : 'all';
    activeQuery = urlQuery ?? '';

    if (searchInput) searchInput.value = activeQuery;
    if (languageSelect) languageSelect.value = activeLanguage;
    if (mobileCategorySelect) mobileCategorySelect.value = activeCategory;
    if (daySelect) daySelect.value = activeDay;
  }

  function syncUrlWithState(): void {
    const url = new URL(window.location.href);
    if (activeCategory !== 'all') url.searchParams.set('categoria', activeCategory);
    else url.searchParams.delete('categoria');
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

  function syncCategoryControls(): void {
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
    const pub = payload.publications[art.pubId];
    const pubName = pub?.name ?? art.pubId;
    const pubLang = pub?.language ?? '';
    const pubCats = pub?.categories ?? [];
    const faviconSrc = pub?.favicon ?? '';
    const initial = pubName.replace(/^[^A-Za-zÁÉÍÓÚÑáéíóúñ0-9]+/, '').charAt(0).toUpperCase() || 'H';

    const card = document.createElement('article');
    card.className = 'flex flex-col justify-between border border-neutral-200 bg-white p-4 sm:p-5 hover:border-neutral-400';

    const top = document.createElement('div');

    // Cabecera: favicon + publicación + hora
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
    pubLabel.textContent = pubName;

    pubWrap.appendChild(iconBox);
    pubWrap.appendChild(pubLabel);

    const timeEl = document.createElement('time');
    timeEl.dateTime = art.publishedAt;
    timeEl.className = 'shrink-0 tabular-nums text-neutral-500';
    timeEl.textContent = art.timeLabel;

    headerRow.appendChild(pubWrap);
    headerRow.appendChild(timeEl);

    // Título con enlace directo al artículo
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

    // Pie: categorías + idioma + enlace
    const footerRow = document.createElement('div');
    footerRow.className = 'mt-4 flex flex-wrap items-center justify-between gap-2 text-[12px] text-neutral-500';

    const metaLeft = document.createElement('span');
    metaLeft.className = 'truncate max-w-[70%]';
    const catPreview = pubCats.slice(0, 2).join(', ');
    metaLeft.textContent = [catPreview, pubLang].filter(Boolean).join(' · ');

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
      const pub = payload.publications[art.pubId];
      const matchesCategory =
        activeCategory === 'all' || (pub?.categories.includes(activeCategory) ?? false);
      const matchesLanguage =
        activeLanguage === 'all' || (pub?.language === activeLanguage);
      const matchesDay = activeDay === 'all' || art.dayKey === activeDay;
      const matchesQuery =
        terms.length === 0 || terms.every((t) => art.searchBlob.includes(t));
      return matchesCategory && matchesLanguage && matchesDay && matchesQuery;
    });

    const isFiltered =
      activeCategory !== 'all' ||
      activeLanguage !== 'all' ||
      activeDay !== 'all' ||
      normalizedQuery.length > 0;

    if (resultsCounter) {
      if (!isFiltered) {
        resultsCounter.textContent = `${totalCount} artículos en archivo`;
      } else if (filtered.length === 1) {
        resultsCounter.textContent = `1 artículo de ${totalCount} archivados`;
      } else {
        resultsCounter.textContent = `${filtered.length} artículos de ${totalCount} archivados`;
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
        dayArticles.length === 1 ? '1 artículo' : `${dayArticles.length} artículos`;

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
        loadMoreBtn.textContent = `Mostrar ${nextBatch} artículos más (${remaining} restantes)`;
      }
    }

    syncCategoryControls();
    if (syncUrl) syncUrlWithState();
  }

  function resetAll(): void {
    activeCategory = 'all';
    activeLanguage = 'all';
    activeDay = 'all';
    activeQuery = '';
    visibleLimit = PAGE_SIZE;
    if (searchInput) searchInput.value = '';
    if (languageSelect) languageSelect.value = 'all';
    if (mobileCategorySelect) mobileCategorySelect.value = 'all';
    if (daySelect) daySelect.value = 'all';
    render();
  }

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
