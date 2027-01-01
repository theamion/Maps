"""The HTML page: templates, the route pages, combining the tabs."""

import html as html_lib
import json
import re

from .map_icons import text_width
from .destinations import DEFAULT_BRANCHES, DEFAULT_FROM, DEFAULT_MARGIN, DEFAULT_TO, MIN_NOVEL_KM
from .markers import POI_TEXT
from .routegraph import (
    _esc,
    build_graph,
    build_main_route,
    find_junction_by_name,
    find_leg_alternates,
    layout_routes,
    load_data,
    render_graph,
)
from .style import (
    DEFAULT_DB,
    FUEL_DIST_COLOUR,
    GRAPH_DIST_FONT,
    GRAPH_FUEL_DIST_FONT,
    GRAPH_JUNCTION_FONT,
    GRAPH_MAX_ZOOM,
    GRAPH_POINT_FONT,
    OSM_CREDIT_TEXT,
    OSM_CREDIT_URL,
)


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="nl">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  html, body {{ margin:0; padding:0; height:100%; background:#e9e6dd; font-family: Arial, Helvetica, sans-serif; overflow:hidden; }}
  #wrap {{ position:absolute; inset:0; overflow:hidden; cursor:grab; }}
  #wrap.dragging {{ cursor:grabbing; }}
  #stage {{ position:absolute; left:0; top:0; transform-origin: 0 0; }}
  .junction-label {{ font-size:{junction_font}px; fill:#1a1a1a; }}
  .fuel-label, .bridge-label {{ font-size:{point_font}px; fill:#333; display:none;
                                 paint-order:stroke; stroke:#fbfaf6; stroke-width:2.8px; stroke-linejoin:round; }}
  .leader {{ stroke:#888; stroke-width:0.6; }}
  #stage.points-visible .fuel-label {{ display:block; }}
  #stage.bridges-on .bridge-label.bridges-on {{ display:block; }}
  #stage.bridges-full .bridge-label.bridges-full {{ display:block; }}
  #stage.bridges-full .bridge-label.bridges-on {{ display:none; }}
  .fuel-marker, .bridge-marker {{ display:none; }}
  #stage.points-visible .fuel-marker {{ display:block; }}
  #stage.bridges-on .bridge-marker, #stage.bridges-full .bridge-marker {{ display:block; }}
  .brand {{ fill:#a35b00; font-style:italic; }}
  .poi-marker {{ display:none; }}
  #stage.pois-on .poi-marker {{ display:block; }}
  .poi-label {{ font-size:{point_font}px; font-weight:700; fill:{poi_text};
                paint-order:stroke; stroke:#fbfaf6; stroke-width:2.8px; stroke-linejoin:round; }}
  .dist-label {{ display:none; }}
  #stage.distances-on .dist-label {{ display:block; }}
  .fuel-dist {{ display:none; }}
  #stage.distances-on.points-visible .fuel-dist {{ display:block; }}
  .fuel-dist text {{ font-size:{fuel_dist_font}px; font-style:italic; fill:{fuel_dist_colour};
                     paint-order:stroke; stroke:#fbfaf6; stroke-width:2.4px; stroke-linejoin:round; }}
  .dist-label text {{ font-size:{dist_font}px; font-weight:700; fill:#185FA5;
                      paint-order:stroke; stroke:#fbfaf6; stroke-width:2.8px; stroke-linejoin:round; }}
  .cum-label text {{ font-weight:500; font-style:italic; fill:#777; }}
  #controls {{ position:absolute; top:12px; right:12px; z-index:5; display:flex; flex-direction:column;
               align-items:flex-end; gap:6px; }}
  #controlsPanel {{ display:none; flex-direction:column; align-items:stretch; gap:6px; }}
  #controlsPanel.open {{ display:flex; }}
  #controls button {{ font-size:13px; padding:12px 10px; min-height:44px; border-radius:6px; border:1px solid #999; background:#fff; cursor:pointer; }}
  #controls button.active {{ background:#1B3A6B; color:#fff; border-color:#1B3A6B; }}
  #controlsToggle {{ width:44px; height:44px; font-size:18px; padding:0; align-self:flex-end; }}
  #controlsToggle.open {{ background:#1B3A6B; color:#fff; border-color:#1B3A6B; }}
  #title {{ position:absolute; left:12px; top:12px; z-index:5; font-size:14px; font-weight:700; color:#1B3A6B;
            background:rgba(255,255,255,.88); padding:4px 10px; border-radius:6px; }}
</style>
</head>
<body>
<div id="title">{title}</div>
<div id="controls">
  <button id="controlsToggle" title="Opties tonen/verbergen">&#9776;</button>
  <div id="controlsPanel">
    <button id="zoomIn" title="Inzoomen">+</button>
    <button id="zoomOut" title="Uitzoomen">&minus;</button>
    <button id="zoomReset" title="Reset">&#8634;</button>
    <button id="toggleFuel" class="active">Tankstations</button>
    <button id="toggleBridges">Bruggen/tunnels</button>
    <button id="toggleDist" class="active">Afstanden</button>
    <button id="togglePoi" class="active">&#9733; Bezienswaardigheden</button>
  </div>
</div>
<div id="wrap"><div id="stage" class="points-visible distances-on pois-on">{svg}</div></div>
<script>
(function() {{
  const stage = document.getElementById('stage');
  const wrap = document.getElementById('wrap');
  const controlsToggle = document.getElementById('controlsToggle');
  const controlsPanel = document.getElementById('controlsPanel');
  controlsToggle.onclick = () => {{
    controlsPanel.classList.toggle('open');
    controlsToggle.classList.toggle('open');
  }};
  let scale = 1, tx = 0, ty = 0;
  let dragging = false, lastX = 0, lastY = 0;

  function apply() {{
    stage.style.transform = `translate(${{tx}}px, ${{ty}}px) scale(${{scale}})`;
  }}
  function fitInitial() {{
    const svg = document.getElementById('mapsvg');
    const w = svg.width.baseVal.value, h = svg.height.baseVal.value;
    const ww = wrap.clientWidth, wh = wrap.clientHeight;
    scale = Math.min(ww / w, wh / h, 1) * 0.94;
    tx = (ww - w * scale) / 2; ty = 20;
    apply();
  }}
  wrap.addEventListener('wheel', (e) => {{
    e.preventDefault();
    const rect = wrap.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const before = scale;
    scale *= (e.deltaY < 0) ? 1.12 : 1/1.12;
    scale = Math.min(Math.max(scale, 0.15), {max_zoom});
    tx = mx - (mx - tx) * (scale / before);
    ty = my - (my - ty) * (scale / before);
    apply();
  }}, {{ passive:false }});
  wrap.addEventListener('mousedown', (e) => {{ dragging = true; lastX=e.clientX; lastY=e.clientY; wrap.classList.add('dragging'); }});
  window.addEventListener('mouseup', () => {{ dragging=false; wrap.classList.remove('dragging'); }});
  window.addEventListener('mousemove', (e) => {{
    if (!dragging) return;
    tx += e.clientX - lastX; ty += e.clientY - lastY;
    lastX = e.clientX; lastY = e.clientY; apply();
  }});
  let lastTouchDist = null;
  let lastTapTime = 0, lastTapX = 0, lastTapY = 0;
  wrap.addEventListener('touchstart', (e) => {{
    if (e.touches.length === 1) {{
      dragging=true; lastX=e.touches[0].clientX; lastY=e.touches[0].clientY;
      const now = Date.now();
      if (now - lastTapTime < 300 && Math.hypot(lastX-lastTapX, lastY-lastTapY) < 30) {{
        const rect = wrap.getBoundingClientRect();
        const mx = lastX - rect.left, my = lastY - rect.top;
        const before = scale;
        scale = Math.min(scale * 2, {max_zoom});
        tx = mx - (mx - tx) * (scale / before);
        ty = my - (my - ty) * (scale / before);
        apply();
        lastTapTime = 0;
      }} else {{
        lastTapTime = now; lastTapX = lastX; lastTapY = lastY;
      }}
    }}
    else if (e.touches.length === 2) {{ lastTouchDist = Math.hypot(e.touches[0].clientX-e.touches[1].clientX, e.touches[0].clientY-e.touches[1].clientY); }}
  }}, {{passive:true}});
  wrap.addEventListener('touchmove', (e) => {{
    if (e.touches.length === 1 && dragging) {{
      tx += e.touches[0].clientX - lastX; ty += e.touches[0].clientY - lastY;
      lastX = e.touches[0].clientX; lastY = e.touches[0].clientY; apply();
    }} else if (e.touches.length === 2) {{
      const d = Math.hypot(e.touches[0].clientX-e.touches[1].clientX, e.touches[0].clientY-e.touches[1].clientY);
      if (lastTouchDist) {{ scale *= d / lastTouchDist; scale = Math.min(Math.max(scale,0.15),{max_zoom}); apply(); }}
      lastTouchDist = d;
    }}
  }}, {{passive:true}});
  wrap.addEventListener('touchend', () => {{ dragging=false; lastTouchDist=null; }});

  document.getElementById('zoomIn').onclick = () => {{ scale = Math.min(scale*1.25, {max_zoom}); apply(); }};
  document.getElementById('zoomOut').onclick = () => {{ scale = Math.max(scale/1.25, 0.15); apply(); }};
  document.getElementById('zoomReset').onclick = fitInitial;

  const fuelBtn = document.getElementById('toggleFuel');
  fuelBtn.onclick = () => {{
    stage.classList.toggle('points-visible');
    fuelBtn.classList.toggle('active');
  }};
  const poiBtn = document.getElementById('togglePoi');
  poiBtn.onclick = () => {{
    stage.classList.toggle('pois-on');
    poiBtn.classList.toggle('active');
  }};
  const distBtn = document.getElementById('toggleDist');
  distBtn.onclick = () => {{
    stage.classList.toggle('distances-on');
    distBtn.classList.toggle('active');
  }};
  const bridgeBtn = document.getElementById('toggleBridges');
  let bridgeState = 0; // 0 off, 1 on, 2 on+length
  bridgeBtn.onclick = () => {{
    bridgeState = (bridgeState + 1) % 3;
    stage.classList.remove('bridges-on','bridges-full');
    bridgeBtn.classList.remove('active');
    if (bridgeState === 1) {{ stage.classList.add('bridges-on'); bridgeBtn.classList.add('active'); bridgeBtn.textContent='Bruggen/tunnels: aan'; }}
    else if (bridgeState === 2) {{ stage.classList.add('bridges-full'); bridgeBtn.classList.add('active'); bridgeBtn.textContent='Bruggen/tunnels: +lengte'; }}
    else {{ bridgeBtn.textContent='Bruggen/tunnels'; }}
  }};

  // for the web app's trip view: put a point of the diagram in the middle
  window.centreOn = (x, y) => {{ tx = wrap.clientWidth / 2 - x * scale; ty = wrap.clientHeight / 2 - y * scale; apply(); }};

  window.addEventListener('resize', fitInitial);
  fitInitial();
}})();
</script>
</body>
</html>
"""


def build_graph_page(source=DEFAULT_DB, start_name=DEFAULT_FROM,
                     end_name=DEFAULT_TO, margin=DEFAULT_MARGIN, title=None,
                     branches_per_leg=4, min_novel_km=MIN_NOVEL_KM, via=None, orientation="vertical",
                     explicit_branches=None):
    """Builds the route-diagram page. Returns (html, stats). explicit_branches:
    lists of junction names; None means DEFAULT_BRANCHES."""
    if explicit_branches is None:
        explicit_branches = DEFAULT_BRANCHES
    junctions, segments, seg_by_pair, points_by_edge = load_data(source)
    source = find_junction_by_name(junctions, start_name)
    target = find_junction_by_name(junctions, end_name)
    via_ids = [find_junction_by_name(junctions, v) for v in (via or [])]
    waypoint_ids = [source] + via_ids + [target]

    G = build_graph(junctions, segments)
    main_route, main_length = build_main_route(G, waypoint_ids)

    accepted = [(main_route, main_length)]
    leg_count = 0
    # explicit, user-specified branches (named waypoint chains) first — real
    # alternatives (e.g. a well-known corridor via a different city) that should
    # always be drawn; their road then counts as drawn, so the automatic search
    # below doesn't add a near-copy of them
    drawn = {frozenset(e) for e in zip(main_route, main_route[1:])}
    for chain_names in (explicit_branches or []):
        chain_ids = [find_junction_by_name(junctions, n) for n in chain_names]
        branch_path, branch_length = build_main_route(G, chain_ids)
        accepted.append((branch_path, branch_length))
        drawn.update(frozenset(e) for e in zip(branch_path, branch_path[1:]))
        leg_count += 1

    for a, b in zip(waypoint_ids, waypoint_ids[1:]):
        leg_alts = find_leg_alternates(G, a, b, margin, branches_per_leg, min_novel_km, drawn_edges=drawn)
        accepted.extend(leg_alts)
        leg_count += len(leg_alts)
        for path, _length in leg_alts:
            drawn.update(frozenset(e) for e in zip(path, path[1:]))

    node_x, node_lane, edges_drawn = layout_routes(accepted)
    svg, width, height, label_stats = render_graph(
        junctions, seg_by_pair, points_by_edge, node_x, node_lane, edges_drawn, source, target,
        orientation=orientation,
    )

    if not title:
        title = f"Route: {junctions[source]['name']} → {junctions[target]['name']}"
        if via_ids:
            title += " via " + ", ".join(junctions[v]['name'] for v in via_ids)
    html = HTML_TEMPLATE.format(
        title=_esc(title), svg=svg,
        point_font=GRAPH_POINT_FONT, dist_font=GRAPH_DIST_FONT, junction_font=GRAPH_JUNCTION_FONT,
        poi_text=POI_TEXT, fuel_dist_font=GRAPH_FUEL_DIST_FONT, fuel_dist_colour=FUEL_DIST_COLOUR,
        max_zoom=GRAPH_MAX_ZOOM,
    )
    return html, dict(
        title=title, main_route_km=round(main_length, 1), branches=leg_count, svg=svg,
        nodes=len(node_x), edges=len(edges_drawn), width=width, height=height,
        point_labels=label_stats,
    )



def osm_credit_svg(right, bottom, font_size, fill='#55554F'):
    """The OpenStreetMap attribution as SVG: right-aligned text with its
    baseline just above (right, bottom), on a faint paper-coloured backing
    so it stays legible over roads, linked to the OSM copyright page."""
    w = text_width(OSM_CREDIT_TEXT, font_size)
    pad = font_size * 0.35
    return (f'<a href="{OSM_CREDIT_URL}" target="_blank"><g class="osm-credit">'
            f'<rect x="{right - w - pad:.1f}" y="{bottom - font_size * 1.25 - pad:.1f}" width="{w + 2 * pad:.1f}" '
            f'height="{font_size * 1.25 + 2 * pad:.1f}" fill="#fbfaf6" fill-opacity="0.8"/>'
            f'<text x="{right:.1f}" y="{bottom - font_size * 0.3:.1f}" text-anchor="end" font-size="{font_size:.1f}" '
            f'fill="{fill}" font-family="Arial, Helvetica, sans-serif">{_esc(OSM_CREDIT_TEXT)}</text></g></a>')


def route_svg_standalone(graph_html, svg, title):
    """A route diagram as a standalone SVG file: the page's own styles,
    with fuel stations, bridges/tunnels (with length), distances and
    points of interest all switched on, and the route's title on top."""
    style = re.search(r'<style>(.*?)</style>', graph_html, re.S).group(1)
    page_only = ('html', 'body', '#wrap', '#controls', '#title', '#stage {', '#stage{')
    rules = [r.strip() + ' }' for r in style.split('}') if r.strip()]
    css = '\n'.join(r for r in rules if not r.startswith(page_only))
    m = re.match(r'<svg id="mapsvg" width="([\d.]+)" height="([\d.]+)"[^>]*>(.*)</svg>$', svg, re.S)
    w, h, body = float(m.group(1)), float(m.group(2)), m.group(3)
    band = 44
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h + band:.0f}" '
            f'viewBox="0 0 {w:.0f} {h + band:.0f}" font-family="Arial, Helvetica, sans-serif">\n'
            f'<style>{css}</style>\n'
            f'<rect width="100%" height="100%" fill="#fbfaf6"/>\n'
            f'<text x="16" y="29" font-size="20" font-weight="700" fill="#1B3A6B">{_esc(title)}</text>\n'
            f'<g id="stage" class="points-visible bridges-full distances-on pois-on" transform="translate(0 {band})">'
            f'{body}</g>\n'
            f'{osm_credit_svg(w - 8, h + band - 4, 11)}\n</svg>\n')


# =====================================================================
# Part 3: one page, two tabs
# =====================================================================

def combine_pages(map_html, routes, map_tab, page_title, downloads=()):
    """The map and every route diagram as separate documents in one file,
    each in its own iframe (srcdoc), so their ids, styles and scripts can't
    collide. All frames keep their full size (hidden with visibility, not
    display), so each view's fit and zoom survive switching.

    Three tabs: "Kaart", "Routes" (every route) and "Weergave" (the view
    options of whichever page is showing - built from that page's own
    control buttons, which it clicks, so all their logic stays in the page;
    the pages' own floating control panels are hidden while embedded).

    One responsive layout: on a computer the tabs sit at the top, Routes is
    a choice list and Weergave a dropdown. On a phone (narrow screen, or a
    touch screen up to tablet size) the tabs move to the bottom, within
    thumb reach, as three equal tabs, and Routes and Weergave open as
    bottom sheets with large rows; the iPhone home bar and notch are kept
    clear. routes: list of (title, page html); addresses #map, #route,
    #route2, ..."""
    esc = lambda s: html_lib.escape(s, quote=True)
    views = [("map", map_tab, map_html, ' allow="geolocation"')]
    views += [("route" if i == 0 else f"route{i + 1}", title, page, "") for i, (title, page) in enumerate(routes)]
    route_options = "\n".join(
        '      <option value="view-%s">%s</option>' % (vid, esc(re.sub(r"^Route:\s*", "", title)))
        for vid, title, _p, _a in views[1:])
    frames = "\n".join(
        '<iframe id="view-%s" class="view%s" title="%s"%s srcdoc="%s"></iframe>'
        % (vid, " active" if i == 0 else "", esc(title), attr, esc(page))
        for i, (vid, title, page, attr) in enumerate(views))
    routes_tab = ''
    if routes:
        routes_tab = ('  <div id="tab-routes" class="tab" role="tab" aria-selected="false" tabindex="0">\n'
                      '    <span class="ico" aria-hidden="true">&#128739;&#65039;</span>\n'
                      '    <label for="routeSelect" class="lbl">Routes</label>\n'
                      '    <select id="routeSelect" aria-label="Kies een route">\n'
                      + route_options + '\n    </select>\n  </div>')
    # downloads: (label, relative url) pairs, listed at the bottom of Weergave
    downloads_json = json.dumps([{'label': l, 'href': h} for l, h in downloads]).replace('</', '<\\/')
    return (COMBINED_PAGE_TEMPLATE
            .replace('@@DOWNLOADS@@', downloads_json)
            .replace('@@TITLE@@', esc(page_title))
            .replace('@@MAP_TAB@@', esc(map_tab))
            .replace('@@ROUTES_TAB@@', routes_tab)
            .replace('@@OSM_URL@@', OSM_CREDIT_URL)
            .replace('@@OSM_TEXT@@', esc(OSM_CREDIT_TEXT))
            .replace('@@FRAMES@@', frames))


# plain string with @@...@@ placeholders (no str.format: the CSS/JS braces
# would all need doubling)
COMBINED_PAGE_TEMPLATE = '''<!DOCTYPE html>
<html lang="nl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#1B3A6B">
<title>@@TITLE@@</title>
<style>
  html, body { margin:0; height:100%; overflow:hidden; background:#f0efe9;
               font-family: -apple-system, BlinkMacSystemFont, Arial, Helvetica, sans-serif; }
  button, select, .tab { touch-action:manipulation; -webkit-tap-highlight-color:transparent; }

  /* ---- computer: tabs on top ---- */
  #bar { position:absolute; top:0; left:0; right:0; height:44px; display:flex; gap:4px; align-items:flex-end;
         padding:6px 8px 0; box-sizing:border-box; background:#1B3A6B; z-index:20; }
  .tab { border:0; border-radius:6px 6px 0 0; padding:0 14px; font-size:14px; cursor:pointer;
         background:#3A5A8C; color:#DDE6F3; white-space:nowrap; height:38px; display:flex; align-items:center;
         gap:8px; box-sizing:border-box; font-family:inherit; }
  .tab[aria-selected="true"] { background:#f0efe9; color:#1B3A6B; font-weight:700; }
  .tab .ico { display:none; }
  #tab-routes { min-width:0; flex:0 1 auto; }
  #tab-routes label { cursor:pointer; }
  #routeSelect { min-width:0; max-width:46vw; font-size:14px; padding:4px 6px; border-radius:5px;
                 border:1px solid #9AA9C2; background:#fff; color:#1B3A6B; }
  #tab-view { margin-left:auto; }
  .view { position:absolute; top:44px; left:0; width:100%; height:calc(100% - 44px); border:0;
          visibility:hidden; }
  .view.active { visibility:visible; }

  /* menus: a dropdown under the bar on a computer, a bottom sheet on a phone */
  .menu { position:absolute; top:44px; right:8px; z-index:30; display:none; min-width:230px;
          max-width:calc(100vw - 16px); max-height:calc(100% - 60px); overflow-y:auto; background:#fff;
          border:1px solid #9AA9C2; border-radius:0 0 8px 8px; box-shadow:0 6px 18px rgba(0,0,0,.18);
          -webkit-overflow-scrolling:touch; }
  .menu.open { display:block; }
  .menu h2 { display:none; }
  .menu button { display:flex; align-items:center; gap:10px; width:100%; min-height:44px; padding:0 14px;
                 border:0; border-bottom:1px solid #eef0f4; background:#fff; color:#1B3A6B; font-size:15px;
                 text-align:left; cursor:pointer; font-family:inherit; }
  .menu button:last-child { border-bottom:0; }
  .menu h2.show { display:block; margin:0; padding:10px 14px 4px; font-size:12px; font-weight:600;
                  color:#6A7890; text-transform:uppercase; letter-spacing:.04em; border-top:1px solid #dfe4ec; }
  .menu a.dl { display:flex; align-items:center; min-height:44px; padding:0 14px; color:#1B3A6B;
               font-size:15px; text-decoration:none; border-bottom:1px solid #eef0f4; }
  body.mobile .menu a.dl { min-height:52px; font-size:17px; padding:0 18px; }
  .menu button .mark { width:18px; flex:0 0 18px; text-align:center; font-weight:700; color:#2C6BD1; }
  .menu button .sym { min-width:24px; text-align:center; color:#555; }
  .menu button.on { background:#EEF3FB; }
  .menu button .more { margin-left:auto; padding:6px 4px 6px 14px; color:#6A7890; font-size:14px; }
  .menu .members { display:none; padding:4px 14px 10px 42px; font-size:13px; line-height:1.4; color:#55627A;
                   border-bottom:1px solid #eef0f4; }
  .menu .members.open { display:block; }
  body.mobile .menu .members { padding:4px 18px 12px 46px; font-size:15px; }
  #backdrop { position:absolute; inset:0; z-index:25; display:none; background:rgba(12,24,48,.28); }
  #backdrop.open { display:block; }

  /* ---- phone: three equal tabs at the bottom, sheets slide up ---- */
  body.mobile #bar { top:auto; bottom:0; height:calc(58px + env(safe-area-inset-bottom));
                     padding:0 env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left);
                     gap:0; align-items:stretch; box-shadow:0 -1px 6px rgba(0,0,0,.2); }
  body.mobile .tab { flex:1 1 0; height:58px; border-radius:0; padding:4px 2px 0; background:transparent;
                     color:#B9C7DE; flex-direction:column; justify-content:center; gap:2px; font-size:12px;
                     margin:0; min-width:0; }
  body.mobile .tab .ico { display:block; font-size:20px; line-height:22px; }
  body.mobile .tab[aria-selected="true"] { background:transparent; color:#fff; font-weight:700;
                                           box-shadow:inset 0 3px 0 #F5B301; }
  body.mobile #routeSelect { display:none; }
  body.mobile .view { top:0; height:calc(100% - 58px - env(safe-area-inset-bottom)); }
  body.mobile .menu { top:auto; left:0; right:0; min-width:0; max-width:none;
                      bottom:calc(58px + env(safe-area-inset-bottom)); max-height:62%;
                      border:0; border-radius:16px 16px 0 0; box-shadow:0 -6px 24px rgba(0,0,0,.25);
                      padding-left:env(safe-area-inset-left); padding-right:env(safe-area-inset-right); }
  body.mobile .menu h2 { display:block; margin:0; padding:14px 18px 8px; font-size:13px; font-weight:600;
                         color:#6A7890; text-transform:uppercase; letter-spacing:.04em;
                         position:sticky; top:0; background:#fff; border-radius:16px 16px 0 0; }
  body.mobile .menu h2::before { content:''; display:block; width:38px; height:5px; border-radius:3px;
                                 background:#D3D9E3; margin:-4px auto 10px; }
  body.mobile .menu button { min-height:52px; font-size:17px; padding:0 18px; }
  body.mobile #backdrop { bottom:calc(58px + env(safe-area-inset-bottom)); }

  /* OpenStreetMap attribution (ODbL), small in the bottom-right corner */
  #osmcredit { position:absolute; right:0; bottom:0; z-index:15; padding:1px 6px; font-size:10px;
               color:#55554F; background:rgba(251,250,246,.8); border-top-left-radius:4px; }
  #osmcredit a { color:inherit; text-decoration:none; }
  #osmcredit a:hover { text-decoration:underline; }
  body.mobile #osmcredit { bottom:calc(58px + env(safe-area-inset-bottom)); right:env(safe-area-inset-right); }
</style>
</head><body>
<div id="bar" role="tablist">
  <button id="tab-map" class="tab" role="tab" aria-selected="true"><span class="ico" aria-hidden="true">&#128506;&#65039;</span><span class="lbl">@@MAP_TAB@@</span></button>
@@ROUTES_TAB@@
  <button id="tab-view" class="tab" aria-haspopup="true" aria-expanded="false"><span class="ico" aria-hidden="true">&#9881;&#65039;</span><span class="lbl">Weergave <span class="caret">&#9662;</span></span></button>
</div>
<div id="backdrop"></div>
<div id="routeMenu" class="menu" role="menu"></div>
<div id="viewMenu" class="menu" role="menu"></div>
@@FRAMES@@
<div id="osmcredit"><a href="@@OSM_URL@@" target="_blank" rel="noopener">@@OSM_TEXT@@</a></div>
<script>
(function() {
  const frames = Array.from(document.querySelectorAll('iframe.view'));
  const tabMap = document.getElementById('tab-map');
  const tabRoutes = document.getElementById('tab-routes');
  const routeSelect = document.getElementById('routeSelect');
  const tabView = document.getElementById('tab-view');
  const viewMenu = document.getElementById('viewMenu');
  const routeMenu = document.getElementById('routeMenu');
  const backdrop = document.getElementById('backdrop');
  let current = 'view-map';

  // phone or computer: a narrow screen, or a touch screen up to tablet size
  const phoneQuery = window.matchMedia('(max-width: 700px), (pointer: coarse) and (max-width: 1100px)');
  function applyLayout() {
    document.body.classList.toggle('mobile', phoneQuery.matches);
    closeMenus();
  }
  if (phoneQuery.addEventListener) phoneQuery.addEventListener('change', applyLayout);
  else phoneQuery.addListener(applyLayout);

  // hide each page's own floating controls while it is embedded here, and
  // close the menus when someone taps inside a page (another document)
  function embed(frame) {
    try {
      const d = frame.contentDocument;
      if (!d || !d.getElementById('controls') || d.getElementById('embeddedStyle')) return;
      const st = d.createElement('style');
      st.id = 'embeddedStyle';
      st.textContent = '#controls { display:none !important; }';
      d.head.appendChild(st);
      d.addEventListener('pointerdown', closeMenus);
    } catch (e) {}
  }
  frames.forEach(f => { f.addEventListener('load', () => embed(f)); embed(f); });

  function show(viewId) {
    if (!document.getElementById(viewId)) return;
    current = viewId;
    frames.forEach(f => f.classList.toggle('active', f.id === viewId));
    const isMap = viewId === 'view-map';
    tabMap.setAttribute('aria-selected', isMap ? 'true' : 'false');
    if (tabRoutes) {
      tabRoutes.setAttribute('aria-selected', isMap ? 'false' : 'true');
      if (!isMap) routeSelect.value = viewId;
    }
    try { history.replaceState(null, '', '#' + viewId.replace('view-', '')); } catch (e) {}
    if (viewMenu.classList.contains('open')) buildViewMenu();
    try { document.getElementById(viewId).contentWindow.focus(); } catch (e) {}
  }

  function item(menu, markOn, sym, label, onClick) {
    const b = document.createElement('button');
    b.setAttribute('role', 'menuitem');
    b.classList.toggle('on', markOn);
    const mark = document.createElement('span');
    mark.className = 'mark';
    mark.textContent = markOn ? '\\u2713' : '';
    b.appendChild(mark);
    if (sym) {
      const s = document.createElement('span');
      s.className = 'sym';
      s.textContent = sym;
      b.appendChild(s);
    }
    const l = document.createElement('span');
    l.textContent = label;
    b.appendChild(l);
    b.addEventListener('click', (e) => { e.stopPropagation(); onClick(); });
    menu.appendChild(b);
    return b;
  }
  // a group toggle: only the group's name, and a small arrow that folds out
  // what is in it (the destinations)
  function groupItem(menu, markOn, label, members, onClick) {
    const b = item(menu, markOn, '', label, onClick);
    const more = document.createElement('span');
    more.className = 'more';
    more.setAttribute('role', 'button');
    more.setAttribute('aria-label', 'Wat zit erin');
    more.setAttribute('aria-expanded', 'false');
    more.textContent = '\u25B8';
    b.appendChild(more);
    const list = document.createElement('div');
    list.className = 'members';
    list.textContent = members;
    menu.appendChild(list);
    more.addEventListener('click', (e) => {
      e.stopPropagation();
      const open = list.classList.toggle('open');
      more.textContent = open ? '\u25BE' : '\u25B8';
      more.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
  }
  function heading(menu, text) {
    const h = document.createElement('h2');
    h.textContent = text;
    menu.appendChild(h);
  }

  // Weergave: the active page's own control buttons, mirrored as menu items
  function pageButtons() {
    try {
      const d = document.getElementById(current).contentDocument;
      return Array.from(d.querySelectorAll('#controls button')).filter(b => b.id !== 'controlsToggle');
    } catch (e) { return []; }
  }
  // the printable map (PDF/SVG), published next to this page
  const DOWNLOADS = @@DOWNLOADS@@;
  function buildViewMenu() {
    viewMenu.innerHTML = '';
    heading(viewMenu, 'Weergave');
    pageButtons().forEach(b => {
      const sym = b.textContent.trim();
      const label = (b.title || '').trim() || sym;
      const click = () => {
        b.click();
        setTimeout(buildViewMenu, 0);   // states and titles may have changed
      };
      if (b.dataset.members) groupItem(viewMenu, b.classList.contains('active'), sym, b.dataset.members, click);
      else item(viewMenu, b.classList.contains('active'), label !== sym ? sym : '', label, click);
    });
    if (DOWNLOADS.length) {
      heading(viewMenu, 'Downloaden');
      viewMenu.lastChild.classList.add('show');
      DOWNLOADS.forEach(d => {
        const a = document.createElement('a');
        a.href = d.href;
        a.setAttribute('download', '');
        a.setAttribute('role', 'menuitem');
        a.className = 'dl';
        a.textContent = '\u2B07  ' + d.label;
        a.addEventListener('click', () => setTimeout(closeMenus, 0));
        viewMenu.appendChild(a);
      });
    }
  }
  // Routes on a phone: every route as a big row
  function buildRouteMenu() {
    routeMenu.innerHTML = '';
    heading(routeMenu, 'Routes');
    Array.from(routeSelect.options).forEach(o => {
      item(routeMenu, o.value === current, '', o.textContent, () => { show(o.value); closeMenus(); });
    });
  }

  function openMenu(menu) {
    const wasOpen = menu.classList.contains('open');
    closeMenus();
    if (wasOpen) return;
    if (menu === viewMenu) buildViewMenu(); else buildRouteMenu();
    menu.classList.add('open');
    backdrop.classList.toggle('open', document.body.classList.contains('mobile'));
    if (menu === viewMenu) tabView.setAttribute('aria-expanded', 'true');
  }
  function closeMenus() {
    viewMenu.classList.remove('open');
    routeMenu.classList.remove('open');
    backdrop.classList.remove('open');
    tabView.setAttribute('aria-expanded', 'false');
  }

  // the web app's trip (the map's trip mode calls these): the trip's route
  // diagram as a view of its own, and the Routes tab swaps to it directly
  let tripFrame = null, tripData = null, tripWin = null;
  const routesLbl = tabRoutes && tabRoutes.querySelector('.lbl');
  const routesText = routesLbl ? routesLbl.textContent : '';
  window.holidayTrip = {
    set(t) {
      const url = t ? t.url : null;
      if (tripFrame && (!t || tripFrame.dataset.url !== url)) {
        if (current === 'view-trip') show('view-map');
        tripFrame.remove();
        frames.splice(frames.indexOf(tripFrame), 1);
        const o = routeSelect && routeSelect.querySelector('option[value="view-trip"]');
        if (o) o.remove();
        tripFrame = tripWin = null;
      }
      if (routesLbl) routesLbl.textContent = t ? 'Route' : routesText;
      if (!t || tripFrame) return;
      tripFrame = document.createElement('iframe');
      tripFrame.id = 'view-trip';
      tripFrame.className = 'view';
      tripFrame.title = 'Reis naar ' + t.label;
      tripFrame.dataset.url = url;
      tripFrame.src = url;
      tripFrame.addEventListener('load', () => embed(tripFrame));
      frames[0].after(tripFrame);
      frames.push(tripFrame);
      if (routeSelect) {
        const o = document.createElement('option');
        o.value = 'view-trip';
        o.textContent = 'Reis naar ' + t.label;
        routeSelect.insertBefore(o, routeSelect.firstChild);
      }
      if (location.hash === '#trip') show('view-trip');     // a reload keeps the route view
    },
    update(data) {
      tripData = data;
      try { if (tripWin && tripWin.tripUpdate) tripWin.tripUpdate(data); } catch (e) {}
    },
    ready(win) {       // the route view has loaded
      tripWin = win;
      if (tripData) this.update(tripData);
    },
  };

  tabMap.addEventListener('click', () => { closeMenus(); show('view-map'); });
  if (tabRoutes) {
    routeSelect.addEventListener('change', () => show(routeSelect.value));
    tabRoutes.addEventListener('click', (e) => {
      e.stopPropagation();
      // on a trip: from the map straight to the trip's route; from there the list
      if (tripFrame && current !== 'view-trip' && e.target !== routeSelect) { closeMenus(); show('view-trip'); }
      else if (document.body.classList.contains('mobile')) openMenu(routeMenu);
      else if (e.target !== routeSelect) { closeMenus(); show(routeSelect.value); }
    });
  }
  tabView.addEventListener('click', (e) => { e.stopPropagation(); openMenu(viewMenu); });
  backdrop.addEventListener('click', closeMenus);
  document.addEventListener('click', (e) => {
    if (!viewMenu.contains(e.target) && !routeMenu.contains(e.target)) closeMenus();
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeMenus(); });

  applyLayout();
  const fromHash = 'view-' + location.hash.slice(1);
  if (location.hash.length > 1 && document.getElementById(fromHash)) show(fromHash);
})();
</script>
</body></html>
'''
