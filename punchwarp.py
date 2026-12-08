"""Route presets and live movement destinations for Fallout 4."""
from contextlib import closing, contextmanager
import ctypes as ct
from ctypes import wintypes as wt
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import struct
from typing import NamedTuple


XYZ = struct.Struct("<3f")
# PlayerCoverData begins with coverLocation followed directly by peekLocation.
COVER_POINTS_SIZE = 2 * XYZ.size
COVER_TIMER_OFFSET = COVER_POINTS_SIZE  # PlayerCoverData.peekTimer
COVER_TIMER_IDLE = bytes.fromhex("ffff7fff")  # -FLT_MAX after consuming a slide
COVER_STATE_OFFSET = 0x24  # PlayerCoverData.peekState, after the three timers
COVER_IDLE = struct.pack("<i", 0)
COVER_ADS_READY = struct.pack("<i", 3)
EMPTY_DESTINATION = bytes.fromhex("ffff7f7f") * 3
PUNCHWARP_FLAG_DISTANCE = 216  # bytes before destination X on both supported builds
AXES = ("X", "Y", "Z")
GENERAL_ROUTE = 1
PUNCHWARP = "punchwarp"
COVERSLIDE = "coverslide"
DESTINATION_TYPES = (PUNCHWARP, COVERSLIDE)
BUNDLED_PRESETS = Path(__file__).with_name("route-presets.json")
DEFAULT_WARP_DELAY_MS = 750
MAX_WARP_DELAY_MS = 1500


class Locations(NamedTuple):
    setup: str
    destination: str

    @classmethod
    def from_fields(cls, setup, destination):
        setup, destination = setup.strip(), destination.strip()
        if not setup and not destination:
            raise ValueError("Enter a setup location or a destination.")
        return cls(setup, destination)

    @property
    def label(self):
        if self.setup and self.destination and self.setup != self.destination:
            return f"{self.setup} → {self.destination}"
        return self.setup or self.destination

    @property
    def key(self):
        # Either field alone identifies the same place for duplicate checks.
        place = (self.setup or self.destination).casefold()
        pair = (self.setup.casefold() or place, self.destination.casefold() or place)
        # Keep ordinary single-place keys readable. A JSON array occupies a
        # separate namespace and handles punctuation inside either field.
        if pair[0] == pair[1] and not pair[0].startswith("["):
            return pair[0]
        return json.dumps(pair, ensure_ascii=False)


def locations(value):
    if isinstance(value, Locations):
        return Locations.from_fields(*value)
    parts = re.split(r"\s*→\s*|\s+->\s+", value, maxsplit=1)
    if len(parts) == 2:
        return Locations.from_fields(*parts)
    match = re.fullmatch(r"(.+)\s+\(([^()]+)\)", value.strip())
    if match and not re.fullmatch(r"copy(?: \d+)?", match[2], re.IGNORECASE):
        return Locations.from_fields(match[1], match[2])
    return Locations.from_fields("", value)


class CoverLayout(NamedTuple):
    player_pointer_rva: int
    player_vtable_rva: int
    destination_offset: int
    legacy_timer: bool = False


class CoverSetup(NamedTuple):
    points: bytes
    timer: bytes
    state: bytes

    def armed(self, layout):
        if self.state not in (COVER_IDLE, COVER_ADS_READY):
            return None
        if layout.legacy_timer and self.timer != COVER_TIMER_IDLE:
            seconds, = struct.unpack("<f", self.timer)
            return True if math.isfinite(seconds) and seconds >= 0 else None
        return self.state == COVER_ADS_READY


class GameBuild(NamedTuple):
    version: str
    coordinate_rva: int
    cover: CoverLayout | None = None
    pathing_vtable_rva: int | None = None
    # Accumulated melee path time and its timeout, in seconds.
    path_timer: tuple[int, int] | None = None


# The PE timestamp and image size identify the layout of Fallout4.exe.
BUILDS = {
    (0x563B8BA7, 0x07E72000): GameBuild("1.1.30.0", 0x07054608, CoverLayout(0x06F1BC80, 0x038A80C8, 0x630, legacy_timer=True),
                                         0x0385B448, (0x044ED0EC, 0x044ED170)),
    (0x57A0FCD7, 0x06C52000): GameBuild("1.7.9.0", 0x0597BCF8, CoverLayout(0x0587C0A8, 0x02C4D608, 0x698),
                                         0x02C0A6F8, (0x0365F22C, 0x0365F2C8)),
}
SUPPORTED_VERSIONS = " or ".join(build.version for build in BUILDS.values())


def warp_delay_ms(value):
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,4}", text) or int(text) > MAX_WARP_DELAY_MS:
        raise ValueError(f"Enter a warp delay in whole milliseconds from 0 to {MAX_WARP_DELAY_MS}.")
    return int(text)


