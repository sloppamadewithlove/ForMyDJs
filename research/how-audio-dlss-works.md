# Inside the 6-Step Audio-DLSS Machine

Think of ForMyDJ's Audio-DLSS engine (`app/restoration.py`) like a **6-station Lego repair factory**. Every time you export a compressed song (MP3, SoundCloud AAC, or YouTube Opus) into **WAV 24** or **AIFF 24**, the song rides down the conveyor belt through all 6 stations automatically.

Here is what happens at each station — in plain English!

---

## Station 1: The Clean Catcher (Unclipped 32-Bit Float Decode)

### The Problem
Normal converters decode an MP3 straight into a **16-bit integer** box. That box has a hard metal roof at `0.0 dBFS`. When a loud club kick drum gets compressed into MP3 and decoded back out, tiny mathematical ripples make the wave bounce *above* the roof (often **`+0.5` to `+2.0 dB`** too tall!). A normal 16-bit converter smashes the top of the kick flat against that roof, creating harsh crackling distortion.

Also, on **YouTube**, YouTube sometimes tries to serve a "Stable Volume" (`-drc`) stream that squashes the loud drops and pumps the quiet parts!

### What ForMyDJ Does
- **YouTube DRC Filter (`app/media.py`):** Automatically skips YouTube's squashed `-drc` / "Stable Volume" streams whenever a clean stream exists.
- **32-Bit Float Catch:** Decodes the song into **32-bit floating-point** numbers, which have practically *infinite* roof height. Those bouncing kick peaks are caught completely intact without getting smashed flat!
- **Unclipped Opus + 28-Bit SoXR Resampling:** YouTube Opus runs at `48,000 Hz` instead of CD/DJ standard `44,100 Hz`. Normal `libopus` secretly soft-clips loud peaks on decode. ForMyDJ uses FFmpeg's native float `opus` decoder plus ultra-clean **28-bit SoXR** resampling so the top octave stays razor-sharp.

---

## Station 2: The Cutoff Detective (Multi-Window Forensics)

### The Problem
Not all "320 kbps" MP3s are real! Sometimes someone takes a low-quality `128 kbps` MP3 (which had everything above `14–16 kHz` chopped off) and re-saves it as "320 kbps." The label says `320 kbps`, so a dumb app gets fooled.

On the flip side, a *real* `320 kbps` MP3 already has crisp highs all the way up to `20 kHz`. Running an AI high-frequency builder on a song that isn't missing highs would only risk messing up the real audio!

### What ForMyDJ Does
ForMyDJ scans active, loud moments across the whole song and measures the **true frequency cliff (`cutoff_hz`)** where the music suddenly drops off a cliff into silence:

- **Class A (`cutoff <= 18.0 kHz`, or old `22 kHz`/`32 kHz` files):** Highs are genuinely missing (like SoundCloud `160k` AAC, `128k` MP3, or fake-320 rips) → Send to the **Apollo Music Brain**!
- **Full-Band Lossy Opus (YouTube `251` Opus):** Real highs reach `20 kHz`, *but* Opus's CELT trick adds quiet-gap noise and squashes stereo width above `15.2 kHz` → Send to our **Opus CELT Precision Repair**!
- **Class B / C (Real clean `20 kHz` 320k MP3 or naturally warm acoustic track):** Nothing was chopped off → **Bypass AI completely** and preserve every real wave untouched!

---

## Station 3: The Ghost-Whisper Eraser (Pre-Echo Scrub & Sub-Bass Guard)

### The Problem
When an MP3 chops music into time blocks, a sharp snare or hi-hat hit can smear *backward in time* by about `15 milliseconds` (less than a blink of an eye). That creates a fuzzy "shhh-TACK!" whisper right before the drum hit — called **pre-echo**.

If you just slap a simple volume gate on the song to hide that whisper, you accidentally chop off smooth reverb tails and vocal echoes too!

### What ForMyDJ Does
- **Splits Drums from Melody (HPSS):** Separates vertical drum spikes (percussive) from horizontal musical notes/reverb (harmonic).
- **3GPP Energy-Slope Guard:** Only cleans the tiny `15 ms` window right before sharp drum spikes — and checks that the energy is genuinely rising into a drum hit, never chopping off a decaying chord or reverb tail! In our local M3 Max lab test, this removed **30.04 dB** of drum pre-echo while keeping smooth reverb pads completely safe.
- **Sub-Bass Phase Lock (`< 90 Hz`):** Deep club sub-bass has to stay dead-center and rock-solid on giant festival subwoofers. ForMyDJ protects the low end so nothing ever smears your kick or sub.

---

## Station 4: The Smart Music Brain (`Apollo` + `MPASCNet`)

### Why We Refused "Random Imagination" AI
Many famous AI audio upscalers use **generative diffusion** — they start from random TV-static noise and "imagine" new high frequencies. That's terrible for DJs! Why? Because every time you run it, it can **randomize** a hi-hat, alter a singer's voice, or invent instruments the producer never put in the track!

