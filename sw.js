const SHELL = "maintpro-shell-v124";
const SHELL_URLS = ["/", "/manifest.json", "/icon-192.png", "/icon-512.png", "/icon-maskable-512.png", "/apple-touch-icon.png"];

self.addEventListener("install", function(event){
  event.waitUntil(caches.open(SHELL).then(function(cache){ return cache.addAll(SHELL_URLS); }).then(function(){ return self.skipWaiting(); }));
});
self.addEventListener("activate", function(event){
  event.waitUntil(self.clients.claim());
});
self.addEventListener("fetch", function(event){
  const request = event.request;
  if(request.method !== "GET") return;
  const url = new URL(request.url);
  if(url.origin !== self.location.origin) return;
  if(url.pathname.indexOf("/api/") === 0) return;
  event.respondWith(
    fetch(request).then(function(response){
      if(response && response.ok && request.mode === "navigate"){
        const copy = response.clone();
        caches.open(SHELL).then(function(cache){ cache.put("/", copy); });
      }
      return response;
    }).catch(function(){
      return caches.match("/").then(function(hit){ return hit || Response.error(); });
    })
  );
});
