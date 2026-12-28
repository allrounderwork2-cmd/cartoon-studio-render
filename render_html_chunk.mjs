#!/usr/bin/env node
/**
 * Node.js Playwright-Core + Full Google Chrome Ultra 1080p 60FPS Chunk Renderer (`render_html_chunk.mjs`)
 * - In-memory zero-latency HTTP server (serves HTML + JSON + static assets from RAM, returns 204 for /audio/*)
 * - Uses Ubuntu pre-installed Full Google Chrome (`channel: 'chrome'`) — zero 400MB Chromium download!
 * - Direct CDP `Runtime.evaluate(window.seekTime(t))` + `Page.captureScreenshot` (lossless PNG, optimizeForSpeed)
 * - Hard 10-15s timeout on every single browser/CDP call (never hangs silently!)
 * - Direct FFmpeg pipe: `libx264 -preset medium -crf 14 -pix_fmt yuv420p -bf 0 -g <fps*2> -video_track_timescale 60000`
 */
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { spawn, execFileSync } from 'node:child_process';
import { once } from 'node:events';
import { chromium } from 'playwright-core';

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.otf': 'font/otf',
};

function parseArgs(argv) {
  const out = {};
  for (let i = 2; i < argv.length; i++) {
    const k = argv[i];
    if (k.startsWith('--')) {
      out[k.slice(2)] = argv[i + 1];
      i++;
    }
  }
  return out;
}

function withTimeout(promise, ms, label) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`TIMEOUT after ${ms}ms at: ${label}`)), ms);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

function loadSiteIntoMemory(rootDir) {
  const files = new Map();
  function walk(dir) {
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) walk(full);
      else if (ent.isFile()) {
        const rel = '/' + path.relative(rootDir, full).split(path.sep).join('/');
        const ext = path.extname(ent.name).toLowerCase();
        files.set(rel, { buf: fs.readFileSync(full), mime: MIME[ext] || 'application/octet-stream' });
      }
    }
  }
  walk(rootDir);
  return files;
}

