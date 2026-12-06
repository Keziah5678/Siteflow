"""Quota YouTube, créneaux de publication, file conservée, pas de double upload."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from clipper import publish, quota
from clipper.youtube import QuotaExceeded

PARIS = ZoneInfo("Europe/Paris")
T0 = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)  # lundi 11 h à Paris


class FakeYouTube:
    def __init__(self, fail_upload_at: int | None = None, existing: list | None = None):
        self.uploads: list[dict] = []
        self.thumbs: list[str] = []
        self.playlist: list[str] = []
        self.fail_upload_at = fail_upload_at
        self.existing = existing or []

    def __call__(self, cfg):  # sert de fabrique
        return self

    def upload(self, body, path):
        if self.fail_upload_at is not None and len(self.uploads) + 1 == self.fail_upload_at:
            raise QuotaExceeded("quotaExceeded")
        self.uploads.append(body)
        return f"yt{len(self.uploads)}"

    def set_thumbnail(self, vid, path):
        self.thumbs.append(vid)

    def add_to_playlist(self, playlist, vid):
        self.playlist.append(vid)

    def recent_uploads(self):
        return self.existing


def add_valid_clips(cfg, db, n, tmp_path):
    db.add_video("src", "u", None, "Source", 3600)
    clip_file = tmp_path / "clip.mp4"
    clip_file.write_bytes(b"x")
    thumb = tmp_path / "t.jpg"
    thumb.write_bytes(b"x")
    ids = []
    for i in range(n):
        db.save_candidates("src", [{"start": i * 400.0, "end": i * 400.0 + 150, "topic": f"t{i}", "score": 80}])
    for i, c in enumerate(sorted(db.clips("src"), key=lambda c: c["start"])):
        db.update_clip(c["id"], status="valide", title=f"Titre {i}", description="Desc",
                       tags=["a", "b"], clip_path=str(clip_file), thumb_path=str(thumb),
                       queued_at=f"2026-12-01T00:00:{i:02d}")
        ids.append(c["id"])
    return ids


def test_jour_de_quota_en_heure_du_pacifique():
    assert quota.quota_day(datetime(2026, 12, 6, 7, 59, tzinfo=timezone.utc)) == "2026-12-05"
    assert quota.quota_day(datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)) == "2026-12-06"


def test_uploads_possibles_par_jour(cfg, db):
    assert quota.cost_per_clip(cfg) == 1650             # upload + miniature
    assert quota.uploads_left(cfg, db, T0) == 6
    cfg.data["publish"]["playlist_id"] = "PL123"
    assert quota.cost_per_clip(cfg) == 1700             # + playlist
    assert quota.uploads_left(cfg, db, T0) == 5
    quota.spend(cfg, db, "upload", at=T0)
    assert quota.remaining(cfg, db, T0) == 8400
    assert quota.remaining(cfg, db, T0 + timedelta(days=1)) == 10000  # nouveau jour


def test_creneaux_programmes():
    from clipper.config import Config
    cfg = Config({"publish": {"timezone": "Europe/Paris", "slots": ["18:00", "12:00"],
                              "days": ["mon", "wed"]}}, Path("."))
    s1 = publish.next_slot(cfg, T0)                       # lundi 11 h → lundi 12 h
    assert s1.astimezone(PARIS).strftime("%a %H:%M") == "Mon 12:00"
    s2 = publish.next_slot(cfg, s1)
    assert s2.astimezone(PARIS).strftime("%a %H:%M") == "Mon 18:00"
    s3 = publish.next_slot(cfg, s2)                       # mardi exclu
    assert s3.astimezone(PARIS).strftime("%a %d %H:%M") == "Wed 09 12:00"


def test_publication_limitee_par_le_quota_puis_reprise(cfg, db, tmp_path):
    ids = add_valid_clips(cfg, db, 8, tmp_path)
    yt = FakeYouTube()
    assert publish.publish(cfg, db, yt_factory=yt, at=T0) == 6
    assert len(publish.queue(db)) == 2, "les clips non envoyés restent dans la file"
    for body in yt.uploads:
        assert body["status"]["privacyStatus"] == "private"
        assert "publishAt" in body["status"]
    # Une publication par jour à 18 h (Paris), dans l'ordre de validation.
    dates = [datetime.fromisoformat(db.clip(i)["publish_at"]).astimezone(PARIS) for i in ids[:6]]
    assert [d.strftime("%d %H:%M") for d in dates] == [f"{7 + k:02d} 18:00" for k in range(6)]
    assert len(yt.thumbs) == 6

    # Même jour : plus de quota, rien ne part, rien n'est perdu.
    assert publish.publish(cfg, db, yt_factory=yt, at=T0 + timedelta(hours=1)) == 0
    assert len(publish.queue(db)) == 2
    # Lendemain : la suite de la file part, à la suite des créneaux déjà pris.
    assert publish.publish(cfg, db, yt_factory=yt, at=T0 + timedelta(days=1)) == 2
    last = datetime.fromisoformat(db.clip(ids[7])["publish_at"]).astimezone(PARIS)
    assert last.strftime("%d %H:%M") == "14 18:00"
    assert len(yt.uploads) == 8


def test_quota_refuse_par_youtube_conserve_la_file(cfg, db, tmp_path):
    ids = add_valid_clips(cfg, db, 4, tmp_path)
    yt = FakeYouTube(fail_upload_at=2)
    assert publish.publish(cfg, db, yt_factory=yt, at=T0) == 1
    assert db.clip(ids[1])["status"] == "valide" and db.clip(ids[1])["publish_at"] is None
    assert quota.remaining(cfg, db, T0) == 0
    assert len(publish.queue(db)) == 3


def test_jamais_deux_uploads_du_meme_clip(cfg, db, tmp_path):
    ids = add_valid_clips(cfg, db, 2, tmp_path)
    yt = FakeYouTube()
    publish.publish(cfg, db, yt_factory=yt, at=T0)
    publish.publish(cfg, db, yt_factory=yt, at=T0 + timedelta(days=1))
    assert len(yt.uploads) == 2
    assert {db.clip(i)["status"] for i in ids} == {"programme"}


def test_upload_interrompu_retrouve_sur_youtube(cfg, db, tmp_path):
    ids = add_valid_clips(cfg, db, 2, tmp_path)
    # Crash pendant l'envoi du premier clip : YouTube l'a pourtant bien reçu.
    db.update_clip(ids[0], status="upload_en_cours", publish_at="2026-12-07T17:00:00+00:00")
    yt = FakeYouTube(existing=[{"id": "deja_la", "title": "Titre 0"}])
    publish.publish(cfg, db, yt_factory=yt, at=T0)
    assert db.clip(ids[0])["status"] == "programme" and db.clip(ids[0])["youtube_id"] == "deja_la"
    assert [b["snippet"]["title"] for b in yt.uploads] == ["Titre 1"], "pas de doublon sur la chaîne"


def test_upload_interrompu_non_recu_remis_en_file(cfg, db, tmp_path):
    ids = add_valid_clips(cfg, db, 1, tmp_path)
    db.update_clip(ids[0], status="upload_en_cours", publish_at="2026-12-07T17:00:00+00:00")
    yt = FakeYouTube(existing=[])
    publish.publish(cfg, db, yt_factory=yt, at=T0)
    assert db.clip(ids[0])["status"] == "programme"
    assert len(yt.uploads) == 1


def test_corps_de_requete_sans_caracteres_interdits(cfg, db, tmp_path):
    ids = add_valid_clips(cfg, db, 1, tmp_path)
    db.update_clip(ids[0], title="A <b>B</b>", description="x > y")
    body = publish.build_body(cfg, db.clip(ids[0]), T0)
    assert body["snippet"]["title"] == "A bB/b"
    assert body["snippet"]["description"] == "x  y"
    assert body["status"]["publishAt"] == "2026-12-07T10:00:00.000Z"
