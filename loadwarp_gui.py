"""Browse directed door presets and check stock door transitions."""
from queue import Empty, Queue
import sqlite3
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import messagebox, ttk

from loadwarp import MENUS, DoorTrace, GameObservation, doors_for, trigger_loadwarp
from loadwarp_input import GameKeyboard, QuickloadKey


class LoadwarpTab(ttk.Frame):
    def __init__(self, parent, editor):
        super().__init__(parent)
        self.editor = editor
        self.game_factory = editor.game_factory
        self.route = None
        self.rows = {}
        self.saved = []
        self.cancel_event = None
        self.messages = Queue()
        self.poll = None
        self.bind("<Destroy>", self.on_destroy, add="+")
        self.columnconfigure(0, weight=1)
        filters = ttk.Frame(self)
        filters.grid(sticky="ew")
        filters.columnconfigure(1, weight=1)
        toggles = ttk.Frame(filters)
        toggles.grid(row=0, column=0, sticky="w", padx=(0, 6))
        self.scope = tk.StringVar(self, "route")
        for key, label in (("route", "Route list"), ("catalog", "Door catalog")):
            ttk.Radiobutton(toggles, text=label, value=key, variable=self.scope,
                            command=self.refresh).pack(side="left", padx=(0, 5))
        self.query = tk.StringVar(self)
        search = ttk.Entry(filters, textvariable=self.query)
        search.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self.version = tk.StringVar(self, next(iter(MENUS)))
        try:
            with self.game_factory().session() as (_, _, build):
                self.version.set(build.version)
        except (OSError, ValueError):
            pass
        self.build_box = ttk.Combobox(filters, values=tuple(MENUS), textvariable=self.version,
                                      width=10, state="readonly")
        self.build_box.grid(row=0, column=2)
        self.add_button = ttk.Button(filters, text="Add to route", command=self.add_selected)
        self.add_button.grid(row=0, column=3, padx=(6, 0))
        footer = ttk.Frame(self, padding=(0, 5))
        footer.grid(row=1, column=0, sticky="ew")
        self.detail = tk.StringVar(self)
        ttk.Label(footer, textvariable=self.detail, wraplength=530).pack(anchor="w")
        self.cells = tk.StringVar(self)
        buttons = ttk.Frame(footer)
        buttons.pack(anchor="w", pady=(6, 4))
        self.trigger_button = ttk.Button(buttons, text="Trigger loadwarp", command=lambda: self.watch(trigger=True))
        self.trigger_button.pack(side="left", padx=(0, 6))
        ttk.Label(buttons, text="Quickload key").pack(side="left", padx=(0, 3))
        self.binding = QuickloadKey()
        self.capturing_key = False
        self.pending_key = None
        self.status = editor.status
        try:
            self.binding = QuickloadKey(editor.presets.load_preference("quickload_scan", self.binding.code))
        except (OSError, TypeError, ValueError, sqlite3.Error) as error:
            self.status.set(f"Could not read the saved quickload key. {error}")
        self.binding_box = ttk.Button(buttons, text=str(self.binding), command=self.toggle_key_capture)
        self.binding_box.pack(side="left", padx=(0, 8))
        self.binding_box.bind("<KeyPress>", self.binding_pressed)
        self.binding_box.bind("<KeyRelease>", self.binding_released)
        self.binding_box.bind("<FocusOut>", self.stop_key_capture)
        self.cancel_button = ttk.Button(buttons, text="Stop waiting", command=self.cancel, state="disabled")
        self.cancel_button.pack(side="left", padx=6)
        checks = ttk.Frame(footer)
        checks.pack(anchor="w", pady=(0, 4))
        self.check_button = ttk.Button(checks, text="Check entrance in game", command=self.check_entrance)
        self.check_button.pack(side="left", padx=(0, 6))
        self.watch_button = ttk.Button(checks, text="Watch transition", command=self.watch)
        self.watch_button.pack(side="left")
        ttk.Label(checks, textvariable=self.cells).pack(side="left", padx=5)
        self.search = search
        self.query.trace_add("write", self.refresh)
        self.version.trace_add("write", self.refresh)

    @property
    def table(self):
        return self.editor.listing

    def toggle_key_capture(self):
        if self.capturing_key:
            self.stop_key_capture()
        elif self.cancel_event is None:
            self.binding_box.focus_set()
            self.capturing_key = True
            self.binding_box.configure(text="Press a key…")
            self.selection_changed()

    def stop_key_capture(self, _event=None):
        if self.capturing_key:
            self.capturing_key = False
            self.pending_key = None
            self.binding_box.configure(text=str(self.binding))
            if self.editor.kind.get() == "loadwarp" and self.editor.route is not None:
                self.selection_changed()

    def binding_pressed(self, event):
        if self.capturing_key:
            try:
                self.pending_key = (event.keycode, QuickloadKey.from_press(event))
            except ValueError as error:
                self.pending_key = None
                self.status.set(str(error))
            return "break"
        if event.keysym in ("space", "Return"):
            return "break"

    def binding_released(self, event):
        if self.capturing_key:
            if self.pending_key and self.pending_key[0] == event.keycode:
                binding = self.pending_key[1]
                try:
                    self.editor.presets.save_preference("quickload_scan", binding.code)
                except (OSError, sqlite3.Error) as error:
                    self.status.set(f"Could not save the quickload key. {error}")
                else:
                    self.binding = binding
                    self.status.set(f"Quickload key set to {binding}.")
                self.stop_key_capture()
            return "break"
        if event.keysym in ("space", "Return"):
            self.toggle_key_capture()
            return "break"

    def refresh(self, *_, selected=None):
        if self.editor.kind.get() != "loadwarp" or self.editor.route is None:
            return False
        if self.route != self.editor.route:
            self.cancel()
            self.route = self.editor.route
            self.scope.set("route")
            self.cells.set("")
        table = self.table
        previous = table.selection()
        if selected is None and previous:
            selected = previous[0]
        table.delete(*table.get_children())
        cols = ("From", "To", "Entrance", "Source reference")
        if tuple(table["columns"]) != cols:
            table.configure(columns=cols)
            for col, width in zip(cols, (195, 185, 145, 145)):
                table.heading(col, text=col, anchor="w")
                table.column(col, width=width, minwidth=65, anchor="w")
        catalog = self.scope.get() == "catalog"
        for widget in (self.search, self.add_button):
            if catalog:
                widget.grid()
            else:
                widget.grid_remove()
        self.rows = {door.source: door for door in doors_for(self.version.get())}
        try:
            self.saved = self.editor.presets.loadwarps(self.route)
        except (OSError, sqlite3.Error) as error:
            self.saved = []
            self.selection_changed()
            self.status.set(f"Could not read this route's loadwarps. {error}")
            return False
        if catalog:
            terms = self.query.get().casefold().split()
            sources = [key for key, door in self.rows.items() if door.matches(terms)]
        else:
            sources = self.saved
        for source in sources:
            door = self.rows.get(source)
            if door:
                values = (door.origin, door.destination, door.entrance_name or door.kind, door.reference_label)
            else:
                other = next((d for version in MENUS if version != self.version.get()
                              for d in doors_for(version) if d.source == source), None)
                values = (other.origin if other else "", other.destination if other else "",
                          "Unavailable", other.reference_label if other else source)
            table.insert("", "end", iid=source, values=values)
        if selected and table.exists(selected):
            table.selection_set(selected)
            table.see(selected)
        self.selection_changed()
        return True

    def selection_changed(self, *_):
        selection = self.table.selection()
        door = self.rows.get(selection[0]) if selection else None
        catalog = self.scope.get() == "catalog"
        source = selection[0] if selection else None
        idle = self.cancel_event is None
        saved = source in self.saved and not catalog
        index = self.saved.index(source) if saved else -1
        editor = self.editor
        for button, enabled in ((editor.up_button, index > 0), (editor.down_button, 0 <= index < len(self.saved) - 1),
                                (editor.delete_button, saved), (editor.move_button, saved and len(editor.tables) > 1),
                                (editor.copy_button, saved and len(editor.tables) > 1),
                                (self.add_button, catalog and door and source not in self.saved)):
            button.state(["!disabled" if enabled and idle else "disabled"])
        editor.duplicate_button.state(["disabled"])
        if catalog:
            detail = f"{len(self.table.get_children())} entrances · Search by location, cell or reference"
        elif self.saved:
            detail = f"{len(self.saved)} saved entrances"
        else:
            detail = "Open Door catalog to add the first loadwarp to this route."
        if source and not door:
            detail = f"{source} is unavailable on Fallout 4 {self.version.get()}."
        if door:
            detail = f"{door.origin_detail or door.origin} → {door.destination_detail or door.destination}"
            if door.attached_scripts:
                detail += "  ·  Attached door script"
        self.detail.set(detail)
        supported = self.version.get() == "1.1.30.0"
        self.check_button.state(["!disabled"] if door and self.cancel_event is None else ["disabled"])
        self.watch_button.state(["!disabled"] if door and supported and self.cancel_event is None else ["disabled"])
        self.trigger_button.state(["!disabled"] if door and idle and not self.capturing_key else ["disabled"])

    def saved_selection(self):
        selection = self.table.selection()
        if selection and self.scope.get() == "route" and self.cancel_event is None:
            return selection[0] if selection[0] in self.saved else None
        return None

    def add_selected(self):
        selection = self.table.selection()
        if self.scope.get() != "catalog" or not selection or self.cancel_event is not None:
            return
        source = selection[0]
        try:
            self.editor.presets.add_loadwarp(self.route, source)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status.set(str(error))
            return
        self.scope.set("route")
        self.refresh(selected=source)

    def remove_selected(self):
        source = self.saved_selection()
        if source is None:
            return
        if messagebox.askyesno("Remove loadwarp", f"Remove {source} from {self.editor.route_names[self.route]}?",
                               parent=self.editor.root):
            self.editor.presets.remove_loadwarp(self.route, source)
            self.refresh()

    def check_entrance(self):
        selected = self.table.selection()
        if not selected or selected[0] not in self.rows or self.cancel_event is not None:
            return
        door = self.rows[selected[0]]
        try:
            game = self.game_factory()
            with game.session() as (process, base, build):
                if build.version != self.version.get():
                    raise ValueError(f"Fallout 4 {build.version} is running. Select its entrance list.")
                present = GameObservation(game, process, base, build).entrance_present(door)
            label = "is present in the running game" if present else "is absent from the running game's form table"
            self.status.set(f"{door.reference_label} ({door.origin} → {door.destination}) {label}.")
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))

    def watch(self, trigger=False):
        if self.capturing_key:
            return
        selected = self.table.selection()
        if self.cancel_event is not None or not selected or selected[0] not in self.rows or (not trigger and self.version.get() != "1.1.30.0"):
            return
        door = self.rows[selected[0]]
        version = self.version.get()
        binding = self.binding
        stop = self.cancel_event = Event()
        self.active_route = self.route
        self.selection_changed()
        self.check_button.state(["disabled"])
        self.watch_button.state(["disabled"])
        self.trigger_button.state(["disabled"])
        self.binding_box.configure(state="disabled")
        self.cancel_button.state(["!disabled"])
        self.build_box.configure(state="disabled")
        self.search.state(["disabled"])
        self.cells.set("")
        self.status.set("Connecting to Fallout 4…")
        factory, messages = self.game_factory, self.messages

        def run():
            try:
                game = factory()
                with game.session(write=trigger) as (process, base, build):
                    if build.version != version:
                        raise ValueError(f"Fallout 4 {build.version} is running. Select its doorway list.")
                    observer = GameObservation(game, process, base, build)
                    if trigger:
                        trigger_loadwarp(door, observer, GameKeyboard(process), binding, stop, messages.put,
                                         log_path=self.editor.presets.path.parent / "last-loadwarp.log")
                        return
                    trace = DoorTrace(door, observer.plugins())
                    messages.put(f"Watching {door.origin} → {door.destination} for two minutes.")
                    end = monotonic() + 120
                    last = None
                    while not stop.is_set() and monotonic() < end:
                        sample = observer.sample()
                        status = trace.observe(sample)
                        if status and status != last:
                            messages.put(status)
                            last = status
                        if trace.finished:
                            break
                        stop.wait(0.016)
                    if stop.is_set():
                        messages.put("Stopped watching.")
                    elif not trace.finished:
                        messages.put("The selected source and landing were not both observed.")
                    if trace.cells:
                        messages.put("Observed cells  " + " → ".join(f"{cell:08X}" for cell in trace.cells))
            except (OSError, ValueError) as exc:
                messages.put(str(exc))
            finally:
                messages.put(None)

        Thread(target=run, daemon=True).start()
        self.drain()

    def drain(self):
        try:
            while True:
                item = self.messages.get_nowait()
                if item is None:
                    self.poll = self.cancel_event = None
                    self.build_box.configure(state="readonly")
                    self.binding_box.configure(state="normal")
                    self.cancel_button.state(["disabled"])
                    self.search.state(["!disabled"])
                    if self.editor.kind.get() == "loadwarp":
                        self.selection_changed()
                    return
                if self.editor.kind.get() != "loadwarp" or self.route != self.active_route:
                    continue
                if item.startswith("Observed cells  "):
                    self.cells.set(item)
                else:
                    self.status.set(item)
        except Empty:
            self.poll = self.after(40, self.drain)

    def cancel(self):
        self.stop_key_capture()
        if self.cancel_event is not None:
            self.cancel_event.set()

    def on_destroy(self, event):
        if event.widget is self:
            if self.cancel_event is not None:
                self.cancel_event.set()
            if self.poll is not None:
                self.after_cancel(self.poll)
