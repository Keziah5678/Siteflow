"""Lot 7 du dossier d'améliorations : textes par plateforme, écart entre clips d'une même vidéo,
tableau de suivi des publications, envoi de plusieurs fichiers."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from clipper import posts, publish, titles
from clipper.web import app as webapp


def test_textes_par_plateforme_nettoyes():
    raw = {"tiktok": {"text": "  Il a tout perdu   en une nuit ?  ", "hashtags": ["#Argent", "argent", "crypto", "a b",
                                                                              "bourse", "podcast", "trop"]},
           "youtube": {"text": "x" * 150, "hashtags": []}, "facebook": {"text": "ignoré", "hashtags": []}}
    out = titles.clean_platforms(raw)
    assert out["tiktok"] == {"text": "Il a tout perdu en une nuit ?", "hashtags": ["argent", "crypto", "ab", "bourse", "podcast"]}
    assert len(out["youtube"]["text"]) <= 100 and "facebook" not in out and "instagram" not in out
    assert titles.clean_platforms(None) == {}


def test_schema_des_titres_demande_les_plateformes():
    item = titles.TITLES_SCHEMA["properties"]["clips"]["items"]
    assert "platforms" in item["required"]
    assert set(item["properties"]["platforms"]["required"]) == set(titles.PLATFORMS)


def test_ecart_entre_deux_clips_de_la_meme_video(cfg, db):
    db.add_video("srcvid00001", "https://www.youtube.com/watch?v=srcvid00001", None, "Vidéo", 3600)
    db.save_candidates("srcvid00001", [{"start": 0.0, "end": 60.0, "topic": "A", "score": 80},
                                       {"start": 100.0, "end": 160.0, "topic": "B", "score": 80}])
    a, b = db.clips("srcvid00001")
    first = datetime(2027, 1, 4, 17, 0, tzinfo=timezone.utc)
    db.update_clip(a["id"], status="programme", publish_at=first.isoformat())
    slot = first + timedelta(hours=1)
    moved = publish.spaced_from_source(cfg, db, db.clip(b["id"]), slot, customer=False)
    assert moved >= first + timedelta(hours=20)
    moved_c = publish.spaced_from_source(cfg, db, db.clip(b["id"]), slot, customer=True)
    assert moved_c == first + timedelta(hours=3)
    later = first + timedelta(days=2)
    assert publish.spaced_from_source(cfg, db, db.clip(b["id"]), later, customer=False) == later


def login(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    client = TestClient(webapp.create_app(cfg), base_url="https://testserver")
    client.post("/login", data={"email": "admin", "password": "secret-test"}, follow_redirects=False)
    return client


def test_tableau_de_suivi(cfg, db, monkeypatch):
    client = login(cfg, monkeypatch)
    db.add_video("suivi000001", "https://www.youtube.com/watch?v=suivi000001", None, "Vidéo", 3600)
    db.save_candidates("suivi000001", [{"start": 0.0, "end": 60.0, "topic": "Le sujet", "score": 80}])
    cid = db.clips("suivi000001")[0]["id"]
    assert "Ajouter une publication" in client.get("/suivi").text
    r = client.post("/api/posts", json={"clip_id": cid, "platform": "tiktok", "account": "@moi",
                                        "posted_on": "2026-12-30", "views": "1200", "revenue": "1,50"})
    assert r.status_code == 200, r.text
    client.post("/api/posts", json={"clip_title": "Autre", "platform": "instagram", "posted_on": "2026-12-31",
                                    "views": 300, "url": "https://instagram.com/p/x"})
    assert client.post("/api/posts", json={"platform": "myspace"}).status_code == 400
    assert client.post("/api/posts", json={"platform": "tiktok", "url": "javascript:alert(1)"}).status_code == 400
    admin = db.user_by_email("admin")
    rows = posts.listing(db, admin["id"])
    assert rows[1]["clip_title"] == "Le sujet" and rows[1]["revenue"] == 1.5
    t = posts.totals(rows)
    assert t["views"] == 1500 and t["by_platform"]["TikTok"]["views"] == 1200
    pid = rows[0]["id"]
    assert client.post(f"/api/posts/{pid}", json={"views": "900", "revenue": "2"}).status_code == 200
    assert posts.listing(db, admin["id"])[0]["views"] == 900
    csv_text = client.get("/suivi.csv").text
    assert csv_text.startswith("\ufeffdate;clip;plateforme") and "1,50" in csv_text
    client.post(f"/api/posts/{pid}/delete", json={})
    assert len(posts.listing(db, admin["id"])) == 1
    page = client.get("/suivi").text
    assert "Le sujet" in page and "1 200" in page or "1200" in page


def test_textes_affiches_et_envoi_multiple(cfg, db, monkeypatch):
    client = login(cfg, monkeypatch)
    db.add_video("plat0000001", "https://www.youtube.com/watch?v=plat0000001", None, "Vidéo", 3600)
    db.save_candidates("plat0000001", [{"start": 0.0, "end": 60.0, "topic": "T", "score": 80}])
    db.update_video("plat0000001", status="en_revue")
    cid = db.clips("plat0000001")[0]["id"]
    db.update_clip(cid, platforms_json=json.dumps({"tiktok": {"text": "Regarde ça", "hashtags": ["argent", "bourse"]}}))
    page = client.get("/video/plat0000001").text
    assert "Textes par plateforme" in page and 'data-copy-value="Regarde ça #argent #bourse"' in page
    home = client.get("/").text
    assert 'id="upload-file" type="file" accept="video/*" class="sr-only" multiple' in home
    js = (Path(webapp.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert "Array.from(input.files" in js
