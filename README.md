# Copper Launcher

Copper Launcher is a native Ubuntu desktop app that checks the machine, then starts a lineup of programs one at a time. If something is already running, it is left alone.

![Copper Launcher after a status check. Five of the six default programs are verified running, and YouTube Music is still pending.](docs/images/app.png)

The default lineup is LM Studio, Ollama, Lemonade, YouTube Music, Brave, and Cursor. The window stays responsive while it checks ports and starts each program. Profiles, dry runs, a local IPC command line, and a system tray menu are included.

## Control deck

![The control deck: Re-check and Sequence keycaps, Telemetry, Halt on fail, and Terminal latches, and the Launch Sequence switch.](docs/images/control-deck.png)

Three kinds of controls sit in the deck:

| Control | What it does |
| --- | --- |
| **Launch Sequence** | Starts the lineup in order and waits until each step is verified. The rim cycles between violet and sage. |
| **Re-check** | Reads CPU, fan, memory, GPU, and the ports again without starting anything. |
| **Sequence** | Opens the editor for the lineup. |
| **Dry run** | Validates and previews the sequence without starting anything. |
| **Undo run** | Stops only the programs started in the last run, in reverse order. |
| **Profiles** | Imports, exports, and switches saved profiles. |
| **Telemetry** | Latches the live readings on or off. |
| **Halt on fail** | Stops the sequence at the first program that does not come up. |
| **Terminal** | Opens or closes the log drawer. |

The control keys work from the keyboard too: **R** (Re-check), **S** (Sequence), **D** (Dry run), **P** (Profiles), and **U** (Undo run). Press **Tab** to move through the controls and **Space** or **Enter** to activate one.

Each program card has its own **Launch** and **Remove** keys. Status pills read **Pending**, **Checking...**, **Launching...**, **Verified Running**, or **Failed**.

The strip under the deck shows CPU load, fan speed, memory, GPU, and whether LM Studio (`1234`), Ollama (`11434`), and Lemonade are accepting connections.

## Edit the lineup and profiles

![The sequence editor, with the six built-in programs and a form for adding another command.](docs/images/sequence.png)

**Up**, **Down**, and **Remove** change the order. **Add** puts a built-in program back. You can also pick an installed desktop app, pick a running process, or type a command and press **Detect** to fill the form. The form accepts an optional port and a check for a running process, an open port, or an HTTP response. Custom apps keep their icon when one is found from a desktop entry.

**Save sequence** writes the lineup to `~/.config/copper-launcher/sequence.json`. **Defaults** restores the original six. Removing a card from the main window saves immediately.

Profiles are saved under `~/.config/copper-launcher/profiles/`. Use the profile selector or the tray menu to switch profiles, and use **Profiles** to import or export a bundle. Only programs started from this app are stopped by **Stop** and **Undo run**; other matching processes are left alone and shown in the log.

## Install

Requires Python 3.10 or newer, PySide6, psutil, and requests.

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/copper-launcher
```

The root helper `copper_launcher.py` still works from a checkout:

```bash
.venv/bin/python copper_launcher.py
```

Use the installer to add the desktop entry, icons, wrapper commands, and optional login autostart:

```bash
scripts/install.sh --autostart
scripts/uninstall.sh
```

Build a Debian package with `scripts/build-package.sh`. Add `--auto-start` to run the sequence when the window opens, or `--background` / `--minimize-to-tray` to start hidden in the tray.

If Copper Launcher is already open, starting it again asks the open window to show itself and exits.

## Command line and tray

Drive the open window over its local socket:

```bash
copper-launcher status
copper-launcher run [--profile NAME] [--dry-run]
copper-launcher stop <id>
copper-launcher profile [NAME]
copper-launcher show
copper-launcher quit
```

Check the local installation and desktop integration:

```bash
copper-launcher doctor
copper-launcher doctor --json
```

The system tray menu controls launch, Re-check, profile switching, desktop notifications, and quitting. The desktop notifications check box saves its setting in `~/.config/copper-launcher/settings.json`. Sequence failures and completions also appear as tray notifications.

## Where to change ports and programs

Built-in defaults and port numbers are in `copper_launcher/config/constants.py`. The program catalog and drop-in helpers are in `copper_launcher/config/catalog.py`.

| Setting | Default |
| --- | --- |
| LM Studio port | `1234` |
| Ollama port | `11434` |
| Lemonade port | `8000` (an existing server on `13305` still counts as running) |
| YouTube Music | `youtube-music`, a Flatpak, or a Brave app shortcut named YouTube Music |
| Launch logs | `~/.local/state/copper-launcher/logs/` |

Ollama is started with `systemctl start ollama` when that service exists. Otherwise the launcher runs `ollama serve`. Log files are kept under 1 MB by trimming the oldest part, and files older than 30 days are removed.

## Fonts

The interface uses [Inter](https://github.com/rsms/inter) and the readouts use [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono). Both are included under the SIL Open Font License. The license texts are `fonts/OFL-Inter.txt` and `fonts/OFL-JetBrainsMono.txt`.
