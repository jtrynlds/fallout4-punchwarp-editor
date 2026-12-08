"""Directed teleport doors and observations of stock Fallout 4 door travel."""
from dataclasses import dataclass
from contextlib import ExitStack
from datetime import datetime
from functools import lru_cache
import json
import math
from pathlib import Path
import struct
from time import monotonic
import zlib

from punchwarp import COVERSLIDE, XYZ


MASTERS = ("Fallout4.esm", "DLCRobot.esm", "DLCworkshop01.esm", "DLCCoast.esm",
           "DLCworkshop02.esm", "DLCworkshop03.esm", "DLCNukaWorld.esm")


@dataclass(frozen=True)
class Door:
    source: str
    target: str
    origin: str
    destination: str
    origin_detail: str
    destination_detail: str
    automatic: bool
    cell: str
    interior: bool
    landing: tuple
    persistent: bool
    attached_scripts: bool
    entrance_name: str = ""

    @property
    def plugin(self):
        return MASTERS[int(self.source[:2], 16)]

    @property
    def reference_label(self):
        return self.source if self.plugin == "Fallout4.esm" else f"{self.plugin[:-4]}:{self.source[2:]}"

    @property
    def kind(self):
        return "Loading zone" if self.automatic else "Door"

    def matches(self, terms):
        description = " ".join((self.origin, self.destination, self.origin_detail, self.destination_detail,
                                self.source, self.reference_label, self.plugin, self.kind, self.entrance_name,
                                "scripted" if self.attached_scripts else "")).casefold()
        return all(term in description for term in terms)


@lru_cache(maxsize=2)
def doors_for(version):
    data = json.loads(Path(__file__).with_name("loadwarp-doors.json").read_text(encoding="utf-8"))
    return tuple(Door(*row[:9], tuple(row[9]), *row[10:]) for row in data[version])


def form_id(catalog_id, plugins):
    master = MASTERS[int(catalog_id[:2], 16)]
    if master.casefold() not in plugins:
        raise ValueError(f"{master} is not loaded in this game.")
    return plugins[master.casefold()] << 24 | int(catalog_id[2:], 16)


# UI singleton, UI vtable, then the menu vtables used by the monitor.
# The menu stack is the game's array of open menus (F4SE GameMenus.h).
@dataclass(frozen=True)
class MenuLayout:
    root: int
    ui: int
    hud: int
    console: int
    loading: int
    overlays: frozenset
    pause: int
    main: int
    forms: int
    handles: int
    activation: int
    travel: int
    door_callback: int | None


MENUS = {
    "1.1.30.0": MenuLayout(0x06CC8380, 0x03A27C30, 0x038FA428, 0x038F8088, 0x038FCC68,
                           frozenset((0x038FA588, 0x038F9BB8, 0x0387A978)), 0x0387FBD8, 0x038FE108,
                           0x06CCC528, 0x0465DA90, 0x9E8, 0x878, 0xC8ABA),
    "1.7.9.0": MenuLayout(0x05775218, 0x02DB8330, 0x02C915E8, 0x02C8F6B8, 0x02C937B8,
                          frozenset((0x02C91718, 0x02C90E38, 0x02C253E8)), 0x02C2AF18, 0x02C94AB8,
                          0x05778818, 0x037719B0, 0xA58, 0x8E8, None),
}


