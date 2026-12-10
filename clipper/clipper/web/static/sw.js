// Service worker minimal : rend Clipper installable comme une appli. Aucune mise en cache :
// tout passe par le réseau, pour toujours afficher les clips à jour.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
