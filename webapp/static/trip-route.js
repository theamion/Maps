// The web app's route view of a trip (webapp/triproute.py's diagram): the
// messages on the way and where we are, from the data the map fetches
// (/api/traffic), handed over by the page around it (window.tripUpdate).
(function () {
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.getElementById('mapsvg');
  const stage = document.getElementById('stage');
  if (!svg || !stage) return;
  const layer = document.createElementNS(NS, 'g');
  layer.setAttribute('id', 'tripLayer');
  svg.appendChild(layer);
  const COLOUR = { 'file': '#D32F2F', 'afsluiting': '#6A1B9A' };
  const lines = {};
  svg.querySelectorAll('line.road-line[data-eid]').forEach(l => { lines[l.dataset.eid] = l; });

  const info = document.createElement('div');
  info.style.cssText = 'position:fixed;left:8px;right:8px;bottom:12px;z-index:20;display:none;max-width:460px;'
    + 'background:#fff;border:1px solid #9AA9C2;border-radius:10px;padding:10px 12px;font:14px/1.4 system-ui,sans-serif;'
    + 'color:#1B3A6B;box-shadow:0 4px 14px rgba(0,0,0,.25)';
  document.body.appendChild(info);
  info.addEventListener('click', () => { info.style.display = 'none'; });
  document.addEventListener('pointerdown', (e) => {
    if (info.style.display === 'block' && !info.contains(e.target) && !(e.target.closest && e.target.closest('.tmark')))
      info.style.display = 'none';
  });
  const bar = document.createElement('div');
  bar.style.cssText = 'position:fixed;left:50%;transform:translateX(-50%);top:calc(8px + env(safe-area-inset-top));z-index:20;'
    + 'padding:7px 14px;border-radius:18px;background:#2E7D32;color:#fff;font:600 14px/1.2 system-ui,sans-serif;'
    + 'box-shadow:0 2px 8px rgba(0,0,0,.25);white-space:nowrap';
  document.body.appendChild(bar);
  const title = document.getElementById('title');
  if (title) title.style.top = '52px';

  function esc(t) { return String(t == null ? '' : t).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]); }
  function hhmm(ts) { return new Date(ts * 1000).toLocaleTimeString('nl-NL', { hour: '2-digit', minute: '2-digit' }); }
  function show(it, attribution) {
    const since = it.since ? new Date(it.since) : null;
    info.innerHTML = '<b>' + esc(it.title || it.kind) + '</b>'
      + (it.where ? '<br>' + esc(it.where) : '')
      + (it.text ? '<br>' + esc(it.text) : '')
      + (it.km != null ? '<br><small><b>over ' + Math.round(it.km) + ' km, daar rond ' + hhmm(it.eta) + '</b></small>' : '')
      + (since && !isNaN(since) ? '<br><small>sinds ' + since.toLocaleString('nl-NL', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) + '</small>' : '')
      + '<br><small style="color:#6A7890">' + esc(it.src) + ' \u00B7 ' + esc(attribution) + '</small>';
    info.style.display = 'block';
  }
  // a point at fraction t of segment eid, t measured from its junction a
  function at(eid, t, a) {
    const l = lines[eid];
    if (!l) return null;
    const f = l.dataset.a === a ? t : 1 - t;
    const x1 = +l.getAttribute('x1'), y1 = +l.getAttribute('y1'), x2 = +l.getAttribute('x2'), y2 = +l.getAttribute('y2');
    return [x1 + f * (x2 - x1), y1 + f * (y2 - y1)];
  }
  function scaleNow() {
    const m = /scale\(([\d.e-]+)\)/.exec(stage.style.transform || '');
    return m ? parseFloat(m[1]) : 1;
  }
  function resize() {
    const k = Math.max(0.6, 1 / scaleNow());
    layer.querySelectorAll('.tmark').forEach(g => {
      g.setAttribute('transform', 'translate(' + g.dataset.x + ',' + g.dataset.y + ') scale(' + k.toFixed(3) + ')');
    });
  }
  new MutationObserver(resize).observe(stage, { attributes: true, attributeFilter: ['style'] });

  let centred = false;
  window.tripUpdate = function (data) {
    while (layer.firstChild) layer.removeChild(layer.firstChild);
    const ahead = data.here ? new Set(data.ahead || []) : null;
    // what is behind us fades
    Object.keys(lines).forEach(e => { lines[e].style.opacity = ahead && !ahead.has(e) ? '0.25' : ''; });
    (data.items || []).forEach(it => {
      const col = COLOUR[it.kind] || '#EF6C00';
      let mark = null;
      it.pieces.forEach(p => {
        const a = at(p.eid, p.t0, p.a), b = at(p.eid, p.t1, p.a);
        if (!a) return;
        if (Math.hypot(b[0] - a[0], b[1] - a[1]) > 2) {
          const l = document.createElementNS(NS, 'line');
          l.setAttribute('x1', a[0]); l.setAttribute('y1', a[1]); l.setAttribute('x2', b[0]); l.setAttribute('y2', b[1]);
          l.setAttribute('stroke', col); l.setAttribute('stroke-width', '12'); l.setAttribute('stroke-linecap', 'round');
          l.setAttribute('stroke-opacity', '0.75');
          if (it.kind === 'afsluiting') l.setAttribute('stroke-dasharray', '16 10');
          layer.appendChild(l);
        }
        if (!mark) mark = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      });
      if (!mark) return;
      const g = document.createElementNS(NS, 'g');
      g.setAttribute('class', 'tmark');
      g.dataset.x = mark[0]; g.dataset.y = mark[1];
      g.style.cursor = 'pointer';
      g.innerHTML = '<circle r="13" fill="' + col + '" stroke="#fff" stroke-width="3"/>'
        + '<text y="6" text-anchor="middle" font-size="18" font-weight="700" fill="#fff" font-family="sans-serif">!</text>';
      g.addEventListener('click', e => { e.stopPropagation(); show(it, data.attribution); });
      g.addEventListener('touchend', e => { e.stopPropagation(); e.preventDefault(); show(it, data.attribution); });
      layer.appendChild(g);
    });
    if (data.here) {
      const p = at(data.here.eid, data.here.t, data.here.a);
      if (p) {
        const g = document.createElementNS(NS, 'g');
        g.setAttribute('class', 'tmark');
        g.dataset.x = p[0]; g.dataset.y = p[1];
        g.innerHTML = '<circle r="16" fill="#1E90FF" fill-opacity="0.25"/><circle r="9" fill="#1E90FF" stroke="#fff" stroke-width="3"/>';
        layer.appendChild(g);
        if (!centred) { centred = true; centre(p); }
      }
    }
    const n = (data.items || []).length;
    const trip = data.trip ? data.trip.label : '';
    bar.textContent = (data.here
      ? 'Nog ' + Math.round(data.here.km_left) + ' km \u00B7 aankomst \u00B1 ' + hhmm(data.eta_dest)
      : 'Reis naar ' + trip + (data.trip ? ' \u00B7 nog niet op de route' : ''))
      + ' \u00B7 ' + (n === 0 ? 'geen meldingen' : n === 1 ? '1 melding' : n + ' meldingen');
    resize();
  };
  // the first time we know where we are: that point in the middle
  function centre(p) { if (window.centreOn) window.centreOn(p[0], p[1]); }
  try { if (window.parent && window.parent.holidayTrip) window.parent.holidayTrip.ready(window); } catch (e) {}
})();
