# Fallout 4 Warp Editor

A Windows desktop tool for practicing punchwarps, coverslides and loadwarps in Fallout 4. Choose a route to arm a coordinate preset or quickload through a saved door or loading zone.

## Download for Windows

Download **Fallout4-Punchwarp-Editor-Windows-x64.exe** and open it. The executable includes Python and the route presets. [Download the latest Windows executable](https://github.com/jtrynlds/fallout4-punchwarp-editor/releases/latest/download/Fallout4-Punchwarp-Editor-Windows-x64.exe)

## Supported Fallout 4 builds

| PC game version | Arm punchwarp | Arm coverslide (aim down sights) | Trigger loadwarp |
| --- | --- | --- | --- |
| 1.1.30.0 | Tested in game | Tested in game | Tested in game |
| 1.7.9.0 | Tested in game | Tested in game | Tested in game |

## Use the editor

1. Load a character in a supported Fallout 4 build. Choose **Punchwarp** or **Coverslide** in the editor.
2. Choose a route tab. Use **Read from game** to capture the current destination, or enter X, Y, and Z manually. Enter a **Setup location**, a **Destination**, or both, then choose **Save preset**. Any field you leave blank stays blank.
3. To use a coverslide preset, release aim, pause the game, select the preset and click **Arm coverslide**. Resume and aim down sights to slide. You can arm another preset after releasing aim.
4. To use a punchwarp preset, select it and click **Arm punchwarp** to apply its XYZ and the displayed delay. Trigger it with a reachable melee VATS attack.

Both move indicators are visible on either tab and refresh every half second. Green means **Armed**, red means **Disarmed**, and gray means **Unknown**. The editor checks again automatically when the game restarts. Each **Disarm** button is enabled only while its own move is confirmed armed.

To cancel a coverslide, pause and click **Disarm coverslide** on the **Coverslide** tab. You can use it without selecting a preset. It preserves the stored coordinates. On 1.1.30 it also recognizes and cancels the legacy setup triggered by holding an aimable weapon in first person.

**Arm coverslide** sets both the cover and peek positions to the preset when starting from idle. If a coverslide is already armed in the aim-down-sights state, the editor keeps the offset between the two points as it moves them. Destinations use coordinates in your current worldspace or interior.

### Loadwarp entrances

**Any% Beginner** includes four loadwarps and **Any% Negative Stacking** includes five. Both routes start with the main Diamond City loading zone. If you already have a preset library, choose **Routes → Add bundled presets** to import missing entrances.

Select **Loadwarp** and choose a route tab. Open **Door catalog**, search by location, cell name or placed reference ID, select an entrance and click **Add to route**. The saved entrance appears in that route's **Route list**. Use **Preset up** or **Preset down** to put the entrances in run order. You can copy or move an entrance between routes, or remove it from one route. The lists persist across editor restarts. Entrances unavailable on the selected game build stay in the list.

Each row represents one direction of travel. For example, `00114670` enters Goodneighbor through the main gate and `0012F822` enters Diamond City through the automatic loading zone. The catalog includes 948 linked entrances on 1.1.30 and 1,184 across the base game and official DLC on 1.7.9. Search for `scripted` to find doors with scripts attached to the placed reference or its base object. Quest aliases and nearby trigger volumes can also have scripts.

On **1.1.30** or **1.7.9**, select an entrance. Click the button beside **Quickload key**, then press and release the key you use to quickload in Fallout 4. The editor remembers it across routes and restarts. Click **Trigger loadwarp**, switch back to Fallout 4 and resume gameplay. The editor waits up to a minute for the game to be in focus with the menus closed before sending the key. If you pause again after the quickload, door activation waits for gameplay to resume. **Stop waiting** cancels a pending operation. Quickloading discards unsaved progress. The source cell can stay unloaded. The editor checks the arrival cell and position.

Diamond City has two distinct entrances from the Commonwealth. **Main loading zone** (`0012F822`) is the walk-in entrance. **Upper Stands elevator** (`000C447C`) activates a scripted elevator between floors 1 and 4. The catalog and route lists show these names so you can select the intended arrival.

The Goodneighbor main gate and the main Diamond City loading zone were tested on both builds. The editor detects a loading screen or a player cell unloading and waits for stable gameplay to return. On 1.7.9 it can also recognize a same-cell quickload when the game clock rewinds and starts advancing again after the request. If the editor cannot verify the reload, it stops before activating the door.

For troubleshooting, `last-loadwarp.log` beside the preset database records the latest trigger attempt, including the build, entrance reference, reload evidence, activation and arrival when observed. If Fallout 4 exits during observation, the editor reports its Windows exit code and the last step it reached.

One scripted test case is the Commonwealth entrance to the Covenant sewer, `000731A9`. Its placed `defaultRefOnActivate` script specifies prerequisite stage 210 and target stage 308 of `MS17`. This quest-stage change still needs an in-game comparison from an eligible quicksave.

**Check entrance in game** looks up the selected source in the running character's form table. It works from the character's current cell, including while paused. DLC references use the running game's plugin order. A positive result confirms that the game has the reference in memory. Whether it will activate from that location is a separate test.

On 1.1.30, choose **Watch transition** before performing a door loadwarp in game. The editor records the cells it observes and checks the stock pending door reference, its queued landing point and the actual arrival. It can also observe ordinary door travel. The monitor reports the evidence it sees in the player state. An arrival alone cannot establish which scripts ran.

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

From the repository directory on Windows, run `python -B -m unittest discover -v`. The tests use temporary preset databases and local memory buffers and can run with Fallout 4 closed.
