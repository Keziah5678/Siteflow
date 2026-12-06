"""Suivi à 2 et 7 jours et export CSV."""

from datetime import datetime, timedelta, timezone

from clipper import stats

PUB = datetime(2026, 12, 1, 17, 0, tzinfo=timezone.utc)


class FakeYT:
    def __init__(self, analytics_ready: bool):
        self.ready = analytics_ready
        self.queries = []

    def __call__(self, cfg):
        return self

    def analytics_report(self, vid, start, end):
        self.queries.append((vid, start, end))
        return {"views": 420, "avg_view_s": 95.5, "avg_view_pct": 47.2} if self.ready else None

    def views(self, ids):
        return {i: 300 for i in ids}


def seed(db):
    db.add_video("src", "u", None, "Source", 3600)
    db.save_candidates("src", [{"start": 0, "end": 200, "topic": "sujet", "score": 87}])
    cid = db.clips("src")[0]["id"]
    db.update_clip(cid, status="programme", youtube_id="yt1", publish_at=PUB.isoformat(), title="Mon titre")
    return cid


def test_rien_avant_deux_jours(cfg, db):
    seed(db)
    assert stats.update(cfg, db, FakeYT(True), at=PUB + timedelta(days=1)) == 0


def test_releve_j2_puis_j7(cfg, db, tmp_path):
    cid = seed(db)
    yt = FakeYT(True)
    assert stats.update(cfg, db, yt, at=PUB + timedelta(days=2, hours=1)) == 1
    s = db.stat(cid, 2)
    assert (s["views"], s["avg_view_s"], s["title"], s["score"]) == (420, 95.5, "Mon titre", 87)
    assert yt.queries[0] == ("yt1", "2026-12-01", "2026-12-02")
    assert stats.update(cfg, db, yt, at=PUB + timedelta(days=3)) == 0   # J+2 complet : pas refait
    assert stats.update(cfg, db, yt, at=PUB + timedelta(days=7, hours=1)) == 1
    assert db.stat(cid, 7) is not None

    path = stats.export_csv(db, tmp_path / "stats.csv")
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0].startswith("clip_id;video_source;youtube_id;titre;note")
    assert len(lines) == 3 and ";Mon titre;87;" in lines[1]


def test_analytics_en_retard_complete_plus_tard(cfg, db):
    cid = seed(db)
    stats.update(cfg, db, FakeYT(False), at=PUB + timedelta(days=2, hours=1))
    s = db.stat(cid, 2)
    assert s["views"] == 300 and s["avg_view_s"] is None   # vues temps réel en attendant
    stats.update(cfg, db, FakeYT(True), at=PUB + timedelta(days=4))
    assert db.stat(cid, 2)["avg_view_s"] == 95.5
