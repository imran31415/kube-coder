/**
 * What an app preview shows in demo mode.
 *
 * A real preview is the workspace's own dev server, proxied into a WebView.
 * The demo has no workspace, so the WebView used to try a host that cannot
 * resolve and land on "Couldn't load". Instead it renders a small
 * self-contained page (inline HTML, no network) that behaves like a running
 * app: the storefront's buttons work, and it says plainly that it is a demo.
 *
 * Pure (no react-native imports) so the node-side vitest covers it.
 */

const esc = (s: string) =>
  s.replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c] as string,
  );

const PRODUCTS = [
  { name: 'Trail runner', price: 89, hue: 14 },
  { name: 'Canvas tote', price: 24, hue: 190 },
  { name: 'Wool beanie', price: 19, hue: 280 },
  { name: 'Water bottle', price: 15, hue: 140 },
];

const FOOTER = (port: number) =>
  `<footer>Demo preview of the app on port ${port}. In a connected workspace this is your real dev server.</footer>`;

function storefront(name: string, port: number): string {
  const cards = PRODUCTS.map(
    (p) => `<div class="card"><div class="pic" style="background:hsl(${p.hue} 70% 55%)"></div>
      <div class="row"><b>${esc(p.name)}</b><span>$${p.price}</span></div>
      <button onclick="add()">Add to cart</button></div>`,
  ).join('');
  return `<header><b>${esc(name)}</b><span id="cart">Cart (0)</span></header>
    <main><h1>New this week</h1><div class="grid">${cards}</div></main>
    <script>var n=0;function add(){n++;document.getElementById('cart').textContent='Cart ('+n+')';}</script>
    ${FOOTER(port)}`;
}

function service(name: string, port: number): string {
  const body = JSON.stringify({ status: 'ok', service: name, uptime_s: 86400, version: '2.4.1' }, null, 2);
  return `<header><b>${esc(name)}</b><span>GET /</span></header>
    <main><h1>200 OK</h1><pre>${esc(body)}</pre></main>
    ${FOOTER(port)}`;
}

export function demoAppHtml(port: number, name: string): string {
  const label = name || `Port ${port}`;
  const body =
    port === 3000 || /store|shop|front/i.test(name) ? storefront(label, port) : service(label, port);
  return `<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(label)}</title>
<style>
body{margin:0;font-family:-apple-system,system-ui,sans-serif;background:#f6f7f9;color:#1b1f24}
header{display:flex;justify-content:space-between;align-items:center;padding:14px 16px;background:#fff;border-bottom:1px solid #e3e6ea}
main{padding:16px}h1{font-size:20px;margin:0 0 12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:12px}
.card{background:#fff;border:1px solid #e3e6ea;border-radius:10px;padding:10px}
.pic{height:90px;border-radius:8px;margin-bottom:8px}
.row{display:flex;justify-content:space-between;font-size:14px;margin-bottom:8px}
button{width:100%;padding:8px;border:0;border-radius:8px;background:#1b1f24;color:#fff;font-weight:600}
pre{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:12px;font-size:13px;overflow:auto}
footer{padding:12px 16px 20px;color:#6b7280;font-size:12px}
</style></head><body>${body}</body></html>`;
}

/** Self-contained dark-themed offline stand-in for T3 Code in demo mode. */
export function demoT3Html(): string {
  return `<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>T3 Code</title>
<style>
body{margin:0;font-family:-apple-system,system-ui,sans-serif;background:#0d0e11;color:#f3f4f6}
header{display:flex;justify-content:space-between;align-items:center;padding:14px 16px;background:#14161b;border-bottom:1px solid #262933}
.badge{font-size:11px;font-weight:700;padding:3px 8px;border-radius:999px;background:#1e293b;color:#38bdf8}
main{padding:16px;display:flex;flex-direction:column;gap:12px}
.card{background:#14161b;border:1px solid #262933;border-radius:10px;padding:12px}
.title{font-weight:700;font-size:14px;margin-bottom:4px}
.meta{color:#9ca3af;font-size:12px}
.msg{margin-top:8px;padding:10px;border-radius:8px;background:#0d0e11;border:1px solid #1f2430;font-size:13px;line-height:1.45}
footer{padding:12px 16px 20px;color:#6b7280;font-size:12px}
</style></head><body>
<header><b>T3 Code</b><span class="badge">Claude Code · Worktree</span></header>
<main>
  <div class="card">
    <div class="title">storefront · feat/checkout-retry</div>
    <div class="meta">Active thread · 3 files changed (+42 / -11)</div>
    <div class="msg">Added exponential backoff to checkout retries and unit tests in <code>retry.test.ts</code>. All 18 tests pass.</div>
  </div>
  <div class="card">
    <div class="title">kube-coder · main</div>
    <div class="meta">Idle · Ready for prompt</div>
  </div>
</main>
<footer>Demo preview of T3 Code. In a connected workspace this embeds your live T3 Code server over /api/t3-proxy/.</footer>
</body></html>`;
}
