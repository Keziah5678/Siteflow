"""Mode serveur : mot de passe, réglages depuis l'interface, envoi de fichier, ménage du disque."""

import json
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from clipper import cut, maintenance, youtube
from clipper.config import load_config
from clipper.web import app as webapp
from clipper.web import auth


@pytest.fixture
def server(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_PASSWORD", "secret-test")
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, *a: True)
    return TestClient(webapp.create_app(cfg), base_url="https://testserver")


def login(c):
    return c.post("/login", data={"email": "admin", "password": "secret-test"}, follow_redirects=False)


def test_tout_est_protege_sauf_connexion_et_sante(server):
    assert server.get("/healthz").status_code == 200
    assert server.get("/login").status_code == 200
    r = server.get("/", follow_redirects=False)
    assert r.status_code == 200 and "Tarifs" in r.text and "49 €" in r.text  # page de vente publique
    r = server.get("/compte", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert server.get("/api/state").status_code == 401
    assert server.get("/media/clips/x.mp4", follow_redirects=False).status_code == 303
    assert server.get("/settings", follow_redirects=False).status_code == 303


def test_mauvais_mot_de_passe(server, monkeypatch):
    monkeypatch.setattr(webapp.asyncio, "sleep", lambda s: _noop())
    r = server.post("/login", data={"password": "faux"}, follow_redirects=False)
    assert r.headers["location"] == "/login?e=1"
    assert server.get("/api/state").status_code == 401


async def _noop():
    return None


def test_connexion_ouvre_l_acces(server):
    r = login(server)
    assert r.status_code == 303 and auth.COOKIE in r.cookies
    assert server.get("/api/state").status_code == 200
    assert "Clés des services" in server.get("/settings").text


def test_jeton_signe_et_expiration(tmp_path):
    key = auth.secret_key(tmp_path)
    tok = auth.make_token(key, 7, now=1000)
    assert auth.check_token(key, tok, now=2000) == 7
    assert not auth.check_token(key, tok, now=1000 + auth.DURATION + 1)
    assert not auth.check_token(key, tok.replace(tok[-1], "0" if tok[-1] != "0" else "1"), now=2000)
    assert not auth.check_token(b"autre-cle", tok, now=2000)


def test_reglages_publication_persistants(server, cfg):
    login(server)
    r = server.post("/api/settings/publish", json={"slots": "12:00, 9:30", "auto": False,
                                                    "playlist_id": "https://www.youtube.com/playlist?list=PLabcdefghij123"})
    assert r.status_code == 200
    assert cfg.get("publish.slots") == ["12:00", "09:30"]
    assert cfg.get("publish.playlist_id") == "PLabcdefghij123"
    # Relu au redémarrage depuis data/overrides.yaml
    reloaded = load_config(cfg.root / "config.yaml")
    assert reloaded.get("publish.auto_admin") is False and reloaded.get("publish.slots") == ["12:00", "09:30"]
    assert server.post("/api/settings/publish", json={"slots": "25:00"}).status_code == 400


def test_cles_ecrites_dans_le_disque_persistant(server, cfg, monkeypatch):
    login(server)
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    assert server.post("/api/settings/key", json={"name": "DEEPGRAM_API_KEY", "value": "dg123"}).status_code == 200
    assert "DEEPGRAM_API_KEY=dg123" in (cfg.data_dir / ".env").read_text()
    monkeypatch.delenv("DEEPGRAM_API_KEY")


def test_fichier_google_de_type_web_exige(server, cfg):
    login(server)
    assert server.post("/api/settings/youtube-secret", json={"content": '{"installed": {}}'}).status_code == 400
    ok = {"web": {"client_id": "id", "client_secret": "s", "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                  "token_uri": "https://oauth2.googleapis.com/token"}}
    assert server.post("/api/settings/youtube-secret", json={"content": json.dumps(ok)}).status_code == 200
    assert (cfg.data_dir / "client_secret.json").exists()
    r = server.get("/oauth/start", follow_redirects=False)
    assert r.status_code == 307
    loc = r.headers["location"]
    assert loc.startswith("https://accounts.google.com/o/oauth2/auth")
    assert "redirect_uri=https%3A%2F%2Ftestserver%2Foauth%2Fcallback" in loc
    assert "access_type=offline" in loc
    assert (cfg.data_dir / "oauth_state.json").exists()


def test_connexion_youtube_requise_en_mode_serveur(cfg, monkeypatch):
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    with pytest.raises(Exception, match="Réglages"):
        youtube._credentials(cfg)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg absent")
def test_envoi_direct_d_un_fichier(server, cfg, db, tmp_path):
    login(server)
    src = tmp_path / "Mon épisode.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10",
                    "-f", "lavfi", "-i", "sine", "-t", "61", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    r = server.put("/api/upload", params={"name": src.name}, content=src.read_bytes())
    assert r.status_code == 200, r.text
    vid = r.json()["video_id"]
    row = db.video(vid)
    assert row["status"] == "telechargee" and row["title"] == "Mon épisode"
    assert row["duration"] == pytest.approx(61, abs=0.3)
    court = tmp_path / "court.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=5",
                    "-t", "20", "-c:v", "libx264", "-preset", "ultrafast", str(court)], check=True)
    r = server.put("/api/upload", params={"name": "court.mp4"}, content=court.read_bytes())
    assert r.status_code == 400 and "trop courte" in r.json()["error"]
    assert server.put("/api/upload", params={"name": "x.exe"}, content=b"x").status_code == 400


def test_menage_du_disque(cfg, db, tmp_path):
    src = cfg.subdir("videos") / "source.mkv"
    src.write_bytes(b"x" * 100)
    clip_file = tmp_path / "clip.mp4"
    clip_file.write_bytes(b"y" * 50)
    db.add_video("v", "u", None, "V", 600)
    db.save_candidates("v", [{"start": 0, "end": 150, "topic": "a", "score": 80},
                             {"start": 200, "end": 350, "topic": "b", "score": 70}])
    db.update_video("v", status="en_revue", file_path=str(src))
    a, b = sorted(db.clips("v"), key=lambda c: c["start"])
    for c in (a, b):
        db.update_clip(c["id"], cut_sig=cut.signature(c["start"], c["end"]), clip_path=str(clip_file))
    # Un clip encore à décider : la source est gardée.
    db.update_clip(a["id"], status="valide")
    assert maintenance.cleanup(cfg, db) == 0 and src.exists()
    # Tous décidés : la source part.
    db.update_clip(b["id"], status="rejete")
    assert maintenance.cleanup(cfg, db) == 100 and not src.exists()
    # Clip envoyé : par défaut son fichier est gardé (lecture + téléchargement).
    db.update_clip(a["id"], status="programme", thumb_done=1)
    assert maintenance.cleanup(cfg, db) == 0 and clip_file.exists()
    # Effacé seulement si l'admin le demande.
    cfg.data.setdefault("storage", {})["delete_clip_after_upload"] = True
    assert maintenance.cleanup(cfg, db) == 50 and not clip_file.exists()


def test_menage_disque_plein(cfg, db, monkeypatch):
    """Les clients ne décident jamais leurs clips : leur source part quand même au bout de 48 h ;
    téléchargements interrompus et vidéos en erreur aussi ; ménage d'urgence avant un téléchargement."""
    import os
    import time as _t
    from collections import namedtuple
    old = _t.time() - 72 * 3600
    vids = cfg.subdir("videos")
    def make(name, size):
        p = vids / name
        p.write_bytes(b"x" * size)
        os.utime(p, (old, old))
        return p
    src = make("c.mkv", 100)
    db.add_video("c", "u", None, "C", 600)
    db.save_candidates("c", [{"start": 0, "end": 150, "topic": "a", "score": 80}])
    db.update_video("c", status="en_revue", file_path=str(src))
    part = make("x.mkv.part", 30)
    frag = make("x.f137.mp4", 20)
    bad = make("e.mkv", 40)
    db.add_video("e", "u", None, "E", 600)
    db.update_video("e", status="telechargee", file_path=str(bad), error="Disque plein")
    assert maintenance.cleanup(cfg, db) == 190
    assert not any(p.exists() for p in (src, part, frag, bad))
    assert db.video("e")["status"] == "ajoutee" and db.video("c")["status"] == "en_revue"
    # Urgence : une source récente part si la place manque, sinon le téléchargement est refusé.
    recent = vids / "r.mkv"
    recent.write_bytes(b"x" * 10)
    db.add_video("r", "u", None, "R", 600)
    db.update_video("r", status="en_revue", file_path=str(recent))
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(maintenance.shutil, "disk_usage", lambda p: Usage(1, 1, 0 if recent.exists() else 10**10))
    maintenance.ensure_space(cfg, db, keep_id="autre")
    assert not recent.exists()
    monkeypatch.setattr(maintenance.shutil, "disk_usage", lambda p: Usage(1, 1, 0))
    with pytest.raises(OSError):
        maintenance.ensure_space(cfg, db)


def test_ajustement_refuse_si_source_supprimee(server, cfg, db):
    login(server)
    db.add_video("v", "u", None, "V", 600)
    db.update_video("v", status="en_revue", file_path=str(cfg.data_dir / "absent.mkv"))
    db.save_candidates("v", [{"start": 0, "end": 150, "topic": "a", "score": 80}])
    cid = db.clips("v")[0]["id"]
    r = server.post(f"/api/clip/{cid}/adjust", json={"which": "end", "delta": 1})
    assert r.status_code == 409 and "réimportez" in r.json()["error"]


def test_blocage_youtube_explique_en_clair():
    from clipper import ingest
    err = ingest._friendly(Exception("ERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies"))
    assert "importez le fichier" in str(err).lower()
    autre = ValueError("autre")
    assert ingest._friendly(autre) is autre


def test_dernier_echec_visible(cfg):
    from clipper.web.jobs import JobRunner
    r = JobRunner(cfg)
    r.start()
    def boom(c, d):
        raise RuntimeError("raté")
    r.submit("x", "Lecture de l'URL", boom)
    import time
    for _ in range(50):
        if r.state()["error"]:
            break
        time.sleep(0.05)
    assert r.state()["error"]["message"] == "raté"


def test_page_aide_video(server):
    login(server)
    r = server.get("/aide/recuperer-video")
    assert r.status_code == 200 and "studio.youtube.com" in r.text


def test_liens_de_partage():
    from clipper import ingest
    assert ingest.direct_link("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/view?usp=sharing") == \
        "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOpQrStUvWxYz&export=download&confirm=t"
    assert ingest.direct_link("https://www.dropbox.com/s/abc/v.mp4?dl=0").endswith("dl=1")
    with pytest.raises(ValueError):
        ingest.direct_link("https://www.youtube.com/watch?v=abc")


def test_import_createur_exige_autorisation(server):
    login(server)
    r = server.post("/api/import-link", json={"url": "https://www.dropbox.com/s/a/v.mp4", "creator_name": "Marie"})
    assert r.status_code == 400 and "autorisation" in r.json()["error"]
    ok = server.post("/api/import-link", json={"url": "https://www.dropbox.com/s/a/v.mp4", "creator_name": "Marie",
                                                "authorized": True})
    assert ok.status_code == 200
    assert server.get("/createur").status_code == 200


def test_mention_du_createur():
    from clipper.titles import credit_line
    line = credit_line({"name": "Marie", "channel_url": "https://youtube.com/@marie"})
    assert "Marie" in line and "autorisation" in line and "@marie" in line


class FakeChannel:
    def __init__(self, cfg):
        pass

    def channel_uploads(self, ref):
        return [{"id": "nouvelle001", "title": "Nouvelle", "published_at": "2026-12-09T10:00:00Z"},
                {"id": "ancienne001", "title": "Ancienne", "published_at": "2026-01-01T10:00:00Z"}]


def test_surveillance_de_la_chaine(cfg, db, monkeypatch):
    from clipper import watch
    monkeypatch.setenv("CLIPPER_SERVER", "1")
    cfg.save_override("watch.channel", "https://www.youtube.com/@moi")
    cfg.save_override("watch.since", "2026-12-01T00:00:00Z")
    assert watch.check(cfg, db, FakeChannel) == 1
    row = db.video("nouvelle001")
    assert row["status"] == "attente_fichier" and db.video("ancienne001") is None
    assert watch.check(cfg, db, FakeChannel) == 0  # pas de doublon


def test_fichier_rattache_a_la_video_detectee(cfg, db, tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg absent")
    from clipper import ingest
    db.add_video("nouvelle001", "https://www.youtube.com/watch?v=nouvelle001", "veille", "Ma vidéo", None)
    db.update_video("nouvelle001", status="attente_fichier")
    src = tmp_path / "x.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10",
                    "-f", "lavfi", "-i", "sine", "-t", "2", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", str(src)], check=True)
    vid = ingest.register_file(cfg, db, src, "x.mp4", attach_to="nouvelle001")
    assert vid == "nouvelle001"
    row = db.video(vid)
    assert row["status"] == "telechargee" and row["title"] == "Ma vidéo" and row["url"].startswith("https://")


def test_tache_en_cours_remise_en_file(cfg):
    """Une vidéo ajoutée pendant un traitement n'attend pas le passage horaire : la tâche est remise en file."""
    import threading
    import time as _t
    from clipper.web.jobs import JobRunner
    cfg.data["jobs"] = {"workers": 1}
    runner = JobRunner(cfg)
    started, release, runs = threading.Event(), threading.Event(), []

    def slow(c, d):
        runs.append(1)
        started.set()
        release.wait(5)

    runner.start()
    assert runner.submit("pipeline", "Traitement", slow)
    started.wait(5)
    assert runner.submit("pipeline", "Traitement", slow)       # en cours : remise en file
    assert not runner.submit("pipeline", "Traitement", slow)   # déjà en attente : doublon
    release.set()
    for _ in range(100):
        if len(runs) == 2 and not runner.pending:
            break
        _t.sleep(0.05)
    assert len(runs) == 2 and runner.pending == []



def test_plusieurs_clients_en_meme_temps(cfg, db):
    """Plusieurs ouvriers : deux vidéos de deux clients avancent en même temps, jamais deux fois la même."""
    import threading
    from clipper import pipeline
    from clipper.web.jobs import JobRunner
    cfg.data["jobs"] = {"workers": 3}
    for vid in ("a", "b"):
        db.add_video(vid, "u", None, vid, 600)
    inside, both, seen = set(), threading.Event(), []
    lock = threading.Lock()

    def fake_process(c, d, video_id):
        with lock:
            inside.add(video_id)
            seen.append(video_id)
            if len(inside) == 2:
                both.set()
        both.wait(5)
        d.update_video(video_id, status="en_revue")
        with lock:
            inside.discard(video_id)
        return True

    import pytest as _pt
    mp = _pt.MonkeyPatch()
    mp.setattr(pipeline, "process_video", fake_process)
    try:
        runner = JobRunner(cfg)
        runner.start()
        for vid in ("a", "b", "a"):  # la 3ᵉ est un doublon (a déjà en file ou en cours)
            runner.submit(f"pipeline:{vid}", "Traitement", lambda c, d, v=vid: pipeline.run(c, d, only=v))
        runner.submit("pipeline-tout", "Traitement", lambda c, d: pipeline.run(c, d))  # passe générale
        assert both.wait(5)  # les deux vidéos en même temps
        import time as _t
        for _ in range(100):
            if not runner.pending:
                break
            _t.sleep(0.05)
        assert sorted(seen) == ["a", "b"]  # chacune une seule fois
        # Les tâches YouTube / planificateur restent une par une.
        assert "tick" in __import__("clipper.web.jobs", fromlist=["SERIAL"]).SERIAL
    finally:
        mp.undo()



def test_fichier_temporaire_pas_pris_pour_la_video(cfg):
    from clipper import ingest
    vids = cfg.subdir("videos")
    (vids / "v1.temp.mkv").write_bytes(b"x")
    (vids / "v1.f137.mp4").write_bytes(b"x")
    assert ingest.find_downloaded(cfg, "v1") is None
    (vids / "v1.mkv").write_bytes(b"x")
    assert ingest.find_downloaded(cfg, "v1").name == "v1.mkv"


def test_source_perdue_retelechargee(cfg, db, monkeypatch):
    """13/12/2026 : une vidéo enregistrée avec un fichier inachevé (.temp.mkv) échouait à chaque découpe.
    Seul le fichier est retéléchargé : le statut ne revient pas en arrière (sinon doublons de clips)."""
    from clipper import ingest, pipeline
    vids = cfg.subdir("videos")
    db.add_video("v9", "https://www.youtube.com/watch?v=v9", None, "Vidéo v9", 600)
    db.update_video("v9", status="titree", file_path=str(vids / "v9.temp.mkv"))
    (vids / "v9.f251-3.webm").write_bytes(b"x")  # flux son numéroté : pas une vidéo finie
    assert ingest.find_downloaded(cfg, "v9") is None
    calls, cut_paths = [], []

    def fake_download(c, d, vid):
        calls.append(vid)
        (vids / "v9.mkv").write_bytes(b"x")
        d.update_video(vid, status="telechargee", file_path=str(vids / "v9.mkv"))

    def fake_cut(c, d, vid):
        cut_paths.append(d.video(vid)["file_path"])
        d.update_video(vid, status="erreur_test")

    monkeypatch.setattr(ingest, "download", fake_download)
    monkeypatch.setitem(pipeline.STEPS, "titree", ("découpe", fake_cut))
    pipeline.process_video(cfg, db, "v9")
    assert calls == ["v9"] and cut_paths == [str(vids / "v9.mkv")]


def test_bornes_retirent_les_doublons(cfg, db, deepgram_raw):
    from clipper import bounds
    from tests.conftest import seed_video
    from clipper.transcript import transcribe
    seed_video(cfg, db, "vd", deepgram_raw)
    transcribe(cfg, db, "vd")
    cand = {"start": 10.0, "end": 100.0, "start_sentence": 20, "end_sentence": 55, "topic": "A", "score": 80}
    db.save_candidates("vd", [cand])
    bounds.apply_bounds(cfg, db, "vd")
    db.save_candidates("vd", [dict(cand, start=11.0)])  # sélection refaite : même passage
    bounds.apply_bounds(cfg, db, "vd")
    assert len(db.clips("vd")) == 1


def test_jeton_youtube_expire_affiche_deconnecte(cfg, monkeypatch):
    import pytest
    from google.auth.exceptions import RefreshError
    from google.oauth2.credentials import Credentials
    from clipper import youtube
    from clipper.config import ConfigError
    path = youtube.token_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")

    class Fake:
        valid, expired, refresh_token = False, True, "r"

        def refresh(self, _):
            raise RefreshError("invalid_grant: Token has been expired or revoked.")

    monkeypatch.setattr(Credentials, "from_authorized_user_file", classmethod(lambda cls, *a, **k: Fake()))
    with pytest.raises(ConfigError, match="expirée"):
        youtube._credentials(cfg)
    assert not path.exists()  # l'interface affiche maintenant « non connecté »


def test_sauvegarde_quotidienne_de_la_base(cfg, db):
    from clipper import maintenance
    first = maintenance.backup_db(cfg, db, keep=2)
    assert first and first.exists() and maintenance.backup_db(cfg, db, keep=2) is None  # une par jour
    import sqlite3
    assert sqlite3.connect(str(first)).execute("SELECT count(*) FROM users").fetchone()[0] >= 0
    folder = cfg.subdir("backups")
    for day in ("2020-01-01", "2020-01-02", "2020-01-03"):
        (folder / f"clipper-{day}.db").write_bytes(b"x")
    first.unlink()
    maintenance.backup_db(cfg, db, keep=2)
    assert len(list(folder.glob("clipper-*.db"))) == 2


def test_cle_stripe_refusee_message_clair(monkeypatch):
    import httpx
    import pytest
    from clipper import billing
    monkeypatch.setenv("STRIPE_SECRET_KEY", "mk_faux")

    class R:
        status_code = 401
        text = ""

        def json(self):
            return {"error": {"message": "Invalid API key provided: mk_***"}}
    monkeypatch.setattr(httpx, "request", lambda *a, **k: R())
    with pytest.raises(billing.StripeKeyError) as e:
        billing.stripe_request("GET", "/balance")
    assert "mk_" not in str(e.value) and "indisponible" in str(e.value)


def test_cache_des_fichiers_statiques_et_donnees_structurees(server):
    r = server.get("/static/logo.svg")
    assert r.headers["cache-control"] == "public, max-age=604800"
    assert server.get("/static/style.css").headers["cache-control"] == "public, max-age=3600"


def _vieux(p, heures=3):
    import os
    import time
    t = time.time() - heures * 3600
    os.utime(p, (t, t))
    return p


def test_menage_des_fichiers_orphelins(cfg, db):
    from clipper import maintenance
    db.add_video("abc", "https://www.youtube.com/watch?v=abc", None, "Vidéo", 600)
    videos = cfg.subdir("videos")
    garde = videos / "abc.mp4"
    garde.write_bytes(b"x" * 10)
    _vieux(garde)
    db.update_video("abc", status="en_revue", file_path=str(garde))
    doublon = videos / "abc.webm"
    doublon.write_bytes(b"x")
    _vieux(doublon)
    orphelin = videos / "zzz.mp4"
    orphelin.write_bytes(b"x")
    _vieux(orphelin)
    recent = videos / "yyy.mp4"
    recent.write_bytes(b"x")  # peut-être en cours chez un autre ouvrier
    clip_orphelin = cfg.subdir("clips") / "zzz_9.mp4"
    clip_orphelin.write_bytes(b"x")
    _vieux(clip_orphelin)
    images = cfg.subdir("frames") / "zzz_9"
    images.mkdir()
    (images / "00.jpg").write_bytes(b"x")
    _vieux(images)
    assert maintenance.orphans(cfg, db) > 0
    assert garde.exists() and recent.exists()
    assert not doublon.exists() and not orphelin.exists() and not clip_orphelin.exists() and not images.exists()


def test_videos_en_echec_relancees_toutes_seules(cfg, db):
    from clipper import maintenance
    db.add_video("abc", "https://www.youtube.com/watch?v=abc", None, "Vidéo", 600)
    for _ in range(3):
        db.set_error("abc", "disque plein")
    assert maintenance.revive(cfg, db) == 0  # échec trop récent
    with db.tx() as c:
        c.execute("UPDATE videos SET updated_at='2020-01-01T00:00:00+00:00' WHERE id='abc'")
    assert maintenance.revive(cfg, db) == 1
    v = db.video("abc")
    assert v["attempts"] == 0 and v["auto_retries"] == 1
    with db.tx() as c:
        c.execute("UPDATE videos SET attempts=3, auto_retries=3, updated_at='2020-01-01T00:00:00+00:00'")
    assert maintenance.revive(cfg, db) == 0  # 3 relances au plus


def test_bilan_de_sante_horaire(cfg, db, monkeypatch):
    from clipper import maintenance
    sent = []
    monkeypatch.setattr(maintenance, "_alert", lambda *a: sent.append(a[2]))
    db.add_video("abc", "https://www.youtube.com/watch?v=abc", None, "Vidéo", 600)
    rep = maintenance.health(cfg, db)
    assert rep["stuck_videos"] == [] and maintenance.last_health(cfg)["free_gb"] == rep["free_gb"]
    with db.tx() as c:
        c.execute("UPDATE videos SET updated_at='2020-01-01T00:00:00+00:00'")
    rep = maintenance.health(cfg, db)
    assert rep["stuck_videos"] == ["abc"] and not rep["ok"] and sent == ["bloquees"]


def test_connexion_youtube_par_l_adresse_connue_de_google(server, cfg, monkeypatch):
    """Le site change de domaine : Google revient sur l'ancienne adresse (sans session), la connexion
    aboutit quand même et la personne revient sur le nouveau site."""
    from fastapi.testclient import TestClient
    from clipper.web import app as webapp
    monkeypatch.setenv("CLIPPER_OAUTH_URL", "https://ancienne.exemple")
    monkeypatch.setenv("PUBLIC_URL", "https://www.nouveau.exemple")
    login(server)
    ok = {"web": {"client_id": "id", "client_secret": "s", "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                  "token_uri": "https://oauth2.googleapis.com/token"}}
    server.post("/api/settings/youtube-secret", json={"content": json.dumps(ok)})
    loc = server.get("/oauth/start", follow_redirects=False).headers["location"]
    assert "redirect_uri=https%3A%2F%2Fancienne.exemple%2Foauth%2Fcallback" in loc
    state = json.loads((cfg.data_dir / "oauth_state.json").read_text())["state"]
    seen = {}
    monkeypatch.setattr(webapp.youtube, "finish_web_auth",
                        lambda c, redirect, resp, owner=None: seen.update(redirect=redirect, owner=owner))
    anonyme = TestClient(server.app, base_url="https://testserver")
    r = anonyme.get(f"/oauth/callback?code=x&state={state}", follow_redirects=False)
    assert r.headers["location"] == "https://www.nouveau.exemple/settings?youtube=ok"
    assert seen == {"redirect": "https://ancienne.exemple/oauth/callback", "owner": None}
    r = anonyme.get("/oauth/callback?code=x&state=faux", follow_redirects=False)
    assert r.headers["location"] == "/login"


def test_cle_stripe_verifiee_a_l_enregistrement(server, monkeypatch):
    from clipper import billing
    monkeypatch.setenv("STRIPE_SECRET_KEY", "")  # remise en état après le test
    login(server)
    r = server.post("/api/settings/key", json={"name": "STRIPE_SECRET_KEY", "value": "mk_1Abc"})
    assert r.status_code == 400 and "sk_live_" in r.json()["error"] and "mk_1Abc" not in r.json()["error"]

    class R:
        status_code = 200

        def json(self):
            return {"livemode": True}
    monkeypatch.setattr(billing.httpx, "get", lambda *a, **k: R())
    r = server.post("/api/settings/key", json={"name": "STRIPE_SECRET_KEY", "value": "sk_live_bon"})
    assert r.status_code == 200 and "mode réel" in r.json()["message"]


def test_clip_trop_long_raccourci_sur_demande(cfg, db, deepgram_raw, monkeypatch):
    from fastapi.testclient import TestClient
    from clipper.web import app as webapp
    from tests.conftest import seed_video
    from clipper.transcript import transcribe
    seed_video(cfg, db, "vl", deepgram_raw)
    transcribe(cfg, db, "vl")
    db.save_candidates("vl", [{"start": 0.0, "end": 500.0, "start_sentence": 0, "end_sentence": 110,
                               "topic": "Long", "score": 87}])
    db.update_video("vl", status="en_revue")
    clip = db.clips("vl")[0]
    db.update_clip(clip["id"], status="hors_duree", reject_reason="Trop long : 8 min 20 (maximum 5 min 00)")
    jobs, done = {}, []
    monkeypatch.setattr(webapp.JobRunner, "submit", lambda self, key, label, fn, *a: jobs.update({key: fn}) or True)
    monkeypatch.setattr(webapp.cut, "cut_one", lambda c, d, i: done.append("cut"))
    monkeypatch.setattr(webapp.thumbs, "render_thumb", lambda c, d, i: done.append("thumb"))
    monkeypatch.setattr(webapp.titles, "make_titles",
                        lambda c, d, v: d.update_video(v, status="titree") or done.append("titres"))
    c = TestClient(webapp.create_app(cfg))
    r = c.post(f"/api/clip/{clip['id']}/shorten")
    assert r.status_code == 200
    got = db.clip(clip["id"])
    assert got["status"] == "candidat" and got["end"] - got["start"] <= 301 and got["reject_reason"] is None
    jobs[f"recut:{clip['id']}"](cfg, db)
    assert done == ["titres", "cut", "thumb"] and db.video("vl")["status"] == "en_revue"
    assert c.post(f"/api/clip/{clip['id']}/shorten").status_code == 409  # déjà gardé


def test_clip_rejete_libere_la_place(cfg, db):
    from clipper import maintenance
    db.add_video("vr", "https://www.youtube.com/watch?v=vr", None, "Vidéo", 600)
    db.save_candidates("vr", [{"start": 10.0, "end": 60.0, "topic": "A", "score": 70}])
    clip = db.clips("vr")[0]
    f = cfg.subdir("clips") / f"vr_{clip['id']}.mp4"
    f.write_bytes(b"x" * 100)
    db.update_clip(clip["id"], status="rejete", clip_path=str(f))
    maintenance.cleanup(cfg, db)
    assert f.exists()  # rejeté aujourd'hui : gardé
    with db.tx() as c:
        c.execute("UPDATE clips SET updated_at='2020-01-01T00:00:00+00:00'")
    maintenance.cleanup(cfg, db)
    assert not f.exists() and db.clip(clip["id"])["clip_path"] is None


from tests.test_saas import site  # noqa: E402,F401  (fixture)


def test_clips_effaces_apres_deux_jours_sauf_pro(cfg, db, site):
    import os
    import time
    from clipper import maintenance
    from tests.test_saas import activate, client, signup
    c = client(site)
    signup(c, "essentiel@exemple.fr")
    ess = activate(db, "essentiel@exemple.fr", plan="essentiel")
    c2 = client(site)
    signup(c2, "pro@exemple.fr")
    pro = activate(db, "pro@exemple.fr", plan="pro")
    files = {}
    for user, vid in ((ess, "ve"), (pro, "vp")):
        db.add_video(vid, "u", None, "Vidéo", 600)
        db.update_video(vid, user_id=user["id"], status="en_revue")
        db.save_candidates(vid, [{"start": 10.0, "end": 60.0, "topic": "A", "score": 70}])
        clip = db.clips(vid)[0]
        f = cfg.subdir("clips") / f"{vid}_{clip['id']}.mp4"
        f.write_bytes(b"x" * 100)
        old = time.time() - 50 * 3600
        os.utime(f, (old, old))
        db.update_clip(clip["id"], clip_path=str(f))
        files[vid] = (f, clip["id"])
    maintenance.cleanup(cfg, db)
    f, cid = files["ve"]
    assert not f.exists() and db.clip(cid)["expired"] == 1
    assert files["vp"][0].exists()  # offre Pro : gardé
    page = c.get("/video/ve").text
    assert "expiré" in page


def test_recompression_des_clips_gardes(cfg, db):
    import os
    import subprocess
    import time
    from clipper import maintenance
    db.add_video("vc", "u", None, "Vidéo", 600)
    db.save_candidates("vc", [{"start": 10.0, "end": 60.0, "topic": "A", "score": 70}])
    clip = db.clips("vc")[0]
    f = cfg.subdir("clips") / f"vc_{clip['id']}.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "3", "-c:v", "libx264", "-crf", "4",
                    "-c:a", "aac", "-b:a", "256k", "-pix_fmt", "yuv420p", str(f)], check=True)
    old = time.time() - 30 * 3600
    os.utime(f, (old, old))
    db.update_clip(clip["id"], clip_path=str(f))
    before = f.stat().st_size
    assert maintenance.compact(cfg, db) > 0
    assert f.stat().st_size < before and abs(f.stat().st_mtime - old) < 2  # date gardée (durée de vie)
    assert db.clip(clip["id"])["compact"] == 1
    assert maintenance.compact(cfg, db) == 0  # une seule fois
