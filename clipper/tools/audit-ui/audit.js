// Audit de l'interface sur un iPhone simulé : axe-core (WCAG 2.2 AA), cibles tactiles < 44 px,
// débordement horizontal. Playwright vient de l'environnement (pas installé ici).
//
//   CLIPPER_URL=http://127.0.0.1:8765 CLIPPER_ADMIN=admin:motdepasse CLIPPER_CLIENT=email:motdepasse npm run audit
//
// Sans identifiants, seules les pages publiques sont contrôlées. Code de sortie 1 s'il reste un défaut
// « serious » ou « critical ».
const { chromium, devices } = require("playwright");
const fs = require("fs");
const path = require("path");

const AXE = fs.readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");
const BASE = process.env.CLIPPER_URL || "http://127.0.0.1:8765";
const cred = (v) => (v ? [v.slice(0, v.indexOf(":")), v.slice(v.indexOf(":") + 1)] : null);
const SETS = {
  visiteur: [null, ["/", "/assistant", "/login", "/inscription", "/telecharger", "/cgv", "/confidentialite",
                    "/mentions-legales", "/concours", "/pro", "/ambassadeurs"]],
  client: [cred(process.env.CLIPPER_CLIENT), ["/", "/lien", "/resultats", "/compte", "/ambassadeurs/espace", "/assistant"]],
  admin: [cred(process.env.CLIPPER_ADMIN), ["/", "/settings", "/messages", "/resultats", "/createur"]],
};

async function login(page, [email, password]) {
  await page.goto(BASE + "/login");
  await page.fill("#email", email);
  await page.fill("#password", password);
  await page.click("button[type=submit]");
  await page.waitForTimeout(1200);
  const device = page.locator('form[action="/appareil"] button');  // « Utiliser Clipper sur cet appareil »
  if (await device.count()) { await device.first().click(); await page.waitForTimeout(800); }
}

function inspect() {
  return axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"] } }).then((res) => {
    const small = [...document.querySelectorAll("a, button, input, select, textarea, summary, [role=button]")]
      .filter((e) => {
        const r = e.getBoundingClientRect();
        const inText = e.tagName === "A" && e.closest("p, li, td");  // lien dans une phrase : exception WCAG 2.5.8
        return r.width > 0 && r.height > 0 && !inText && !["checkbox", "radio", "hidden"].includes(e.type)
          && !e.classList.contains("sr-only") && (r.height < 44 || r.width < 24);
      })
      .map((e) => `${e.tagName.toLowerCase()} « ${(e.textContent || e.getAttribute("aria-label") || "").trim().slice(0, 30)} » `
        + `${Math.round(e.getBoundingClientRect().width)}×${Math.round(e.getBoundingClientRect().height)}`);
    return {
      url: location.pathname,
      axe: res.violations.map((v) => ({ id: v.id, impact: v.impact, n: v.nodes.length,
        ex: v.nodes.slice(0, 3).map((n) => n.target.join(" ") + (n.any[0] ? " — " + n.any[0].message.slice(0, 140) : "")) })),
      overflowX: document.documentElement.scrollWidth > innerWidth + 1,
      small: [...new Set(small)].slice(0, 12),
    };
  });
}

(async () => {
  const browser = await chromium.launch();
  let serious = 0;
  for (const [who, [id, pages]] of Object.entries(SETS)) {
    if (who !== "visiteur" && !id) { console.log(`\n(${who} : identifiants absents, pages sautées)`); continue; }
    const ctx = await browser.newContext({ ...devices["iPhone 13"] });
    const page = await ctx.newPage();
    if (id) await login(page, id);
    for (const p of pages) {
      await page.goto(BASE + p, { waitUntil: "domcontentloaded" });
      await page.waitForTimeout(900);
      await page.addScriptTag({ content: AXE });
      const r = await page.evaluate(inspect);
      console.log(`\n## ${who} ${p}${r.url !== p ? ` (→ ${r.url})` : ""}${r.overflowX ? "  ⚠ débordement horizontal" : ""}`);
      for (const v of r.axe) {
        if (["serious", "critical"].includes(v.impact)) serious += 1;
        console.log(`  [${v.impact}] ${v.id} ×${v.n} : ${v.ex.join(" | ")}`);
      }
      if (r.small.length) console.log("  cibles < 44 px : " + r.small.join(" ; "));
      if (!r.axe.length && !r.small.length && !r.overflowX) console.log("  ✓ rien à signaler");
    }
    await ctx.close();
  }
  await browser.close();
  console.log(`\n${serious} défaut(s) d'accessibilité graves.`);
  process.exit(serious ? 1 : 0);
})();
