"""Local DSP for musical key, tempo, and waveform analysis."""

import math
import os

from app.config import (
    ANALYSIS_SAMPLE_RATE,
    BPM_ANALYSIS_SECONDS,
    BPM_KICK_CUTOFF_HZ,
    BPM_MAX,
    BPM_MIN,
    BPM_PRIOR_CENTER,
    BPM_PRIOR_SIGMA,
    BPM_SKIP_SECONDS,
    KEY_SAMPLE_RATE,
    MAX_KEY_SECONDS,
    WAVEFORM_BUCKETS,
)
from app.tooling import FFMPEG, run


def estimate_key(audio_path, workdir):
    raw_path = workdir / "keydetect.f32"
    run([
        FFMPEG,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-i", str(audio_path),
        "-t", str(MAX_KEY_SECONDS),
        "-ac", "1",
        "-ar", str(KEY_SAMPLE_RATE),
        "-f", "f32le",
        str(raw_path),
    ])
    data = raw_path.read_bytes()
    sample_count = len(data) // 4
    if sample_count < 4096:
        return None

    import array
    samples = array.array("f")
    samples.frombytes(data)
    if os.sys.byteorder != "little":
        samples.byteswap()

    frame_size = 4096
    hop = 4096
    chroma = [0.0] * 12
    for start in range(0, len(samples) - frame_size, hop):
        frame = samples[start:start + frame_size]
        rms = math.sqrt(sum(value * value for value in frame) / frame_size)
        if rms <= 0.01:
            continue
        for octave in range(2, 7):
            for note in range(12):
                midi = octave * 12 + note
                freq = 440.0 * (2.0 ** ((midi - 69) / 12.0))
                chroma[note] += goertzel(frame, freq)

    max_value = max(chroma) if chroma else 0
    if max_value <= 0:
        return None
    chroma = [value / max_value for value in chroma]
    return best_key(chroma)


def goertzel(frame, freq):
    omega = 2.0 * math.pi * freq / KEY_SAMPLE_RATE
    coeff = 2.0 * math.cos(omega)
    q0 = q1 = q2 = 0.0
    count = len(frame)
    for index, value in enumerate(frame):
        window = 0.5 - 0.5 * math.cos(2.0 * math.pi * index / (count - 1))
        q0 = coeff * q1 - q2 + value * window
        q2 = q1
        q1 = q0
    return math.sqrt(max(q1 * q1 + q2 * q2 - coeff * q1 * q2, 0.0))


def best_key(chroma):
    note_names = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
    major = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
    minor = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
    best = (-999.0, "Unknown")
    for root in range(12):
        for label, profile in (("major", major), ("minor", minor)):
            rotated = [profile[(i - root) % 12] for i in range(12)]
            score = correlation(chroma, rotated)
            if score > best[0]:
                best = (score, f"{note_names[root]} {label}")
    return best[1]


def correlation(left, right):
    left_mean = sum(left) / len(left)
    right_mean = sum(right) / len(right)
    numerator = sum((a - left_mean) * (b - right_mean) for a, b in zip(left, right))
    left_power = sum((a - left_mean) ** 2 for a in left)
    right_power = sum((b - right_mean) ** 2 for b in right)
    return numerator / max(math.sqrt(left_power * right_power), 0.000001)


def _decode_mono_f32(audio_path, workdir, rate, seconds=None):
    """Decode audio to mono float32 samples at `rate` for local DSP analysis."""
    import array
    raw_path = workdir / "analyze.f32"
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", str(audio_path)]
    if seconds:
        cmd += ["-t", str(seconds)]
    cmd += ["-ac", "1", "-ar", str(rate), "-f", "f32le", str(raw_path)]
    run(cmd)
    data = raw_path.read_bytes()
    usable = len(data) - (len(data) % 4)
    samples = array.array("f")
    samples.frombytes(data[:usable])
    if os.sys.byteorder != "little":
        samples.byteswap()
    return samples


