# Audit de l'interface

Outils de contrôle du design de Clipper, à lancer après une modification de l'interface.

```bash
cd clipper/tools/audit-ui
npm install                       # axe-core + détecteur Impeccable
clipper serve --port 8765 &       # l'appli en local (depuis clipper/)
CLIPPER_URL=http://127.0.0.1:8765 CLIPPER_ADMIN=admin:<mot de passe> CLIPPER_CLIENT=<email>:<mot de passe> npm run audit
npm run design                    # défauts de design « faits par IA » (texte en dégradé, halos…)
```

`npm run audit` ouvre chaque page sur un iPhone simulé (Playwright) et signale :
les défauts d'accessibilité WCAG 2.2 AA (axe-core), les boutons et liens de moins de 44 px de haut,
et les pages qui débordent sur le côté. Il renvoie une erreur s'il reste un défaut grave.
