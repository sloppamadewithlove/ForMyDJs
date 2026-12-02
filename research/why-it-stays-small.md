# How We Kept ForMyDJ Tiny & Easy to Download

Most AI audio tools force you to download a giant **2 GB to 5 GB** installer before you can even open the app. We designed ForMyDJ so it stays **tiny, fast to download, and easy to run on macOS, Windows, and Linux** — with Audio-DLSS **auto-enabled**!

---

## Where Every Megabyte Goes

| Piece | Size | When Does It Download? | Why It's Built This Way |
|---|---:|---|---|
| **macOS App (`ForMyDJ-macOS-*.zip`)** | **~1.7 MB** | When you click Download on GitHub Releases | Uses macOS's built-in WebKit window instead of shipping a 250 MB copy of Chrome (Electron)! |
| **Python Package (`formydj`)** | **~60 KB** | When you run `pip install` (macOS / Windows / Linux) | Pure, clean Python code (`app/` is only ~600 KB total on disk). |
| **This `research/` Folder** | **0 Bytes** | **Never downloaded!** (Read right here on GitHub) | Excluded from `ForMyDJ.app`, Python wheels/tarballs (`MANIFEST.in`), and GitHub's Download ZIP (`.gitattributes` `export-ignore`). |
| **Apollo Music Brain (`apollo_music.bin`)** | **63 MB** | Downloaded *once* on first compressed WAV/AIFF restore | Stored in your local cache (`~/Library/Application Support/ForMyDJ/models/`), verified with a **SHA-256** fingerprint so it can never be tampered with. We deleted our old **218 MB** `UniverSR` prototype! |
| **Audio Math Runtime (`numpy`, `scipy`, `torch`)** | **~250–350 MB** | Installed once (reuses your existing Python if you already have it!) | On Linux and Docker we pull PyTorch's **lean CPU wheels** instead of a giant ~2.5 GB NVIDIA CUDA toolkit. On Apple Silicon Macs, standard PyTorch is already small and includes Metal GPU acceleration! |

---

## How We Keep It Automatic Across Operating Systems

- **macOS Desktop App (`ForMyDJ.app`):**
  1. Download the ~1.7 MB zip from [GitHub Releases](https://github.com/sloppamadewithlove/ForMyDJs/releases/latest) and drag `ForMyDJ.app` into `/Applications`.
  2. Install `ffmpeg` and `yt-dlp` once via Homebrew (`brew install ffmpeg yt-dlp`).
  3. On launch, `ForMyDJ.app` automatically finds any Python on your Mac that already has `numpy`, `scipy`, and `torch`. If your Mac doesn't have them yet, ForMyDJ automatically creates a small private runtime inside `~/Library/Application Support/ForMyDJ/venv` on your first WAV/AIFF restoration — no messy system changes!

- **Windows, Linux, and macOS Terminal / Browser UI:**
  - Running `pip install "git+https://github.com/sloppamadewithlove/ForMyDJs.git"` automatically installs ForMyDJ **plus** its Audio-DLSS dependencies.
  - On Linux, adding `--extra-index-url https://download.pytorch.org/whl/cpu` keeps the PyTorch download small (~200 MB instead of ~2.5 GB).
  - Run `formydj setup` anytime to verify your tools, make sure Audio-DLSS is ready, and clean up any old unused model caches.
  - Run `formydj serve` to open the exact same DJ dashboard in any web browser at `http://127.0.0.1:8765`!

---

## How `research/` Stays "Read Online Only"

Three separate filters make sure nobody has to waste disk space downloading these research notes:

1. **macOS App Builder (`scripts/build-macos-app.sh`):** Copies *only* `app/` and the app icon into `ForMyDJ.app`.
2. **Python Packaging (`pyproject.toml` + `MANIFEST.in`):** Explicitly prunes `research/`, `docs/`, `assets/`, and `scripts/` from both `.whl` and `.tar.gz` packages.
3. **GitHub Archive Filter (`.gitattributes`):** Marks `research/ export-ignore`, so even clicking **Code → Download ZIP** on GitHub leaves `research/` out!

---

[← Back to Audio-DLSS Research Home](README.md)
