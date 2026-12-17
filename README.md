# ShrineProjector

> **Privacy-first, self-hosted screen projector and remote control for macOS, Windows, and Linux.**

A small, lightweight, privacy-respecting screen viewer and remote control daemon built strictly for your own private network (Tailscale or LAN). The client is a zero-install plain web page: an iPhone, iPad, tablet, or another computer can securely view and control your desktop through any modern browser without third-party cloud relays, telemetry, tracking, or foreign agent binaries.

It is a personal project built for high privacy and zero-trust personal setups, shared in case it is useful to others who want remote desktop access with as little exposure as possible. It is not a bloated drop-in replacement for a commercial SaaS remote desktop product.

> **Disclaimer: this project is a teardown-inspired rebuild, not a fork.**
> The design started from a teardown (architecture and threat review) of [RustDesk](https://github.com/rustdesk/rustdesk). ShrineProjector contains **no RustDesk source code**: it is an independent Python/JavaScript implementation and is **not affiliated with, endorsed by, or derived from the code of** the RustDesk project. RustDesk is licensed under AGPL-3.0; this repository is MIT and shares no code with it. The notes below describe the trade-offs that motivated a narrower tool. They are not a claim that RustDesk is unsafe for its intended use: RustDesk solves a much harder problem (connecting arbitrary machines across the public internet) and many of its design choices follow from that.

## Why a narrower tool

A general-purpose remote desktop has to reach machines that share no network, so it needs rendezvous and relay infrastructure, NAT traversal, file transfer, clipboard sync across platforms, and so on. Each of those is attack surface. Two published RustDesk advisories illustrate the kind of risk that comes with breadth:

- [CVE-2026-76840](https://nvd.nist.gov/vuln/detail/cve-2026-76840): heap buffer overflow in the Windows clipboard redirection (RustDesk through 1.4.9). That code lives in `libs/clipboard/src/windows/wf_cliprdr.c`, which is derived from FreeRDP's C implementation, a reminder that a Rust codebase can still carry memory-unsafe C.
- [CVE-2026-73108](https://www.tenable.com/cve/CVE-2026-73108): uncontrolled memory allocation in `BytesCodec` (RustDesk before 1.4.7).

Check the advisories and RustDesk's release notes for current fixed versions before drawing conclusions about any particular install.

If all of your devices are already on one private network, most of that machinery is unnecessary. ShrineProjector drops it:

- **No relay or rendezvous server.** Reachability is your network's job (Tailscale/WireGuard or LAN). The daemon only accepts clients from allow-listed subnets.
- **No file transfer, no shell, no port forwarding** in the protocol. Use SSH or `tailscale file` for that.
- **No client binary.** A browser page served by the daemon.
- **Small scope:** screen frames out; mouse, keyboard, scroll and plain-text paste in; system audio out.

## What it actually does (and does not)

Being precise here matters more than sounding impressive.

| Area | Current behaviour |
|---|---|
| Platform | macOS (Apple Silicon / Intel), Linux (Ubuntu, Debian, Fedora, Raspberry Pi OS; Wayland wlroots & X11), and Windows (Windows 10/11). |
| Video | Hardware-accelerated screen capture → MJPEG frames over WebSocket.<br/>• macOS: `ffmpeg` via `avfoundation`<br/>• Linux: `wf-recorder` (Wayland/wlroots), `ffmpeg` (`x11grab`/`kmsgrab`), or GNOME Wayland via Mutter's RemoteDesktop/ScreenCast D-Bus API (works headless with a virtual monitor).<br/>• Windows: `ffmpeg` via `gdigrab`.<br/>Two profiles: `full` (native res, ~30 fps) and `kafe` (1280 px, 12 fps, for slow networks). |
| Audio | System audio PCM over WebSocket.<br/>• macOS: via [BlackHole](https://github.com/ExistentialAudio/BlackHole) loopback driver with PortAudio (`sounddevice`).<br/>• Linux: via PulseAudio/PipeWire monitor source.<br/>• Windows: via WASAPI / Stereo Mix loopback. |
| Input | Mouse, scroll, keyboard and paste injected natively:<br/>• macOS: CoreGraphics via `ctypes`<br/>• Linux: kernel `/dev/uinput` via `python-evdev` (virtual absolute tablet/mouse + keyboard), or Mutter RemoteDesktop input on GNOME.<br/>• Windows: Win32 `SendInput` & `SetCursorPos` via `ctypes` (zero external dependencies).<br/>Rate-limited (default 120 events/s), coordinates clamped to the screen. |
| Auth | Static bearer tokens from a local config file, compared in constant time. Each token is either `admin` (view + control) or `viewer` (view only; input is dropped server-side). The daemon refuses to start with placeholder or short tokens. |
| Network gate | Source-IP allow-list (default: loopback + Tailscale CGNAT range). Bind address is configurable; default is `127.0.0.1`, intended to sit behind `tailscale serve` for HTTPS. |
| Clipboard | Plain UTF-8 text only, null bytes stripped, length-capped (default 64 KiB). Host → client clipboard sync does not exist. |
| Power | Capture is off until a viewer connects and turns itself off after 5 minutes without viewers. |

Known limitations, stated plainly:

- Tokens do not expire and are not tied to a device identity; anyone holding the admin token who can reach the port can control the host machine. Treat it like an SSH key.
- There is no in-app TLS. Use `tailscale serve` (or another reverse proxy) for HTTPS; plain HTTP on a LAN exposes the token to anyone sniffing that LAN.
- The token is passed as a URL query parameter for convenience, so it can end up in browser history.
- It relies on native code you should trust separately: `ffmpeg`, PortAudio, OS native frameworks.
- Code comments are partly in Indonesian.

## Setup (macOS)

Requirements: Python 3.11+, `ffmpeg` (`brew install ffmpeg`), optionally BlackHole 2ch + a Multi-Output Device for audio, and `switchaudio-osx` if you want the daemon to select that output automatically.

```bash
git clone https://github.com/saturninfj/shrine-projector.git
cd shrine-projector
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
python3 scripts/init-config          # writes config/shrine-config.json (mode 600) with random tokens
./scripts/run.sh
```

Grant the terminal (or the launchd job) **Screen Recording** and **Accessibility** permissions in System Settings → Privacy & Security, otherwise frames are black and input is ignored.

## Setup (Linux: Ubuntu / Debian / Fedora / Raspberry Pi OS)

Requirements: Python 3.11+, `wf-recorder` (Wayland/wlroots compositors like labwc/Sway/Wayfire) or `ffmpeg` (X11), `libportaudio2`, and write access to `/dev/uinput` for hardware virtual input.

```bash
# Ubuntu / Debian / Raspberry Pi OS
sudo apt install -y python3-venv python3-pip wf-recorder libportaudio2

# Fedora
sudo dnf install -y python3-virtualenv python3-pip wf-recorder portaudio

# Grant non-root user permission to emit virtual input events via /dev/uinput
sudo usermod -a -G input $USER
echo 'KERNEL=="uinput", GROUP="input", MODE="0660"' | sudo tee /etc/udev/rules.d/99-uinput.rules
sudo udevadm control --reload-rules && sudo udevadm trigger /dev/uinput

# Clone & run
git clone https://github.com/saturninfj/shrine-projector.git
cd shrine-projector
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
python3 scripts/init-config
./scripts/run.sh
```

### GNOME Wayland (including headless boxes)

`wf-recorder` and `kmsgrab` do not work on GNOME Wayland (not wlroots; headless machines have no KMS plane). Set `"engine": "gnome"` in the `display` section of `config/shrine-config.json` and the daemon starts `server/gnome_rd_helper.py`, which uses Mutter's own D-Bus API (`org.gnome.Mutter.RemoteDesktop` + `ScreenCast.RecordVirtual`) to create a virtual monitor of `display.width` x `display.height`, stream it through PipeWire/GStreamer as JPEG, and inject pointer/keyboard events. No portal dialog is needed because it runs inside the user's own session.

```bash
sudo apt install -y python3-gi python3-dbus gstreamer1.0-tools gstreamer1.0-pipewire gstreamer1.0-plugins-good
```

```json
"display": { "engine": "gnome", "width": 1920, "height": 1080 },
"gnome": { "unlock_on_start": false, "relock_on_stop": true }
```

The helper must run with the system Python (`/usr/bin/python3`) because it needs `gi` and `dbus`. GNOME refuses new sessions while the screen is locked; `unlock_on_start` lets the helper unlock the user's own session via `loginctl` and lock it again on stop. Idle is inhibited while a viewer is connected.

## Setup (Windows 10 / 11)

Requirements: Python 3.11+, and `ffmpeg` (install via winget: `winget install Gyan.FFmpeg`).

```cmd
git clone https://github.com/saturninfj/shrine-projector.git
cd shrine-projector
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
python scripts\init-config
scripts\run.bat
```

Expose it to your tailnet over HTTPS, without opening a LAN port:

```bash
tailscale serve --bg --https=8766 http://127.0.0.1:8765
```

Then open `https://<your-machine>.<tailnet>.ts.net:8766/` on the client and paste the admin or viewer token when asked. The browser remembers the token after the server accepts it.

**Login by Tailscale identity (optional).** `tailscale serve` adds a `Tailscale-User-Login` header that tailnet clients cannot forge. List your login(s) in `security.trusted_tailscale_logins` and requests that arrive through `tailscale serve` with that identity are treated as the first control token, so your own devices need no token at all. The header is only honoured when the TCP peer is loopback (the serve proxy); the daemon runs uvicorn with `proxy_headers=False` so a direct request from another tailnet or LAN address can never pass as loopback. Any local process on the host could still forge it, which is the accepted trust boundary.

To run at login, render `scripts/shrine-projector.plist.template` (instructions inside the file). Rotate tokens any time with `python3 scripts/init-config --rotate` and restart the daemon.

`scripts/projector` is a small CLI: `status`, `on`, `off`, `toggle`, `url`, `open`.

## Remote targets (other machines)

ShrineProjector captures the machine it runs on. To reach another machine in your network, you can register a *remote target*. Once at least one target exists, `/` becomes a device picker (this host, named by `server.host_label`, plus each target) and the primary host stream moves to `/mac`; a **Device** button in the stream HUD leads back. Picking a target starts it, waits until it is ready, then opens its `url`. View-only tokens only see the primary host.

```json
"remote_targets": {
  "linuxbox": {
    "label": "Linux box",
    "start": ["/usr/bin/python3", "/path/to/your-session-holder.py"],
    "ready_check": "127.0.0.1:18080",
    "url": "https://my-mac.tailnet.ts.net:8767/"
  }
}
```

ShrineProjector does not speak RDP/VNC itself. It runs your `start` command (which should wake the machine, open a tunnel, and clean up when it receives SIGTERM), reports it ready once `ready_check` accepts TCP connections, and opens `url` in a new tab. Note that Guacamole uses FreeRDP (C) under the hood, so this path does not carry the same "no third-party C in the protocol path" property as the Mac stream.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Reporting security issues

Please open a private security advisory on GitHub rather than a public issue.

## License

MIT, see [LICENSE](LICENSE).
