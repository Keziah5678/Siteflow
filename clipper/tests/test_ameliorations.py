"""Styles de sous-titres, aperçu des vidéos, étapes d'avancement, avis clients, page de vente."""

import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from clipper import accounts, cut, ingest, reviews
from clipper.transcript import Word
from clipper.web import app as webapp
from tests.test_saas import activate

WORDS = [Word("Salut", 0.2, 0.6, 0), Word("tout", 0.7, 1.0, 0), Word("beau", 1.0, 1.2, 0), Word("monde.", 1.2, 1.8, 0)]


def test_styles_de_sous_titres(tmp_path):
    groups = cut.caption_groups(WORDS, 0.0, 2.5, with_words=True)
    assert [g[2] for g in groups] == ["Salut tout beau", "monde."] and len(groups[0][3]) == 3
    kara = cut.write_ass(groups, tmp_path / "k.ass", "karaoke").read_text(encoding="utf-8")
    lines = [l for l in kara.splitlines() if l.startswith("Dialogue")]
    assert len(lines) == 4  # 3 mots surlignés tour à tour + le dernier groupe d'un seul mot
    assert "{\\c&H003DC2FF&}SALUT{\\c&H00FFFFFF&} TOUT BEAU" in lines[0] and "{\\c&H003DC2FF&}TOUT" in lines[1]
    boite = cut.write_ass(cut.caption_groups(WORDS, 0.0, 2.5), tmp_path / "b.ass", "boite").read_text(encoding="utf-8")
    assert ",3,14,0,2," in boite and "\\c" not in boite  # fond encadré, pas de karaoké
    assert cut.caption_style("inconnu") == "classique"


