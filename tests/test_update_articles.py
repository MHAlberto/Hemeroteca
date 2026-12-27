import json
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import update_articles as ua


class TestNormalizeUrl:
    def test_strips_tracking_params_fragment_and_trailing_slash(self):
        url = "HTTPS://Example.COM:443/articles/test-post/?utm_source=rss&fbclid=123&b=2&a=1#comments"
        assert ua.normalize_url(url) == "https://example.com/articles/test-post?a=1&b=2"

    def test_resolves_relative_url_against_base(self):
        assert (
            ua.normalize_url("/essays/demo/", "https://aeon.co")
            == "https://aeon.co/essays/demo"
        )

    def test_preserves_root_slash(self):
        assert ua.normalize_url("https://aeon.co/") == "https://aeon.co/"


class TestParseVerifiableDatetime:
    def test_iso_utc_converts_to_mexico_city(self):
        dt = ua.parse_verifiable_datetime("2026-12-27T12:00:00Z")
        assert dt is not None
        assert dt.tzinfo == ua.MEXICO_TZ
        assert dt.hour == 6
        assert dt.day == 27

    def test_rfc2822_converts_to_mexico_city(self):
        dt = ua.parse_verifiable_datetime("Sun, 27 Dec 2026 14:30:00 +0000")
        assert dt is not None
        assert dt.hour == 8
        assert dt.minute == 30

    def test_date_only_parses_deterministically(self):
        dt = ua.parse_verifiable_datetime("2026-12-26")
        assert dt is not None
        assert dt.year == 2026 and dt.month == 12 and dt.day == 26 and dt.hour == 12

    def test_rejects_incomplete_or_invalid_dates(self):
        assert ua.parse_verifiable_datetime("2026") is None
        assert ua.parse_verifiable_datetime("2026-12") is None
        assert ua.parse_verifiable_datetime("not-a-date") is None
        assert ua.parse_verifiable_datetime("") is None
        assert ua.parse_verifiable_datetime(None) is None


class TestHistoryAndEdition:
    def test_compute_daily_window_for_reference_date(self):
        w_start, w_end = ua.compute_daily_window("2026-12-27")
        assert w_end.tzinfo == ua.MEXICO_TZ
        assert w_end - w_start == timedelta(days=1)
        assert w_start.hour == 6 and w_end.hour == 6

    def test_history_never_deletes_old_records(self):
        end = datetime(2026, 12, 27, 6, tzinfo=ua.MEXICO_TZ)
        run_iso = "2026-12-27T07:00:00-06:00"
        very_old = {
            "id": "ancient1",
            "publication_id": "aeon",
            "title": "Ancient Essay",
            "url": "https://aeon.co/essays/ancient",
            "published_at": "2024-01-15T10:00:00-06:00",
        }
        merged = ua.merge_article_history([very_old], [], end, run_iso)
        assert len(merged) == 1
        assert merged[0]["id"] == "ancient1"
        assert "detected_on" not in merged[0]

    def test_three_day_boundary_for_new_articles(self):
        end = datetime(2026, 12, 27, 6, tzinfo=ua.MEXICO_TZ)
        run_iso = "2026-12-27T06:30:00-06:00"
        within_3d = {
            "id": "within3",
            "publication_id": "aeon",
            "title": "Within 3 days",
            "url": "https://aeon.co/essays/within-3",
            "published_at": "2026-12-24T07:00:00-06:00",
        }
        beyond_3d = {
            "id": "beyond3",
            "publication_id": "aeon",
            "title": "Beyond 3 days",
            "url": "https://aeon.co/essays/beyond-3",
            "published_at": "2026-12-24T05:59:59-06:00",
        }
        merged = ua.merge_article_history([], [within_3d, beyond_3d], end, run_iso)
        by_id = {r["id"]: r.get("detected_on") for r in merged}
        assert by_id == {"within3": "2026-12-27", "beyond3": None}

    def test_corrupted_articles_json_fails_hard(self, tmp_path, monkeypatch):
        bad_articles = tmp_path / "articles.json"
        bad_articles.write_text("{corrupt json", encoding="utf-8")
        pubs = tmp_path / "publications.json"
        pubs.write_text("[]", encoding="utf-8")
        feeds = tmp_path / "feeds.json"
        feeds.write_text("{}", encoding="utf-8")
        updates = tmp_path / "updates.json"

        monkeypatch.setattr(ua, "ARTICLES_PATH", bad_articles)
        monkeypatch.setattr(ua, "PUBLICATIONS_PATH", pubs)
        monkeypatch.setattr(ua, "FEEDS_PATH", feeds)
        monkeypatch.setattr(ua, "UPDATES_PATH", updates)
        monkeypatch.setattr(sys, "argv", ["update_articles.py"])

        with pytest.raises(json.JSONDecodeError):
            ua.main()


