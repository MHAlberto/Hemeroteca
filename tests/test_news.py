import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import update_news as un


SAMPLE_SOURCE = {
    "id": "bbc-world",
    "outlet_id": "bbc",
    "name": "BBC News",
    "website": "https://www.bbc.com/news",
    "rss_url": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "country": "GB",
    "continent": "Europa",
    "language": "en",
    "categories": ["Geopolítica", "Noticias generales"],
    "scope": "global",
    "status": "active",
    "enabled": True,
}


class TestUrlAndDates:
    def test_normalize_url_strips_tracking_and_fragments(self):
        url = "HTTPS://WWW.BBC.com:443/news/world-123/?utm_source=rss&at_medium=RSS&a=1#top"
        assert un.normalize_url(url) == "https://www.bbc.com/news/world-123?a=1"

    def test_parse_utc_datetime_handles_rfc2822_and_iso_offsets(self):
        dt1 = un.parse_utc_datetime("Sun, 27 Dec 2026 06:00:00 -0600")
        assert dt1 is not None
        assert un.to_utc_iso(dt1) == "2026-12-27T12:00:00Z"

        dt2 = un.parse_utc_datetime("2026-12-27T15:30:00+02:00")
        assert dt2 is not None
        assert un.to_utc_iso(dt2) == "2026-12-27T13:30:00Z"

        assert un.parse_utc_datetime("invalid") is None
        assert un.parse_utc_datetime("2026") is None


