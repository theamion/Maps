// The web app's part of the map (loaded by the map only in the web app, see
// holidaymap/render.py: window.holidayMap): jams, accidents and closures
// from /api/traffic drawn on their segments, the trip (overview or a
// destination, kept by the server) and the small column of buttons under
// the reload button. Changing this file needs no build: reload the page.
(function () {
  const H = window.holidayMap;
  if (!H) return;
  function startTraffic(url) {
    const NS = 'http://www.w3.org/2000/svg';
    const svgEl = H.stage.querySelector('svg');
    const layer = document.createElementNS(NS, 'g');
    layer.setAttribute('id', 'trafficLayer');
    svgEl.appendChild(layer);
    const byEid = {};
    H.SEGMENTS_GEO.forEach(s => { byEid[s.eid] = s; });
    const COLOUR = { 'file': '#D32F2F', 'afsluiting': '#6A1B9A' };
    const btn = document.createElement('button');
    btn.id = 'trafficToggle';
    btn.className = 'active';
    btn.textContent = '\u{1F6A7}';
    btn.title = 'Files en afsluitingen aan/uit';
    const gps = document.getElementById('gpsToggle');
    gps.parentNode.insertBefore(btn, gps.nextSibling);
    btn.onclick = function() {
      this.classList.toggle('active');
      layer.style.display = this.classList.contains('active') ? '' : 'none';
      if (!this.classList.contains('active')) info.style.display = 'none';
    };
    const info = document.createElement('div');
    info.id = 'trafficInfo';
    info.style.cssText = 'position:fixed;left:8px;right:8px;bottom:12px;z-index:20;display:none;max-width:460px;'
      + 'background:#fff;border:1px solid #9AA9C2;border-radius:10px;padding:10px 12px;font:14px/1.4 system-ui,sans-serif;'
      + 'color:#1B3A6B;box-shadow:0 4px 14px rgba(0,0,0,.25)';
    document.body.appendChild(info);
    info.addEventListener('click', () => { info.style.display = 'none'; });
    document.addEventListener('pointerdown', (e) => {
      if (info.style.display === 'block' && !info.contains(e.target) && !(e.target.closest && e.target.closest('.tmark')))
        info.style.display = 'none';
    });
    function esc(t) { return String(t == null ? '' : t).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[c]); }
    function show(it, attribution) {
      const since = it.since ? new Date(it.since) : null;
      info.innerHTML = '<b>' + esc(it.title || it.kind) + '</b>'
        + (it.where ? '<br>' + esc(it.where) : '')
        + (it.text ? '<br>' + esc(it.text) : '')
        + (it.km != null ? '<br><small><b>over ' + Math.round(it.km) + ' km, daar rond '
            + new Date(it.eta * 1000).toLocaleTimeString('nl-NL', { hour: '2-digit', minute: '2-digit' }) + '</b></small>' : '')
        + (since && !isNaN(since) ? '<br><small>sinds ' + since.toLocaleString('nl-NL', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) + '</small>' : '')
        + '<br><small style="color:#6A7890">' + esc(it.src) + ' \u00B7 ' + esc(attribution) + '</small>';
      info.style.display = 'block';
    }
    function subPoly(poly, t0, t1) {
      const pts = [];
      for (let i = 0; i <= 16; i++) pts.push(H.pointAtFractionOnPoly(poly, t0 + (t1 - t0) * i / 16));
      return pts;
    }
    function draw(data) {
      while (layer.firstChild) layer.removeChild(layer.firstChild);
      let n = 0;
      (data.items || []).forEach(it => {
        const col = COLOUR[it.kind] || '#EF6C00';
        let mark = null;
        it.pieces.forEach(p => {
          const seg = byEid[p.eid];
          if (!seg) return;
          if (p.t1 - p.t0 > 0.002) {
            const line = document.createElementNS(NS, 'polyline');
            line.setAttribute('points', subPoly(seg.poly, p.t0, p.t1).map(q => q[0] + ',' + q[1]).join(' '));
            line.setAttribute('fill', 'none');
            line.setAttribute('stroke', col);
            line.setAttribute('class', 'tline');
            line.setAttribute('stroke-linecap', 'round');
            line.setAttribute('stroke-opacity', '0.8');
            if (it.kind === 'afsluiting') line.dataset.dash = '1';
            layer.appendChild(line);
          }
          if (!mark) mark = H.pointAtFractionOnPoly(seg.poly, (p.t0 + p.t1) / 2);
        });
        if (!mark) return;
        n++;
        const g = document.createElementNS(NS, 'g');
        g.dataset.x = mark[0];
        g.dataset.y = mark[1];
        g.setAttribute('class', 'tmark');
        g.style.cursor = 'pointer';
        g.innerHTML = '<circle r="11" fill="' + col + '" stroke="#fff" stroke-width="3"/>'
          + '<text y="5" text-anchor="middle" font-size="15" font-weight="700" fill="#fff" font-family="sans-serif">!</text>';
        g.addEventListener('click', (e) => { e.stopPropagation(); show(it, data.attribution); });
        g.addEventListener('touchend', (e) => { e.stopPropagation(); e.preventDefault(); show(it, data.attribution); });
        layer.appendChild(g);
      });
      btn.title = 'Files en afsluitingen aan/uit (' + n + ' op de routes)';
      resize(H.scale());
    }
    // a marker of about 22 px and a line of about 6 px on screen, whatever the zoom
    // (and never smaller than in the map's own units)
    function resize(sc) {
      const k = Math.max(1, 1 / sc);
      layer.querySelectorAll('.tmark').forEach(g => {
        g.setAttribute('transform', 'translate(' + g.dataset.x + ',' + g.dataset.y + ') scale(' + k.toFixed(3) + ')');
      });
      const w = Math.max(9, 6 / sc);
      layer.querySelectorAll('.tline').forEach(l => {
        l.setAttribute('stroke-width', w.toFixed(1));
        if (l.dataset.dash) l.setAttribute('stroke-dasharray', (2.4 * w).toFixed(1) + ' ' + (1.4 * w).toFixed(1));
      });
    }
    H.zoomListeners.push(resize);
    // ---- two modes: overview (every message on the family routes) and a
    // trip (a destination, kept by the server: only what is still ahead)
    const tripUrl = url.replace(/traffic$/, 'trip');
    let trip = null, loadedAt = null, addedOn = null;
    const picker = document.createElement('div');
    picker.style.cssText = 'position:fixed;left:60px;right:8px;top:calc(8px + env(safe-area-inset-top));bottom:70px;z-index:30;'
      + 'display:none;overflow-y:auto;max-width:460px;margin:0 auto;background:#fff;border:1px solid #9AA9C2;border-radius:12px;'
      + 'box-shadow:0 6px 24px rgba(0,0,0,.3);font:16px/1.3 system-ui,sans-serif;color:#1B3A6B';
    document.body.appendChild(picker);
    const tripBtn = document.createElement('button');
    tripBtn.id = 'tripToggle';
    tripBtn.textContent = '\u{1F9ED}';
    tripBtn.title = 'Reis: bestemming kiezen';
    tripBtn.onclick = (e) => { e.stopPropagation(); picker.style.display === 'block' ? (picker.style.display = 'none') : openPicker(); };
    // the web app's own buttons - location, traffic, trip - as a small column of
    // icons under the reload button (outside #controls: not in Weergave)
    const tools = document.createElement('div');
    tools.id = 'appTools';
    const st = document.createElement('style');
    st.textContent = '#appTools{position:fixed;left:calc(8px + env(safe-area-inset-left));top:calc(56px + env(safe-area-inset-top));'
      + 'z-index:25;display:flex;flex-direction:column;gap:8px}'
      + '#appTools button{width:40px;height:40px;border-radius:50%;border:1px solid #9AA9C2;background:#fff;font-size:19px;'
      + 'line-height:1;padding:0;box-shadow:0 2px 6px rgba(0,0,0,.2);cursor:pointer;-webkit-tap-highlight-color:transparent}'
      + '#appTools button.active{background:#DCE8FB;border-color:#2C6BD1;box-shadow:0 0 0 2px #2C6BD1}'
      + '#appTools #tripToggle.active{background:#DFF0E0;border-color:#2E7D32;box-shadow:0 0 0 2px #2E7D32}';
    document.head.appendChild(st);
    [gps, btn, tripBtn].forEach(b => tools.appendChild(b));
    document.body.appendChild(tools);
    function setTrip(t) {
      // the trip's route is shown; switched off again only if we switched it on
      if (addedOn && (!t || t.dest !== addedOn)) { H.stage.classList.remove('on-' + addedOn); addedOn = null; }
      trip = t;
      if (trip && !H.stage.classList.contains('on-' + trip.dest)) { H.stage.classList.add('on-' + trip.dest); addedOn = trip.dest; }
      tripBtn.classList.toggle('active', !!trip);
      tripBtn.title = trip ? 'Reis naar ' + trip.label + ' (andere bestemming of stoppen)' : 'Reis: bestemming kiezen';
      try {
        if (window.parent.holidayTrip)
          window.parent.holidayTrip.set(trip ? { url: '/trip-route?dest=' + encodeURIComponent(trip.dest), label: trip.label } : null);
      } catch (e) {}
    }
    function post(dest) {
      fetch(tripUrl, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ dest: dest }) })
        .then(r => r.json()).then(d => { setTrip(d.trip); picker.style.display = 'none'; load(); }).catch(() => {});
    }
    function row(text, sub, onClick, strong) {
      const r = document.createElement('div');
      r.style.cssText = 'padding:12px 16px;border-bottom:1px solid #eef0f4;cursor:pointer' + (strong ? ';font-weight:700' : '');
      r.innerHTML = esc(text) + (sub ? '<br><small style="color:#6A7890">' + esc(sub) + '</small>' : '');
      r.onclick = (e) => { e.stopPropagation(); onClick(); };
      picker.appendChild(r);
    }
    function openPicker() {
      fetch(tripUrl, { cache: 'no-store' }).then(r => r.json()).then(d => {
        picker.innerHTML = '';
        row((d.trip ? '' : '\u2713 ') + 'Overzicht', 'alle meldingen op de routes van de gezinsvakanties', () => post(null), !d.trip);
        const GROUPS = { gezin: 'Gezinsvakantie', vroeger: 'Gezinsvakantie vroeger', misc: 'Miscellaneous' };
        Object.keys(GROUPS).concat(['']).forEach(g => {
          const opts = d.options.filter(o => (GROUPS[o.group] ? o.group : '') === g);
          if (!opts.length) return;
          const h = document.createElement('div');
          h.textContent = GROUPS[g] || 'Overig';
          h.style.cssText = 'padding:10px 16px 4px;font-size:12px;font-weight:600;color:#6A7890;text-transform:uppercase;background:#F6F8FB';
          picker.appendChild(h);
          opts.forEach(o => {
            const on = d.trip && d.trip.dest === o.key;
            row((on ? '\u2713 ' : '') + 'Reis naar ' + o.label, '', () => post(o.key), on);
          });
        });
        picker.style.display = 'block';
      }).catch(() => {});
    }
    document.addEventListener('click', (e) => {
      if (picker.style.display === 'block' && !picker.contains(e.target) && e.target !== tripBtn)
        picker.style.display = 'none';
    });
    function load() {
      let u = url;
      if (trip && H.lastGps()) u += '?lat=' + H.lastGps().lat.toFixed(5) + '&lon=' + H.lastGps().lon.toFixed(5);
      loadedAt = H.lastGps();
      fetch(u, { cache: 'no-store' }).then(r => r.json()).then(d => {
        setTrip(d.trip);
        draw(d);
        try { if (window.parent.holidayTrip) window.parent.holidayTrip.update(d); } catch (e) {}
      }).catch(() => {});
    }
    load();
    setInterval(load, 120000);
    // on a trip: again as soon as we moved a kilometre
    setInterval(() => {
      if (!trip || !H.lastGps()) return;
      if (!loadedAt || Math.abs(H.lastGps().lat - loadedAt.lat) + Math.abs(H.lastGps().lon - loadedAt.lon) * 0.65 > 0.009) load();
    }, 15000);
  }
  startTraffic(H.trafficUrl);
})();
