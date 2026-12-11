// The worker itself is available offline. Keep the recovery page self-contained:
// a shared device must never reopen the previous account's last page.
function offlinePage() {
    return new Response(`<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#f6f7f9" media="(prefers-color-scheme:light)">
<meta name="theme-color" content="#121722" media="(prefers-color-scheme:dark)">
<title>Нет подключения · Home OS</title>
<style>
    body {
        color: #182338; background: #f6f7f9; font: 1rem/1.5 system-ui, sans-serif;
        margin: 0; min-height: 100vh; min-height: 100dvh; display: grid; place-items: center;
    }
    main { max-width: 22rem; padding: max(24px, env(safe-area-inset-left), env(safe-area-inset-right)); }
    strong { color: #2458d6; font-size: 1rem; }
    h1 { font-size: 1.6rem; line-height: 1.25; letter-spacing: -.03em; margin: 1rem 0 .5rem; }
    p { color: #526079; margin: 0 0 1.5rem; }
    button { background: #2458d6; color: white; font: inherit; font-weight: 600; border: 0;
        border-radius: .75rem; padding: .75rem 1.25rem; cursor: pointer; }
    @media (prefers-color-scheme: dark) {
        body { color: #f6f7f9; background: #121722; }
        strong { color: #99baff; }
        p { color: #c0cbe0; }
    }
</style>
</head>
<body>
<main>
    <strong>Home OS</strong>
    <h1>Нет подключения</h1>
    <p>Проверьте интернет и попробуйте открыть страницу ещё раз.</p>
    <button type="button" onclick="location.reload()">Повторить</button>
</main>
<script>window.addEventListener('online', () => location.reload(), {once: true});</script>
</body>
</html>`, {
        status: 503,
        headers: {
            'Content-Type': 'text/html; charset=utf-8',
            'Cache-Control': 'no-store',
            'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"
        }
    });
}

self.addEventListener('fetch', event => {
    const request = event.request;
    if (request.mode !== 'navigate' || request.method !== 'GET') return;
    const url = new URL(request.url);
    if (url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;
    event.respondWith(fetch(request).catch(offlinePage));
});

function internalUrl(value, fallback) {
    try {
        const requestedUrl = new URL(value || fallback, self.location.origin);
        if (requestedUrl.origin === self.location.origin && requestedUrl.protocol === self.location.protocol
            && !requestedUrl.username && !requestedUrl.password) return requestedUrl.href;
    } catch {}
    return new URL(fallback, self.location.origin).href;
}

self.addEventListener('push', event => {
    let payload = {};
    try {
        payload = event.data ? event.data.json() || {} : {};
    } catch {
        payload = {body: event.data.text()};
    }
    const title = payload.title || 'Home OS';
    const options = {
        body: payload.body || 'Новое уведомление',
        icon: internalUrl(payload.icon, '/static/icon-192.png'),
        badge: internalUrl(payload.badge, '/static/icon-192.png'),
        tag: payload.tag || 'home-service',
        timestamp: Number(payload.timestamp) || Date.now(),
        renotify: true,
        requireInteraction: Boolean(payload.requireInteraction),
        data: {
            url: payload.internal_url || payload.url || '/today',
            planner_item_id: payload.planner_item_id || null,
            occurrence_key: payload.occurrence_key || null,
            fuel_event_id: payload.fuel_event_id || null
        }
    };
    event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', event => {
    event.notification.close();
    const targetUrl = internalUrl(event.notification.data?.url, '/today');
    event.waitUntil((async () => {
        const allClients = await clients.matchAll({type: 'window', includeUncontrolled: true});
        for (const client of allClients) {
            if (client.url === targetUrl && 'focus' in client) return client.focus();
        }
        return clients.openWindow(targetUrl);
    })());
});
