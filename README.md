# Dexter-1

> **Vibecoded port by Sonnet Next, without active human supervision.** This fork adds a Windows client and MCP to [Steelman-Labs/dexter](https://github.com/Steelman-Labs/dexter). It is unofficial and nobody has reviewed the code line by line. It moves your real mouse, so read it before you trust it.
>
> Claude Opus 5.5 agents wrote most of the port; Claude Sonnet 5.5 tested and finished it.
> The faster attention step (`server/src/dexter_model/gated_delta.py`) is by [Pirog17000](https://github.com/Pirog17000), from [upstream PR #2](https://github.com/Steelman-Labs/dexter/pull/2). See also [upstream PR #10](https://github.com/Steelman-Labs/dexter/pull/10), another Windows client.
>
> **Tested** on one machine (Windows 11, RTX 3070, 4K at 175%): on a test window, click, right-click, double-click and checkbox worked. Drag, slider and scroll gestures by the model failed, while the same moves sent straight through the Windows input layer, without the model, worked. That run was before the speed-up; gestures have not been retested since. The plugin install and `run-dexter-mcp.ps1` are untested.

Dexter-1 is a 0.8B vision-language-action model for computer use.

You can prompt it to perform simple mouse actions in any graphical user interface: moving the cursor, left and right click, double click, drag-and-drop and scroll. It requires a client to send a stream of frames and mouse states, and a server to produce model predictions. 

The weights are on Hugging Face at [SteelmanLabs/Dexter-1-0.8B](https://huggingface.co/SteelmanLabs/Dexter-1-0.8B).

Read the release post for details: [Dexter-1 0.8B](https://steelmanlabs.com/blog/dexter-1-08b).

## Quick start

Tell your agent:
```
Please install Steelman-Labs/dexter, I want to try it
```

## Installing the MCP and client

#### Claude Code

```
claude plugin marketplace add Steelman-Labs/dexter
claude plugin install dexter@dexter
```

Then restart Claude Code.

#### Codex

```
codex plugin marketplace add Steelman-Labs/dexter
codex plugin add dexter@dexter
```

#### Pi

```
pi install git:github.com/Steelman-Labs/dexter
pi mcp add dexter --env DEXTER_SERVER_URL=ws://127.0.0.1:8765/ws -- sh ~/.pi/agent/git/github.com/Steelman-Labs/dexter/plugin/bin/run-dexter-mcp.sh ~/.pi/agent/dexter
```

Add `--env DEXTER_API_KEY=<key>` when a key is required.

## Running the server

Serving Dexter-1 requires a server producing model predictions and a special client.

### Local Mac

On a Mac with Apple silicon you can quickly try the model by serving locally via MLX.

The simplest way is to ask your agent to click something. In the setup form that asks where the model runs, pick the Mac option.

Alternatively, run the server with this command:
```
cd server
uv sync
uv run dexter-server serve --host 127.0.0.1 --port 8765 --device mlx
```

The MLX path produces 700ms+ of round-trip latency, which the model was not trained to deal with. Some gestures might fail and overall quality is not great. But it's enough to try.

### GPU on RunPod

Run the pytorch server on any 4090-class GPU.

Runpod example:
```
runpodctl pod create --gpu-id "NVIDIA GeForce RTX 4090" --image runpod/pytorch:1.0.3-cu1281-torch291-ubuntu2404 --ports '8765/tcp,22/tcp'
```

Then on the pod:
```
git clone https://github.com/Steelman-Labs/dexter
cd dexter/server
uv sync
uv run dexter-server serve --host 0.0.0.0 --port 8765 --device cuda:0
```

Connect to `ws://<RUNPOD_PUBLIC_IP>:<RUNPOD_TCP_PORT_8765>/ws`.

Important: make sure to expose a TCP port over the usual HTTP.

### GPU on Windows

The pytorch server also runs on Windows with an NVIDIA GPU. The torch wheel that `uv sync` takes from PyPI has no CUDA there, so replace it:
```
cd server
uv sync
uv pip install torch==2.10.0 torchvision==0.25.0 --index-url https://download.pytorch.org/whl/cu128 --reinstall-package torch --reinstall-package torchvision
uv run --no-sync dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0
```

`scripts\dexter.cmd on` loads the weights in 8-bit (`DEXTER_QUANT=int8`): about 1.3 GB of GPU memory and about 0.35 s per model step on an RTX 3070. Set `DEXTER_QUANT=none` for the original weights.

After that, `scripts\dexter.cmd on` and `scripts\dexter.cmd off` start and stop this server; see [Turn Dexter-1 off and on](#turn-dexter-1-off-and-on-for-example-to-play-games).

The client and the MCP in this repository run on macOS and on Windows. See [Windows](#windows) for the Windows MCP setup.

## Development

```
uv sync
uv run pytest
cd server && uv sync && uv run pytest
```

## License

Apache 2.0.

## Windows

The client and the MCP run on 64-bit Windows 10 and 11 with an NVIDIA GPU for the server (see [GPU on Windows](#gpu-on-windows)). How the Windows client differs from the Mac one:

- It drives the main display only. `act {}` lists it as display 0.
- Screen points are logical units by default: pixels divided by the Windows display scale. A 3840x2160 display at 175% is 2194x1234 points, so the UI looks about as large to the model as on a Mac. Set `DEXTER_WIN_UNITS=physical` to use pixels instead.
- The mouse moves through `SendInput`, and every event Dexter-1 sends carries a tag. That is how the session tells Dexter-1's input from yours: when you move the mouse for about a second while a batch plays, the session ends and the agent hears that you took control.
- Windows has no permission prompts for this. It does drop input into a window that runs as administrator (Task Manager, installers) unless the MCP runs as administrator too.
- Shortcuts use `ctrl`. The key name `cmd` is the Windows key.
- An API key from the setup form goes to Windows Credential Manager (service `Dexter`, account `api-key`). The saved setup, the screen lock and the logs live in `%LOCALAPPDATA%\Dexter`, with logs in its `Logs` folder. Set `DEXTER_HOME` to move them.
- The client never starts a local server on Windows. Start the server yourself.

### Connect the MCP on Windows

The Claude Code plugin starts its MCP with `sh` (`plugin/.mcp.json`), and Windows has no `sh` on its PATH. On Windows the plugin still adds the skill, but you add the MCP yourself, from a clone of this repository. Do this once in PowerShell at the repository root, so the first MCP start does not time out:
```
$env:UV_PYTHON_PREFERENCE = "only-managed"
uv sync --python 3.13
```

`only-managed` keeps uv off the Microsoft Store Python. In the commands below, replace `C:\path\to\dexter` with your clone and `C:\path\to\uv.exe` with the output of `(Get-Command uv).Source`. Use the full path: apps started from the Start menu may not see the PATH of your shell.

Claude Code:
```
claude mcp add dexter --scope user -e DEXTER_SERVER_URL=ws://127.0.0.1:8765/ws -e UV_PYTHON_PREFERENCE=only-managed -- C:\path\to\uv.exe --directory C:\path\to\dexter run --python 3.13 --no-dev --package dexter-mcp dexter-mcp
```

Claude Desktop, in `%APPDATA%\Claude\claude_desktop_config.json` (the Microsoft Store build of Claude reads `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\claude_desktop_config.json`):
```json
{
  "mcpServers": {
    "dexter": {
      "command": "C:\\path\\to\\uv.exe",
      "args": ["--directory", "C:\\path\\to\\dexter", "run", "--python", "3.13", "--no-dev", "--package", "dexter-mcp", "dexter-mcp"],
      "env": { "DEXTER_SERVER_URL": "ws://127.0.0.1:8765/ws", "UV_PYTHON_PREFERENCE": "only-managed" }
    }
  }
}
```

Codex, in `%USERPROFILE%\.codex\config.toml`:
```toml
[mcp_servers.dexter]
command = 'C:\path\to\uv.exe'
args = ["--directory", 'C:\path\to\dexter', "run", "--python", "3.13", "--no-dev", "--package", "dexter-mcp", "dexter-mcp"]
env = { DEXTER_SERVER_URL = "ws://127.0.0.1:8765/ws", UV_PYTHON_PREFERENCE = "only-managed" }
startup_timeout_sec = 120
tool_timeout_sec = 60
```

Then restart the client. Setting `DEXTER_SERVER_URL` turns the setup forms off; add `DEXTER_API_KEY` to `env` if the server was started with `DEXTER_SERVER_KEY`. Leave `DEXTER_SERVER_URL` out to use the setup forms instead, in clients that show them. `DEXTER_TAKEOVER_S` (default 1.0) sets how long you must move the mouse to take control.

`plugin/bin/run-dexter-mcp.ps1` is the Windows twin of `run-dexter-mcp.sh`. It downloads uv 0.13.13 once into the data folder you give it, checks its SHA-256, opens the playground page on the first start and runs the release of the MCP that the script names:
```
claude mcp add dexter --scope user -e DEXTER_SERVER_URL=ws://127.0.0.1:8765/ws -- powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\path\to\dexter\plugin\bin\run-dexter-mcp.ps1 C:\path\to\dexter-data C:\path\to\dexter\plugin
```
It installs the tagged release, so it runs on Windows only once a release with Windows support is tagged. Until then, use the commands above.

### MCP tools

- `act`: opens the session when none is held, then queues, rewrites or removes actions, and returns at the first news or after `wait_s`. Arguments:
  - `actions`: a list. Each action has an `id` (1 to 40 letters, digits, `_` or `-`) and a `tool`:
    - `pointer`: `instruction`, `view` (a window number or `{x, y, w, h}` in screen points; the main display when omitted), `timeout_s` (default 15, at most 60), `end` (`release`, the default, or `status`).
    - `click`: `x`, `y`, `button` (`left` or `right`), `count` (1 to 3).
    - `drag`: `x`, `y`, `to_x`, `to_y`.
    - `move`: `x`, `y`.
    - `scroll`: `x`, `y`, `notches` (negative scrolls down).
    - `type`: `text`.
    - `key`: `keys`, pressed together, such as `["ctrl", "a"]`.
    - `wait`: `seconds` (at most 20).

    The `x` and `y` of `click`, `drag`, `move` and `scroll` are pixels of the last frame.
  - `remove`: queued ids to drop.
  - `stop`: empties the queue and stops the playing action.
  - `wait_s`: how long to wait for news, default 10, at most 20.
  - `watch`: what the returned frame shows: a window number or `{x, y, w, h}` in screen points. The main display when omitted.

  The first `act` must have no actions. `act` returns a text block and, once a frame came, a JPEG of the frame. The text holds the session state, news, the playing action, the queue, a held failure and the frame's size and place. The first result also lists the displays and the visible windows with their numbers.
- `close`: ends the session and frees the screen. Returns `session closed` or `no session was open`.
- `setup`: asks in forms where the model runs, the hosted API or your own server, saves the answer and connects. It is off when `DEXTER_SERVER_URL` is set.

### Turn Dexter-1 off and on, for example to play games

The MCP does nothing until an agent calls `act`. Only while a session is open does it capture the screen and watch the mouse, and `close` or the server's idle timeout ends the session. The server holds the model in GPU memory the whole time it runs. So to free the GPU for a game, stop the server, and to make sure no agent can open a session, turn the MCP off too.

`scripts\dexter.ps1` turns the server off and on. Double-click `scripts\dexter.cmd` to toggle it, or run it with an action:
```
C:\path\to\dexter\scripts\dexter.cmd off      # before you play: stops the server and frees its GPU memory
C:\path\to\dexter\scripts\dexter.cmd on       # after: starts the server in a minimised window and waits until it listens
C:\path\to\dexter\scripts\dexter.cmd status   # says whether it runs
C:\path\to\dexter\scripts\dexter.cmd          # toggles
```

- `off` stops only a process whose command line runs `dexter-server`, together with the processes that launched it (such as `uv run`). Anything else on port 8765 is left alone. An open session ends with the server, and so do its screen capture and mouse watch.
- `on` runs `server\.venv\Scripts\dexter-server.exe serve --host 127.0.0.1 --port 8765 --device cuda:0`. Loading the model takes a while; `on` waits up to 5 minutes for the port. Pass `-Port`, `-Device` or `-WaitSeconds` to change these.
- While the server is off, `act` cannot open a session, so no agent can move the mouse.
- To pin it, right-click `dexter.cmd`, pick Send to > Desktop (create shortcut), and set the shortcut's Run to Minimized if you like.

To turn the MCP off as well:
- Claude Code: run `/mcp`, pick dexter and disable it. Enable it again later from the same menu.
- Claude Desktop and Codex: remove the `dexter` entry from the config file, or comment it out in Codex's `config.toml`, then restart the app. Put it back to turn the MCP on.
