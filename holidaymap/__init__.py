"""holidaymap: the schematic map of every holiday destination and the route
there, its route diagrams and the print version. mapmaking.py (in the
repository) is the command line; the data is in maps.db.

From the data to the page, in the order a build goes through them:

    db            the data in SQLite (maps.db) and its Excel export
    data          the tables read into junctions, roads and segments
    network       road ids, hierarchy, zoom levels, destination gating
    destinations  the destinations, their groups and the route tabs
    style         sizes, fonts, colours, scales (the print build scales some)
    geometry      plain geometry
    layout        the schematic layout and the road polylines
    colours       colour maths and the road colours
    routing       A* routing for rivers and borders
    rivers, borders, land, regions, terrain
                  what lies around the roads
    points        stations, bridges and tunnels along a segment
    markers       their SVG symbols
    labels        label placement without overlaps
    roadlabels    road numbers along the roads
    legend        the legend
    render        the whole map (render_map) and its page tab (build_map)
    printmap      the print SVG/PDF
    routegraph    the route diagram between two places
    page          the HTML page with all tabs
    progress      the progress lines in the build log
    cli           the command line (mapmaking.py)
    map_icons     the fuel and food brand icons
"""
