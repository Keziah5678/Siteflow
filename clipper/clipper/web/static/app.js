// Clipper — interactions de l'interface locale. Chaque modification est enregistrée aussitôt.
const Clipper = (() => {
  // --- Outils -------------------------------------------------------------------
  async function api(url, body) {
    const res = await fetch(url, {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Erreur ${res.status}`);
    return data;
  }

  let toastTimer;
  function toast(message, isError = false) {
    const el = document.getElementById("toast");
    el.textContent = message;
    el.className = "toast" + (isError ? " error" : "");
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (el.hidden = true), isError ? 5000 : 1800);
  }

  async function safe(fn, okMessage) {
    try {
      const out = await fn();
      if (okMessage) toast(okMessage);
      return out;
    } catch (e) {
      toast(e.message, true);
      return null;
    }
  }

  // Bandeau d'erreur durable (survit au rechargement de la page) : l'échec d'une tâche
  // de fond ne doit pas passer inaperçu sur téléphone.
  function showAlert() {
    const raw = sessionStorage.getItem("clipperAlert");
    if (!raw) return;
    const err = JSON.parse(raw);
    const box = document.getElementById("alert");
    box.querySelector(".alert-text").textContent = `${err.label} : ${err.message}`;
    box.hidden = false;
    box.querySelector("button").onclick = () => { box.hidden = true; sessionStorage.removeItem("clipperAlert"); };
  }
  function rememberError(err) {
    if (!err || String(err.id) === localStorage.getItem("clipperAlertSeen")) return;
    localStorage.setItem("clipperAlertSeen", String(err.id));
    sessionStorage.setItem("clipperAlert", JSON.stringify(err));
    showAlert();
  }

  // --- Page d'accueil -------------------------------------------------------------
  function initIndex() {
    showAlert();
    const form = document.getElementById("add-form");
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const input = document.getElementById("add-url");
      if (await safe(() => api("/api/add", { url: input.value }), "URL ajoutée : traitement lancé")) {
        input.value = "";
        poll();
      }
    });
    // Envoi d'un fichier vidéo (XMLHttpRequest plutôt que fetch : il donne la progression).
    // attach : identifiant d'une vidéo détectée sur la chaîne, qui attendait son fichier.
    function sendFile(input, attach) {
      const file = input.files[0];
      if (!file) return;
      const box = document.getElementById("upload-progress");
      const bar = box.querySelector("div"), label = box.querySelector("span");
      box.hidden = false;
      box.scrollIntoView({ behavior: "smooth", block: "center" });
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", `/api/upload?name=${encodeURIComponent(file.name)}${attach ? `&attach=${encodeURIComponent(attach)}` : ""}`);
      xhr.upload.onprogress = (e) => {
        if (!e.lengthComputable) return;
        const pct = Math.round((100 * e.loaded) / e.total);
        bar.style.width = pct + "%";
        label.textContent = `Envoi : ${pct} % (${(e.loaded / 1e6).toFixed(0)} / ${(e.total / 1e6).toFixed(0)} Mo)`;
      };
      xhr.onload = () => {
        let data = {};
        try { data = JSON.parse(xhr.responseText); } catch (_) {}
        if (xhr.status === 200) { toast("Fichier reçu : traitement lancé"); box.hidden = true; poll(); }
        else toast(data.error || `Erreur ${xhr.status}`, true);
        input.value = "";
      };
      xhr.onerror = () => { toast("Envoi interrompu : vérifiez la connexion et réessayez", true); input.value = ""; };
      xhr.send(file);
    }
    const fileInput = document.getElementById("upload-file");
    if (fileInput) fileInput.addEventListener("change", () => sendFile(fileInput, null));
    document.querySelectorAll("input[data-attach]").forEach((inp) =>
      inp.addEventListener("change", () => sendFile(inp, inp.dataset.attach)));
    document.getElementById("run-btn").onclick = () => safe(() => api("/api/run", {}), "Traitement relancé").then(poll);
    document.getElementById("publish-btn").onclick = () => safe(() => api("/api/publish", {}), "Publication lancée").then(poll);
    document.getElementById("stats-btn").onclick = () => safe(() => api("/api/stats", {}), "Relevé lancé").then(poll);
    document.querySelectorAll("[data-retry]").forEach((b) =>
      (b.onclick = () => safe(() => api(`/api/video/${b.dataset.retry}/retry`, {}), "Nouvel essai lancé").then(poll)));
    poll();
  }

  let polling = false, wasBusy = false, lastStatuses = null;
  async function poll() {
    if (polling) return;
    polling = true;
    try {
      while (true) {
        const st = await api("/api/state");
        const busy = !!st.current;
        const box = document.getElementById("activity");
        box.hidden = !busy && !wasBusy;
        document.getElementById("activity-label").textContent = busy
          ? `${st.current}${st.pending ? ` (+${st.pending} en attente)` : ""}` : "Terminé";
        const logs = document.getElementById("activity-logs");
        logs.textContent = st.logs.join("\n");
        logs.scrollTop = logs.scrollHeight;
        const statuses = JSON.stringify(st.videos);
        // Recharge la page quand une vidéo change d'étape, pour mettre le tableau à jour.
        if (lastStatuses && statuses !== lastStatuses) location.reload();
        lastStatuses = statuses;
        if (!busy) {
          if (wasBusy) rememberError(st.error);
          if (wasBusy) location.reload();
          break;
        }
        wasBusy = true;
        await new Promise((r) => setTimeout(r, 2000));
      }
    } finally {
      polling = false;
    }
  }

  // --- Page de revue ----------------------------------------------------------------
  function initVideo(limits) {
    const cards = [...document.querySelectorAll("article.clip")];
    let current = 0;

    function focusCard(i, scroll = true) {
      if (!cards.length) return;
      current = Math.max(0, Math.min(cards.length - 1, i));
      cards.forEach((c, j) => c.classList.toggle("focused", j === current));
      if (scroll) cards[current].scrollIntoView({ behavior: "smooth", block: "center" });
    }

    function update(card, clip) {
      card.className = `clip card status-${clip.status}` + (cards.indexOf(card) === current ? " focused" : "");
      card.querySelectorAll("[data-field]").forEach((el) => (el.textContent = clip[el.dataset.field] ?? ""));
      card.querySelector(".recut-note").hidden = !(clip.recut_pending || clip.busy);
      if (clip.thumb_url) card.querySelector("img.thumb").src = clip.thumb_url;
      card.querySelectorAll("[data-frame]").forEach((img) =>
        img.classList.toggle("active", Number(img.dataset.frame) === clip.thumb_frame));
    }

    async function waitRecut(card, id) {
      while (true) {
        await new Promise((r) => setTimeout(r, 2000));
        const clip = await api(`/api/clip/${id}`).catch(() => null);
        if (!clip) return;
        if (!clip.recut_pending && !clip.busy) {
          update(card, clip);
          const video = card.querySelector("video");
          video.src = clip.clip_url;
          video.poster = clip.thumb_url || "";
          toast("Clip re-découpé");
          return;
        }
      }
    }

    const pendingRecut = new Set();
    function act(card, action) {
      const id = card.dataset.clip;
      return safe(async () => {
        const clip = await action(id);
        if (clip) {
          update(card, clip);
          if ((clip.recut_pending || clip.busy) && !pendingRecut.has(id)) {
            pendingRecut.add(id);
            waitRecut(card, id).finally(() => pendingRecut.delete(id));
          }
        }
        return clip;
      });
    }

    const decide = (card, decision) =>
      act(card, (id) => api(`/api/clip/${id}/decision`, { decision })).then((clip) => {
        if (clip && decision !== "candidat") {
          toast(decision === "valide" ? "Validé : ajouté à la file de publication" : "Rejeté");
          focusCard(cards.indexOf(card) + 1);
        }
      });
    const adjust = (card, which, delta) => act(card, (id) => api(`/api/clip/${id}/adjust`, { which, delta }));
    const save = (card, field, value) => act(card, (id) => api(`/api/clip/${id}/fields`, { [field]: value }));

    cards.forEach((card, i) => {
      card.addEventListener("click", () => focusCard(i, false));
      card.querySelectorAll("[data-decision]").forEach((b) => (b.onclick = () => decide(card, b.dataset.decision)));
      card.querySelectorAll("[data-adjust]").forEach((b) =>
        (b.onclick = () => adjust(card, b.dataset.adjust, Number(b.dataset.delta))));
      card.querySelectorAll("[data-frame]").forEach((img) =>
        (img.onclick = () => act(card, (id) => api(`/api/clip/${id}/frame`, { index: Number(img.dataset.frame) }))
          .then((c) => c && toast("Miniature mise à jour"))));
      card.querySelectorAll("[data-save]").forEach((el) => {
        el.dataset.saved = el.value;
        el.addEventListener("change", () => {
          if (el.value === el.dataset.saved) return;
          save(card, el.dataset.save, el.value).then((c) => {
            if (c) { el.dataset.saved = el.value; toast("Enregistré"); }
          });
        });
      });
      const titleInput = card.querySelector(".title-input");
      const counter = card.querySelector("[data-counter]");
      titleInput.addEventListener("input", () => {
        counter.textContent = titleInput.value.length;
        counter.parentElement.classList.toggle("over", titleInput.value.length > 60);
      });
      card.querySelectorAll("[data-title]").forEach((b) => (b.onclick = () => chooseTitle(card, b)));
      // Si une re-découpe était déjà en cours au chargement de la page.
      if (!card.querySelector(".recut-note").hidden) {
        pendingRecut.add(card.dataset.clip);
        waitRecut(card, card.dataset.clip).finally(() => pendingRecut.delete(card.dataset.clip));
      }
    });

    function chooseTitle(card, btn) {
      const input = card.querySelector(".title-input");
      input.value = btn.dataset.title;
      input.dispatchEvent(new Event("input"));
      card.querySelectorAll("[data-title]").forEach((b) => b.classList.toggle("active", b === btn));
      save(card, "title", input.value).then((c) => c && (input.dataset.saved = input.value, toast("Titre choisi")));
    }

    document.addEventListener("keydown", (e) => {
      if (e.target.matches("input, textarea") || e.metaKey || e.ctrlKey || e.altKey) return;
      const card = cards[current];
      if (!card) return;
      const k = e.key.toLowerCase();
      const actions = {
        j: () => focusCard(current + 1), k: () => focusCard(current - 1),
        v: () => decide(card, "valide"), x: () => decide(card, "rejete"),
        a: () => adjust(card, "start", -1), z: () => adjust(card, "start", 1),
        q: () => adjust(card, "end", -1), s: () => adjust(card, "end", 1),
        " ": () => { const v = card.querySelector("video"); v.paused ? v.play() : v.pause(); },
      };
      if (["1", "2", "3"].includes(k)) {
        const btn = card.querySelectorAll("[data-title]")[Number(k) - 1];
        if (btn) { e.preventDefault(); chooseTitle(card, btn); }
        return;
      }
      if (actions[k]) { e.preventDefault(); actions[k](); }
    });

    focusCard(0, false);
  }

  return { initIndex, initVideo, toast };
})();
