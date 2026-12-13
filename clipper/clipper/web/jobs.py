"""Tâches de fond de l'interface web : une file, un seul ouvrier (pas de travaux concurrents).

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


@dataclass
class Job:
    key: str        # sert à dédoublonner : une même tâche n'est pas mise deux fois en file
    label: str
    fn: Callable[[Config, DB], object]


@dataclass
class JobRunner:
    cfg: Config
    q: "queue.Queue[Job]" = field(default_factory=queue.Queue)
    pending: list[str] = field(default_factory=list)
    current: str | None = None
    current_key: str | None = None
    last_error: dict | None = None  # dernier échec d'une tâche, affiché en clair sur l'accueil
    memory: _MemoryHandler = field(default_factory=_MemoryHandler)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self) -> None:
        logging.getLogger("clipper").addHandler(self.memory)
        threading.Thread(target=self._loop, daemon=True, name="clipper-ouvrier").start()

    def submit(self, key: str, label: str, fn: Callable[[Config, DB], object]) -> bool:
        with self._lock:
            # Doublon seulement si la même tâche attend encore son tour. Si elle est EN COURS, on la remet
            # en file : un traitement lancé avant l'ajout d'une vidéo ne la voit pas (elle attendait
            # sinon le passage horaire suivant, jusqu'à 1 h : bug du 13/12/2026).
            queued = self.pending.count(key) - (1 if key == self.current_key else 0)
            if queued > 0:
                return False
            self.pending.append(key)
        self.q.put(Job(key, label, fn))
        return True

    def state(self) -> dict:
        with self._lock:
            return {"current": self.current, "pending": len(self.pending) - (1 if self.current else 0),
                    "logs": list(self.memory.lines)[-60:], "error": self.last_error}

    def busy_with(self, key: str) -> bool:
        with self._lock:
            return key in self.pending

    def _loop(self) -> None:
        while True:
            job = self.q.get()
            with self._lock:
                self.current = job.label
                self.current_key = job.key
            db = DB(self.cfg.db_path)
            try:
                job.fn(self.cfg, db)
            except Exception as exc:  # noqa: BLE001 — l'ouvrier ne doit jamais mourir
                log.error("%s : échec (%s)", job.label, exc)
                with self._lock:
                    self.last_error = {"id": time.time(), "label": job.label, "message": str(exc)}
                log.debug("Détail", exc_info=True)
            finally:
                db.conn.close()
                with self._lock:
                    self.current = None
                    self.current_key = None
                    if job.key in self.pending:
                        self.pending.remove(job.key)
