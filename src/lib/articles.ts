import data from '../data/articles.json';
import publications from '../data/publications.json';
import type { Publication } from '../types/publication';

export interface StoredArticle {
  id: string;
  publication_id: string;
  title: string;
  url: string;
  published_at: string;
  detected_on?: string;
  edition_date?: string;
}

export const articles = data.articles as StoredArticle[];
export const publicationById = new Map<string, Publication>(
  (publications as Publication[]).map((p) => [p.id, p])
);
export const base = import.meta.env.BASE_URL.replace(/\/$/, '');

/** Día en que se detectó; los registros antiguos usan su fecha de publicación. */
export const dayOf = (a: StoredArticle): string =>
  a.detected_on ?? a.edition_date ?? a.published_at.slice(0, 10);

export const formatDay = (day: string): string =>
  new Intl.DateTimeFormat('es-MX', { dateStyle: 'full', timeZone: 'UTC' }).format(
    new Date(`${day}T12:00:00Z`)
  );
