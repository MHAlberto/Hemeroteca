import type { APIRoute } from 'astro';
import publicationsData from '../data/publications.json';
import updatesData from '../data/updates.json';
import articlesData from '../data/articles.json';
import type {
  ArticlesHistoryPayload,
  Publication,
  UpdatesPayload,
} from '../types/publication';

const SITE_URL = 'https://mhalberto.github.io/Hemeroteca/';
const FEED_URL = `${SITE_URL}rss.xml`;
const MAX_RSS_ITEMS = 100;

function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function toRfc2822(isoDate: string): string {
  const d = new Date(isoDate);
  return Number.isNaN(d.getTime()) ? new Date().toUTCString() : d.toUTCString();
}

export const GET: APIRoute = () => {
  const pubsById = new Map<string, Publication>();
  for (const pub of publicationsData as Publication[]) {
    pubsById.set(pub.id, pub);
  }

  const updates = updatesData as UpdatesPayload;
  const history = articlesData as ArticlesHistoryPayload;

  interface FeedEntry {
    id: string;
    publication_id: string;
    title: string;
    url: string;
    published_at: string;
  }

  const seenIds = new Set<string>();
  const collected: FeedEntry[] = [];

  // 1. Priorizar todos los artículos nuevos del último corte diario
  for (const [pubId, upd] of Object.entries(updates.publications ?? {})) {
    if (upd.status !== 'ok_with_new') continue;
    for (const art of upd.new_articles) {
      if (seenIds.has(art.id)) continue;
      seenIds.add(art.id);
      collected.push({
        id: art.id,
        publication_id: pubId,
        title: art.title,
        url: art.url,
        published_at: art.published_at,
      });
    }
  }

  // 2. Completar con los artículos más recientes del historial hasta MAX_RSS_ITEMS
  for (const art of history.articles ?? []) {
    if (collected.length >= MAX_RSS_ITEMS) break;
    if (seenIds.has(art.id)) continue;
    seenIds.add(art.id);
    collected.push({
      id: art.id,
      publication_id: art.publication_id,
      title: art.title,
      url: art.url,
      published_at: art.published_at,
    });
  }

  collected.sort(
    (a, b) => new Date(b.published_at).getTime() - new Date(a.published_at).getTime()
  );

  const itemsXml = collected
    .slice(0, MAX_RSS_ITEMS)
    .map((item) => {
      const pub = pubsById.get(item.publication_id);
      const pubName = pub?.name ?? item.publication_id;
      const pubUrl = pub?.url ?? SITE_URL;
      const lang = pub?.language ?? '';
      const categoriesXml = (pub?.categories ?? [])
        .map((cat) => `      <category>${escapeXml(cat)}</category>`)
        .join('\n');
      const desc = lang
        ? `Publicado en ${pubName} (${lang}).`
        : `Publicado en ${pubName}.`;

      return [
        '    <item>',
        `      <title>${escapeXml(`${item.title} — ${pubName}`)}</title>`,
        `      <link>${escapeXml(item.url)}</link>`,
        `      <guid isPermaLink="false">${escapeXml(`hemeroteca:${item.publication_id}:${item.id}`)}</guid>`,
        `      <pubDate>${escapeXml(toRfc2822(item.published_at))}</pubDate>`,
        `      <description>${escapeXml(desc)}</description>`,
        `      <source url="${escapeXml(pubUrl)}">${escapeXml(pubName)}</source>`,
        categoriesXml,
        '    </item>',
      ]
        .filter(Boolean)
        .join('\n');
    })
    .join('\n');

  const lastBuildDate = toRfc2822(updates.summary?.updated_at ?? new Date().toISOString());

  const xml = `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>Hemeroteca — Artículos recientes</title>
    <link>${SITE_URL}</link>
    <description>Una ventana al conocimiento humano. Selección diaria de artículos nuevos de revistas académicas, científicas y culturales abiertas.</description>
    <language>es</language>
    <lastBuildDate>${escapeXml(lastBuildDate)}</lastBuildDate>
    <atom:link href="${FEED_URL}" rel="self" type="application/rss+xml" />
${itemsXml}
  </channel>
</rss>
`;

  return new Response(xml, {
    headers: {
      'Content-Type': 'application/rss+xml; charset=utf-8',
    },
  });
};
