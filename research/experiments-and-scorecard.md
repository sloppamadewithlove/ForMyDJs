# Our Lab Experiments & Real Test Scores

We didn't guess whether Audio-DLSS worked — we ran **hundreds of measurements** comparing compressed SoundCloud and YouTube downloads against **real, store-bought uncompressed studio AIFF masters** of the exact same tracks!

Every score below was measured on real full-length electronic / house / progressive DJ tracks (including held-out test tracks that we never tuned parameters on, so we couldn't "cheat the test").

<p align="center">
  <img src="audio-dlss-v4-benchmark.png" alt="Audio-DLSS v4 10-Dimension Benchmark vs Studio Master AIFF" width="760" />
</p>

---

## How We Graded Every Track (The 10 Musical Dimensions)

Instead of using just one blurry score, we graded every converted song on **10 separate things a DJ and music producer actually care about** (0% to 100%, where 100% = indistinguishable from the real store-bought studio master):

1. **Quality** — Overall clarity and spectral fidelity across the full `20 Hz – 20 kHz` range.
2. **Mixing** — Balance between bass, mids, vocals, and top-end air.
3. **Mastering** — True-peak safety (zero `+dBTP` clipping spikes!) and proper loudness.
4. **Sound Design & Space** — Left/right stereo width and spatial depth (especially in the highs).
5. **Groove & Micro-Timing** — Exact drum onset timing (zero lag, zero smeared transients).
6. **Structure & Arrangement** — Exact track length and section energy (zero missing beats or clock drift).
7. **Instruments Quality** — Clean synths, vocals, and harmonic overtones without fake metallic ringing.
8. **Drums Quality** — Crisp kicks, snares, and hi-hats matching the real master rhythm.
9. **No Bleeding** — Silence stays silent! Zero AI hiss leaking into quiet gaps, vocals, or breakdowns.
10. **No Musical Artifacts** — Zero codec "birdies," whistling, clicking, or weird robotic warbles.

---

## Scorecard 1: SoundCloud (`160 kbps` AAC → 24-Bit WAV/AIFF)

<p align="center">
  <img src="audio-dlss-soundcloud-scorecard.png" alt="SoundCloud 160k AAC Audio-DLSS 10-Dimension Scorecard" width="760" />
</p>

SoundCloud streams compress studio masters by **89%** and chop off everything above **`~16 kHz`**. Look at how our engine improved across versions — measured on **held-out test tracks** (*PAWSA — WORLDWIDE* and *Orange Gardens*) plus *Roger Martinez — Wanna Be With You (Healing Darkness Remix)*:

| Musical Dimension | Raw SoundCloud Stream | Audio-DLSS v2 (Early) | Audio-DLSS v3 | **Audio-DLSS v4 (Shipped)** |
|---|---:|---:|---:|---:|
| **Overall (Held-Out Tracks)** | **89.99%** | **90.34%** | **97.59%** | **97.59%** |
| Quality | 87.16% | 93.02% | 98.24% | **97.96%** |
| Mixing | 76.95% | 94.99% | 97.84% | **97.53%** |
| Mastering (Zero Clipping) | 89.47% | 89.11% | 97.80% | **97.02%** |
| Sound Design & Space | 96.22% | 96.42% | 98.34% | **98.42%** |
| Groove & Micro-Timing | 95.43% | 97.55% | 95.71% | **97.00%** |
| Structure & Arrangement | 99.92% | 99.92% | 99.81% | **99.84%** |
| Instruments Quality | 89.78% | 96.18% | 94.47% | **95.28%** |
| Drums Quality | 90.06% | 96.65% | 96.47% | **96.85%** |
| **No Bleeding (Quiet Gaps)** | 99.97%* | 58.80% *(bug!)* | 96.01% | **96.05%** |
| **No Musical Artifacts** | 75.00% | 98.48% | 100.00% | **100.00%** |

*\*Why did Raw SoundCloud score 99.97% on "No Bleeding"? Because SoundCloud deleted the entire top band — dead silence can't bleed! Our v2 prototype brought the highs back (`Mixing: 76.95% → 94.99%`), but let faint hiss bleed between hi-hat hits (`58.80%`). In v3/v4, our `2.9 ms` asymmetric anti-bleed shield fixed it completely (`96.05%`) while keeping the sparkling highs AND hitting **`100.00%`** artifact-free!*

---

## Scorecard 2: YouTube (`Opus 251`, `48 kHz` → 24-Bit WAV/AIFF)

YouTube was a totally different puzzle! YouTube's `251` Opus stream keeps real highs up to `20 kHz` — so at first our v3 engine said *"Hey, highs exist, skip AI!"* and only got **`94.24%`**.

When we zoomed in with a spectral microscope, we found **three hidden YouTube/Opus flaws**:
1. YouTube's "Stable Volume" (`-drc`) stream was quietly squashing dynamics.
2. Opus's `eBand 20` spectral folding (`16.2–20.4 kHz`) was leaking faint noise into quiet gaps (`No Bleeding: 68.11%`).
3. Opus's Intensity Stereo collapsed wide left/right cymbals toward mono above `15.2 kHz` (`Sound Design & Space: 91.62%`).

Look what happened once we built **Audio-DLSS v4** (measured across **6 full-length tracks** against their real store-bought studio AIFF masters):

| Musical Dimension | Raw YouTube Opus | Audio-DLSS v3 (Before YT Fix) | **Audio-DLSS v4 (Shipped)** | Jump vs. Raw YouTube |
|---|---:|---:|---:|---:|
| **Overall Score** | **92.61%** *(5 tracks)* | **94.24%** *(5 tracks)* | **97.69%** *(6 tracks)* / **97.62%** *(5 tracks)* | **+5.01 pts** |
| Quality | 98.47% | 98.13% | **98.24%** | Preserved |
| Mixing | 97.43% | 97.34% | **97.38%** | Preserved |
| **Mastering (Zero Clipping)** | 79.74% | 98.85% | **98.75%** | **+19.01 pts!** |
| **Sound Design & Space** | 91.62% | 91.68% | **96.69%** | **+5.07 pts!** |
| Groove & Micro-Timing | 97.08% | 97.03% | **97.05%** | Preserved |
| Structure & Arrangement | 99.62% | 99.46% | **99.47%** | Preserved |
| Instruments Quality | 97.54% | 97.46% | **96.77%** | Preserved |
| Drums Quality | 97.01% | 96.89% | **96.88%** | Preserved |
| **No Bleeding (Quiet Gaps)** | 68.11% | 67.01% | **96.60%** | **+28.49 pts!** |
| No Musical Artifacts | 99.49% | 98.59% | **99.10%** | Preserved |

And best of all: when we re-ran the SoundCloud benchmark on v4, SoundCloud stayed locked at **`97.59%`** — **zero regression**!

---

## 5 Cool Scientific Discoveries We Made Along the Way

### 1. Why "Averaging" AI Models Sound Muffled
If you train an AI using plain waveform-difference math (`L1/L2 reconstruction loss`), the AI plays it safe by outputting the *average* of all possible hi-hat textures. Averaging sparkly cymbals turns them into dull mush — in academic listening tests (`AEROMamba`), averaged AI actually scored **worse than raw MP3**! That's why we paired deterministic band-split prediction (`Apollo`) with psychoacoustic slope matching and crisp `2.9 ms` transient gating instead of blurry averaging.

### 2. Why Common AI Benchmarks Were Literally Blind to Cymbals!
When we inspected popular audio AI evaluation tools (`fadtk`), we caught a shocking bug in the research world: `VGGish` stops listening at `7.5 kHz`, `MS-CLAP` stops at `8.0 kHz`, and even `LAION-CLAP 48kHz` hard-caps its ear at **`14,000 Hz`**! That means standard AI benchmarks literally *could not hear* the `16–20.5 kHz` air we were restoring. So we built our own full-spectrum `20 Hz – 20.5 kHz` 10-dimension lab harness.

### 3. Why We Threw Away a 218 MB Model (`UniverSR`) for a 63 MB Model (`Apollo`)
Our very first prototype tried `UniverSR` (`218 MB`). On Apple Silicon `MPS`, it overflowed `FP16`, fell back to CPU, and took **18 minutes**! Switching to **`Apollo` (`63 MB`)** made it **3.5× smaller**, **20× faster** (`4.6×` real-time on Apple Metal `MPS`), 100% deterministic (zero random noise), and dramatically more accurate for music!

### 4. The Volume-Knob Illusion (`2.5 dB` Trick)
Early on, our `-1.0 dBTP` safety ceiling turned a loud SoundCloud track down by `2.45 dB` compared to a clipped MP3. Because human ears automatically think louder = better, the unclipped AIFF sounded "softer" until you turned the volume knob up by `2.5 dB`! By upgrading Stage 6 to a **4×-oversampled `-0.3 dBTP` lookahead de-overshoot limiter**, ForMyDJ keeps **both** full club loudness *and* zero digital clipping.

### 5. Zero-Difference 24-Bit WAV vs. AIFF Verification
An independent code & audio audit verified all four paths (`SoundCloud → WAV`, `SoundCloud → AIFF`, `MP3 → WAV`, `MP3 → AIFF`), confirming:
- Canonical `0x0001` `WAVE_FORMAT_PCM` headers (zero Pioneer CDJ `E-8305` errors)
- Canonical uncompressed `FORM/AIFF` with embedded JPEG artwork and ID3v2 tags
- **0 sample difference across 44,281,856 audio samples** between WAV and AIFF exports!

---

## Honest Limits (What Audio-DLSS Can — and Cannot — Do)

We believe in being 100% honest with DJs:

- **What Audio-DLSS DOES:** Rescues clipped `+dBTP` peaks, strips YouTube "Stable Volume" DRC, scrubs MP3 drum pre-echo, deterministically rebuilds time-locked missing `14–20.5 kHz` instrument harmonics, fixes YouTube Opus quiet-gap noise and collapsed high-frequency stereo width, and exports Pioneer CDJ-safe 24-bit WAV/AIFF with tags & cover art.
- **What Audio-DLSS CANNOT do:** No math on Earth can recover the exact discarded studio phase from a file that was already deleted, or undo distortion that was permanently baked into an artist's original upload. If a store sells the official lossless WAV/AIFF master, buying the original lossless master is always 100%. Audio-DLSS is for getting the **closest possible club-ready quality (97.6%+)** when only a compressed stream or MP3 exists.

---

Next: **[How We Kept ForMyDJ Tiny & Easy to Download →](why-it-stays-small.md)**