class GameObservation:
    def __init__(self, game, process, base, build):
        if build.version not in MENUS:
            raise ValueError(f"The door catalog does not support {build.version}.")
        self.game, self.process, self.base, self.build = game, process, base, build
        self.layout = MENUS[build.version]

    def read(self, address, size):
        return self.game.read_bytes(self.process, address, size)

    def pointer(self, address):
        return struct.unpack("<Q", self.read(address, 8))[0]

    def exit_code(self):
        return self.game.process_exit_code(self.process)

    def player_detached(self):
        root = self.base + self.build.cover.player_pointer_rva
        player = self.pointer(root)
        if not player or self.record_id(player, 65) != 0x14:
            return None
        cell = self.pointer(player + 0xB8)
        if cell and not self.record_id(cell, 63):
            return None
        if self.pointer(root) != player or self.pointer(player + 0xB8) != cell:
            return None
        return cell == 0

    def quickload_pending(self):
        # A same-cell quickload on 1.7.9 can keep the player's cell attached
        # throughout. BGSSaveLoadManager::QUEUED_TASK::kQuickLoad still cycles.
        if self.build.version != "1.7.9.0":
            return None
        manager = self.pointer(self.base + 0x059181E8)
        if not manager or self.pointer(manager) != self.base + 0x02C41A30:
            raise ValueError("Fallout 4's quicksave manager is unavailable.")
        tasks, = struct.unpack("<I", self.read(manager + 0x40, 4))
        return bool(tasks & 0x10)

    def entrance_reference(self, door):
        """Resolve a catalogued source through TESForm's existing table without loading a cell."""
        return self._form_reference(form_id(door.source, self.plugins()), 64)

    def clock_days(self):
        """Read the stock GameDaysPassed global used by the 1.7.9 save clock."""
        try:
            ref = self._form_reference(0x39, 11)
        except ValueError:
            # This additional signal is optional while the form table is rebuilt.
            return None
        if ref is None:
            return None
        raw = self.read(ref + 0x14, 0x20)
        if raw[6] != 11 or struct.unpack_from("<I", raw)[0] != 0x39:
            return None
        days, = struct.unpack_from("<f", raw, 0x1C)
        return days if math.isfinite(days) and days >= 0 else None

    def _form_reference(self, key, form_type):
        root = self.base + self.layout.forms
        table = self.pointer(root)
        if not table:
            raise ValueError("Load a character before checking an entrance.")
        header = self.read(table, 0x30)
        capacity, = struct.unpack_from("<I", header, 0x0C)
        sentinel, = struct.unpack_from("<Q", header, 0x18)
        slots, = struct.unpack_from("<Q", header, 0x28)
        if not slots or not sentinel or not 1 <= capacity <= 0x400000 or capacity & (capacity - 1):
            raise ValueError("The game's form table is unavailable.")
        hash_value = zlib.crc32(struct.pack("<I", key), 0xffffffff) ^ 0xffffffff
        entry = slots + 24 * (hash_value & (capacity - 1))
        visited = set()
        result = None
        while entry != sentinel:
            if (not slots <= entry < slots + 24 * capacity or (entry - slots) % 24
                    or entry in visited or len(visited) >= 128):
                raise ValueError("The game's form table changed. Retry after loading.")
            visited.add(entry)
            data = self.read(entry, 24)
            found, ref, following = struct.unpack("<I4xQQ", data)
            if not following:
                break
            if found == key:
                if not ref or self.record_id(ref, form_type) != key or self.read(entry, 24) != data:
                    raise ValueError("The form reference changed. Retry after loading.")
                result = ref
                break
            entry = following
        if self.pointer(root) != table or self.read(table, 0x30) != header:
            raise ValueError("The game's form table changed. Retry after loading.")
        return result

    def entrance_present(self, door):
        return self.entrance_reference(door) is not None

    def queue_door(self, door):
        """Ask the stock player update to activate one catalogued teleport door."""
        if door not in doors_for(self.build.version):
            raise ValueError("Select a linked entrance from this game's catalog.")
        ref = self.entrance_reference(door)
        if not ref:
            raise ValueError("The selected entrance is unavailable in the loaded game.")
        base_form = self.pointer(ref + 0xE0)
        if not base_form or not self.record_id(base_form, 32):
            raise ValueError("The selected reference no longer points to a door.")
        cover = self.game.destination_address(self.process, self.base, self.build, COVERSLIDE)
        player = cover - self.build.cover.destination_offset
        refs, = struct.unpack("<I", self.read(ref + 0x28, 4))
        if not refs & 0x400:
            raise ValueError("This door has no existing game handle.")
        index = refs >> 11
        slot = self.base + self.layout.handles + 16 * index
        slot_data = self.read(slot, 16)
        flags, owner = struct.unpack("<I4xQ", slot_data)
        if not flags & 0x04000000 or owner != ref + 0x20:
            raise ValueError("Fallout 4 no longer owns this door handle.")
        handle = (flags & 0x03E00000) | index
        if not handle:
            raise ValueError("Fallout 4 returned an empty door handle.")
        address = player + self.layout.activation
        self.game.writable_region(self.process, address, 4, 0x20000)
        if (not self.pointer(player + 0xB8) or self.read(player + self.layout.travel + 0x58, 1) != b"\0"
                or self.read(address, 4) != bytes(4)):
            raise ValueError("The player already has an activation or travel in progress.")
        if (self.pointer(self.base + self.build.cover.player_pointer_rva) != player
                or self.read(slot, 16) != slot_data or int.from_bytes(self.read(ref + 0x28, 4), "little") >> 10 != refs >> 10
                or self.record_id(ref, 64) != form_id(door.source, self.plugins())):
            raise ValueError("The character or door changed before activation.")
        # Only the reference handle is set. Fallout 4 owns the action, travel request and arrival.
        if not self.gameplay(self.menus()) or self.quickload_pending():
            raise ValueError("Gameplay changed before door activation. Resume Fallout 4 and retry.")
        self.game.write_verified(self.process, address, struct.pack("<I", handle))

    def menus(self):
        ui = self.pointer(self.base + self.layout.root)
        if not ui or self.pointer(ui) != self.base + self.layout.ui:
            raise ValueError("Fallout 4's menu system is unavailable.")
        header = self.read(ui + 0x190, 20)
        items, capacity, count = struct.unpack("<QI4xI", header)
        if not 0 <= count <= capacity <= 256 or (count and not items):
            raise ValueError("Could not verify Fallout 4's open menu stack.")
        entries = self.read(items, 8 * count) if count else b""
        opened = {self.pointer(obj) - self.base for obj, in struct.iter_unpack("<Q", entries) if obj}
        # The list can change while the game is loading.
        if self.read(ui + 0x190, 20) != header or (count and self.read(items, 8 * count) != entries):
            return set()
        return opened

    def gameplay(self, menus):
        return self.layout.hud in menus and menus <= self.layout.overlays | {self.layout.hud}

    def plugins(self):
        # The 1.1.30 catalog contains only records owned by Fallout4.esm.
        if self.build.version == "1.1.30.0":
            return {"fallout4.esm": 0}
        handler = self.pointer(self.base + 0x05773A00)
        count, = struct.unpack("<I", self.read(handler + 0xFC0, 4))
        if not 1 <= count <= 255:
            raise ValueError("The loaded plugin list is unavailable.")
        result = {}
        for file, in struct.iter_unpack("<Q", self.read(handler + 0xFC8, count * 8)):
            raw = self.read(file + 0x70, 260).split(b"\0", 1)[0]
            if raw.isascii():
                result[raw.decode().casefold()] = self.read(file + 0x370, 1)[0]
        if result.get("fallout4.esm") != 0:
            raise ValueError("Could not verify the game's plugin load order.")
        return result

    def sample(self, *, include_loading_player=True):
        """Read the player's cell and position, and a placed door when its callback is known."""
        menus = self.menus()
        if not menus:
            return None
        if self.layout.loading in menus and not include_loading_player:
            return TravelSample(True, None, (), None, None)
        cover = self.game.destination_address(self.process, self.base, self.build, COVERSLIDE)
        player = cover - self.build.cover.destination_offset
        parent = self.pointer(player + 0xB8)
        # Zero identifies an actual detach. A half-initialized CELL with no
        # FormID cannot establish that the previous character was unloaded.
        cell = (self.record_id(parent, 63) or None) if parent else 0
        xyz = XYZ.unpack(self.read(player + 0xD0, XYZ.size))
        address = player + self.layout.travel
        record = self.read(address, 0x60)
        source = None
        landing = None
        if record[0x58] == 1 and self.layout.door_callback is not None:
            # Other queued movements can have different callback data.
            # Only inspect the source for the stock door arrival observed on 1.1.30.
            callback, door = struct.unpack_from("<QQ", record, 0x38)
            if callback == self.base + self.layout.door_callback and door:
                source = self.record_id(door, 64)
                landing = XYZ.unpack_from(record, 0x18)
        if self.pointer(player + 0xB8) != parent or self.read(address, 0x60) != record:
            return None
        return TravelSample(self.layout.loading in menus, cell, xyz, source, landing)

    def record_id(self, address, form_type):
        header = self.read(address + 0x14, 7)
        if header[6] != form_type:
            return None
        return struct.unpack_from("<I", header)[0]