### What ForMyDJ Uses Instead
We chose **Apollo** (by Kai Li & Yi Luo, `arXiv:2409.08514`) — a **100% deterministic band-split music restoration network** (`63 MB`):
- **Zero random dice rolls:** Give it the same song twice, and it produces the exact same waveform every single time.
- **Harmonic physics:** Every real instrument (cymbals, guitars, synths, voices) produces higher overtones (`2×, 3×, 4×` frequencies) that are mathematically tied to the lower notes that *survived* inside the MP3. Apollo reads those surviving overtones and rebuilds the missing `14–20.5 kHz` top end cleanly.
- **Fast on your computer:** Runs natively on Apple Metal (`MPS`) and NVIDIA (`CUDA`) GPUs at **4.6× faster than real time** (a 5-minute song restores in about a minute!). On CPU-only computers without a GPU, ForMyDJ automatically falls back to lightweight **MPASCNet** (`25 MB`).
- **Our "Codec-Domain Conditioning Bridge" Breakthrough:** Apollo was trained mostly on MP3 compression, so when we first fed it SoundCloud `160k` AAC or Fake-320 files, it got shy and didn't restore enough air. By feeding Apollo a tiny in-memory MP3-conditioned view *only as its hint* (while locking the real decoded audio underneath!), Apollo suddenly understood SoundCloud & Fake-320 files and brought the missing `14.5–19.5 kHz` hi-hats roaring back to life!

---

## Station 5: The Anti-Bleed Shield & Stereo Glue

This is where the magic jumped our accuracy from **~90% to 97.6%+**!

Even a great AI model can accidentally leave faint "hiss" during quiet breakdowns or between hi-hat hits, or drift slightly out of sync with the stereo panning. ForMyDJ locks everything down with four precision DSP shields:

1. **1025-Tap Complementary Kaiser Passband Lock (`h_lp + h_hp = δ`):**
   - Think of this like a laser-precise horizontal line at the cutoff frequency.
   - Everything **below** the cutoff stays **100% the original decoded audio** (zero alteration to your kicks, bass, vocals, and synths!).
   - *Only* the missing high frequencies **above** the cutoff come from the restoration engine.
2. **2.9 ms Asymmetric Anti-Bleed Gate:**
   - Earlier prototypes used a slow `23 ms` window, which let tiny wisps of cymbal air leak into the quiet space *between* fast tech-house hi-hat hits (`no_bleeding` was only `58.8%` in v2!).
   - Switching to a super-snappy `2.9 ms` window with an asymmetric inter-hit ceiling pushed `no_bleeding` from **`58.8%` up to `96.05%`** on SoundCloud and **`96.60%`** on YouTube!
   - Vocals, quiet pads, and silent drops stay crystal clean with zero fake hiss.
3. **YouTube Opus `>15.2 kHz` Quadrature Stereo Repair:**
   - YouTube's Opus (`251`) codec uses a shortcut called *Intensity Stereo* above `15.2 kHz` that collapses wide left/right cymbals toward mono, plus *CELT spectral folding* that sprinkles faint noise into quiet gaps.
   - ForMyDJ listens to the clean `[12.5–15.1 kHz]` band just underneath to mute folded quiet-gap noise, and uses zero-delay `±90°` quadrature synthesis to gently restore the natural stereo width strictly above `15.2 kHz` — leaving `0–15.2 kHz` bit-exact!
4. **Club Mono Safety Clamp (`Pearson ρ >= 0.35`):**
   - Many nightclubs wire their sound system in **mono** (combining Left + Right speakers together). If Left and Right high frequencies are out of phase, they cancel each other out and your cymbals vanish on the dancefloor!
   - ForMyDJ tracks the real `[8 kHz..cutoff]` stereo panning of every hi-hat and enforces a `ρ >= 0.35` correlation floor so tracks stay wide on headphones *and* punchy on mono club rigs.

---

## Station 6: The Club-Safe 24-Bit Packer (Pioneer CDJ Proof!)

### The Hidden Bug That Breaks DJ USB Sticks
If you run standard `ffmpeg -i song.mp3 -c:a pcm_s24le song.wav`, FFmpeg secretly writes a header tag called **`0xFFFE` (`WAVE_FORMAT_EXTENSIBLE`)** instead of classic **`0x0001` (`WAVE_FORMAT_PCM`)**.

It plays fine on your laptop — and then **crashes with `Error E-8305`** the moment you plug your USB into a Pioneer **CDJ-3000** or **CDJ-2000NXS2** at a gig!

### How ForMyDJ Solves It Completely
1. **4× Oversampled `-0.3 dBTP` Lookahead True-Peak Limiter:** Catches every single inter-sample peak (even peaks hiding *between* digital dots!) and sets the loudest peak cleanly at **`-0.3 dBTP`**. That keeps your track full club loudness while guaranteeing **zero digital clipping**.
2. **24-Bit TPDF Dither:** Smoothly converts 32-bit float into studio-grade 24-bit integer audio without quantization fuzz.
3. **Pure-Python Canonical Headers:**
   - **WAV 24:** Writes a clean `RIFF / WAVE` file with explicit **`0x0001` (`WAVE_FORMAT_PCM`)**, 24-bit `pcm_s24le`, `44.1 kHz` stereo — guaranteed CDJ-safe!
   - **AIFF 24:** Writes an uncompressed **`FORM / AIFF`** file (`pcm_s24be`, never compressed `AIFC`) and losslessly muxes ID3v2 tags + album cover art (`-c:a copy`) so Rekordbox and CDJs show your artwork, title, artist, and genre.
   - **Bit-Identical Proof:** We verified that ForMyDJ's 24-bit WAV and 24-bit AIFF outputs have **0 sample difference across 44,281,856 audio samples**!

---

Next: **[See Our Lab Experiments & Real 10-Dimension Test Scores →](experiments-and-scorecard.md)**
