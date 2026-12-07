# Fallout 4 Warp Editor

A Windows desktop tool for reading and changing punchwarp and coverslide destinations in Fallout 4. Each route has separate lists of named presets. You can arm a coverslide or rearm a punchwarp directly from its list.

## Download for Windows

Download **Fallout4-Punchwarp-Editor-Windows-x64.exe** and open it. The executable includes Python and the route presets. [Download the latest Windows executable](https://github.com/jtrynlds/fallout4-punchwarp-editor/releases/latest/download/Fallout4-Punchwarp-Editor-Windows-x64.exe)

## Supported Fallout 4 builds

| PC game version | Arm punchwarp | Arm coverslide (aim down sights) |
| --- | --- | --- |
| 1.1.30.0 | Tested in game | Tested in game |
| 1.7.9.0 | Tested in game | Tested in game |

## Use the editor

1. Load a character in a supported Fallout 4 build. Choose **Punchwarp** or **Coverslide** in the editor.
2. Choose a route tab. Use **Read from game** to capture the current destination, or enter X, Y, and Z manually. Enter a **Setup location**, a **Destination**, or both, then choose **Save preset**. Any field you leave blank stays blank.
3. To use a coverslide preset, release aim, pause the game, select the preset and click **Arm coverslide**. Resume and aim down sights to slide. You can arm another preset after releasing aim.
4. To use a punchwarp preset, select it and click **Arm punchwarp** to apply its XYZ and the displayed delay. Trigger it with a reachable melee VATS attack.

Both move indicators are visible on either tab and refresh every half second. Green means **Armed**, red means **Disarmed**, and gray means **Unknown**. The editor checks again automatically when the game restarts. Each **Disarm** button is enabled only while its own move is confirmed armed.

To cancel a coverslide, pause and click **Disarm coverslide** on the **Coverslide** tab. You can use it without selecting a preset. It preserves the stored coordinates. On 1.1.30 it also recognizes and cancels the legacy setup triggered by holding an aimable weapon in first person.

**Arm coverslide** sets both the cover and peek positions to the preset when starting from idle. If a coverslide is already armed in the aim-down-sights state, the editor keeps the offset between the two points as it moves them. Destinations use coordinates in your current worldspace or interior.

### Rearm a consumed punchwarp

After a melee VATS attempt that creates a path, leave VATS and pause the game. Select a preset in the **Punchwarp** list, enter a **Trigger-to-warp delay (ms)** and click **Arm punchwarp**. Return to the game and commit a reachable melee VATS attack to warp to the preset's XYZ in your current worldspace or interior. You can use another preset after the attack finishes.

The delay sets how much pathfinding time remains when you commit the attack. It accepts 0–1,500 ms, defaults to 750 ms, and remembers your last successfully armed value across routes and editor restarts. The editor reads the game's `fVATSPathGenTimeMax:VATS` setting and adjusts the elapsed time on the current setup. Physical keypress-to-landing time also includes the game's input and frame timing.

A fresh session can have no retained path. If the editor reports this, make a blocked melee VATS attempt in game, leave VATS, and retry. The editor checks that Fallout 4 owns an idle pathfinding request, writes and verifies the three coordinates, then sets the observed punchwarp flag. Fallout 4 performs the movement when you trigger the attack.

To cancel a pending warp, pause outside VATS and click **Disarm punchwarp** in the **Punchwarp** list. You can do this without selecting a preset. The editor clears the active flag and stored destination and preserves the retained path for your next **Arm punchwarp**.

The **Routes** menu creates and renames routes. You can reorder the route tabs and presets, duplicate a preset within its route, and copy or move it to another route. Presets are stored locally in `%LOCALAPPDATA%\Fallout 4 Save Editor\punchwarp-presets.sqlite3`.

Select a row to edit its labels or XYZ, then choose **Update preset**. **New preset** starts another entry using the displayed coordinates. Older labels such as `Diamond City (Switchboard)` and `Diamond City → Switchboard` become setup **Diamond City** and destination **Switchboard**.

When you switch from Microsoft Store Python to the executable, the editor also checks the Store Python preset folder. If the standard library file is absent, it opens the most recently edited Store Python library.

A new library opens with the bundled route presets. In an existing library, choose **Routes → Add bundled presets** to add missing destinations. Your edited coordinates and ordering take precedence when names match.

## Run or build from source

Install 64-bit Python 3.10 or newer for Windows with Tcl/Tk. In the repository directory, run `python "Punchwarp Editor.pyw"`.

To build the single-file executable on Windows, install PyInstaller in a build environment and run these commands. The output appears in `dist`.

```powershell
python -m pip install pyinstaller==6.22.3
python -m PyInstaller --noconfirm Fallout4-Punchwarp-Editor-Windows-x64.spec
```

## Run the tests

From the repository directory on Windows, run `python -B -m unittest -v test_punchwarp`. The tests use temporary preset databases and local memory buffers and can run with Fallout 4 closed.
