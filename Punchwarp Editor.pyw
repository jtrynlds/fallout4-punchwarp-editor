"""Read and edit punchwarp and coverslide destinations by route."""
import sqlite3
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from punchwarp import AXES, COVERSLIDE, DESTINATION_TYPES, GENERAL_ROUTE, Fallout4, Presets, coordinates


def display_xyz(xyz):
    return tuple(format(value, ".9g") for value in xyz)


class PunchwarpEditor:
    def __init__(self, root, presets=None, game=Fallout4):
        self.root = root
        self.presets = presets if presets is not None else Presets()
        self.game = game
        self.rows = {}
        self.route = None
        self.route_names = {}
        self.tables = {}
        self.fields = [tk.StringVar(root) for _ in AXES]
        self.name = tk.StringVar(root)
        self.status = tk.StringVar(root)
        self.kind = tk.StringVar(root, self.presets.kind)
        self.setup_hint = tk.StringVar(root, f"Set up a {self.kind.get()} in game before applying.")

        root.title("Fallout 4 Punchwarp and Coverslide Editor")
        root.geometry("660x525")
        root.minsize(560, 455)
        body = ttk.Frame(root, padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(3, weight=1)

        modes = ttk.Frame(body)
        modes.grid(row=0, column=0, sticky="w", pady=(0, 10))
        self.mode_buttons = {}
        for kind in DESTINATION_TYPES:
            button = ttk.Radiobutton(modes, text=kind.capitalize(), value=kind,
                                     variable=self.kind, command=self.change_kind)
            button.pack(side="left", padx=(0, 12))
            self.mode_buttons[kind] = button
        ttk.Label(modes, textvariable=self.setup_hint).pack(side="left")
        coords = ttk.LabelFrame(body, text=f"{self.presets.kind.capitalize()} destination", padding=10)
        self.coordinate_frame = coords
        coords.grid(row=1, column=0, sticky="ew")
        for col, (axis, field) in enumerate(zip(AXES, self.fields)):
            coords.columnconfigure(col, weight=1, uniform="axes")
            ttk.Label(coords, text=axis).grid(row=0, column=col, sticky="w", padx=3)
            ttk.Entry(coords, textvariable=field, width=15).grid(row=1, column=col, sticky="ew", padx=3)
        actions = ttk.Frame(coords)
        actions.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Button(actions, text="Read from game", command=self.read_game).pack(side="left", padx=3)
        ttk.Button(actions, text="Apply XYZ", command=self.apply_fields).pack(side="left", padx=3)

        naming = ttk.Frame(body)
        naming.grid(row=2, column=0, sticky="ew", pady=12)
        naming.columnconfigure(1, weight=1)
        ttk.Label(naming, text="Preset name").grid(row=0, column=0, padx=(0, 8))
        ttk.Entry(naming, textvariable=self.name).grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self.save_button = ttk.Button(naming, text="Save preset", command=self.save_preset)
        self.save_button.grid(row=0, column=2)
        self.name.trace_add("write", self.update_save_label)

        self.tabs = ttk.Notebook(body)
        self.tabs.grid(row=3, column=0, sticky="nsew")
        self.tabs.enable_traversal()
        self.tabs.bind("<<NotebookTabChanged>>", self.tab_changed)

        ordering = ttk.Frame(body)
        ordering.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        self.up_button = ttk.Button(ordering, text="Preset up", command=lambda: self.shift_preset(-1))
        self.down_button = ttk.Button(ordering, text="Preset down", command=lambda: self.shift_preset(1))
        self.up_button.pack(side="left")
        self.down_button.pack(side="left")
        routes_button = ttk.Menubutton(ordering, text="Routes")
        routes_button.pack(side="right")
        self.route_menu = tk.Menu(routes_button, tearoff=False)
        routes_button.configure(menu=self.route_menu)
        self.left_button = ttk.Button(ordering, text="Route left", command=lambda: self.shift_route(-1))
        self.right_button = ttk.Button(ordering, text="Route right", command=lambda: self.shift_route(1))
        self.right_button.pack(side="right", padx=(0, 6))
        self.left_button.pack(side="right")
        self.left_button.state(["disabled"])
        self.right_button.state(["disabled"])
        buttons = ttk.Frame(body)
        buttons.grid(row=5, column=0, sticky="ew", pady=(6, 0))
        self.apply_button = ttk.Button(buttons, text="Apply selected preset", command=self.apply_selected)
        self.apply_button.pack(side="left")
        self.duplicate_button = ttk.Button(buttons, text="Duplicate…", command=self.copy_preset)
        self.duplicate_button.pack(side="left", padx=(6, 0))
        self.copy_button = ttk.Menubutton(buttons, text="Copy to route")
        self.copy_button.pack(side="left", padx=(6, 0))
        self.copy_menu = tk.Menu(self.copy_button, tearoff=False)
        self.copy_button.configure(menu=self.copy_menu)
        self.move_button = ttk.Menubutton(buttons, text="Move to route")
        self.move_button.pack(side="left", padx=6)
        self.move_menu = tk.Menu(self.move_button, tearoff=False)
        self.move_button.configure(menu=self.move_menu)
        self.delete_button = ttk.Button(buttons, text="Delete preset", command=self.delete_preset)
        self.delete_button.pack(side="left")
        ttk.Label(body, textvariable=self.status, wraplength=500).grid(row=6, column=0, sticky="w", pady=(9, 0))
        self.select_preset()
        if self.refresh_routes(GENERAL_ROUTE):
            self.read_game()

    def change_kind(self):
        kind = self.kind.get()
        if kind == self.presets.kind:
            return
        self.presets = Presets(self.presets.path, kind)
        self.setup_hint.set(f"Set up a {kind} in game before applying.")
        self.coordinate_frame.configure(text=f"{kind.capitalize()} destination")
        self.name.set("")
        for field in self.fields:
            field.set("")
        if self.route is not None and self.refresh():
            self.read_game()

    def add_tab(self, route, name):
        table = ttk.Frame(self.tabs)
        self.tabs.add(table, text=name)
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        listing = ttk.Treeview(table, columns=("Name", *AXES), show="headings",
                               selectmode="browse", height=7)
        for column in listing["columns"]:
            anchor = "w" if column == "Name" else "e"
            listing.heading(column, text=column, anchor=anchor)
            listing.column(column, anchor=anchor, width=200 if column == "Name" else 110, minwidth=65)
        listing.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=listing.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        listing.configure(yscrollcommand=scrollbar.set)
        listing.bind("<<TreeviewSelect>>", self.select_preset)
        self.tables[route] = listing

    def refresh_routes(self, active):
        try:
            routes = self.presets.routes()
        except (OSError, sqlite3.Error) as error:
            self.status.set(str(error))
            return False
        for route, listing in list(self.tables.items()):
            if route not in routes:
                listing.master.destroy()
                del self.tables[route]
        self.route_names = routes
        for index, (route, name) in enumerate(routes.items()):
            if route in self.tables:
                self.tabs.tab(self.tables[route].master, text=name)
            else:
                self.add_tab(route, name)
            page = self.tables[route].master
            if self.tabs.index(page) != index:
                self.tabs.insert(index, page)
        if active == self.route and active in routes:
            self.update_route_controls()
            return True
        return self.open_route(active if active in routes else GENERAL_ROUTE)

    def open_route(self, route, selected=None):
        self.tabs.select(self.tables[route].master)
        return self.tab_changed(selected=selected)

    def tab_changed(self, _event=None, *, selected=None):
        page = self.tabs.select()
        if not page:
            return False
        route = next(key for key, listing in self.tables.items() if str(listing.master) == page)
        if self.route == route and selected is None:
            return True
        self.route = route
        self.listing = self.tables[route]
        self.rows = {}
        self.name.set("")
        self.status.set("")
        self.update_route_controls()
        return self.refresh(selected)

    def update_route_controls(self):
        route = self.route
        index = self.tabs.index(self.tables[route].master)
        self.left_button.state(["!disabled" if index > 0 else "disabled"])
        self.right_button.state(["!disabled" if index + 1 < len(self.route_names) else "disabled"])
        self.route_menu.delete(0, "end")
        self.route_menu.add_command(label="New route…", command=self.edit_route)
        self.route_menu.add_command(label="Rename route…", command=lambda: self.edit_route(rename=True))
        self.route_menu.add_command(label="Delete empty route", command=self.delete_route,
                                    state="disabled" if route == GENERAL_ROUTE else "normal")
        self.route_menu.add_separator()
        self.move_menu.delete(0, "end")
        self.copy_menu.delete(0, "end")
        for key, name in self.route_names.items():
            self.route_menu.add_command(label=name, command=lambda key=key: self.open_route(key))
            if key != route:
                self.move_menu.add_command(label=name, command=lambda key=key: self.move_preset(key))
                self.copy_menu.add_command(label=name, command=lambda key=key: self.copy_preset(key))

    def shift_route(self, step):
        try:
            self.presets.reorder(self.route, step)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status.set(str(error))
            return
        self.refresh_routes(self.route)

    def shift_preset(self, step):
        preset = self.selected()
        if preset:
            name, _ = preset
            try:
                self.presets.reorder(self.route, step, preset=name)
            except (OSError, ValueError, sqlite3.Error) as error:
                self.status.set(str(error))
                return
            self.refresh(name.casefold(), keep_fields=True)

    def edit_route(self, rename=False):
        title = "Rename route" if rename else "New route"
        name = simpledialog.askstring(title, "Route name", parent=self.root,
                                      initialvalue=self.route_names[self.route] if rename else "")
        if name is None:
            return
        try:
            route = self.presets.save_route(name, self.route if rename else None)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status.set(str(error))
            return
        self.refresh_routes(route)

    def delete_route(self):
        try:
            self.presets.delete_route(self.route)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status.set(str(error))
            return
        self.refresh_routes(GENERAL_ROUTE)

    def move_preset(self, destination):
        preset = self.selected()
        if preset is None:
            return
        name, _ = preset
        try:
            self.presets.move(name, self.route, destination)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status.set(str(error))
            return
        if self.open_route(destination, name.casefold()):
            self.status.set(f"Moved “{name}” to {self.route_names[destination]}.")

    def copy_preset(self, destination=None):
        preset = self.selected()
        if preset is None:
            return
        source = self.route
        destination = source if destination is None else destination
        name, _ = preset
        try:
            used = {label.casefold() for label, _ in self.presets.all(destination)}
            suggestion = name
            number = 1
            while suggestion.casefold() in used:
                suffix = "copy" if number == 1 else f"copy {number}"
                suggestion = f"{name} ({suffix})"
                number += 1
            new_name = simpledialog.askstring("Duplicate preset" if source == destination else "Copy preset",
                                              f"Preset name in {self.route_names[destination]}",
                                              initialvalue=suggestion, parent=self.root)
            if new_name is None:
                return
            new_name = new_name.strip()
            self.presets.duplicate(name, new_name, source, destination=destination)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status.set(str(error))
            return
        if self.open_route(destination, new_name.casefold()):
            self.status.set(f"Copied “{name}” to “{new_name}” in {self.route_names[destination]}.")

    def update_save_label(self, *_):
        key = self.name.get().strip().casefold()
        self.save_button.configure(text="Update preset" if key in self.rows else "Save preset")

    def refresh(self, selected=None, *, keep_fields=False):
        try:
            rows = self.presets.all(self.route)
        except (OSError, sqlite3.Error) as error:
            self.rows = {}
            self.listing.delete(*self.listing.get_children())
            self.select_preset()
            self.update_save_label()
            self.status.set(f"Could not read presets. {error}")
            return False
        self.rows = {name.casefold(): (name, xyz) for name, xyz in rows}
        for key in self.listing.get_children():
            if key not in self.rows:
                self.listing.delete(key)
        for key, (name, xyz) in self.rows.items():
            values = (name, *display_xyz(xyz))
            if self.listing.exists(key):
                self.listing.item(key, values=values)
            else:
                self.listing.insert("", "end", iid=key, values=values)
        self.listing.set_children("", *self.rows)
        selection = self.listing.selection()
        if selected in self.rows:
            if selection != (selected,):
                self.listing.selection_set(selected)
            self.listing.see(selected)
        elif selection:
            self.listing.selection_remove(*selection)
        self.select_preset(keep_fields=keep_fields)
        self.update_save_label()
        return True

    def set_fields(self, xyz):
        for field, text in zip(self.fields, display_xyz(xyz)):
            field.set(text)

    def selected(self):
        if self.route is None:
            return None
        selection = self.listing.selection()
        return self.rows.get(selection[0]) if selection else None

    def select_preset(self, _event=None, *, keep_fields=False):
        preset = self.selected()
        for button in (self.apply_button, self.delete_button, self.duplicate_button):
            button.state(["!disabled" if preset else "disabled"])
        for button in (self.move_button, self.copy_button):
            button.state(["!disabled" if preset and len(self.tables) > 1 else "disabled"])
        index = self.listing.index(preset[0].casefold()) if preset else -1
        self.up_button.state(["!disabled" if index > 0 else "disabled"])
        self.down_button.state(["!disabled" if 0 <= index < len(self.rows) - 1 else "disabled"])
        if preset and not keep_fields:
            name, xyz = preset
            self.name.set(name)
            self.set_fields(xyz)

    def read_game(self):
        try:
            game = self.game()
            kind = self.presets.kind
            xyz = game.read(kind)
            if xyz is None:
                self.status.set(f"No stored {kind} destination in {game.display_name}. Set up a {kind} to read its coordinates.")
                return
            self.set_fields(xyz)
            self.status.set(f"Read the current {kind} coordinates from {game.display_name}.")
        except (OSError, ValueError) as error:
            self.status.set(str(error))

    def apply(self, values, name=None):
        try:
            game = self.game()
            kind = self.presets.kind
            xyz = game.apply(coordinates(values, kind), kind)
            self.set_fields(xyz)
            if name is not None:
                self.name.set(name)
            label = f"preset “{name}”" if name else "coordinates"
            if kind == COVERSLIDE:
                self.status.set(f"Applied {label} in {game.display_name}. Verified the cover and peek positions.")
            else:
                self.status.set(f"Applied {label} to the {kind} destination in {game.display_name} and verified all three values.")
        except (OSError, ValueError) as error:
            self.status.set(str(error))

    def apply_fields(self):
        self.apply([field.get() for field in self.fields])

    def apply_selected(self):
        preset = self.selected()
        if preset:
            name, xyz = preset
            self.apply(xyz, name)

    def save_preset(self):
        if self.route is None:
            return
        name = self.name.get().strip()
        try:
            self.presets.save(name, [field.get() for field in self.fields], self.route)
        except (OSError, ValueError, sqlite3.Error) as error:
            self.status.set(str(error))
            return
        if self.refresh(name.casefold()):
            self.status.set(f"Saved preset “{name}”.")

    def delete_preset(self):
        preset = self.selected()
        if not preset:
            return
        name, _ = preset
        if not messagebox.askyesno("Delete preset", f"Delete “{name}”?", parent=self.root):
            return
        try:
            self.presets.delete(name, self.route)
        except (OSError, sqlite3.Error) as error:
            self.status.set(str(error))
            return
        self.name.set("")
        if self.refresh():
            self.status.set(f"Deleted preset “{name}”.")


if __name__ == "__main__":
    window = tk.Tk()
    PunchwarpEditor(window)
    window.mainloop()
