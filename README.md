# Fallout 4 Punchwarp Editor

A Windows desktop tool for reading and changing the destination of an armed punchwarp or coverslide in Fallout 4. Each route has separate lists of named punchwarp and coverslide destinations.

## Supported Fallout 4 builds

| PC game version | Punchwarps | Coverslides |
| --- | --- | --- |
| 1.1.30.0 | Supported | Unverified |
| 1.7.9.0 | Supported | Supported |

## Use the editor

1. Install 64-bit Python 3.10 or newer for Windows with Tcl/Tk. The editor uses the Python standard library.
2. Download or clone this repository. Open **Punchwarp Editor.pyw**, or run `python "Punchwarp Editor.pyw"` from that folder.
3. Start a supported Fallout 4 build and arm the move in game. Choose **Punchwarp** or **Coverslide** in the editor.
4. Choose a route tab. Use **Read from game** to capture the current destination, or enter X, Y, and Z manually. Enter a name and choose **Save preset** to keep it.
5. To redirect the armed move, choose **Apply XYZ** or select a preset and choose **Apply selected preset**. Trigger the move in game as usual.

The **Routes** menu creates and renames routes. You can reorder the route tabs and presets, duplicate a preset within its route, and copy or move it to another route. Presets are stored locally in `%LOCALAPPDATA%\Fallout 4 Save Editor\punchwarp-presets.sqlite3`.

On 1.7.9, applying a coverslide destination moves the cover and peek positions together, preserving the offset from the armed setup.

## Run the tests

From the repository directory on Windows, run `python -B -m unittest -v test_punchwarp`. The tests use temporary preset databases and local memory buffers and can run with Fallout 4 closed.
