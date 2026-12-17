// record_tests.js ROM TAG [OUTDIR]
// Unattended test recordings of the free-roam ROM (an FR_EN_TEST build: it
// takes the emulator's teleports), one mp4 a scenario, then an upload to
// Proton Drive. Nothing to watch or steer.
//
//   node tools/emu/record_tests.js build/prb.gg a1f4cc6
//
// Environment (defaults in brackets):
//   EMU_DIR  folder with gg_hook.html and node_modules/playwright [build/emu]
//   FFMPEG   ffmpeg executable [C:/Program Files/ImageMagick-7.1.1-Q16-HDRI/ffmpeg.exe]
//   PROTON   proton-drive.exe [../FEAR-Z80-Tactician-tiles/proton-drive.exe]
//   DRIVE    Drive folder ["/my-files/FEAR-Z80 tile enemies"]; NOUPLOAD=1 skips the upload
//   SCALE    pixel scale of the videos [4]
//   NOTES    a text file uploaded with the videos as TAG_notes.txt
const fs = require('fs'), path = require('path'), { spawn, execFileSync } = require('child_process');
const ROOT = path.resolve(__dirname, '../..');
const EMU = process.env.EMU_DIR || path.join(ROOT, 'build/emu');
const { chromium } = require(path.join(EMU, 'node_modules/playwright'));
const FFMPEG = process.env.FFMPEG || 'C:/Program Files/ImageMagick-7.1.1-Q16-HDRI/ffmpeg.exe';
const PROTON = process.env.PROTON || path.resolve(ROOT, '../FEAR-Z80-Tactician-tiles/proton-drive.exe');
const DRIVE = process.env.DRIVE || '/my-files/FEAR-Z80 tile enemies';
const SCALE = +(process.env.SCALE || 4);
const [rom, tag, outArg] = process.argv.slice(2);
if (!rom || !tag) { console.error('usage: record_tests.js ROM TAG [OUTDIR]'); process.exit(2); }
const OUT = path.resolve(outArg || path.join(ROOT, 'build/recordings', tag));
fs.mkdirSync(OUT, { recursive: true });
const noi = fs.readFileSync(rom.replace(/\.gg$/, '.noi'), 'utf8');
const sym = {}; for (const m of noi.matchAll(/DEF (\S+) 0x([0-9A-F]+)/g)) sym[m[1]] = parseInt(m[2], 16);
if (sym._g_tp === undefined) { console.error('the ROM has no _g_tp: build it with -DFR_EN_TEST'); process.exit(2); }

// pad bits: 1 up, 2 down, 4 left, 8 right
// steps: ['tp', x, y, yaw512] | ['face', monster, cells] (stand that far from it, facing it)
//        | ['run', frames, pad, record]
const HOME = ['tp', 86, 160, 336];   // a room with three imps in view (E1M1 pack)
const SCENARIOS = [
  { name: 'standing_npc_approaches', note: 'standing still, a monster about 10 cells away walks up',
    steps: [HOME, ['run', 30, 0, 0], ['face', 20, 10], ['run', 20, 0, 0], ['run', 420, 0, 1]] },
  { name: 'walk_to_npc', note: 'walking straight at one monster',
    steps: [HOME, ['run', 30, 0, 0], ['face', 18, 12], ['run', 30, 0, 0], ['run', 200, 1, 1]] },
  { name: 'walk_to_group', note: 'walking at a group of monsters',
    steps: [HOME, ['run', 30, 0, 0], ['run', 220, 1, 1]] },
  { name: 'turn_with_group', note: 'turning right and left across a group in view',
    steps: [HOME, ['run', 40, 0, 0], ['run', 40, 8, 1], ['run', 80, 4, 1], ['run', 80, 8, 1], ['run', 80, 4, 1], ['run', 40, 8, 1]] },
];

