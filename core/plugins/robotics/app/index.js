// The Robotics page: pick a robot, see it on its map, drive it by hand, mark and name places, send it.
// One socket (/ws/plugin/robotics/live) carries everything live; the map picture and the navigator's
// switch are plain requests. A robot's tabs come from its add-on ("tabs"); "map" is the one built here.

const API = '/api/plugin/robotics';
const FACES = ['as marked', 'north', 'east', 'south', 'west'];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export function render(container) {
    if (!document.getElementById('rb-css')) {
        const link = Object.assign(document.createElement('link'), { id: 'rb-css', rel: 'stylesheet', href: '/plugin-web/robotics/app/app.css' });
        document.head.appendChild(link);
    }
    container.innerHTML = `
      <div class="rb">
        <div class="rb-top">
          <select class="rb-robot" title="Which robot"></select>
          <span class="rb-words">Connecting...</span>
          <span class="rb-chip rb-fit" style="display:none" title="How well what its lidar sees lies on the map where it thinks it is. Low and falling: it may be somewhere else."></span>
          <span class="rb-chip rb-batt" style="display:none"></span>
          <span class="rb-chip rb-pad" style="display:none"></span>
          <button class="rb-camera" style="display:none" title="See through its camera, small, in the corner of the map. The robot sounds a tone when it starts.">Camera: off</button>
          <button class="rb-power" title="Its navigator: the map, go-to and driving from this page">Navigator</button>
          <button class="rb-free" style="display:none" title="Let it drive again">Free</button>
          <button class="stop rb-stop" title="Stop it now. It stays stopped until Free.">STOP</button>
        </div>
        <div class="rb-tabs"></div>
        <div class="rb-body">
          <div class="rb-mapwrap">
            <canvas tabindex="0"></canvas>
            <img class="rb-cam" alt="">
            <div class="rb-note"></div>
            <div class="rb-hint">Click the map, then W S drive, A D turn, Q E slide, Space STOP. Double-click floor: go there. Wheel: zoom. Drag: move the map.</div>
          </div>
          <aside class="rb-side">
            <div><h4>Places</h4><div class="rb-places"></div>
              <div class="rb-row" style="margin-top:8px"><input type="text" class="rb-name" maxlength="40" placeholder="Name of this spot"><button class="rb-mark" title="Mark where it stands, facing as it faces">Mark here</button></div>
              <div class="rb-small">A place keeps the way the robot faced when it was marked. Marking a name again moves the place.</div></div>
            <div><h4>Compass</h4><div class="rb-compass rb-small"></div>
              <button class="rb-south" style="margin-top:6px" title="Drive it to face south, then press this">It faces south now</button></div>
            <div><h4>Learning the house</h4>
              <button class="rb-learn" title="What its lidar sees is drawn into the map while you drive it. Half speed.">Learn while I drive: off</button>
              <button class="rb-auto" style="margin-top:6px" title="It goes to the map's open edges by itself, one after another, and draws what it finds. Every stop still stops it.">Explore by itself: off</button>
              <button class="rb-unlearn" style="margin-top:6px" title="Put the map back to how it was when the last learning session began">Undo the last learning</button>
              <div class="rb-small" style="margin:6px 0 10px">Off, the map is finished: the robot only finds itself on it. Learning draws on it; a copy is kept first. By itself it needs doors to the outside and to stairs shut: its lidar cannot see a drop.</div>
              <h4>The map</h4>
              <button class="rb-erase" style="margin-top:6px" title="A wall on the map that is not there: press this, then drag a box over it on the map">Erase a wall</button>
              <button class="rb-here" style="margin-top:6px" title="Say where it stands: press this, then press on its real spot on the map and drag the way it faces">It is here</button>
              <button class="rb-find" style="margin-left:6px" title="It is not where the arrow is: forget that and look again. It may turn once on the spot.">Find itself again</button>
</div>
            <div><h4>Where it stands</h4>
              <div class="rb-row"><button class="rb-turn" data-deg="90" title="Turn 90 degrees to its left, on the spot">↺ Left 90</button>
                <button class="rb-turn" data-deg="-90" title="Turn 90 degrees to its right, on the spot">Right 90 ↻</button>
                <button class="rb-turn" data-deg="180" title="Turn round, on the spot">Around</button></div>
              <div class="rb-row" style="margin-top:6px"><select class="rb-gesture" style="flex:1" title="Its gestures"></select>
                <button class="rb-play" title="Do the gesture now. It wants a little clear floor around it.">Do it</button></div>
              <div class="rb-small">Sapphire has the same: face, turn, gesture, and a look all around (panorama).</div></div>
            <div><h4>Driving by hand</h4>
              <div class="rb-row"><span>Speed</span><input type="range" class="rb-speed" min="20" max="100" value="60" style="flex:1"><span class="rb-speedv">60%</span></div>
              <div class="rb-small rb-padhelp">A game controller on this computer drives too: left stick drive and slide, right stick turn, B stop, START free, X mark.</div></div>
          </aside>
        </div>
        <div class="rb-empty" style="display:none"></div>
      </div>`;
    const $ = sel => container.querySelector(sel);
    const canvas = $('canvas'), ctx = canvas.getContext('2d');
    const R = {};                                       // device id -> {info, pose, pts, path, map, view}
    let cur = localStorage.getItem('rb-robot') || '', ws = null, alive = true, dirty = true, picked = '', retry = 500;
    let env = '', bodies = [], noteTimer = 0, keys = new Set(), wasMoving = false, padWas = {}, listKey = '', barAt = 0;
    const robot = () => R[cur];
    const send = m => { if (ws && ws.readyState === 1) ws.send(JSON.stringify({ robot: cur, ...m })); };

    function camera(on) {                              // its camera in the corner of the map: an <img> shows the stream by itself
        const img = $('.rb-cam'), r = robot();
        on = !!(on && r && r.info && r.info.camera);
        img.onerror = on ? () => { camera(false); note('Its camera gave no moving picture (is the robot on, and does its satellite have the stream door?)'); } : null;
        img.src = on ? `/api/devices/${encodeURIComponent(cur)}/camera/stream?fps=5&t=${Date.now()}` : '';
        if (!on) img.removeAttribute('src');
        img.style.display = on ? 'block' : 'none';
        const b = $('.rb-camera');
        b.textContent = on ? 'Camera: on' : 'Camera: off'; b.classList.toggle('on', on); b.dataset.on = on ? '1' : '';
    }

    function note(text) {
        const el = $('.rb-note');
        el.textContent = text; el.style.display = 'block';
        clearTimeout(noteTimer); noteTimer = setTimeout(() => { el.style.display = 'none'; }, 6000);
    }

    // ---- the socket
    function connect() {
        if (!alive) return;
        ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/plugin/robotics/live`);
        ws.onmessage = e => { retry = 500; heard(JSON.parse(e.data)); };      // a socket that opens and is closed at once (the plugin is off) must not be dialled twice a second
        ws.onclose = () => { if (alive) { $('.rb-words').textContent = 'The line to Sapphire dropped. Connecting again...'; setTimeout(connect, retry); retry = Math.min(retry * 2, 8000); } };
    }

    function adopt(info) {
        const r = R[info.id] || (R[info.id] = { pose: null, pts: null, path: [], map: null, mapV: -1, view: null });
        r.info = info;
        if (!info.placed) { r.pose = null; r.pts = null; }
        else if (info.pose) r.pose = info.pose;
        if (!(info.nav && info.nav.state === 'going')) r.path = [];
        if (info.map_v !== r.mapV && info.map_v) loadMap(info.id, info.map_v);
    }

    function heard(m) {
        if (m.t === 'fleet') {
            const ids = m.robots.map(r => r.id);
            Object.keys(R).forEach(id => { if (!ids.includes(id)) delete R[id]; });
            m.robots.forEach(adopt);
            if (!R[cur]) cur = ids[0] || '';
            roster();
        } else if (m.t === 'state') {
            adopt(m);
            if (m.id === cur) bar();
        } else if (m.t === 'pose') {
            const r = R[m.robot];
            if (r) { r.pose = m.placed ? m.pose : null; r.pts = m.pts || (m.placed ? r.pts : null); if (r.info) { r.info.batt = m.batt; r.info.fit = m.fit; } }
            if (m.robot === cur && Date.now() - barAt > 5000) bar();
        } else if (m.t === 'path') {
            if (R[m.robot]) R[m.robot].path = m.pts || [];
        } else if (m.t === 'note') {
            note(m.text);
        }
        dirty = true;
    }

    // ---- the map picture
    async function loadMap(id, v) {
        const r = R[id];
        r.mapV = v;
        try {
            const meta = await (await fetch(`${API}/mapinfo/${id}?v=${v}`)).json();
            if (meta.error) return;
            const img = new Image();
            img.onload = () => {
                const c = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height }), g = c.getContext('2d');
                g.drawImage(img, 0, 0);
                const d = g.getImageData(0, 0, c.width, c.height), p = d.data;
                for (let k = 0; k < p.length; k += 4) {         // grey levels to colours: never seen, floor, wall
                    const v8 = p[k];
                    if (v8 < 64) p[k + 3] = 0;
                    else if (v8 < 200) { p[k] = 29; p[k + 1] = 40; p[k + 2] = 58; p[k + 3] = 255; }
                    else { p[k] = 150; p[k + 1] = 195; p[k + 2] = 255; p[k + 3] = 255; }
                }
                g.putImageData(d, 0, 0);
                r.map = { c, meta };
                if (!r.view) fit(r);
                dirty = true;
            };
            img.src = `${API}/map/${id}?v=${v}`;
        } catch (e) { /* the next map message tries again */ }
    }

    function fit(r) {
        const m = r.map.meta, w = canvas.clientWidth || 800, h = canvas.clientHeight || 600;
        const s = Math.min(w / m.w, h / m.h) * 0.95;
        r.view = { s, ox: (w - m.w * s) / 2, oy: (h - m.h * s) / 2 };
    }

    // a spot on the map (mm) <-> a point on the canvas. Ahead (x) is up, left (y) is left.
    const toScreen = (r, x, y) => { const m = r.map.meta, v = r.view; return [v.ox + (m.org - y / m.res - m.j0) * v.s, v.oy + (m.org - x / m.res - m.i0) * v.s]; };
    const toWorld = (r, sx, sy) => { const m = r.map.meta, v = r.view; return [(m.org - ((sy - v.oy) / v.s + m.i0)) * m.res, (m.org - ((sx - v.ox) / v.s + m.j0)) * m.res]; };
    const dirOf = th => [-Math.sin(th), -Math.cos(th)];           // a heading on the map as a direction on the canvas

    function draw() {
        if (!alive) return;
        requestAnimationFrame(draw);
        const w = canvas.clientWidth, h = canvas.clientHeight, dpr = window.devicePixelRatio || 1;
        if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); dirty = true; }
        if (!dirty) return;
        dirty = false;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);
        const r = robot();
        if (!r || !r.map || !r.view) {
            ctx.fillStyle = '#8fa3bf'; ctx.font = '15px sans-serif'; ctx.textAlign = 'center';
            ctx.fillText(r && r.info && r.info.on ? 'No map picture yet. A new map appears as it drives.' : 'Its navigator is off.', w / 2, h / 2);
            return;
        }
        const v = r.view, info = r.info || {};
        ctx.imageSmoothingEnabled = v.s < 1.5;
        ctx.drawImage(r.map.c, v.ox, v.oy, r.map.c.width * v.s, r.map.c.height * v.s);
        if (r.pts) {                                              // what the lidar sees right now
            ctx.fillStyle = '#ffcf5a';
            for (let k = 0; k < r.pts.length; k += 2) { const [sx, sy] = toScreen(r, r.pts[k], r.pts[k + 1]); ctx.fillRect(sx - 1, sy - 1, 2.5, 2.5); }
        }
        if (r.path.length > 1) {
            ctx.strokeStyle = '#5dffa0'; ctx.lineWidth = 2; ctx.beginPath();
            r.path.forEach((p, k) => { const [sx, sy] = toScreen(r, p[0], p[1]); k ? ctx.lineTo(sx, sy) : ctx.moveTo(sx, sy); });
            ctx.stroke();
        }
        const nav = info.nav;
        if (nav && nav.state === 'going' && nav.x != null) {
            const [gx, gy] = toScreen(r, nav.x, nav.y);
            ctx.strokeStyle = '#5dffa0'; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(gx, gy, 9, 0, 7); ctx.stroke();
        }
        ctx.font = '13px sans-serif'; ctx.textAlign = 'left';
        (info.pins || []).forEach(p => {                           // places: a diamond, a tick for the way to face, the name
            const [sx, sy] = toScreen(r, p[0], p[1]), sel = p[3] === picked;
            ctx.fillStyle = sel ? '#ffffff' : '#ffd24a'; ctx.strokeStyle = '#000'; ctx.lineWidth = 1;
            ctx.beginPath(); ctx.moveTo(sx, sy - 7); ctx.lineTo(sx + 7, sy); ctx.lineTo(sx, sy + 7); ctx.lineTo(sx - 7, sy); ctx.closePath(); ctx.fill(); ctx.stroke();
            if (p[2] != null) { const [dx, dy] = dirOf(p[2]); ctx.strokeStyle = ctx.fillStyle; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(sx + dx * 7, sy + dy * 7); ctx.lineTo(sx + dx * 17, sy + dy * 17); ctx.stroke(); }
            ctx.fillStyle = '#000'; ctx.fillText(p[3], sx + 11, sy + 5); ctx.fillStyle = sel ? '#ffffff' : '#ffe9a6'; ctx.fillText(p[3], sx + 10, sy + 4);
        });
        if (r.pose) {                                             // the robot: an arrowhead, red when it is stopped
            const [sx, sy] = toScreen(r, r.pose[0], r.pose[1]), [dx, dy] = dirOf(r.pose[2]), n = Math.max(9, 180 / r.map.meta.res * v.s);
            ctx.fillStyle = info.killed ? '#ff5964' : '#5db4ff'; ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.5;
            ctx.beginPath(); ctx.moveTo(sx + dx * n, sy + dy * n); ctx.lineTo(sx - dx * n * 0.7 - dy * n * 0.65, sy - dy * n * 0.7 + dx * n * 0.65);
            ctx.lineTo(sx - dx * n * 0.3, sy - dy * n * 0.3); ctx.lineTo(sx - dx * n * 0.7 + dy * n * 0.65, sy - dy * n * 0.7 - dx * n * 0.65); ctx.closePath(); ctx.fill(); ctx.stroke();
        }
        if (arrow) {
            ctx.strokeStyle = '#5dffa0'; ctx.fillStyle = '#5dffa0'; ctx.lineWidth = 3;
            ctx.beginPath(); ctx.arc(arrow[0], arrow[1], 6, 0, 7); ctx.fill();
            ctx.beginPath(); ctx.moveTo(arrow[0], arrow[1]); ctx.lineTo(arrow[2], arrow[3]); ctx.stroke();
        }
        if (box) { ctx.strokeStyle = '#ff5964'; ctx.lineWidth = 2; ctx.setLineDash([6, 4]); ctx.strokeRect(box[0], box[1], box[2] - box[0], box[3] - box[1]); ctx.setLineDash([]); }
        if (info.north != null) {                                 // the compass, top right
            const [dx, dy] = dirOf(info.north), cx = w - 38, cy = 38;
            ctx.strokeStyle = '#dfe7f5'; ctx.fillStyle = '#dfe7f5'; ctx.lineWidth = 2;
            ctx.beginPath(); ctx.arc(cx, cy, 24, 0, 7); ctx.stroke();
            ctx.beginPath(); ctx.moveTo(cx - dx * 16, cy - dy * 16); ctx.lineTo(cx + dx * 16, cy + dy * 16); ctx.stroke();
            ctx.textAlign = 'center'; ctx.font = 'bold 13px sans-serif'; ctx.fillText('N', cx + dx * 34, cy + dy * 34 + 5);
        }
    }

    // ---- the bar, the tabs, the side
    function roster() {
        const ids = Object.keys(R), empty = $('.rb-empty');
        $('.rb-body').style.display = ids.length ? '' : 'none';
        empty.style.display = ids.length ? 'none' : '';
        if (!ids.length) {
            empty.innerHTML = `<h3>No robot yet</h3><p>A robot is a device. ${bodies.length ? '' : 'First turn on a robot add-on in Settings &gt; Plugins (for example <b>HiWonder JetAuto</b>). Then: '}
              System &gt; Devices: open your robot's satellite, <b>Connections</b>, and add its wheels (or add it as a new device). It then shows up here.</p>`;
            $('.rb-words').textContent = '';
        }
        const sel = $('.rb-robot');
        sel.innerHTML = ids.map(id => `<option value="${esc(id)}">${esc(R[id].info.label)}</option>`).join('');
        sel.value = cur; sel.style.display = ids.length ? '' : 'none';
        bar();
    }

    function bar() {
        const r = robot(), info = r && r.info;
        if (!info) return;
        const words = $('.rb-words');
        words.textContent = info.words.charAt(0).toUpperCase() + info.words.slice(1) + (env && env !== 'ready' && !info.on ? `  (Robotics' own environment is ${env}: Settings > Plugins > Robotics)` : '');
        words.classList.toggle('bad', !!info.killed);
        const batt = $('.rb-batt');
        batt.style.display = info.batt ? '' : 'none';
        batt.textContent = info.batt ? `Battery ${info.pct}%  ${(info.batt / 1000).toFixed(1)} V` : '';
        batt.classList.toggle('low', info.pct != null && info.pct < 20);
        const fitEl = $('.rb-fit'), sure = info.placed ? Math.round((info.fit || 0) * 100) : null;
        fitEl.style.display = sure == null ? 'none' : '';
        fitEl.textContent = sure == null ? '' : `On the map: ${sure}%`;
        fitEl.classList.toggle('low', sure != null && sure < 45);
        const pad = $('.rb-pad');
        pad.style.display = info.driver ? '' : 'none';
        pad.textContent = info.driver ? `Driving: ${info.driver === 'ros' ? 'the navigator' : info.driver === 'page' ? 'this page' : info.driver}` : '';
        const power = $('.rb-power');
        power.textContent = info.on ? 'Navigator: on' : 'Navigator: off'; power.classList.toggle('on', !!info.on);
        $('.rb-free').style.display = info.killed ? '' : 'none';
        $('.rb-camera').style.display = info.camera ? '' : 'none';
        const auto = !!(info.learn && info.learn.auto), byHand = !!info.learn && !auto;
        $('.rb-learn').textContent = 'Learn while I drive: ' + (byHand ? 'ON' : 'off'); $('.rb-learn').classList.toggle('on', byHand);
        $('.rb-auto').textContent = 'Explore by itself: ' + (auto ? 'ON' : 'off'); $('.rb-auto').classList.toggle('on', auto);
        $('.rb-tabs').innerHTML = (info.tabs || ['map']).map((t, k) => `<button class="${k ? '' : 'sel'}">${esc(t.charAt(0).toUpperCase() + t.slice(1))}</button>`).join('');
        $('.rb-compass').textContent = info.north == null ? 'The map does not know north yet. Drive the robot to face south (down your hallway), then press the button. "Face south" in a go-to needs it.' : 'The map knows north (the ring on the map).';
        barAt = Date.now();
        const gest = $('.rb-gesture'), gkey = (info.gestures || []).join(',');
        if (gest.dataset.key !== gkey) { gest.dataset.key = gkey; gest.innerHTML = (info.gestures || []).map(g => `<option>${esc(g)}</option>`).join(''); }
        const pins = info.pins || [], key = JSON.stringify([info.id, pins, picked]);
        if (key === listKey) return;                             // a list drawn again would close a menu the person has open
        listKey = key;
        $('.rb-places').innerHTML = pins.length ? pins.map(p => `
            <div class="rb-place ${p[3] === picked ? 'sel' : ''}" data-name="${esc(p[3])}">
              <span class="rb-pname" title="Show on the map">${esc(p[3])}</span>
              <select class="rb-face" title="Which way to face there">${FACES.map(f => `<option>${f}</option>`).join('')}</select>
              <button class="go" data-do="go" title="Send it there">Go</button>
              <button data-do="rename" title="Rename">✎</button><button data-do="delete" title="Remove this place">✕</button>
            </div>`).join('') : '<div class="rb-small">No place marked yet. Drive it somewhere, type a name, Mark here.</div>';
    }

    // ---- hands
    $('.rb-robot').onchange = e => { camera(false); cur = e.target.value; localStorage.setItem('rb-robot', cur); picked = ''; bar(); dirty = true; };
    $('.rb-camera').onclick = e => camera(!e.currentTarget.dataset.on);
    $('.rb-stop').onclick = () => send({ a: 'kill' });
    $('.rb-free').onclick = () => send({ a: 'free' });
    $('.rb-south').onclick = () => send({ a: 'south' });
    container.querySelectorAll('.rb-turn').forEach(b => { b.onclick = () => send({ a: 'turn', deg: +b.dataset.deg }); });
    $('.rb-play').onclick = () => { if ($('.rb-gesture').value) send({ a: 'gesture', name: $('.rb-gesture').value }); };
    $('.rb-find').onclick = () => send({ a: 'find' });
    const learning = () => { const info = robot() && robot().info; return info && info.learn ? (info.learn.auto ? 'auto' : 'hand') : ''; };
    $('.rb-learn').onclick = () => send({ a: 'learn', on: learning() !== 'hand', auto: false });
    $('.rb-auto').onclick = () => {
        if (learning() === 'auto') return send({ a: 'learn', on: false });
        if (confirm('It will drive through the house by itself at half speed, to every open edge of its map.\n\nShut the doors to the outside and to any stairs first: it cannot see a drop. STOP, the wake word, or taking the sticks halts it.')) send({ a: 'learn', on: true, auto: true });
    };
    $('.rb-unlearn').onclick = () => { if (confirm('Put the map back to how it was when the last learning session began?')) send({ a: 'unlearn' }); };
    $('.rb-mark').onclick = () => { send({ a: 'mark', name: $('.rb-name').value.trim() }); $('.rb-name').value = ''; };
    $('.rb-name').onkeydown = e => { if (e.key === 'Enter') $('.rb-mark').click(); };
    $('.rb-speed').oninput = e => { $('.rb-speedv').textContent = e.target.value + '%'; };
    $('.rb-power').onclick = async () => {
        const info = robot() && robot().info;
        if (!info) return;
        const res = await fetch(`${API}/power`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]')?.content || '' },
                                                  body: JSON.stringify({ robot: info.id, on: !info.on }) });
        const out = await res.json().catch(() => ({}));
        if (!res.ok || out.error) note(out.error || 'The navigator did not take that.');
    };
    $('.rb-places').onclick = e => {
        const row = e.target.closest('.rb-place');
        if (!row) return;
        const name = row.dataset.name, what = e.target.dataset.do;
        if (what === 'go') { const face = row.querySelector('.rb-face').value; send({ a: 'go', place: name, face: face === 'as marked' ? '' : face }); }
        else if (what === 'delete') { if (confirm(`Remove the place "${name}"?`)) send({ a: 'delete', name }); }
        else if (what === 'rename') { const to = prompt('New name for this place:', name); if (to && to.trim()) send({ a: 'rename', was: name, name: to.trim() }); }
        else if (e.target.classList.contains('rb-pname')) { picked = picked === name ? '' : name; bar(); dirty = true; }
    };

    let drag = null, erasing = false, box = null;          // box: the eraser's rectangle while it is dragged, in canvas points
    let placing = false, arrow = null;                     // arrow: "it is here", from the spot pressed to where the drag points
    $('.rb-here').onclick = e => { placing = !placing; erasing = false; $('.rb-erase').classList.remove('on'); e.currentTarget.classList.toggle('on', placing); canvas.style.cursor = placing ? 'cell' : ''; if (placing) note('Press on the spot where it really stands and drag the way it faces.'); };
    const at = e => { const b = canvas.getBoundingClientRect(); return [e.clientX - b.left, e.clientY - b.top]; };
    $('.rb-erase').onclick = e => { erasing = !erasing; e.currentTarget.classList.toggle('on', erasing); canvas.style.cursor = erasing ? 'cell' : ''; if (erasing) note('Drag a box over the wall that is not there.'); };
    canvas.onmousedown = e => {
        canvas.focus();
        const r = robot(); if (!r || !r.view) return;
        if (placing) { const [x, y] = at(e); arrow = [x, y, x, y]; }
        else if (erasing) { const [x, y] = at(e); box = [x, y, x, y]; }
        else drag = { x: e.clientX, y: e.clientY, ox: r.view.ox, oy: r.view.oy };
    };
    const onMove = e => {
        const r = robot();
        if (arrow) { [arrow[2], arrow[3]] = at(e); dirty = true; }
        else if (box) { [box[2], box[3]] = at(e); dirty = true; }
        else if (drag && r && r.view) { r.view.ox = drag.ox + e.clientX - drag.x; r.view.oy = drag.oy + e.clientY - drag.y; dirty = true; }
    };
    const onUp = () => {
        const r = robot();
        if (box && r && r.map && Math.abs(box[2] - box[0]) > 4 && Math.abs(box[3] - box[1]) > 4) {
            const [x0, y0] = toWorld(r, box[0], box[1]), [x1, y1] = toWorld(r, box[2], box[3]);
            if (confirm('Erase every wall mark inside this box? (The map from before this start is kept.)')) send({ a: 'erase', x0, y0, x1, y1 });
        }
        if (arrow && r && r.map) {
            const [x, y] = toWorld(r, arrow[0], arrow[1]), dx = arrow[2] - arrow[0], dy = arrow[3] - arrow[1];
            if (Math.hypot(dx, dy) < 12) note('Drag from the spot in the direction it faces, so the arrow has a way to point.');
            else send({ a: 'here', x, y, th: Math.atan2(-dx, -dy) });       // the canvas direction (dx, dy) as a heading on the map: see dirOf
        }
        if (arrow) { arrow = null; placing = false; $('.rb-here').classList.remove('on'); canvas.style.cursor = ''; dirty = true; }
        if (box) { box = null; erasing = false; $('.rb-erase').classList.remove('on'); canvas.style.cursor = ''; dirty = true; }
        drag = null;
    };
    window.addEventListener('mousemove', onMove); window.addEventListener('mouseup', onUp);
    canvas.onwheel = e => {
        e.preventDefault();
        const r = robot(); if (!r || !r.view) return;
        const box = canvas.getBoundingClientRect(), mx = e.clientX - box.left, my = e.clientY - box.top, k = e.deltaY < 0 ? 1.2 : 1 / 1.2, v = r.view;
        const s = Math.max(0.2, Math.min(40, v.s * k));
        v.ox = mx - (mx - v.ox) * s / v.s; v.oy = my - (my - v.oy) * s / v.s; v.s = s; dirty = true;
    };
    canvas.ondblclick = e => {
        const r = robot(); if (!r || !r.map || !r.view) return;
        const box = canvas.getBoundingClientRect(), [x, y] = toWorld(r, e.clientX - box.left, e.clientY - box.top);
        send({ a: 'go', x: Math.round(x), y: Math.round(y) });
    };
    canvas.onkeydown = e => {
        const k = e.key.toLowerCase();
        if (k === ' ') { send({ a: 'kill' }); e.preventDefault(); }
        else if (k === 'enter') send({ a: 'free' });
        else if ('wasdqe'.includes(k) && k.length === 1) { keys.add(k); e.preventDefault(); }
    };
    canvas.onkeyup = e => keys.delete(e.key.toLowerCase());
    canvas.onblur = () => keys.clear();

    // ten times a second: the keys and the controller become one drive command
    const tick = setInterval(() => {
        const scale = $('.rb-speed').value / 100;
        let x = (keys.has('w') ? 1 : 0) - (keys.has('s') ? 1 : 0), y = (keys.has('q') ? 1 : 0) - (keys.has('e') ? 1 : 0), w = (keys.has('a') ? 1 : 0) - (keys.has('d') ? 1 : 0);
        const pad = [...(navigator.getGamepads ? navigator.getGamepads() : [])].find(p => p && p.connected && p.mapping === 'standard');
        if (pad) {
            const dead = v => Math.abs(v) < 0.15 ? 0 : (v - Math.sign(v) * 0.15) / 0.85;
            x += -dead(pad.axes[1]); y += -dead(pad.axes[0]); w += -dead(pad.axes[2]);
            const hit = k => { const now = pad.buttons[k] && pad.buttons[k].pressed, was = padWas[k]; padWas[k] = now; return now && !was; };
            if (hit(1)) send({ a: 'kill' });
            if (hit(9)) send({ a: 'free' });
            if (hit(2)) send({ a: 'mark', name: '' });
        }
        const clamp = v => Math.max(-1, Math.min(1, v)) * scale, moving = !!(x || y || w);
        if (moving || wasMoving) send({ a: 'v', x: clamp(x), y: clamp(y), w: clamp(w) });
        wasMoving = moving;
    }, 100);

    fetch(`${API}/robots`).then(r => r.json()).then(d => { env = d.env || ''; bodies = d.bodies || []; roster(); }).catch(() => {});
    connect();
    requestAnimationFrame(draw);

    return () => {
        alive = false;
        camera(false);
        clearInterval(tick); clearTimeout(noteTimer);
        window.removeEventListener('mousemove', onMove); window.removeEventListener('mouseup', onUp);
        if (ws) { try { ws.send(JSON.stringify({ robot: cur, a: 'v', x: 0, y: 0, w: 0 })); } catch (e) { /* closing anyway */ } ws.close(); }
    };
}