def estimate_bpm(samples, rate):
    """Estimate tempo from mono samples.

    Builds a kick-emphasised onset envelope, autocorrelates it, then picks a
    tempo with a comb filter (rewarding a beat whose 2x/3x/4x bar-level
    multiples are also supported) weighted by a perceptual log-normal prior
    around typical dance tempo. This locks onto the actual beat instead of a
    faster subdivision — the classic "123 BPM read as 162" octave error — and
    replaces the old blind "double anything under 90" fold, which mechanically
    forced any genuine 70-89 BPM detection up into the 140-178 range.

    Real analysis of the actual audio (no metadata guess). Returns an int BPM,
    or None when the signal is too short or too quiet to judge.
    """
    if not samples:
        return None
    hop = max(1, int(rate * 0.01))  # 10 ms frames
    frame_count = (len(samples) - hop) // hop
    if frame_count < 64:
        return None

    # Kick-emphasised energy envelope: a one-pole low-pass isolates the
    # low-frequency kick that defines dance tempo, so melodic content and
    # high-percussion subdivisions don't dominate the onset signal.
    alpha = 1.0 - math.exp(-2.0 * math.pi * BPM_KICK_CUTOFF_HZ / rate)
    env = []
    lp = 0.0
    pos = 0
    for _ in range(frame_count):
        chunk = samples[pos:pos + hop]
        pos += hop
        acc = 0.0
        for v in chunk:
            lp += alpha * (v - lp)
            acc += lp * lp
        env.append(math.sqrt(acc / hop))

    # Smooth the envelope (centered moving average) to suppress sub-audio
    # beating/aliasing from sustained tones, leaving the slow tempo structure.
    w = 2
    smooth = []
    for i in range(len(env)):
        a = i - w if i - w > 0 else 0
        b = i + w + 1 if i + w + 1 < len(env) else len(env)
        smooth.append(sum(env[a:b]) / (b - a))

    # Half-wave-rectified first difference = onset strength.
    onset = [max(smooth[i] - smooth[i - 1], 0.0) for i in range(1, len(smooth))]
    if not onset:
        return None
    mean = sum(onset) / len(onset)
    onset = [max(o - mean, 0.0) for o in onset]
    n = len(onset)
    if max(onset) <= 0:
        return None

    fps = rate / hop

    # Normalised autocorrelation over a broad lag range so a candidate beat's
    # bar-level multiples (2x/3x/4x the period) are visible to the comb filter.
    # Dividing by the term count removes the short-lag (fast-tempo) bias of a
    # raw autocorrelation sum.
    search_lo = max(1, int(fps * 60.0 / 210.0))   # peaks up to ~210 BPM
    cand_lo = max(search_lo, int(fps * 60.0 / BPM_MAX))
    cand_hi = int(fps * 60.0 / BPM_MIN)
    comb_hi = min(n - 1, cand_hi * 4)             # need multiples for the comb
    if comb_hi <= search_lo:
        return None
    ac = [0.0] * (comb_hi + 1)
    for lag in range(search_lo, comb_hi + 1):
        acc = 0.0
        for i in range(lag, n):
            acc += onset[i] * onset[i - lag]
        ac[lag] = acc / (n - lag)

    # Score every candidate beat period: comb support across its harmonics,
    # weighted by how musically likely that tempo is.
    comb_weights = (1.0, 0.7, 0.5, 0.3)           # beat, then bar-level support
    best_lag = None
    best_score = -1.0
    for lag in range(cand_lo, cand_hi + 1):
        comb = 0.0
        for k, wk in enumerate(comb_weights, start=1):
            ml = lag * k
            if ml <= comb_hi:
                comb += wk * ac[ml]
        bpm = fps * 60.0 / lag
        prior = math.exp(-0.5 * (math.log(bpm / BPM_PRIOR_CENTER) / BPM_PRIOR_SIGMA) ** 2)
        score = comb * prior
        if score > best_score:
            best_score = score
            best_lag = lag
    if not best_lag:
        return None

    return int(round(fps * 60.0 / best_lag))


def extract_waveform(samples, buckets=WAVEFORM_BUCKETS):
    """Bucket samples into normalized peak magnitudes between zero and one."""
    n = len(samples)
    if n == 0:
        return []
    size = max(1, n // buckets)
    peaks = []
    for b in range(buckets):
        start = b * size
        end = n if b == buckets - 1 else min(n, start + size)
        peak = 0.0
        for v in samples[start:end]:
            a = v if v >= 0 else -v
            if a > peak:
                peak = a
        peaks.append(peak)
    top = max(peaks)
    if top <= 0:
        return [0.0 for _ in peaks]
    return [round(p / top, 3) for p in peaks]


def _tempo_window(samples, rate):
    """Select the main-groove window while retaining short-track support."""
    skip = rate * BPM_SKIP_SECONDS
    window = rate * BPM_ANALYSIS_SECONDS
    min_after = rate * 20
    if len(samples) >= skip + min_after:
        return samples[skip:skip + window]
    return samples[:window]


def analyze_audio(audio_path, workdir):
    """Decode once and return BPM and waveform values from the real audio."""
    samples = _decode_mono_f32(audio_path, workdir, ANALYSIS_SAMPLE_RATE)
    waveform = extract_waveform(samples, WAVEFORM_BUCKETS)
    bpm = estimate_bpm(_tempo_window(samples, ANALYSIS_SAMPLE_RATE), ANALYSIS_SAMPLE_RATE)
    return bpm, waveform