async function main() {
  const args = parseArgs(process.argv);
  const info = JSON.parse(fs.readFileSync(args.info, 'utf8'));
  const outMp4 = path.resolve(args.out);
  const outMeta = path.resolve(args.meta);
  const crf = String(args.crf || '16');
  const preset = String(args.preset || 'veryfast');

  fs.mkdirSync(path.dirname(outMp4), { recursive: true });
  const tStart = Date.now();
  const log = (msg) => {
    const el = ((Date.now() - tStart) / 1000).toFixed(1);
    console.log(`[${info.slice_id} +${el}s] ${msg}`);
  };

  // 1. In-memory zero-latency HTTP server
  const memFiles = loadSiteIntoMemory(info.site_dir);
  const entryPath = '/' + info.html_rel.replace(/^\/+/, '');
  const server = http.createServer((req, res) => {
    const u = (req.url || '/').split('?')[0];
    if (u.startsWith('/audio/')) {
      res.writeHead(204);
      res.end();
      return;
    }
    const key = (u === '/' || u === '/index.html') && !memFiles.has(u) ? entryPath : u;
    const hit = memFiles.get(key) || (u === '/' ? memFiles.get(entryPath) : null);
    if (hit) {
      res.writeHead(200, { 'Content-Type': hit.mime });
      res.end(hit.buf);
    } else {
      res.writeHead(204);
      res.end();
    }
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  const url = `http://127.0.0.1:${port}${entryPath}?render=1`;
  log(`In-memory HTTP server ready (${memFiles.size} assets, layout=${info.layout || 'classic'}) at ${url}`);

  // 2. Launch Full Google Chrome (`channel: 'chrome'` -> fallback default chromium)
  const launchArgs = [
    '--no-sandbox',
    '--disable-setuid-sandbox',
    '--disable-dev-shm-usage',
    ...(info.needs_webgl
      ? ['--use-gl=angle', '--use-angle=swiftshader', '--enable-webgl', '--ignore-gpu-blocklist']
      : ['--disable-gpu']),
    '--font-render-hinting=none',
    '--disable-background-timer-throttling',
    '--disable-renderer-backgrounding',
    '--disable-ipc-flooding-protection',
    '--hide-scrollbars',
    '--mute-audio',
  ];
  const tLaunch0 = Date.now();
  let browser;
  let browserEngine = 'chrome';
  try {
    browser = await withTimeout(
      chromium.launch({ channel: 'chrome', headless: true, args: launchArgs }),
      30000,
      'chromium.launch(channel=chrome)'
    );
  } catch (e) {
    log(`channel=chrome unavailable (${e.message}), falling back to bundled chromium...`);
    browserEngine = 'chromium';
    browser = await withTimeout(
      chromium.launch({ headless: true, args: launchArgs }),
      30000,
      'chromium.launch(default)'
    );
  }
  const launchSec = (Date.now() - tLaunch0) / 1000;
  log(`Launched ${browserEngine} v${browser.version()} in ${launchSec.toFixed(2)}s (webgl=${!!info.needs_webgl})`);

  const errLogPath = outMp4 + '.fferr.log';
  const errFd = fs.openSync(errLogPath, 'w');
  let errFdOpen = true;
  let ff;
  try {
    const tLoad0 = Date.now();
    const context = await browser.newContext({
      viewport: { width: info.width, height: info.height },
      deviceScaleFactor: 1,
    });
    const page = await context.newPage();
    const pageErrors = [];
    page.on('pageerror', (err) => pageErrors.push(String(err)));

    await withTimeout(page.goto(url, { waitUntil: 'networkidle', timeout: 30000 }), 32000, 'page.goto');
    await withTimeout(
      page.evaluate(() => Promise.race([document.fonts.ready, new Promise((r) => setTimeout(r, 8000))])),
      10000,
      'document.fonts.ready'
    );

    // Wait for async episode data bootstrap (supports Classic, Factora SVG, and Manifest layouts)
    await withTimeout(
      page.waitForFunction(() => {
        const hasSeek = typeof window.seekTime === 'function' || typeof window.__seekTo === 'function';
        if (!hasSeek) return false;
        if (window.__ready === false) return false;
        const svgLayer = document.getElementById('svg-layer');
        if (svgLayer && !(svgLayer.innerHTML || '').includes('<svg')) return false;
        const st = document.getElementById('statusText');
        if (st && !(st.textContent.includes('Ready') || st.textContent.includes('scenes'))) return false;
        return true;
      }, { timeout: 20000 }),
      22000,
      'wait for episode data ready'
    );

    const check = await withTimeout(
      page.evaluate(() => {
        const seekApi = typeof window.seekTime === 'function'
          ? 'window.seekTime'
          : (typeof window.__seekTo === 'function' ? 'window.__seekTo' : null);
        const origSeek = seekApi === 'window.seekTime'
          ? window.seekTime
          : (seekApi === 'window.__seekTo' ? window.__seekTo : null);
        const bnOk = document.fonts.check("700 24px 'Noto Sans Bengali'", 'বাংলা');
        const montOk = document.fonts.check("700 24px 'Montserrat'", 'FACTORA');
        if (origSeek) {
          // Wrap seek function to guarantee synchronous layout flush before CDP screenshot
          window.__ultraSeek = (t) => {
            origSeek(t);
            void document.documentElement.offsetHeight;
          };
        }
        return { seekApi, bnOk, montOk };
      }),
      10000,
      'setup window.__ultraSeek'
    );
    if (!check.seekApi) throw new Error('Neither window.seekTime nor window.__seekTo found in page!');
    if (pageErrors.length) {
      throw new Error(`Page JS errors during load: ${pageErrors.join(' | ')}`);
    }
    const loadSec = (Date.now() - tLoad0) / 1000;
    log(`Page loaded & fonts ready in ${loadSec.toFixed(2)}s (seek=${check.seekApi}, Montserrat=${check.montOk}, NotoBengali=${check.bnOk})`);

    const cdp = await context.newCDPSession(page);
    const capParams = { format: 'png', optimizeForSpeed: true };

    // Warmup seek + probe optimizeForSpeed support
    const tFirst = Math.min(info.start_frame / info.fps, info.meta_dur);
    await withTimeout(
      cdp.send('Runtime.evaluate', { expression: `window.__ultraSeek(${tFirst.toFixed(6)});0` }),
      10000,
      'warmup seek'
    );
    let probePng;
    try {
      probePng = await withTimeout(cdp.send('Page.captureScreenshot', capParams), 15000, 'probe screenshot');
    } catch (e) {
      delete capParams.optimizeForSpeed;
      probePng = await withTimeout(cdp.send('Page.captureScreenshot', capParams), 15000, 'probe screenshot fallback');
    }
    const probeBytes = Buffer.from(probePng.data, 'base64').length;
    log(`Preflight capture OK (${(probeBytes / 1024).toFixed(1)} KB lossless PNG) -> FFmpeg BT.709 yuv420p intermediate (CRF=${crf}, preset=${preset}, ${info.fps}fps)`);

    // 3. Direct PNG pipe -> accurate RGB-to-BT.709 yuv420p fast intermediate slice (re-encoded to YouTube master in Stage 3)
    const ffArgs = [
      '-y', '-v', 'error',
      '-f', 'image2pipe', '-vcodec', 'png', '-framerate', String(info.fps), '-i', '-',
      '-vf', 'scale=in_range=full:out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv',
      '-c:v', 'libx264', '-preset', preset, '-crf', crf,
      '-pix_fmt', 'yuv420p',
      '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv',
      '-bf', '0', '-g', String(info.fps * 2),
      '-movflags', '+write_colr',
      outMp4,
    ];
    ff = spawn('ffmpeg', ffArgs, { stdio: ['pipe', 'ignore', errFd] });
    const ffExitPromise = once(ff, 'close');

    // 4. Frame-exact render loop
    const tRen0 = Date.now();
    const total = info.slice_frames;
    const reportEvery = Math.max(60, Math.floor(total / 6));
    for (let i = 0; i < total; i++) {
      const f = info.start_frame + i;
      const t = Math.min(f / info.fps, info.meta_dur);
      await withTimeout(
        cdp.send('Runtime.evaluate', { expression: `window.__ultraSeek(${t.toFixed(6)});0` }),
        10000,
        `seek frame ${f}`
      );
      const shot = await withTimeout(
        cdp.send('Page.captureScreenshot', capParams),
        15000,
        `capture frame ${f}`
      );
      const buf = Buffer.from(shot.data, 'base64');
      if (!ff.stdin.write(buf)) {
        await once(ff.stdin, 'drain');
      }
      const done = i + 1;
      if (done % reportEvery === 0 || done === total) {
        const dt = Math.max(0.01, (Date.now() - tRen0) / 1000);
        log(`Frames ${done}/${total} (${Math.round((done * 100) / total)}%) | ${(done / dt).toFixed(2)} fps`);
      }
    }

    ff.stdin.end();
    const [rc] = await ffExitPromise;
    if (errFdOpen) { fs.closeSync(errFd); errFdOpen = false; }
    const errTxt = fs.existsSync(errLogPath) ? fs.readFileSync(errLogPath, 'utf8').trim() : '';
    if (fs.existsSync(errLogPath)) fs.unlinkSync(errLogPath);
    if (rc !== 0) throw new Error(`FFmpeg exited rc=${rc}: ${errTxt}`);

    const actualFrames = Number(
      execFileSync('ffprobe', [
        '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=nb_frames',
        '-of', 'default=noprint_wrappers=1:nokey=1', outMp4,
      ], { encoding: 'utf8' }).trim()
    );
    if (actualFrames !== total) {
      throw new Error(`Frame count mismatch: expected=${total}, actual=${actualFrames}`);
    }

    const renderSec = (Date.now() - tRen0) / 1000;
    const sizeMb = fs.statSync(outMp4).size / 1e6;
    const meta = {
      ...info,
      browser_engine: browserEngine,
      browser_version: browser.version(),
      crf: Number(crf),
      preset,
      launch_s: Number(launchSec.toFixed(2)),
      load_s: Number(loadSec.toFixed(2)),
      render_s: Number(renderSec.toFixed(2)),
      total_s: Number(((Date.now() - tStart) / 1000).toFixed(2)),
      eff_fps: Number((total / Math.max(0.01, renderSec)).toFixed(2)),
      size_mb: Number(sizeMb.toFixed(2)),
    };
    fs.writeFileSync(outMeta, JSON.stringify(meta, null, 2));
    log(`SLICE COMPLETE: ${total}f in ${renderSec.toFixed(1)}s (${meta.eff_fps} fps) | ${sizeMb.toFixed(2)} MB`);
  } finally {
    if (errFdOpen) { try { fs.closeSync(errFd); } catch {} errFdOpen = false; }
    if (browser) await browser.close().catch(() => {});
    server.close();
  }
}

main().catch((err) => {
  console.error('FATAL:', err?.stack || err);
  process.exit(1);
});
