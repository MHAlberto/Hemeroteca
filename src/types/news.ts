export type NewsScope = 'local' | 'national' | 'regional' | 'global';

export type NewsSourceStatus = 'active' | 'inactive' | 'blocked' | 'not_found' | 'pending';

export interface NewsSource {
  id: string;
  outlet_id: string;
  name: string;
  channel_label?: string | null;
  website: string;
  rss_url: string | null;
  favicon?: string | null;
  country: string;
  region?: string | null;
  continent: string;
  subregion?: string | null;
  language: string;
  categories: string[];
  scope: NewsScope;
  status: NewsSourceStatus;
  enabled: boolean;
  feed_format?: string | null;
  latest_entry_at?: string | null;
  status_note?: string;
}

export interface NewsArticle {
  id: string;
  url: string;
  normalized_url: string;
  title: string;
  summary: string;
  source_id: string;
  outlet_id: string;
  source_name: string;
  source_country: string;
  source_region?: string | null;
  source_continent: string;
  source_subregion?: string | null;
  source_scope: NewsScope;
  mentioned_countries: string[];
  mentioned_regions: string[];
  primary_category: string;
  categories: string[];
  published_at: string;
  detected_at: string;
  last_seen_at: string;
  is_new?: boolean;
  language: string;
  cluster_id?: string;
  possible_duplicate_of?: string;
}

export interface NewsFrontendPayload {
  updated_at: string;
  count: number;
  new_count: number;
  clusters_count: number;
  articles: NewsArticle[];
}

export interface NewsStatusSummary {
  updated_at: string;
  sources_total: number;
  sources_active: number;
  sources_succeeded: number;
  sources_failed: number;
  sources_inactive: number;
  sources_blocked: number;
  sources_not_found: number;
  sources_pending: number;
  total_articles: number;
  history_articles: number;
  new_articles_count: number;
  newly_detected_this_run: number;
  clusters_count: number;
}

export interface NewsStatusPayload {
  summary: NewsStatusSummary;
  sources: Record<
    string,
    {
      id: string;
      outlet_id: string;
      name: string;
      status: 'ok' | 'error';
      http_status?: number | null;
      items_fetched: number;
      last_success_at: string | null;
      last_error: string | null;
    }
  >;
}

export const NEWS_CATEGORIES: readonly string[] = [
  'Política',
  'Geopolítica',
  'Guerras y conflictos',
  'Economía',
  'Sociedad',
  'Derechos humanos',
  'Movimientos sociales',
  'Migración',
  'Ciencia',
  'Tecnología',
  'Inteligencia artificial',
  'Medioambiente',
  'Cultura',
  'Noticias generales',
] as const;

export const NEWS_CONTINENTS: readonly string[] = [
  'América del Norte',
  'América Central',
  'América del Sur',
  'Europa',
  'Asia',
  'África',
  'Oceanía',
  'Global',
] as const;