@dataclass(frozen=True)
class TravelSample:
    loading: bool
    cell: int | None
    xyz: tuple
    source: int | None
    landing: tuple | None


class DoorTrace:
    """Describe only transitions witnessed after the monitor was started."""
    def __init__(self, door, plugins):
        self.door = door
        self.source = form_id(door.source, plugins)
        self.destination_cell = form_id(door.cell, plugins)
        self.cells = []
        self.saw_request = False
        self.pending_cell = None
        self.finished = False

    def observe(self, sample):
        if self.finished or sample is None:
            return None
        if sample.cell and (not self.cells or self.cells[-1] != sample.cell):
            self.cells.append(sample.cell)
        if (sample.source == self.source and sample.landing is not None
                and math.dist(sample.landing, self.door.landing) < 1):
            self.saw_request = True
            if sample.loading and sample.cell and sample.cell != self.destination_cell:
                self.pending_cell = sample.cell
            return f"{self.door.destination} travel is pending."
        if (self.saw_request and not sample.loading and sample.source is None
                and sample.cell == self.destination_cell and math.dist(sample.xyz, self.door.landing) <= 128):
            self.finished = True
            return f"Arrived at {self.door.destination} through {self.door.source}."
        return None


def trigger_loadwarp(door, game, keyboard, binding, stop, status, *, log_path=None):
    started = monotonic()
    with ExitStack() as files:
        log = None
        if log_path is not None:
            try:
                log = files.enter_context(log_path.open("w", encoding="utf-8", buffering=1))
            except OSError:
                pass

        def trace(message):
            nonlocal log
            if log is not None:
                try:
                    log.write(f"{monotonic() - started:7.3f}s  {message}\n")
                except OSError:
                    log = None

        last_stage = "starting"

        def report(message):
            nonlocal last_stage
            last_stage = message
            trace(message)
            status(message)

        trace(f"{datetime.now().astimezone().isoformat(timespec='seconds')}  Fallout 4 {game.build.version}  "
              f"{door.source} → {door.target}  {door.origin} → {door.destination}")
        try:
            return _trigger_loadwarp(door, game, keyboard, binding, stop, report)
        except (OSError, ValueError) as error:
            try:
                code = game.exit_code()
            except OSError:
                code = None
            if code is not None:
                message = f"Fallout 4 exited (0x{code:08X}). Last step: {last_stage}"
                trace(message)
                raise ValueError(message) from error
            trace(str(error))
            if isinstance(error, OSError):
                raise OSError(f"{error} Last step: {last_stage}") from error
            raise