def coordinates(values, kind=PUNCHWARP):
    if len(values) != 3:
        raise ValueError("Enter all three coordinates.")
    result = []
    for axis, value in zip(AXES, values):
        try:
            value = float(value)
            if not math.isfinite(value):
                raise ValueError
            # Presets and the game use the same IEEE single-precision value.
            result.append(struct.unpack("<f", struct.pack("<f", value))[0])
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{axis} must be a finite number within the game's coordinate range.") from None
    if XYZ.pack(*result) == EMPTY_DESTINATION:
        raise ValueError(f"Those values represent an empty {kind} destination.")
    return tuple(result)


def relocated_cover_points(xyz, pair):
    cover = coordinates(XYZ.unpack_from(pair), COVERSLIDE)
    peek = coordinates(XYZ.unpack_from(pair, XYZ.size), COVERSLIDE)
    new_peek = coordinates([dest + (p - c) for dest, p, c in zip(xyz, peek, cover)], COVERSLIDE)
    return XYZ.pack(*xyz) + XYZ.pack(*new_peek)


class Presets:
    def __init__(self, path=None, kind=PUNCHWARP):
        if kind not in DESTINATION_TYPES:
            raise ValueError("Unknown destination type.")
        self.kind = kind
        self.use_starter = path is None
        if path is None:
            local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
            relative = Path("Fallout 4 Save Editor") / "punchwarp-presets.sqlite3"
            path = local / relative
            if not path.is_file():
                # Store Python can redirect LOCALAPPDATA writes into its package.
                # Keep using an existing editor library when switching to the EXE.
                stores = (local / "Packages").glob(f"PythonSoftwareFoundation.Python.*/LocalCache/Local/{relative.as_posix()}")
                path = max((p for p in stores if p.is_file()), key=lambda p: p.stat().st_mtime_ns, default=path)
        self.path = Path(path)

    @contextmanager
    def database(self, *, write=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version < 5 or write:
                # Another editor may be upgrading the same library. Recheck
                # under the write lock before changing the original table.
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                fresh = False
                if version == 0:
                    existing = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='presets'").fetchone()
                    fresh = self.use_starter and existing is None
                    self.create_route_library(db, default_routes=not fresh)
                    version = 1
                if version == 1:
                    db.execute("ALTER TABLE routes ADD COLUMN position INTEGER NOT NULL DEFAULT 0")
                    db.execute("UPDATE routes SET position=id")
                    db.execute("ALTER TABLE presets ADD COLUMN position INTEGER NOT NULL DEFAULT 0")
                    # Keep the exact display order used by the previous editor.
                    rows = db.execute("SELECT rowid FROM presets ORDER BY route_id, key").fetchall()
                    db.executemany("UPDATE presets SET position=? WHERE rowid=?",
                                   ((position, rowid) for position, (rowid,) in enumerate(rows, 1)))
                    version = 2
                if version == 2:
                    db.execute("ALTER TABLE presets RENAME TO punchwarp_v2")
                    db.execute("""CREATE TABLE presets (
                        route_id INTEGER NOT NULL REFERENCES routes(id),
                        kind TEXT NOT NULL CHECK(kind IN ('punchwarp', 'coverslide')),
                        key TEXT NOT NULL, name TEXT NOT NULL, x REAL NOT NULL, y REAL NOT NULL, z REAL NOT NULL,
                        position INTEGER NOT NULL, PRIMARY KEY(route_id, kind, key)
                    )""")
                    db.execute("""INSERT INTO presets (route_id, kind, key, name, x, y, z, position)
                        SELECT route_id, 'punchwarp', key, name, x, y, z, position FROM punchwarp_v2""")
                    db.execute("DROP TABLE punchwarp_v2")
                    version = 3
                if version == 3:
                    self.migrate_locations(db)
                    version = 4
                if version == 4:
                    # The previous editor mirrored single labels into both
                    # columns and did not record which field was entered.
                    db.execute("UPDATE presets SET setup='' WHERE setup=destination")
                    db.execute("PRAGMA user_version = 5")
                    version = 5
                if version == 5:
                    # Additive table: older editors can still read and edit this preset library.
                    db.execute("""CREATE TABLE IF NOT EXISTS route_loadwarps (
                        route_id INTEGER NOT NULL REFERENCES routes(id),
                        source TEXT NOT NULL, position INTEGER NOT NULL, PRIMARY KEY(route_id, source)
                    )""")
                if fresh:
                    self.load_bundle(db, fresh=True)
            if version != 5:
                raise sqlite3.DatabaseError("This preset library requires a newer editor.")
            yield db

    @staticmethod
    def migrate_locations(db):
        db.execute("ALTER TABLE presets RENAME TO presets_v3")
        db.execute("""CREATE TABLE presets (
            route_id INTEGER NOT NULL REFERENCES routes(id), kind TEXT NOT NULL CHECK(kind IN ('punchwarp','coverslide')),
            key TEXT NOT NULL, setup TEXT NOT NULL, destination TEXT NOT NULL, x REAL NOT NULL, y REAL NOT NULL,
            z REAL NOT NULL, position INTEGER NOT NULL, PRIMARY KEY(route_id, kind, key)
        )""")
        rows = db.execute("SELECT route_id, kind, name, x, y, z, position FROM presets_v3 ORDER BY position, key").fetchall()
        # Reserve literal labels first. Legacy aliases for the same pair keep
        # their original text if splitting would otherwise merge two presets.
        used = set()
        for route, kind, name, x, y, z, pos in sorted(rows, key=lambda r: locations(r[2]).label != r[2]):
            pair = locations(name)
            if (route, kind, pair.key) in used:
                pair = Locations.from_fields("", name)
            db.execute("INSERT INTO presets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (route, kind, pair.key, *pair, x, y, z, pos))
            used.add((route, kind, pair.key))
        db.execute("DROP TABLE presets_v3")

    @staticmethod
    def create_route_library(db, *, default_routes=True):
        db.execute("""CREATE TABLE routes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, name TEXT NOT NULL
        )""")
        if default_routes:
            for name in ("General", "Any%", "All Achievements", "Beginner (DAISY)"):
                db.execute("INSERT INTO routes (key, name) VALUES (?, ?)", (name.casefold(), name))
        legacy = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='presets'").fetchone()
        if legacy:
            db.execute("ALTER TABLE presets RENAME TO legacy_presets")
        db.execute("""CREATE TABLE presets (
            route_id INTEGER NOT NULL REFERENCES routes(id), key TEXT NOT NULL, name TEXT NOT NULL,
            x REAL NOT NULL, y REAL NOT NULL, z REAL NOT NULL, PRIMARY KEY (route_id, key)
        )""")
        if legacy:
            db.execute("""INSERT INTO presets (route_id, key, name, x, y, z)
                SELECT ?, key, name, x, y, z FROM legacy_presets""", (GENERAL_ROUTE,))
            db.execute("DROP TABLE legacy_presets")

    def routes(self):
        with self.database() as db:
            return dict(db.execute("SELECT id, name FROM routes ORDER BY position, id"))

    @staticmethod
    def load_bundle(db, *, fresh=False):
        routes = json.loads(BUNDLED_PRESETS.read_text(encoding="utf-8"))
        if fresh and not any(route["id"] == GENERAL_ROUTE for route in routes):
            raise ValueError("The bundled route library is missing its default tab.")
        added_routes = added_presets = 0
        for route in routes:
            name = route["name"]
            key = name.casefold()
            added_routes += db.execute("""INSERT INTO routes (id, key, name, position)
                SELECT ?, ?, ?, COALESCE(MAX(position), 0) + 1 FROM routes WHERE 1
                ON CONFLICT(key) DO NOTHING""", (route["id"] if fresh else None, key, name)).rowcount
            route_id, = db.execute("SELECT id FROM routes WHERE key=?", (key,)).fetchone()
            for kind in DESTINATION_TYPES:
                for preset in route[kind]:
                    pair = (locations(preset["name"]) if "name" in preset else
                            Locations.from_fields(preset.get("setup", ""), preset.get("destination", "")))
                    xyz = coordinates(preset["xyz"], kind)
                    added_presets += db.execute("""INSERT INTO presets (route_id, kind, key, setup, destination, x, y, z, position)
                        SELECT ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(MAX(position), 0) + 1 FROM presets WHERE route_id=? AND kind=?
                        ON CONFLICT(route_id, kind, key) DO NOTHING""",
                        (route_id, kind, pair.key, *pair, *xyz, route_id, kind)).rowcount
            for source in route.get("loadwarp", []):
                added_presets += Presets.append_loadwarp(db, route_id, source)
        return added_routes, added_presets

    def import_bundled(self):
        with self.database(write=True) as db:
            return self.load_bundle(db)

    def save_route(self, name, route=None):
        name = name.strip()
        if not name:
            raise ValueError("Enter a route name.")
        with self.database() as db:
            try:
                if route is None:
                    return db.execute("""INSERT INTO routes (key, name, position)
                                      SELECT ?, ?, COALESCE(MAX(position), 0) + 1 FROM routes""",
                                      (name.casefold(), name)).lastrowid
                if not db.execute("UPDATE routes SET key=?, name=? WHERE id=?",
                                  (name.casefold(), name, route)).rowcount:
                    raise ValueError("This route no longer exists.")
            except sqlite3.IntegrityError:
                raise ValueError(f"A route named “{name}” already exists.") from None
            return route

    def delete_route(self, route):
        if route == GENERAL_ROUTE:
            raise ValueError("Keep the default tab for unassigned presets.")
        with self.database() as db:
            try:
                db.execute("DELETE FROM routes WHERE id=?", (route,))
            except sqlite3.IntegrityError:
                raise ValueError("Move or delete the presets in this route first.") from None

    def all(self, route=GENERAL_ROUTE):
        return [(pair.label, xyz) for pair, xyz in self.entries(route)]

    def loadwarps(self, route):
        with self.database() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='route_loadwarps'").fetchone():
                return []
            return [source for source, in db.execute(
                "SELECT source FROM route_loadwarps WHERE route_id=? ORDER BY position, source", (route,))]

    @staticmethod
    def append_loadwarp(db, route, source):
        if not isinstance(source, str) or len(source) != 8 or any(c not in "0123456789ABCDEF" for c in source):
            raise ValueError("A loadwarp needs an eight-digit uppercase catalog reference.")
        return db.execute("""INSERT INTO route_loadwarps (route_id, source, position)
            SELECT ?, ?, COALESCE(MAX(position), 0) + 1 FROM route_loadwarps WHERE route_id=?
            ON CONFLICT(route_id, source) DO NOTHING""", (route, source, route)).rowcount

    def add_loadwarp(self, route, source):
        with self.database(write=True) as db:
            return bool(self.append_loadwarp(db, route, source))

    def remove_loadwarp(self, route, source):
        with self.database(write=True) as db:
            db.execute("DELETE FROM route_loadwarps WHERE route_id=? AND source=?", (route, source))

    def transfer_loadwarp(self, route, source, destination, *, move):
        with self.database(write=True) as db:
            if not db.execute("SELECT 1 FROM route_loadwarps WHERE route_id=? AND source=?", (route, source)).fetchone():
                raise ValueError("The selected entrance is no longer in this route.")
            if not self.append_loadwarp(db, destination, source):
                raise ValueError("The destination route already contains this entrance.")
            if move:
                db.execute("DELETE FROM route_loadwarps WHERE route_id=? AND source=?", (route, source))

    def load_preference(self, key, default):
        with self.database() as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='editor_preferences'").fetchone()
            if exists:
                row = db.execute("SELECT value FROM editor_preferences WHERE key=?", (key,)).fetchone()
                if row:
                    return row[0]
        return default

    def save_preference(self, key, value):
        with self.database(write=True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS editor_preferences (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
            db.execute("INSERT INTO editor_preferences VALUES (?, ?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def load_warp_delay(self):
        return warp_delay_ms(self.load_preference("warp_delay_ms", DEFAULT_WARP_DELAY_MS))

    def save_warp_delay(self, value):
        self.save_preference("warp_delay_ms", warp_delay_ms(value))

    def entries(self, route=GENERAL_ROUTE):
        with self.database() as db:
            return [(Locations(setup, destination), (x, y, z)) for setup, destination, x, y, z in
                    db.execute("SELECT setup, destination, x, y, z FROM presets WHERE route_id=? AND kind=? ORDER BY position, key",
                               (route, self.kind))]

    def save(self, name, values, route=GENERAL_ROUTE, *, previous=None, create_only=False):
        pair = locations(name)
        xyz = coordinates(values, self.kind)
        with self.database() as db:
            if previous is not None:
                try:
                    updated = db.execute("""UPDATE presets SET key=?, setup=?, destination=?, x=?, y=?, z=?
                        WHERE route_id=? AND kind=? AND key=?""",
                        (pair.key, *pair, *xyz, route, self.kind, locations(previous).key))
                except sqlite3.IntegrityError:
                    raise ValueError(f"This route already has a preset for “{pair.label}”.") from None
                if not updated.rowcount:
                    raise ValueError("The selected preset no longer exists.")
                return
            saved = db.execute("""INSERT INTO presets (route_id, kind, key, setup, destination, x, y, z, position)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?,
                    (SELECT COALESCE(MAX(position), 0) + 1 FROM presets WHERE route_id=? AND kind=?))
                ON CONFLICT(route_id, kind, key) DO UPDATE SET setup=excluded.setup, destination=excluded.destination,
                x=excluded.x, y=excluded.y, z=excluded.z WHERE ?""",
                (route, self.kind, pair.key, *pair, *xyz, route, self.kind, not create_only))
            if not saved.rowcount:
                raise ValueError("This preset already exists. Select its row to update it.")

    def delete(self, name, route=GENERAL_ROUTE):
        with self.database() as db:
            db.execute("DELETE FROM presets WHERE route_id=? AND kind=? AND key=?", (route, self.kind, locations(name).key))

    def duplicate(self, name, copy_name, route=GENERAL_ROUTE, *, destination=None):
        copy_pair = locations(copy_name)
        if destination is None:
            destination = route
        with self.database(write=True) as db:
            source = db.execute("SELECT position, x, y, z FROM presets WHERE route_id=? AND kind=? AND key=?",
                                (route, self.kind, locations(name).key)).fetchone()
            if source is None:
                raise ValueError("The selected preset no longer exists in this route.")
            position, x, y, z = source
            if destination == route:
                db.execute("UPDATE presets SET position=position+1 WHERE route_id=? AND kind=? AND position>?",
                           (route, self.kind, position))
            else:
                position, = db.execute("SELECT COALESCE(MAX(position), 0) FROM presets WHERE route_id=? AND kind=?",
                                       (destination, self.kind)).fetchone()
            try:
                copied = db.execute("""INSERT INTO presets (route_id, kind, key, setup, destination, position, x, y, z)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(route_id, kind, key) DO NOTHING""",
                    (destination, self.kind, copy_pair.key, *copy_pair, position + 1, x, y, z)).rowcount
            except sqlite3.IntegrityError:
                raise ValueError("The destination route no longer exists.") from None
            if not copied:
                raise ValueError(f"The destination route already has a preset named “{copy_pair.label}”.")

    def move(self, name, source, destination):
        if source == destination:
            return
        pair = locations(name)
        with self.database() as db:
            moved = db.execute("""UPDATE OR IGNORE presets SET route_id=?,
                position=(SELECT COALESCE(MAX(position), 0) + 1 FROM presets WHERE route_id=? AND kind=?)
                WHERE route_id=? AND kind=? AND key=?""",
                (destination, destination, self.kind, source, self.kind, pair.key)).rowcount
            if not moved:
                if db.execute("SELECT 1 FROM presets WHERE route_id=? AND kind=? AND key=?",
                              (source, self.kind, pair.key)).fetchone():
                    raise ValueError(f"The destination route already has a preset named “{pair.label}”.")
                raise ValueError("The selected preset no longer exists in this route.")

    def reorder(self, route, step, *, preset=None, loadwarp=None):
        """Swap a route, or a preset in that route, with its immediate neighbor."""
        if step not in (-1, 1):
            raise ValueError("Move one position at a time.")
        with self.database(write=True) as db:
            if loadwarp is not None:
                positions = dict(db.execute("SELECT source, position FROM route_loadwarps WHERE route_id=? ORDER BY position, source",
                                            (route,)))
                key = loadwarp
                update = "UPDATE route_loadwarps SET position=? WHERE source=? AND route_id=?"
                scope = (route,)
            elif preset is None:
                positions = dict(db.execute("SELECT id, position FROM routes ORDER BY position, id"))
                key = route
                update = "UPDATE routes SET position=? WHERE id=?"
                scope = ()
            else:
                positions = dict(db.execute("SELECT key, position FROM presets WHERE route_id=? AND kind=? ORDER BY position, key",
                                            (route, self.kind)))
                key = locations(preset).key
                update = "UPDATE presets SET position=? WHERE key=? AND route_id=? AND kind=?"
                scope = (route, self.kind)
            if key not in positions:
                raise ValueError("The selected item no longer exists.")
            ordered = list(positions)
            target = ordered.index(key) + step
            if 0 <= target < len(ordered):
                neighbor = ordered[target]
                db.executemany(update, ((positions[neighbor], key, *scope), (positions[key], neighbor, *scope)))


class ProcessEntry(ct.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ct.c_size_t), ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG), ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260),
    ]


class MemoryRegion(ct.Structure):
    _fields_ = [
        ("base", ct.c_void_p), ("allocation", ct.c_void_p), ("allocation_protect", wt.DWORD),
        ("partition", wt.WORD), ("size", ct.c_size_t), ("state", wt.DWORD),
        ("protect", wt.DWORD), ("kind", wt.DWORD),
    ]


def check_image(header):
    if len(header) >= 64 and header[:2] == b"MZ":
        offset, = struct.unpack_from("<I", header, 60)
        if offset + 84 <= len(header) and header[offset:offset+4] == b"PE\0\0":
            machine, _, timestamp = struct.unpack_from("<HHI", header, offset+4)
            optional = offset+24
            image_size, = struct.unpack_from("<I", header, optional+56)
            magic, = struct.unpack_from("<H", header, optional)
            if machine == 0x8664 and magic == 0x20b:
                build = BUILDS.get((timestamp, image_size))
                if build is not None:
                    return build
    raise ValueError(f"Unrecognized Fallout 4 executable. Supported builds are {SUPPORTED_VERSIONS}.")


class Fallout4:
    """Resolve the game's module base for each action, including after a restart."""
    def __init__(self):
        if os.name != "nt" or ct.sizeof(ct.c_void_p) != 8:
            raise OSError("Reading the game requires 64-bit Python on Windows.")
        self.display_name = "Fallout 4"
        self.api = ct.WinDLL("kernel32", use_last_error=True)
        ptr, size = ct.c_void_p, ct.c_size_t
        def bind(name, result, *args):
            fn = getattr(self.api, name)
            fn.restype, fn.argtypes = result, args
            return fn
        self.snapshot = bind("CreateToolhelp32Snapshot", wt.HANDLE, wt.DWORD, wt.DWORD)
        self.first = bind("Process32FirstW", wt.BOOL, wt.HANDLE, ct.POINTER(ProcessEntry))
        self.next = bind("Process32NextW", wt.BOOL, wt.HANDLE, ct.POINTER(ProcessEntry))
        self.open = bind("OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
        self.close = bind("CloseHandle", wt.BOOL, wt.HANDLE)
        self.modules = bind("K32EnumProcessModules", wt.BOOL, wt.HANDLE, ct.POINTER(wt.HMODULE),
                            wt.DWORD, ct.POINTER(wt.DWORD))
        self.query = bind("VirtualQueryEx", size, wt.HANDLE, ptr, ct.POINTER(MemoryRegion), size)
        self.read_memory = bind("ReadProcessMemory", wt.BOOL, wt.HANDLE, ptr, ptr, size, ct.POINTER(size))
        self.write_memory = bind("WriteProcessMemory", wt.BOOL, wt.HANDLE, ptr, ptr, size, ct.POINTER(size))
        self.get_exit_code = bind("GetExitCodeProcess", wt.BOOL, wt.HANDLE, ct.POINTER(wt.DWORD))

    def process_exit_code(self, process):
        code = wt.DWORD()
        if not self.get_exit_code(process, ct.byref(code)):
            raise ct.WinError(ct.get_last_error())
        return None if code.value == 259 else code.value  # STILL_ACTIVE

    def game_pid(self):
        snapshot = self.snapshot(0x02, 0)  # TH32CS_SNAPPROCESS
        if snapshot == ct.c_void_p(-1).value:
            raise ct.WinError(ct.get_last_error())
        matches = []
        try:
            entry = ProcessEntry()
            entry.dwSize = ct.sizeof(entry)
            found = self.first(snapshot, ct.byref(entry))
            while found:
                if entry.szExeFile.casefold() == "fallout4.exe":
                    matches.append(entry.th32ProcessID)
                found = self.next(snapshot, ct.byref(entry))
            if ct.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                raise ct.WinError(ct.get_last_error())
        finally:
            self.close(snapshot)
        if not matches:
            raise ValueError(f"Start Fallout 4 {SUPPORTED_VERSIONS} to read or apply coordinates.")
        if len(matches) > 1:
            raise ValueError("Multiple Fallout 4 sessions are running. Keep one open to select it.")
        return matches[0]

    def read_bytes(self, process, address, length):
        data = ct.create_string_buffer(length)
        done = ct.c_size_t()
        if not self.read_memory(process, address, data, length, ct.byref(done)):
            raise ct.WinError(ct.get_last_error())
        if done.value != length:
            raise ct.WinError(299)  # ERROR_PARTIAL_COPY
        return data.raw

    def writable_region(self, process, address, length, kind, allocation=None):
        region = MemoryRegion()
        if not self.query(process, address, ct.byref(region), ct.sizeof(region)):
            raise ct.WinError(ct.get_last_error())
        if (region.kind != kind or region.state != 0x1000 or region.protect != 0x04
                or (allocation is not None and region.allocation != allocation)
                or not region.base <= address <= region.base + region.size - length):
            raise OSError("The destination is outside the expected writable game data.")

    def destination_address(self, process, base, build, kind):
        if kind == PUNCHWARP:
            address = base + build.coordinate_rva
            self.writable_region(process, address, XYZ.size, 0x1000000, base)
            return address
        if kind != COVERSLIDE:
            raise ValueError("Unknown destination type.")
        layout = build.cover
        if layout is None:
            raise ValueError(f"The coverslide address has not been verified for Fallout 4 {build.version}.")
        # PlayerCharacter is allocated by the game. Resolve the singleton each
        # time and check both its primary vtable and the player reference FormID.
        root = base + layout.player_pointer_rva
        self.writable_region(process, root, 8, 0x1000000, base)
        ptr = self.read_bytes(process, root, 8)
        player, = struct.unpack("<Q", ptr)
        if not player:
            raise ValueError("Load a character before reading or applying a coverslide destination.")
        self.writable_region(process, player, layout.destination_offset + COVER_POINTS_SIZE, 0x20000)
        header = self.read_bytes(process, player, 24)
        vtable, = struct.unpack_from("<Q", header)
        form_id, = struct.unpack_from("<I", header, 0x14)
        if (vtable != base + layout.player_vtable_rva or form_id != 0x14
                or self.read_bytes(process, root, 8) != ptr):
            raise OSError("Could not verify the current player object. Try again after the character loads.")
        return player + layout.destination_offset

    @contextmanager
    def session(self, *, write=False):
        rights = 0x0400 | 0x0010  # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
        if write:
            rights |= 0x0008 | 0x0020  # PROCESS_VM_OPERATION | PROCESS_VM_WRITE
        process = self.open(rights, False, self.game_pid())
        if not process:
            raise ct.WinError(ct.get_last_error())
        try:
            module = wt.HMODULE()
            needed = wt.DWORD()
            if not self.modules(process, ct.byref(module), ct.sizeof(module), ct.byref(needed)):
                raise ct.WinError(ct.get_last_error())
            if not module.value or needed.value < ct.sizeof(module):
                raise OSError("The game is still starting. Try reading again after it loads.")
            build = check_image(self.read_bytes(process, module.value, 4096))
            self.display_name = f"Fallout 4 {build.version}"
            yield process, module.value, build
        finally:
            self.close(process)

    @contextmanager
    def field(self, kind=PUNCHWARP, *, write=False):
        with self.session(write=write) as (process, base, build):
            yield process, self.destination_address(process, base, build, kind)

    def write_verified(self, process, address, data):
        written = ct.c_size_t()
        if not self.write_memory(process, address, ct.create_string_buffer(data), len(data), ct.byref(written)):
            raise ct.WinError(ct.get_last_error())
        if written.value != len(data) or self.read_bytes(process, address, len(data)) != data:
            raise OSError("Fallout 4 did not retain the requested change. Check the game state.")

    def punchwarp_block(self, process, base, build):
        if build.pathing_vtable_rva is None:
            raise ValueError(f"Punchwarp setup controls have not been verified on {build.version}.")
        flag = base + build.coordinate_rva - PUNCHWARP_FLAG_DISTANCE
        size = PUNCHWARP_FLAG_DISTANCE + XYZ.size
        self.writable_region(process, flag, size, 0x1000000, base)
        return self.read_bytes(process, flag, size)

    def idle_punchwarp_state(self, process, base, build, *, require_path):
        state = self.punchwarp_block(process, base, build)
        active, = struct.unpack_from("<I", state)
        cooldown, phase = struct.unpack_from("<ff", state, PUNCHWARP_FLAG_DISTANCE - 92)
        if active not in (0, 1) or (cooldown, phase) != (0.0, -1.0):
            raise ValueError("Finish the VATS attack and leave VATS before changing a punchwarp.")
        request, count = struct.unpack_from("<QI", state, PUNCHWARP_FLAG_DISTANCE - 16)
        if request:
            if count != 1:
                raise ValueError("The melee path is busy. Leave VATS and retry.")
            self.writable_region(process, request, 12, 0x20000)
            vtable, refs = struct.unpack("<QI", self.read_bytes(process, request, 12))
            if refs != 1 or vtable != base + build.pathing_vtable_rva:
                raise ValueError("The melee path is busy or has changed. Leave VATS and retry.")
        elif require_path or active:
            raise ValueError("Fallout 4 has no retained melee path. Make a blocked melee VATS attempt, leave VATS, then retry.")
        return request, active, state[-XYZ.size:]

    def arm_punchwarp(self, values, *, delay_ms=None):
        xyz = coordinates(values)
        data = XYZ.pack(*xyz)
        if delay_ms is not None:
            delay_ms = warp_delay_ms(delay_ms)
        with self.session(write=True) as (process, base, build):
            dest = base + build.coordinate_rva
            flag = dest - PUNCHWARP_FLAG_DISTANCE

            def ready_state():
                return self.idle_punchwarp_state(process, base, build, require_path=True)[:2]

            before = ready_state()
            if delay_ms is not None:
                if build.path_timer is None:
                    raise ValueError(f"Custom warp timing has not been verified on {build.version}.")
                elapsed_rva, timeout_rva = build.path_timer
                elapsed = base + elapsed_rva
                self.writable_region(process, elapsed, 4, 0x1000000, base)
                limit, = struct.unpack("<f", self.read_bytes(process, base + timeout_rva, 4))
                if not math.isfinite(limit) or limit <= 0:
                    raise ValueError("The game's melee path timeout is unavailable.")
                # VATS adds frame time to this counter after commit. It releases
                # the pending warp when the counter reaches the engine timeout.
                seed = struct.pack("<f", limit - delay_ms / 1000)
            self.write_verified(process, dest, data)
            if ready_state() != before:
                raise OSError("The VATS setup changed while setting the destination. Leave VATS and retry.")
            if delay_ms is not None:
                self.write_verified(process, elapsed, seed)
                if ready_state() != before:
                    raise OSError("VATS changed while setting the warp delay. Leave VATS and retry.")
            # Publish the active byte last, after the complete XYZ is in place.
            if not before[1]:
                self.write_verified(process, flag, b"\x01")
            if ready_state() != (before[0], 1) or self.read_bytes(process, dest, XYZ.size) != data:
                raise OSError("The game changed the punchwarp before it could be verified.")
        return xyz

    def disarm_punchwarp(self):
        with self.session(write=True) as (process, base, build):
            dest = base + build.coordinate_rva

            def state():
                return self.idle_punchwarp_state(process, base, build, require_path=False)

            request, active, old_xyz = state()
            if not active and old_xyz == EMPTY_DESTINATION:
                return False
            # Clear the active byte first so VATS cannot use an empty destination.
            if active:
                self.write_verified(process, dest - PUNCHWARP_FLAG_DISTANCE, b"\x00")
            if old_xyz != EMPTY_DESTINATION:
                if state() != (request, 0, old_xyz):
                    raise OSError("The punchwarp changed during disarm. Leave VATS and retry.")
                self.write_verified(process, dest, EMPTY_DESTINATION)
            if state() != (request, 0, EMPTY_DESTINATION):
                raise OSError("The game changed the punchwarp before disarm could be verified.")
            return True

    def read(self, kind=PUNCHWARP):
        with self.field(kind) as (process, address):
            data = self.read_bytes(process, address, XYZ.size)
            if data == EMPTY_DESTINATION:
                return None
            return coordinates(XYZ.unpack(data), kind)

    def apply(self, values, kind=PUNCHWARP):
        xyz = coordinates(values, kind)
        data = XYZ.pack(*xyz)
        with self.field(kind, write=True) as (process, address):
            if kind == COVERSLIDE:
                pair = self.read_bytes(process, address, COVER_POINTS_SIZE)
                data = relocated_cover_points(xyz, pair)
            self.write_verified(process, address, data)
        return xyz

    def cover_address(self, process, base, build):
        address = self.destination_address(process, base, build, COVERSLIDE)
        self.writable_region(process, address, COVER_STATE_OFFSET + len(COVER_IDLE), 0x20000)
        return address

    def cover_setup(self, process, base, build, address):
        if self.destination_address(process, base, build, COVERSLIDE) != address:
            raise OSError("The loaded player changed. Pause and retry.")
        block = self.read_bytes(process, address, COVER_STATE_OFFSET + len(COVER_IDLE))
        return CoverSetup(block[:COVER_POINTS_SIZE], block[COVER_TIMER_OFFSET:COVER_TIMER_OFFSET + 4],
                          block[COVER_STATE_OFFSET:])

    def armed_states(self):
        """Sample both moves through one read-only session. None means indeterminate."""
        with self.session() as (process, base, build):
            try:
                state = self.punchwarp_block(process, base, build)
                active, = struct.unpack_from("<I", state)
                punch = None
                if active == 0:
                    punch = False
                elif active == 1:
                    # VATS may be busy. Reading a retained path only needs its
                    # identity, whereas changing it requires an idle request.
                    request, = struct.unpack_from("<Q", state, PUNCHWARP_FLAG_DISTANCE - 16)
                    coordinates(XYZ.unpack(state[-XYZ.size:]), PUNCHWARP)
                    if request:
                        self.writable_region(process, request, 8, 0x20000)
                        vtable, = struct.unpack("<Q", self.read_bytes(process, request, 8))
                        if vtable == base + build.pathing_vtable_rva:
                            punch = True
            except (OSError, ValueError):
                punch = None
            try:
                address = self.cover_address(process, base, build)
                slide = self.cover_setup(process, base, build, address).armed(build.cover)
            except (OSError, ValueError):
                slide = None
        return {PUNCHWARP: punch, COVERSLIDE: slide}

    def disarm_coverslide(self):
        with self.session(write=True) as (process, base, build):
            address = self.cover_address(process, base, build)

            def current():
                return self.cover_setup(process, base, build, address)

            setup = current()
            armed = setup.armed(build.cover)
            if armed is None:
                raise ValueError("Release aim, move clear of cover and pause before disarming a coverslide.")
            if not armed:
                return False
            if current() != setup:
                raise OSError("The coverslide changed during disarm. Pause and retry.")
            if build.cover.legacy_timer and setup.timer != COVER_TIMER_IDLE:
                self.write_verified(process, address + COVER_TIMER_OFFSET, COVER_TIMER_IDLE)
                setup = setup._replace(timer=COVER_TIMER_IDLE)
            if setup.state == COVER_ADS_READY:
                if current() != setup:
                    raise OSError("The coverslide changed during disarm. Pause and retry.")
                self.write_verified(process, address + COVER_STATE_OFFSET, COVER_IDLE)
                setup = setup._replace(state=COVER_IDLE)
            if current() != setup:
                raise OSError("Fallout 4 changed the coverslide before disarm could be verified.")
        return True

    def arm_coverslide(self, values):
        xyz = coordinates(values, COVERSLIDE)
        with self.session(write=True) as (process, base, build):
            address = self.cover_address(process, base, build)
            state_address = address + COVER_STATE_OFFSET

            def current_setup():
                setup = self.cover_setup(process, base, build, address)
                return setup.points, setup.state

            old_pair, state = current_setup()
            if state == COVER_IDLE:
                # Idle points can still belong to a consumed slide. Start both
                # phases at the preset, independent of the last wall.
                pair = XYZ.pack(*xyz) * 2
            elif state == COVER_ADS_READY:
                pair = relocated_cover_points(xyz, old_pair)
            else:
                raise ValueError("Release aim, move clear of cover and pause before arming a coverslide.")
            if current_setup() != (old_pair, state):
                raise OSError("The cover setup changed. Pause and arm the coverslide again.")
            if pair != old_pair:
                self.write_verified(process, address, pair)
            if state == COVER_IDLE:
                if current_setup() != (pair, COVER_IDLE):
                    raise OSError("The cover setup changed before arming. Pause and retry.")
                self.write_verified(process, state_address, COVER_ADS_READY)
            if current_setup() != (pair, COVER_ADS_READY):
                raise OSError("Fallout 4 did not retain the armed coverslide. Pause and retry.")
        return xyz
