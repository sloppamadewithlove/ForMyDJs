# Audio-DLSS Research & Accomplishments

> **Note:** You can read everything in this folder right here on GitHub! You **do not** need to download it — we configured ForMyDJ so this `research/` folder is automatically left out of `ForMyDJ.app`, Python package installs, and GitHub's **Download ZIP** file to keep your computer clean and fast.

---

## Wait… What Is Audio-DLSS? (Explain It Like I'm 10!)

Have you ever seen how modern video games use **DLSS** (Deep Learning Super Sampling)?
A game draws a smaller, lower-detail picture (like **720p**) so it loads fast, and then a smart AI fills in the tiny sharp edges so it looks like crisp **4K** — *without* inventing weird extra objects that weren't in the game.

**Audio-DLSS does the exact same thing, except for music!**

When websites like SoundCloud or YouTube stream a song — or when a song gets saved as a small MP3 file — they shrink the file by **85% to 90%** so it loads fast over Wi-Fi. To make it that small, they secretly do four things to the music:

1. **They chop off the sparkling "top air"** (the ultra-high shimmer on hi-hats and cymbals above ~14–16 kHz).
2. **They create loud clipping spikes** when the compressed file is played back, making loud drum kicks hit the ceiling and distort.
3. **They squish stereo width on the highest notes** (especially YouTube's Opus format above 15.2 kHz, where wide left/right cymbals collapse toward the center and quiet gaps get noisy).
4. **They add ghostly "pre-echo"** (a tiny fuzzy swoosh right *before* a sharp drum hit).

If you use a regular converter (`MP3 → WAV`), it does **none** of the repair work. It just puts the exact same damaged, flat MP3 inside a bigger box! That's like taking a blurry thumbnail photo and pasting it onto a giant poster board — the file gets 10× bigger, and it still looks blurry.

**ForMyDJ's Audio-DLSS actually repairs the sound**, while keeping every single original kick, bassline, vocal, and synth **100% faithful** to the artist's real track.

```mermaid
flowchart LR
    A["Compressed Song<br/>(MP3 / SoundCloud / YouTube)"] --> B["1. Unclipped 32-bit<br/>Float Decode"]
    B --> C["2. Cutoff Detective<br/>(Spot Real vs Fake 320k)"]
    C --> D{"Are the Highs<br/>Chopped Off?"}
    D -- "Yes (MP3 / SoundCloud)" --> E["3. Echo Scrub +<br/>Apollo Music Brain"]
    D -- "No (YouTube Opus)" --> F["3b. Opus Quiet-Gate +<br/>Stereo Width Repair"]
    D -- "Already Clean 20 kHz" --> G["Skip AI!<br/>Keep 100% Untouched"]
    E --> H["4. Anti-Bleed Shield &<br/>Passband Lock"]
    F --> H
    G --> I["5. Safe -0.3 dBTP Ceiling<br/>+ 24-Bit Dither"]
    H --> I
    I --> J["Club-Ready 24-Bit WAV (0x0001)<br/>or 24-Bit AIFF + Cover Art"]
```

---

## Our Headline Accomplishments

We tested ForMyDJ Audio-DLSS head-to-head against **real, store-bought uncompressed studio AIFF masters** across **10 musical dimensions** (overall quality, mixing balance, mastering/clipping, stereo space, groove timing, song structure, instrument accuracy, drum punch, zero bleeding onto quiet parts, and zero weird AI artifacts).

| Source Platform | Plain Raw Stream vs. Real Studio Master | ForMyDJ Audio-DLSS v4 vs. Real Studio Master | Biggest Fixes |
|---|---:|---:|---|
| **SoundCloud** (`160 kbps` AAC) | **89.99%** | **97.59%** | Rebuilt chopped `16–20.5 kHz` air, fixed clipping, **100.0%** artifact-free, **96.05%** zero-bleed |
| **YouTube** (`Opus 251`, `48 kHz`) | **92.61%** | **97.69%** | Blocked YouTube "Stable Volume" DRC, fixed clipping (`79.7% → 98.8%`), restored `>15.2 kHz` stereo width (`91.6% → 96.7%`), silenced quiet-gap CELT noise (`68.1% → 96.6%`) |
| **Pioneer CDJ Safety** | Regular FFmpeg 24-bit WAV triggers **`Error E-8305`** | **100% CDJ-Safe** | Canonical `0x0001` `WAVE_FORMAT_PCM` WAV + uncompressed `FORM/AIFF` with **0 sample difference** across all 44+ million samples |
| **App Download Size** | Typical AI audio apps: **1–4 GB** | **`ForMyDJ.app`: ~1.7 MB zipped** | Neural model (`63 MB` Apollo) downloads once on demand with SHA-256 verification; `research/` takes **0 bytes** on your computer |

---

## Read the Full Story (Pick Any Page!)

1. **[How the 6-Step Audio-DLSS Machine Works](how-audio-dlss-works.md)** — A step-by-step tour inside every stage of `app/restoration.py`, why we refused random "hallucinating" AI models, and how we stopped Pioneer CDJs from throwing `Error E-8305`.
2. **[Our Lab Experiments & Real Test Scores](experiments-and-scorecard.md)** — The 5 big scientific discoveries we made, what went wrong on our first prototypes (and how we fixed them!), full 10-dimension scorecards for SoundCloud and YouTube, and an honest look at what Audio-DLSS can and cannot do.
3. **[How We Kept ForMyDJ Tiny & Cross-Platform](why-it-stays-small.md)** — How we shrunk the neural model from 218 MB down to 63 MB, kept the Mac app around 1.7 MB, auto-enabled Audio-DLSS across macOS / Windows / Linux, and kept this research folder out of your downloads.
