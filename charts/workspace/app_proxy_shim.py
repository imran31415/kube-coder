"""Runtime base-path shim injected into proxied app / T3 Code HTML.

Moved out of server.py (debt ratchet, #943); server.py re-exports it as
BrowserHandler._APP_PROXY_SHIM.
"""

# Injected into proxied HTML so an app's *runtime* requests (built in JS,
# not in the HTML we rewrite) reach the right service through the proxy.
# Runs in the browser, where the full client-visible prefix — including the
# external /oauth auth segment that oauth2-proxy strips before requests
# reach this server — IS visible via location.pathname. For fetch / XHR /
# EventSource / WebSocket it rewrites:
#   - root-absolute paths (`/api/x`)           → <prefix>/api/x  (this app's port)
#   - same-origin absolute URLs                → same, via their path
#   - localhost:<port> / 127.0.0.1:<port> URLs → /…/api-app-proxy/<port>/…
#     so a separate backend ("API on :8086") the app talks to over loopback
#     is reached through the proxy too — and becomes same-origin (no CORS).
# Protocol-relative (//cdn), already-proxied, and port-less / external URLs
# pass through. A classic inline <script> runs at parse time, before the
# app's deferred module scripts, so the patches are in place first.
SHIM = (
    b'<script>(function(){'
    b'var p=location.pathname,k="/api/app-proxy/",tk="/api/t3-proxy",ix=p.indexOf(k),tix=p.indexOf(tk);'
    b'var P,root,port="";'
    b'if(ix>=0){'
    b'var r=p.slice(ix+k.length),j=r.indexOf("/");port=j<0?r:r.slice(0,j);if(!port)return;'
    b'P=p.slice(0,ix+k.length+port.length);root=p.slice(0,ix+k.length-1);'
    b'}else if(tix>=0){'
    b'P=p.slice(0,tix+tk.length);root=p.slice(0,tix)+"/api/app-proxy";window.__KC_T3_BASE__=P;'
    b'}else{return;}'
    b'function pp(pt,pa){return pt?root+"/"+pt+(pa||"/"):P+(pa||"/");}'
    b'function wsx(pt,pa){return (location.protocol==="https:"?"wss://":"ws://")+location.host+pp(pt,pa);}'
    b'var LH=/^https?:\\/\\/(?:localhost|127\\.0\\.0\\.1):(\\d+)(\\/[^\\s]*)?$/i;'
    b'var LW=/^wss?:\\/\\/(?:localhost|127\\.0\\.0\\.1):(\\d+)(\\/[^\\s]*)?$/i;'
    b'function fix(u){if(typeof u!=="string"||!u)return u;'
    b'var m=u.match(LH);if(m)return pp(m[1],m[2]);'                       # localhost:<port> → that port
    b'var o=location.origin+"/";if(u.indexOf(o)===0)u=u.slice(location.origin.length);'  # same-origin abs → path
    b'if(u.charAt(0)==="/"&&u.charAt(1)!=="/"&&u.indexOf(P+"/")!==0&&u.indexOf("/api/app-proxy/")!==0&&u.indexOf("/api/t3-proxy/")!==0)return P+u;'
    b'return u;}'
    # fetch must be invoked with this===window; a bare call on a saved
    # reference throws "Illegal invocation", so bind it.
    b'var _f=window.fetch&&window.fetch.bind(window);if(_f){window.fetch=function(q,n){'
    b'if(typeof q==="string")return _f(fix(q),n);'
    b'if(q&&q.url){try{return _f(new Request(fix(q.url),q),n)}catch(e){}}'
    b'return _f(q,n)};}'
    # navigator.sendBeacon (telemetry exporters) escapes fetch/XHR patching.
    b'if(navigator.sendBeacon){var _sb=navigator.sendBeacon.bind(navigator);'
    b'navigator.sendBeacon=function(u,d){return _sb(fix(u),d)};}'
    b'var _x=XMLHttpRequest.prototype.open;XMLHttpRequest.prototype.open=function(){'
    b'if(arguments.length>1)arguments[1]=fix(arguments[1]);return _x.apply(this,arguments)};'
    b'if(window.EventSource){var E=window.EventSource;window.EventSource=function(u,c){return new E(fix(u),c)};'
    b'window.EventSource.prototype=E.prototype;}'
    b'if(window.WebSocket){var W=window.WebSocket;window.WebSocket=function(u,pr){'
    b'try{if(typeof u==="string"){'
    # A same-origin ABSOLUTE ws(s) URL (T3 Code builds wss://<host>/ws from
    # location.host) is reduced to its path, so the root-relative rule below
    # proxies it. Already-proxied URLs are left exactly as they are.
    b'var so=/^wss?:\\/\\/([^\\/]+)(\\/.*)?$/i.exec(u);'
    b'if(so&&so[1]===location.host){var sp=so[2]||"/";'
    b'if(sp.indexOf(P+"/")!==0&&sp.indexOf("/api/app-proxy/")<0&&sp.indexOf("/api/t3-proxy/")<0)u=sp;}'
    b'var m=u.match(LW);'
    b'if(m)u=wsx(m[1],m[2]);'                                             # ws://localhost:<port> → that port
    b'else if(u.charAt(0)==="/"&&u.charAt(1)!=="/")u=wsx(port,u);}}catch(e){}'  # root-relative → this app
    b'return pr!==undefined?new W(u,pr):new W(u)};window.WebSocket.prototype=W.prototype;'
    # Preserve the readyState constants apps read as WebSocket.OPEN etc.
    b'window.WebSocket.CONNECTING=W.CONNECTING;window.WebSocket.OPEN=W.OPEN;'
    b'window.WebSocket.CLOSING=W.CLOSING;window.WebSocket.CLOSED=W.CLOSED;}'
    # Dynamically-injected <link>/<script> (modulepreload, the rel=stylesheet
    # CSS-preload links a Vite/Rolldown SPA appends at runtime, prefetch) build
    # their href/src from the app's absolute base (e.g. /dashboard/assets/x.css)
    # — fetch/XHR patching doesn't cover element insertion, so those escape the
    # proxy prefix and 404/HTML-fall-through ("Unable to preload CSS for ..."").
    # Rewrite href/src through fix() as the node is inserted (before the browser
    # fetches it), so the request goes through the authed proxy path.
    # Primary: intercept the href/src *property setter* on freshly-created
    # link/script elements. The bundler's CSS preloader does `o.href=t`
    # (a property assignment, not setAttribute) then document.head.append —
    # patching appendChild alone misses it. Redefining the setter on the
    # instance catches the absolute path at the moment it is assigned.
    b'function fxp(el,prop){try{var pr=Object.getPrototypeOf(el);'
    b'var d=pr&&Object.getOwnPropertyDescriptor(pr,prop);'
    b'if(d&&d.set&&d.get){Object.defineProperty(el,prop,{configurable:true,enumerable:d.enumerable,'
    b'get:function(){return d.get.call(this)},'
    b'set:function(v){try{v=fix(v)}catch(e){}return d.set.call(this,v)}});}}catch(e){}}'
    b'var _ce=document.createElement;document.createElement=function(t){'
    b'var el=_ce.apply(document,arguments);try{var tg=(""+t).toLowerCase();'
    b'if(tg==="link")fxp(el,"href");else if(tg==="script")fxp(el,"src");}catch(e){}return el;};'
    # Fallback: fix href/src as a node is inserted, covering elements built
    # via innerHTML / cloneNode that bypass our createElement override.
    b'function fxn(n){try{if(!n||!n.tagName)return;var t=n.tagName;'
    b'if(t==="LINK"){var h=n.getAttribute&&n.getAttribute("href");if(h)n.setAttribute("href",fix(h));}'
    b'else if(t==="SCRIPT"){var s=n.getAttribute&&n.getAttribute("src");if(s)n.setAttribute("src",fix(s));}}catch(e){}}'
    b'var _ap=Node.prototype.appendChild;Node.prototype.appendChild=function(n){fxn(n);return _ap.call(this,n)};'
    b'var _ib=Node.prototype.insertBefore;Node.prototype.insertBefore=function(n,r){fxn(n);return _ib.call(this,n,r)};'
    b'})();</script>'
)