def test_decoupe_karaoke_reelle(cfg, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg absent")
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10",
                    "-f", "lavfi", "-i", "sine=f=300", "-t", "3", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    for style in cut.CAPTION_STYLES:
        out = tmp_path / f"{style}.mp4"
        cut.cut_clip(cfg.for_format("vertical"), src, out, 0.0, 2.5, WORDS, style)
        assert out.stat().st_size > 0


def test_apercu_de_la_video(cfg, db, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg absent")
    src = tmp_path / "ma video.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10",
                    "-f", "lavfi", "-i", "sine=f=300", "-t", "61", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    vid = ingest.register_file(cfg, db, src, "ma video.mp4", fmt="vertical")
    poster = db.video(vid)["poster"]
    assert poster and (cfg.subdir("frames") / poster).stat().st_size > 0
    assert webapp.poster_url(db.video(vid), []) == f"/media/frames/{poster}"


def test_etapes_d_avancement():
    assert [webapp.video_step(s) for s in ("ajoutee", "telechargee", "transcrite", "titree")] == [0, 1, 2, 3]


@pytest.fixture
def site(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, *a: True)
    return webapp.create_app(cfg)


def client_with_clips(site, db, cfg, n):
    accounts.create_user(db, "lea@exemple.fr", "motdepasse1")
    user = activate(db, "lea@exemple.fr")
    db.add_video("ulea-vid", "fichier:x.mp4", None, "Vidéo", 600, user_id=user["id"], fmt="vertical")
    db.update_video("ulea-vid", status="en_revue")
    db.save_candidates("ulea-vid", [{"start": 10 + 100 * i, "end": 60 + 100 * i, "topic": f"S{i}", "score": 90} for i in range(n)])
    for c in db.clips("ulea-vid"):
        p = cfg.subdir("clips") / f"ulea-vid_{c['id']}.mp4"
        p.write_bytes(b"x")
        db.update_clip(c["id"], clip_path=str(p))
    c = TestClient(site, base_url="https://testserver")
    c.post("/login", data={"email": "lea@exemple.fr", "password": "motdepasse1"})
    return c, user


def test_avis_clients(site, cfg, db):
    visitor = TestClient(site, base_url="https://testserver")
    assert "Ils créent avec Clipper" not in visitor.get("/").text  # jamais d'avis inventé
    c, user = client_with_clips(site, db, cfg, 2)
    assert "Vous aimez vos clips" not in c.get("/video/ulea-vid").text  # pas avant 3 clips
    db.save_candidates("ulea-vid", [{"start": 400, "end": 450, "topic": "S9", "score": 80}])
    c2 = db.clips("ulea-vid")[-1]
    db.update_clip(c2["id"], clip_path=str(cfg.subdir("clips") / "x.mp4"))
    assert "Vous aimez vos clips" in c.get("/video/ulea-vid").text
    assert c.post("/api/review", json={"rating": 6, "text": "Super outil vraiment", "name": "Léa"}).status_code == 400
    assert c.post("/api/review", json={"rating": 5, "text": "court", "name": "Léa"}).status_code == 400
    assert c.post("/api/review", json={"rating": 5, "text": "Je gagne des heures de montage chaque semaine !",
                                       "name": "Léa"}).status_code == 200
    assert "Vous aimez vos clips" not in c.get("/video/ulea-vid").text
    assert "Ils créent avec Clipper" not in visitor.get("/").text  # en attente de modération
    rid = reviews.mine(db, user["id"])["id"]
    assert c.post(f"/api/admin/review/{rid}", json={"status": "publie"}).status_code == 403
    admin = TestClient(site, base_url="https://testserver")
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    assert "Je gagne des heures" in admin.get("/resultats").text
    assert admin.post(f"/api/admin/review/{rid}", json={"status": "publie"}).status_code == 200
    page = visitor.get("/").text
    assert "Ils créent avec Clipper" in page and "Je gagne des heures" in page and "Léa" in page
    assert "lea@exemple.fr" not in page


def test_style_choisi_dans_le_compte(site, cfg, db):
    c, user = client_with_clips(site, db, cfg, 1)
    page = c.get("/compte").text
    assert "Style des sous-titres" in page and 'data-caption-style="karaoke"' in page
    assert c.post("/api/account/caption-style", json={"style": "rien"}).status_code == 400
    assert c.post("/api/account/caption-style", json={"style": "karaoke"}).status_code == 200
    assert db.user(user["id"])["caption_style"] == "karaoke"


def test_page_de_vente_animee(site):
    page = TestClient(site, base_url="https://testserver").get("/").text
    assert 'class="phone' in page and "lp-phone-bg" in page and "footer-links" in page
    # style cinéma : héros plein écran, séquence épinglée en trois chapitres, images de scène servies
    assert 'class="lp"' in page and "chain.js" not in page and "Clipper.initCine()" not in page
    assert all(f"scene-{n}" in page for n in ("importer", "publier"))
    assert page.count("/static/demo/clip") >= 6  # 3 vrais clips (vidéo + image d'attente)
    client = TestClient(site, base_url="https://testserver")
    assert client.get("/static/img/scene-ia-m.jpg").status_code == 200


def test_photos_de_la_page_d_accueil(site, cfg):
    import io
    from PIL import Image
    visitor = TestClient(site, base_url="https://testserver")
    assert "/static/img/scene-importer.jpg" in visitor.get("/").text
    admin = TestClient(site, base_url="https://testserver")
    admin.post("/login", data={"email": "admin", "password": "secret-test"})
    assert "Photos de la page d&#39;accueil" in admin.get("/settings").text or "Photos de la page d'accueil" in admin.get("/settings").text
    buf = io.BytesIO()
    Image.new("RGB", (1600, 900), (200, 180, 160)).save(buf, "PNG")
    assert visitor.put("/api/admin/scene/ia", content=buf.getvalue()).status_code in (401, 403)
    assert admin.put("/api/admin/scene/ia", content=b"pas une image").status_code == 400
    assert admin.put("/api/admin/scene/inconnu", content=buf.getvalue()).status_code == 400
    r = admin.put("/api/admin/scene/ia", content=buf.getvalue())
    assert r.status_code == 200 and r.json()["url"].startswith("/scene/ia-m.jpg")
    admin.put("/api/admin/scene/importer", content=buf.getvalue())
    assert "/scene/importer.jpg?v=" in visitor.get("/").text
    phone = visitor.get("/scene/ia-m.jpg")
    assert phone.status_code == 200 and Image.open(io.BytesIO(phone.content)).size[0] < 600  # recadré en vertical
    assert visitor.get("/scene/ia.jpg").status_code == 200
    assert admin.post("/api/admin/scene/ia/delete").status_code == 200
    assert visitor.get("/scene/ia.jpg").status_code == 404
    assert admin.post("/api/admin/scene/importer/delete").status_code == 200
    assert "/static/img/scene-importer.jpg" in visitor.get("/").text
