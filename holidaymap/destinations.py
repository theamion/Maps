"""The holiday destinations, their routes, groups and the route tabs."""

import re


# =====================================================================
# Part 2: NS-style route diagram (was generate_graph.py)
# =====================================================================

DEFAULT_FROM = "Vught"
DEFAULT_TO = "Berwang"
DEFAULT_MARGIN = 0.5      # allow alternate branches up to 50% longer than the shortest path between the same two nodes
MAX_PATHS = 12            # hard cap on number of accepted alternate routes (readability)
MAX_CANDIDATES = 400      # safety cap on how many candidate paths Yen's algorithm may examine
MIN_NOVEL_KM = 3.0        # a candidate path must add at least this much genuinely new road to be worth a branch
MAX_LOCAL_SHARE = 0.25    # at most this share of a branch's detour may be Local road (e.g. a B-road)
# branches always drawn in the route diagram, before the automatically found ones: each
# is the list of junction names it must pass, in order. --branch replaces these,
# --no-default-branches turns them off.
DEFAULT_BRANCHES = [
    ["Kerpen", "Köln-West", "Frankfurter Kreuz", "Biebelried", "Feuchtwangen/Crailsheim", "Ulm/Elchingen"],  # A3/A7
    ["Weinsberg", "Leonberg"],  # A81
]

# destinations on the Kaart, each one a toggle in Weergave (`default`: on
# when the page opens). A destination's routes are its main route (the
# shortest one through `via` in order) and one per chain in `alternatives`
# (the shortest route from start through that chain to the destination).
# Zoomed out, the map shows only the stretches of a switched-on route where
# it follows one road (not a local road) for at least MAP_ROUTE_MIN_RUN_KM
# without a break, with a big overview road number; its routes also glow.
MAP_ROUTE_MIN_RUN_KM = 30.0
_ALT_A6_A7 = ["Walldorf", "Weinsberg", "Feuchtwangen/Crailsheim"]            # A6/A7
_ALT_A81 = ["Weinsberg", "Leonberg"]                                          # A6/A81/A8
_ALT_A3_A7 = ["Kerpen", "Köln-West", "Frankfurter Kreuz", "Biebelried",
              "Feuchtwangen/Crailsheim", "Ulm/Elchingen"]                     # bovenlangs: A4/A3/A7