(async () => {
  const b = await chromium.launch(process.env.CH === 'none' ? {} : { channel: process.env.CH || 'chrome' });
  const files = [];
  for (const sc of SCENARIOS) {
    // a fresh boot a scenario: the monsters start where the map puts them
    const p = await b.newPage();
    await p.goto('file:///' + path.join(EMU, 'gg_hook.html').replace(/\\/g, '/'));
    await p.waitForTimeout(800);
    await p.setInputFiles('input[name=cart-file]', rom);
    await p.waitForFunction(() => globalThis.__emu && __emu.machine.frames > 30, null, { timeout: 300000 });
    await p.click('button[data-action=pause]');
    await p.waitForTimeout(300);
    await p.evaluate(s => { globalThis.__sym = s; }, sym);
    await p.evaluate(n => { const m = __emu.machine; for (let i = 0; i < n; i++) { const t = m.frames + 1; while (m.frames < t) m.runLine(); } }, 60);
    const file = path.join(OUT, `${tag}_${sc.name}.mp4`);
    const ff = spawn(FFMPEG, ['-y', '-loglevel', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '160x144', '-r', '60', '-i', '-',
      '-vf', `scale=${160 * SCALE}:${144 * SCALE}:flags=neighbor`, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '14', file], { stdio: ['pipe', 'inherit', 'inherit'] });
    const done = new Promise((res, rej) => ff.on('close', c => c ? rej(new Error('ffmpeg ' + c)) : res()));
    let frames = 0;
    for (const s of sc.steps) {
      if (s[0] === 'tp' || s[0] === 'face') {
        const r = await p.evaluate(([kind, a1, a2, a3]) => {
          const R = __emu.machine.bus.ram, a = n => __sym[n] - 0xC000, w = (n, k, v) => R[a(n) + k] = v & 255;
          const w32 = (n, v) => { v = Math.round(v * 65536) >>> 0; for (let k = 0; k < 4; k++) w(n, k, v >>> (8 * k)); };
          let gx = a1, gy = a2, yaw = a3;
          if (kind === 'face') {
            const o = a('_en') + 64 * a1, s16 = q => { const v = R[o + q] | R[o + q + 1] << 8; return v & 0x8000 ? v - 65536 : v; };
            const ex = s16(0) / 64, ey = s16(2) / 64;
            const px = R[a('_g_fr_px') + 2] | R[a('_g_fr_px') + 3] << 8, py = R[a('_g_fr_py') + 2] | R[a('_g_fr_py') + 3] << 8;
            const d = Math.hypot(ex - px, ey - py) || 1;
            gx = ex - (ex - px) / d * a2; gy = ey - (ey - py) / d * a2;
            yaw = Math.round(Math.atan2(ey - gy, ex - gx) / (2 * Math.PI) * 512 + 512) % 512;
          }
          w32('_g_tp_x', gx); w32('_g_tp_y', gy); w('_g_tp_yaw', 0, yaw & 255); w('_g_tp_yaw', 1, yaw >> 8); w('_g_tp', 0, 1);
          return [gx, gy, yaw].map(v => Math.round(v * 10) / 10);
        }, s);
        console.log(sc.name, s[0], JSON.stringify(r));
        continue;
      }
      let left = s[1];
      while (left > 0) {
        const n = Math.min(left, 60); left -= n;
        const b64 = await p.evaluate(([n, pad, rec]) => {
          const m = __emu.machine, o = rec ? new Uint8Array(n * 160 * 144 * 3) : null; let q = 0;
          for (let i = 0; i < n; i++) {
            m.controllers.inputs[0].set('h', { buttons: pad });
            const t = m.frames + 1; while (m.frames < t) m.runLine();
            if (rec) { const f = m.vdp.framebuffer; for (let y = 24; y < 168; y++) for (let x = 48; x < 208; x++) { const v = f[y * 256 + x]; o[q++] = (v & 15) * 17; o[q++] = (v >> 4 & 15) * 17; o[q++] = (v >> 8 & 15) * 17; } }
          }
          if (!rec) return '';
          let s = ''; for (let i = 0; i < o.length; i += 0x8000) s += String.fromCharCode.apply(null, o.subarray(i, i + 0x8000));
          return btoa(s);
        }, [n, s[2], s[3]]);
        if (b64) { const buf = Buffer.from(b64, 'base64'); frames += buf.length / (160 * 144 * 3); if (!ff.stdin.write(buf)) await new Promise(r => ff.stdin.once('drain', r)); }
      }
    }
    ff.stdin.end(); await done;
    console.log(`${sc.name}: ${frames} frames -> ${file}`);
    files.push(file);
    await p.close();
  }
  await b.close();
  fs.writeFileSync(path.join(OUT, `${tag}_scenarios.txt`), SCENARIOS.map(s => `${tag}_${s.name}.mp4: ${s.note}`).join('\r\n') + '\r\n');
  if (process.env.NOUPLOAD === '1') return;
  // NOTES=file: the stage's notes go up with the videos, as TAG_notes.txt
  if (process.env.NOTES) { const n = path.join(OUT, `${tag}_notes.txt`); fs.copyFileSync(process.env.NOTES, n); files.push(n); }
  const out = execFileSync(PROTON, ['fs', 'upload', '-f', 'create-new-revision', '-t', ...files, DRIVE], { encoding: 'utf8' });
  console.log(out.trim().split('\n').slice(-2).join('\n'));
})().catch(e => { console.error(e); process.exit(1); });
