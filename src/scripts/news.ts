interface CompactNewsItem {
  id: string;
  url: string;
  title: string;
  summary: string;
  sourceId: string;
  outletId: string;
  sourceName: string;
  favicon: string;
  sourceCountry: string;
  sourceRegion: string;
  sourceContinent: string;
  sourceScope: string;
  mentionedCountries: string[];
  mentionedRegions: string[];
  primaryCategory: string;
  categories: string[];
  publishedAt: string;
  dayKey: string;
  language: string;
  isNew: boolean;
  clusterId: string;
  searchBlob: string;
}

interface NewsPagePayload {
  countryNames: Record<string, string>;
  languageNames: Record<string, string>;
  articles: CompactNewsItem[];
}

const PAGE_SIZE = 40;

const dateTimeFormatter = new Intl.DateTimeFormat('es-MX', {
  timeZone: 'America/Mexico_City',
  day: 'numeric',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

function normalizeText(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '');
}

function formatLocalDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${dateTimeFormatter.format(d)} (CDMX)`;
}

export function initNewsDirectory(): void {
  const dataEl = document.getElementById('news-data') as HTMLScriptElement | null;
  if (!dataEl?.textContent) return;

  let payload: NewsPagePayload;
  try {
    payload = JSON.parse(dataEl.textContent) as NewsPagePayload;
  } catch {
    return;
  }

  const searchInput = document.getElementById('news-search') as HTMLInputElement | null;
  const clearSearchBtn = document.getElementById('news-clear-search') as HTMLButtonElement | null;
  const continentSelect = document.getElementById('news-continent') as HTMLSelectElement | null;
  const countrySelect = document.getElementById('news-country') as HTMLSelectElement | null;
  const outletSelect = document.getElementById('news-outlet') as HTMLSelectElement | null;
  const languageSelect = document.getElementById('news-language') as HTMLSelectElement | null;
  const categorySelect = document.getElementById('news-category') as HTMLSelectElement | null;
  const dateSelect = document.getElementById('news-date') as HTMLSelectElement | null;
  const onlyNewBtn = document.getElementById('news-only-new') as HTMLButtonElement | null;
  const counterEl = document.getElementById('news-counter') as HTMLElement | null;
  const resetBtn = document.getElementById('news-reset') as HTMLButtonElement | null;
  const gridEl = document.getElementById('news-grid') as HTMLElement | null;
  const loadMoreWrap = document.getElementById('news-load-more-wrap') as HTMLElement | null;
  const loadMoreBtn = document.getElementById('news-load-more') as HTMLButtonElement | null;
  const emptyEl = document.getElementById('news-empty') as HTMLElement | null;
  const emptyResetBtn = document.getElementById('news-empty-reset') as HTMLButtonElement | null;

  const viewTabs = Array.from(document.querySelectorAll<HTMLButtonElement>('[data-news-view]'));
  const desktopCatButtons = Array.from(document.querySelectorAll<HTMLButtonElement>('[data-news-desktop-cat]'));
  const desktopContButtons = Array.from(document.querySelectorAll<HTMLButtonElement>('[data-news-desktop-cont]'));

  // Mapa de clústeres para mostrar cobertura relacionada de otros medios
  const clusters = new Map<string, CompactNewsItem[]>();
  for (const item of payload.articles) {
    if (!item.clusterId) continue;
    const list = clusters.get(item.clusterId);
    if (list) list.push(item);
    else clusters.set(item.clusterId, [item]);
  }

  const validViews = new Set(['ultimas', 'guerrero', 'mexico', 'mundo', 'geopolitica']);
  const validOptions = (sel: HTMLSelectElement | null) =>
    new Set(sel ? Array.from(sel.options).map((o) => o.value).filter((v) => v !== 'all') : []);

  const validContinents = validOptions(continentSelect);
  const validCountries = validOptions(countrySelect);
  const validOutlets = validOptions(outletSelect);
  const validLanguages = validOptions(languageSelect);
  const validCategories = validOptions(categorySelect);
  const validDates = validOptions(dateSelect);

  const totalCount = payload.articles.length;
  let activeView = 'ultimas';
  let activeQuery = '';
  let activeContinent = 'all';
  let activeCountry = 'all';
  let activeOutlet = 'all';
  let activeLanguage = 'all';
  let activeCategory = 'all';
  let activeDate = 'all';
  let onlyNew = false;
  let visibleLimit = PAGE_SIZE;

  function loadFromUrl(): void {
    const p = new URLSearchParams(window.location.search);
    const v = p.get('vista');
    activeView = v && validViews.has(v) ? v : 'ultimas';
    activeQuery = p.get('q') ?? '';
    const cont = p.get('continente');
    activeContinent = cont && validContinents.has(cont) ? cont : 'all';
    const pais = p.get('pais');
    activeCountry = pais && validCountries.has(pais) ? pais : 'all';
    const medio = p.get('medio');
    activeOutlet = medio && validOutlets.has(medio) ? medio : 'all';
    const idioma = p.get('idioma');
    activeLanguage = idioma && validLanguages.has(idioma) ? idioma : 'all';
    const cat = p.get('categoria');
    activeCategory = cat && validCategories.has(cat) ? cat : 'all';
    const fecha = p.get('fecha');
    activeDate = fecha && validDates.has(fecha) ? fecha : 'all';
    onlyNew = p.get('nuevas') === '1';

    if (searchInput) searchInput.value = activeQuery;
    if (continentSelect) continentSelect.value = activeContinent;
    if (countrySelect) countrySelect.value = activeCountry;
    if (outletSelect) outletSelect.value = activeOutlet;
    if (languageSelect) languageSelect.value = activeLanguage;
    if (categorySelect) categorySelect.value = activeCategory;
    if (dateSelect) dateSelect.value = activeDate;
  }

  function syncUrl(): void {
    const url = new URL(window.location.href);
    const pairs: Array<[string, string | null]> = [
      ['vista', activeView !== 'ultimas' ? activeView : null],
      ['q', activeQuery.trim() || null],
      ['continente', activeContinent !== 'all' ? activeContinent : null],
      ['pais', activeCountry !== 'all' ? activeCountry : null],
      ['medio', activeOutlet !== 'all' ? activeOutlet : null],
      ['idioma', activeLanguage !== 'all' ? activeLanguage : null],
      ['categoria', activeCategory !== 'all' ? activeCategory : null],
      ['fecha', activeDate !== 'all' ? activeDate : null],
      ['nuevas', onlyNew ? '1' : null],
    ];
    for (const [k, v] of pairs) {
      if (v) url.searchParams.set(k, v);
      else url.searchParams.delete(k);
    }
    const nextHref = `${url.pathname}${url.search}${url.hash}`;
    const currentHref = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (nextHref !== currentHref) {
      window.history.replaceState(null, '', nextHref);
    }
  }

  function matchesFeaturedView(item: CompactNewsItem): boolean {
    if (activeView === 'ultimas') return true;
    if (activeView === 'guerrero') {
      return (
        item.sourceScope === 'local' ||
        item.sourceRegion.toLowerCase().includes('guerrero') ||
        item.sourceRegion.toLowerCase().includes('acapulco') ||
        item.mentionedRegions.includes('Guerrero') ||
        item.mentionedRegions.includes('Acapulco')
      );
    }
    if (activeView === 'mexico') {
      return item.sourceCountry === 'MX' || item.mentionedCountries.includes('MX');
    }
    if (activeView === 'mundo') {
      return item.sourceCountry !== 'MX';
    }
    if (activeView === 'geopolitica') {
      return (
        item.primaryCategory === 'Geopolítica' ||
        item.primaryCategory === 'Guerras y conflictos' ||
        item.categories.includes('Geopolítica') ||
        item.categories.includes('Guerras y conflictos')
      );
    }
    return true;
  }

  function syncControls(): void {
    if (continentSelect) continentSelect.value = activeContinent;
    if (categorySelect) categorySelect.value = activeCategory;
    onlyNewBtn?.setAttribute('aria-pressed', String(onlyNew));

    viewTabs.forEach((tab) => {
      const v = tab.dataset.newsView || 'ultimas';
      const active = v === activeView;
      tab.setAttribute('aria-pressed', String(active));
      if (active) {
        tab.classList.add('bg-neutral-900', 'text-white', 'border-neutral-900');
        tab.classList.remove('bg-white', 'text-neutral-700', 'border-neutral-200');
      } else {
        tab.classList.remove('bg-neutral-900', 'text-white', 'border-neutral-900');
        tab.classList.add('bg-white', 'text-neutral-700', 'border-neutral-200');
      }
    });

    desktopCatButtons.forEach((btn) => {
      const cat = btn.dataset.newsDesktopCat || 'all';
      const active = cat === activeCategory;
      btn.setAttribute('aria-pressed', String(active));
      if (active) {
        btn.classList.add('border-l-2', 'border-neutral-900', 'pl-3', 'font-medium', 'text-neutral-950');
        btn.classList.remove('border-l', 'border-transparent', 'text-neutral-600');
      } else {
        btn.classList.remove('border-l-2', 'border-neutral-900', 'font-medium', 'text-neutral-950');
        btn.classList.add('border-l', 'border-transparent', 'pl-3', 'text-neutral-600');
      }
    });

    desktopContButtons.forEach((btn) => {
      const cont = btn.dataset.newsDesktopCont || 'all';
      const active = cont === activeContinent;
      btn.setAttribute('aria-pressed', String(active));
      if (active) {
        btn.classList.add('border-l-2', 'border-neutral-900', 'pl-3', 'font-medium', 'text-neutral-950');
        btn.classList.remove('border-l', 'border-transparent', 'text-neutral-600');
      } else {
        btn.classList.remove('border-l-2', 'border-neutral-900', 'font-medium', 'text-neutral-950');
        btn.classList.add('border-l', 'border-transparent', 'pl-3', 'text-neutral-600');
      }
    });
  }

  function buildCard(item: CompactNewsItem): HTMLElement {
    const card = document.createElement('article');
    card.className = 'flex flex-col justify-between border border-neutral-200 bg-white p-5 hover:border-neutral-400';

    const top = document.createElement('div');

    // Cabecera: favicon + nombre del medio + origen + indicador "Nueva"
    const headerRow = document.createElement('div');
    headerRow.className = 'flex items-start justify-between gap-2 text-[12.5px]';

    const sourceWrap = document.createElement('div');
    sourceWrap.className = 'flex min-w-0 items-center gap-2';

    const iconBox = document.createElement('span');
    iconBox.className = 'flex h-5 w-5 shrink-0 items-center justify-center overflow-hidden border border-neutral-200 bg-[#fff] text-[10px] font-medium text-[#404040]';
    iconBox.setAttribute('aria-hidden', 'true');
    const initial = item.sourceName.replace(/^[^A-Za-zÁÉÍÓÚÑáéíóúñ0-9]+/, '').charAt(0).toUpperCase() || 'N';
    if (item.favicon) {
      const img = document.createElement('img');
      img.src = item.favicon;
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

    const sourceMeta = document.createElement('div');
    sourceMeta.className = 'min-w-0';

    const nameEl = document.createElement('span');
    nameEl.className = 'font-medium text-neutral-900';
    nameEl.textContent = item.sourceName;

    const originName = payload.countryNames[item.sourceCountry] ?? item.sourceCountry;
    const originParts = item.sourceRegion
      ? [item.sourceRegion, originName]
      : [originName, item.sourceContinent];

    const originEl = document.createElement('span');
    originEl.className = 'ml-1.5 text-neutral-500';
    originEl.textContent = `· ${originParts.filter(Boolean).join(', ')}`;

    sourceMeta.appendChild(nameEl);
    sourceMeta.appendChild(originEl);
    sourceWrap.appendChild(iconBox);
    sourceWrap.appendChild(sourceMeta);

    headerRow.appendChild(sourceWrap);

    if (item.isNew) {
      const newBadge = document.createElement('span');
      newBadge.className = 'shrink-0 border border-red-600 px-1.5 py-0.5 text-[11px] font-medium leading-none text-red-600';
      newBadge.textContent = 'Nueva';
      headerRow.appendChild(newBadge);
    }

    // Título con enlace a la fuente original
    const titleEl = document.createElement('h2');
    titleEl.className = 'mt-3 text-[17px] leading-snug font-medium text-neutral-950';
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
      summaryEl.className = 'mt-2.5 text-[14px] leading-relaxed text-neutral-700';
      summaryEl.textContent = item.summary;
      top.appendChild(summaryEl);
    }

    // Categoría principal, etiquetas secundarias y países/regiones mencionados
    const tagsRow = document.createElement('div');
    tagsRow.className = 'mt-3.5 flex flex-wrap items-center gap-1.5 text-[12px]';

    item.categories.forEach((cat, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className =
        idx === 0
          ? 'cursor-pointer border border-neutral-400 px-2 py-0.5 leading-tight font-medium text-neutral-900 hover:border-neutral-900'
          : 'cursor-pointer border border-neutral-200 px-2 py-0.5 leading-tight text-neutral-600 hover:border-neutral-400 hover:text-neutral-900';
      btn.textContent = cat;
      btn.addEventListener('click', () => {
        activeCategory = activeCategory === cat ? 'all' : cat;
        visibleLimit = PAGE_SIZE;
        render();
      });
      tagsRow.appendChild(btn);
    });

    // Distinguir explícitamente país/región sobre la que trata la noticia
    const distinctMentioned = item.mentionedCountries
      .filter((c) => c !== item.sourceCountry)
      .map((c) => payload.countryNames[c] ?? c);
    const mentionedLabels = [...item.mentionedRegions, ...distinctMentioned].slice(0, 3);
    if (mentionedLabels.length > 0) {
      const aboutEl = document.createElement('span');
      aboutEl.className = 'text-neutral-500';
      aboutEl.textContent = `Sobre: ${mentionedLabels.join(', ')}`;
      tagsRow.appendChild(aboutEl);
    }

    top.appendChild(tagsRow);

    // Cobertura relacionada de otros medios (sin eliminar ninguna perspectiva)
    if (item.clusterId) {
      const peers = (clusters.get(item.clusterId) ?? []).filter((p) => p.id !== item.id);
      if (peers.length > 0) {
        const details = document.createElement('details');
        details.className = 'mt-3 text-[12.5px] text-neutral-600';
        const summary = document.createElement('summary');
        summary.className = 'cursor-pointer select-none text-neutral-700 hover:text-neutral-950';
        summary.textContent =
          peers.length === 1
            ? 'Cobertura relacionada (1 otro medio)'
            : `Cobertura relacionada (${peers.length} otros medios)`;
        details.appendChild(summary);

        const ul = document.createElement('ul');
        ul.className = 'mt-2 space-y-1.5 pl-3 border-l border-neutral-200';
        for (const peer of peers.slice(0, 5)) {
          const li = document.createElement('li');
          const a = document.createElement('a');
          a.href = peer.url;
          a.target = '_blank';
          a.rel = 'noopener noreferrer';
          a.className = 'hover:underline underline-offset-4 decoration-neutral-400 text-neutral-800';
          a.textContent = `${peer.sourceName}: ${peer.title}`;
          li.appendChild(a);
          ul.appendChild(li);
        }
        details.appendChild(ul);
        top.appendChild(details);
      }
    }

    // Pie de tarjeta: fecha/hora localizada, idioma y enlace al artículo original
    const footer = document.createElement('div');
    footer.className = 'mt-4 flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-neutral-500';

    const leftMeta = document.createElement('div');
    leftMeta.className = 'flex flex-wrap items-center gap-x-2 gap-y-0.5';

    const timeEl = document.createElement('time');
    timeEl.dateTime = item.publishedAt;
    timeEl.className = 'tabular-nums';
    timeEl.textContent = formatLocalDate(item.publishedAt);

    const langEl = document.createElement('span');
    langEl.textContent = `· ${payload.languageNames[item.language] ?? item.language}`;

    leftMeta.appendChild(timeEl);
    leftMeta.appendChild(langEl);

    const readLink = document.createElement('a');
    readLink.href = item.url;
    readLink.target = '_blank';
    readLink.rel = 'noopener noreferrer';
    readLink.className = 'inline-flex min-h-[32px] items-center gap-1 text-neutral-900 hover:underline underline-offset-4 decoration-neutral-400';
    readLink.textContent = 'Leer original ↗';

    footer.appendChild(leftMeta);
    footer.appendChild(readLink);

    card.appendChild(top);
    card.appendChild(footer);
    return card;
  }

  function render(shouldSyncUrl = true): void {
    if (!gridEl) return;
    const normalizedQuery = normalizeText(activeQuery);
    const terms = normalizedQuery ? normalizedQuery.split(/\s+/).filter(Boolean) : [];

    const filtered = payload.articles.filter((item) => {
      if (!matchesFeaturedView(item)) return false;
      if (activeContinent !== 'all' && item.sourceContinent !== activeContinent) return false;
      if (
        activeCountry !== 'all' &&
        item.sourceCountry !== activeCountry &&
        !item.mentionedCountries.includes(activeCountry)
      ) {
        return false;
      }
      if (activeOutlet !== 'all' && item.outletId !== activeOutlet) return false;
      if (activeLanguage !== 'all' && item.language !== activeLanguage) return false;
      if (activeCategory !== 'all' && !item.categories.includes(activeCategory)) return false;
      if (activeDate !== 'all' && item.dayKey !== activeDate) return false;
      if (onlyNew && !item.isNew) return false;
      if (terms.length > 0 && !terms.every((t) => item.searchBlob.includes(t))) return false;
      return true;
    });

    const isFiltered =
      activeView !== 'ultimas' ||
      activeContinent !== 'all' ||
      activeCountry !== 'all' ||
      activeOutlet !== 'all' ||
      activeLanguage !== 'all' ||
      activeCategory !== 'all' ||
      activeDate !== 'all' ||
      onlyNew ||
      normalizedQuery.length > 0;

    if (counterEl) {
      if (!isFiltered) {
        counterEl.textContent = `${totalCount} noticias`;
      } else if (filtered.length === 1) {
        counterEl.textContent = `1 noticia de ${totalCount}`;
      } else {
        counterEl.textContent = `${filtered.length} noticias de ${totalCount}`;
      }
    }

    if (clearSearchBtn) clearSearchBtn.hidden = activeQuery.length === 0;
    if (resetBtn) resetBtn.hidden = !isFiltered;
    if (emptyEl) emptyEl.hidden = filtered.length > 0;

    gridEl.innerHTML = '';
    const slice = filtered.slice(0, visibleLimit);
    const frag = document.createDocumentFragment();
    for (const item of slice) {
      frag.appendChild(buildCard(item));
    }
    gridEl.appendChild(frag);

    const remaining = filtered.length - slice.length;
    if (loadMoreWrap && loadMoreBtn) {
      loadMoreWrap.hidden = remaining <= 0;
      if (remaining > 0) {
        const next = Math.min(PAGE_SIZE, remaining);
        loadMoreBtn.textContent = `Cargar ${next} noticias más (${remaining} restantes)`;
      }
    }

    syncControls();
    if (shouldSyncUrl) syncUrl();
  }

  function resetAll(): void {
    activeView = 'ultimas';
    activeQuery = '';
    activeContinent = 'all';
    activeCountry = 'all';
    activeOutlet = 'all';
    activeLanguage = 'all';
    activeCategory = 'all';
    activeDate = 'all';
    onlyNew = false;
    visibleLimit = PAGE_SIZE;

    if (searchInput) searchInput.value = '';
    if (continentSelect) continentSelect.value = 'all';
    if (countrySelect) countrySelect.value = 'all';
    if (outletSelect) outletSelect.value = 'all';
    if (languageSelect) languageSelect.value = 'all';
    if (categorySelect) categorySelect.value = 'all';
    if (dateSelect) dateSelect.value = 'all';
    render();
  }

  viewTabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      activeView = tab.dataset.newsView || 'ultimas';
      visibleLimit = PAGE_SIZE;
      render();
    });
  });

  desktopCatButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      activeCategory = btn.dataset.newsDesktopCat || 'all';
      visibleLimit = PAGE_SIZE;
      render();
    });
  });

  desktopContButtons.forEach((btn) => {
    btn.addEventListener('click', () => {
      activeContinent = btn.dataset.newsDesktopCont || 'all';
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

  continentSelect?.addEventListener('change', () => {
    activeContinent = continentSelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  countrySelect?.addEventListener('change', () => {
    activeCountry = countrySelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  outletSelect?.addEventListener('change', () => {
    activeOutlet = outletSelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  languageSelect?.addEventListener('change', () => {
    activeLanguage = languageSelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  categorySelect?.addEventListener('change', () => {
    activeCategory = categorySelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  dateSelect?.addEventListener('change', () => {
    activeDate = dateSelect.value;
    visibleLimit = PAGE_SIZE;
    render();
  });

  onlyNewBtn?.addEventListener('click', () => {
    onlyNew = !onlyNew;
    visibleLimit = PAGE_SIZE;
    render();
  });

  loadMoreBtn?.addEventListener('click', () => {
    visibleLimit += PAGE_SIZE;
    render(false);
  });

  resetBtn?.addEventListener('click', resetAll);
  emptyResetBtn?.addEventListener('click', resetAll);

  window.addEventListener('popstate', () => {
    loadFromUrl();
    visibleLimit = PAGE_SIZE;
    render(false);
  });

  loadFromUrl();
  render(false);
}
