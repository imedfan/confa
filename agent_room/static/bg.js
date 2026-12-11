// Фон «киберлужа»: поле символов, которое медленно течёт само и расходится кругами от указателя.
(() => {
  const canvas = document.getElementById('bg');
  if (!canvas || !canvas.getContext) return;
  const ctx = canvas.getContext('2d');
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  const RAMP = ' .·::;-~=+<>*x#%@';
  const RARE = '01{}[]/\\λ$&';
  const ALPHAS = [0.13, 0.18, 0.24, 0.31, 0.4, 0.5, 0.62, 0.75];
  // оттенки: серый, мясо, бирюза, фиолет; на светлой теме символы темнее и прозрачнее
  const PALETTES = {
    dark: { hues: ['241,233,230', '255,84,104', '69,224,192', '155,123,255'], alpha: 1 },
    light: { hues: ['58,44,51', '227,38,63', '18,164,135', '123,92,240'], alpha: 0.55 },
  };
  let STYLES = [];

  function paint() {
    const p = PALETTES[document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'];
    STYLES = p.hues.map(h => ALPHAS.map(a => 'rgba(' + h + ',' + (a * p.alpha).toFixed(3) + ')'));
  }
  const FRAME_MS = 1000 / 30;

  let W = 0;
  let H = 0;
  let cellW = 14.4;
  let cellH = 20;
  let cols = 0;
  let rows = 0;
  let noise = new Float32Array(0);
  let rare = [];
  let hueMap = new Uint8Array(0);
  let lastFrame = 0;

  const pointer = { x: 0, y: 0, tx: 0, ty: 0, lastMove: -1e9, lastRipple: 0 };
  const ripples = [];

  function rnd(seed) {
    let s = seed >>> 0;
    return () => {
      s = (s * 1664525 + 1013904223) >>> 0;
      return s / 4294967296;
    };
  }

  function resize() {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = window.innerWidth;
    H = window.innerHeight;
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    canvas.style.width = W + 'px';
    canvas.style.height = H + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const small = W < 700;
    cellW = small ? 12 : 14.4;
    cellH = small ? 17 : 20;
    cols = Math.ceil(W / cellW) + 1;
    rows = Math.ceil(H / cellH) + 1;
    const n = cols * rows;
    const r = rnd(7);
    noise = new Float32Array(n);
    hueMap = new Uint8Array(n);
    rare = new Array(n);
    for (let i = 0; i < n; i++) {
      noise[i] = (r() - 0.5) * 0.1;
      rare[i] = r() < 0.012 ? RARE[Math.floor(r() * RARE.length)] : null;
      const cx = (i % cols) / cols;
      const cy = Math.floor(i / cols) / rows;
      // цветовые «лужи»: красная слева снизу, бирюзовая справа снизу, фиолетовая сверху справа
      const red = Math.max(0, 1 - Math.hypot(cx - 0.18, cy - 0.85) / 0.55);
      const teal = Math.max(0, 1 - Math.hypot(cx - 0.85, cy - 0.8) / 0.45);
      const violet = Math.max(0, 1 - Math.hypot(cx - 0.75, cy - 0.12) / 0.4);
      const pick = r();
      if (pick < red * 0.7) hueMap[i] = 1;
      else if (pick < red * 0.7 + teal * 0.6) hueMap[i] = 2;
      else if (pick < red * 0.7 + teal * 0.6 + violet * 0.5) hueMap[i] = 3;
      else hueMap[i] = 0;
    }
    if (!pointer.x && !pointer.y) {
      pointer.x = pointer.tx = W * 0.72;
      pointer.y = pointer.ty = H * 0.7;
    }
    ctx.font = '600 ' + (small ? 12 : 13) + 'px "JetBrains Mono", ui-monospace, Menlo, monospace';
    ctx.textBaseline = 'top';
  }

  function addRipple(x, y, t) {
    ripples.push({ x, y, t0: t });
    if (ripples.length > 5) ripples.shift();
  }

  function draw(t) {
    const phase = t * 0.00022;
    const idle = t - pointer.lastMove > 3500;
    if (idle) {
      // указателя нет — «капля» бродит сама
      pointer.tx = W * (0.5 + 0.36 * Math.sin(t * 0.00011));
      pointer.ty = H * (0.55 + 0.32 * Math.sin(t * 0.00017 + 1.3));
      if (t - pointer.lastRipple > 2600) {
        addRipple(pointer.x, pointer.y, t);
        pointer.lastRipple = t;
      }
    }
    pointer.x += (pointer.tx - pointer.x) * 0.12;
    pointer.y += (pointer.ty - pointer.y) * 0.12;

    for (let k = ripples.length - 1; k >= 0; k--) {
      if (t - ripples[k].t0 > 2600) ripples.splice(k, 1);
    }

    ctx.clearRect(0, 0, W, H);

    const buckets = new Map();
    const R = Math.min(240, Math.max(W, H) * 0.2);
    for (let r = 0; r < rows; r++) {
      const yy = r * cellH;
      const fy = r * 0.16;
      for (let c = 0; c < cols; c++) {
        const i = r * cols + c;
        const xx = c * cellW;
        const fx = c * 0.11;
        let v =
          Math.sin(fx + Math.sin(fy * 0.7 + phase) * 1.8) +
          Math.sin(fy * 1.1 + Math.cos(fx * 0.6 - phase) * 1.6) +
          Math.sin((fx + fy) * 0.45 + phase * 2) * 0.8;
        v = (v + 3.6) / 7.2;
        v = v * v * 1.25 + noise[i];

        const dx = xx - pointer.x;
        const dy = yy - pointer.y;
        const d = Math.sqrt(dx * dx + dy * dy);
        const near = d < R ? 1 - d / R : 0;
        let ring = 0;
        for (const rp of ripples) {
          const age = Math.max(0, t - rp.t0);
          const rr = age * 0.22;
          const rd = Math.hypot(xx - rp.x, yy - rp.y) - rr;
          if (rd > -30 && rd < 30) {
            ring = Math.max(ring, (1 - Math.abs(rd) / 30) * (1 - age / 2600));
          }
        }
        v += near * near * 0.55 + ring * 0.45;
        if (v <= 0.02) continue;
        if (v > 1) v = 1;
        let ch = RAMP[Math.floor(v * (RAMP.length - 1))];
        if (ch === ' ') continue;
        if (rare[i]) ch = rare[i];
        const hot = near * near + ring;
        const hue = hot > 0.18 ? 1 : hueMap[i];
        let lvl = Math.floor(v * 5) + Math.round(hot * 3);
        if (lvl > ALPHAS.length - 1) lvl = ALPHAS.length - 1;
        const style = STYLES[hue][lvl];
        let list = buckets.get(style);
        if (!list) {
          list = [];
          buckets.set(style, list);
        }
        list.push(ch, xx, yy);
      }
    }
    for (const [style, list] of buckets) {
      ctx.fillStyle = style;
      for (let k = 0; k < list.length; k += 3) ctx.fillText(list[k], list[k + 1], list[k + 2]);
    }

    for (const rp of ripples) {
      const age = Math.max(0, t - rp.t0);
      const a = 1 - age / 2600;
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = 'rgba(227,38,63,' + 0.35 * a + ')';
      ctx.beginPath();
      ctx.arc(rp.x, rp.y, Math.max(0, age * 0.22), 0, Math.PI * 2);
      ctx.stroke();
      ctx.strokeStyle = 'rgba(69,224,192,' + 0.14 * a + ')';
      ctx.beginPath();
      ctx.arc(rp.x, rp.y, Math.max(0, age * 0.22 * 1.7), 0, Math.PI * 2);
      ctx.stroke();
    }

    const glow = ctx.createRadialGradient(pointer.x, pointer.y, 0, pointer.x, pointer.y, R);
    glow.addColorStop(0, 'rgba(227,38,63,0.12)');
    glow.addColorStop(1, 'rgba(227,38,63,0)');
    ctx.fillStyle = glow;
    ctx.fillRect(pointer.x - R, pointer.y - R, R * 2, R * 2);
  }

  // Время кадра и время ряби берём из одной шкалы — performance.now().
  function loop() {
    const t = performance.now();
    if (t - lastFrame >= FRAME_MS) {
      lastFrame = t;
      draw(t);
    }
    requestAnimationFrame(loop);
  }

  document.addEventListener('themechange', () => {
    paint();
    if (reduceMotion) draw(4000);
  });
  window.addEventListener('resize', () => {
    resize();
    if (reduceMotion) draw(performance.now());
  });
  window.addEventListener('pointermove', e => {
    const t = performance.now();
    pointer.tx = e.clientX;
    pointer.ty = e.clientY;
    pointer.lastMove = t;
    if (t - pointer.lastRipple > 900) {
      addRipple(e.clientX, e.clientY, t);
      pointer.lastRipple = t;
    }
  });
  window.addEventListener('pointerdown', e => {
    addRipple(e.clientX, e.clientY, performance.now());
  });

  paint();
  resize();
  if (reduceMotion) {
    draw(4000);
  } else {
    requestAnimationFrame(loop);
  }
})();
