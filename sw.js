const CACHE = "reminders-v12";
const SHELL = ["./", "index.html", "manifest.webmanifest", "icon-180.png", "icon-192.png", "icon-512.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))));
  self.clients.claim();
});

// النت أول عشان التحديثات توصل، والنسخة المحفوظة لو ما فيه نت
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.hostname.endsWith("supabase.co")) return;
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        if (res.ok && !url.search && (url.origin === location.origin || url.hostname === "cdn.jsdelivr.net")) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(e.request, copy));
        }
        return res;
      })
      .catch(() => caches.match(e.request, { ignoreSearch: true }))
  );
});

self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data.json(); } catch { d = { title: e.data?.text() || "تذكير" }; }
  const note = d.tag?.startsWith("team-") ? d.tag.slice(5) : null; // عشان الضغطة تفتح شات الرسالة نفسها
  e.waitUntil((async () => {
    await self.registration.showNotification(d.head || "⏰ تذكير", {
      body: d.title + (d.when ? `\n${d.when}` : ""),
      tag: d.tag,
      icon: "icon-192.png",
      badge: "icon-192.png",
      requireInteraction: !!d.important,
      data: { open: d.open, note },
    });
    // لا نقفل الإشعار من هنا: الآيفون يقول إن التطبيق مفتوح حتى وهو في الخلفية، فكان الإشعار يختفي أول ما يوصل.
    // الصفحة تشيله بنفسها إذا كانت قدامك فعلاً
    if (d.open === "chat" && !d.important) for (const c of await self.clients.matchAll({ type: "window" })) c.postMessage({ pushed: d.tag });
  })());
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const { open, note } = e.notification.data || {};
  e.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
      for (const c of list) if ("focus" in c) { if (open) c.postMessage({ open, note }); return c.focus(); }
      return self.clients.openWindow(open ? `./?open=${open}${note ? `&note=${encodeURIComponent(note)}` : ""}` : "./");
    })
  );
});
