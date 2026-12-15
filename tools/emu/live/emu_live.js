// Stream a Playwright-driven GG-X emulator test (gg_hook.html, __emu) to the
// live window (monitor.js), so a person can watch it run. Headless is fine.
//
//   const live = require('G:/Git/FEAR-Z80-Tactician-live/tools/emu/live/emu_live.js');
//   await live.install(page, 'what this test checks');   // once the cart is running
//   ... inside an (async) p.evaluate loop, after each emulated frame:
//         await __live('step name');
//   await live.say(page, 'walked into the fight: 0 late frames');   // a note in the window
//
// It only reads the framebuffer, so results do not change. By default it paces
// to real time (59.92 fps) so it can be watched; env LIVE_PACE=0 runs at full
// speed and still streams, LIVE=0 turns it all off, LIVE_EVERY=N sends every
// Nth frame (default 2), LIVE_PORT (default 8766).
exports.install = async (page, title) => {
  const cfg = {
    on: process.env.LIVE !== '0', pace: process.env.LIVE_PACE !== '0',
    every: Math.max(1, +(process.env.LIVE_EVERY || 2)), port: +(process.env.LIVE_PORT || 8766), title: title || '',
  };
  await page.evaluate(cfg => {
    const url = 'http://127.0.0.1:' + cfg.port;
    const post = (path, body) => { if (cfg.on) fetch(url + path, { method: 'POST', mode: 'no-cors', body }).catch(() => {}); };
    let k = 0, f0 = null, t0 = 0;
    globalThis.__liveSay = s => post('/say', String(s));
    globalThis.__liveShot = label => {
      const m = __emu.machine, f = m.vdp.framebuffer, u = new Uint8Array(160 * 144 * 3);
      let j = 0;
      for (let y = 24; y < 168; y++) for (let x = 48; x < 208; x++) {
        const v = f[y * 256 + x]; u[j++] = (v & 15) * 17; u[j++] = (v >> 4 & 15) * 17; u[j++] = (v >> 8 & 15) * 17;
      }
      post('/frame?w=160&h=144&f=' + m.frames + '&l=' + encodeURIComponent(label || ''), u);
    };
    globalThis.__live = async label => {
      if (!cfg.on) return;
      const m = __emu.machine;
      k++;
      if (k % cfg.every === 0) __liveShot(label);
      if (cfg.pace) {
        const now = performance.now();
        if (f0 === null || m.frames < f0) { f0 = m.frames; t0 = now; }
        const w = t0 + (m.frames - f0) * 1000 / 59.92 - now;
        if (w > 1) await new Promise(r => setTimeout(r, w));
        else if (w < -250) { f0 = m.frames; t0 = now; }          // fell behind (a slow step): catch up, don't rush
        else if (k % cfg.every === 0) await new Promise(r => setTimeout(r, 0));
      } else if (k % cfg.every === 0) await new Promise(r => setTimeout(r, 0));
    };
    __liveSay('▶ ' + cfg.title);
  }, cfg);
};

exports.say = (page, s) => page.evaluate(s => globalThis.__liveSay && __liveSay(s), String(s));
exports.shot = (page, label) => page.evaluate(l => globalThis.__liveShot && __liveShot(l), label || '');