class TestRssAtomParsingAndErrors:
    def test_reads_valid_rss_and_atom_feeds(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>BBC</title>
          <item>
            <title>NATO summit debates sanctions over Ukraine border</title>
            <link>https://www.bbc.com/news/world-1?utm_source=rss</link>
            <description><![CDATA[<p>Diplomats meet in Brussels to review sanctions against Russia.</p>]]></description>
            <pubDate>Sun, 27 Dec 2026 10:00:00 +0000</pubDate>
          </item>
        </channel></rss>"""

        items = un.parse_feed_entries(SAMPLE_SOURCE, rss_xml, now)
        assert len(items) == 1
        art = items[0]
        assert art["normalized_url"] == "https://www.bbc.com/news/world-1"
        assert art["published_at"] == "2026-12-27T10:00:00Z"
        assert art["source_country"] == "GB"
        assert "UA" in art["mentioned_countries"]
        assert "RU" in art["mentioned_countries"]
        assert art["primary_category"] == "Geopolítica"

    def test_reads_atom_feed(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        atom_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <title>Sample Atom</title>
          <entry>
            <title>New artificial intelligence model accelerates climate science</title>
            <link href="https://www.bbc.com/news/ai-climate"/>
            <updated>2026-12-27T09:15:00Z</updated>
            <summary>Researchers train an AI model for climate forecasting.</summary>
          </entry>
        </feed>"""

        items = un.parse_feed_entries(SAMPLE_SOURCE, atom_xml, now)
        assert len(items) == 1
        assert items[0]["primary_category"] == "Inteligencia artificial"
        assert items[0]["published_at"] == "2026-12-27T09:15:00Z"

    def test_empty_feed_returns_empty_list(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        empty_rss = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Empty</title></channel></rss>"""
        assert un.parse_feed_entries(SAMPLE_SOURCE, empty_rss, now) == []

    def test_malformed_feed_raises_value_error(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        with pytest.raises(ValueError):
            un.parse_feed_entries(SAMPLE_SOURCE, b"<<<not valid xml at all>>>", now)

    def test_http_error_does_not_retry_403_and_raises(self):
        resp_403 = MagicMock()
        resp_403.status_code = 403
        resp_403.raise_for_status.side_effect = requests.HTTPError("403 Forbidden")

        session = MagicMock(spec=requests.Session)
        session.get.return_value = resp_403

        with pytest.raises(requests.HTTPError):
            un.fetch_feed_with_retries(session, "https://example.org/rss.xml", robots=None)
        assert session.get.call_count == 1


class TestClassificationAndGeography:
    def test_distinguishes_origin_country_from_mentioned_country_and_local_region(self):
        countries, regions = un.extract_mentioned_places(
            "Huracán golpea Acapulco y autoridades de Guerrero activan refugios",
            "El gobierno de México coordinó apoyo en Chilpancingo.",
        )
        assert "MX" in countries
        assert "Acapulco" in regions
        assert "Guerrero" in regions

    def test_classifies_guerras_migracion_y_derechos_humanos(self):
        p1, _ = un.classify_article("Airstrike hits Gaza amid ceasefire talks", "", [], ["Noticias generales"])
        assert p1 == "Guerras y conflictos"

        p2, _ = un.classify_article("Caravana migrante solicita asilo en la frontera sur", "", [], ["Noticias generales"])
        assert p2 == "Migración"

        p3, _ = un.classify_article("Informe denuncia tortura y desaparición forzada de activistas", "", [], ["Noticias generales"])
        assert p3 == "Derechos humanos"


class TestDeduplicationAndRelatedClustering:
    def test_merge_news_history_deduplicates_and_tracks_new_ids(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
        old_item = {
            "id": "abc1",
            "url": "https://x.org/1",
            "normalized_url": "https://x.org/1",
            "title": "Old story",
            "summary": "",
            "source_id": "bbc-world",
            "outlet_id": "bbc",
            "source_name": "BBC News",
            "source_country": "GB",
            "source_continent": "Europa",
            "source_scope": "global",
            "mentioned_countries": [],
            "mentioned_regions": [],
            "primary_category": "Política",
            "categories": ["Política"],
            "published_at": "2026-12-26T10:00:00Z",
            "detected_at": "2026-12-26T11:00:00Z",
            "last_seen_at": "2026-12-26T11:00:00Z",
            "language": "en",
        }
        new_item = dict(old_item, id="abc2", url="https://x.org/2", normalized_url="https://x.org/2", title="Fresh story", published_at="2026-12-27T11:00:00Z", detected_at="2026-12-27T12:00:00Z")

        merged, new_ids = un.merge_news_history([old_item], [old_item, new_item], now)
        assert len(merged) == 2
        assert new_ids == {"abc2"}
        old_after = next(r for r in merged if r["id"] == "abc1")
        assert old_after["detected_at"] == "2026-12-26T11:00:00Z"
        assert old_after["last_seen_at"] == "2026-12-27T12:00:00Z"

    def test_clusters_related_multi_outlet_stories_without_merging_or_deleting(self):
        articles = [
            {
                "id": "a1",
                "outlet_id": "bbc",
                "title": "Ukraine Russia ceasefire talks resume in Geneva summit",
                "mentioned_countries": ["UA", "RU"],
                "published_at": "2026-12-27T10:00:00Z",
            },
            {
                "id": "a2",
                "outlet_id": "the-guardian",
                "title": "Ukraine Russia ceasefire talks resume at Geneva summit",
                "mentioned_countries": ["UA", "RU"],
                "published_at": "2026-12-27T09:30:00Z",
            },
            {
                "id": "a3",
                "outlet_id": "el-pais",
                "title": "Festival de literatura contemporánea inaugura exposición en Madrid",
                "mentioned_countries": ["ES"],
                "published_at": "2026-12-27T09:00:00Z",
            },
        ]
        clusters = un.annotate_duplicates_and_clusters(articles)
        assert clusters == 1
        assert len(articles) == 3  # Nunca elimina perspectivas de distintos medios
        assert articles[0]["cluster_id"] == articles[1]["cluster_id"]
        assert "cluster_id" not in articles[2]

    def test_flags_same_outlet_title_duplicate(self):
        articles = [
            {
                "id": "s1",
                "outlet_id": "bbc",
                "title": "Federal Reserve holds interest rates steady amid inflation concerns",
                "mentioned_countries": ["US"],
                "published_at": "2026-12-27T10:00:00Z",
            },
            {
                "id": "s2",
                "outlet_id": "bbc",
                "title": "Federal Reserve holds interest rates steady amid inflation",
                "mentioned_countries": ["US"],
                "published_at": "2026-12-27T09:00:00Z",
            },
        ]
        un.annotate_duplicates_and_clusters(articles)
        assert articles[1].get("possible_duplicate_of") == "s1"


class TestValidateNewsOutputs:
    def test_validate_news_outputs_passes_valid_json(self, tmp_path):
        sources = [SAMPLE_SOURCE]
        art = {
            "id": "id1",
            "url": "https://www.bbc.com/news/1",
            "normalized_url": "https://www.bbc.com/news/1",
            "title": "Test news",
            "summary": "Summary",
            "source_id": "bbc-world",
            "outlet_id": "bbc",
            "source_name": "BBC News",
            "source_country": "GB",
            "source_continent": "Europa",
            "source_scope": "global",
            "mentioned_countries": [],
            "mentioned_regions": [],
            "primary_category": "Geopolítica",
            "categories": ["Geopolítica"],
            "published_at": "2026-12-27T10:00:00Z",
            "detected_at": "2026-12-27T12:00:00Z",
            "last_seen_at": "2026-12-27T12:00:00Z",
            "is_new": True,
            "language": "en",
        }
        frontend = {"updated_at": "2026-12-27T12:00:00Z", "count": 1, "new_count": 1, "clusters_count": 0, "articles": [art]}
        history = {"updated_at": "2026-12-27T12:00:00Z", "count": 1, "articles": [art]}
        status = {
            "summary": {
                "updated_at": "2026-12-27T12:00:00Z",
                "sources_total": 1,
                "sources_active": 1,
                "sources_succeeded": 1,
                "sources_failed": 0,
                "sources_inactive": 0,
                "sources_blocked": 0,
                "sources_not_found": 0,
                "sources_pending": 0,
                "total_articles": 1,
                "history_articles": 1,
                "new_articles_count": 1,
                "newly_detected_this_run": 1,
                "clusters_count": 0,
            },
            "sources": {"bbc-world": {"id": "bbc-world", "status": "ok"}},
        }

        p_s = tmp_path / "news-sources.json"
        p_f = tmp_path / "news.json"
        p_h = tmp_path / "news-history.json"
        p_st = tmp_path / "news-status.json"
        p_s.write_text(json.dumps(sources), encoding="utf-8")
        p_f.write_text(json.dumps(frontend), encoding="utf-8")
        p_h.write_text(json.dumps(history), encoding="utf-8")
        p_st.write_text(json.dumps(status), encoding="utf-8")

        un.validate_news_outputs(p_s, p_f, p_h, p_st)
