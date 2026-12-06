<img src="airrelay-logo.png" alt="AirRelay logo" width="96" height="96">

# AirRelay

AirRelay streams Windows system audio to AirPlay and RAOP speakers on your local network. It runs in the system tray and supports multiple speakers with independent volume controls.

## Install

AirRelay runs on 64-bit Windows 10 and 11. The Windows release includes the Python runtime.

1. Open **Releases** on GitHub and download the latest `AirRelay-<version>-win64.zip` from **Assets**.
2. Extract the entire ZIP and open an administrator PowerShell in the folder containing `AirRelay.exe` and `install.ps1`.
3. Run the installer.

```powershell
Unblock-File .\install.ps1
.\install.ps1
```

The installer copies AirRelay to `C:\Program Files\AirRelay`, creates a Start menu shortcut, and adds Windows Firewall rules for the local subnet. Launch AirRelay from the Start menu. Windows SmartScreen may show a prompt for an unsigned build.

- **Upgrade.** Extract the new release and run its installer. Your settings and pairing credentials carry over.
- **Uninstall.** Use **Settings → Apps** in Windows or run `install.ps1 -Uninstall`. Add `-PurgeData` if you also want to remove settings, credentials, and logs.
- **Portable use.** Extract the ZIP and run `AirRelay.exe`. Set `AIRRELAY_DATA_DIR` to keep the settings and logs in a directory of your choice.

## Use AirRelay

1. Left-click the tray icon to open the device panel. Right-click for **Settings**, **Rescan**, **Disconnect all**, and **Quit**.
2. Flip a speaker's switch from **OFF** to start streaming. Use its slider to set the volume. You can stream to more than one speaker. Each receiver has its own clock, so playback may differ by a few tens of milliseconds.
3. If a speaker is missing, wake it, confirm it is on the same local network, and click **SCAN**. Use **+ IP** to add a receiver by IPv4 address or hostname.
4. If a Mac displays an AirPlay code, enter the four digits in AirRelay. macOS may ask for a new code on the next connection.

The device panel opens near the tray and closes when it loses focus. If the icon is in the taskbar overflow, drag it to the visible area or use **Settings → TASKBAR**. Launching AirRelay again opens the existing instance. Use **Quit** to stop all streams and restore your local speakers.

## Streaming and latency

- AirRelay captures the Windows default output using WASAPI loopback and sends 44.1 kHz, 16-bit stereo PCM over RAOP. It follows changes to the default output and rebuilds active sessions after Windows resumes.
- AirRelay can reconnect after a drop or when a remembered speaker appears after startup. If another AirPlay sender takes over a receiver, AirRelay yields and switches that receiver off. Turn it back on when you want to stream to it again.
- The volume slider starts at the receiver's reported volume when available. Moving the slider while disconnected sets the volume for the next connection. You can also mute local speakers while streaming and restore them when playback ends.
- **Default (180 ms)** works best on low-jitter networks. Try **Balanced (400 ms)** if Wi-Fi causes dropouts, or **Stable (1000 ms)** if they persist. **Lowest (92 ms)** and custom low-latency settings have less room for network jitter.
- Changing latency rebuilds the active stream with a short fade and an audible gap. AirRelay can raise latency to 400 ms after a burst of retransmissions. Two consecutive early failures below 180 ms restore the 180 ms setting.

## Troubleshooting

### The receiver times out

If the log repeatedly shows timeouts during `GET /info` or `SETUP`, check that Windows Firewall allows the copy of `AirRelay.exe` you are running. The installer configures local-subnet rules for the installed path. Portable copies can trigger a new firewall prompt when their path changes.

### The speaker is connected but silent

Play audio on the PC and check the capture status in AirRelay. A disconnected or sleeping monitor can stop sending audio to WASAPI loopback. Open **SND** in AirRelay settings and select an active physical output. Virtual audio devices can add noise and latency.

### Audio stutters or drops out

Switch to **Balanced (400 ms)** or **Stable (1000 ms)**. If `RAOP retransmit` appears repeatedly in the log, try a wired connection or a stronger Wi-Fi signal.

### A Mac keeps asking for a code

A screen code can be required for each connection. Check **System Settings → General → AirDrop & Handoff → AirPlay Receiver** on the Mac and verify that its AirPlay access setting allows your PC to connect.

### The PC stays muted after a crash

Launch AirRelay again. It uses `muted.flag` to recover a mute it left behind.

## Settings and logs

| Mode | Settings and credentials | Logs |
| --- | --- | --- |
| Windows release | `%APPDATA%\AirRelay` | `%LOCALAPPDATA%\AirRelay\logs` |
| Running from source | Project root | Project root under `logs` |
| Windows release with `AIRRELAY_DATA_DIR` set | The specified directory | Its `logs` subdirectory |

`settings.json` stores application preferences and device settings. `settings.json.bak` is used for recovery if the main file is damaged. `pyatv.conf` stores pairing credentials. `airrelay.log` rotates at 5 MB with up to three backups.

## Run from source

Install 64-bit Python 3.13 on Windows and run these commands from the project root.

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe src\main.py
```

With Python 3.13 available on your PATH, you can also use `run.bat`.

## Test and build

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python.exe -m ruff check src tests
.venv\Scripts\python.exe -m vulture
.venv\Scripts\python.exe -m pyright
.venv\Scripts\python.exe -m unittest discover -v
.\build_release.ps1
```

The build script checks the project and generates the PyInstaller app in `dist-complete\AirRelay`, along with the staged release, ZIP, and SHA-256 file in `release`. Upload the ZIP and its SHA-256 file as GitHub Release assets. Use `.\build_release.ps1 -Install` from administrator PowerShell to install the new build locally.

For code signing, set `AIRRELAY_SIGN_CERT` and `AIRRELAY_SIGN_PASSWORD` for a PFX certificate, or `AIRRELAY_SIGN_THUMBPRINT` for a certificate in the Windows store. Use `install.ps1 -RequireSignature` to require a valid signature at install time.

AirRelay uses private RAOP and pairing interfaces in `pyatv` 0.18.0. Revalidate the streaming and pairing code before changing that dependency.

See [LICENSE](LICENSE) for the terms of use and [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) for bundled dependencies.
