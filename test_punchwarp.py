from contextlib import contextmanager
import ctypes as ct
import json
import os
from pathlib import Path
import runpy
import sqlite3
import struct
import tempfile
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from punchwarp import (BUILDS, BUNDLED_PRESETS, COVERSLIDE, COVER_ADS_READY, COVER_IDLE, COVER_TIMER_IDLE,
                       DEFAULT_WARP_DELAY_MS, PUNCHWARP, EMPTY_DESTINATION, GENERAL_ROUTE,
                       CoverSetup, Fallout4, Locations, Presets, XYZ, check_image)


class PunchwarpTests(unittest.TestCase):
    def test_rearm_retained_path_publishes_only_after_checking_xyz(self):
        for build in BUILDS.values():
            with self.subTest(build=build.version):
                self.check_rearm(build)

    def check_rearm(self, build):
        region = ct.create_string_buffer(256)
        flag = ct.addressof(region) + 8
        dest = flag + 216
        base = dest - build.coordinate_rva
        elapsed, limit = ct.c_float(0), ct.c_float(1.0)
        build = build._replace(path_timer=(ct.addressof(elapsed) - base, ct.addressof(limit) - base))
        path = ct.create_string_buffer(32)
        struct.pack_into("<QI", path, 0, base + build.pathing_vtable_rva, 1)
        struct.pack_into("<QI", region, dest - 16 - ct.addressof(region), ct.addressof(path), 1)
        struct.pack_into("<f", region, dest - 88 - ct.addressof(region), -1.0)
        ct.memmove(dest, EMPTY_DESTINATION, XYZ.size)
        game = Fallout4()

        @contextmanager
        def session(*, write):
            self.assertTrue(write)
            yield ct.c_void_p(-1), base, build
        with patch.object(game, "session", session), patch.object(game, "writable_region"), \
                patch.object(game, "write_verified", wraps=game.write_verified) as write:
            for off, fmt, invalid in [(-16, "<Q", 0), (-8, "<I", 0), (-88, "<f", .4),
                                      (-92, "<f", 1.5), (-216, "<I", 2)]:
                with self.subTest(offset=off):
                    old = region.raw
                    struct.pack_into(fmt, region, dest + off - ct.addressof(region), invalid)
                    with self.assertRaises(ValueError):
                        game.arm_punchwarp((10, 20, 30))
                    write.assert_not_called()
                    region.raw = old
            original = region.raw
            old_path = path.raw
            for off, fmt, invalid in [(0, "<Q", 0), (8, "<I", 2)]:
                struct.pack_into(fmt, path, off, invalid)
                with self.assertRaises(ValueError):
                    game.arm_punchwarp((10, 20, 30))
                write.assert_not_called()
                path.raw = old_path
            self.assertEqual(game.arm_punchwarp((10, 20, 30)), (10, 20, 30))
            self.assertEqual([(c.args[1], c.args[2]) for c in write.call_args_list],
                             [(dest, XYZ.pack(10, 20, 30)), (flag, b"\x01")])
            expected = bytearray(original)
            expected[8] = 1
            expected[224:236] = XYZ.pack(10, 20, 30)
            self.assertEqual(region.raw, bytes(expected))
            write.reset_mock()
            game.arm_punchwarp((-1, -2, 0))
            self.assertEqual(write.call_count, 1)
            self.assertEqual(path.raw, old_path)
            write.reset_mock()
            self.assertTrue(game.disarm_punchwarp())
            self.assertEqual([(c.args[1], c.args[2]) for c in write.call_args_list],
                             [(flag, b"\x00"), (dest, EMPTY_DESTINATION)])
            self.assertEqual(region.raw, original)
            self.assertEqual(path.raw, old_path)
            write.reset_mock()
            self.assertFalse(game.disarm_punchwarp())
            write.assert_not_called()
            for delay in (750, 1500, 0):
                write.reset_mock()
                game.arm_punchwarp((10, 20, 30), delay_ms=delay)
                self.assertEqual([c.args[1] for c in write.call_args_list],
                                 [dest, ct.addressof(elapsed), flag])
                self.assertAlmostEqual(elapsed.value, limit.value - delay / 1000)
                self.assertEqual(limit.value, 1.0)
                self.assertTrue(game.disarm_punchwarp())
                self.assertAlmostEqual(elapsed.value, limit.value - delay / 1000)
            limit.value = 1.5
            game.arm_punchwarp((10, 20, 30), delay_ms=750)
            self.assertEqual(elapsed.value, 0.75)
            limit.value = float("nan")
            write.reset_mock()
            with self.assertRaisesRegex(ValueError, "path timeout"):
                game.arm_punchwarp((10, 20, 30), delay_ms=750)
            write.assert_not_called()
            region.raw = original

            def path_changes(process, addr, data):
                ct.memmove(addr, data, len(data))
                ct.memset(dest - 16, 0, 8)

            write.side_effect = path_changes
            with self.assertRaises(ValueError):
                game.arm_punchwarp((10, 20, 30))
            self.assertEqual(region.raw[8], 0)

    def test_disarm_handles_stale_xyz_and_stops_if_vats_changes(self):
        game = Fallout4()
        build = next(iter(BUILDS.values()))
        process, base = 1, 0x10000000
        dest = base + build.coordinate_rva
        xyz = XYZ.pack(1, 2, 3)

        @contextmanager
        def session(*, write):
            yield process, base, build

        with patch.object(game, "session", session), patch.object(game, "idle_punchwarp_state") as state, \
                patch.object(game, "write_verified") as write:
            state.side_effect = [(0, 0, xyz), (0, 0, xyz), (0, 0, EMPTY_DESTINATION)]
            self.assertTrue(game.disarm_punchwarp())
            write.assert_called_once_with(process, dest, EMPTY_DESTINATION)
            write.reset_mock()
            state.side_effect = [(101, 1, xyz), (102, 1, XYZ.pack(4, 5, 6))]
            with self.assertRaisesRegex(OSError, "changed during disarm"):
                game.disarm_punchwarp()
            write.assert_called_once_with(process, dest - 216, b"\x00")

    def test_live_states_and_coverslide_disarm_on_both_builds(self):
        game = Fallout4()
        proc = ct.c_void_p(-1)
        cover = ct.create_string_buffer(48)
        cover_addr = ct.addressof(cover)
        path = ct.c_uint64()
        punch = bytearray(228)
        struct.pack_into("<Q", punch, 200, ct.addressof(path))
        punch[-12:] = XYZ.pack(11, 22, 33)
        for build in BUILDS.values():
            path.value = build.pathing_vtable_rva
            @contextmanager
            def session(*, write=False):
                modes.append(write)
                yield proc, 0, build
            with (patch.object(game, "session", session), patch.object(game, "writable_region"),
                  patch.object(game, "destination_address", return_value=cover_addr),
                  patch.object(game, "punchwarp_block", return_value=punch),
                  patch.object(game, "write_verified", wraps=game.write_verified) as write):
                live_timer = struct.pack("<f", 0.083)
                legacy = build.cover.legacy_timer
                for flag, timer, expected in ((0, COVER_TIMER_IDLE, False), (3, COVER_TIMER_IDLE, True),
                                               (0, live_timer, legacy), (3, live_timer, True),
                                               (1, COVER_TIMER_IDLE, None)):
                    with self.subTest(build=build.version, flag=flag, timer=timer):
                        modes = []
                        initial = XYZ.pack(2, 4, 3) * 2 + timer + b"GUARD123" + struct.pack("<I", flag) + b"KEEPTHIS"
                        cover.raw = initial
                        write.reset_mock()
                        for active in (0, 1, 7):
                            punch[0] = active
                            result = game.armed_states()
                            self.assertIs(result[PUNCHWARP], {0: False, 1: True, 7: None}[active])
                            self.assertIs(result[COVERSLIDE], expected)
                        self.assertEqual(modes, [False] * 3)
                        write.assert_not_called()
                        if expected is None:
                            with self.assertRaisesRegex(ValueError, "Release aim"):
                                game.disarm_coverslide()
                        else:
                            self.assertIs(game.disarm_coverslide(), expected)
                            self.assertFalse(game.disarm_coverslide())
                        final = bytearray(initial)
                        if expected:
                            final[36:40] = COVER_IDLE
                            if legacy:
                                final[24:28] = COVER_TIMER_IDLE
                        self.assertEqual(cover.raw, bytes(final))
                        self.assertEqual(write.call_count, int(flag == 3) + int(legacy and timer == live_timer))
                punch[0] = 1
                path.value = 0
                self.assertIsNone(game.armed_states()[PUNCHWARP])
                path.value = build.pathing_vtable_rva
                with patch.object(game, "destination_address", side_effect=ValueError("Player loading")):
                    self.assertEqual(game.armed_states(), {PUNCHWARP: True, COVERSLIDE: None})
                cover.raw = bytes(24) + COVER_TIMER_IDLE + bytes(20)
                with patch.object(game, "punchwarp_block", side_effect=OSError("Unreadable")):
                    self.assertEqual(game.armed_states(), {PUNCHWARP: None, COVERSLIDE: False})

    def test_coverslide_changed_before_disarm(self):
        game = Fallout4()
        build = next(iter(BUILDS.values()))
        armed = CoverSetup(bytes(24), COVER_TIMER_IDLE, COVER_ADS_READY)
        @contextmanager
        def session(*, write):
            yield None, 0, build
        with (patch.object(game, "session", session), patch.object(game, "cover_address", return_value=123),
              patch.object(game, "cover_setup", side_effect=[armed, armed._replace(state=COVER_IDLE)]),
              patch.object(game, "write_verified") as write):
            with self.assertRaisesRegex(OSError, "changed during disarm"):
                game.disarm_coverslide()
            write.assert_not_called()

    def test_status_poll_and_disarm_controls_follow_the_game(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Mock()
            game.read.return_value = (0, 0, 0)
            game.armed_states.return_value = {PUNCHWARP: True, COVERSLIDE: False}
            gui = runpy.run_path(str(Path(__file__).with_name("Punchwarp Editor.pyw")))["PunchwarpEditor"]
            root = tk.Tk()
            root.withdraw()
            self.addCleanup(root.destroy)
            editor = gui(root, Presets(Path(tmp) / "live.db"), lambda: game)
            root.update()
            punch, slide = editor.indicators[PUNCHWARP], editor.indicators[COVERSLIDE]
            self.assertIn("Armed", punch.cget("text"))
            self.assertIn("Disarmed", slide.cget("text"))
            green, red = punch.cget("background"), slide.cget("background")
            self.assertNotEqual(green, red)
            self.assertFalse(editor.disarm_button.instate(["disabled"]))
            self.assertTrue(editor.disarm_coverslide_button.instate(["disabled"]))
            editor.mode_buttons[COVERSLIDE].invoke()
            self.assertEqual(editor.disarm_coverslide_button.winfo_manager(), "pack")
            editor.disarm_coverslide_button.invoke()
            game.disarm_coverslide.assert_not_called()
            editor.status.set("Saved preset")
            # Run the next real Tk timer, simulating a setup made in game.
            game.armed_states.return_value = {PUNCHWARP: False, COVERSLIDE: True}
            done = tk.BooleanVar(root)
            root.after(550, done.set, True)
            root.wait_variable(done)
            self.assertEqual((punch.cget("background"), slide.cget("background")), (red, green))
            self.assertTrue(editor.disarm_button.instate(["disabled"]))
            self.assertEqual(editor.status.get(), "Saved preset")
            self.assertIsNone(editor.selected())
            def disarm():
                game.armed_states.return_value[COVERSLIDE] = False
                return True
            game.disarm_coverslide.side_effect = disarm
            editor.disarm_coverslide_button.invoke()
            game.disarm_coverslide.assert_called_once_with()
            self.assertEqual(editor.status.get(), "Coverslide disarmed.")
            self.assertTrue(editor.disarm_coverslide_button.instate(["disabled"]))
            game.armed_states.side_effect = OSError("Game closed")
            editor.refresh_live_status()
            for label in (punch, slide):
                self.assertIn("Unknown", label.cget("text"))
                self.assertNotIn(label.cget("background"), (green, red))
            self.assertTrue(editor.disarm_button.instate(["disabled"]))
            self.assertTrue(editor.disarm_coverslide_button.instate(["disabled"]))
            game.armed_states.side_effect = None
            game.armed_states.return_value = {PUNCHWARP: True, COVERSLIDE: None}
            editor.refresh_live_status()
            self.assertEqual(punch.cget("background"), green)
            self.assertFalse(editor.disarm_button.instate(["disabled"]))
            self.assertTrue(editor.disarm_coverslide_button.instate(["disabled"]))
            self.assertEqual(editor.status.get(), "Coverslide disarmed.")

    def test_exe_reuses_the_store_python_library(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LOCALAPPDATA=tmp):
            relative = Path("Fallout 4 Save Editor/punchwarp-presets.sqlite3")
            store = Path(tmp) / "Packages/PythonSoftwareFoundation.Python.3.13_test/LocalCache/Local" / relative
            Presets(store).save("Shared", (1, 2, 3))
            self.assertEqual(Presets().path, store)
            self.assertEqual(Presets().all(), [("Shared", (1, 2, 3))])
            standard = Path(tmp) / relative
            Presets(standard).save("Desktop", (4, 5, 6))
            self.assertEqual(Presets().path, standard)

    def test_release_library_starts_in_route_order_and_merges_without_overwrites(self):
        routes = json.loads(BUNDLED_PRESETS.read_text(encoding="utf-8"))
        self.assertEqual({route["name"] for route in routes}, {"Any% Beginner", "Any% Negative Stacking"})
        self.assertEqual(len(routes), 2)
        self.assertTrue(any(route["punchwarp"] or route["coverslide"] for route in routes))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LOCALAPPDATA=tmp):
            library = Presets()
            self.assertEqual(list(library.routes().items()), [(r["id"], r["name"]) for r in routes])
            for route in routes:
                self.assertTrue(route["loadwarp"])
                self.assertEqual(library.loadwarps(route["id"]), route["loadwarp"])
                for kind in (PUNCHWARP, COVERSLIDE):
                    view = Presets(kind=kind)
                    expected = [(Locations(p["setup"], p["destination"]), tuple(p["xyz"])) for p in route[kind]]
                    self.assertEqual(view.entries(route["id"]), expected)
            self.assertEqual(library.import_bundled(), (0, 0))
            route, kind = next((r, k) for r in routes for k in (PUNCHWARP, COVERSLIDE) if r[k])
            view = Presets(kind=kind)
            first = route[kind][0]
            name = Locations(first["setup"], first["destination"])
            view.save(name, (1, 2, 3), route["id"])
            view.import_bundled()
            self.assertEqual(dict(view.entries(route["id"]))[name], (1, 2, 3))
            view.delete(name, route["id"])
            self.assertNotIn(name, dict(Presets(kind=kind).entries(route["id"])))
            self.assertEqual(view.import_bundled(), (0, 1))

    @staticmethod
    def header(timestamp, size):
        header = bytearray(4096)
        header[:2] = b"MZ"
        struct.pack_into("<I", header, 60, 256)
        header[256:260] = b"PE\0\0"
        struct.pack_into("<HHI", header, 260, 0x8664, 8, timestamp)
        struct.pack_into("<H", header, 280, 0x20b)
        struct.pack_into("<I", header, 336, size)
        return header

    def test_select_coordinate_field_by_build(self):
        for timestamp, size, version, rva in (
            (0x563B8BA7, 0x07E72000, "1.1.30.0", 0x07054608),
            (0x57A0FCD7, 0x06C52000, "1.7.9.0", 0x0597BCF8),
        ):
            with self.subTest(version=version):
                build = check_image(self.header(timestamp, size))
                self.assertEqual(build.version, version)
                self.assertEqual(build.coordinate_rva, rva)
                self.assertLessEqual(rva + XYZ.size, size)

    def test_reject_wrong_image(self):
        header = self.header(0x563B8BA7, 0x07E72000)
        for offset in (0, 60, 256, 260, 264, 280, 336):
            with self.subTest(offset=offset):
                other = bytearray(header)
                other[offset] ^= 2
                with self.assertRaises(ValueError):
                    check_image(other)
        for mixed in (self.header(0x563B8BA7, 0x06C52000), self.header(0x57A0FCD7, 0x07E72000)):
            with self.assertRaises(ValueError):
                check_image(mixed)

    def test_existing_library_migrates_and_moves_are_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "presets.sqlite3"
            with sqlite3.connect(path) as old:
                old.execute("CREATE TABLE presets (key TEXT PRIMARY KEY, name TEXT NOT NULL, "
                            "x REAL NOT NULL, y REAL NOT NULL, z REAL NOT NULL)")
                old.execute("INSERT INTO presets VALUES ('rrhq', 'RRHQ', 13300.875, -20, 0)")
            old.close()
            library = Presets(path)
            original = [("RRHQ", (13300.875, -20, 0))]
            self.assertEqual(library.all(), original)
            route = library.save_route("Practice")
            library.save("rrhq", (2, 3, 4), route)
            with self.assertRaisesRegex(ValueError, "already has a preset"):
                library.move("RRHQ", GENERAL_ROUTE, route)
            self.assertEqual(library.all(), original)
            self.assertEqual(library.all(route), [("rrhq", (2, 3, 4))])
            library.delete("RRHQ", route)
            library.move("RRHQ", GENERAL_ROUTE, route)
            with self.assertRaisesRegex(ValueError, "first"):
                library.delete_route(route)
            with self.assertRaisesRegex(ValueError, "already exists"):
                library.save_route("ANY%", route)
            library.save_route("Practice splits", route)
            reopened = Presets(path)
            self.assertEqual(reopened.routes()[route], "Practice splits")
            self.assertEqual(reopened.all(), [])
            self.assertEqual(reopened.all(route), original)
            reopened.move("RRHQ", route, GENERAL_ROUTE)
            reopened.delete_route(route)
            self.assertNotIn(route, library.routes())
            self.assertEqual(library.all(), original)

    def test_route_tabs_save_move_and_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = Presets(Path(tmp) / "routes.sqlite3")
            game = Mock(display_name="Fallout 4")
            game.armed_states.return_value = {PUNCHWARP: True, COVERSLIDE: False}
            game.read.return_value = (1, 2, 3)
            game.apply.side_effect = lambda xyz, kind: xyz
            gui = runpy.run_path(str(Path(__file__).with_name("Punchwarp Editor.pyw")))["PunchwarpEditor"]
            root = tk.Tk()
            root.withdraw()
            self.addCleanup(root.destroy)
            editor = gui(root, library, lambda: game)
            root.update()
            editor.destination.set("Roof")
            editor.save_button.invoke()
            root.update()
            editor.move_menu.invoke("Any%")
            root.update()
            self.assertEqual(editor.tabs.tab(editor.tabs.select(), "text"), "Any%")
            self.assertEqual(editor.selected(), (Locations("", "Roof"), (1, 2, 3)))
            any_route = editor.route
            editor.tabs.select(editor.tables[GENERAL_ROUTE].master)
            root.update()
            self.assertEqual(editor.listing.get_children(), ())
            self.assertFalse(editor.destination.get())
            self.assertTrue(editor.arm_button.instate(["disabled"]))
            self.assertEqual(editor.coverslide_button.winfo_manager(), "")
            game.disarm_punchwarp.return_value = True
            editor.disarm_button.invoke()
            game.disarm_punchwarp.assert_called_once_with()
            self.assertEqual(editor.status.get(), "Punchwarp disarmed.")
            editor.destination.set("Roof")
            editor.set_fields((4, 5, 6))
            editor.save_button.invoke()
            root.update()
            editor.move_menu.invoke("Any%")
            self.assertIn("already has a preset", editor.status.get())
            self.assertEqual(editor.route, GENERAL_ROUTE)
            self.assertEqual(library.all(), [("Roof", (4, 5, 6))])
            game.apply.assert_not_called()
            editor.tabs.select(editor.tables[any_route].master)
            root.update()
            editor.listing.selection_set("roof")
            root.update()
            editor.set_fields((8, 8, 8))
            editor.warp_delay.set("600")
            editor.arm_button.invoke()
            game.arm_punchwarp.assert_called_once_with((1, 2, 3), delay_ms=600)
            game.apply.assert_not_called()
            self.assertEqual([field.get() for field in editor.fields], ["1", "2", "3"])
            with patch("tkinter.simpledialog.askstring", return_value="New run"):
                editor.route_menu.invoke("New route…")
            root.update()
            new_route = editor.route
            self.assertEqual(library.routes()[new_route], "New run")
            with patch("tkinter.simpledialog.askstring", return_value="Practice"):
                editor.route_menu.invoke("Rename route…")
            editor.route_menu.invoke("Delete empty route")
            root.update()
            self.assertNotIn(new_route, library.routes())
            self.assertEqual(editor.route, GENERAL_ROUTE)

    def test_migrate_route_library_and_preserve_manual_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v1.sqlite3"
            db = sqlite3.connect(path)
            with db:
                Presets.create_route_library(db)
                db.executemany("INSERT INTO presets VALUES (?, ?, ?, ?, ?, ?)", [
                    (1, "tower", "Tower", 3, 4, 5), (1, "cafe", "Cafe", 1, 2, 3),
                    (2, "tower", "Tower", 6, 7, 8)])
                db.execute("PRAGMA user_version=1")
            db.close()
            library = Presets(path)
            self.assertEqual([name for name, _ in library.all()], ["Cafe", "Tower"])
            library.reorder(1, 1)
            library.reorder(1, -1, preset="TOWER")
            library.reorder(1, -1, preset="Tower")  # at the top
            library.save("Tower", (4, 5, 6))
            library.save("Airport", (7, 8, 9))
            library.move("Airport", 1, 2)
            practice = library.save_route("Practice")
            reopened = Presets(path)
            self.assertEqual(list(reopened.routes()), [2, 1, 3, 4, practice])
            self.assertEqual(reopened.all(), [("Tower", (4, 5, 6)), ("Cafe", (1, 2, 3))])
            self.assertEqual(reopened.all(2), [("Tower", (6, 7, 8)), ("Airport", (7, 8, 9))])

    def test_v3_location_names_migrate_without_merging_or_reordering_presets(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.sqlite3"
            db = sqlite3.connect(path)
            with db:
                Presets.create_route_library(db)
                db.execute("ALTER TABLE routes ADD COLUMN position INTEGER NOT NULL DEFAULT 0")
                db.execute("DROP TABLE presets")
                db.execute("""CREATE TABLE presets (route_id, kind, key, name, x, y, z, position,
                            PRIMARY KEY(route_id, kind, key))""")
                names = ("Diamond City (Switchboard)", "Roof (copy)", "HQ (Museum)", "HQ → Museum")
                for n, name in enumerate(names):
                    db.execute("INSERT INTO presets VALUES (1, 'punchwarp', ?, ?, ?, 8, -2, ?)",
                               (name.casefold(), name, n, n))
                db.execute("INSERT INTO presets VALUES (1, 'coverslide', 'museum (lexington)', 'Museum (Lexington)', 1, 2, 3, 0)")
                db.execute("PRAGMA user_version=3")
            db.close()
            converted = [Locations("Diamond City", "Switchboard"), Locations("", "Roof (copy)"),
                         Locations("", "HQ (Museum)"), Locations("HQ", "Museum")]
            for _ in range(2):
                self.assertEqual(Presets(path).entries(), [(pair, (n, 8, -2)) for n, pair in enumerate(converted)])
                self.assertEqual(Presets(path, COVERSLIDE).entries(), [(Locations("Museum", "Lexington"), (1, 2, 3))])

    def test_previous_editor_mirrored_labels_become_single_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v4.sqlite3"
            store = Presets(path, COVERSLIDE)
            old = Locations("Roof", "Roof")
            pair = Locations("Museum", "Lexington")
            store.save(old, (1, 2, 3))
            store.save(pair, (4, 5, 6))
            with store.database() as db:
                db.execute("PRAGMA user_version=4")
            self.assertEqual(store.entries(), [(Locations("", "Roof"), (1, 2, 3)), (pair, (4, 5, 6))])
            store.save(Locations("Roof", ""), (1, 2, 3), previous=old)
            self.assertEqual(Presets(path, COVERSLIDE).entries()[0], (Locations("Roof", ""), (1, 2, 3)))

    def test_gui_accepts_either_field_and_preserves_distinct_location_pairs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pairs.sqlite3"
            library = Presets(path)
            game = Mock()
            game.armed_states.return_value = {}
            xyz = (1, 2, 3)
            game.read.return_value = xyz
            gui = runpy.run_path(str(Path(__file__).with_name("Punchwarp Editor.pyw")))["PunchwarpEditor"]
            root = tk.Tk()
            root.withdraw()
            self.addCleanup(root.destroy)
            editor = gui(root, library, lambda: game)
            root.update()
            editor.save_button.invoke()
            self.assertIn("setup location or a destination", editor.status.get())
            pairs = []
            for setup, destination in (("Museum Roof", ""), (" ", "Railroad HQ"), ("Diamond City", "Switchboard"),
                                       ("Diamond City", "Memories")):
                editor.new_button.invoke()
                editor.setup.set(setup)
                editor.destination.set(destination)
                editor.save_button.invoke()
                root.update()
                pair = Locations(setup.strip(), destination)
                pairs.append(pair)
                self.assertEqual(editor.selected(), (pair, xyz))
                self.assertEqual(editor.listing.item(pair.key, "values")[:2], tuple(pair))
                self.assertEqual((editor.setup.get(), editor.destination.get()), tuple(pair))
            editor.destination.set("SWITCHBOARD")
            editor.save_button.invoke()
            self.assertIn("already has a preset", editor.status.get())
            editor.destination.set("Memory Den")
            editor.save_button.invoke()
            root.update()
            pairs[-1] = Locations("Diamond City", "Memory Den")
            self.assertEqual(Presets(path).entries(), [(pair, xyz) for pair in pairs])
            with patch.object(editor, "ask_copy_locations", side_effect=lambda title, initial: initial):
                editor.copy_menu.invoke("Any%")
            self.assertEqual(Presets(path).entries(2), [(pairs[-1], xyz)])

    def test_gui_order_duplicate_and_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.sqlite3"
            library = Presets(path)
            for name, x in (("Roof", 1), ("Station", 2), ("Cave", 3)):
                library.save(name, (x, 0, -1))
            library.save("Roof", (9, 9, 9), 2)
            gui = runpy.run_path(str(Path(__file__).with_name("Punchwarp Editor.pyw")))["PunchwarpEditor"]
            game = Mock(display_name="Fallout 4")
            game.armed_states.return_value = {}
            game.read.return_value = (0, 0, 0)
            root = tk.Tk()
            root.withdraw()
            self.addCleanup(root.destroy)
            editor = gui(root, library, lambda: game)
            root.update()
            self.assertTrue(editor.duplicate_button.instate(["disabled"]))
            editor.listing.selection_set("roof")
            root.update()
            self.assertTrue(editor.up_button.instate(["disabled"]))
            self.assertTrue(editor.left_button.instate(["disabled"]))
            editor.fields[0].set("42")  # unsaved edits survive reordering
            editor.down_button.invoke()
            editor.right_button.invoke()
            root.update()
            self.assertEqual(editor.tabs.index("current"), 1)
            self.assertEqual(editor.route, GENERAL_ROUTE)
            self.assertEqual(editor.listing.get_children(), ("station", "roof", "cave"))
            self.assertEqual(editor.listing.selection(), ("roof",))
            self.assertEqual(editor.fields[0].get(), "42")
            editor.left_button.invoke()
            editor.up_button.invoke()
            root.update()
            self.assertTrue(editor.left_button.instate(["disabled"]))
            self.assertTrue(editor.up_button.instate(["disabled"]))
            editor.down_button.invoke()
            editor.down_button.invoke()
            self.assertTrue(editor.down_button.instate(["disabled"]))
            editor.up_button.invoke()
            editor.right_button.invoke()
            with patch.object(editor, "ask_copy_locations", side_effect=lambda title, initial: initial) as dialog:
                editor.duplicate_button.invoke()
                root.update()
                self.assertEqual(dialog.call_args.args[1].destination, "Roof (copy)")
                self.assertEqual(editor.listing.get_children(), ("station", "roof", "roof (copy)", "cave"))
                self.assertEqual(editor.selected(), (Locations("", "Roof (copy)"), (1, 0, -1)))
                editor.listing.selection_set("roof")
                root.update()
                editor.duplicate_button.invoke()
                self.assertEqual(dialog.call_args.args[1].destination, "Roof (copy 2)")
                editor.listing.selection_set("roof")
                root.update()
                editor.copy_menu.invoke("Any%")
                root.update()
                self.assertEqual(dialog.call_args.args[1].destination, "Roof (copy)")
            self.assertEqual(editor.route, 2)
            self.assertEqual(editor.selected(), (Locations("", "Roof (copy)"), (1, 0, -1)))
            self.assertEqual(editor.listing.get_children(), ("roof", "roof (copy)"))
            for answer in (Locations("", "ROOF"), None):
                with patch.object(editor, "ask_copy_locations", return_value=answer):
                    editor.copy_menu.invoke("General")
                self.assertEqual(editor.route, 2)
            editor.fields[0].set("7")
            editor.save_preset()
            root.update()
            game.apply.assert_not_called()
            second_window = tk.Toplevel(root)
            second_window.withdraw()
            reopened = gui(second_window, Presets(path), lambda: game)
            self.assertEqual(reopened.tabs.index(reopened.tables[GENERAL_ROUTE].master), 1)
            self.assertEqual(reopened.listing.get_children(), ("station", "roof", "roof (copy 2)", "roof (copy)", "cave"))
            self.assertEqual(reopened.rows["roof"], (Locations("", "Roof"), (1, 0, -1)))
            reopened.open_route(2)
            self.assertEqual(reopened.rows["roof"], (Locations("", "Roof"), (9, 9, 9)))
            self.assertEqual(reopened.rows["roof (copy)"], (Locations("", "Roof (copy)"), (7, 0, -1)))

    def test_coverslide_lists_share_routes_and_isolate_all_preset_actions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mixed.sqlite3"
            punches, slides = Presets(path), Presets(path, COVERSLIDE)
            for route in (GENERAL_ROUTE, 2):
                punches.save("HQ", (900, 901, 902), route)
            game = Mock(display_name="Fallout 4 1.7.9.0")
            game.armed_states.return_value = {PUNCHWARP: True, COVERSLIDE: False}
            game.read.side_effect = lambda kind: (40, 50, 60) if kind == COVERSLIDE else (1, 2, 3)
            game.apply.side_effect = lambda values, kind: values
            gui = runpy.run_path(str(Path(__file__).with_name("Punchwarp Editor.pyw")))["PunchwarpEditor"]
            root = tk.Tk()
            root.withdraw()
            self.addCleanup(root.destroy)
            editor = gui(root, punches, lambda: game)
            editor.mode_buttons[COVERSLIDE].invoke()
            root.update()
            self.assertEqual(editor.listing.get_children(), ())
            self.assertEqual(editor.punchwarp_actions.winfo_manager(), "")
            editor.disarm_button.invoke()
            game.disarm_punchwarp.assert_not_called()
            game.apply.assert_not_called()
            self.assertEqual([field.get() for field in editor.fields], ["40", "50", "60"])
            editor.setup.set("HQ")
            editor.save_button.invoke()
            root.update()
            with patch.object(editor, "ask_copy_locations", side_effect=lambda title, initial: initial):
                editor.duplicate_button.invoke()
                root.update()
                self.assertEqual(editor.selected()[0], Locations("HQ (copy)", ""))
                editor.up_button.invoke()
                self.assertEqual(editor.listing.get_children(), ("hq (copy)", "hq"))
                editor.copy_menu.invoke("Any%")
                root.update()
            self.assertEqual(editor.coverslide_button.winfo_manager(), "pack")
            self.assertEqual(editor.coverslide_button.cget("text"), "Arm coverslide")
            editor.coverslide_button.invoke()
            game.arm_coverslide.assert_called_once_with((40, 50, 60))
            self.assertIn("Aim down sights", editor.status.get())
            game.apply.assert_not_called()
            game.arm_coverslide.side_effect = ValueError("Release aim")
            editor.coverslide_button.invoke()
            self.assertEqual(editor.status.get(), "Release aim")
            game.arm_coverslide.reset_mock(side_effect=True)
            editor.arm_button.invoke()
            game.arm_punchwarp.assert_not_called()
            editor.open_route(GENERAL_ROUTE, "hq")
            editor.move_menu.invoke("Any%")
            root.update()
            with patch("tkinter.messagebox.askyesno", return_value=True):
                editor.delete_button.invoke()
            editor.left_button.invoke()
            self.assertEqual(list(slides.routes()), list(punches.routes()))
            self.assertEqual(Presets(path, COVERSLIDE).all(2), [("HQ (copy)", (40, 50, 60))])
            editor.mode_buttons[PUNCHWARP].invoke()
            root.update()
            self.assertEqual(editor.route, 2)
            self.assertEqual(editor.listing.get_children(), ("hq",))
            self.assertEqual(punches.all(2), [("HQ", (900, 901, 902))])
            self.assertEqual(punches.all(), punches.all(2))
            self.assertIsNone(editor.selected())
            self.assertTrue(editor.arm_button.instate(["disabled"]))
            self.assertEqual(editor.coverslide_button.winfo_manager(), "")
            editor.coverslide_button.invoke()
            game.arm_coverslide.assert_not_called()

            self.assertEqual(editor.punchwarp_actions.winfo_manager(), "pack")
            game.disarm_punchwarp.return_value = False
            editor.disarm_button.invoke()
            self.assertIn("already disarmed", editor.status.get())
            editor.listing.selection_set("hq")
            root.update()
            editor.set_fields((10, 20, 30))
            editor.arm_button.invoke()
            game.arm_punchwarp.assert_called_once_with((900, 901, 902), delay_ms=DEFAULT_WARP_DELAY_MS)
            self.assertIn("reachable melee VATS", editor.status.get())
            for invalid in ("", "NaN", "-1", "1501", "0.75"):
                editor.warp_delay.set(invalid)
                editor.arm_button.invoke()
                self.assertEqual(game.arm_punchwarp.call_count, 1)
                self.assertIn("milliseconds", editor.status.get())
            editor.warp_delay.set("900")
            editor.arm_button.invoke()
            game.arm_punchwarp.assert_called_with((900, 901, 902), delay_ms=900)
            self.assertEqual(Presets(path).load_warp_delay(), 900)
            editor.warp_delay.set("500")
            game.arm_punchwarp.side_effect = ValueError("No retained path")
            editor.arm_button.invoke()
            self.assertEqual(editor.status.get(), "No retained path")
            self.assertEqual(Presets(path).load_warp_delay(), 900)

    def test_v2_ordered_presets_migrate_into_punchwarp_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v2.sqlite3"
            db = sqlite3.connect(path)
            with db:
                Presets.create_route_library(db)
                db.execute("ALTER TABLE routes ADD COLUMN position INTEGER NOT NULL DEFAULT 0")
                db.execute("UPDATE routes SET position=-id")
                db.execute("ALTER TABLE presets ADD COLUMN position INTEGER NOT NULL DEFAULT 0")
                db.executemany("INSERT INTO presets VALUES(1,?,?,?,?,?,?)",
                               [("alpha","Alpha",1,2,3,90), ("tower","Tower",4,5,6,2)])
                db.execute("PRAGMA user_version=2")
            db.close()
            self.assertEqual(Presets(path, COVERSLIDE).all(), [])
            self.assertEqual(Presets(path).all(), [("Tower",(4,5,6)), ("Alpha",(1,2,3))])
            self.assertEqual(list(Presets(path).routes()), [4,3,2,1])

    @unittest.skipUnless(os.name == "nt", "Windows process-memory integration")
    def test_arm_coverslide_from_idle_or_armed(self):
        game = Fallout4()
        proc = ct.c_void_p(-1)
        player = ct.create_string_buffer(0x720)
        for build in BUILDS.values():
            address = ct.addressof(player) + build.cover.destination_offset
            old_pair = XYZ.pack(9, 20, 31) + XYZ.pack(12, 18, 32)
            timers = struct.pack("<3f", -4, 0.125, 15)
            for state in (0, 3, 1):
                with self.subTest(build=build.version, state=state):
                    original = b"HEAD" + old_pair + timers + struct.pack("<i", state) + b"TAIL"
                    ct.memmove(address - 4, original, len(original))
                    @contextmanager
                    def session(*, write):
                        self.assertTrue(write)
                        yield proc, 0, build
                    with (patch.object(game, "session", session),
                          patch.object(game, "destination_address", return_value=address),
                          patch.object(game, "writable_region") as region,
                          patch.object(game, "write_verified", wraps=game.write_verified) as write):
                        if state == 1:
                            with self.assertRaisesRegex(ValueError, "Release aim"):
                                game.arm_coverslide((40, 50, 60))
                            write.assert_not_called()
                            self.assertEqual(ct.string_at(address-4, len(original)), original)
                            continue
                        target = (40, 50, 60)
                        expected_peek = (43, 48, 61) if state == 3 else target
                        self.assertEqual(game.arm_coverslide(target), target)
                        region.assert_called_once_with(proc, address, 40, 0x20000)
                        self.assertEqual([c.args[1] for c in write.call_args_list],
                                         [address] if state == 3 else [address, address + 36])
                        expected = b"HEAD" + XYZ.pack(*target) + XYZ.pack(*expected_peek) + timers + struct.pack("<i", 3) + b"TAIL"
                        self.assertEqual(ct.string_at(address-4, len(original)), expected)
                        write.reset_mock()
                        game.arm_coverslide(target)
                        write.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows process-memory integration")
    def test_arm_coverslide_does_not_activate_after_player_changes(self):
        game = Fallout4()
        build = next(iter(BUILDS.values()))
        player = ct.create_string_buffer(44)
        address = ct.addressof(player)
        @contextmanager
        def session(*, write):
            yield ct.c_void_p(-1), 0, build
        with (patch.object(game, "session", session),
              patch.object(game, "writable_region"),
              patch.object(game, "destination_address", side_effect=[address, address, address, address + 8]),
              patch.object(game, "write_verified", wraps=game.write_verified) as write):
            with self.assertRaisesRegex(OSError, "loaded player changed"):
                game.arm_coverslide((1, 2, 3))
            write.assert_called_once()
            self.assertEqual(player.raw[36:40], bytes(4))

    @unittest.skipUnless(os.name == "nt", "Windows process-memory integration")
    def test_coverslide_relocates_cover_and_peek_together_on_the_current_player(self):
        for timestamp, size, offset in ((0x563B8BA7, 0x07E72000, 0x630), (0x57A0FCD7, 0x06C52000, 0x698)):
            build = check_image(self.header(timestamp, size))
            with self.subTest(version=build.version):
                self.assertEqual(build.cover.destination_offset, offset)
                self.check_coverslide_apply(build)

    def check_coverslide_apply(self, build):
        game = Fallout4()
        process = ct.c_void_p(-1)
        pointer = ct.c_uint64()
        root = ct.addressof(pointer)
        base = root - build.cover.player_pointer_rva
        offset = build.cover.destination_offset
        players = [ct.create_string_buffer(0x720) for _ in range(2)]
        old_cover = (-37632.75, 59701.75, 3905.875)
        old_peek = (-37616.875, 59689.5, 3907.375)
        original = b"HEAD" + XYZ.pack(*old_cover) + XYZ.pack(*old_peek) + b"TAIL"
        for player in players:
            struct.pack_into("<Q", player, 0, base + build.cover.player_vtable_rva)
            struct.pack_into("<I", player, 0x14, 0x14)
            ct.memmove(ct.addressof(player) + offset - 4, original, len(original))
        def region(_proc, addr, length, kind, allocation=None):
            if addr == root:
                self.assertEqual((length, kind, allocation), (8, 0x1000000, base))
            else:
                self.assertIn(addr, [ct.addressof(player) for player in players])
                self.assertEqual((length, kind), (offset + 2 * XYZ.size, 0x20000))
        @contextmanager
        def field(kind, *, write=False):
            yield process, game.destination_address(process, base, build, kind)
        with patch.object(game, "writable_region", region), patch.object(game, "field", field):
            with self.assertRaisesRegex(ValueError, "Load a character"):
                game.read(COVERSLIDE)
            for n, player in enumerate(players):
                pointer.value = ct.addressof(player)
                self.assertEqual(game.read(COVERSLIDE), old_cover)
                for dest in ((10 + n, 20, 30), (10 + n, 20, 30), (2000, -3000, 100)):
                    game.apply(dest, COVERSLIDE)
                    peek = (dest[0] + 15.875, dest[1] - 12.25, dest[2] + 1.5)
                    self.assertEqual(player.raw[offset-4:offset+28], b"HEAD" + XYZ.pack(*dest) + XYZ.pack(*peek) + b"TAIL")
                    self.assertEqual(game.read(COVERSLIDE), dest)
            for address, invalid in ((0, 0), (0x14, 15)):
                previous = players[1].raw
                struct.pack_into("<I", players[1], address, invalid)
                with self.assertRaisesRegex(OSError, "verify"):
                    game.apply((4, 5, 6), COVERSLIDE)
                self.assertEqual(players[1].raw[offset:offset+24], previous[offset:offset+24])
                players[1].raw = previous
            ct.memmove(ct.addressof(players[1]) + offset + XYZ.size, EMPTY_DESTINATION, XYZ.size)
            before = players[1].raw
            with self.assertRaisesRegex(ValueError, "empty coverslide destination"):
                game.apply((10, 20, 30), COVERSLIDE)
            self.assertEqual(players[1].raw, before)

    @unittest.skipUnless(os.name == "nt", "Windows process-memory integration")
    def test_gui_live_fields_and_stored_presets(self):
        # Read from a local buffer. Editing or saving a preset only updates the library.
        game = Fallout4()
        initial = (-2135.34814453125, 1604.2769775390625, 896.0985717773438)
        buffer = ct.create_string_buffer(b"HEAD" + XYZ.pack(*initial) + b"TAIL", 20)
        @contextmanager
        def field(kind=PUNCHWARP, *, write=False):
            self.assertEqual(kind, PUNCHWARP)
            yield ct.c_void_p(-1), ct.addressof(buffer) + 4

        with (tempfile.TemporaryDirectory() as tmp, patch.object(game, "field", field),
              patch.object(game, "armed_states", return_value={}), patch.object(game, "arm_punchwarp") as arm):
            path = Path(tmp) / "presets.sqlite3"
            gui = runpy.run_path(str(Path(__file__).with_name("Punchwarp Editor.pyw")))["PunchwarpEditor"]
            root = tk.Tk()
            root.withdraw()
            self.addCleanup(root.destroy)
            editor = gui(root, Presets(path), lambda: game)
            self.assertEqual(XYZ.pack(*(float(v.get()) for v in editor.fields)), XYZ.pack(*initial))
            editor.setup.set("Cambridge")
            editor.save_preset()
            root.update()
            self.assertEqual(Presets(path).all(), [("Cambridge", initial)])
            self.assertEqual(editor.listing.item("cambridge", "values")[2:], ("-2135", "1604", "896"))
            editor.fields[0].set("13428.7861328125")
            editor.fields[1].set("943.00067138671875")
            editor.fields[2].set("2.7073252201080322")
            expected = (13428.7861328125, 943.00067138671875, 2.7073252201080322)
            editor.new_button.invoke()
            editor.destination.set("Railroad HQ")
            editor.save_preset()
            root.update()
            editor.fields[0].set("0")
            self.assertEqual(game.read(), initial)
            arm.assert_not_called()
            editor.arm_button.invoke()
            arm.assert_called_once_with(expected, delay_ms=DEFAULT_WARP_DELAY_MS)
            self.assertEqual(editor.listing.item("railroad hq", "values")[2:], ("13429", "943", "3"))
            self.assertEqual(XYZ.pack(*(float(v.get()) for v in editor.fields)), XYZ.pack(*expected))
            # Selecting and naming a preset never writes to the game.
            editor.listing.selection_set("cambridge")
            root.update()
            self.assertEqual(buffer.raw, b"HEAD" + XYZ.pack(*initial) + b"TAIL")
            for invalid in ("", "NaN", "-inf", "1e80"):
                editor.fields[0].set(invalid)
                editor.save_preset()
                self.assertEqual(buffer.raw, b"HEAD" + XYZ.pack(*initial) + b"TAIL")
                self.assertEqual(Presets(path).all(), [("Cambridge", initial), ("Railroad HQ", expected)])
            editor.read_game()
            editor.setup.set("")
            editor.destination.set("CAMBRIDGE")
            editor.fields[0].set("0")
            editor.save_preset()
            self.assertEqual(len(Presets(path).all()), 2)
            self.assertEqual(Presets(path).all()[0], ("CAMBRIDGE", (0, *initial[1:])))
            with patch("tkinter.messagebox.askyesno", return_value=True):
                editor.delete_preset()
            self.assertEqual(Presets(path).all(), [("Railroad HQ", expected)])
            buffer.raw = b"HEAD" + EMPTY_DESTINATION + b"TAIL"
            editor.read_game()
            self.assertIn("No stored punchwarp destination", editor.status.get())
            with self.assertRaisesRegex(ValueError, "empty punchwarp destination"):
                game.apply(XYZ.unpack(EMPTY_DESTINATION))


if __name__ == "__main__":
    unittest.main()
