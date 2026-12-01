# Disney Solitaire agent

The agent recognizes card ranks from labeled screenshot examples and plays legal matches. It supports Disney Solitaire in the Android Studio emulator through ADB and in Google Play Games on PC through the Windows game window. The script runs locally with Python, Pillow, and NumPy. Open a level manually before starting it.

## Set up on a second Windows computer

Install Git and Python 3.12, the version used to test this setup. In GitHub, copy the repository's HTTPS URL from **Code → HTTPS**. Run these commands from the folder where you want the local clone. https://docs.github.com/en/repositories/creating-and-managing-repositories/cloning-a-repository

```powershell
$repoUrl = Read-Host 'Paste your GitHub repository HTTPS URL'
git clone $repoUrl disney-solitaire-agent
Set-Location .\disney-solitaire-agent
py -3.12 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
```

After the initial clone, run `git pull --ff-only` from the repository folder to get updates.

## Android emulator

1. In Android Studio, install **Android SDK Platform-Tools** from **SDK Manager → SDK Tools**. Start a virtual phone with a Google Play system image from **Device Manager**, install Disney Solitaire through the Play Store, and open a level. https://developer.android.com/tools/releases/platform-tools · https://developer.android.com/studio/run/managing-avds
2. In **File → Settings → Tools → Emulator**, clear **Launch in the Running Devices tool window** if you need the emulator in a separate window. Restart the virtual device after changing the setting. https://developer.android.com/studio/run/emulator-launch-separate-window
3. The bundled profile, `solitaire-profile-visible-ranks`, uses a **2400 × 1080 landscape** Android screenshot. Use similar device settings and check the preview before sending a tap.

### Capture, preview, and play

Run from the repository folder. Set `$python` and `$agent` again if you open a new PowerShell window.

```powershell
$python = '.\.venv\Scripts\python.exe'
$agent = @('.\solitaire_agent.py', '--backend', 'adb', '--profile', 'solitaire-profile-visible-ranks')

& $python @agent capture --output screen.png
& $python @agent preview
Invoke-Item .\preview.png
```

In the preview, cyan boxes show recognized ranks, green marks the next playable card, and purple marks the calibrated draw spot. Check that the bottom rank and coordinates match your emulator.

```powershell
& $python @agent play --max-actions 1
& $python @agent play --draw --max-actions 1
& $python @agent play --draw
```

The first command tests one board move. The second allows one board move or draw. The third continues through ordinary plays and draws. Press **Ctrl+C** to stop. If the game is slow to settle after a tap, use `play --draw --settle 1.5`.

### Draws, rank examples, and pauses

```powershell
# Calibrate the invisible draw pile if its tap spot has moved.
& $python @agent calibrate-hidden-draw

# Draw once after checking that the board has no playable card.
& $python @agent play --draw-once

# Add an example of a clear rank from the live board.
& $python @agent learn

# Inspect or learn from the exact screenshot that caused a pause.
& $python @agent preview --screen play-unverified.png
& $python @agent learn --screen play-unverified.png
```

In `calibrate-hidden-draw`, box the point you normally tap to draw and press **Enter**. In `learn`, box the full large rank with a small margin and leave out the small rank and suit. Press **Enter**, type the rank, press **Enter** again, then **Esc** to finish. Use a clear card when older ranks overlap the bottom card.

Automatic drawing pauses when the bot detects an unread face-up rank or lacks a sample for a rank that could play on the bottom card. If a tap goes unverified, check what the game did before repeating it. `play-unverified.png` contains the frame that triggered the pause.

### ADB and layout troubleshooting

For the default Android Studio SDK location, this lists connected devices.

```powershell
$adb = Join-Path $env:LOCALAPPDATA 'Android\Sdk\platform-tools\adb.exe'
& $adb devices
```

For a custom SDK location or multiple running emulators, add the corresponding option to `$agent` before running the command. Replace the path or serial with the one for your setup.

```powershell
# Custom SDK path
$agent += @('--adb', 'C:\path\to\platform-tools\adb.exe')

# Select one emulator from the devices list
$agent += @('--serial', 'emulator-5554')
```

