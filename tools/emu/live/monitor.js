// Live window for emulator tests: a test streams its Game Gear frames here
// (emu_live.js) and this page shows them as they run, with the test's notes.
//   node tools/emu/live/monitor.js [port=8766]   then open http://localhost:8766
// No dependencies. Frames: POST /frame?f=N&l=label&w=160&h=144, body = RGB bytes.
// Notes: POST /say, body = text.
const http = require('http');
const PORT = +(process.argv[2] || process.env.LIVE_PORT || 8766);

let seq = 0, frame = null, meta = {}, lastAt = 0;
let says = [], saySeq = 0;
const waiters = [];
const wake = () => { while (waiters.length) waiters.shift()(); };

const PAGE = `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>live: emulator tests</title>
<style>
 body{margin:0;background:#16181c;color:#e6e6e6;font:14px/1.4 system-ui,sans-serif;display:grid;grid-template-columns:minmax(0,1fr) 380px;height:100vh}
 @media (max-width:900px){body{grid-template-columns:1fr;height:auto}}
 .v{display:flex;flex-direction:column;align-items:center;justify-content:center;padding:12px;min-height:0}
 canvas{image-rendering:pixelated;width:min(100%,calc((100vh - 70px)*160/144));aspect-ratio:160/144;background:#000;border:1px solid #30343c;border-radius:6px}
 #st{color:#9aa0aa;margin-top:8px;font-variant-numeric:tabular-nums}
 #idle{color:#f0b43c}
 aside{background:#1f2228;border-left:1px solid #30343c;padding:10px 12px;overflow:auto;font:12px/1.45 ui-monospace,Consolas,monospace}
 aside div{white-space:pre-wrap;border-bottom:1px solid #2a2e35;padding:3px 0}
 aside .t{color:#f0b43c}
 h1{font:600 13px system-ui;text-transform:uppercase;letter-spacing:.06em;color:#9aa0aa;margin:0 0 6px}
</style></head><body>
<div class="v"><canvas id="c" width="160" height="144"></canvas><div id="st">waiting for a test to start…</div></div>
<aside><h1>Test notes</h1><div id="log"></div></aside>
<script>
const c=document.getElementById('c'), g=c.getContext('2d'), st=document.getElementById('st'), log=document.getElementById('log');
let seq=0, ss=0, shown=0, t0=performance.now(), last=0;
async function frames(){
  for(;;){ try{
    const r=await fetch('/next?seq='+seq,{cache:'no-store'});
    if(r.status===200){ const m=JSON.parse(r.headers.get('X-Meta')); seq=m.seq;
      const b=new Uint8Array(await r.arrayBuffer()), w=m.w, h=m.h;
      if(c.width!==w||c.height!==h){c.width=w;c.height=h;}
      const im=g.createImageData(w,h); for(let i=0,j=0;i<w*h;i++){im.data[j++]=b[i*3];im.data[j++]=b[i*3+1];im.data[j++]=b[i*3+2];im.data[j++]=255;}
      g.putImageData(im,0,0); shown++; last=performance.now();
      st.textContent='frame '+m.f+(m.l?'  ·  '+m.l:'');
    } } catch(e){ await new Promise(r=>setTimeout(r,1000)); } }
}
async function notes(){
  for(;;){ try{ const r=await fetch('/says?since='+ss,{cache:'no-store'}); const j=await r.json();
    for(const s of j.says){ const d=document.createElement('div'); d.textContent=s.t+'  '+s.text; if(s.text.startsWith('▶'))d.className='t'; log.prepend(d); }
    ss=j.seq; while(log.childNodes.length>300) log.lastChild.remove(); } catch(e){}
    await new Promise(r=>setTimeout(r,500)); }
}
setInterval(()=>{ if(last && performance.now()-last>3000 && !st.textContent.endsWith('(idle)')) st.textContent+='  (idle)'; },1000);
frames(); notes();
</script></body></html>`;

const body = req => new Promise(res => { const a = []; req.on('data', d => a.push(d)); req.on('end', () => res(Buffer.concat(a))); });
const cors = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Expose-Headers': 'X-Meta', 'Cache-Control': 'no-store' };

http.createServer(async (req, res) => {
  const u = new URL(req.url, 'http://x');
  if (req.method === 'OPTIONS') { res.writeHead(204, { ...cors, 'Access-Control-Allow-Headers': '*', 'Access-Control-Allow-Methods': 'POST, GET' }); return res.end(); }
  if (req.method === 'POST' && u.pathname === '/frame') {
    frame = await body(req);
    const w = +(u.searchParams.get('w') || 160), h = +(u.searchParams.get('h') || 144);
    meta = { seq: ++seq, f: +(u.searchParams.get('f') || 0), l: u.searchParams.get('l') || '', w, h };
    lastAt = Date.now(); wake();
    res.writeHead(204, cors); return res.end();
  }
  if (req.method === 'POST' && u.pathname === '/say') {
    const text = (await body(req)).toString('utf8').slice(0, 2000);
    says.push({ seq: ++saySeq, t: new Date().toLocaleTimeString(), text }); if (says.length > 500) says = says.slice(-500);
    console.log(text);
    res.writeHead(204, cors); return res.end();
  }
  if (u.pathname === '/next') {
    const since = +(u.searchParams.get('seq') || 0);
    if (seq <= since) await new Promise(r => { waiters.push(r); setTimeout(r, 2000); });
    if (seq <= since || !frame) { res.writeHead(204, cors); return res.end(); }
    res.writeHead(200, { ...cors, 'Content-Type': 'application/octet-stream', 'X-Meta': JSON.stringify(meta) });
    return res.end(frame);
  }
  if (u.pathname === '/says') {
    const since = +(u.searchParams.get('since') || 0);
    res.writeHead(200, { ...cors, 'Content-Type': 'application/json' });
    return res.end(JSON.stringify({ seq: saySeq, says: says.filter(s => s.seq > since) }));
  }
  if (u.pathname === '/' || u.pathname === '/index.html') { res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' }); return res.end(PAGE); }
  res.writeHead(404); res.end('not found');
}).listen(PORT, () => console.log('emulator live window on http://localhost:' + PORT));
