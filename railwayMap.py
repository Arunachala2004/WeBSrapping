import requests
import mapbox_vector_tile
from geopy.distance import geodesic
from scipy.spatial import KDTree
import networkx as nx
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from tqdm import tqdm
import math
import time
##############################       important note ----> need to update the below TILE_URL based on time

# Zoom level
ZOOM = 7

# India bounding box
MIN_LAT, MAX_LAT = 6.0, 37.0
MIN_LON, MAX_LON = 68.0, 98.0

# Convert lat/lon → tile x/y at zoom
def latlon_to_tile(lat, lon, z):
    lat_rad = math.radians(lat)
    n = 2.0 ** z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return x, y

min_x, max_y = latlon_to_tile(MIN_LAT, MIN_LON, ZOOM)
max_x, min_y = latlon_to_tile(MAX_LAT, MAX_LON, ZOOM)

stations = []
tracks = []

def fetch_tile(z, x, y, retries=3):
    url = TILE_URL.format(z=z, x=x, y=y)
    for attempt in range(retries):
        try:
            r = requests.get(url, timeout=8)
            if r.status_code == 200:
                return mapbox_vector_tile.decode(r.content)
        except Exception as e:
            time.sleep(1)
    return None

# Collect all tiles within bounding box
tiles = [(ZOOM, x, y) for x in range(min_x, max_x+1) for y in range(min_y, max_y+1)]

print(f"📦 Fetching {len(tiles)} tiles for India at zoom {ZOOM}...")

with ThreadPoolExecutor(max_workers=16) as executor:
    futures = {executor.submit(fetch_tile, z, x, y): (z, x, y) for z, x, y in tiles}
    for future in tqdm(as_completed(futures), total=len(futures), desc="Downloading"):
        tile = future.result()
        if not tile:
            continue

        # Debug: list available layer names
        # print("Layers:", tile.keys())

        # Extract stations
        for layer in ["station", "stn"]:  # possible layer names
            for f in tile.get(layer, {}).get("features", []):
                if f["geometry"]["type"] == "Point":
                    coords = f["geometry"]["coordinates"]
                    props = f["properties"]
                    stations.append({
                        "name": props.get("stnname", props.get("name", "Unknown")),
                        "lon": coords[0],
                        "lat": coords[1]
                    })

        # Extract railway tracks (correct layer = 'track')
        for f in tile.get("track", {}).get("features", []):
            coords = f["geometry"]["coordinates"]

            # Handle both LineString and MultiLineString cases
            if f["geometry"]["type"] == "LineString":
                line = coords
            elif f["geometry"]["type"] == "MultiLineString":
                line = coords[0]  # take first part
            else:
                continue

            if len(line) >= 2:
                # GeoJSON order = [lon, lat], convert to (lat, lon)
                start = (line[0][1], line[0][0])
                end = (line[-1][1], line[-1][0])
                tracks.append((start, end))

print(f"✅ Collected {len(stations)} stations and {len(tracks)} track segments")

# Build KDTree for snapping stations
if not stations:
    print("⚠️ No stations found! Check available layer names in style.json")
    exit()

station_coords = [(s["lat"], s["lon"]) for s in stations]
station_names = [s["name"] for s in stations]
tree = KDTree(station_coords)

# Build graph
G = nx.Graph()
for s in stations:
    G.add_node(s["name"], lon=float(s["lon"]), lat=float(s["lat"]))


######################
if len(tracks) > 0:
    print("🔍 Sample track debug:")
    for i, (start, end) in enumerate(tracks[:5]):
        d1, idx1 = tree.query(start)
        d2, idx2 = tree.query(end)
        print(f"Track {i}: start={start}, nearest={station_names[idx1]} ({d1:.4f}°), "
              f"end={end}, nearest={station_names[idx2]} ({d2:.4f}°)")

# Snapping tolerance in degrees (~1° ≈ 111 km)
SNAP_TOL = 0.2   # about 22 km

for start, end in tracks:
    dist1, idx1 = tree.query(start)
    dist2, idx2 = tree.query(end)

    if dist1 < SNAP_TOL and dist2 < SNAP_TOL:
        st1, st2 = station_names[idx1], station_names[idx2]
        if st1 != st2:
            # Ensure valid lat/lon
            if -90 <= start[0] <= 90 and -180 <= start[1] <= 180 \
               and -90 <= end[0] <= 90 and -180 <= end[1] <= 180:
                weight = geodesic((start[0], start[1]), (end[0], end[1])).km
                if not G.has_edge(st1, st2):
                    G.add_edge(st1, st2, weight=weight)


print(f"✅ Graph built: {G.number_of_nodes()} stations, {G.number_of_edges()} edges")

# Export to files
nx.write_graphml(G, "railway_network.graphml")

with open("stations.json", "w") as f:
    json.dump(stations, f, indent=2)

with open("edges.json", "w") as f:
    edges = [{"from": u, "to": v, "distance_km": d["weight"]}
             for u, v, d in G.edges(data=True)]
    json.dump(edges, f, indent=2)


print("📂 Exported: stations.json, edges.json, railway_network.graphml")
