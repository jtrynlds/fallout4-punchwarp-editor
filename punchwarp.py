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
EMPTY_DESTINATION = bytes.fromhex("ffff7f7f") * 3
AXES = ("X", "Y", "Z")
GENERAL_ROUTE = 1
PUNCHWARP = "punchwarp"
COVERSLIDE = "coverslide"
DESTINATION_TYPES = (PUNCHWARP, COVERSLIDE)
BUNDLED_PRESETS = Path(__file__).with_name("route-presets.json")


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


class GameBuild(NamedTuple):
    version: str
    coordinate_rva: int
    cover: CoverLayout | None = None


# The PE timestamp and image size identify the layout of Fallout4.exe.
BUILDS = {
    (0x563B8BA7, 0x07E72000): GameBuild("1.1.30.0", 0x07054608, CoverLayout(0x06F1BC80, 0x038A80C8, 0x630)),
    (0x57A0FCD7, 0x06C52000): GameBuild("1.7.9.0", 0x0597BCF8, CoverLayout(0x0587C0A8, 0x02C4D608, 0x698)),
}
SUPPORTED_VERSIONS = " or ".join(build.version for build in BUILDS.values())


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

    def reorder(self, route, step, *, preset=None):
        """Swap a route, or a preset in that route, with its immediate neighbor."""
        if step not in (-1, 1):
            raise ValueError("Move one position at a time.")
        with self.database(write=True) as db:
            if preset is None:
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
            raise OSError("Fallout 4 returned an incomplete read.")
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
    def field(self, kind=PUNCHWARP, *, write=False):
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
            yield process, self.destination_address(process, module.value, build, kind)
        finally:
            self.close(process)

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
                cover = coordinates(XYZ.unpack_from(pair), kind)
                peek = coordinates(XYZ.unpack_from(pair, XYZ.size), kind)
                # Preserve the armed wall's peek offset at the new destination.
                new_peek = coordinates([dest + (p - c) for dest, p, c in zip(xyz, peek, cover)], kind)
                data += XYZ.pack(*new_peek)
            written = ct.c_size_t()
            if not self.write_memory(process, address, ct.create_string_buffer(data), len(data), ct.byref(written)):
                raise ct.WinError(ct.get_last_error())
            if written.value != len(data) or self.read_bytes(process, address, len(data)) != data:
                raise OSError("The game did not retain the requested coordinates. Read them again.")
        return xyz
