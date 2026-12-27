import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import update_articles as u

END = datetime(2026, 12, 27, 6, tzinfo=u.MEXICO_TZ)
RUN = "2026-12-27T11:00:00-06:00"


def rec(n, day):
    return {
        "id": n,
        "publication_id": "p",
        "title": n,
        "url": f"https://x.org/{n}",
        "published_at": f"2026-12-{day}T10:00:00-06:00",
    }


def test_late_article_is_new_and_old_one_is_not():
    h = u.merge_article_history([], [rec("late", 25), rec("old", 10)], END, RUN)
    found = {r["id"]: r.get("detected_on") for r in h}
    assert found == {"late": "2026-12-27", "old": None}


def test_rerun_is_idempotent_and_known_items_stay_old():
    known = rec("known", 26)
    first = u.merge_article_history([known], [known, rec("a", 26)], END, RUN)
    again = u.merge_article_history(first, [rec("a", 26)], END, RUN)
    assert first == again
    assert [r["id"] for r in again if r.get("detected_on")] == ["a"]


def test_failed_source_gets_no_articles():
    updates = {"p": {"status": "error", "new_articles": [], "new_count": 0}}
    u.apply_edition(updates, u.merge_article_history([], [rec("a", 26)], END, RUN), "2026-12-27")
    assert updates["p"]["new_count"] == 0


def test_normalize_url_removes_tracking():
    assert u.normalize_url("HTTPS://X.org/a/?utm_source=z#f") == "https://x.org/a"