If the bundled profile does not line up with your device, copy it once and recalibrate the copy.

```powershell
Copy-Item -LiteralPath .\solitaire-profile-visible-ranks -Destination .\solitaire-profile-home -Recurse
$agent = @('.\solitaire_agent.py', '--backend', 'adb', '--profile', 'solitaire-profile-home')
& $python @agent calibrate
& $python @agent calibrate-hidden-draw
& $python @agent preview
```

For the copied color profile, box the full playing field and the **large** bottom rank when asked for the bottom-card area. Press **Esc** at the optional visible draw-pile patch if the pile is invisible. `calibrate` replaces the layout, including the old suit position. For suit-based verification of a same-rank draw, add `active_suit` to the copied `layout.json` as `[left, top, right, bottom]` around the bottom card's small suit symbol in the raw `screen.png` coordinates. Add new `learn` examples if the ranks render at a different size.

## Set up on Windows

Launch Disney Solitaire in Google Play Games on PC and open a normal level with the playing field and bottom card visible. Keep the game in windowed mode and fit the entire window on screen. Open PowerShell in the folder containing `solitaire_agent.py`. If you already have a `.venv` with the dependencies installed, skip setup and go straight to `capture`.

```powershell
py -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
```

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python .\solitaire_agent.py capture
& $python .\solitaire_agent.py calibrate
& $python .\solitaire_agent.py learn
& $python .\solitaire_agent.py preview
```

Each command gives you up to 10 seconds to click back into the game window. Start with `capture` and open `screen.png` to check that it shows the game. Close the image viewer or move it aside before the next command.

1. In **calibrate**, draw a box around the playing field, then around the rank and suit in the top-left of the face-up card at the bottom. For the optional draw pile, select a small, distinctive patch on the face-down pile. Pick a patch inside the pile’s tappable area, away from its changing counter. Press **Enter** to accept each box or **Esc** to skip the draw pile.
2. In **learn**, box a face-up card’s printed rank with a little white margin. Include both digits for `10` and leave the suit outside the selection. Press **Enter**, type its rank, and repeat. Include the face-up bottom card and the exposed cards on the board. Press **Esc** to finish. As new ranks appear, rerun `learn` to add examples. Try another example if a rank looks different on a red card, the bottom card, or a later level.
3. In **preview**, inspect `preview.png`. Cyan boxes show recognized ranks. Green identifies the next card the agent would tap. Check that the bottom rank and the board labels match the screenshot before enabling taps.

If the game window has a different title, copy the title from its title bar or taskbar and pass it before the subcommand:

```powershell
& $python .\solitaire_agent.py --window-title 'Actual game window title' capture
```

### Play on Windows

Try one move first, then start the normal loop:

```powershell
& $python .\solitaire_agent.py play --max-actions 1
& $python .\solitaire_agent.py play
```

On a normal board, the agent plays a card one rank above or below the face-up bottom card. Aces match either kings or twos. When two moves are possible, it prefers the one that gives more immediate follow-up moves among the cards it can see. If the game is still animating when the agent pauses, try `play --settle 1.5`.

To allow ordinary draws, calibrate the draw pile. The agent draws when it has examples for the ranks that could match the current bottom card and finds no playable card. `preview` lists missing ranks and reports whether it recognizes the draw pile.

```powershell
& $python .\solitaire_agent.py play --draw
```

The agent limits its actions to ordinary board cards and the recognized draw pile. Handle wilds, boosters, restocks, pop-ups, and changes of level manually. The Windows agent takes control of the mouse during play and stops if you switch away from the game. You can also press **Ctrl+C** in PowerShell.

Windows layout and rank samples are stored in `solitaire-profile-windows` when you run from this folder. Keep the game window at the same size after calibration. If a level uses a different layout, rerun `calibrate` and check `preview` again. Use `preview --screen screen.png` to check a saved screenshot from the same setup.

Game rules from SuperPlay. https://superplay.helpshift.com/hc/en/6-disney-solitaire/faq/84-how-to-play-disney-solitaire/