_ALT_ARDENNES = ["Baraque de Fraiture", "Léglise (E25/E411)"]                 # Luik - A26/E25 - Bastogne
_ALT_REIMS = ["Arras (A1/A26)", "Troyes (A26/A5)"]                            # Lille - A26 - Reims - A5
_ALT_ROUEN = ["Péronne (A1/A29)", "Neufchâtel-en-Bray", "Tours-Nord"]         # A29 - A28 Rouen/Le Mans - A10
MAP_DESTINATIONS = [
    dict(key='berwang', label='Berwang', sym='Be', start='Vught', to='Berwang',
         alternatives=[_ALT_A6_A7, _ALT_A81, _ALT_A3_A7]),
    dict(key='serfaus', label='Serfaus', sym='Se', start='Vught', to='Serfaus', via=['Lindau'],
         alternatives=[_ALT_A81, _ALT_A3_A7, ["Memmingen", "Grenztunnel Füssen", "Fernpass", "Zams-Landeck Ost"]]),
    dict(key='valgardena', label='Val Gardena', sym='VG', start='Vught', to='St. Ulrich',
         alternatives=[["Reschenpass", "Meran", "Bozen Süd"],                          # Reschenpass, all year
                       ["Haiming-Ötztal", "Timmelsjoch", "Meran", "Bozen Süd"]]),     # Timmelsjoch, summer only
    # Alps, so also on the standard print map: A12 to Haiming-Ötztal and up the B186 to Längenfeld
    dict(key='oetztal', label='Camping Ötztal', sym='Öt', start='Vught', to='Camping Ötztal'),
    dict(key='bentheim', label='Bad Bentheim', sym='BB', start='Vught', to='Bad Bentheim'),
    # Soete Haert/Port Greve (Schouwen-Duiveland): over Hellegatsplein and the N59 (Grevelingendam); or the A15
    # to Brielle and the N57 over the Haringvlietdam and the Brouwersdam; or the A58 to Goes and the N256 over the
    # Zeelandbrug; or the A58 to Middelburg and the N57 over the Veerse Gatdam and the Oosterscheldekering
    dict(key='soetehaert', label='Soete Haert/Port Greve', sym='SH', start='Vught', to='Soete Haert',
         alternatives=[['Ridderkerk', 'Brielle (A15/N57)'],
                       ['Knooppunt De Poel', 'Zierikzee (N59/N256)'],
                       ['Middelburg-Oost (A58/N57)', 'Burgh-Haamstede (N57/N652)']]),
    dict(key='wirfttal', label='Wirfttal', sym='Wi', start='Vught', to='Wirfttal'),
    dict(key='coffeeride', label='Coffee Ride', sym='CR', start='Vught', to='Coffee Ride'),
    # France: only built in full (--skip-destination voconce,alpedhuez leaves them out entirely)
    dict(key='voconce', label='le Voconce', sym='LV', start='Vught', to='le Voconce',
         via=['Leonard', 'Metz-Nord', 'Les Échets', 'Ternay'],   # Brussel - E411; A46 east of Lyon
         alternatives=[["Leonard", "Metz-Nord", "Lyon-Perrache"],    # through Lyon (Fourvière tunnel), a little shorter
                       _ALT_ARDENNES + ['Les Échets', 'Ternay'], _ALT_REIMS + ['Les Échets', 'Ternay']]),
    dict(key='alpedhuez', label="Alpe d'Huez", sym='AH', start='Vught', to="Alpe d'Huez",
         via=['Leonard', 'Metz-Nord', 'Les Échets'],                                    # E411, A6, A46, A432
         alternatives=[["Leonard", "Metz-Nord", "Dijon (A31", "Bourg-en-Bresse", "Pont-d'Ain"],   # A39/A40/A42
                       _ALT_ARDENNES + ['Les Échets'], _ALT_REIMS + ['Les Échets']]),
    dict(key='grandbois', label='Grand Bois', sym='GB', start='Vught', to='Grand Bois',
         via=['Leonard', 'Metz-Nord', 'Les Échets', 'Ternay'],                                     # A46 east of Lyon
         alternatives=[_ALT_ARDENNES + ['Les Échets', 'Ternay'], _ALT_REIMS + ['Les Échets', 'Ternay']]),
    # west of France: Antwerpen - E17 - Lille - A1 - Paris (A3/A86) - A10 - A71 - A20
    dict(key='petitebrenne', label='La Petite Brenne', sym='PB', start='Vught', to='La Petite Brenne'),
    # the Dordogne: main route over Vierzon and the A20; the alternative the A10 on to Poitiers and the N10 to
    # Angoulême, then the D939 to Périgueux (Rastignac), via Ribérac and Mussidan (le Couderc) or the D674 (Chaudeau)
    dict(key='rastignac', label='Rastignac', sym='Ra', start='Vught', to='Château de Rastignac',
         via=['Vierzon (A71/A20)'], alternatives=[['Poitiers-Sud', 'Périgueux-Est'],
                                                  _ALT_ROUEN + ['Poitiers-Sud', 'Périgueux-Est']]),
    dict(key='couderc', label='le Couderc', sym='LC', start='Vught', to='le Couderc',
         via=['Vierzon (A71/A20)'], alternatives=[['Poitiers-Sud', 'Mussidan (A89'],
                                                  _ALT_ROUEN + ['Poitiers-Sud', 'Mussidan (A89']]),
    # alternatives: the A10 on past Poitiers to Bordeaux and the A62 (also via Rouen and Le Mans)
    dict(key='eglantiere', label="L'Eglantière", sym='LE', start='Vught', to="L'Eglantière",
         alternatives=[['Poitiers-Sud', 'Bordeaux-Lormont'], _ALT_ROUEN + ['Bordeaux-Lormont']]),
    dict(key='lectoure', label='Lac des Trois Vallées', sym='TV', start='Vught', to='Lac des Trois Vallées',
         alternatives=[['Poitiers-Sud', 'Bordeaux-Lormont'], _ALT_ROUEN + ['Bordeaux-Lormont']]),
    # A89 on past La Bachellerie and Périgueux to Montpon-Ménestérol
    dict(key='chaudeau', label='Chaudeau', sym='DC', start='Vught', to='Chaudeau',
         via=['Vierzon (A71/A20)'], alternatives=[['Poitiers-Sud', 'La Couronne'],
                                                  _ALT_ROUEN + ['Poitiers-Sud', 'La Couronne']]),
    # A71 on from Vierzon to Clermont-Ferrand, the A75 to Saint-Flour
    dict(key='taillade', label='La Taillade', sym='Ta', start='Vught', to='La Taillade'),
    # the A7 south of Valence: Montélimar-Sud, and on to Sénas for the Verdon (D561, A51)
    dict(key='chamarade', label='La Chamarade', sym='Cm', start='Vught', to='La Chamarade',
         via=['Leonard', 'Metz-Nord', 'Les Échets', 'Ternay'],
         alternatives=[_ALT_ARDENNES + ['Les Échets', 'Ternay'], _ALT_REIMS + ['Les Échets', 'Ternay']]),
    dict(key='enriou', label="Domaine d'Enriou", sym='DE', start='Vught', to="Domaine d'Enriou",
         via=['Leonard', 'Metz-Nord', 'Les Échets', 'Ternay'],
         alternatives=[_ALT_ARDENNES + ['Les Échets', 'Ternay'], _ALT_REIMS + ['Les Échets', 'Ternay']]),
    # Italy: over the Gotthard (A2), through the Fréjus tunnel (A43/A32) about as far, or through
    # Austria over the Reschenpass (Vinschgau, A22, SR450 Affi - Peschiera, A4 past Milano)
    dict(key='betulle', label='Le Betulle', sym='LB', start='Vught', to='Le Betulle',
         via=['Verzweigung Augst'],
         alternatives=[["Leonard", "Metz-Nord", "Chambéry"], ["Reschenpass", "Meran", "Bozen Süd", "Affi"],
                       ["Kriessern", "Bellinzona-Nord"]]),                    # A13 San Bernardino
    # England: E40 to Calais, the ferry to Dover, M20/M26/M25
    dict(key='brighton', label='Brighton Sun Club', sym='BS', start='Vught', to='Brighton Sun Club'),
    dict(key='southleigh', label='Southleigh Manor', sym='SM', start='Vught', to='Southleigh Manor'),
    # Burgundy: to the A31/A6 at Beaune, then the D974 past Meursault to Santenay
    dict(key='santenay', label='Camping de Santenay', sym='Sa', start='Vught', to='Camping de Santenay', via=['Leonard'],
         alternatives=[_ALT_ARDENNES, _ALT_REIMS]),
    # from Borne: Denmark (A1 past Bremen, A7 through the Elbtunnel, E45, E20) and
    # Rome (the Gotthard, then the A1 from Milano past Bologna and Firenze)
    dict(key='ho', label='Ho Feriecenter (Esbjerg)', sym='Ho', start='Borne', to='Ho Ferie- og Aktivitetscenter'),
    dict(key='roma', label='Roma (Piazza Vidoni)', sym='Ro', start='Borne', to='Roma, Piazza Vidoni'),
    # Grand Bois from Borne through Mulhouse: the A5 to Neuenburg and the A36 past Besançon to Beaune;
    # the alternative the A35 through Alsace (Strasbourg - Colmar) to Mulhouse
    dict(key='grandboisborne', label='Grand Bois (vanuit Borne)', sym='GN', start='Borne', to='Grand Bois', via=['Dreieck Neuenburg', 'Les Échets', 'Ternay'],
         alternatives=[['Innenheim', 'Mulhouse (A35/A36)']]),
    # Berlin, Steigenberger Am Kanzleramt: from Vught (shortest over Arnhem and the
    # A30; the A2 from the Ruhr past Bielefeld as the alternative) and from Borne (A30)
    dict(key='berlijn', label='Berlijn (vanuit Vught)', sym='BV', start='Vught', to='Steigenberger Hotel Am Kanzleramt', alternatives=[['Bielefeld']]),
    dict(key='berlijnborne', label='Berlijn (vanuit Borne)', sym='BN', start='Borne',
         to='Steigenberger Hotel Am Kanzleramt'),
    # Olde Ouwer (Lytse Polder 5, Friesland): from Vught the A27 over the Stichtse Brug and the A6
    # through Flevoland to Joure; from Borne (same toggle) the N35 past Nijverdal and Heino to Zwolle,
    # the A28 and the A32 to Heerenveen - or the A1 and the A50 past Kampen (N50) onto the A6
    dict(key='oldeouwer', label='Olde Ouwer', sym='OO', start='Vught', to='Olde Ouwer',
         via=['Knooppunt Almere'],
         also=[dict(start='Borne', via=['Wierden', 'Knooppunt Lankhorst'],
                    alternatives=[['Beekbergen', 'Knooppunt Hattemerbroek', 'Knooppunt Emmeloord']])]),
    # Allgäu: the A7 past Memmingen to exit Bad Grönenbach, local roads past Kiesels
    dict(key='haldenmuhle', label='Haldenmühle', sym='HM', start='Vught', to='Haldenmühle'),
    # Stubaital: the A13 to Schönberg, the B183/L232 past Neustift to the Mutterbergalm
    dict(key='stubai', label='Stubai (Stubaier Gletscher)', sym='SG', start='Vught', to='Stubaier Gletscher'),
    # Harz: the A44 to Kassel, the A7 north to Seesen, the B243/B242 over Clausthal-Zellerfeld
    dict(key='altenau', label='Altenau (Harz)', sym='Al', start='Vught', to='Altenau',
         also=[dict(start='Borne')]),   # from Borne: A1, A30, A2 to Hannover, the A7 south to Seesen
    # Valkenburg: the A2 to Kruisdonk, the A79 to exit Valkenburg, up the Cauberg
    dict(key='cauberg', label='Landal Cauberg', sym='Ca', start='Vught', to='Landal Cauberg'),
    dict(key='roche', label='La Roche-en-Ardenne', sym='LR', start='Vught', to='La Roche-en-Ardenne'),
    # See im Paznaun: Füssen, the Fernpass, the A12 to Zams-Landeck and back west on the S16 to exit
    # Pians (8), the B188 Paznauntalstraße past Kappl; or the A96 past Lindau and over the Arlberg
    dict(key='see', label='See (Paznaun)', sym='Sp', start='Vught', to='See',
         alternatives=[['Lindau']]),                                  # Bregenz, Arlberg (S16)
    # St. Moritz: over Fließ (the B180 to the Kajetansbrücke, the B184 to Vinadi and the Engadin road 27)
    # and over Chur (the A13 to exit Chur Süd, road 3 over Lenzerheide and the Julierpass)
    dict(key='stmoritz', label='St. Moritz', sym='Mz', start='Vught', to='St. Moritz',
         via=['Fließ', 'Kajetansbrücke'], alternatives=[['Chur Süd']]),
    # Nationales Automuseum - The Loh Collection (Dietzhölztal-Ewersbach): the A45 to exit 23 Wilnsdorf,
    # the L722 past Netphen-Deuz and the L1571 to Ewersbach
    dict(key='automuseum', label='Nationales Automuseum', sym='NA', start='Vught', to='Nationales Automuseum'),
    # Gent (Korenmarkt): from Borne (A1/A50/A59/A58, Antwerpen, the E17 through the Kennedytunnel) and
    # from Alpe d'Huez (A43/A6/A5/A26/A1 past Lille, the A22/E17), both to Gent-Centrum and the B401
    dict(key='gent', label='Gent', sym='Gt', start='Borne', to='Gent (Korenmarkt)',
         also=[dict(start="Alpe d'Huez", via=['Troyes (A26/A5)', 'Arras (A1/A26)'],   # A5/A26 past Reims
                    alternatives=[['Wissous']])]),                                    # A6/A1 past Paris
]

