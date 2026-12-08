from contextlib import closing, contextmanager
import ctypes as ct
from itertools import chain, count, repeat
from pathlib import Path
import runpy
import json
import sqlite3
import struct
import tempfile
import tkinter as tk
from tkinter import ttk
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zlib

from loadwarp import DoorTrace, GameObservation, TravelSample, doors_for, form_id, trigger_loadwarp
from loadwarp_input import GameKeyboard, Input, QuickloadKey
from punchwarp import BUILDS, Presets, XYZ


class LoadwarpTests(unittest.TestCase):
    def setUp(self):
        self.build = next(b for b in BUILDS.values() if b.version == "1.1.30.0")
        self.plugins = {"fallout4.esm": 0}
        self.chapel = next(d for d in doors_for(self.build.version) if d.source == "00001604")
        self.trace = DoorTrace(self.chapel, self.plugins)

    def test_captured_physical_key_is_sent_once_with_matching_release(self):
        keyboard = object.__new__(GameKeyboard)
        keyboard.focused = Mock(return_value=True)
        keyboard.user = Mock()
        sent = []

        def record(count, event, size):
            key = ct.cast(event, ct.POINTER(Input)).contents.data.keyboard
            sent.append((key.vk, key.scan, key.flags))
            return 1

        keyboard.user.SendInput.side_effect = record
        for vk, sym, state, scan, flags in (
            (0x14, "Caps_Lock", 0, 0x3A, 8), (0x78, "F9", 0, 0x43, 8),
            (0x0D, "Return", 0, 0x1C, 8), (0x0D, "Return", 0x40000, 0x1C, 9),
            (0x25, "Left", 0, 0x4B, 8), (0x25, "Left", 0x40000, 0x4B, 9),
            (0x10, "Shift_R", 0, 0x36, 8), (0x11, "Control_R", 0x40000, 0x1D, 9),
        ):
            with self.subTest(key=sym, state=state):
                key = QuickloadKey.from_press(SimpleNamespace(keycode=vk, keysym=sym, state=state))
                with patch("loadwarp_input.sleep"):
                    keyboard.quickload(key)
                self.assertEqual(sent, [(0, scan, flags), (0, scan, flags | 2)])
                self.assertTrue(str(key))
                sent.clear()
        keyboard.focused.return_value = False
        with self.assertRaisesRegex(ValueError, "lost focus"):
            keyboard.quickload(QuickloadKey())
        self.assertEqual(sent, [])

    def test_catalog_preserves_direction_and_script_metadata(self):
        for version, total, automatic, scripted in (("1.1.30.0", 948, 34, 72), ("1.7.9.0", 1184, 50, 83)):
            rows = doors_for(version)
            indexed = {row.source: row for row in rows}
            self.assertEqual(len(rows), total)
            self.assertEqual(len(indexed), total)
            self.assertEqual(sum(row.automatic for row in rows), automatic)
            self.assertEqual(sum(row.matches(["scripted"]) for row in rows), scripted)
            self.assertTrue(all(row.persistent for row in rows))
            for row in rows:
                self.assertEqual(indexed[row.target].target, row.source)
            gate = indexed["00114670"]
            self.assertTrue(gate.matches(("goodneighbor", "main", "00114670")))
            self.assertEqual((gate.target, gate.cell, gate.interior), ("00024F63", "00054BF0", False))
            self.assertTrue(indexed["0012F822"].automatic)
            self.assertTrue(indexed["0012F822"].matches(["diamond city", "main", "loading zone"]))
            self.assertTrue(indexed["000C447C"].matches(["upper stands", "elevator", "scripted"]))
        self.assertEqual(form_id("0601EFCA", {"dlcnukaworld.esm": 4}), 0x0401EFCA)
        with self.assertRaisesRegex(ValueError, "DLCNukaWorld"):
            form_id("0601EFCA", self.plugins)

    def test_ordinary_quickload_and_wrong_direction_do_not_verify_a_door(self):
        for source in (None, 0x207A):
            self.trace.observe(TravelSample(True, 0xDD60, (0, 0, 0), source, self.chapel.landing))
            self.trace.observe(TravelSample(False, 0x1E5B, self.chapel.landing, None, None))
            self.assertFalse(self.trace.finished)

    def test_chapel_transition_matches_source_and_landing_across_an_unrelated_cell(self):
        origin, restored, arrival = 0xFDA, 0xDD60, 0x1E5B
        arrive_at = (1281.285, -84.084, -100.46)
        self.trace.observe(TravelSample(False, origin, (965, -420, -1539), None, None))
        self.trace.observe(TravelSample(True, 0, (965, -420, -1539), 0x1604, self.chapel.landing))
        self.trace.observe(TravelSample(True, restored, (-78680, 89834, 7846), 0x1604, self.chapel.landing))
        self.trace.observe(TravelSample(True, arrival, arrive_at, None, None))
        self.assertFalse(self.trace.finished)
        self.trace.observe(TravelSample(False, arrival, arrive_at, None, None))
        self.assertTrue(self.trace.finished)
        self.assertEqual(self.trace.cells, [origin, restored, arrival])
        self.assertEqual(self.trace.pending_cell, restored)

    def test_landing_requires_matching_position_and_cell(self):
        self.trace.observe(TravelSample(True, 0, (0, 0, 0), 0x1604, (1, 2, 3)))
        self.assertFalse(self.trace.saw_request)
        self.trace.observe(TravelSample(True, 0, (0, 0, 0), 0x1604, self.chapel.landing))
        for cell, xyz in ((0xDD60, self.chapel.landing), (0x1E5B, (1, 2, 3))):
            self.trace.observe(TravelSample(False, cell, xyz, None, None))
            self.assertFalse(self.trace.finished)

    def test_form_table_lookup_uses_linked_bucket_and_validates_the_reference(self):
        observer = GameObservation(Mock(), 1, 0, self.build)
        table, slots, sentinel, ref = 0x1000, 0x2000, 0x3000, 0x4000
        header = bytearray(0x30)
        struct.pack_into("<I", header, 0x0c, 8)
        struct.pack_into("<Q", header, 0x18, sentinel)
        struct.pack_into("<Q", header, 0x28, slots)
        key = 0x1604
        bucket = (zlib.crc32(struct.pack("<I", key), 0xffffffff) ^ 0xffffffff) & 7
        first = slots + 24 * bucket
        second = slots + 24 * ((bucket + 1) % 8)
        memory = {0x06CCC528: struct.pack("<Q", table), table: header,
                  first: struct.pack("<I4xQQ", 0xFF, 0, second),
                  second: struct.pack("<I4xQQ", key, ref, sentinel),
                  ref + 0x14: struct.pack("<I2xB", key, 64)}
        observer.read = lambda address, size: bytes(memory[address][:size])
        self.assertTrue(observer.entrance_present(self.chapel))
        memory[ref + 0x14] = struct.pack("<I2xB", key, 63)
        with self.assertRaisesRegex(ValueError, "reference changed"):
            observer.entrance_present(self.chapel)
        memory[first] = struct.pack("<I4xQQ", 0xFF, 0, first)
        with self.assertRaisesRegex(ValueError, "table changed"):
            observer.entrance_present(self.chapel)
        memory[first] = bytes(24)
        self.assertFalse(observer.entrance_present(self.chapel))

    def test_only_stock_door_request_exposes_a_source_ref(self):
        observer = GameObservation(Mock(), 1, 0, self.build)
        observer.menus = lambda: {observer.layout.hud}
        player, parent, source = 0x2000, 0x3000, 0x4000
        observer.game.destination_address.return_value = player + self.build.cover.destination_offset
        target = bytearray(0x60)
        target[0x58] = 1
        struct.pack_into("<QQ", target, 0x38, 0xC8ABA, source)
        XYZ.pack_into(target, 0x18, *self.chapel.landing)
        memory = {player + 0xB8: struct.pack("<Q", parent), player + 0xD0: XYZ.pack(1, 2, 3),
                  player + 0x878: target, parent + 0x14: struct.pack("<I2xB", 0xDD60, 63),
                  source + 0x14: struct.pack("<I2xB", 0x1604, 64)}
        observer.read = lambda address, size: bytes(memory[address][:size])
        self.assertEqual(observer.sample().source, 0x1604)
        struct.pack_into("<Q", target, 0x38, 123)
        del memory[source + 0x14]
        self.assertIsNone(observer.sample().source)

    def test_queue_validates_handle_owner_and_only_writes_the_door_handle(self):
        for build in BUILDS.values():
            with self.subTest(version=build.version):
                self.check_queue(build)

    def check_queue(self, build):
        observer = GameObservation(Mock(), 1, 0, build)
        layout = observer.layout
        player, ref, form, index = 0x1000, 0x3000, 0x5000, 7
        slot = layout.handles + 16 * index
        active, traveling = player + layout.activation, player + layout.travel + 0x58
        memory = {ref + 0xe0: struct.pack("<Q", form), form + 0x14: struct.pack("<I2xB", 123, 32),
                  ref + 0x28: struct.pack("<I", index << 11 | 0x401),
                  slot: struct.pack("<I4xQ", 0x04200000, ref + 0x20),
                  ref + 0x14: struct.pack("<I2xB", 0x1604, 64), traveling: bytes(1),
                  active: bytes(4), player + 0xb8: struct.pack("<Q", 100),
                  build.cover.player_pointer_rva: struct.pack("<Q", player)}
        observer.read = lambda address, size: memory[address][:size]
        observer.entrance_reference = Mock(return_value=ref)
        observer.plugins = Mock(return_value=self.plugins)
        observer.menus = Mock(return_value={layout.hud})
        observer.quickload_pending = Mock(return_value=False)
        observer.game.destination_address.return_value = player + build.cover.destination_offset
        for address, wrong in ((slot, struct.pack("<I4xQ", 0x04200000, ref)),
                               (active, struct.pack("<I", 2)), (traveling, b"\1"),
                               (form + 0x14, struct.pack("<I2xB", 123, 29))):
            with self.subTest(address=address), patch.dict(memory, {address: wrong}):
                with self.assertRaises(ValueError):
                    observer.queue_door(self.chapel)
                observer.game.write_verified.assert_not_called()
        for menus, pending in (({layout.hud, layout.pause}, False), (set(), False), ({layout.hud}, True)):
            observer.menus.return_value = menus
            observer.quickload_pending.return_value = pending
            with self.assertRaisesRegex(ValueError, "before door activation"):
                observer.queue_door(self.chapel)
            observer.game.write_verified.assert_not_called()
        observer.menus.return_value = {layout.hud}
        observer.quickload_pending.return_value = False
        observer.queue_door(self.chapel)
        observer.game.write_verified.assert_called_once_with(1, active, struct.pack("<I", 0x00200007))

    def trigger_observer(self, build):
        game = Mock()
        observer = GameObservation(Mock(), 1, 0, build)
        game.build, game.layout, game.gameplay = build, observer.layout, observer.gameplay
        game.quickload_pending.return_value = None if build.version == "1.1.30.0" else False
        game.exit_code.return_value = None
        game.player_detached.return_value = False
        game.clock_days.return_value = 3.125
        game.menus.return_value = {game.layout.hud}
        game.plugins.return_value = self.plugins
        return game

    def test_trigger_uses_configured_quickload_then_stock_activation(self):
        game, keyboard, status = self.trigger_observer(self.build), Mock(), Mock()
        hud = {game.layout.hud}
        game.menus.side_effect = chain([hud] * 3, [{game.layout.pause}, {game.layout.loading}], repeat(hud))
        restored = TravelSample(False, 0xdd60, (1, 2, 3), None, None)
        game.sample.side_effect = [
            restored, restored,
            TravelSample(True, 0x1e5b, self.chapel.landing, None, None),
            TravelSample(False, 0x1e5b, self.chapel.landing, None, None)]
        order = Mock()
        order.attach_mock(keyboard.quickload, "quickload")
        order.attach_mock(game.queue_door, "activate")
        trigger_loadwarp(self.chapel, game, keyboard, "Caps Lock", Event(), status)
        self.assertEqual([(c[0], c.args) for c in order.method_calls],
                         [("quickload", ("Caps Lock",)), ("activate", (self.chapel,))])
        status.assert_called_with("Arrived at All Faiths Chapel through 00001604.")

    def test_missed_quickload_other_door_or_manual_load_never_queues_an_entrance(self):
        for case in ("timeout", "unrelated door", "menu", "cancel", "loading never ends"):
            with self.subTest(case=case):
                game, keyboard = self.trigger_observer(self.build), Mock()
                loading = case in ("unrelated door", "loading never ends")
                later = {game.layout.main} if case == "menu" else {game.layout.hud}
                if case == "loading never ends":
                    later = {game.layout.loading}
                game.menus.side_effect = chain([{game.layout.hud}] * 3, [{game.layout.loading}] if loading else [], repeat(later))
                game.sample.return_value = TravelSample(False, 0x1e5b, self.chapel.landing,
                                                        123 if case == "unrelated door" else None, None)
                stop = Mock()
                stop.is_set.return_value = case == "cancel"
                with patch("loadwarp.monotonic", side_effect=count()), self.assertRaises(ValueError):
                    trigger_loadwarp(self.chapel, game, keyboard, "Caps Lock", stop, Mock())
                game.queue_door.assert_not_called()
                self.assertEqual(keyboard.quickload.call_count, 0 if case == "cancel" else 1)

    def test_179_same_cell_quickload_waits_for_real_reload_after_request_clears(self):
        build = next(b for b in BUILDS.values() if b.version == "1.7.9.0")
        game, keyboard, status = self.trigger_observer(build), Mock(), Mock()
        game.quickload_pending.side_effect = chain([False, True], repeat(False))
        hud, loading = {game.layout.hud}, {game.layout.loading}
        game.menus.side_effect = chain([hud] * 8, [loading], repeat(hud))
        home = TravelSample(False, 0x560ee, (1600, 5700, 512), None, None)
        arrival = TravelSample(False, 0x1e5b, self.chapel.landing, None, None)
        game.sample.side_effect = lambda **_: arrival if game.queue_door.called else home
        def check_load_finished(_):
            self.assertGreaterEqual(game.menus.call_count, 11)
        game.queue_door.side_effect = check_load_finished
        trigger_loadwarp(self.chapel, game, keyboard, "Caps Lock", Event(), status)
        game.queue_door.assert_called_once_with(self.chapel)
        keyboard.quickload.assert_called_once_with("Caps Lock")
        status.assert_called_with("Arrived at All Faiths Chapel through 00001604.")

    def test_paused_trigger_waits_for_foreground_gameplay_before_key_and_after_load(self):
        for build in BUILDS.values():
            with self.subTest(version=build.version):
                game, keyboard, stop = self.trigger_observer(build), Mock(), Mock()
                layout = game.layout
                hud, paused = {layout.hud}, {layout.hud, layout.pause}
                menus = [hud, paused, hud, paused, hud, hud, {layout.loading}, paused, hud, hud, paused, hud, hud]
                tick = 0
                actions = []

                def advance(_):
                    nonlocal tick
                    tick += 1
                    self.assertLess(tick, len(menus), "The entrance never activated after resuming")

                def sample(**_):
                    if game.queue_door.called:
                        return TravelSample(False, 0x1e5b, self.chapel.landing, None, None)
                    return TravelSample(False, 0xdd60, (1, 2, 3), None, None)

                keyboard.focused.side_effect = lambda: tick not in (0, 8)
                game.menus.side_effect = lambda: menus[tick]
                game.sample.side_effect = sample
                keyboard.quickload.side_effect = lambda _: actions.append(("key", tick))
                game.queue_door.side_effect = lambda _: actions.append(("door", tick))
                stop.is_set.return_value = False
                stop.wait.side_effect = advance
                trigger_loadwarp(self.chapel, game, keyboard, "Caps Lock", stop, Mock())
                self.assertEqual(actions, [("key", 5), ("door", 12)])
                keyboard.focus.assert_not_called()

    def test_request_flag_and_old_hud_alone_never_activate_diamond_city(self):
        build = next(b for b in BUILDS.values() if b.version == "1.7.9.0")
        game, keyboard, stop = self.trigger_observer(build), Mock(), Mock()
        door = next(d for d in doors_for(build.version) if d.source == "0012F822")
        game.quickload_pending.side_effect = chain([False, True], repeat(False))
        game.sample.return_value = TravelSample(False, 0x560ee, (100, 200, 300), None, None)
        stop.is_set.return_value = False
        with patch("loadwarp.monotonic", side_effect=count()), self.assertRaisesRegex(ValueError, "could not verify a reload"):
            trigger_loadwarp(door, game, keyboard, "Caps Lock", stop, Mock())
        keyboard.quickload.assert_called_once()
        game.queue_door.assert_not_called()

    def test_179_same_cell_clock_rewind_must_be_followed_by_advancing_gameplay(self):
        build = next(b for b in BUILDS.values() if b.version == "1.7.9.0")
        door = next(d for d in doors_for(build.version) if d.source == "0012F822")
        game, keyboard = self.trigger_observer(build), Mock()
        old, saved, resumed = 3.125, 3.0625, 3.062504
        game.clock_days.side_effect = [old, old, saved, saved, saved, resumed, resumed + .000004]
        game.quickload_pending.side_effect = [False, True, True, True, False, False, False]
        home = TravelSample(False, 0x560ee, (100, 200, 300), None, None)
        arrived = TravelSample(False, int(door.cell, 16), door.landing, None, None)
        game.sample.side_effect = lambda **_: arrived if game.queue_door.called else home
        def check_resumed(_):
            self.assertEqual(game.clock_days.call_count, 7)
        game.queue_door.side_effect = check_resumed
        trigger_loadwarp(door, game, keyboard, "F9", Event(), Mock())
        game.queue_door.assert_called_once_with(door)

    def test_detached_player_can_verify_same_cell_without_a_visible_loading_screen(self):
        build = next(b for b in BUILDS.values() if b.version == "1.7.9.0")
        game, keyboard = self.trigger_observer(build), Mock()
        hud = {game.layout.hud}
        game.menus.side_effect = chain([hud] * 4, [set()], repeat(hud))
        game.quickload_pending.side_effect = chain([False, True], repeat(False))
        game.player_detached.side_effect = [False, True]
        home = TravelSample(False, 0x560ee, (100, 200, 300), None, None)
        arrival = TravelSample(False, 0x1e5b, self.chapel.landing, None, None)
        game.sample.side_effect = lambda **_: arrival if game.queue_door.called else home
        trigger_loadwarp(self.chapel, game, keyboard, "Caps Lock", Event(), Mock())
        game.queue_door.assert_called_once_with(self.chapel)

    def test_transient_or_terminal_partial_copy_during_diamond_city_arrival(self):
        build = next(b for b in BUILDS.values() if b.version == "1.7.9.0")
        door = next(d for d in doors_for(build.version) if d.source == "0012F822")
        for exit_code in (None, 0xC0000005):
            with self.subTest(exit_code=exit_code), tempfile.TemporaryDirectory() as tmp:
                game, keyboard = self.trigger_observer(build), Mock()
                hud = {game.layout.hud}
                game.menus.side_effect = chain([hud] * 3, [{game.layout.loading}], repeat(hud))
                home = TravelSample(False, 0x560ee, (100, 200, 300), None, None)
                landed = TravelSample(False, int(door.cell, 16), door.landing, None, None)
                game.sample.side_effect = [home, home, ct.WinError(299), landed]
                game.exit_code.return_value = exit_code
                path = Path(tmp) / "last-loadwarp.log"
                if exit_code is None:
                    trigger_loadwarp(door, game, keyboard, "F9", Event(), Mock(), log_path=path)
                    self.assertIn("Arrived at Diamond City", path.read_text(encoding="utf-8"))
                else:
                    with self.assertRaisesRegex(ValueError, "Fallout 4 exited .*C0000005.*Queued"):
                        trigger_loadwarp(door, game, keyboard, "F9", Event(), Mock(), log_path=path)
                    self.assertIn("Fallout 4 exited", path.read_text(encoding="utf-8"))
                log = path.read_text(encoding="utf-8")
                self.assertIn("1.7.9.0  0012F822", log)
                self.assertIn("Reload verified in cell 000560EE", log)
                keyboard.quickload.assert_called_once()
                game.queue_door.assert_called_once_with(door)

    def test_monitor_skips_player_reads_while_loading(self):
        observer = GameObservation(Mock(), 1, 0, self.build)
        observer.menus = Mock(return_value={observer.layout.loading})
        self.assertTrue(observer.sample(include_loading_player=False).loading)
        observer.game.destination_address.assert_not_called()

    def test_exit_before_door_and_ambiguous_write_are_reported_without_retry(self):
        build = next(b for b in BUILDS.values() if b.version == "1.7.9.0")
        door = next(d for d in doors_for(build.version) if d.source == "0012F822")
        for before_door in (True, False):
            with self.subTest(before_door=before_door):
                game, keyboard = self.trigger_observer(build), Mock()
                hud = {game.layout.hud}
                game.menus.side_effect = chain([hud] * 3, [{game.layout.loading}], repeat(hud))
                home = TravelSample(False, 0x560ee, (100, 200, 300), None, None)
                if before_door:
                    game.sample.side_effect = ct.WinError(299)
                    game.exit_code.return_value = 0xC0000005
                    expected = "Fallout 4 exited .*Quickload started"
                else:
                    game.sample.return_value = home
                    game.queue_door.side_effect = ct.WinError(299)
                    expected = "Requesting entrance 0012F822"
                with self.assertRaisesRegex((OSError, ValueError), expected):
                    trigger_loadwarp(door, game, keyboard, "F9", Event(), Mock())
                keyboard.quickload.assert_called_once()
                self.assertEqual(game.queue_door.call_count, 0 if before_door else 1)

    def test_pause_timeout_and_cancellation_leave_no_delayed_door(self):
        for build in BUILDS.values():
            for after_load, cancel in ((False, False), (False, True), (True, False), (True, True)):
                with self.subTest(version=build.version, after_load=after_load, cancel=cancel):
                    game, keyboard, stop = self.trigger_observer(build), Mock(), Mock()
                    hud, paused = {game.layout.hud}, {game.layout.hud, game.layout.pause}
                    startup = [hud] * 3 + [{game.layout.loading}] if after_load else []
                    game.menus.side_effect = chain(startup, repeat(paused))
                    stop.is_set.side_effect = lambda: cancel and game.menus.call_count > len(startup)
                    with patch("loadwarp.monotonic", side_effect=count()), self.assertRaises(ValueError):
                        trigger_loadwarp(self.chapel, game, keyboard, "Caps Lock", stop, Mock())
                    self.assertEqual(keyboard.quickload.call_count, int(after_load))
                    game.queue_door.assert_not_called()
                    keyboard.focus.assert_not_called()

    def test_route_loadwarps_survive_upgrade_restart_and_bundle_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.db"
            library = Presets(path)
            route = library.save_route("Practice")
            library.save("Original", [1, 2, 3], route)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DROP TABLE route_loadwarps")
                db.execute("PRAGMA user_version=5")
            self.assertEqual(library.loadwarps(route), [])
            a, b = "00114670", "0012F822"
            self.assertTrue(library.add_loadwarp(route, a))
            self.assertFalse(library.add_loadwarp(route, a))
            self.assertTrue(library.add_loadwarp(route, b))
            library.reorder(route, -1, loadwarp=b)
            library.save_route("Practice renamed", route)
            self.assertEqual(Presets(path).loadwarps(route), [b, a])
            self.assertEqual(library.all(route), [("Original", (1, 2, 3))])
            other = library.save_route("Other route")
            self.assertEqual(library.loadwarps(other), [])
            library.transfer_loadwarp(route, b, other, move=False)
            with self.assertRaisesRegex(ValueError, "already contains"):
                library.transfer_loadwarp(route, b, other, move=True)
            self.assertEqual(library.loadwarps(route), [b, a])
            library.transfer_loadwarp(route, a, other, move=True)
            self.assertEqual(library.loadwarps(route), [b])
            self.assertEqual(library.loadwarps(other), [b, a])
            with self.assertRaisesRegex(ValueError, "presets"):
                library.delete_route(other)
            bundle = Path(tmp) / "routes.json"
            bundle.write_text(json.dumps([{"id": other, "name": "Other route", "punchwarp": [],
                                           "coverslide": [], "loadwarp": [b, a]}]), encoding="utf-8")
            with patch("punchwarp.BUNDLED_PRESETS", bundle):
                imported = Presets(Path(tmp) / "import.db")
                imported.import_bundled()
                imported_id = next(i for i, name in imported.routes().items() if name == "Other route")
                self.assertEqual(imported.loadwarps(imported_id), [b, a])
                imported.reorder(imported_id, -1, loadwarp=a)
                self.assertEqual(imported.import_bundled(), (0, 0))
                self.assertEqual(imported.loadwarps(imported_id), [a, b])
            library.remove_loadwarp(other, b)
            library.remove_loadwarp(other, a)
            library.delete_route(other)
            self.assertEqual(library.loadwarps(route), [b])

    def test_main_window_switches_modes_without_changing_the_route(self):
        window = runpy.run_path(str(Path(__file__).with_name("Punchwarp Editor.pyw")))["PunchwarpEditor"]
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        offline_game = Mock()
        offline_game.armed_states.return_value = {}
        offline_game.read.side_effect = ValueError("Game is closed")

        @contextmanager
        def offline():
            raise ValueError("Game is closed")
            yield

        offline_game.session = offline
        with tempfile.TemporaryDirectory() as tmp:
            editor = window(root, Presets(Path(tmp) / "routes.sqlite3"), lambda: offline_game)
            route = editor.route
            editor.mode_buttons["loadwarp"].invoke()
            view = editor.loadwarps
            self.assertIsInstance(view, ttk.Frame)
            self.assertEqual(view.winfo_toplevel(), root)
            self.assertEqual(view.table.get_children(), ())
            view.scope.set("catalog")
            view.query.set("00114670")
            view.table.selection_set("00114670")
            view.selection_changed()
            self.assertTrue(view.check_button.instate(["!disabled"]))
            view.check_entrance()
            self.assertEqual(view.status.get(), "Game is closed")
            self.assertEqual(view.binding, QuickloadKey())
            view.binding_box.invoke()
            self.assertTrue(view.trigger_button.instate(["disabled"]))
            keypad_enter = SimpleNamespace(keycode=0x0D, state=0x40000, keysym="Return")
            self.assertEqual(view.binding_pressed(keypad_enter), "break")
            self.assertEqual(view.binding_released(keypad_enter), "break")
            self.assertEqual(view.binding, QuickloadKey(0x11C))
            self.assertTrue(view.trigger_button.instate(["!disabled"]))
            view.binding_box.invoke()
            view.binding_pressed(SimpleNamespace(keycode=0x78, state=0, keysym="F9"))
            view.stop_key_capture()  # Lost focus before releasing the key.
            self.assertEqual(view.binding, QuickloadKey(0x11C))
            view.add_button.invoke()
            self.assertEqual(view.scope.get(), "route")
            self.assertEqual(view.table.get_children(), ("00114670",))
            self.assertEqual(view.table.selection(), ("00114670",))
            view.version.set("1.7.9.0")
            view.scope.set("catalog")
            view.query.set("0012F822")
            self.assertEqual(view.table.item("0012F822", "values")[:3],
                             ("Commonwealth", "Diamond City", "Main loading zone"))
            self.assertTrue(view.watch_button.instate(["disabled"]))
            view.table.selection_set("0012F822")
            view.selection_changed()
            view.add_button.invoke()
            editor.up_button.invoke()
            self.assertEqual(view.table.get_children(), ("0012F822", "00114670"))
            other = next(key for key in editor.route_names if key != route)
            editor.copy_preset(other)
            self.assertEqual(editor.route, other)
            self.assertEqual(view.table.get_children(), ("0012F822",))
            self.assertEqual(view.table.selection(), ("0012F822",))
            dlc = next(d for d in doors_for("1.7.9.0") if not d.source.startswith("00"))
            view.scope.set("catalog")
            view.query.set(dlc.source)
            view.table.selection_set(dlc.source)
            view.selection_changed()
            view.add_button.invoke()
            view.version.set("1.1.30.0")
            self.assertTrue(view.trigger_button.instate(["disabled"]))
            self.assertEqual(view.table.item(dlc.source, "values")[2], "Unavailable")
            self.assertEqual(view.table.selection(), (dlc.source,))
            editor.open_route(route)
            self.assertEqual(view.table.get_children(), ("0012F822", "00114670"))
            view.table.selection_set("00114670")
            view.selection_changed()
            @contextmanager
            def session(**kwargs):
                yield 1, 2, self.build

            offline_game.session = session
            with patch("loadwarp_gui.GameKeyboard"), patch("loadwarp_gui.trigger_loadwarp") as trigger:
                with patch("loadwarp_gui.Thread", side_effect=lambda target, daemon: Mock(start=target)):
                    view.trigger_button.invoke()
                self.assertEqual(trigger.call_args.args[0], next(d for d in doors_for("1.1.30.0") if d.source == "00114670"))
                self.assertEqual(trigger.call_args.args[3], QuickloadKey(0x11C))
            with patch("loadwarp_gui.messagebox.askyesno", return_value=True):
                editor.delete_button.invoke()
            self.assertEqual(view.table.get_children(), ("0012F822",))
            editor.mode_buttons["punchwarp"].invoke()
            self.assertFalse(view.winfo_manager())
            self.assertEqual(editor.route, route)
            self.assertIn("X", editor.listing["columns"])
            self.assertEqual(editor.listing.get_children(), ())
            offline_game.session = offline
            reopened = tk.Toplevel(root)
            reopened.withdraw()
            second = window(reopened, Presets(editor.presets.path), lambda: offline_game)
            second.mode_buttons["loadwarp"].invoke()
            self.assertEqual(second.loadwarps.binding, QuickloadKey(0x11C))
            reopened.destroy()