def _trigger_loadwarp(door, game, keyboard, binding, stop, status):
    """Quickload once, wait for a restored player, then let Fallout 4 activate the real entrance."""
    def check_stop():
        if stop.is_set():
            raise ValueError("Stopped waiting for the loadwarp.")

    def poll(read):
        # A menu or player object can disappear between reads during a load.
        # Only discard a read-only sample. Never repeat an input or activation.
        try:
            return read()
        except OSError as error:
            if getattr(error, "winerror", None) != 299 or game.exit_code() is not None:
                raise
            return None

    def sample_world():
        return game.sample(include_loading_player=False)

    check_stop()
    status("Return to Fallout 4 and resume gameplay. Quickload waits until the game is in focus.")
    deadline = monotonic() + 60
    previous_ready = False
    while monotonic() < deadline:
        check_stop()
        ready = keyboard.focused() and game.gameplay(poll(game.menus) or set())
        if ready and previous_ready:
            break
        previous_ready = ready
        stop.wait(.025)
    else:
        raise ValueError("Timed out waiting for foreground gameplay. No quickload was sent.")
    if not game.entrance_present(door):
        raise ValueError("This entrance is unavailable in the current game.")
    initial_cell = form_id(door.cell, game.plugins())
    check_stop()
    if game.quickload_pending():
        raise ValueError("Fallout 4 is already processing a quickload.")
    if not keyboard.focused() or not game.gameplay(game.menus()):
        raise ValueError("Gameplay changed before quickload. Resume Fallout 4 and retry.")
    if game.player_detached() is not False:
        raise ValueError("The starting character is not attached to a cell. Wait for gameplay and retry.")
    starting_days = poll(game.clock_days) if game.build.version == "1.7.9.0" else None
    status(f"Sending quickload ({binding}).")
    keyboard.quickload(binding)
    status(f"Waiting for the quickload on {binding}.")
    deadline = monotonic() + 4
    saw_loading = saw_detach = saw_task = False
    restored_cell = None
    rewound_days = None
    resume_prompted = False
    while monotonic() < deadline:
        check_stop()
        pending = poll(game.quickload_pending)
        menus = poll(game.menus) or set()
        if pending and not saw_task:
            saw_task = True
            status("Fallout 4 accepted the quickload request. Waiting for the character to reload.")
            deadline = monotonic() + 120
        if not saw_loading and menus & {game.layout.main, game.layout.console}:
            raise ValueError("The main menu or console opened before quickload. The entrance was not queued.")
        candidate_cell = None
        if game.layout.loading in menus:
            if not saw_loading:
                saw_loading = True
                status("Quickload started. Waiting for the restored character.")
                deadline = monotonic() + 120
        elif game.gameplay(menus) and keyboard.focused():
            clock_resumed = False
            if saw_task and starting_days is not None and not (saw_loading or saw_detach):
                days = poll(game.clock_days)
                if days is not None:
                    if rewound_days is None and days < starting_days:
                        rewound_days = days
                        status(f"Save clock rewound from {starting_days:.8f} to {days:.8f} days. Waiting for gameplay.")
                    elif rewound_days is not None:
                        clock_resumed = days > rewound_days
                        rewound_days = min(days, rewound_days)
            sample = poll(sample_world)
            if sample:
                if sample.loading and not saw_loading:
                    saw_loading = True
                    status("Quickload started. Waiting for the restored character.")
                    deadline = monotonic() + 120
                if sample.source is not None:
                    raise ValueError("Another door is already active. The preset was not queued.")
                if sample.cell == 0 and not saw_detach:
                    saw_detach = True
                    status("The player cell is unloading. Waiting for the restored character.")
                    deadline = monotonic() + 120
                manager_idle = pending is False or game.build.version == "1.1.30.0"
                if (saw_loading or saw_detach or clock_resumed) and manager_idle and sample.cell and not sample.loading:
                    candidate_cell = sample.cell
                    if candidate_cell == restored_cell:
                        break
        elif saw_task and not (saw_loading or saw_detach) and poll(game.player_detached) is True:
            saw_detach = True
            status("The player cell is unloading. Waiting for the restored character.")
            deadline = monotonic() + 120
        elif (saw_loading or saw_detach) and not resume_prompted:
            status("Return to Fallout 4 and resume gameplay to continue through the entrance.")
            resume_prompted = True
        restored_cell = candidate_cell
        stop.wait(.01)
    else:
        if saw_task and not (saw_loading or saw_detach):
            raise ValueError("Fallout 4 accepted quickload, but the editor could not verify a reload. The entrance was not queued.")
        if saw_loading or saw_detach or saw_task:
            raise ValueError("Quickload started, but the restored character did not return to gameplay.")
        raise ValueError(f"No loading screen appeared after {binding}. Check your in-game quickload binding.")
    check_stop()
    if initial_cell != form_id(door.cell, game.plugins()):
        raise ValueError("The plugin order changed during the quickload.")
    check_stop()
    if not keyboard.focused() or not game.gameplay(game.menus()):
        raise ValueError("Gameplay changed after quickload. The entrance was not queued.")
    already_at_door = sample.cell == initial_cell and math.dist(sample.xyz, door.landing) <= 128
    status(f"Reload verified in cell {sample.cell:08X}. Requesting entrance {door.source}.")
    game.queue_door(door)
    status(f"Queued {door.origin} → {door.destination}.")
    deadline = monotonic() + 100
    saw_transition = False
    while monotonic() < deadline:
        check_stop()
        sample = poll(sample_world)
        if sample:
            if (sample.loading or sample.cell == 0) and not saw_transition:
                saw_transition = True
                status(f"Door transition started. Waiting for {door.destination}.")
            if (not sample.loading and sample.cell == initial_cell and math.dist(sample.xyz, door.landing) <= 128
                    and (saw_transition or not already_at_door)):
                status(f"Arrived at {door.destination} through {door.reference_label}.")
                return
        stop.wait(.02)
    raise ValueError("Fallout 4 received the entrance, but the expected landing was not observed. "
                     "Check the game for a lock, prompt or scripted outcome.")
