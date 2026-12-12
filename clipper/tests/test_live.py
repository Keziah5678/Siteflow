"""Lives TikTok : enregistrement du direct, puis passage au pipeline."""

import subprocess
import time

from clipper import live


def make_stream(path, seconds=4):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(seconds), "-c:v", "libx264",
                    "-c:a", "aac", "-f", "flv", str(path)], check=True)
    return path


def test_lien_de_live_reconnu():
    assert live.is_live_url("https://www.tiktok.com/@pseudo/live")
    assert live.is_live_url("https://www.tiktok.com/@pseudo.fr/live?enter_from=share")
    assert not live.is_live_url("https://www.tiktok.com/@pseudo/video/123")
    assert not live.is_live_url("https://www.youtube.com/watch?v=abc")


def test_enregistre_le_live_puis_lance_le_pipeline(cfg, db, monkeypatch, tmp_path):
    src = make_stream(tmp_path / "direct.flv")
    monkeypatch.setattr(live, "stream_info", lambda c, url: {
        "stream": str(src), "headers": {}, "title": "Live", "channel": "pseudo", "id": "1"})
    done = []
    vid = live.start(cfg, db, "https://www.tiktok.com/@pseudo/live", None, "vertical", lambda: done.append(1))
    assert db.video(vid)["status"] == live.STATUS and db.video(vid)["title"] == "Live de pseudo"
    for _ in range(150):
        if done:
            break
        time.sleep(0.1)
    v = db.video(vid)
    assert done and v["status"] == "telechargee" and v["file_path"].endswith(".mp4")
    assert 3 <= v["duration"] <= 5 and not (cfg.subdir("videos") / f"{vid}.ts").exists()
    assert not live.stop(vid)  # déjà terminé


def test_live_coupe_par_un_redemarrage_est_repris(cfg, db, tmp_path):
    db.add_video("live-x", "https://www.tiktok.com/@a/live", None, "Live de a", None)
    db.update_video("live-x", status=live.STATUS)
    src = make_stream(tmp_path / "d.flv", 3)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-c", "copy", "-f", "mpegts",
                    str(cfg.subdir("videos") / "live-x.ts")], check=True)
    assert live.recover(cfg, db) == 1
    assert db.video("live-x")["status"] == "telechargee"


def test_live_vide_signale_une_erreur(cfg, db):
    db.add_video("live-y", "https://www.tiktok.com/@b/live", None, "Live de b", None)
    db.update_video("live-y", status=live.STATUS)
    assert live.recover(cfg, db) == 0
    assert "Live interrompu" in db.video("live-y")["error"]


def test_commande_par_le_proxy():
    info = {"stream": "https://pull.example/live.flv", "headers": {"User-Agent": "UA", "Referer": "https://www.tiktok.com/"}}
    from pathlib import Path
    cmd = live._command(info, Path("/tmp/x.ts"), 600, "http://u:p@proxy:8000")
    assert cmd[cmd.index("-http_proxy") + 1] == "http://u:p@proxy:8000"
    assert cmd[cmd.index("-user_agent") + 1] == "UA" and "Referer: https://www.tiktok.com/" in cmd[cmd.index("-headers") + 1]
    assert "-http_proxy" not in live._command(info, Path("/tmp/x.ts"), 600)
