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
  // Une erreur explique le problème et donne toujours le moyen de nous joindre : l'assistant.
  function toast(message, isError = false) {
    const el = document.getElementById("toast");
    el.textContent = message;
    el.className = "toast" + (isError ? " error" : "");
    if (isError && !location.pathname.startsWith("/assistant") && document.body.dataset.admin !== "1") {
      const a = document.createElement("a");
      a.href = "/assistant?sujet=" + encodeURIComponent("J'ai ce message : « " + message + " »");
      a.textContent = "Contacter l'assistant →";
      el.append(document.createElement("br"), a);
    }
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (el.hidden = true), isError ? 9000 : 1800);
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
    const chosenFormat = () => (document.querySelector("input[name=format]:checked") || {}).value || "paysage";
    if (form) form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const input = document.getElementById("add-url");
      const btn = form.querySelector("button");
      btn.disabled = true;
      btn.textContent = "Lecture du lien…";
      const ok = await safe(() => api("/api/add", { url: input.value, format: chosenFormat() }),
        "C'est parti : l'IA prépare vos clips");
      btn.disabled = false;
      btn.textContent = "Créer les clips";
      if (ok) { input.value = ""; setTimeout(() => location.reload(), 900); }
    });
    // Envoi d'un fichier vidéo (XMLHttpRequest plutôt que fetch : il donne la progression).
    // attach : identifiant d'une vidéo détectée sur la chaîne, qui attendait son fichier.
    // Durée lue sur le téléphone avant l'envoi (null si le navigateur ne sait pas la lire).
    function videoDuration(file) {
      return new Promise((resolve) => {
        const v = document.createElement("video"), url = URL.createObjectURL(file);
        const done = (d) => { URL.revokeObjectURL(url); resolve(d); };
        const timer = setTimeout(() => done(null), 6000);
        v.preload = "metadata";
        v.onloadedmetadata = () => { clearTimeout(timer); done(isFinite(v.duration) ? v.duration : null); };
        v.onerror = () => { clearTimeout(timer); done(null); };
        v.src = url;
      });
    }
    // Plusieurs vidéos choisies d'un coup (lot 7) : envoyées l'une après l'autre, chacune devient une vidéo.
    async function sendFile(input, attach) {
      const files = Array.from(input.files || []);
      if (!files.length) return;
      let sent = 0;
      for (let i = 0; i < files.length; i++) {
        const prefix = files.length > 1 ? `Vidéo ${i + 1}/${files.length} · ` : "";
        if (await sendOne(files[i], attach, prefix)) sent++;
      }
      input.value = "";
      if (files.length > 1) toast(`${sent} vidéo${sent > 1 ? "s" : ""} sur ${files.length} reçue${sent > 1 ? "s" : ""} : traitement lancé`, sent < files.length);
      poll();
    }
    async function sendOne(file, attach, prefix) {
      if (!attach) {
        const min = chosenFormat() === "horizontal" ? 240 : 60;
        const d = await videoDuration(file);
        if (d !== null && d < min) {
          toast(`${prefix}Vidéo trop courte (${Math.round(d)} s) : il faut au moins ${min / 60} min de vidéo où quelqu'un parle pour en tirer des clips.`, true);
          return false;
        }
      }
      const box = document.getElementById("upload-progress");
      const bar = box.querySelector("div"), label = box.querySelector("span");
      box.hidden = false;
      box.scrollIntoView({ behavior: "smooth", block: "center" });
      return new Promise((resolve) => {
        const xhr = new XMLHttpRequest();
        xhr.open("PUT", `/api/upload?name=${encodeURIComponent(file.name)}&format=${chosenFormat()}${attach ? `&attach=${encodeURIComponent(attach)}` : ""}`);
        xhr.upload.onprogress = (e) => {
          if (!e.lengthComputable) return;
          const pct = Math.round((100 * e.loaded) / e.total);
          bar.style.width = pct + "%";
          label.textContent = `${prefix}Envoi : ${pct} % (${(e.loaded / 1e6).toFixed(0)} / ${(e.total / 1e6).toFixed(0)} Mo)`;
        };
        xhr.onload = () => {
          let data = {};
          try { data = JSON.parse(xhr.responseText); } catch (_) {}
          box.hidden = true;
          if (xhr.status === 200) { if (!prefix) toast("Fichier reçu : traitement lancé"); resolve(true); }
          else { toast(prefix + (data.error || `Erreur ${xhr.status}`), true); resolve(false); }
        };
        xhr.onerror = () => { box.hidden = true; toast(`${prefix}Envoi interrompu : vérifiez la connexion et réessayez`, true); resolve(false); };
        xhr.send(file);
      });
    }
    const fileInput = document.getElementById("upload-file");
    if (fileInput) fileInput.addEventListener("change", () => sendFile(fileInput, null));
    document.querySelectorAll("input[data-attach]").forEach((inp) =>
      inp.addEventListener("change", () => sendFile(inp, inp.dataset.attach)));
    const on = (id, fn) => { const el = document.getElementById(id); if (el) el.onclick = fn; };
    on("run-btn", () => safe(() => api("/api/run", {}), "Traitement relancé").then(poll));
    on("publish-btn", () => safe(() => api("/api/publish", {}), "Publication lancée").then(poll));
    on("stats-btn", () => safe(() => api("/api/stats", {}), "Relevé lancé").then(poll));
    document.querySelectorAll("[data-retry]").forEach((b) =>
      (b.onclick = () => safe(() => api(`/api/video/${b.dataset.retry}/retry`, {}), "Nouvel essai lancé").then(poll)));
    document.querySelectorAll("[data-live-stop]").forEach((b) =>
      b.addEventListener("click", async () => {
        b.disabled = true;
        if (await safe(() => api(`/api/video/${b.dataset.liveStop}/live/stop`, {}), "Enregistrement arrêté : l'IA prépare vos clips")) setTimeout(() => location.reload(), 1500);
        else b.disabled = false;
      }));
    document.querySelectorAll("[data-cancel-video]").forEach((b) =>
      (b.onclick = async () => {
        if (!confirm("Arrêter le traitement de cette vidéo ? Elle ne sera pas décomptée, et vous pourrez la reprendre plus tard.")) return;
        b.disabled = true;
        if (await safe(() => api(`/api/video/${b.dataset.cancelVideo}/cancel`, {}), "Traitement arrêté")) setTimeout(() => location.reload(), 800);
        else b.disabled = false;
      }));
    document.querySelectorAll("[data-resume-video]").forEach((b) =>
      (b.onclick = async () => {
        b.disabled = true;
        if (await safe(() => api(`/api/video/${b.dataset.resumeVideo}/resume`, {}), "C'est reparti : l'IA reprend vos clips")) setTimeout(() => location.reload(), 800);
        else b.disabled = false;
      }));
    document.querySelectorAll("[data-delete-video]").forEach((b) =>
      (b.onclick = async () => {
        if (!confirm("Retirer cette vidéo de la liste ?")) return;
        if (await safe(() => api(`/api/video/${b.dataset.deleteVideo}/delete`, {}), "Vidéo retirée"))
          b.closest("li")?.remove();
      }));
    poll();
  }

  // Messages (admin) : déconnecte les appareils d'un client pour qu'il se connecte sur le nouveau.
  document.querySelectorAll("[data-devices-reset]").forEach((b) =>
    (b.onclick = async () => {
      if (!confirm("Déconnecter l'appareil actuel de ce client ? Le prochain appareil qui se connecte deviendra le sien.")) return;
      if (await safe(() => api(`/api/admin/user/${b.dataset.devicesReset}/devices/reset`, {}), "C'est fait : le client peut se connecter sur son nouvel appareil"))
        setTimeout(() => location.reload(), 1200);
    }));

  // Messages (admin) : mot de passe oublié → mot de passe provisoire glissé dans la réponse.
  const pwReset = document.querySelector("[data-pw-reset]");
  if (pwReset) pwReset.onsubmit = async (e) => {
    e.preventDefault();
    const out = await safe(() => api("/api/admin/password-reset", { email: document.getElementById("pw-reset-email").value }));
    if (!out) return;
    const box = document.getElementById("reply-input");
    box.value = `Voici votre mot de passe provisoire : ${out.password}\nConnectez-vous sur /login avec votre adresse e-mail et ce mot de passe, puis choisissez-en un nouveau dans /compte → « Mon compte ».`;
    box.focus();
    toast("Mot de passe provisoire créé : vérifiez la réponse puis touchez « Répondre »");
  };

  // Lien de parrainage : partage du téléphone (Messages, WhatsApp…), sinon copie.
  document.querySelectorAll("[data-share-link]").forEach((b) =>
    (b.onclick = async () => {
      const url = b.dataset.shareLink, text = b.dataset.shareText || "";
      if (navigator.share) {
        try { await navigator.share({ title: "Clipper", text, url }); return; }
        catch (e) { if (e.name === "AbortError") return; }
      }
      try { await navigator.clipboard.writeText(`${text} ${url}`.trim()); toast("Lien copié : envoyez-le à vos amis"); }
      catch (_) { toast("Copiez le lien affiché", true); }
    }));

  // Vitrine (admin) : montrer un clip en exemple sur la page de vente.
  document.querySelectorAll("[data-featured]").forEach((b) =>
    (b.onclick = async () => {
      const on = b.getAttribute("aria-pressed") !== "true";
      if (await safe(() => api(`/api/clip/${b.dataset.featured}/featured`, { featured: on }),
                      on ? "Clip ajouté aux exemples de la page de vente" : "Clip retiré des exemples")) {
        b.setAttribute("aria-pressed", String(on));
        b.textContent = on ? "★ En vitrine" : "☆ Mettre en vitrine";
      }
    }));

  // Résultats (admin) : ambassadeurs et versements de commissions.
  const ambForm = document.getElementById("amb-form");
  if (ambForm) ambForm.onsubmit = async (e) => {
    e.preventDefault();
    if (await safe(() => api("/api/admin/ambassador", { email: document.getElementById("amb-email").value,
                                                       pct: document.getElementById("amb-pct").value }), "Ambassadeur enregistré"))
      setTimeout(() => location.reload(), 900);
  };
  document.querySelectorAll("[data-payout]").forEach((b) =>
    (b.onclick = async () => {
      const amount = prompt("Montant versé (€) :", b.dataset.amount);
      if (!amount) return;
      if (await safe(() => api("/api/admin/payout", { user_id: b.dataset.payout, amount }), "Versement noté"))
        setTimeout(() => location.reload(), 900);
    }));

  // Résultats (admin) : candidatures d'ambassadeur examinées et retraits à valider.
  document.querySelectorAll("[data-amb-app]").forEach((b) =>
    (b.onclick = async () => {
      const accept = b.dataset.decision === "accept";
      let reason = "";
      if (!accept) {
        reason = prompt("Motif du refus (visible par le candidat) :", "Profil ne correspondant pas au programme");
        if (reason === null) return;
      }
      if (await safe(() => api(`/api/admin/ambassador/app/${b.dataset.ambApp}`, { decision: b.dataset.decision, reason }),
                     accept ? "Ambassadeur accepté" : "Candidature refusée"))
        setTimeout(() => location.reload(), 900);
    }));
  document.querySelectorAll("[data-withdrawal]").forEach((b) =>
    (b.onclick = async () => {
      const ok = b.dataset.ok === "1";
      let reason = "";
      if (ok && !confirm(`Avez-vous bien fait le virement de ${b.dataset.amount} ? L'ambassadeur sera prévenu.`)) return;
      if (!ok) {
        reason = prompt("Motif du refus (visible par l'ambassadeur) :", "");
        if (reason === null) return;
      }
      if (await safe(() => api(`/api/admin/withdrawal/${b.dataset.withdrawal}`, { ok, reason }),
                     ok ? "Virement validé : l'ambassadeur est prévenu" : "Retrait refusé"))
        setTimeout(() => location.reload(), 900);
    }));
  document.querySelectorAll("[data-payout-account]").forEach((b) =>
    (b.onclick = async () => {
      const ok = b.dataset.ok === "1";
      let reason = "";
      if (!ok) {
        reason = prompt("Motif du refus (visible par l'ambassadeur) :", "Le titulaire ne correspond pas à votre compte");
        if (reason === null) return;
      }
      if (await safe(() => api(`/api/admin/payout-account/${b.dataset.payoutAccount}`, { ok, reason }),
                     ok ? "Coordonnées validées" : "Coordonnées refusées"))
        setTimeout(() => location.reload(), 900);
    }));
  document.querySelectorAll("[data-copy-iban]").forEach((b) =>
    (b.onclick = async () => {
      try { await navigator.clipboard.writeText(b.dataset.copyIban); toast("IBAN copié"); }
      catch (_) { toast("Copiez l'IBAN affiché", true); }
    }));
  const ambRules = document.getElementById("amb-rules");
  if (ambRules) ambRules.onsubmit = async (e) => {
    e.preventDefault();
    const f = ambRules.elements;
    await safe(() => api("/api/settings/ambassadors", {
      ambassador_auto: f.ambassador_auto.checked, ambassador_pct: f.ambassador_pct.value,
      ambassador_min_followers: f.ambassador_min_followers.value, ambassador_min_videos: f.ambassador_min_videos.value,
      payout_min_eur: f.payout_min_eur.value, ambassador_months: f.ambassador_months.value }), "Règles enregistrées");
  };

  // Apparition douce des sections au défilement (désactivée si l'utilisateur réduit les animations).
  if ("IntersectionObserver" in window && !matchMedia("(prefers-reduced-motion: reduce)").matches
      && !document.body.classList.contains("cine")) {
    const targets = document.querySelectorAll("main .section, main .section-card, .how-grid > li, .feature-grid > li, .review-grid > li");
    const io = new IntersectionObserver((entries) => entries.forEach((en) => {
      if (en.isIntersecting) { en.target.classList.add("in"); io.unobserve(en.target); }
    }), { rootMargin: "0px 0px -8% 0px" });
    targets.forEach((el) => {
      if (el.getBoundingClientRect().top < innerHeight) return;  // déjà visible : on n'y touche pas
      el.classList.add("reveal");
      io.observe(el);
    });
  }


  // Réglages → Photos de la page d'accueil.
  document.querySelectorAll("[data-scene]").forEach((input) => (input.onchange = async () => {
    const slot = input.dataset.scene, file = input.files[0];
    if (!file) return;
    const st = document.querySelector(`[data-scene-state="${slot}"]`);
    st.textContent = "Envoi…";
    const r = await fetch(`/api/admin/scene/${slot}`, { method: "PUT", body: file, headers: { "Content-Type": file.type || "application/octet-stream" } });
    const data = await r.json().catch(() => ({}));
    input.value = "";
    if (!r.ok) { st.textContent = "Photo refusée"; toast(data.detail || "Photo refusée", true); return; }
    document.querySelector(`[data-scene-img="${slot}"]`).src = data.url;
    st.textContent = "✓ Votre photo"; st.classList.add("ok");
    document.querySelector(`[data-scene-reset="${slot}"]`).hidden = false;
    toast("Photo enregistrée : elle est déjà sur la page d'accueil");
  }));
  document.querySelectorAll("[data-scene-reset]").forEach((b) => (b.onclick = async () => {
    const slot = b.dataset.sceneReset;
    const data = await safe(() => api(`/api/admin/scene/${slot}/delete`, {}), "Image fournie remise");
    if (!data) return;
    document.querySelector(`[data-scene-img="${slot}"]`).src = data.url;
    const st = document.querySelector(`[data-scene-state="${slot}"]`);
    st.textContent = "Image fournie par Clipper"; st.classList.remove("ok"); b.hidden = true;
  }));

  // Avis client (galerie) et modération (Résultats).
  const reviewForm = document.getElementById("review-form");
  if (reviewForm) {
    let rating = 0;
    const stars = reviewForm.querySelectorAll("[data-star]");
    stars.forEach((b) => (b.onclick = () => {
      rating = Number(b.dataset.star);
      stars.forEach((s) => { s.classList.toggle("on", Number(s.dataset.star) <= rating);
                             s.setAttribute("aria-checked", String(s === b)); });
    }));
    reviewForm.onsubmit = async (e) => {
      e.preventDefault();
      if (!rating) { toast("Touchez les étoiles pour donner une note", true); return; }
      if (await safe(() => api("/api/review", { rating, text: document.getElementById("rv-text").value, name: document.getElementById("rv-name").value }),
                     "Merci pour votre avis ! 💜"))
        reviewForm.closest("section").innerHTML = "<p><strong>Merci pour votre avis ! 💜</strong></p>";
    };
  }
  document.querySelectorAll("[data-review]").forEach((b) =>
    (b.onclick = async () => {
      if (await safe(() => api(`/api/admin/review/${b.dataset.review}`, { status: b.dataset.status }), "C'est noté"))
        setTimeout(() => location.reload(), 600);
    }));

  // Style des sous-titres (Compte).
  document.querySelectorAll("[data-caption-style]").forEach((b) =>
    (b.onclick = async () => {
      if (await safe(() => api("/api/account/caption-style", { style: b.dataset.captionStyle }), "Style enregistré pour vos prochains clips"))
        document.querySelectorAll("[data-caption-style]").forEach((o) => o.setAttribute("aria-checked", String(o === b)));
    }));

  // Sous-titres : couleur, taille, gros mots, dictionnaire personnel.
  const capForm = document.getElementById("cap-form");
  if (capForm) capForm.onsubmit = async (e) => {
    e.preventDefault();
    const btn = capForm.querySelector("button[type=submit]");
    btn.disabled = true;
    await safe(() => api("/api/account/captions", {
      color: capForm.color.value, size: capForm.size.value, mask: capForm.mask.checked,
      dictionary: capForm.dictionary.value }), "Réglages des sous-titres enregistrés");
    btn.disabled = false;
  };

  // Textes par plateforme : copie en un toucher.
  document.querySelectorAll("[data-copy-value]").forEach((b) => (b.onclick = async () => {
    try { await navigator.clipboard.writeText(b.dataset.copyValue); toast("Texte copié"); }
    catch (e) { toast("Copie impossible : sélectionnez le texte à la main", true); }
  }));

  // Suivi des publications : ajout, mise à jour des vues et revenus, suppression.
  const postForm = document.getElementById("post-form");
  if (postForm) postForm.onsubmit = async (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(postForm).entries());
    if (await safe(() => api("/api/posts", data), "Publication ajoutée")) setTimeout(() => location.reload(), 600);
  };
  document.querySelectorAll("[data-post]").forEach((row) => {
    const id = row.dataset.post;
    row.querySelector("[data-post-save]").onclick = () => {
      const body = {};
      row.querySelectorAll("[data-post-field]").forEach((i) => { body[i.dataset.postField] = i.value; });
      safe(() => api(`/api/posts/${id}`, body), "Enregistré");
    };
    row.querySelector("[data-post-delete]").onclick = async () => {
      if (!confirm("Supprimer cette ligne ?")) return;
      if (await safe(() => api(`/api/posts/${id}/delete`, {}), "Ligne supprimée")) row.remove();
    };
  });

  // Rythme (blancs coupés) et logo du client.
  document.querySelectorAll("[data-rhythm] input").forEach((r) =>
    r.addEventListener("change", () => safe(() => api("/api/account/rhythm", { mode: r.value }), "Rythme enregistré pour vos prochains clips")));
  const logoFile = document.querySelector("[data-logo-file]");
  if (logoFile) logoFile.addEventListener("change", async () => {
    const f = logoFile.files[0];
    if (!f) return;
    const r = await fetch("/api/account/logo", { method: "PUT", body: f, headers: { "Content-Type": f.type || "application/octet-stream" } });
    if (r.ok) { toast("Logo enregistré"); setTimeout(() => location.reload(), 700); }
    else { const j = await r.json().catch(() => ({})); toast(j.detail || "Logo non enregistré", true); }
  });
  const logoDel = document.querySelector("[data-logo-delete]");
  if (logoDel) logoDel.onclick = async () => {
    if (await safe(() => api("/api/account/logo/delete", {}), "Logo retiré")) setTimeout(() => location.reload(), 700);
  };

  // Concours de la semaine : inscription d'un clip, retrait, et gestion par l'administrateur.
  const contestForm = document.getElementById("contest-form");
  if (contestForm) contestForm.onsubmit = async (e) => {
    e.preventDefault();
    const btn = contestForm.querySelector("button[type=submit]");
    btn.disabled = true;
    const ok = await safe(() => api("/api/contest/enter", {
      clip_id: contestForm.clip.value, url: contestForm.url.value, alias: contestForm.alias.value }), "Clip inscrit au concours 🏆");
    btn.disabled = false;
    if (ok) setTimeout(() => location.reload(), 900);
  };
  document.querySelectorAll("[data-withdraw]").forEach((b) =>
    (b.onclick = async () => {
      if (!confirm("Retirer ce clip du concours ?")) return;
      if (await safe(() => api(`/api/contest/withdraw/${b.dataset.withdraw}`, {}), "Clip retiré")) location.reload();
    }));
  document.querySelectorAll("[data-contest]").forEach((b) =>
    (b.onclick = async () => {
      const action = b.dataset.contest, body = { week: b.dataset.week, pos: b.dataset.pos, action };
      if (action === "disqualifier") {
        const reason = prompt("Raison de la disqualification (vue par vous seul) :", "Vues artificielles");
        if (reason === null) return;
        body.reason = reason;
      } else if (action === "valider" && !confirm("Valider ce gagnant ? Il est prévenu tout de suite et un crédit Clipper est versé automatiquement.")) return;
      if (await safe(() => api("/api/admin/contest/decision", body), "C'est noté")) setTimeout(() => location.reload(), 700);
    }));
  const contestSettings = document.getElementById("contest-settings");
  if (contestSettings) contestSettings.onsubmit = async (e) => {
    e.preventDefault();
    const f = contestSettings, prizes = [0, 1, 2].map((i) => ({
      label: f[`label${i}`].value, value: f[`value${i}`].value, kind: f[`kind${i}`].value }));
    if (await safe(() => api("/api/admin/contest/settings", { prizes, min_views: f.min_views.value }), "Réglages enregistrés"))
      setTimeout(() => location.reload(), 700);
  };
  const contestSwitch = document.getElementById("contest-switch");
  if (contestSwitch) contestSwitch.onclick = async () => {
    const on = contestSwitch.dataset.on !== "1";
    if (!confirm(on ? "Lancer le concours ? Les clients pourront s'inscrire tout de suite." : "Remettre le concours en « Prochainement » ?")) return;
    if (await safe(() => api("/api/admin/contest/settings", { enabled: on }), on ? "Concours lancé 🏆" : "Concours en pause"))
      setTimeout(() => location.reload(), 700);
  };
  const contestRefresh = document.getElementById("contest-refresh");
  if (contestRefresh) contestRefresh.onclick = async () => {
    const out = await safe(() => api("/api/admin/contest/refresh", {}));
    if (out) { toast(`Vues relevées pour ${out.count} clip(s)`); setTimeout(() => location.reload(), 900); }
  };
  const ytKey = document.getElementById("yt-key-form");
  if (ytKey) ytKey.onsubmit = async (e) => {
    e.preventDefault();
    if (await safe(() => api("/api/settings/key", { name: "YOUTUBE_API_KEY", value: ytKey.key.value }), "Clé enregistrée"))
      setTimeout(() => location.reload(), 700);
  };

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

  // --- Téléchargement des clips -----------------------------------------------------
  // Sur iPhone / iPad, un lien « download » ne fait rien dans l'appli installée (et rarement ce qu'on
  // attend dans Safari) : on récupère le fichier puis on ouvre le partage d'iOS → « Enregistrer la vidéo »
  // le range dans Photos. Ailleurs, le lien télécharge normalement.
  const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const canShareFiles = () => !!(navigator.canShare && navigator.share);
  const dlCache = new Map();
  async function fetchClip(a) {
    if (dlCache.has(a.href)) return dlCache.get(a.href);
    const res = await fetch(a.href, { credentials: "same-origin" });
    if (!res.ok) throw new Error("Ce clip n'a pas pu être récupéré, rechargez la page");
    const cd = res.headers.get("Content-Disposition") || "";
    const m = cd.match(/filename\*=utf-8''([^;]+)/i) || cd.match(/filename="?([^";]+)"?/i);
    const name = m ? decodeURIComponent(m[1]) : "clip.mp4";
    const file = new File([await res.blob()], name, { type: "video/mp4" });
    dlCache.set(a.href, file);
    return file;
  }
  async function shareFiles(files) {
    try { await navigator.share({ files }); return true; }
    catch (e) { if (e.name === "AbortError") return true; if (e.name === "NotAllowedError") return false; throw e; }
  }
  function setLabel(a, text) {
    const svg = a.querySelector("svg");
    a.textContent = text;
    if (svg) a.prepend(svg);
  }
  if (isIOS && canShareFiles()) {
    document.addEventListener("click", async (ev) => {
      const a = ev.target.closest("a[data-download]");
      if (!a) return;
      ev.preventDefault();
      if (a.dataset.busy) return;
      const label = a.dataset.label || (a.dataset.label = a.textContent.trim());
      const ready = dlCache.get(a.href);
      if (ready) {  // 2e toucher : le fichier est prêt, le partage s'ouvre à coup sûr
        try { await shareFiles([ready]); setLabel(a, label); a.classList.remove("pulse"); }
        catch (e) { toast("Enregistrement impossible : réessayez", true); }
        return;
      }
      a.dataset.busy = "1"; setLabel(a, "Préparation du clip…");
      try {
        const file = await fetchClip(a);
        if (!navigator.canShare({ files: [file] })) throw new Error("Votre iPhone refuse ce fichier : mettez iOS à jour");
        if (await shareFiles([file])) setLabel(a, label);
        else { setLabel(a, "Enregistrer la vidéo"); a.classList.add("pulse"); toast("Clip prêt : touchez « Enregistrer la vidéo »"); }
      } catch (e) { setLabel(a, label); toast(e.message, true); }
      delete a.dataset.busy;
    });
  }

  // --- Page de revue ----------------------------------------------------------------
  function initVideo(limits) {
    initTextEdit();
    const cards = [...document.querySelectorAll("article.clip")];
    let current = 0;

    function focusCard(i, scroll = true) {
      if (!cards.length) return;
      current = Math.max(0, Math.min(cards.length - 1, i));
      cards.forEach((c, j) => c.classList.toggle("focused", j === current));
      if (scroll) cards[current].scrollIntoView({ behavior: "smooth", block: "center" });
    }

    function update(card, clip) {
      const vertical = card.classList.contains("is-vertical") ? " is-vertical" : "";
      card.className = `clip card status-${clip.status}${vertical}` + (cards.indexOf(card) === current ? " focused" : "");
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
          const admin = document.body.dataset.admin === "1";
          toast(decision === "valide" ? (admin ? "Validé : ajouté à la file de publication" : "Gardé")
            : (admin ? "Rejeté" : "Écarté"));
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
      const copyBtn = card.querySelector("[data-copy-text]");
      if (copyBtn) copyBtn.onclick = async () => {
        const text = `${card.querySelector(".title-input").value}\n\n${card.querySelector("textarea[data-save=description]").value}`;
        try { await navigator.clipboard.writeText(text); toast("Titre et description copiés"); }
        catch (_) { toast("Copie impossible : sélectionnez le texte à la main", true); }
      };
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


  // --- Page de vente « cinéma » ------------------------------------------------------
  // Un seul calcul par image (requestAnimationFrame) : voile de l'en-tête, parallaxe du héros,
  // séquence épinglée (--p, data-step), mot vertical (data-speed), inclinaison du téléphone, rideau final.
  // Avec « réduire les animations », rien n'est posé : la page reste à plat, entièrement lisible.
  function initCine() {
    const body = document.body;
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    const onScrollTop = () => body.classList.toggle("scrolled", scrollY > 40);
    onScrollTop();
    if (still || !("IntersectionObserver" in window)) {
      addEventListener("scroll", onScrollTop, { passive: true });
      return;
    }
    document.documentElement.classList.add("cine-on");
    requestAnimationFrame(() => requestAnimationFrame(() => body.classList.add("loaded")));

    const io = new IntersectionObserver((entries) => entries.forEach((en) => {
      if (!en.isIntersecting) return;
      en.target.classList.add("in");
      en.target.querySelectorAll("[data-count]").forEach(countUp);
      io.unobserve(en.target);
    }), { rootMargin: "0px 0px -10% 0px" });
    document.querySelectorAll("[data-reveal]").forEach((el, i) => {
      el.style.transitionDelay = (i % 3) * 0.08 + "s";
      io.observe(el);
    });

    function countUp(el) {
      const end = Number(el.dataset.count), t0 = performance.now();
      const step = (t) => {
        const k = Math.min(1, (t - t0) / 1400);
        el.textContent = Math.round(end * (1 - Math.pow(1 - k, 3)));
        if (k < 1) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    }

    const hero = document.querySelector(".cine-hero");
    const pin = document.querySelector("[data-pin]");
    const stage = pin && pin.querySelector(".cine-stage");
    const speeds = [...document.querySelectorAll("[data-speed]")];
    const tilt = document.querySelector("[data-tilt]");
    const phone = tilt && tilt.querySelector(".cine-phone");
    const final = document.querySelector(".cine-final");
    const clamp = (x) => Math.max(0, Math.min(1, x));
    let ticking = false;

    function frame() {
      ticking = false;
      const h = innerHeight;
      onScrollTop();
      if (hero) hero.style.setProperty("--hp", clamp(scrollY / h).toFixed(3));
      if (pin) {
        const r = pin.getBoundingClientRect();
        const p = clamp(-r.top / Math.max(1, r.height - h));
        stage.style.setProperty("--p", p.toFixed(3));
        const s = String(Math.min(2, Math.floor(p * 3)));
        if (stage.dataset.step !== s) stage.dataset.step = s;
      }
      speeds.forEach((el) => {
        const r = el.parentElement.getBoundingClientRect();
        if (r.bottom < 0 || r.top > h) return;
        const off = (r.top + r.height / 2 - h / 2) * Number(el.dataset.speed);
        el.style.setProperty("--sy", off.toFixed(1) + "px");
      });
      if (phone) {
        const r = tilt.getBoundingClientRect();
        const k = Math.max(-1, Math.min(1, (r.top + r.height / 2 - h / 2) / h));
        phone.style.setProperty("--ty", (k * -16).toFixed(2) + "deg");
        phone.style.setProperty("--tx", (k * 8).toFixed(2) + "deg");
      }
      if (final) {
        const r = final.getBoundingClientRect();
        const k = clamp((h - r.top) / (h * 0.9));
        final.style.setProperty("--cv", ((1 - k) * 16).toFixed(2) + "%");
      }
    }
    const ask = () => { if (!ticking) { ticking = true; requestAnimationFrame(frame); } };
    addEventListener("scroll", ask, { passive: true });
    addEventListener("resize", ask);
    frame();
  }

  // --- Tarifs et abonnement ---------------------------------------------------------
  function initPlans(wanted) {
    let interval = "month";
    document.querySelectorAll(".toggle-btn").forEach((b) => (b.onclick = () => {
      interval = b.dataset.interval;
      document.querySelectorAll(".toggle-btn").forEach((x) => {
        x.classList.toggle("active", x === b);
        x.setAttribute("aria-pressed", x === b ? "true" : "false");
      });
      document.querySelectorAll("[data-price-month]").forEach((el) => (el.hidden = interval !== "month"));
      document.querySelectorAll("[data-price-year]").forEach((el) => (el.hidden = interval !== "year"));
    }));
    async function go(url, body, btn) {
      btn.disabled = true;
      const old = btn.textContent;
      btn.textContent = "Ouverture du paiement sécurisé…";
      const data = await safe(() => api(url, body));
      if (data && data.url) location.href = data.url;
      else { btn.disabled = false; btn.textContent = old; }
    }
    document.querySelectorAll("[data-plan]").forEach((b) =>
      (b.onclick = () => go("/api/checkout", { plan: b.dataset.plan, interval }, b)));
    document.querySelectorAll("[data-portal]").forEach((b) => (b.onclick = () => go("/api/portal", {}, b)));
    const pw = document.querySelector("[data-password]");
    if (pw) pw.onsubmit = async (e) => {
      e.preventDefault();
      if (await safe(() => api("/api/account/password", { old: pw.querySelector("#pw-old").value,
                                                          new: pw.querySelector("#pw-new").value }),
                     "Mot de passe modifié ✓")) pw.reset();
    };
    const del = document.querySelector("[data-delete-account]");
    if (del) del.onsubmit = async (e) => {
      e.preventDefault();
      if (!confirm("Supprimer définitivement votre compte et tous vos clips ? C'est irréversible.")) return;
      if (await safe(() => api("/api/account/delete", { password: del.querySelector("#del-pw").value })))
        location.href = "/?compte=supprime";
    };
    const autoPub = document.getElementById("auto-pub");
    if (autoPub) autoPub.onchange = async () => {
      if (await safe(() => api("/api/account/auto-publish", { count: Number(autoPub.value) })))
        toast(autoPub.value === "0" ? "Publication automatique désactivée" : "Publication automatique activée ✓");
    };
    document.querySelectorAll("[data-yt-disconnect]").forEach((b) => (b.onclick = async () => {
      if (!confirm("Déconnecter votre chaîne YouTube ? Les nouvelles vidéos ne seront plus clippées automatiquement.")) return;
      if (await safe(() => api("/api/youtube/disconnect", {}))) location.reload();
    }));
    if (wanted) {
      const card = document.querySelector(`[data-plan="${wanted}"]`);
      if (card) { card.closest(".plan").classList.add("wanted"); card.scrollIntoView({ block: "center" }); }
    }
  }

  // --- Galerie de clips (clients) : publier en un geste ----------------------------
  // Sur téléphone, le partage natif (Web Share) ouvre directement TikTok, YouTube, Instagram…
  // avec le fichier joint. iOS exige que le partage parte d'un toucher : on prépare donc le
  // fichier au premier toucher, puis « Publier maintenant » ouvre le partage.
  // Texte sur la vidéo (galerie client et revue admin) : sous-titres / titre placés ou retirés,
  // puis re-découpe en tâche de fond ; la vidéo se recharge quand le nouveau fichier est prêt.
  // Recherche libre d'un moment (galerie client et revue admin).
  document.querySelectorAll("[data-moment-search]").forEach((form) => {
    const status = form.querySelector("[role=status]");
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button");
      btn.disabled = true;
      const r = await safe(() => api(`/api/video/${form.dataset.momentSearch}/search`, { query: form.q.value }));
      btn.disabled = false;
      if (!r) return;
      status.hidden = false;
      status.textContent = "🔎 Clipper cherche ce moment. Les nouveaux clips apparaîtront sur cette page dans quelques minutes, et vous recevrez une notification.";
      form.q.value = "";
    });
  });

  // Écran de relecture : début et fin réglés en touchant un mot, corrections du sous-titre.
  document.querySelectorAll("[data-word-bounds]").forEach((box) => {
    const id = box.dataset.wordBounds;
    const list = box.querySelector("[data-words]");
    const fix = box.querySelector("[data-word-fix]");
    const status = box.querySelector(".text-status");
    const say = (t) => { status.hidden = !t; status.textContent = t || ""; };
    const pending = {};
    let loaded = false;
    function render(data) {
      list.textContent = "";
      data.words.forEach((w) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "word" + (w.inside ? " in" : "");
        b.textContent = w.text;
        b.dataset.t0 = w.t0;
        b.setAttribute("aria-pressed", "false");
        b.onclick = () => {
          const which = (box.querySelector(`input[name="wb-${id}"]:checked`) || {}).value || "start";
          list.querySelectorAll(`.word.pick-${which}`).forEach((o) => { o.classList.remove(`pick-${which}`); o.setAttribute("aria-pressed", "false"); });
          b.classList.add(`pick-${which}`);
          b.setAttribute("aria-pressed", "true");
          pending[which === "start" ? "start_word" : "end_word"] = w.t0;
          say(which === "start" ? `Début : « ${w.text} »` : `Fin : « ${w.text} »`);
        };
        list.appendChild(b);
      });
    }
    box.addEventListener("toggle", async () => {
      if (!box.open || loaded) return;
      loaded = true;
      const data = await safe(() => api(`/api/clip/${id}/words`));
      if (!data) { list.textContent = ""; return; }
      fix.value = data.word_fix || "";
      render(data);
      const first = list.querySelector(".word.in");
      if (first) first.scrollIntoView({ block: "nearest" });
    });
    box.querySelector("[data-word-apply]").onclick = async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      say("⏳ Modification du clip… (quelques secondes à une minute)");
      const c = await safe(() => api(`/api/clip/${id}/bounds`, { ...pending, word_fix: fix.value }));
      btn.disabled = false;
      if (!c) { say(""); return; }
      say(c.recut_pending || c.busy ? "✅ C'est noté : le clip se met à jour, rechargez la page dans une minute." : "✅ Clip mis à jour.");
      toast("Clip modifié");
    };
  });

  function initTextEdit(onDone) {
    document.querySelectorAll("[data-text-edit]").forEach((box) => {
      const id = box.dataset.textEdit;
      const btn = box.querySelector("[data-text-apply]");
      const status = box.querySelector(".text-status");
      const titleInput = box.querySelector("[data-overlay-title]");
      const say = (t) => { status.hidden = !t; status.textContent = t || ""; };
      const val = (name) => (box.querySelector(`input[name="${name}-${id}"]:checked`) || {}).value;
      const sync = () => { titleInput.disabled = val("tpos") === "aucun"; };
      box.querySelectorAll(`input[name="tpos-${id}"]`).forEach((r) => r.addEventListener("change", sync));
      sync();
      async function wait() {
        for (let i = 0; i < 120; i++) {
          await new Promise((r) => setTimeout(r, 3000));
          const c = await api(`/api/clip/${id}`).catch(() => null);
          if (c && !c.recut_pending && !c.busy) return c;
        }
        return null;
      }
      btn.onclick = async () => {
        btn.disabled = true;
        say("⏳ Modification du clip… (quelques secondes à une minute)");
        const hookInput = box.querySelector("[data-hook]");
        const c = await safe(() => api(`/api/clip/${id}/text`, {
          sub_pos: val("sub"), title_pos: val("tpos"), title: titleInput.value,
          ...(hookInput ? { hook: hookInput.value } : {}),
          ...(box.querySelector("[data-framing]") ? { framing: val("frame"), frame_pos: val("fpos") } : {}) }));
        if (!c) { btn.disabled = false; say(""); return; }
        const done = (c.recut_pending || c.busy) ? await wait() : c;
        btn.disabled = false;
        if (!done) { say("La modification prend plus de temps que prévu : rechargez la page dans une minute."); return; }
        const card = box.closest("[data-clip]");
        const video = card && card.querySelector("video");
        if (video && done.clip_url) { video.src = done.clip_url + "?v=" + Date.now() + "#t=0.1"; video.load(); }
        say("✅ Clip mis à jour.");
        toast("Clip mis à jour");
        if (onDone) onDone(card, done);
      };
    });
  }

  function initClips() {
    // Offre Pro : « Publier sur YouTube » envoie le clip sur la chaîne du client.
    document.querySelectorAll("[data-yt-publish]").forEach((b) => (b.onclick = async () => {
      b.disabled = true;
      const label = b.querySelector("span");
      label.textContent = "Envoi…";
      const data = await safe(() => api(`/api/clip/${b.dataset.ytPublish}/youtube`, {}));
      if (!data) { b.disabled = false; label.textContent = "Publier sur YouTube"; return; }
      const note = document.createElement("p");
      note.className = "yt-pending"; note.setAttribute("role", "status");
      note.textContent = "⏳ " + data.message;
      b.replaceWith(note);
    }));
    const files = new Map();
    initTextEdit((tile, c) => { if (tile) { files.delete(tile); tile.dataset.url = c.clip_url + "?v=" + Date.now(); const b = tile.querySelector("[data-share] span"); if (b) b.textContent = "Publier"; } });
    // « Tout télécharger » : un téléchargement par clip, espacés pour que le navigateur les accepte tous.
    const all = document.querySelector("[data-download-all]");
    let allFiles = null;
    if (all) all.onclick = async () => {
      const links = [...document.querySelectorAll("a[data-download]")];
      if (!(isIOS && canShareFiles())) {
        links.forEach((a, i) => setTimeout(() => a.click(), i * 900));
        toast(`${links.length} clips en cours de téléchargement`);
        return;
      }
      if (allFiles) {
        try { await shareFiles(allFiles); } catch (e) { toast("Enregistrement impossible : réessayez", true); }
        return;
      }
      const label = all.textContent; all.disabled = true;
      try {
        const out = [];
        for (const a of links) { all.textContent = `Préparation ${out.length + 1}/${links.length}…`; out.push(await fetchClip(a)); }
        allFiles = out;
        if (await shareFiles(allFiles)) all.textContent = label;
        else { all.textContent = `Enregistrer les ${out.length} vidéos`; all.classList.add("pulse"); }
      } catch (e) { all.textContent = label; toast(e.message, true); }
      all.disabled = false;
    };
    async function getFile(tile) {
      if (files.has(tile)) return files.get(tile);
      const res = await fetch(tile.dataset.url);
      if (!res.ok) throw new Error("Clip introuvable, rechargez la page");
      const blob = await res.blob();
      const file = new File([blob], tile.dataset.name, { type: "video/mp4" });
      files.set(tile, file);
      return file;
    }
    function copyCaption(tile) {
      const text = tile.dataset.caption;
      if (navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
    }
    function download(tile) {
      const a = document.createElement("a");
      a.href = tile.dataset.url; a.download = tile.dataset.name;
      document.body.appendChild(a); a.click(); a.remove();
    }
    document.querySelectorAll(".clip-tile").forEach((tile) => {
      const btn = tile.querySelector("[data-share]");
      const label = btn.querySelector("span");
      btn.onclick = async () => {
        copyCaption(tile);
        const ready = files.get(tile);
        if (ready && navigator.canShare && navigator.canShare({ files: [ready] })) {
          try {
            await navigator.share({ files: [ready], title: tile.querySelector(".clip-title").textContent });
            label.textContent = "Publier";
          } catch (e) { if (e.name !== "AbortError") toast("Partage impossible : utilisez « Télécharger »", true); }
          return;
        }
        if (!navigator.canShare) {  // ordinateur : on télécharge et on explique
          download(tile);
          toast("Clip téléchargé et titre copié : choisissez TikTok, YouTube ou Instagram ci-dessous");
          return;
        }
        btn.disabled = true; label.textContent = "Préparation du clip…";
        try {
          const file = await getFile(tile);
          if (!navigator.canShare({ files: [file] })) { download(tile); toast("Clip téléchargé et titre copié"); label.textContent = "Publier"; }
          else { label.textContent = "Publier maintenant"; btn.classList.add("pulse"); }
        } catch (e) { toast(e.message, true); label.textContent = "Publier"; }
        btn.disabled = false;
      };
      tile.querySelectorAll("[data-platform]").forEach((b) => (b.onclick = () => {
        copyCaption(tile);
        download(tile);
        window.open(b.dataset.platform, "_blank", "noopener");
        toast("Clip téléchargé et titre copié : ajoutez-le sur " + b.textContent);
      }));
      const input = tile.querySelector("[data-title-edit]");
      const saveTitle = (value) => safe(() => api(`/api/clip/${tile.dataset.clip}/fields`, { title: value }), "Titre enregistré")
        .then((c) => { if (c) { tile.querySelector(".clip-title").textContent = c.title; tile.dataset.caption = c.title + tile.dataset.caption.slice(tile.dataset.caption.indexOf("\n\n") >= 0 ? tile.dataset.caption.indexOf("\n\n") : tile.dataset.caption.length); } });
      if (input) input.addEventListener("change", () => saveTitle(input.value));
      tile.querySelectorAll("[data-pick]").forEach((b) => (b.onclick = () => { input.value = b.dataset.pick; saveTitle(b.dataset.pick); }));
    });
  }

  // --- Page « Télécharger l'appli » --------------------------------------------------
  // Android et ordinateur : le navigateur propose l'installation (bouton « Installer »).
  // iPhone : pas de bouton possible, on affiche les étapes Safari en premier.
  function initInstall() {
    const ua = navigator.userAgent;
    const ios = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const android = /Android/.test(ua);
    const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone;
    const main = document.querySelector("main");
    const first = document.getElementById(ios ? "ios" : android ? "android" : "ordinateur");
    if (first && main.firstElementChild !== first) main.prepend(first);
    if (first) first.classList.add("highlight");
    if (ios && (/CriOS|FxiOS|EdgiOS|Instagram|FBAN|FBAV|TikTok|musical_ly/.test(ua))) {
      document.getElementById("ios-safari-warning").hidden = false;
    }
    if (standalone) { document.getElementById("installed-note").hidden = false; return; }
    const btn = document.getElementById("install-btn");
    let deferred = null;
    window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); deferred = e; btn.hidden = false; });
    btn.onclick = async () => {
      if (!deferred) return;
      deferred.prompt();
      const choice = await deferred.userChoice;
      deferred = null; btn.hidden = true;
      if (choice.outcome === "accepted") toast("Clipper est installé : retrouvez-le sur votre écran d'accueil");
    };
    window.addEventListener("appinstalled", () => { btn.hidden = true; document.getElementById("installed-note").hidden = false; });
  }

  // --- Notifications sur le téléphone ------------------------------------------------
  // iPhone : uniquement dans l'appli ajoutée à l'écran d'accueil (iOS 16.4 ou plus récent).
  function initNotifications() {
    const box = document.getElementById("notif-box");
    if (!box) return;
    const btn = box.querySelector("[data-notif-on]");
    const state = box.querySelector("[data-notif-state]");
    const isIOS = /iphone|ipad|ipod/i.test(navigator.userAgent);
    const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone;
    const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
    function show(text, ok) { state.textContent = text; state.className = "notif-state " + (ok ? "ok" : "warn"); }
    if (!supported) {
      btn.hidden = true;
      show(isIOS && !standalone
        ? "Sur iPhone, installez d'abord l'appli (bouton « Télécharger l'appli » en bas de page), ouvrez-la depuis l'écran d'accueil, puis revenez ici."
        : "Ce navigateur ne permet pas les notifications.", false);
      return;
    }
    if (Notification.permission === "granted") show("✓ Notifications activées sur cet appareil.", true);
    if (Notification.permission === "denied") {
      btn.hidden = true;
      show("Notifications bloquées : autorisez Clipper dans les réglages du téléphone, puis rouvrez cette page.", false);
    }
    function b64ToBytes(b64) {
      const pad = "=".repeat((4 - (b64.length % 4)) % 4);
      const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
      return Uint8Array.from(raw, (c) => c.charCodeAt(0));
    }
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        if ((await Notification.requestPermission()) !== "granted") throw new Error("Notifications refusées");
        const reg = await navigator.serviceWorker.register("/sw.js", { scope: "/" });
        await navigator.serviceWorker.ready;
        const { key } = await api("/api/push/key");
        const sub = (await reg.pushManager.getSubscription()) ||
          (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(key) }));
        await api("/api/push/subscribe", sub.toJSON());
        await api("/api/push/test", {});
        show("✓ Notifications activées sur cet appareil.", true);
      } catch (e) {
        show(e.message, false);
      }
      btn.disabled = false;
    };
  }

  // --- Assistant Clipper ------------------------------------------------------------
  function initAssistant() {
    const log = document.getElementById("chat-log");
    const form = document.getElementById("chat-form");
    const input = document.getElementById("chat-input");
    const btn = form.querySelector("button");
    const names = { user: "Vous", assistant: "Assistant Clipper", admin: "Équipe Clipper" };
    // Les chemins cités (/compte, /lien…) deviennent des liens ; tout le reste reste du texte.
    const pages = { "/compte": "page Compte", "/lien": "page Coller un lien", "/assistant": "Assistant", "/resultats": "page Résultats",
      "/pro": "page Pro", "/telecharger": "page Installer l'appli", "/aide/recuperer-video": "guide Récupérer sa vidéo",
      "/cgv": "conditions générales", "/confidentialite": "page Confidentialité", "/login": "page Connexion", "/inscription": "page Inscription" };
    function fill(p, text) {
      text.split(/(\*\*[^*]+\*\*|\/(?:compte|lien|assistant|resultats|pro|telecharger|aide\/recuperer-video|cgv|confidentialite|login|inscription)(?![\w/-]))/g).forEach((part) => {
        if (/^\*\*.+\*\*$/.test(part)) { const b = document.createElement("strong"); b.textContent = part.slice(2, -2); p.append(b); }
        else if (/^\/(?:compte|lien|assistant|resultats|pro|telecharger|aide\/recuperer-video|cgv|confidentialite|login|inscription)(?![\w/-])$/.test(part)) { const a = document.createElement("a"); a.href = part; a.textContent = pages[part] || part; p.append(a); }
        else p.append(part);
      });
    }
    function add(role, text, extra) {
      const li = document.createElement("li");
      li.className = "msg msg-" + role + (extra ? " " + extra : "");
      const who = document.createElement("span"); who.className = "msg-who"; who.textContent = names[role];
      const p = document.createElement("p"); fill(p, text);
      li.append(who, p); log.append(li);
      li.scrollIntoView({ block: "end", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
      return li;
    }
    log.querySelectorAll(".msg p").forEach((p) => { const t = p.textContent; p.textContent = ""; fill(p, t); });
    const last = log.lastElementChild; if (last && log.children.length > 1) last.scrollIntoView({ block: "end" });
    function grow() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 160) + "px"; }
    input.addEventListener("input", grow); grow();
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); } });
    document.querySelectorAll("#chat-suggest .chip-btn").forEach((b) => (b.onclick = () => { input.value = b.textContent; form.requestSubmit(); }));
    let count = log.children.length;
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = input.value.trim();
      if (!text || btn.disabled) return;
      const sug = document.getElementById("chat-suggest"); if (sug) sug.remove();
      add("user", text);
      input.value = ""; grow();
      btn.disabled = true;
      const wait = add("assistant", "…", "typing");
      try {
        const r = await api("/api/assistant", { message: text });
        wait.remove(); add("assistant", r.answer);
        count += 2;
      } catch (err) {
        wait.remove(); add("assistant", err.message, "msg-error");
      }
      btn.disabled = false; input.focus();
    });
    // Réponse de l'équipe : vérifiée toutes les 30 s tant que la page est ouverte.
    setInterval(async () => {
      if (document.hidden || btn.disabled) return;
      try {
        const { thread } = await api("/api/assistant");
        thread.slice(count - 1).forEach((m) => { if (m.role === "admin") add("admin", m.content); });
        count = thread.length + 1;
      } catch (e) { /* hors ligne : on réessaiera */ }
    }, 30000);
  }


  // Espace ambassadeur : candidature, vérification du compte, coordonnées bancaires, retrait.
  function initAmbassador() {
    const reload = () => setTimeout(() => location.reload(), 1200);
    const apply = document.getElementById("amb-apply");
    if (apply) apply.onsubmit = async (e) => {
      e.preventDefault();
      const platform = apply.querySelector("input[name=platform]:checked")?.value;
      if (await safe(() => api("/api/ambassador/apply", { platform, profile: apply.elements.profile.value }),
                     "Compte enregistré : voici votre code")) reload();
    };
    const copy = document.getElementById("amb-copy");
    if (copy) copy.onclick = async () => {
      try { await navigator.clipboard.writeText(copy.dataset.copyCode); toast("Code copié : collez-le dans votre bio"); }
      catch (_) { toast("Copiez le code affiché", true); }
    };
    const check = document.getElementById("amb-check");
    if (check) check.onclick = async () => {
      const msg = document.getElementById("amb-check-msg");
      check.disabled = true;
      const old = check.textContent;
      check.textContent = "Vérification en cours…";
      const out = await safe(() => api("/api/ambassador/check", {}));
      check.disabled = false;
      check.textContent = old;
      if (!out) return;
      msg.textContent = out.message;
      if (out.status !== "code") { toast(out.message, out.status === "refusee"); reload(); }
    };
    const pay = document.getElementById("amb-payout");
    if (pay) pay.onsubmit = async (e) => {
      e.preventDefault();
      if (await safe(() => api("/api/ambassador/payout", {
        name: document.getElementById("pay-name").value, iban: document.getElementById("pay-iban").value,
        password: document.getElementById("pay-pw").value }), "Coordonnées bancaires enregistrées")) reload();
    };
    const wd = document.getElementById("amb-withdraw");
    if (wd) wd.onclick = async () => {
      if (!confirm(`${wd.textContent} vers votre compte bancaire ? L'équipe valide le virement.`)) return;
      wd.disabled = true;
      if (await safe(() => api("/api/ambassador/withdraw", {}), "Demande envoyée : vous serez prévenu du virement")) reload();
      else wd.disabled = false;
    };
  }

  return { initIndex, initVideo, initPlans, initCine, initAmbassador, initClips, initInstall, initNotifications, initAssistant, toast,
           toastHelp: (msg) => toast(msg, true) };
})();
