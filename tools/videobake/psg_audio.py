#!/usr/bin/env python3
"""A video's soundtrack -> a Game Gear PSG register stream, one tick a frame.

The SN76489-style PSG has three square-wave tones (10-bit divider, clock /
(32 N): 109 Hz up) and one noise channel (white or periodic, three fixed
shift rates or tone 2's), each with 16 attenuation steps of 2 dB. There is
no sample playback here: the runtime writes a handful of registers in the
blank of every frame, so the sound is resynthesised, 60 times a second:

  tones  the three strongest spectral peaks of the frame (110 Hz - 4.5 kHz),
         tracked from frame to frame so a voice keeps its channel; a peak's
         level sets its attenuation
  noise  what the tones leave unexplained -- the rumble, the clatter, the
         hiss and the consonants -- as white noise, its shift rate from
         where that energy sits (lowest rate for rumble, highest for hiss);
         the rate is changed only when it settles (a write restarts the LFSR)

One global gain puts the loudest moments (99.5th percentile) at full level.

  bass   when the rumble under the tones' 109 Hz floor outweighs the
         noise, the noise channel turns periodic and clocked by tone 2
         (muted): a pulse train at tone 2 / 16, down to 30 Hz

Stream: 8 bytes a tick (tick = GG frame since the cart's first video frame):
  3 x (divider | attenuation << 10), little-endian; noise control (bits
  0-2: as the PSG's noise register: 4 = white | rate 0-2, 3 = periodic on tone 2) | noise attenuation << 4; 0.

  psg_audio.py VIDEO START END OUT.bin [--wav PREVIEW.wav] [--ab AB.wav]

--wav renders the stream through a PSG model (square tones, 16-bit LFSR
noise, 2 dB steps) to listen to; --ab puts the source on the left and that
render on the right, gain-matched.
"""
import argparse
import json
import math
import subprocess
import sys

import numpy as np

CLOCK = 3579545.0
SR = 44100
TICK = 60.0               # ticks a second (the GG's frame rate, near enough)
FMIN, FMAX = 110.0, 4500.0
NOISE_SHIFT = (CLOCK / 512, CLOCK / 1024, CLOCK / 2048)   # LFSR clock rates


