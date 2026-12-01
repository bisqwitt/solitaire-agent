# Disney Solitaire agent

The agent recognizes card ranks from examples you label and plays legal matches. On Windows, it captures the Disney Solitaire game window and uses the mouse to click. It runs locally with Python, Pillow, and NumPy and makes zero AI calls. It plays the level you open and pauses when it runs out of verified actions.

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

## Play

Try one move first, then start the normal loop:

```powershell
& $python .\solitaire_agent.py play --max-actions 1
& $python .\solitaire_agent.py play
```

On a normal board, the agent plays a card one rank above or below the face-up bottom card. Aces match either kings or twos. When two moves are possible, it prefers the one that gives more immediate follow-up moves among the cards it can see. If the game is still animating when the agent pauses, try `play --settle 1.5`.

To allow ordinary draws, calibrate the draw pile and collect at least one example of every rank. `preview` lists the ranks you’re missing and reports whether it recognizes the draw pile. Then run:

```powershell
& $python .\solitaire_agent.py play --draw
```

The agent limits its actions to ordinary board cards and the recognized draw pile. Handle wilds, boosters, restocks, pop-ups, and changes of level manually. The Windows agent takes control of the mouse during play and stops if you switch away from the game. You can also press **Ctrl+C** in PowerShell.

Windows layout and rank samples are stored in `solitaire-profile-windows` when you run from this folder. Keep the game window at the same size after calibration. If a level uses a different layout, rerun `calibrate` and check `preview` again. Use `preview --screen screen.png` to check a saved screenshot from the same setup.

## Android emulator

To use the original Android connection and its `solitaire-profile`, add `--backend adb` before the command. Pass `--adb` if the Android SDK is in a custom location.

```powershell
& $python .\solitaire_agent.py --backend adb preview
```

Game rules from SuperPlay. https://superplay.helpshift.com/hc/en/6-disney-solitaire/faq/84-how-to-play-disney-solitaire/
