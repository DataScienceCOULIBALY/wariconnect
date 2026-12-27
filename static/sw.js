self.addEventListener('install', e => e.waitUntil(caches.open('nongafo-v1').then(c => c.addAll(['/']))));
// Pages seulement : images, polices et envois passent sans intermédiaire
self.addEventListener('fetch', e => {
  if (e.request.mode !== 'navigate' || e.request.method !== 'GET') return;
  e.respondWith(fetch(e.request).catch(async () => (await caches.match(e.request)) || Response.error()));
});

self.addEventListener('push', e => {
  let data = { titre: 'Nongafo', corps: 'Nouveau message !', url: '/' };
  try { data = Object.assign(data, e.data.json()); } catch(_) {}
  e.waitUntil(
    self.registration.showNotification(data.titre, {
      body: data.corps,
      icon: '/static/icone-192.png?v=2',
      badge: '/static/marque-notif.png',
      data: { url: data.url }
    })
  );
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(clients.openWindow(e.notification.data.url || '/'));
});
