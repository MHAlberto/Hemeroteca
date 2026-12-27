export type AccessType = 'Gratuito' | 'Parcialmente gratuito';

export interface Publication {
  id: string;
  name: string;
  url: string;
  favicon: string;
  description: string;
  categories: string[];
  language: string;
  access: AccessType;
}

export type UpdateStatus = 'ok_with_new' | 'ok_no_new' | 'error' | 'unsupported';

export type CollectionMethod = 'rss' | 'atom' | 'api' | 'sitemap' | 'html' | 'none';

export interface ArticleItem {
  id: string;
  title: string;
  url: string;
  published_at: string;
}

export interface ArchivedArticle extends ArticleItem {
  publication_id: string;
  detected_on?: string;
  detected_at?: string;
  edition_date?: string;
}

export interface ArticlesHistoryPayload {
  updated_at: string;
  retention_days?: number;
  count: number;
  articles: ArchivedArticle[];
}

export interface PublicationUpdate {
  id: string;
  new_count: number;
  new_articles: ArticleItem[];
  last_success_at: string | null;
  status: UpdateStatus;
  method: CollectionMethod;
  error_message?: string | null;
}

export interface UpdatesSummary {
  updated_at: string;
  edition_date?: string;
  detection_mode?: string;
  max_age_days?: number;
  window_start: string;
  window_end: string;
  timezone: string;
  sources_total: number;
  sources_monitored: number;
  sources_succeeded: number;
  sources_with_new: number;
  sources_no_new: number;
  sources_error: number;
  sources_unsupported: number;
  total_new_articles: number;
}

export interface UpdatesPayload {
  summary: UpdatesSummary;
  publications: Record<string, PublicationUpdate>;
}

export const CATEGORIES: readonly string[] = [
  'Historia',
  'Filosofía',
  'Política',
  'Geopolítica',
  'Economía',
  'Sociología',
  'Antropología',
  'Psicología',
  'Neurociencia',
  'Matemáticas',
  'Física',
  'Química',
  'Biología',
  'Astronomía',
  'Tecnología',
  'Inteligencia artificial',
  'Literatura',
  'Arte y cultura',
  'Geografía',
  'Medio ambiente',
  'Arquitectura',
  'Religión y mitología',
  'Derecho',
  'Educación',
  'Multidisciplinario',
] as const;