# the destinations in groups, one toggle per group in Weergave (`default`: on
# when the page opens; at first, and on paper, only PRINT_GLOW_DESTINATIONS glow); every
# destination is in exactly one group
DESTINATION_GROUPS = [
    dict(key='gezin', label='Gezinsvakantie', sym='GV', default=True,
         members=['berwang', 'serfaus', 'stubai', 'soetehaert', 'bentheim', 'wirfttal', 'cauberg',
                  'automuseum']),
    dict(key='vroeger', label='Gezinsvakantie vroeger', sym='VR', default=False,
         members=['oetztal', 'haldenmuhle', 'altenau', 'betulle',
                  'grandbois', 'grandboisborne', 'santenay', 'petitebrenne', 'rastignac', 'couderc', 'chaudeau',
                  'eglantiere', 'lectoure', 'taillade', 'chamarade', 'enriou',
                  'ho', 'brighton', 'southleigh']),
    dict(key='misc', label='Miscellaneous', sym='MI', default=False,
         members=['oldeouwer', 'roma', 'berlijn', 'berlijnborne', 'coffeeride', 'roche', 'gent', 'voconce',
                  'valgardena', 'alpedhuez', 'see', 'stmoritz']),
]


def _assign_destination_groups():
    """Each destination's group and default (its group's), checking that
    every destination is in exactly one group."""
    keys = [d['key'] for d in MAP_DESTINATIONS]
    seen = [k for g in DESTINATION_GROUPS for k in g['members']]
    dup = sorted({k for k in seen if seen.count(k) > 1})
    missing = sorted(set(keys) - set(seen))
    unknown = sorted(set(seen) - set(keys))
    if dup or missing or unknown:
        raise SystemExit(f'DESTINATION_GROUPS: twice {dup}, in no group {missing}, unknown {unknown}')
    for g in DESTINATION_GROUPS:
        for d in MAP_DESTINATIONS:
            if d['key'] in g['members']:
                d['group'], d['default'] = g['key'], g['default']