class TestSitemapsAndRobots:
    def test_select_recent_child_sitemaps_picks_newest_first(self):
        xml = """
        <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <sitemap><loc>https://example.org/post-sitemap1.xml</loc><lastmod>2023-05-01T00:00:00Z</lastmod></sitemap>
          <sitemap><loc>https://example.org/page-sitemap.xml</loc><lastmod>2026-12-27T00:00:00Z</lastmod></sitemap>
          <sitemap><loc>https://example.org/post-sitemap9.xml</loc><lastmod>2026-12-26T10:00:00Z</lastmod></sitemap>
          <sitemap><loc>https://example.org/post-sitemap8.xml</loc><lastmod>2026-11-01T10:00:00Z</lastmod></sitemap>
          <sitemap><loc>https://example.org/post-sitemap2.xml</loc><lastmod>2024-01-01T00:00:00Z</lastmod></sitemap>
        </sitemapindex>
        """
        root = ET.fromstring(xml)
        selected = ua.select_recent_child_sitemaps(root, limit=2)
        assert selected == [
            "https://example.org/post-sitemap9.xml",
            "https://example.org/post-sitemap8.xml",
        ]

    def test_sitemap_discards_lastmod_without_verified_date_published(self):
        now_mx = datetime(2026, 12, 27, 6, 0, tzinfo=ua.MEXICO_TZ)
        sitemap_xml = f"""
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url>
            <loc>https://example.org/articles/edited-old-post</loc>
            <lastmod>{(now_mx - timedelta(hours=2)).isoformat()}</lastmod>
          </url>
        </urlset>
        """.encode("utf-8")

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = sitemap_xml

        session = MagicMock(spec=requests.Session)
        with (
            patch.object(ua, "http_get_with_retries", return_value=mock_resp),
            patch.object(ua, "fetch_html_article_meta", return_value=("Edited Old Post", None)),
        ):
            items = ua.collect_sitemap(
                session=session,
                pub_id="example",
                feed_cfg={"feed_url": "https://example.org/sitemap.xml"},
                base_url="https://example.org",
                recency_cutoff=now_mx - timedelta(days=3),
                upper_bound=now_mx + timedelta(hours=12),
                robots=None,
            )
        assert items == []

    def test_robots_disallow_raises_and_does_not_bypass_403(self):
        robots = ua.RobotsCache()
        mock_robots_resp = MagicMock()
        mock_robots_resp.status_code = 200
        mock_robots_resp.text = "User-agent: *\nDisallow: /private/\n"

        session = MagicMock(spec=requests.Session)
        session.get.return_value = mock_robots_resp

        assert robots.is_allowed("https://example.org/private/feed.xml", session) is False
        assert robots.is_allowed("https://example.org/public/feed.xml", session) is True

        with pytest.raises(ua.RobotsDisallowedError):
            ua.http_get_with_retries(session, "https://example.org/private/feed.xml", robots=robots)

    def test_http_403_raises_without_spoofing_chrome(self):
        resp_403 = MagicMock()
        resp_403.status_code = 403
        resp_403.raise_for_status.side_effect = requests.HTTPError("403 Forbidden")

        session = MagicMock(spec=requests.Session)
        session.get.return_value = resp_403

        with pytest.raises(requests.HTTPError):
            ua.http_get_with_retries(session, "https://example.org/feed/", robots=None)

        assert session.get.call_count == 1
        sent_ua = session.get.call_args.kwargs["headers"]["User-Agent"]
        assert "HemerotecaBot" in sent_ua
        assert "Chrome" not in sent_ua


class TestValidateOutputs:
    def test_validate_outputs_passes_on_valid_data(self, tmp_path):
        now_mx = datetime(2026, 12, 27, 6, 0, tzinfo=ua.MEXICO_TZ)
        pubs = [{"id": "aeon", "name": "Aeon"}]
        feeds = {"aeon": {"method": "rss", "feed_url": "https://aeon.co/feed.rss"}}
        art_url = "https://aeon.co/essays/valid"
        aid = ua.stable_article_id("aeon", art_url)
        updates = {
            "summary": {
                "updated_at": now_mx.isoformat(),
                "window_start": (now_mx - timedelta(days=1)).isoformat(),
                "window_end": now_mx.isoformat(),
                "timezone": "America/Mexico_City",
                "sources_total": 1,
                "sources_monitored": 1,
                "sources_succeeded": 1,
                "sources_with_new": 1,
                "sources_no_new": 0,
                "sources_error": 0,
                "sources_unsupported": 0,
                "total_new_articles": 1,
            },
            "publications": {
                "aeon": {
                    "id": "aeon",
                    "new_count": 1,
                    "new_articles": [
                        {
                            "id": aid,
                            "title": "Valid Essay",
                            "url": art_url,
                            "published_at": (now_mx - timedelta(hours=5)).isoformat(),
                        }
                    ],
                    "last_success_at": now_mx.isoformat(),
                    "status": "ok_with_new",
                    "method": "rss",
                    "error_message": None,
                }
            },
        }
        articles = {
            "updated_at": now_mx.isoformat(),
            "count": 1,
            "articles": [
                {
                    "id": aid,
                    "publication_id": "aeon",
                    "title": "Valid Essay",
                    "url": art_url,
                    "published_at": (now_mx - timedelta(hours=5)).isoformat(),
                    "detected_on": "2026-12-27",
                }
            ],
        }

        p_pubs = tmp_path / "publications.json"
        p_feeds = tmp_path / "feeds.json"
        p_updates = tmp_path / "updates.json"
        p_articles = tmp_path / "articles.json"
        p_pubs.write_text(json.dumps(pubs), encoding="utf-8")
        p_feeds.write_text(json.dumps(feeds), encoding="utf-8")
        p_updates.write_text(json.dumps(updates), encoding="utf-8")
        p_articles.write_text(json.dumps(articles), encoding="utf-8")

        ua.validate_outputs(p_pubs, p_feeds, p_updates, p_articles)
