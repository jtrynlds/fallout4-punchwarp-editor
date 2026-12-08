"""Export the two public Any% routes from an editor library to the release bundle."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from punchwarp import DESTINATION_TYPES, Presets

RELEASE_ROUTES = ("Any% Beginner", "Any% Negative Stacking")


def export(library):
    # Editing can continue in an older GUI during export. Migrate only the
    # consistent snapshot, using the same label conversion as the editor.
    with TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "snapshot.sqlite3"
        with closing(sqlite3.connect(library.resolve().as_uri() + "?mode=ro", uri=True)) as db, closing(sqlite3.connect(snapshot)) as copy:
            db.backup(copy)
        routes = []
        library_routes = Presets(snapshot).routes()
        missing = set(RELEASE_ROUTES) - set(library_routes.values())
        if missing:
            raise ValueError("Missing release routes: " + ", ".join(sorted(missing)))
        for route_id, name in library_routes.items():
            if name not in RELEASE_ROUTES:
                continue
            route = {"id": route_id, "name": name}
            for kind in DESTINATION_TYPES:
                route[kind] = [
                    {"setup": pair.setup, "destination": pair.destination, "xyz": list(xyz)}
                    for pair, xyz in Presets(snapshot, kind).entries(route_id)
                ]
            route["loadwarp"] = Presets(snapshot).loadwarps(route_id)
            routes.append(route)
    return routes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    args = parser.parse_args()
    routes = export(args.library)
    output = Path(__file__).resolve().parents[1] / "route-presets.json"
    output.write_text(json.dumps(routes, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    print(f"Exported {len(routes)} routes to {output.name}.")
