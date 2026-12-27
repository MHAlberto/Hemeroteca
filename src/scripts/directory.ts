interface ModalArticle {
  id: string;
  title: string;
  url: string;
  published_at: string;
}

interface ModalPublicationData {
  name: string;
  url: string;
  articles: ModalArticle[];
}

function normalizeText(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '');
}

function formatArticleDate(isoDate: string): string {
  const date = new Date(isoDate);
  if (Number.isNaN(date.getTime())) {
    return isoDate;
  }
  return new Intl.DateTimeFormat('es-MX', {
    timeZone: 'America/Mexico_City',
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(date);
}

export function initDirectory(): void {
  const searchInput = document.getElementById('search-input') as HTMLInputElement | null;
  const clearSearchBtn = document.getElementById('clear-search') as HTMLButtonElement | null;
  const mobileCategorySelect = document.getElementById('mobile-category-select') as HTMLSelectElement | null;
  const languageSelect = document.getElementById('language-select') as HTMLSelectElement | null;
  const resultsCounter = document.getElementById('results-counter') as HTMLElement | null;
  const resetFiltersBtn = document.getElementById('reset-filters') as HTMLButtonElement | null;
  const emptyState = document.getElementById('empty-state') as HTMLElement | null;
  const emptyResetBtn = document.getElementById('empty-reset') as HTMLButtonElement | null;

  const dialog = document.getElementById('articles-dialog') as HTMLDialogElement | null;
  const dialogTitle = document.getElementById('articles-dialog-title') as HTMLElement | null;
  const dialogSubtitle = document.getElementById('articles-dialog-subtitle') as HTMLElement | null;
  const dialogList = document.getElementById('articles-dialog-list') as HTMLUListElement | null;
  const dialogCloseBtn = document.getElementById('articles-dialog-close') as HTMLButtonElement | null;
  const dataScript = document.getElementById('daily-articles-data') as HTMLScriptElement | null;

  let articlesByPub: Record<string, ModalPublicationData> = {};
  if (dataScript?.textContent) {
    try {
      articlesByPub = JSON.parse(dataScript.textContent) as Record<string, ModalPublicationData>;
    } catch {
      articlesByPub = {};
    }
  }

  const desktopCategoryButtons = Array.from(
    document.querySelectorAll<HTMLButtonElement>('[data-desktop-category]')
  );
  const categoryPills = Array.from(
    document.querySelectorAll<HTMLButtonElement>('[data-category-pill]')
  );
  const cards = Array.from(
    document.querySelectorAll<HTMLElement>('[data-publication-card]')
  );
  const articleTriggers = Array.from(
    document.querySelectorAll<HTMLButtonElement>('[data-articles-trigger]')
  );

  const validCategories = new Set(
    desktopCategoryButtons
      .map((btn) => btn.dataset.desktopCategory || '')
      .filter((c) => c && c !== 'all')
  );
  const validLanguages = new Set(
    languageSelect
      ? Array.from(languageSelect.options)
          .map((opt) => opt.value)
          .filter((v) => v !== 'all')
      : []
  );

  const totalCount = cards.length;
  let activeCategory = 'all';
  let activeLanguage = 'all';
  let activeQuery = '';
  let onlyNew = false;
  const onlyNewBtn = document.getElementById('only-new') as HTMLButtonElement | null;
  let lastFocusedTrigger: HTMLElement | null = null;

  // Restaurar filtros desde la URL (?categoria=...&idioma=...&q=...&nuevos=1)
  function loadStateFromUrl(): void {
    const params = new URLSearchParams(window.location.search);
    const urlCat = params.get('categoria');
    const urlLang = params.get('idioma');
    const urlQuery = params.get('q');

    activeCategory = urlCat && validCategories.has(urlCat) ? urlCat : 'all';
    activeLanguage = urlLang && validLanguages.has(urlLang) ? urlLang : 'all';
    activeQuery = urlQuery ?? '';
    onlyNew = params.get('nuevos') === '1';

    if (searchInput) searchInput.value = activeQuery;
    if (languageSelect) languageSelect.value = activeLanguage;
    if (mobileCategorySelect) mobileCategorySelect.value = activeCategory;
  }

  function syncUrlWithState(): void {
    const url = new URL(window.location.href);
    if (activeCategory !== 'all') {
      url.searchParams.set('categoria', activeCategory);
    } else {
      url.searchParams.delete('categoria');
    }
    if (activeLanguage !== 'all') {
      url.searchParams.set('idioma', activeLanguage);
    } else {
      url.searchParams.delete('idioma');
    }
    const trimmedQuery = activeQuery.trim();
    if (trimmedQuery) {
      url.searchParams.set('q', trimmedQuery);
    } else {
      url.searchParams.delete('q');
    }
    if (onlyNew) {
      url.searchParams.set('nuevos', '1');
    } else {
      url.searchParams.delete('nuevos');
    }
    const nextHref = `${url.pathname}${url.search}${url.hash}`;
    const currentHref = `${window.location.pathname}${window.location.search}${window.location.hash}`;
    if (nextHref !== currentHref) {
      window.history.replaceState(null, '', nextHref);
    }
  }

  // Respaldo tipográfico si falla algún favicon
  const faviconImages = document.querySelectorAll<HTMLImageElement>('[data-favicon-img]');
  faviconImages.forEach((img) => {
    const replaceWithInitial = () => {
      const parent = img.parentElement;
      if (!parent) return;
      const initial = img.dataset.fallbackInitial || 'H';
      img.remove();
      parent.textContent = initial;
    };

    if (img.complete && img.naturalWidth === 0) {
      replaceWithInitial();
    } else {
      img.addEventListener('error', replaceWithInitial, { once: true });
    }
  });

  function openArticlesDialog(pubId: string, triggerEl?: HTMLElement): void {
    if (!dialog || !dialogTitle || !dialogSubtitle || !dialogList) return;
    const entry = articlesByPub[pubId];
    if (!entry || entry.articles.length === 0) return;

    lastFocusedTrigger = triggerEl ?? null;
    dialogTitle.textContent = entry.name;
    const count = entry.articles.length;
    dialogSubtitle.textContent =
      count === 1
        ? '1 artículo nuevo en la última actualización'
        : `${count} artículos nuevos en la última actualización`;

    dialogList.innerHTML = '';
    dialogList.scrollTop = 0;

    entry.articles.forEach((article) => {
      const li = document.createElement('li');
      li.className = 'border border-neutral-200 bg-white p-4 hover:border-neutral-400';

      const link = document.createElement('a');
      link.href = article.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.className = 'block text-[15px] leading-snug font-medium text-neutral-950 hover:underline underline-offset-4 decoration-neutral-400';
      link.textContent = article.title;

      const meta = document.createElement('div');
      meta.className = 'mt-2 flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-neutral-600';

      const timeEl = document.createElement('time');
      timeEl.dateTime = article.published_at;
      timeEl.textContent = `${formatArticleDate(article.published_at)} (CDMX)`;

      const openLink = document.createElement('a');
      openLink.href = article.url;
      openLink.target = '_blank';
      openLink.rel = 'noopener noreferrer';
      openLink.className = 'text-neutral-900 hover:underline underline-offset-4 decoration-neutral-400';
      openLink.textContent = 'Leer artículo ↗';

      meta.appendChild(timeEl);
      meta.appendChild(openLink);
      li.appendChild(link);
      li.appendChild(meta);
      dialogList.appendChild(li);
    });

    if (typeof dialog.showModal === 'function') {
      dialog.showModal();
    } else {
      dialog.setAttribute('open', '');
    }
  }

  function closeArticlesDialog(): void {
    if (!dialog) return;
    if (typeof dialog.close === 'function' && dialog.open) {
      dialog.close();
    } else {
      dialog.removeAttribute('open');
    }
    lastFocusedTrigger?.focus();
    lastFocusedTrigger = null;
  }

  articleTriggers.forEach((trigger) => {
    trigger.addEventListener('click', (event) => {
      event.stopPropagation();
      const pubId = trigger.dataset.articlesTrigger;
      if (pubId) {
        openArticlesDialog(pubId, trigger);
      }
    });
  });

  dialogCloseBtn?.addEventListener('click', closeArticlesDialog);

  dialog?.addEventListener('cancel', () => {
    lastFocusedTrigger?.focus();
    lastFocusedTrigger = null;
  });

  dialog?.addEventListener('click', (event) => {
    if (event.target === dialog) {
      closeArticlesDialog();
    }
  });

  function syncCategoryControls(): void {
    if (mobileCategorySelect) {
      mobileCategorySelect.value = activeCategory;
    }

    desktopCategoryButtons.forEach((button) => {
      const cat = button.dataset.desktopCategory || 'all';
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

    categoryPills.forEach((pill) => {
      const cat = pill.dataset.categoryPill || '';
      const isSelected = activeCategory !== 'all' && cat === activeCategory;
      pill.setAttribute('aria-pressed', String(isSelected));
      if (isSelected) {
        pill.classList.add('border-neutral-900', 'text-neutral-950', 'font-medium');
        pill.classList.remove('border-neutral-200', 'text-neutral-600');
      } else {
        pill.classList.remove('border-neutral-900', 'text-neutral-950', 'font-medium');
        pill.classList.add('border-neutral-200', 'text-neutral-600');
      }
    });
  }

  function applyFilters(syncUrl = true): void {
    const normalizedQuery = normalizeText(activeQuery);
    const terms = normalizedQuery ? normalizedQuery.split(/\s+/).filter(Boolean) : [];
    let visibleCount = 0;

    cards.forEach((card) => {
      const cardSearch = card.dataset.search || '';
      const cardCategories = (card.dataset.categories || '').split('|');
      const cardLanguage = card.dataset.language || '';

      const matchesCategory = activeCategory === 'all' || cardCategories.includes(activeCategory);
      const matchesLanguage = activeLanguage === 'all' || cardLanguage === activeLanguage;
      const matchesQuery =
        terms.length === 0 || terms.every((term) => cardSearch.includes(term));

      const isVisible =
        matchesCategory &&
        matchesLanguage &&
        matchesQuery &&
        (!onlyNew || Number(card.dataset.newCount) > 0);
      card.hidden = !isVisible;
      if (isVisible) {
        visibleCount += 1;
      }
    });

    const isFiltered =
      activeCategory !== 'all' ||
      activeLanguage !== 'all' ||
      normalizedQuery.length > 0 ||
      onlyNew;
    onlyNewBtn?.setAttribute('aria-pressed', String(onlyNew));

    if (resultsCounter) {
      if (!isFiltered) {
        resultsCounter.textContent = `${totalCount} publicaciones`;
      } else if (visibleCount === 1) {
        resultsCounter.textContent = `1 resultado de ${totalCount} publicaciones`;
      } else {
        resultsCounter.textContent = `${visibleCount} resultados de ${totalCount} publicaciones`;
      }
    }

    if (clearSearchBtn) {
      clearSearchBtn.hidden = activeQuery.length === 0;
    }

    if (resetFiltersBtn) {
      resetFiltersBtn.hidden = !isFiltered;
    }

    if (emptyState) {
      emptyState.hidden = visibleCount > 0;
    }

    syncCategoryControls();
    if (syncUrl) {
      syncUrlWithState();
    }
  }

  function setCategory(category: string): void {
    activeCategory = category;
    applyFilters();
  }

  function resetAll(): void {
    activeCategory = 'all';
    activeLanguage = 'all';
    activeQuery = '';
    onlyNew = false;
    if (searchInput) searchInput.value = '';
    if (languageSelect) languageSelect.value = 'all';
    if (mobileCategorySelect) mobileCategorySelect.value = 'all';
    applyFilters();
  }

  searchInput?.addEventListener('input', () => {
    activeQuery = searchInput.value;
    applyFilters();
  });

  searchInput?.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && activeQuery.length > 0) {
      activeQuery = '';
      searchInput.value = '';
      applyFilters();
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) return;
    if (dialog?.open) return;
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
    if (searchInput) {
      searchInput.value = '';
      searchInput.focus();
    }
    applyFilters();
  });

  mobileCategorySelect?.addEventListener('change', () => {
    setCategory(mobileCategorySelect.value);
  });

  languageSelect?.addEventListener('change', () => {
    activeLanguage = languageSelect.value;
    applyFilters();
  });

  desktopCategoryButtons.forEach((button) => {
    button.addEventListener('click', () => {
      const cat = button.dataset.desktopCategory || 'all';
      setCategory(cat);
    });
  });

  categoryPills.forEach((pill) => {
    pill.addEventListener('click', () => {
      const cat = pill.dataset.categoryPill;
      if (!cat) return;
      setCategory(activeCategory === cat ? 'all' : cat);
      if (window.innerWidth < 1024) {
        window.scrollTo({ top: 0, behavior: 'auto' });
      }
    });
  });

  resetFiltersBtn?.addEventListener('click', resetAll);
  emptyResetBtn?.addEventListener('click', resetAll);
  onlyNewBtn?.addEventListener('click', () => {
    onlyNew = !onlyNew;
    applyFilters();
  });

  window.addEventListener('popstate', () => {
    loadStateFromUrl();
    applyFilters(false);
  });

  loadStateFromUrl();
  applyFilters(false);
}
