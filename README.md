# Fallout 4 Punchwarp Editor

A Windows desktop tool for reading and changing the destination of an armed punchwarp or coverslide in Fallout 4. Each route has separate lists of named punchwarp and coverslide destinations.

## Download for Windows

Download **Fallout4-Punchwarp-Editor-Windows-x64.exe** and open it. The executable includes Python and the route presets. [Download the latest Windows executable](https://github.com/jtrynlds/fallout4-punchwarp-editor/releases/latest/download/Fallout4-Punchwarp-Editor-Windows-x64.exe)

## Supported Fallout 4 builds

| PC game version | Punchwarps | Coverslides |
| --- | --- | --- |
| 1.1.30.0 | Supported | Supported |
| 1.7.9.0 | Supported | Supported |

Both the 1.1.30-only coverslide setup and the setup shared with 1.7.9 were tested in game.

## Use the editor

1. Start a supported Fallout 4 build and arm the move in game. Choose **Punchwarp** or **Coverslide** in the editor.
2. Choose a route tab. Use **Read from game** to capture the current destination, or enter X, Y, and Z manually. Enter a **Setup location**, a **Destination**, or both, then choose **Save preset**. Any field you leave blank stays blank.
3. To redirect the armed move, choose **Apply XYZ** or select a preset and choose **Apply selected preset**. Trigger the move in game as usual.

The **Routes** menu creates and renames routes. You can reorder the route tabs and presets, duplicate a preset within its route, and copy or move it to another route. Presets are stored locally in `%LOCALAPPDATA%\Fallout 4 Save Editor\punchwarp-presets.sqlite3`.

Select a row to edit its labels or XYZ, then choose **Update preset**. **New preset** starts another entry using the displayed coordinates. Older labels such as `Diamond City (Switchboard)` and `Diamond City → Switchboard` become setup **Diamond City** and destination **Switchboard**.

When you switch from Microsoft Store Python to the executable, the editor also checks the Store Python preset folder. If the standard library file is absent, it opens the most recently edited Store Python library.

A new library opens with the bundled route presets. In an existing library, choose **Routes → Add bundled presets** to add missing destinations. Your edited coordinates and ordering take precedence when names match.

Applying a coverslide destination moves the cover and peek positions together, preserving the offset from the armed setup.

## Run or build from source

Install 64-bit Python 3.10 or newer for Windows with Tcl/Tk. In the repository directory, run `python "Punchwarp Editor.pyw"`.

To build the single-file executable on Windows, install PyInstaller in a build environment and run these commands. The output appears in `dist`.

```powershell
python -m pip install pyinstaller==6.22.3
python -m PyInstaller --onefile --windowed --noupx --name Fallout4-Punchwarp-Editor-Windows-x64 --add-data "route-presets.json:." "Punchwarp Editor.pyw"
```

## Run the tests

From the repository directory on Windows, run `python -B -m unittest -v test_punchwarp`. The tests use temporary preset databases and local memory buffers and can run with Fallout 4 closed.
