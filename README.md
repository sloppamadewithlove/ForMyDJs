<div align="center">

<img src="assets/app-icon-source.png" alt="ForMyDJ — Pioneer DJM-V10 Icon" width="96" />

# ForMyDJ

### Audio-DLSS for DJs — Restore MP3, SoundCloud & YouTube Audio into Club-Ready 24-Bit WAV & AIFF

[![Latest Release](https://img.shields.io/github/v/release/sloppamadewithlove/ForMyDJs?label=Download&color=10b981&style=flat-square)](https://github.com/sloppamadewithlove/ForMyDJs/releases/latest)
[![SoundCloud Accuracy](https://img.shields.io/badge/SoundCloud_vs_Master-97.59%25-0ea5e9?style=flat-square)](research/experiments-and-scorecard.md)
[![YouTube Accuracy](https://img.shields.io/badge/YouTube_vs_Master-97.69%25-0ea5e9?style=flat-square)](research/experiments-and-scorecard.md)
[![App Size](https://img.shields.io/badge/macOS_App_Zip-~1.7_MB-6366f1?style=flat-square)](https://github.com/sloppamadewithlove/ForMyDJs/releases/latest)
[![Platforms](https://img.shields.io/badge/OS-macOS_%7C_Windows_%7C_Linux-334155?style=flat-square)](#download-formydj-small--easy)
[![License: MIT](https://img.shields.io/badge/License-MIT-f59e0b?style=flat-square)](LICENSE)

[**Download App**](https://github.com/sloppamadewithlove/ForMyDJs/releases/latest) · [**Benchmarks**](#verified-benchmarks-vs-lossless-studio-masters) · [**How It Works**](#how-audio-dlss-works) · [**Read the Research**](research/README.md) · [**Quick Install**](#download-formydj-small--easy)

</div>

---

## What Is ForMyDJ?

ForMyDJ is a **free, 100% local DJ audio app** that turns authorized SoundCloud links, YouTube links, and local audio files into clean, tagged, **Pioneer CDJ-ready 24-bit WAV, 24-bit AIFF, or 320 kbps MP3** tracks.

Normally, converting an MP3 or stream into WAV/AIFF does **nothing** to improve quality — it just wraps damaged, clipped audio in a larger container (and standard FFmpeg 24-bit WAVs even throw **`Error E-8305`** on Pioneer CDJs).

**ForMyDJ introduces Audio-DLSS** — inspired by NVIDIA DLSS in video games, rebuilt for music. Instead of randomly "imagining" instruments like generative AI, it locks your original track untouched below the compression cutoff and deterministically repairs what MP3, SoundCloud, and YouTube compression damaged:

| What Compression Damages | How ForMyDJ Audio-DLSS Repairs It Automatically |
|---|---|
| **Deletes high-frequency air** (dull cymbals & hi-hats above `14–16 kHz`) | **Rebuilds missing highs up to `20.5 kHz`** deterministically from surviving musical overtones — zero random AI hallucinations |
| **Clips loud kicks & drops** (`+1` to `+3 dBTP` distortion spikes on decode) | **Decodes in 32-bit float** + 4× oversampled lookahead limiter to a loud, clean **`-0.3 dBTP`** club ceiling with zero clipping |
| **Bleeds hiss & collapses stereo** (YouTube Opus quiet-gap noise & mono collapse `>15.2 kHz`) | **2.9 ms anti-bleed shield + quadrature stereo repair** keeps silence silent (`96.6%` bleed-free) and highs wide yet club-mono safe |
| **Breaks Pioneer CDJ USBs** (`0xFFFE` WAV headers trigger `Error E-8305`) | **Writes canonical `0x0001` 24-bit WAV & `FORM/AIFF`** with ID3v2 tags, BPM/key detection, and embedded cover art (**0 sample difference** between WAV and AIFF) |

---

## Verified Benchmarks (vs. Lossless Studio Masters)

Every track was sample-aligned and graded across **10 musical dimensions** against real, store-bought uncompressed `44.1 kHz` studio AIFF masters:

- **SoundCloud (`160 kbps` AAC → 24-bit WAV/AIFF):** **`89.99%` → `97.59%`** held-out mean (`100.0%` artifact-free, `96.05%` zero-bleed)
- **YouTube (`Opus 251`, `48 kHz` → 24-bit WAV/AIFF):** **`92.61%` → `97.69%`** across 6 tracks (Mastering `79.7% → 98.8%`, No Bleeding `68.1% → 96.6%`, Stereo Space `91.6% → 96.7%`)

### SoundCloud (`160k` AAC) Recovery Scorecard
<p align="center">
  <img src="research/audio-dlss-soundcloud-scorecard.png" alt="ForMyDJs SoundCloud Audio-DLSS 10-Dimension Scorecard vs Studio Master AIFFs" width="760" />
</p>

### YouTube (`Opus 251`) Recovery Scorecard
<p align="center">
  <img src="research/audio-dlss-v4-benchmark.png" alt="ForMyDJs YouTube Audio-DLSS v4 10-Dimension Benchmark vs Studio Master AIFFs" width="760" />
</p>

> **Read the full plain-English research & lab story** in **[`research/`](research/README.md)** *(hosted to read online on GitHub — automatically excluded from `ForMyDJ.app`, Python packages, and GitHub Download ZIP so you download 0 bytes of docs!)*.

---

## How Audio-DLSS Works

```mermaid
flowchart LR
    A["MP3 / SoundCloud /<br/>YouTube Track"] --> B["1. Unclipped 32-Bit<br/>Float Decode"]
    B --> C["2. Cutoff Detective<br/>(Spots Fake 320k & YT DRC)"]
    C --> D["3. Deterministic Audio-DLSS<br/>(Apollo Highs + Opus Stereo)"]
    D --> E["4. Passband Lock &<br/>2.9 ms Anti-Bleed Shield"]
    E --> F["CDJ-Safe 24-Bit WAV / AIFF<br/>(-0.3 dBTP + Cover Art)"]
```

- **Original audio stays locked:** A 1025-tap complementary Kaiser filter keeps every surviving kick, bassline, synth, and vocal bit-exact below the cutoff.
- **Zero unnecessary processing:** Intact `20 kHz` masters automatically bypass AI; matching formats (`MP3 → MP3`, `WAV → WAV`) pass through bit-exact.
- **100% private & local:** Runs exclusively on your own computer (`127.0.0.1` loopback with strict Host/Origin CSRF guards, `http(s)`-only URL validation, and SHA-256-verified neural weights). No accounts, no cloud servers, no tracking.

---

## Download ForMyDJ (Small & Easy)

| What you download | Size | Notes |
|---|---|---|
| **macOS App (`ForMyDJ-macOS-*.zip`)** | **~1.7 MB** | Double-click desktop app (`ForMyDJ.app`); Audio-DLSS is auto-enabled |
| **Python Package (`formydj`)** | **~74 KB** | Cross-platform CLI + local web UI for macOS, Windows, and Linux |
| **Audio-DLSS Neural Model (`Apollo`)** | **63 MB** | Downloaded *once* on demand (SHA-256 verified) only when restoring compressed audio |
| **`research/` folder** | **0 B downloaded** | Read on GitHub only — excluded from every release & ZIP archive |

### macOS desktop app

Use the latest macOS app release. This is the fastest download path for Mac users:

1. Open the [latest release](https://github.com/sloppamadewithlove/ForMyDJs/releases/latest).
2. Download `ForMyDJ-macOS-*.zip` (~1.7 MB).
3. Unzip it and move `ForMyDJ.app` to `/Applications`.
4. Install the two local media tools once:

```bash
brew install ffmpeg yt-dlp
```

5. Open `ForMyDJ.app` (on first launch, right-click → **Open** if macOS prompts for an unidentified developer).

Audio-DLSS 24-bit WAV/AIFF restoration is **auto-enabled**. On your first lossy-to-WAV/AIFF conversion, ForMyDJ automatically finds your local Python audio runtime (or creates a small isolated runtime under `~/Library/Application Support/ForMyDJ/venv`) and downloads the verified 63 MB `Apollo` model once.

The app checks GitHub for newer releases and shows an update banner when a newer version is available.

### Windows and Linux (and macOS CLI)

ForMyDJ works across **Windows, Linux, and macOS** via Python (3.9–3.12), giving you both the CLI (`formydj`) and the full local browser UI (`formydj serve`). Audio-DLSS is **included and auto-enabled by default**:

```bash
# macOS
brew install ffmpeg yt-dlp
pip install "git+https://github.com/sloppamadewithlove/ForMyDJs.git"

# Windows (with Scoop or winget)
scoop install ffmpeg yt-dlp
pip install "git+https://github.com/sloppamadewithlove/ForMyDJs.git"

# Linux (uses PyTorch's lean CPU wheels to keep disk size small)
sudo apt-get install ffmpeg
pip install yt-dlp
pip install --extra-index-url https://download.pytorch.org/whl/cpu "git+https://github.com/sloppamadewithlove/ForMyDJs.git"
```

Verify your install and launch the UI:

```bash
formydj setup
formydj serve   # opens the local UI at http://127.0.0.1:8765
```

Or convert straight from the terminal with `formydj url ...` / `formydj file ...`.

### Source-code users

Use the repo source, CLI, or Docker paths below. Docker is only for people who
want an isolated development/source-code environment. Regular app users do not
need Docker.

The GitHub **Code -> Download ZIP** button downloads the source code (without the `research/` folder), not a
ready-to-use desktop app. Mac users should use the release ZIP above. Windows
and Linux users should use the `pip` install above.

## What ForMyDJ Does

Paste a SoundCloud or YouTube link, choose WAV, AIFF, or MP3, pick an output folder, and ForMyDJ downloads, converts, tags, warns about common quality issues, and saves the finished track locally. Local audio files can also be converted and cleaned up.

This project is for music you are authorized to access. It does not bypass DRM, paywalls, private accounts, or platform restrictions.

- Downloads one SoundCloud or YouTube link at a time with `yt-dlp`.
- Processes up to 3 active jobs while keeping an unlimited queue.
- Converts output to WAV, AIFF, or 320 kbps MP3 with `ffmpeg`.
- Smart-matches the output format to the source: paste an MP3 link → MP3, drop a WAV file → WAV. Pre-download probe inspects the source codec and flips the format dropdown automatically; you can still override before pressing Download.
- Bit-exact passthrough when the source already matches the chosen format (no re-encode, no quality loss for MP3→MP3 or WAV→WAV).
- Upgrades lossy-to-WAV and lossy-to-AIFF exports into CDJ-safe 24-bit `0x0001` PCM WAV (`pcm_s24le`) and 24-bit `FORM/AIFF` (`pcm_s24be`, with ID3v2 tags + embedded cover art), applying `-0.3 dBTP` 4x lookahead true-peak headroom and auto-enabled Audio-DLSS restoration (including YouTube DRC exclusion and Opus CELT spatial repair). Passthrough copies keep the source rate and depth.
- Trims leading and trailing digital silence on conversions.
- Preserves useful metadata and writes clean filenames as `Song Title - Artist`.
- Warns when lossless output is created from a lossy source.
- Warns about long tracks, mono audio, low-bitrate sources, and incomplete metadata.
- Estimates musical key locally as helpful metadata, not guaranteed truth.
- Stores compact processing metadata under `~/Library/Application Support/ForMyDJ`.

## Requirements

For regular Mac users:

- macOS 12 or newer.
- `ForMyDJ.app` from the GitHub release page.
- `ffmpeg` and `yt-dlp`, installed once on the Mac for current releases.

For source-code installs:

- Python 3.9 through 3.12.
- Xcode Command Line Tools, only if you are building the desktop wrapper.
- Docker Desktop, only if you choose the optional Docker path.
- Windows users need `ffmpeg` and `yt-dlp` from Scoop, winget, or another
  package manager until a Windows desktop package exists.

## Security And Privacy

ForMyDJ runs **100% locally on your own computer** — it does not use a hosted backend, accounts, API keys, passwords, cloud credentials, or telemetry.

Local security protections built into the engine:
- **Loopback-only server (`127.0.0.1`):** Not exposed to your local network or the internet.
- **Anti-CSRF & DNS-rebinding guards:** Rejects untrusted `Host` headers and cross-origin `POST` requests (`403 Forbidden`), plus strict `Content-Security-Policy`, `X-Frame-Options: DENY`, and `X-Content-Type-Options: nosniff` headers.
- **Strict URL validation:** Only `http://` and `https://` links are accepted (blocks `file://` and CLI flag injection).
- **Tamper-checked neural weights:** Pretrained models (`Apollo` / `MPASCNet`) are verified against pinned **SHA-256** digests and loaded with `weights_only=True`.
- **Safe path isolation:** Static file serving blocks directory traversal, and clearing temporary cache never deletes your verified models or audio runtime.

Do not put secrets in issue reports or PRs. A Gitleaks security workflow scans pushes and pull requests automatically; see [CONTRIBUTING.md](CONTRIBUTING.md) for contributor guidelines.

## Why ForMyDJ Needs These Pieces

ForMyDJ uses three local pieces:

| Piece | Plain-English job |
|---|---|
| ForMyDJ | The app window, queue, format choices, filenames, metadata cleanup, update notice, and DJ-specific warnings |
| `yt-dlp` | Gets the authorized audio stream and metadata from SoundCloud or YouTube |
| `ffmpeg` / `ffprobe` | Reads audio details and converts the file to MP3, WAV, or AIFF |

The app does not use these tools to bypass private tracks, paywalls, DRM, or
platform restrictions. It only processes links and files you are allowed to use.

Docker is **not required** for normal users. Docker is only for developers,
testers, and people running the source-code ZIP who want one isolated
environment that already contains Python, `ffmpeg`, and `yt-dlp`.

## Public Release Strategy

ForMyDJ is meant to be easy for DJs and non-technical users. The intended
public download flow today is the macOS release ZIP, not the source-code ZIP
and not Docker.

- Current release flow: users download `ForMyDJ.app` and install `ffmpeg` /
  `yt-dlp` once with Homebrew.
- Current Windows/Linux flow: users install the CLI from source with Python
  plus local `ffmpeg` and `yt-dlp`.
- Target release flow: users download only `ForMyDJ.app`; the app release
  bundles the tested media tools it needs.
- Future Windows release flow: users download a portable ZIP containing
  `ForMyDJ.exe` and bundled media tools.
- Developer flow: source-code users can run the Python CLI, browser mode, or
  Docker environment.

This keeps regular users on the simplest path while preserving source-code and
Docker workflows for contributors.

## Install For Regular Mac Users

1. Install Homebrew if your Mac does not have it yet:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

Homebrew is the installer used here to install the two media tools below.

2. Install the media tools:

```bash
brew install ffmpeg yt-dlp
```

3. Download the app:

- Open the [latest release](https://github.com/sloppamadewithlove/ForMyDJs/releases/latest).
- Download `ForMyDJ-macOS-*.zip`.
- Unzip it and move `ForMyDJ.app` to `/Applications`.

4. Open the app:

- Right-click `ForMyDJ.app`.
- Click **Open**.
- macOS may ask once because the app is from GitHub.

5. Pick an output folder in the app, paste a SoundCloud or YouTube link, choose
MP3/WAV/AIFF, and click **Download**.

## Developer And Source Installs

### GitHub ZIP download

If you use GitHub's **Code → Download ZIP** button, that ZIP contains the
ForMyDJ source code, Docker setup, Python package metadata, scripts, tests, and
docs. It does **not** contain Python, Docker Desktop, `ffmpeg`, `yt-dlp`, or a
prebuilt macOS app.

Most regular users should not use the repo ZIP. They should download the
`ForMyDJ-macOS-*.zip` file from the release page instead.

If you do use the repo ZIP, choose one source-code path:

**Option A: run from source with Python**

```bash
brew install ffmpeg yt-dlp
python3 -m pip install .
formydj serve
```

Then open:

```text
http://127.0.0.1:8765
```

**Option B: run from source with Docker**

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/).
2. Download the repo ZIP from GitHub and unzip it.
3. Open a terminal in the unzipped `ForMyDJ` folder.
4. Run:

```bash
docker compose up --build
```

Then open:

```text
http://127.0.0.1:8765
```

Docker downloads a Python runtime, installs `ffmpeg`/`ffprobe`, installs
`yt-dlp`, installs ForMyDJ, and writes finished files to `./downloads` on your
computer. This keeps the media tools inside the container so users do not need
to install Homebrew packages just to try the browser UI, but it is more
technical than the normal app install.

### Cross-platform CLI

```bash
# macOS
brew install ffmpeg yt-dlp
pip install "git+https://github.com/sloppamadewithlove/ForMyDJs.git"

# Linux (Debian/Ubuntu)
sudo apt-get install ffmpeg
pip install yt-dlp
pip install "git+https://github.com/sloppamadewithlove/ForMyDJs.git"

# Windows (with Scoop)
scoop install ffmpeg yt-dlp
pip install "git+https://github.com/sloppamadewithlove/ForMyDJs.git"
```

Then:

```bash
formydj url 'https://soundcloud.com/artist/track'
formydj file ~/Downloads/track.mp3
formydj --help
```

If you downloaded the repo as a ZIP instead of installing from Git, unzip it,
open a terminal in the `ForMyDJ` folder, install the system tools above, then
run:

```bash
pip install .
formydj version
```

### Build the macOS app yourself

The release ZIP is different from the repo ZIP. The release ZIP contains a
prebuilt `ForMyDJ.app`. The repo ZIP contains source code. If you want to build
the app yourself from source:

```bash
git clone https://github.com/sloppamadewithlove/ForMyDJs.git
cd ForMyDJs
brew install ffmpeg yt-dlp
./scripts/build-macos-app.sh
open dist/ForMyDJ.app
```

The app starts a local engine at `http://127.0.0.1:8765` inside its own window. Finished files are saved to the folder you choose on first launch — ForMyDJ does not pick one for you.

See [docs/WRAPPER_APPS.md](docs/WRAPPER_APPS.md) for how the macOS wrapper works and the current Windows/Linux wrapper status.

### Ask your AI assistant to install it for you

Source-code users can paste this into any AI assistant with shell access
(Claude Code, Codex, Gemini CLI, Cursor, etc.):

> Install ForMyDJ for me. The install instructions are at https://github.com/sloppamadewithlove/ForMyDJs — use the cross-platform CLI path appropriate for my OS, then verify with `formydj version`.

Skill manifests for the major AI agents are in `skills/` (see [skills/README.md](skills/README.md)).

## CLI Quick Reference

| Command | What it does |
|---|---|
| `formydj url <link>` | Download + convert a SoundCloud/YouTube link |
| `formydj file <path>` | Convert a local audio file |
| `formydj probe <link>` | Inspect metadata + codec without downloading |
| `formydj serve` | Launch the local web UI on port 8765 |
| `formydj setup` | Verify tools, ready Audio-DLSS, and clean old model caches |
| `formydj version` | Print installed version |
| `formydj check-update` | Check GitHub for a newer release |

Common flags: `--format auto\|mp3\|wav\|aiff` (default `auto` matches source), `--restore` / `--no-restore` (Audio-DLSS 24-bit WAV/AIFF is auto-enabled for WAV/AIFF; `--no-restore` switches to plain 16-bit), `--engine auto\|apollo\|mpascnet`, `--output DIR` (default is the current working directory), `--json` for machine-readable output.

## Auto-Update

ForMyDJ checks GitHub on launch for new releases (cached 6 hours, no telemetry — just one anonymous request to `api.github.com/repos/sloppamadewithlove/ForMyDJs/releases/latest`).

When an update is available:

- **macOS app**: a banner appears at the top of the window with a download link straight to the GitHub release zip.
- **CLI**: run `formydj check-update` to see the latest version and release URL.

To install the update:

```bash
# CLI users
pip install -U "git+https://github.com/sloppamadewithlove/ForMyDJs.git"

# macOS app users
# Download ForMyDJ-macOS-*.zip from the release page, unzip, drag into /Applications.
```

Every tagged release on GitHub is built automatically by a workflow: it produces a `ForMyDJ-macOS-X.Y.Z.zip` (signed-friendly `ditto` archive that preserves macOS metadata) plus a Python wheel + sdist, all attached to the release.

## Browser Mode

You can also run the same local app in a browser without building the macOS wrapper:

```bash
./scripts/run-local.sh
# or
formydj serve
```

Then open:

```text
http://127.0.0.1:8765
```

## Docker

Docker is optional. It is useful for developers, testers, and source-code ZIP
users who want a known-good environment without changing their Mac's installed
media tools.

The Docker image includes Python 3.12, `ffmpeg`, `ffprobe`, and `yt-dlp`.
Finished files are written to `./downloads` on the host:

```bash
docker compose up --build
```

Then open:

```text
http://127.0.0.1:8765
```

In Docker, the app uses `/downloads` as the selected output folder because a
container cannot open the native macOS folder picker.

## What Gets Downloaded And Why

| Path | What the user downloads | Why it is needed |
|---|---|---|
| macOS app install | `ForMyDJ-macOS-*.zip`, `ffmpeg`, and `yt-dlp` | Smallest normal user setup: app plus the two media tools it calls |
| Repo ZIP | Source code, Dockerfile, Compose file, Python package metadata, scripts, docs, tests | Lets developers or advanced users run ForMyDJ from source |
| Docker | `python:3.12-slim`, Debian `ffmpeg`/`ffprobe`, Python `yt-dlp`, ForMyDJ package | Optional source-code environment that avoids local media-tool setup |
| CLI install | ForMyDJ Python package plus OS-installed `ffmpeg` and `yt-dlp` | Runs `formydj` directly on macOS, Linux, or Windows |
| macOS release ZIP | Prebuilt `ForMyDJ.app` wrapper | Gives Mac users a double-clickable UI; media tools still need to exist on the Mac |

`ffmpeg` does the actual audio conversion/probing. `yt-dlp` fetches authorized
SoundCloud/YouTube media and metadata. ForMyDJ is the workflow layer around
those tools: queueing, format choice, metadata cleanup, warnings, and the UI.

Windows and Linux desktop wrappers are not shipped yet. The intended Windows release is a portable ZIP containing `ForMyDJ.exe` plus bundled media tools. Until that exists, Windows/Linux users should use the CLI/source path.

## How To Use

1. Click the **Folder** chip and choose where finished files should land. ForMyDJ does not pick a default — you designate the folder, and the Download button stays disabled until one is chosen.
2. Pick an output format: WAV, AIFF, or MP3. The dropdown auto-flips to match the source after you paste a link or drop a file — adjust manually only if you want a different target.
3. Paste a SoundCloud or YouTube link and press Download.
4. Or drag local audio files into the drop zone (still requires a chosen output folder).
5. Watch the queue for progress, warnings, errors, and finished file paths. The pulsing tab on the right edge appears whenever an error is logged — click to see what happened.

ForMyDJ saves completed audio directly in the folder you chose. It keeps temporary working files out of the repo and removes temporary download files after conversion.

## Quality Notes & Audio-DLSS 24-Bit WAV / AIFF Restoration

Plain container re-wrapping does not recover lost detail, generative noise-diffusion models randomize instrument timbres, and naive `ffmpeg pcm_s24le` writes `0xFFFE` (`WAVE_FORMAT_EXTENSIBLE`) headers that fail on Pioneer CDJs (`E-8305`). ForMyDJ includes an **auto-enabled 6-stage Audio-DLSS pipeline** in `app/restoration.py` (**97.59%** accuracy on SoundCloud 160k AAC and **97.69%** accuracy on YouTube Opus vs. real store-bought studio masters — see the full plain-English write-up in [`research/`](research/README.md)):

1. **Unclipped Float Decode & Clean Source Selection:** Excludes YouTube DRC ("Stable Volume") streams when clean streams exist, decodes lossy audio directly to 32-bit float (using native float Opus + 28-bit SoXR resampling on 48 kHz YouTube tracks to rescue `+0` to `+2 dBTP` intersample overshoots), and scans active windows across the track to separate low-passed rips (`<= 18.0 kHz` or low-Nyquist `22/32 kHz`) from intact `20 kHz` masters.
2. **Deterministic Music Sub-Band Prediction (`Apollo`):** Intact `20 kHz` masters bypass neural synthesis untouched. Low-passed files run deterministic `44.1 kHz` band-split music restoration (`Apollo` on Apple Metal `MPS` / `CUDA`, with an in-memory LAME codec-domain conditioning bridge for Fake-320 / AAC / Opus transcodes; `MPASCNet` fallback on CPU).
3. **Anti-Bleed Co-Envelope Lock & Spatial Stereo Repair:** A 1025-tap complementary linear-phase Kaiser FIR locks `0 -> cutoff` to the decoded passband without altering surviving instruments, while asymmetric inter-hit anti-bleed gating suppresses hiss bleed on quiet passages, quadrature stereo synthesis restores collapsed `>15.2 kHz` YouTube Opus stereo width, and L/R coherence clamping (`rho >= 0.35`) protects club mono systems. (Note: deterministic synthesis reconstructs time-locked upper harmonics from surviving overtones and rescues codec decode overshoots; it cannot recover discarded original studio phase or undo clipping baked into an upstream master.)
4. **CDJ-Safe 24-Bit `0x0001` WAV & `FORM/AIFF` Export:** Applies 4x-oversampled `-0.3 dBTP` lookahead de-overshoot limiting and deterministic 24-bit TPDF dither, writing either a canonical `0x0001` `WAVE_FORMAT_PCM` WAV (`pcm_s24le`) or a canonical uncompressed `FORM/AIFF` (`pcm_s24be`, losslessly muxed with ID3v2 tags and cover art) with bit-identical 24-bit audio samples across both containers. Pretrained weights (`63 MB` Apollo) download once on demand with SHA-256 verification (`weights_only=True`); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Example SoundCloud / MP3-to-24-bit WAV & AIFF verification:

```bash
formydj url "https://soundcloud.com/higherstatesmusic/roger-martinez-wanna-be-with-you-roger-martinez-healing-darkness-remix-1" --format aiff --output ./crate
formydj url "https://soundcloud.com/higherstatesmusic/roger-martinez-wanna-be-with-you-roger-martinez-healing-darkness-remix-1" --format wav --output ./crate
```

The best available path is:

1. Use the original WAV/AIFF if the platform officially exposes it.
2. Otherwise use the best available audio stream (or `--format aiff` / `--format wav` when preparing lossy tracks for club playback).
3. Avoid lossy-to-lossy re-encoding.

## Project Structure

```text
app/
  config.py          Shared runtime settings and application paths
  tooling.py         External media-tool discovery and command execution
  updates.py         GitHub release checks and cache
  audio_analysis.py  Key, BPM, waveform, and decode pipeline
  media.py           Source probing, metadata, passthrough, and conversion
  restoration.py     Unclipped float decode, Audio-DLSS high-band splice, and 24-bit WAV/AIFF writers
  jobs.py            Shared CLI/HTTP job lifecycle and report persistence
  http_api.py        Static-file server and local JSON API
  server.py          Stable `python -m app.server` launcher
  cli.py             `formydj` CLI entry point
  static/            Browser UI used by both browser mode and the macOS wrapper
scripts/
  build-macos-app.sh Build the WebKit-based macOS app wrapper
  run-local.sh       Run the local browser app
skills/
  README.md          Universal install guide for AI agents
  claude/SKILL.md    Claude Code skill manifest
  codex/AGENTS.md    Codex / generic agent guidance
  gemini/skill.toml  Gemini CLI skill manifest
pyproject.toml       Installable Python package (exposes `formydj` CLI)
research/            Plain-English Audio-DLSS research & benchmarks (GitHub web only; excluded from downloads)
docs/SPEC.md         Product and technical spec
docs/ARCHITECTURE.md Dependency direction and module ownership
docs/WRAPPER_APPS.md Desktop wrapper architecture and platform status
```

The Python engine is the single application core. The `formydj` CLI calls it
directly, while browser mode and the macOS WebKit wrapper both serve the same
static UI over its local HTTP API. Platform wrappers are intentionally thin so
product behavior does not fork between desktop implementations.

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the dependency layers,
module ownership rules, and the rationale for the build-free browser boundary.

## Development

Run locally:

```bash
./scripts/run-local.sh
```

Check Python syntax and tests:

```bash
python3 -m compileall -q app
python3 -m pytest -q
```

Build the macOS wrapper:

```bash
./scripts/build-macos-app.sh
```

Generated files such as `dist/`, `.build/`, `DerivedData/`, `__pycache__/`, logs, and `.DS_Store` are ignored by Git.

## Contributing

Issues and pull requests are welcome. Useful contributions include:

- More reliable source adapters.
- Better metadata extraction and tagging.
- Clearer quality warnings.
- UI improvements that keep the workflow fast.
- Tests around filename cleanup, warning generation, metadata reports, and job behavior.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the contribution workflow.

## License

ForMyDJ is open source under the [MIT License](LICENSE).