def load(video, start, end):
    cmd = ["ffmpeg", "-v", "error", "-ss", str(start), "-t", str(end - start), "-i", video,
           "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    x = np.frombuffer(subprocess.run(cmd, stdout=subprocess.PIPE, check=True).stdout, np.float32)
    return x.astype(np.float64)


def analyse(x):
    n = int(len(x) / SR * TICK)
    win = 2048
    w = np.hanning(win)
    wsum = w.sum()
    pad = np.concatenate([np.zeros(win), x, np.zeros(win)])
    freqs = np.fft.rfftfreq(8192, 1 / SR)
    band = (freqs >= FMIN) & (freqs <= FMAX)
    hi = freqs >= 1000
    lo = (freqs >= 30) & (freqs < FMIN)
    tones = np.zeros((n, 3, 2))           # (freq, amplitude)
    noise = np.zeros((n, 2))              # (amplitude, centroid Hz)
    bass = np.zeros((n, 2))               # strongest peak under the tones' floor: (freq, amplitude)
    lob = (freqs >= 30) & (freqs < FMIN)
    prev = [0.0, 0.0, 0.0]
    for k in range(n):
        c = int(k * SR / TICK) + win
        seg = pad[c - win // 2:c + win // 2] * w
        X = np.abs(np.fft.rfft(seg, 8192)) * 2 / wsum          # sinusoid amplitudes
        P = X * X
        m = X.copy()
        m[~band] = 0
        pk = np.nonzero((m[1:-1] > m[:-2]) & (m[1:-1] >= m[2:]))[0] + 1
        pk = pk[np.argsort(-m[pk])][:12]
        chosen = []
        for p in pk:                      # one peak per ~3 semitones
            if all(abs(math.log2(freqs[p] / freqs[q])) > 0.25 for q in chosen):
                chosen.append(p)
            if len(chosen) == 3:
                break
        # keep voices on their channels: assign each chosen peak to the
        # channel whose last frequency is nearest (in pitch)
        slots = [None, None, None]
        for p in sorted(chosen, key=lambda q: -m[q]):
            f = freqs[p]
            free = [i for i in range(3) if slots[i] is None]
            i = min(free, key=lambda i: abs(math.log2(f / prev[i])) if prev[i] else 9)
            slots[i] = p
        explained = np.zeros_like(P)
        for i, p in enumerate(slots):
            if p is None:
                tones[k, i] = (prev[i] or 440.0, 0)
                continue
            # parabolic interpolation for the peak's frequency
            a, b, c2 = m[p - 1], m[p], m[p + 1]
            d = 0.5 * (a - c2) / (a - 2 * b + c2) if (a - 2 * b + c2) != 0 else 0
            f = freqs[p] + d * (freqs[1] - freqs[0])
            tones[k, i] = (f, b)
            prev[i] = f
            explained[max(0, p - 6):p + 7] = P[max(0, p - 6):p + 7]
        res = P - explained
        e_hi = res[hi].sum()
        # a sine spreads over ~6 bins here (Hann, 4x zero padding): /6 keeps
        # the noise on the same amplitude scale as the peaks
        amp = math.sqrt(e_hi / 6)
        cen = float((res[hi] * freqs[hi]).sum() / max(e_hi, 1e-20)) if e_hi > 1e-12 else 1000.0
        noise[k] = (amp, cen)
        ml = np.where(lob, X, 0)
        q = int(ml.argmax())
        bass[k] = (freqs[q], ml[q])
    return tones, noise, bass


def to_att(a, g):
    """amplitude -> PSG attenuation (2 dB steps, 15 = off)"""
    with np.errstate(divide="ignore"):
        db = -20 * np.log10(np.maximum(a, 1e-9) / g)
    return np.clip(np.round(db / 2), 0, 15).astype(np.int64)


def hold(want, n_hold):
    """A choice that changes only once the new value has held n_hold ticks."""
    out = np.empty(len(want), np.int64)
    cur, run, last = int(want[0]), 0, int(want[0])
    for k in range(len(want)):
        run = run + 1 if want[k] == last else 1
        last = int(want[k])
        if last != cur and run >= n_hold:
            cur = last
        out[k] = cur
    return out


BASS_W = 0.5     # bass level scale (the pulse train's harmonics add loudness of their own)
PULSE_FUND = 2 / math.pi * math.sin(math.pi / 16) * 2   # periodic noise: fundamental of its 1-in-16 pulse


def build(tones, noise, bass, tone_trim=0):
    """tone_trim: attenuation steps taken off the tones (square waves carry
    odd harmonics the source does not: a little quieter balances them)."""
    n = len(tones)
    # a square wave of amplitude s has a fundamental of 4s/pi: the tone's
    # square amplitude for a measured fundamental a is a * pi / 4
    sq = tones[..., 1] * math.pi / 4
    g = max(np.percentile(np.concatenate([sq.max(1), noise[:, 0], bass[:, 1] / PULSE_FUND * BASS_W]), 99.5), 1e-9)
    att = to_att(sq, g)
    div = np.clip(np.round(CLOCK / (32 * np.maximum(tones[..., 0], 1))), 1, 1023).astype(np.int64)
    att = np.minimum(att + tone_trim, 15)
    # the noise channel: white noise for hiss and clatter, or -- when the
    # bass under the tones' 109 Hz floor outweighs it -- periodic noise
    # clocked by tone 2 (muted): a 1-in-16 pulse train at tone 2 / 16, the
    # PSG's only way down to 30-110 Hz rumble
    mode = hold((bass[:, 1] > noise[:, 0]).astype(np.int64), 6)
    want = np.where(noise[:, 1] > 4000, 0, np.where(noise[:, 1] > 1800, 1, 2))
    rate = hold(want, 4)
    natt = to_att(noise[:, 0], g)
    batt = to_att(bass[:, 1] / PULSE_FUND * BASS_W, g)
    bdiv = np.clip(np.round(CLOCK / (32 * 16 * np.maximum(bass[:, 0], 20))), 1, 1023).astype(np.int64)
    ctrl = np.where(mode == 1, 3, 4 | rate)
    natt = np.where(mode == 1, batt, natt)
    div[:, 2] = np.where(mode == 1, bdiv, div[:, 2])
    att[:, 2] = np.where(mode == 1, 15, att[:, 2])
    out = np.zeros((n, 8), np.uint8)
    for i in range(3):
        wv = div[:, i] | (att[:, i] << 10)
        out[:, 2 * i] = wv & 255
        out[:, 2 * i + 1] = wv >> 8
    out[:, 6] = ctrl | (natt << 4)
    return out, {"ticks": n, "gain": float(g),
                 "tone_on": [round(float((att[:, i] < 15).mean()), 3) for i in range(3)],
                 "noise_on": round(float((natt < 15).mean()), 3), "bass_mode": round(float(mode.mean()), 3),
                 "noise_control_writes": int((np.diff(ctrl) != 0).sum())}


def render(stream):
    """The stream through a PSG model, SR mono float."""
    n = len(stream)
    spt = SR / TICK
    total = int(n * spt)
    y = np.zeros(total)
    lvl = 10 ** (-2 * np.arange(16) / 20)
    lvl[15] = 0
    phase = [0.0, 0.0, 0.0]
    lfsr, nacc, last_ctl = 0x8000, 0.0, -1
    for k in range(n):
        a, b = int(k * spt), int((k + 1) * spt)
        t = np.arange(b - a)
        s = [int(v) for v in stream[k]]
        for i in range(3):
            w = s[2 * i] | (s[2 * i + 1] << 8)
            d, at = w & 1023, w >> 10
            if at == 15:
                continue
            f = CLOCK / (32 * d)
            ph = phase[i] + t * f / SR
            y[a:b] += lvl[at] * np.where((ph % 1) < 0.5, 1.0, -1.0) * 0.25
            phase[i] = (phase[i] + (b - a) * f / SR) % 1
        nat, ctl = s[6] >> 4, s[6] & 7
        if ctl != last_ctl:
            lfsr, last_ctl = 0x8000, ctl
        if ctl & 3 == 3:
            d2 = (s[4] | (s[5] << 8)) & 1023
            shift = CLOCK / (32 * d2)
        else:
            shift = NOISE_SHIFT[ctl & 3]
        white = ctl & 4
        out = np.empty(b - a)
        step = shift / SR
        for j in range(b - a):
            nacc += step
            while nacc >= 1:
                nacc -= 1
                fb = ((lfsr ^ (lfsr >> 3)) if white else lfsr) & 1
                lfsr = (lfsr >> 1) | (fb << 15)
            out[j] = 1.0 if lfsr & 1 else -1.0
        if nat < 15:
            y[a:b] += lvl[nat] * out * 0.25
    return y


def write_wav(path, y):
    import wave
    y = np.asarray(y)
    ch = 1 if y.ndim == 1 else y.shape[1]
    with wave.open(path, "wb") as f:
        f.setnchannels(ch)
        f.setsampwidth(2)
        f.setframerate(SR)
        f.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video")
    ap.add_argument("start", type=float)
    ap.add_argument("end", type=float)
    ap.add_argument("out")
    ap.add_argument("--wav")
    ap.add_argument("--ab")
    ap.add_argument("--tone-trim", type=int, default=0)
    a = ap.parse_args()
    x = load(a.video, a.start, a.end)
    tones, noise, bass = analyse(x)
    stream, rep = build(tones, noise, bass, a.tone_trim)
    open(a.out, "wb").write(stream.tobytes())
    rep.update(start=a.start, end=a.end, bytes=int(stream.size))
    print(json.dumps(rep))
    if a.wav or a.ab:
        y = render(stream)
        if a.wav:
            write_wav(a.wav, y / max(1e-9, np.abs(y).max()) * 0.9)
        if a.ab:
            m = min(len(x), len(y))
            xs, ys = x[:m], y[:m]
            ys = ys * math.sqrt((xs ** 2).mean() / max((ys ** 2).mean(), 1e-12))
            ab = np.stack([xs, ys], 1)
            write_wav(a.ab, ab / max(1e-9, np.abs(ab).max()) * 0.9)


if __name__ == "__main__":
    sys.exit(main())
