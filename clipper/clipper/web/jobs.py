"""Tâches de fond de l'interface web : une file, plusieurs ouvriers (`jobs.workers`, 3 par défaut).

Plusieurs clients sont servis en même temps : chaque ouvrier prend la tâche suivante. Une même vidéo
n'est jamais traitée par deux ouvriers à la fois (`pipeline.claim`). Les tâches qui parlent à YouTube
ou au planificateur (`SERIAL`) passent une par une.

Chaque tâche ouvre sa propre connexion SQLite. Les dernières lignes de log sont gardées
en mémoire pour être affichées dans la page.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from ..config import Config
from ..db import DB
from ..log import NIVEAUX, get_logger

log = get_logger("web")


class _MemoryHandler(logging.Handler):
    def __init__(self, size: int = 300):
        super().__init__(level=logging.INFO)
        self.lines: deque[str] = deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        prefix = "" if record.levelno == logging.INFO else NIVEAUX.get(record.levelname, record.levelname) + " · "
        self.lines.append(prefix + self.format(record))


SERIAL = ("tick", "publish", "stats", "youtube-connect")  # jamais deux à la fois (quota, doublons d'envoi)


@dataclass
class Job:
    key: str        # sert à dédoublonner : une même tâche n'est pas mise deux fois en file
    label: str
    fn: Callable[[Config, DB], object]


@dataclass
class JobRunner:
    cfg: Config
    q: "queue.Queue[Job]" = field(default_factory=queue.Queue)
    pending: list[str] = field(default_factory=list)   # en attente + en cours
    running: list[Job] = field(default_factory=list)
    last_error: dict | None = None  # dernier échec d'une tâche, affiché en clair sur l'accueil
    memory: _MemoryHandler = field(default_factory=_MemoryHandler)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _serial: threading.Lock = field(default_factory=threading.Lock)

    @property
    def current(self) -> str | None:
        return self.running[0].label if self.running else None

    def start(self) -> None:
        logging.getLogger("clipper").addHandler(self.memory)
        n = max(1, int(self.cfg.get("jobs.workers", 3) or 1))
        for i in range(n):
            threading.Thread(target=self._loop, daemon=True, name=f"clipper-ouvrier-{i + 1}").start()

    def submit(self, key: str, label: str, fn: Callable[[Config, DB], object]) -> bool:
        with self._lock:
            # Doublon seulement si la même tâche attend encore son tour. Si elle est EN COURS, on la remet
            # en file : un traitement lancé avant l'ajout d'une vidéo ne la voit pas (elle attendait
            # sinon le passage horaire suivant, jusqu'à 1 h : bug du 13/12/2026).
            queued = self.pending.count(key) - sum(1 for j in self.running if j.key == key)
            if queued > 0:
                return False
            self.pending.append(key)
        self.q.put(Job(key, label, fn))
        return True

    def state(self) -> dict:
        with self._lock:
            return {"current": self.current, "running": [j.label for j in self.running],
                    "pending": len(self.pending) - len(self.running),
                    "logs": list(self.memory.lines)[-60:], "error": self.last_error}

    def busy_with(self, key: str) -> bool:
        with self._lock:
            return key in self.pending

    def _run(self, job: Job) -> None:
        if job.key.split(":")[0] in SERIAL:
            with self._serial:
                self._call(job)
        else:
            self._call(job)

    def _call(self, job: Job) -> None:
        db = DB(self.cfg.db_path)
        try:
            job.fn(self.cfg, db)
        finally:
            db.conn.close()

    def _loop(self) -> None:
        while True:
            job = self.q.get()
            with self._lock:
                self.running.append(job)
            try:
                self._run(job)
            except Exception as exc:  # noqa: BLE001 — l'ouvrier ne doit jamais mourir
                log.error("%s : échec (%s)", job.label, exc)
                with self._lock:
                    self.last_error = {"id": time.time(), "label": job.label, "message": str(exc)}
                log.debug("Détail", exc_info=True)
            finally:
                with self._lock:
                    self.running.remove(job)
                    if job.key in self.pending:
                        self.pending.remove(job.key)
