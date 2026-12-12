import os
import sqlite3
import json
import numpy as np
import shapely
from shapely.geometry import shape, Polygon
from scipy.spatial import KDTree

db_path = os.path.join(os.path.dirname(__file__), 'papers.db')

# Land/ocean boundaries are defined by precise polygons instead of a coarse
# raster mask, following the strategy used for the site's atlas globes:
#   - Land: standard world-map country polygons (自然资源部 GS(2016)1666 号
#     standard map, converted to WGS84 GeoJSON). A point is land iff it lies
#     inside a country polygon; inter-country gaps (Mediterranean, Caspian,
#     Black Sea, ...) are therefore ocean.
#   - Lakes: Natural Earth 1:110m lakes, subtracted so large inland water
#     bodies (Great Lakes, Baikal, Victoria, ...) render as ocean too.
_LAND_GEOJSON = os.path.join(os.path.dirname(__file__), 'world_land_boundaries.geojson')
_LAKES_GEOJSON = os.path.join(os.path.dirname(__file__), 'world_lakes.geojson')

_land_geom = None
_lake_geom = None


def _split_wrapping_polygon(polygon):
    """Split a polygon whose exterior ring wraps the antimeridian.

    A few countries (Russia, Antarctica) are stored as a single ring spanning
    ~360 deg of longitude, crossing the dateline. As a planar lon/lat polygon
    that ring is invalid and shapely misclassifies whole regions (e.g. a
    spurious band of ocean across eastern Siberia). Cutting the ring at the
    dateline seam yields a valid non-wrapping polygon. Non-wrapping polygons
    are returned unchanged.
    """
    coords = np.asarray(polygon.exterior.coords)
    lon_jumps = np.where(np.abs(np.diff(coords[:, 0])) > 180.0)[0]
    if len(lon_jumps) == 0:
        return [polygon]
    start, end = lon_jumps[0], lon_jumps[-1]
    indices = list(range(end + 1, len(coords))) + list(range(0, start + 1))
    body = np.vstack([coords[indices], coords[indices][0]])
    return [Polygon(body)]


def _split_antimeridian(geometry):
    """Return non-wrapping geometry pieces equivalent to ``geometry``."""
    if geometry.geom_type == 'Polygon':
        return _split_wrapping_polygon(geometry)
    if geometry.geom_type == 'MultiPolygon':
        pieces = []
        for part in geometry.geoms:
            pieces.extend(_split_wrapping_polygon(part))
        return pieces
    return [geometry]


def _load_boundaries():
    """Load and cache the land and lake polygon geometries."""
    global _land_geom, _lake_geom
    if _land_geom is not None:
        return _land_geom, _lake_geom

    with open(_LAND_GEOJSON) as f:
        land_features = json.load(f)['features']
    with open(_LAKES_GEOJSON) as f:
        lake_features = json.load(f)['features']

    # Split any antimeridian-wrapping ring before sanitizing, otherwise
    # make_valid / union produce spurious ocean holes (e.g. eastern Siberia).
    _land_geom = shapely.union_all([
        shapely.make_valid(piece)
        for feature in land_features
        for piece in _split_antimeridian(shape(feature['geometry']))
    ])
    _lake_geom = shapely.union_all([
        shapely.make_valid(shape(feature['geometry']))
        for feature in lake_features
    ])
    return _land_geom, _lake_geom


def _is_land(lon_deg, lat_deg):
    """Return a boolean array: True where the coordinates are land.

    A point is land iff it is inside any country polygon and outside every
    lake polygon.
    """
    land, lakes = _load_boundaries()
    points = shapely.points(lon_deg, lat_deg)
    return shapely.contains(land, points) & ~shapely.contains(lakes, points)


def generate_fibonacci_land_matrix(citations, output_filename, samples=20000):
    print(f"Generating Fibonacci land matrix for {output_filename}...")

    phi = np.pi * (3.0 - np.sqrt(5.0))
    indices = np.arange(samples)
    y = 1 - (indices / float(samples - 1)) * 2
    radius = np.sqrt(1 - y * y)
    theta = phi * indices

    x = np.cos(theta) * radius
    z = np.sin(theta) * radius

    lat_rad = np.arcsin(y)
    lon_rad = np.arctan2(z, x)

    lat_deg = np.degrees(lat_rad)
    lon_deg = np.degrees(lon_rad)

    is_land = _is_land(lon_deg, lat_deg)
    land_lat = lat_deg[is_land]
    land_lon = lon_deg[is_land]

    cartesian_land = np.column_stack((
        np.cos(np.radians(land_lat)) * np.cos(np.radians(land_lon)),
        np.sin(np.radians(land_lat)),
        np.cos(np.radians(land_lat)) * np.sin(np.radians(land_lon))
    ))

    land_counts = {i: 0 for i in range(len(land_lat))}

    if citations:
        tree = KDTree(cartesian_land)

        for c_lat, c_lon, count in citations:
            c_lat_rad = np.radians(c_lat)
            c_lon_rad = np.radians(c_lon)
            c_x = np.cos(c_lat_rad) * np.cos(c_lon_rad)
            c_y = np.sin(c_lat_rad)
            c_z = np.cos(c_lat_rad) * np.sin(c_lon_rad)

            _, idx = tree.query([c_x, c_y, c_z])
            land_counts[idx] += count

    point_cloud = [
        {"lat": float(land_lat[i]), "lon": float(land_lon[i]), "count": count}
        for i, count in land_counts.items()
    ]

    out_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "data", output_filename)
    with open(out_path, "w") as f:
        json.dump(point_cloud, f, indent=2)
        f.write("\n")
    print(f"Saved point matrix to {out_path}")


def _fetch_locations(cursor, category):
    cursor.execute('''
        SELECT g.lat, g.lon, COUNT(pi.institute) as count
        FROM paper_institutes pi
        JOIN geocache g ON pi.institute = g.institute
        WHERE pi.category = ? AND g.lat IS NOT NULL AND g.lon IS NOT NULL
        GROUP BY g.lat, g.lon
    ''', (category,))
    return cursor.fetchall()


def plot_maps():
    if not os.path.exists(db_path):
        print("Database not found. Please run query.py first.")
        return

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    try:
        citing_locations = _fetch_locations(cursor, 'citing')
        if citing_locations:
            generate_fibonacci_land_matrix(citing_locations, "citing_land_matrix.json")
        else:
            print("No citing location data found.")
    except sqlite3.OperationalError as e:
        print(f"Database error: {e}")

    try:
        collab_locations = _fetch_locations(cursor, 'collaborator')
        if collab_locations:
            generate_fibonacci_land_matrix(collab_locations, "collaborators_land_matrix.json")
        else:
            print("No collaborator location data found.")
    except sqlite3.OperationalError as e:
        print(f"Database error: {e}")

    conn.close()


if __name__ == "__main__":
    plot_maps()
