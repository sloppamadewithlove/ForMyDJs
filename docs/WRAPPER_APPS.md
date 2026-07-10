# Wrapper Apps

ForMyDJ's current desktop app is a wrapper around the shared local app, not a separate product implementation.

The shared app is:

- Python engine: `app/` services plus the HTTP implementation in `app/http_api.py`
- Stable launcher: `python3 -m app.server`
- Web UI: `app/static/`
- Local URL: `http://127.0.0.1:8765`

Desktop wrappers should start the local engine, open the shared UI inside an app window, and stop the engine when the app quits. This keeps one product surface while allowing each operating system to have a normal double-clickable app.

## Current macOS Wrapper

The macOS wrapper is implemented by `scripts/build-macos-app.sh`.

Build it from source:

```bash
brew install ffmpeg yt-dlp
./scripts/build-macos-app.sh
open dist/ForMyDJ.app
```

What the script does:

1. Creates `dist/ForMyDJ.app`.
2. Copies `app/` into `ForMyDJ.app/Contents/Resources/app`.
3. Generates the macOS `Info.plist`.
4. Builds a small Objective-C Cocoa/WebKit launcher.
5. The launcher starts `/usr/bin/python3 -m app.server` with `FORMYDJ_NO_BROWSER=1`.
6. The launcher opens `http://127.0.0.1:8765` inside a `WKWebView`.
7. When the app quits, the launcher terminates the local engine.

Current limitation: the macOS wrapper still expects `ffmpeg`, `ffprobe`, and `yt-dlp` to exist on the user's Mac. The product direction is to bundle pinned copies of those tools in release packages, but bundled binaries should not be committed to source control.

## Windows Status

There is no Windows desktop wrapper script in the repo yet.

Windows support currently means the CLI/source path can run on Windows when Python, `ffmpeg`, and `yt-dlp` are installed. The intended public Windows experience is a portable ZIP containing `ForMyDJ.exe` plus the required media tools.

Recommended Windows wrapper direction:

1. Keep using the shared Python engine and web UI.
2. Build a small Windows launcher named `ForMyDJ.exe`.
3. The launcher starts the local engine on `127.0.0.1:8765`.
4. The launcher opens the UI in an embedded WebView2 window.
5. The launcher shuts down the engine when the window closes.
6. The release ZIP includes pinned Windows builds of `ffmpeg`, `ffprobe`, and `yt-dlp`, plus license notices.

Practical implementation options:

- Tauri: good candidate for one shared desktop packaging flow across macOS, Windows, and Linux.
- Native .NET/WebView2 launcher: straightforward Windows-only wrapper if Tauri is deferred.
- Electron: viable but heavier than this app needs.

Do not present Windows as a polished public desktop release until a portable `ForMyDJ.exe` package exists and has been tested on Windows.

## Linux Status

There is no Linux desktop wrapper script in the repo yet.

Linux can run the CLI/source path with Python, `ffmpeg`, and `yt-dlp`. A future public package should be an AppImage or portable ZIP after macOS and Windows packaging are stable.

## Release Expectations

Near term:

- macOS release ZIP: `ForMyDJ-macOS-<version>.zip`, containing `ForMyDJ.app`.
- Python package: wheel and source distribution for CLI/source users.
- Windows/Linux: source and CLI only until wrapper packages exist.

Target state:

- macOS: portable ZIP containing `ForMyDJ.app` and bundled tools.
- Windows: portable ZIP containing `ForMyDJ.exe` and bundled tools.
- Linux: AppImage or portable ZIP with bundled tools.

All wrappers should keep the same UI and engine behavior. Platform-specific code should be limited to app launch, windowing, bundled tool discovery, update handoff, and shutdown.