_assign_destination_groups()
SKIPPED_DESTINATIONS = set()   # --skip-destination: keys left out of the build
# the destinations whose routes (main and alternatives) glow on the print map
# and when the html opens
PRINT_GLOW_DESTINATIONS = {'berwang'}
CORRIDOR_GLOW_COLOUR = "#FFC83D"
CORRIDOR_GLOW_WIDTH = 30.0
CORRIDOR_GLOW_LAYERS = 6
# one tab per route in holidays.html, after the map. from: start (default
# DEFAULT_FROM - "from" can't be a keyword argument, so these use dict
# literals instead of dict(...) wherever they override it); to: destination;
# via: junctions the main route must pass, in order; branches: fixed
# branches (default DEFAULT_BRANCHES). Junction names may be partial
# ("Lindau" finds "Lindau-Hörbranz").
SERFAUS_VIA = ["Lindau"]
# the shortest way between Vught and Serfaus is via Füssen and the Fernpass,
# which never passes Lindau - so it would never show up as an automatic
# branch, in either direction
SERFAUS_BRANCHES = DEFAULT_BRANCHES + [["Memmingen", "Grenztunnel Füssen", "Fernpass", "Zams-Landeck Ost"]]
ROUTE_TABS = [
    dict(to="Berwang"),
    dict(to="Serfaus", via=SERFAUS_VIA, branches=SERFAUS_BRANCHES),
    {"from": "Berwang", "to": "Vught"},
    {"from": "Serfaus", "to": "Vught", "via": SERFAUS_VIA, "branches": SERFAUS_BRANCHES},
    # only SERFAUS_BRANCHES' Kerpen->...->Ulm/Elchingen chain is dropped
    # here: its own first node isn't on the Zeewolde<->Serfaus main path
    # (v6's updated OSRM distances changed which route is shortest through
    # Germany), so layout_routes() would crash looking it up - same
    # reasoning as Wirfttal's branches=[] below. The other two chains keep
    # their own endpoints on this main path (Weinsberg/Leonberg via the
    # Walldorf-Karlsruhe-Leonberg stretch, Memmingen/Zams-Landeck Ost
    # directly), so they're kept.
    {"from": "Zeewolde", "to": "Serfaus", "via": SERFAUS_VIA,
     "branches": [SERFAUS_BRANCHES[1], SERFAUS_BRANCHES[2]]},
    {"from": "Serfaus", "to": "Zeewolde", "via": SERFAUS_VIA,
     "branches": [SERFAUS_BRANCHES[1], SERFAUS_BRANCHES[2]]},
    # DEFAULT_BRANCHES (Kerpen...Ulm/Elchingen, Weinsberg...Leonberg) are
    # both south-German chains tied to the Berwang/Serfaus main routes -
    # Wirfttal's route never reaches either, so each branch's own rejoin
    # node would never be on the main path and layout_routes() would
    # crash looking it up. branches=[] opts this tab out instead of using
    # them, but one explicit branch is forced in anyway: Kerensheide +
    # Kaiserbaracke (33% local/country road, over MAX_LOCAL_SHARE, so the
    # automatic search would never surface it on its own - confirmed by
    # user they want to see it regardless). It's written as Vught -> ... ->
    # Wirfttal (both ends already on the main path) rather than just
    # Kerensheide -> Kaiserbaracke, so layout_routes() has a real node to
    # rejoin at.
    dict(to="Wirfttal", branches=[["Vught", "Kerensheide", "Kaiserbaracke", "Wirfttal"]]),
]

# routes that are also written as standalone SVGs (--route-svg-dir), with
# the same settings as their tab
ROUTE_SVGS = [ROUTE_TABS[0], ROUTE_TABS[1]]   # Vught -> Berwang, Vught -> Serfaus


def slug(name):
    """'Lindau-Hörbranz' -> 'lindau-horbranz': for file names."""
    import unicodedata
    s = unicodedata.normalize('NFKD', name).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-')
