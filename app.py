#!/usr/bin/env python3
"""
Morse Listener - decode Morse code from a buzzer using your PC microphone.

Install:   pip install sounddevice numpy
Run:       python app.py

Quick start:
  1. Pick your microphone and press Start (F5).
  2. Stay quiet and press "Auto calibrate" (measures background noise).
  3. Optional but recommended: press "Learn tone", then beep a few times
     during the 3 seconds. It finds the buzzer's pitch and sets the threshold.
  4. Send Morse. Letters show up as you go.
"""
import collections
import json
import math
import os
import queue
import time
import wave
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np

try:
    import sounddevice as sd
    SD_ERROR = None
except Exception as e:  # PortAudio missing, etc.
    sd = None
    SD_ERROR = e

# ---------------------------------------------------------------- Morse table
MORSE = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E", "..-.": "F",
    "--.": "G", "....": "H", "..": "I", ".---": "J", "-.-": "K", ".-..": "L",
    "--": "M", "-.": "N", "---": "O", ".--.": "P", "--.-": "Q", ".-.": "R",
    "...": "S", "-": "T", "..-": "U", "...-": "V", ".--": "W", "-..-": "X",
    "-.--": "Y", "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4",
    ".....": "5", "-....": "6", "--...": "7", "---..": "8", "----.": "9",
    ".-.-.-": ".", "--..--": ",", "..--..": "?", ".----.": "'", "-.-.--": "!",
    "-..-.": "/", "-.--.": "(", "-.--.-": ")", ".-...": "&", "---...": ":",
    "-.-.-.": ";", "-...-": "=", ".-.-.": "+", "-....-": "-", "..--.-": "_",
    ".-..-.": '"', "...-..-": "$", ".--.-.": "@",
    "........": "<ERR>", "...-.-": "<SK>",
}


# ---------------------------------------------------------------- DSP
class LevelDetector:
    """Turns an audio block into a level in dB.

    mode 'tone'   -> energy at the buzzer frequency only (ignores voices, fans...)
    mode 'volume' -> plain loudness (RMS), works with any sound
    """

    def __init__(self, samplerate, mode="tone", freq=700.0):
        self.sr = samplerate
        self.mode = mode
        self.freq = freq
        self._cache = {}

    def set_freq(self, f):
        self.freq = float(f)
        self._cache.clear()

    def _ref(self, n):
        if n not in self._cache:
            w = np.hanning(n)
            ref = w * np.exp(-2j * np.pi * self.freq * np.arange(n) / self.sr)
            self._cache[n] = (ref, w.sum())
        return self._cache[n]

    def level_db(self, x):
        if len(x) == 0:
            return -120.0
        if self.mode == "tone":
            ref, wsum = self._ref(len(x))
            amp = 2.0 * abs(np.dot(x, ref)) / wsum
        else:
            amp = float(np.sqrt(np.mean(x * x)))
        return 20.0 * math.log10(amp + 1e-10)


# ---------------------------------------------------------------- Decoder
class MorseDecoder:
    """Timing-based decoder. Feed it (time, key_is_down) regularly via update().

    Emits events through emit(kind, value):
      'key'     bool      key went down / up
      'symbols' str       dots/dashes of the letter in progress
      'char'    (ch, code) a decoded letter (code '' for a word space)
      'wpm'     float     current speed estimate
      'edge'    (t, bool) debounced key change with its time (used by tuning)
    """

    def __init__(self, emit):
        self.emit = emit
        self.wpm = 15.0
        self.auto = True          # adapt to your sending speed
        self.letter_gap = 2.5     # silence (in dot units) that ends a letter
        self.word_gap = 5.5       # silence (in dot units) that ends a word
        self.split = 2.0          # marks this long (in dot units) or longer are dashes, when auto is off
        self.debounce = 0.012     # seconds a key-down must last to count
        self.dip = 0.025          # seconds the sound must stay off to end a mark (ignores wobble)
        self.reset()

    def reset(self):
        self.dot = 1.2 / self.wpm
        self.marks = []
        self.gaps = []
        self.on = False
        self.cand_t = None
        self.state_t = None
        self.symbols = ""
        self.space_sent = True

    def set_wpm(self, wpm):
        self.wpm = float(wpm)
        self.dot = 1.2 / self.wpm
        self.marks.clear()
        self.gaps.clear()

    # -- main entry ------------------------------------------------------
    def update(self, t, raw_on):
        if self.state_t is None:
            self.state_t = t
        if raw_on != self.on:
            if self.cand_t is None:
                self.cand_t = t
            # The change keeps its start time, so the hold does not bias durations. The dip
            # hold shrinks at high speed so it never swallows a real 1-dot gap.
            need = self.debounce if raw_on else max(self.debounce, min(self.dip, 0.6 * self.dot))
            if t - self.cand_t >= need:
                self._transition(self.cand_t, raw_on)
                self.cand_t = None
        else:
            self.cand_t = None
        if not self.on:
            self._check_gap(t)

    def flush(self):
        if self.symbols:
            self._commit()

    # -- internals -------------------------------------------------------
    def _transition(self, t, new_on):
        if not new_on:
            self._mark(t - self.state_t)
        elif self.marks and t - self.state_t < 1.5:
            self.gaps.append(t - self.state_t)   # silence between beeps
            self.gaps = self.gaps[-32:]
            self._update_dot()
        self.on = new_on
        self.state_t = t
        self.emit("key", new_on)
        self.emit("edge", (t, new_on))

    def _update_dot(self):
        """Estimate one dot length: the shortest beeps/gaps are ~1 dot long."""
        if not self.auto or not self.gaps:
            return
        pool = sorted(self.marks[-12:] + self.gaps[-12:])
        if not pool:
            return
        # Shortest sample, ignoring glitches far shorter than the current estimate. (Taking the
        # 2nd smallest instead broke messages starting with dashes, e.g. "MA": the one real
        # 1-dot sample was skipped and the next dash was read as a dot.)
        real = [x for x in pool if x >= 0.35 * self.dot] or pool
        lo = max(real[0], 0.02)
        short = [x for x in real if x < 1.8 * lo]
        self.dot = min(max(sum(short) / len(short), 0.02), 0.6)
        self.emit("wpm", 1.2 / self.dot)

    def _split_threshold(self):
        """Dot/dash boundary. Learns from recent marks when auto is on."""
        self._update_dot()
        m = self.marks[-16:]
        if self.auto and len(m) >= 3:
            lo, hi = min(m), max(m)
            if hi > 1.8 * lo:  # we have both dots and dashes: 2-means
                # On log durations: dot/dash is a ratio, and in plain ms one very long beep
                # (e.g. 700 ms) pulled real dashes (360 ms) into the dot group.
                lm = [math.log(x) for x in m]
                c1, c2 = math.log(lo), math.log(hi)
                for _ in range(10):
                    a = [x for x in lm if abs(x - c1) <= abs(x - c2)]
                    b = [x for x in lm if abs(x - c1) > abs(x - c2)]
                    if not a or not b:
                        break
                    c1, c2 = sum(a) / len(a), sum(b) / len(b)
                return math.exp((c1 + c2) / 2)
        return self.split * self.dot

    def _mark(self, d):
        self.marks.append(d)
        self.marks = self.marks[-32:]
        sym = "." if d < self._split_threshold() else "-"
        self.symbols += sym
        self.space_sent = False
        self.emit("symbols", self.symbols)

    def _commit(self):
        code = self.symbols
        self.symbols = ""
        self.emit("char", (MORSE.get(code, "?"), code))
        self.emit("symbols", "")

    def _check_gap(self, t):
        gap = t - self.state_t
        if self.symbols and gap > self.letter_gap * self.dot:
            self._commit()
        if not self.symbols and not self.space_sent and gap > self.word_gap * self.dot:
            self.space_sent = True
            self.emit("char", (" ", ""))


# ---------------------------------------------------------------- Tuning
CODE_OF = {ch: code for code, ch in MORSE.items() if len(ch) == 1}

TUNE_PHRASES = ["MAYSSAM COFFEE", "PARIS MORSE", "HELLO WORLD", "GOOD COFFEE",
                "QUICK FOX", "CQ DE MAYSSAM", "JAZZ VIBE", "SOS TEST"]


def phrase_plan(text):
    """Expected marks of a phrase.

    Returns (letters, marks): letters = [(char, code)], marks = [(symbol, letter_index,
    gap_after)] where gap_after is 'intra' (inside a letter), 'letter', 'word' or None
    (last mark). Raises ValueError for characters with no Morse code.
    """
    words = text.upper().split()
    letters, marks = [], []
    for wi, word in enumerate(words):
        for ci, ch in enumerate(word):
            if ch not in CODE_OF:
                raise ValueError(f"no Morse code for {ch!r}")
            code = CODE_OF[ch]
            letters.append((ch, code))
            for k, sym in enumerate(code):
                if k < len(code) - 1:
                    gap = "intra"
                elif ci < len(word) - 1:
                    gap = "letter"
                elif wi < len(words) - 1:
                    gap = "word"
                else:
                    gap = None
                marks.append((sym, len(letters) - 1, gap))
    if not marks:
        raise ValueError("empty phrase")
    return letters, marks


def _boundary(short, long):
    """Duration that best separates a group of short durations from a group of long ones."""
    lo, hi = float(np.percentile(short, 90)), float(np.percentile(long, 10))
    if lo >= hi:  # the groups overlap: use the middle of their medians
        lo, hi = float(np.median(short)), float(np.median(long))
    return math.sqrt(lo * hi)


class Tuner:
    """Learns your timing from phrases you key while it knows the expected code.

    Feed it debounced key edges with edge(t, down). Each mark is labelled with the
    symbol the phrase expects at that point, so durations are collected per kind
    (dot, dash, gap inside a letter / between letters / between words) and decoder
    settings are fitted to them. A phrase whose timing contradicts its expected
    code (missed or extra symbol) is discarded. Pure logic: no Tk, time is injected.
    """
    KINDS = ("dot", "dash", "intra", "letter", "word")
    QUIET = 1.0     # s of silence needed before a new phrase starts (swallows extra symbols)
    TIMEOUT = 4.0   # s of silence that abandons a phrase in progress (checked by the GUI)

    def __init__(self, phrases=TUNE_PHRASES):
        self.phrases = list(phrases)
        for p in self.phrases:
            phrase_plan(p)  # validate early
        self.samples = {k: [] for k in self.KINDS}
        self.accepted = []    # (text, edges) of good phrases, for replay
        self.message = ""
        self.last_t = None    # time of the last edge seen, in decoder time
        self.wait_quiet = False
        self._load(0)

    def _load(self, n):
        self.round = n
        self.text = self.phrases[n % len(self.phrases)]
        self.letters, self.marks = phrase_plan(self.text)
        self.restart()

    def restart(self):
        """Forget the phrase in progress (keeps everything learned so far)."""
        self.pos = 0          # index of the next expected mark
        self.cur = {k: [] for k in self.KINDS}
        self.edges = []
        self.durations = []   # measured length of each mark keyed so far
        self.down_t = None
        self.up_t = None

    def skip(self):
        self._load(self.round + 1)

    @property
    def in_progress(self):
        return self.pos > 0 or self.down_t is not None

    def edge(self, t, down):
        """One key change. Returns 'mark', 'done', 'rejected' or '' (nothing to show)."""
        if self.last_t is not None and t < self.last_t:  # time base changed (engine restarted)
            self.restart()
            self.wait_quiet = False
        quiet = self.last_t is None or t - self.last_t >= self.QUIET
        self.last_t = t
        if self.wait_quiet:
            if not (down and quiet):
                return ""
            self.wait_quiet = False
        if down:
            if self.down_t is not None:
                return ""
            if self.pos > 0 and self.up_t is not None:
                self.cur[self.marks[self.pos - 1][2]].append(t - self.up_t)
            self.down_t = t
            self.edges.append((t, True))
            return ""
        if self.down_t is None:  # release of a press that started before this phrase
            return ""
        d = t - self.down_t
        self.down_t, self.up_t = None, t
        self.edges.append((t, False))
        self.cur["dot" if self.marks[self.pos][0] == "." else "dash"].append(d)
        self.durations.append(d)
        self.pos += 1
        if self.pos < len(self.marks):
            return "mark"
        return self._finish()

    def _finish(self):
        ok, why = self._consistent(self.cur)
        self.wait_quiet = True
        if ok:
            for k in self.KINDS:
                self.samples[k] += self.cur[k]
            self.accepted.append((self.text, list(self.edges)))
            self.message = f"'{self.text}' learned."
            self._load(self.round + 1)
            return "done"
        self.message = f"'{self.text}' discarded: {why}. Key it again."
        self.restart()
        return "rejected"

    @staticmethod
    def _consistent(c):
        """Does the timing agree with the expected code? (catches missed/extra symbols)"""
        for lo, hi, name in (("dot", "dash", "dots and dashes"),
                             ("intra", "letter", "gaps inside and between letters")):
            a, b = c[lo], c[hi]
            if not a or not b:
                continue
            ma, mb = float(np.median(a)), float(np.median(b))
            if mb < 1.4 * ma:
                return False, f"{name} came out about the same length"
            cut = math.sqrt(ma * mb)
            bad = sum(x >= cut for x in a) + sum(x < cut for x in b)
            if bad > max(1, 0.15 * (len(a) + len(b))):
                return False, f"{bad} of the {name} don't match the expected code"
        return True, ""

    def fit(self):
        """Decoder settings fitted to everything learned, or None if not enough data yet."""
        s = {k: np.array(v, dtype=float) for k, v in self.samples.items()}
        if min(len(s["dot"]), len(s["dash"]), len(s["intra"]), len(s["letter"])) < 3:
            return None
        unit = float(np.median(np.concatenate([s["dot"], s["intra"]])))  # one dot
        split = _boundary(s["dot"], s["dash"])
        lgap = _boundary(s["intra"], s["letter"])
        wgap = _boundary(s["letter"], s["word"] if len(s["word"]) else np.array([7 * unit]))
        letter_gap = min(max(lgap / unit, 1.3), 6.0)
        word_gap = min(max(wgap / unit, letter_gap + 0.5), 15.0)

        def wrong(short, long, cut):  # samples on the wrong side of a boundary
            return int((short >= cut).sum() + (long < cut).sum())

        return {
            "wpm": min(max(1.2 / unit, 3.0), 60.0),
            "auto": False,
            "split": min(max(split / unit, 1.1), 4.0),
            "letter_gap": letter_gap,
            "word_gap": word_gap,
            "ms": {k: float(np.median(v)) * 1000 if len(v) else None for k, v in s.items()},
            "counts": {k: len(v) for k, v in s.items()},
            "ambiguous_marks": wrong(s["dot"], s["dash"], split),
            "ambiguous_gaps": wrong(s["intra"], s["letter"], lgap)
                              + (wrong(s["letter"], s["word"], wgap) if len(s["word"]) else 0),
        }


def replay(edges, settings, step=0.005):
    """Decode recorded key edges [(t, down)] with decoder settings; returns the text."""
    out = []
    d = MorseDecoder(lambda k, v: out.append(v[0]) if k == "char" else None)
    d.auto = settings["auto"]
    d.split = settings["split"]
    d.letter_gap = settings["letter_gap"]
    d.word_gap = settings["word_gap"]
    d.set_wpm(settings["wpm"])
    t, end, i, down = edges[0][0] - 0.2, edges[-1][0] + 3.0, 0, False
    while t < end:
        while i < len(edges) and edges[i][0] <= t:
            down = edges[i][1]
            i += 1
        d.update(t, down)
        t += step
    d.flush()
    return " ".join("".join(out).split())


# ---------------------------------------------------------------- Audio engine
class AudioEngine:
    BLOCK_SEC = 0.005  # 5 ms analysis blocks
    HISTORY_SEC = 30   # raw audio kept for "Save last 30 s" (debugging)

    def __init__(self, decoder, events):
        self.decoder = decoder
        self.events = events
        self.stream = None
        self.sr = 48000
        self.det = LevelDetector(self.sr)
        self.threshold_db = -45.0
        self.hysteresis_db = 6.0     # once on, the level must fall this far below the threshold
        # Dynamic threshold: a beep also ends when the level falls drop_db below that beep's
        # own peak (dot-dot whose gap never reaches the fixed threshold: echo, mic AGC), and
        # the next beep then starts when the level rises drop_db above the gap's lowest point.
        self.drop_db = 6.0           # 6 dB = half the amplitude; 0 turns the dynamic part off
        self.mark_peak = -120.0      # loudest level of the beep in progress (decays slowly)
        self.valley = -120.0         # quietest level since the last beep ended
        self.last_peak = -120.0      # peak of the previous beep
        self.dyn_level = None        # level that would flip the state now (for the meter)
        self._recent = []            # last MEDIAN_BLOCKS levels
        self.raw_on = False
        self.frames = 0
        self.level = -120.0
        self.peak = -120.0
        self.capture = None          # ('levels'|'audio', end_frame, list)
        self.history = collections.deque(maxlen=int(self.HISTORY_SEC / self.BLOCK_SEC))  # raw audio

    def start(self, device):
        info = sd.query_devices(device, "input")
        self.sr = int(info["default_samplerate"])
        mode, freq = self.det.mode, self.det.freq
        self.det = LevelDetector(self.sr, mode, freq)
        self.frames = 0
        self.decoder.reset()
        block = max(64, int(self.sr * self.BLOCK_SEC))
        self.stream = sd.InputStream(device=device, channels=1, samplerate=self.sr,
                                     blocksize=block, dtype="float32",
                                     callback=self._callback)
        self.stream.start()

    def stop(self):
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None
        self.decoder.flush()

    @property
    def running(self):
        return self.stream is not None

    MEDIAN_BLOCKS = 3     # decide on the median of the last 15 ms: a 1-block blip vanishes

    def process(self, x):
        """Process one mono block (also used by tests)."""
        lvl = self.det.level_db(x)
        self.frames += len(x)
        t = self.frames / self.sr
        self._recent.append(lvl)
        if len(self._recent) > self.MEDIAN_BLOCKS:
            self._recent.pop(0)
        # median delays both starts and ends by the same ~2 blocks, so durations stay unbiased
        self.raw_on = self._decide(sorted(self._recent)[len(self._recent) // 2])
        # Calibration beeps (Learn tone's long hold) are not Morse: keep them out of the decoder.
        self.decoder.update(t, self.raw_on and self.capture is None)
        self.level = lvl
        self.peak = max(self.peak, lvl)
        self.history.append(np.array(x, dtype=np.float32))  # copy: the stream reuses its buffer
        cap = self.capture
        if cap is not None:
            cap[2].append(lvl if cap[0] == "levels" else x.copy())
            if self.frames >= cap[1]:
                self.capture = None
                self.decoder.reset()  # forget timing stats from before (same thread: no race)
                self.events.put(("capture_done", cap))

    PEAK_DECAY_DB = 0.03  # per 5 ms block (6 dB/s): lets a long dash whose level sags keep going

    def _decide(self, lvl):
        """Key state for one block: fixed threshold + hysteresis, plus the dynamic drop/rise.

        Very short dips this creates (buzzer wobble) are ignored later by the decoder's
        dip hold, so only drops that last like a real gap split a beep.
        """
        off_level = self.threshold_db - self.hysteresis_db
        if self.raw_on:
            self.mark_peak = max(lvl, self.mark_peak - self.PEAK_DECAY_DB)
            end = off_level
            if self.drop_db > 0:
                end = max(end, self.mark_peak - self.drop_db)
            self.dyn_level = end
            if lvl < end:
                self.valley = lvl
                self.last_peak = self.mark_peak
                return False
            return True
        self.valley = min(self.valley, lvl)
        start = self.threshold_db
        if self.drop_db > 0 and self.valley > off_level:
            # The gap never got quiet: start again on a clear rise out of it, or as soon as
            # the level is back near the previous beep's peak (a wobble that recovered).
            start = min(self.valley + self.drop_db, self.last_peak - self.drop_db / 2)
            start = max(start, off_level, self.valley + 2.0)
        self.dyn_level = start
        if lvl > start:
            self.mark_peak = lvl
            return True
        return False

    def _callback(self, indata, frames, time_info, status):
        self.process(indata[:, 0])

    def begin_capture(self, kind, seconds):
        self.capture = (kind, self.frames + int(seconds * self.sr), [])


# ---------------------------------------------------------------- GUI
class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.decoder = MorseDecoder(lambda k, v: self.events.put((k, v)))
        self.engine = AudioEngine(self.decoder, self.events)
        self.manual_down = False
        self.manual_active = False
        self.tune_win = None

        root.title("Morse Listener")
        root.geometry("900x680")
        root.minsize(760, 560)
        self._build()
        self.refresh_devices()
        root.bind("<F5>", lambda e: self.toggle())
        root.bind("<Control-l>", lambda e: self.clear())
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(30, self.poll)

    # -- layout ----------------------------------------------------------
    def _build(self):
        pad = dict(padx=6, pady=4)
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)

        # Input
        f = ttk.LabelFrame(main, text="Input")
        f.pack(fill="x", **pad)
        ttk.Label(f, text="Microphone:").grid(row=0, column=0, sticky="w", **pad)
        self.dev_var = tk.StringVar()
        self.dev_box = ttk.Combobox(f, textvariable=self.dev_var, state="readonly", width=55)
        self.dev_box.grid(row=0, column=1, sticky="we", **pad)
        ttk.Button(f, text="Refresh", command=self.refresh_devices).grid(row=0, column=2, **pad)
        self.start_btn = ttk.Button(f, text="Start (F5)", command=self.toggle)
        self.start_btn.grid(row=0, column=3, **pad)
        ttk.Button(f, text="Save last 30 s", command=self.save_recording).grid(row=0, column=4, **pad)
        self.status = ttk.Label(f, text="Stopped", foreground="gray")
        self.status.grid(row=0, column=5, sticky="w", **pad)
        f.columnconfigure(1, weight=1)

        # Detection
        f = ttk.LabelFrame(main, text="Detection")
        f.pack(fill="x", **pad)
        self.mode_var = tk.StringVar(value="tone")
        ttk.Radiobutton(f, text="Tone (buzzer pitch only)", value="tone", variable=self.mode_var,
                        command=self.apply_mode).grid(row=0, column=0, sticky="w", **pad)
        ttk.Radiobutton(f, text="Volume (any loud sound)", value="volume", variable=self.mode_var,
                        command=self.apply_mode).grid(row=0, column=1, sticky="w", **pad)
        ttk.Label(f, text="Tone Hz:").grid(row=0, column=2, sticky="e", **pad)
        self.freq_var = tk.DoubleVar(value=700)
        sp = ttk.Spinbox(f, from_=200, to=8000, increment=50, textvariable=self.freq_var,
                         width=7, command=self.apply_freq)
        sp.grid(row=0, column=3, sticky="w", **pad)
        sp.bind("<Return>", lambda e: self.apply_freq())
        sp.bind("<FocusOut>", lambda e: self.apply_freq())
        ttk.Button(f, text="Learn tone (hold a beep ~2 s)", command=self.learn_tone).grid(row=0, column=4, **pad)

        ttk.Label(f, text="Threshold:").grid(row=1, column=0, sticky="w", **pad)
        self.thr_var = tk.DoubleVar(value=self.engine.threshold_db)
        ttk.Scale(f, from_=-100, to=0, variable=self.thr_var, command=self.apply_thr).grid(
            row=1, column=1, columnspan=2, sticky="we", **pad)
        self.thr_lbl = ttk.Label(f, text="", width=8)
        self.thr_lbl.grid(row=1, column=3, sticky="w", **pad)
        ttk.Button(f, text="Auto calibrate (stay quiet)", command=self.calibrate).grid(row=1, column=4, **pad)

        self.meter = tk.Canvas(f, height=26, bg="#1e1e1e", highlightthickness=0)
        self.meter.grid(row=2, column=0, columnspan=4, sticky="we", **pad)
        self.led = tk.Canvas(f, width=26, height=26, highlightthickness=0)
        self.led.grid(row=2, column=4, sticky="w", **pad)
        self.led_dot = self.led.create_oval(3, 3, 23, 23, fill="#333", outline="")

        ttk.Label(f, text="Hysteresis (dB):").grid(row=3, column=0, sticky="w", **pad)
        self.hyst_var = tk.DoubleVar(value=self.engine.hysteresis_db)
        ttk.Spinbox(f, from_=0, to=30, increment=1, textvariable=self.hyst_var, width=6,
                    command=self.apply_thr).grid(row=3, column=1, sticky="w", **pad)
        ttk.Label(f, text="Ignore dips shorter than (ms):").grid(row=3, column=2, sticky="e", **pad)
        self.dip_var = tk.DoubleVar(value=self.decoder.dip * 1000)
        ttk.Spinbox(f, from_=5, to=80, increment=5, textvariable=self.dip_var, width=6,
                    command=self.apply_thr).grid(row=3, column=3, sticky="w", **pad)
        ttk.Label(f, text="one beep read as several? raise these", foreground="gray").grid(
            row=3, column=4, sticky="w", **pad)
        ttk.Label(f, text="End beep on drop from its peak (dB):").grid(
            row=4, column=0, columnspan=2, sticky="w", **pad)
        self.drop_var = tk.DoubleVar(value=self.engine.drop_db)
        ttk.Spinbox(f, from_=0, to=20, increment=1, textvariable=self.drop_var, width=6,
                    command=self.apply_thr).grid(row=4, column=2, sticky="w", **pad)
        ttk.Label(f, text="dot dot read as a dash? lower this (0 = fixed threshold only)",
                  foreground="gray").grid(row=4, column=3, columnspan=2, sticky="w", **pad)
        for v in (self.hyst_var, self.dip_var, self.drop_var):
            v.trace_add("write", lambda *_: self.apply_thr())
        f.columnconfigure(1, weight=1)
        f.columnconfigure(2, weight=1)
        self.apply_thr()

        # Timing
        f = ttk.LabelFrame(main, text="Timing")
        f.pack(fill="x", **pad)
        ttk.Label(f, text="Speed (WPM):").grid(row=0, column=0, sticky="w", **pad)
        self.wpm_var = tk.DoubleVar(value=15)
        ttk.Scale(f, from_=3, to=60, variable=self.wpm_var, command=self.apply_wpm).grid(
            row=0, column=1, sticky="we", **pad)
        self.wpm_lbl = ttk.Label(f, text="15 WPM", width=16)
        self.wpm_lbl.grid(row=0, column=2, sticky="w", **pad)
        self.auto_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(f, text="Auto-adapt to my speed", variable=self.auto_var,
                        command=self.apply_timing).grid(row=0, column=3, sticky="w", **pad)

        ttk.Label(f, text="Letter gap (dots):").grid(row=1, column=0, sticky="w", **pad)
        self.lgap_var = tk.DoubleVar(value=2.5)
        ttk.Spinbox(f, from_=1.5, to=5, increment=0.25, textvariable=self.lgap_var, width=6,
                    command=self.apply_timing).grid(row=1, column=1, sticky="w", **pad)
        ttk.Label(f, text="Word gap (dots):").grid(row=1, column=2, sticky="e", **pad)
        self.wgap_var = tk.DoubleVar(value=5.5)
        ttk.Spinbox(f, from_=3.5, to=15, increment=0.5, textvariable=self.wgap_var, width=6,
                    command=self.apply_timing).grid(row=1, column=3, sticky="w", **pad)
        ttk.Label(f, text="Dash from (dots):").grid(row=2, column=0, sticky="w", **pad)
        self.split_var = tk.DoubleVar(value=2.0)
        ttk.Spinbox(f, from_=1.1, to=4, increment=0.1, textvariable=self.split_var, width=6,
                    command=self.apply_timing).grid(row=2, column=1, sticky="w", **pad)
        ttk.Label(f, text="(used when auto-adapt is off)", foreground="gray").grid(
            row=2, column=2, sticky="w", **pad)
        ttk.Button(f, text="Tune to my keying...", command=self.open_tune).grid(
            row=2, column=3, sticky="w", **pad)
        for sp_var in (self.lgap_var, self.wgap_var, self.split_var):
            sp_var.trace_add("write", lambda *_: self.apply_timing())
        f.columnconfigure(1, weight=1)

        # Output
        f = ttk.LabelFrame(main, text="Output")
        f.pack(fill="both", expand=True, **pad)
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Label(top, text="Current:").pack(side="left", padx=6)
        self.cur_lbl = tk.Label(top, text="", font=("Consolas", 22, "bold"), fg="#0a84ff", width=10, anchor="w")
        self.cur_lbl.pack(side="left")
        self.manual_btn = tk.Button(top, text="Hold to key manually (test)", relief="raised")
        self.manual_btn.pack(side="right", padx=6)
        self.manual_btn.bind("<ButtonPress-1>", lambda e: self._manual(True))
        self.manual_btn.bind("<ButtonRelease-1>", lambda e: self._manual(False))

        self.raw_txt = tk.Text(f, height=2, font=("Consolas", 11), wrap="word", fg="#666")
        self.raw_txt.pack(fill="x", padx=6, pady=(4, 2))
        self.out_txt = tk.Text(f, height=6, font=("Consolas", 20), wrap="word")
        self.out_txt.pack(fill="both", expand=True, padx=6, pady=2)

        btns = ttk.Frame(f)
        btns.pack(fill="x", pady=4)
        for txt, cmd in [("Clear (Ctrl+L)", self.clear), ("Backspace", self.backspace),
                         ("Space", lambda: self.append(" ")), ("New line", lambda: self.append("\n")),
                         ("Copy", self.copy), ("Save...", self.save)]:
            ttk.Button(btns, text=txt, command=cmd).pack(side="left", padx=4)
        self.show_raw = tk.BooleanVar(value=True)
        ttk.Checkbutton(btns, text="Show dots/dashes", variable=self.show_raw,
                        command=self._toggle_raw).pack(side="right", padx=6)

    # -- device handling -------------------------------------------------
    def refresh_devices(self):
        if sd is None:
            self.dev_box["values"] = []
            self.status.config(text=f"sounddevice unavailable: {SD_ERROR}", foreground="red")
            return
        self.devices = []
        try:
            default_in = sd.default.device[0]
        except Exception:
            default_in = None
        names, sel = [], 0
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0:
                if i == default_in:
                    sel = len(names)
                self.devices.append(i)
                names.append(f"[{i}] {d['name']}")
        self.dev_box["values"] = names
        if names:
            self.dev_box.current(sel)

    def toggle(self):
        if self.engine.running:
            self.engine.stop()
            self.start_btn.config(text="Start (F5)")
            self.status.config(text="Stopped", foreground="gray")
            return
        if sd is None:
            messagebox.showerror("Audio", f"sounddevice isn't working:\n{SD_ERROR}\n\npip install sounddevice")
            return
        idx = self.dev_box.current()
        if idx < 0:
            messagebox.showwarning("Audio", "No microphone selected.")
            return
        self.apply_all()
        try:
            self.engine.start(self.devices[idx])
        except Exception as e:
            messagebox.showerror("Audio", f"Could not open the microphone:\n{e}")
            return
        self.start_btn.config(text="Stop (F5)")
        self.status.config(text=f"Listening @ {self.engine.sr} Hz", foreground="green")

    # -- settings --------------------------------------------------------
    def apply_all(self):
        self.apply_mode(); self.apply_freq(); self.apply_thr(); self.apply_wpm(); self.apply_timing()

    def apply_mode(self):
        self.engine.det.mode = self.mode_var.get()

    def apply_freq(self):
        try:
            self.engine.det.set_freq(float(self.freq_var.get()))
        except (tk.TclError, ValueError):
            pass

    def apply_thr(self, *_):
        self.engine.threshold_db = float(self.thr_var.get())
        self.thr_lbl.config(text=f"{self.engine.threshold_db:.0f} dB")
        try:
            self.engine.hysteresis_db = max(0.0, float(self.hyst_var.get()))
            self.decoder.dip = max(0.005, float(self.dip_var.get()) / 1000)
            self.engine.drop_db = max(0.0, float(self.drop_var.get()))
        except (tk.TclError, ValueError, AttributeError):  # half-typed value, or widgets not built yet
            pass

    def apply_wpm(self, *_):
        w = float(self.wpm_var.get())
        self.decoder.set_wpm(w)
        self.wpm_lbl.config(text=f"{w:.0f} WPM")

    def apply_timing(self):
        self.decoder.auto = self.auto_var.get()
        try:
            self.decoder.letter_gap = float(self.lgap_var.get())
            self.decoder.word_gap = float(self.wgap_var.get())
            self.decoder.split = float(self.split_var.get())
        except (tk.TclError, ValueError):
            pass

    def current_settings(self):
        """Decoder settings as shown in the Timing panel (same keys as Tuner.fit())."""
        def num(var, default):
            try:
                return float(var.get())
            except (tk.TclError, ValueError):
                return default
        return {"wpm": num(self.wpm_var, 15.0), "auto": bool(self.auto_var.get()),
                "split": num(self.split_var, 2.0), "letter_gap": num(self.lgap_var, 2.5),
                "word_gap": num(self.wgap_var, 5.5)}

    def apply_settings(self, s):
        """Puts fitted settings into the Timing panel and the decoder."""
        self.wpm_var.set(round(s["wpm"], 1))
        self.auto_var.set(s["auto"])
        self.split_var.set(round(s["split"], 2))
        self.lgap_var.set(round(s["letter_gap"], 2))
        self.wgap_var.set(round(s["word_gap"], 2))
        self.apply_wpm()
        self.apply_timing()

    def open_tune(self):
        if self.tune_win is not None:
            self.tune_win.win.lift()
            return
        self.tune_win = TuneWindow(self)

    def save_recording(self):
        """Writes the last 30 s of microphone audio + all detection/decoder settings
        to recordings/ (a .wav and a .json), so a problem can be replayed offline."""
        blocks = list(self.engine.history)
        if not blocks:
            messagebox.showinfo("Save", "Nothing recorded yet: press Start and key something first.")
            return
        audio = np.concatenate(blocks)
        folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recordings")
        os.makedirs(folder, exist_ok=True)
        base = os.path.join(folder, time.strftime("rec_%Y%m%d_%H%M%S"))
        with wave.open(base + ".wav", "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.engine.sr)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        e, d = self.engine, self.decoder
        info = {"sr": e.sr, "seconds": len(audio) / e.sr, "mode": e.det.mode, "freq": e.det.freq,
                "threshold_db": e.threshold_db, "hysteresis_db": e.hysteresis_db,
                "drop_db": e.drop_db, "median_blocks": e.MEDIAN_BLOCKS, "dip": d.dip,
                "debounce": d.debounce, "decoder": self.current_settings(),
                "decoded_text": self.out_txt.get("1.0", "end-1c")[-500:]}
        with open(base + ".json", "w", encoding="utf-8") as fh:
            json.dump(info, fh, indent=2)
        self.status.config(text=f"Saved {os.path.basename(base)}.wav ({len(audio) / e.sr:.0f} s)",
                           foreground="green")

    # -- calibration -----------------------------------------------------
    def _need_running(self):
        if not self.engine.running:
            messagebox.showinfo("Not listening", "Press Start first.")
            return False
        return True

    def calibrate(self):
        if self._need_running():
            self.status.config(text="Calibrating... stay quiet", foreground="orange")
            self.engine.begin_capture("levels", 1.5)

    def learn_tone(self):
        if self._need_running():
            self.status.config(text="HOLD the buzzer on for about 2 seconds now, then let go!",
                               foreground="orange")
            self.engine.begin_capture("audio", 4.0)

    def _capture_done(self, cap):
        kind, _, data = cap
        sr = self.engine.sr
        if kind == "levels":
            noise = float(np.percentile(data, 95))
            thr = min(noise + 12.0, -3.0)
            self.thr_var.set(thr); self.apply_thr()
            self.status.config(text=f"Noise {noise:.0f} dB -> threshold {thr:.0f} dB", foreground="green")
            return
        audio = np.concatenate(data)
        n = 2048
        frames = [audio[i:i + n] for i in range(0, len(audio) - n, n // 2)]
        if not frames:
            return
        rms = np.array([np.sqrt(np.mean(fr ** 2)) for fr in frames])
        loud = [frames[i] for i in np.argsort(rms)[-max(3, len(frames) // 4):]]
        spec = np.mean([np.abs(np.fft.rfft(fr * np.hanning(n))) for fr in loud], axis=0)
        freqs = np.fft.rfftfreq(n, 1 / sr)
        band = (freqs > 250) & (freqs < min(8000, sr / 2 - 100))
        f0 = float(freqs[band][np.argmax(spec[band])])
        self.freq_var.set(round(f0)); self.mode_var.set("tone")
        self.apply_mode(); self.apply_freq()
        # threshold between "beeping" and "silent" levels at that pitch
        det = LevelDetector(sr, "tone", f0)
        blk = max(64, int(sr * AudioEngine.BLOCK_SEC))
        lv = np.array([det.level_db(audio[i:i + blk]) for i in range(0, len(audio) - blk, blk)])
        # Windows noise suppression can send exact zeros between beeps (-200 dB here): that is
        # not a real silence level, and counting it put the threshold among room blips.
        real = lv[lv > -150]
        lo, hi = self._two_levels(real if len(real) >= 20 else lv)
        if hi - lo > 10:
            # Turn on well under the top of the beep (its level wobbles there) and only turn
            # off near the silence level: on at 35 % of the way up, off at 15 %.
            span = hi - lo
            thr = lo + 0.35 * span
            # Stay above sporadic room sounds at this pitch (blocks away from the beep) ...
            near_beep = np.convolve((lv > hi - 15).astype(float), np.ones(41), "same") > 0
            junk = lv[~near_beep & (lv > -150)]
            if len(junk) >= 20:
                thr = max(thr, float(np.percentile(junk, 99)) + 6.0)
            # ... but never more than 40 dB under the beep nor within 10 dB of it. (Beeps vary
            # a lot: in a real recording they peaked anywhere from -20 to -49 dB, so a 30 dB
            # limit lost the quiet ones; the room-sound rule above keeps it out of the noise.)
            thr = min(max(thr, hi - 40.0), hi - 10.0)
            # Hysteresis from the threshold-to-beep distance, not the full span: with a very
            # deep silence (digital zero) 20 % of the span was 16 dB, and a 70 ms gap between
            # dot and dash never fell that far, so dot+dash merged into one long beep.
            hyst = round(min(max(0.25 * (hi - thr), 4.0), 10.0))
            self.thr_var.set(thr)
            self.hyst_var.set(hyst)
            wobble = self._beep_wobble_db(lv, thr, thr - hyst)
            if wobble is None:
                note = "; hold the beep longer to measure its wobble"
            elif wobble + 4.0 > 20.0:
                # the level falls nearly to silence inside a beep: drops can't mean a gap
                self.drop_var.set(0)
                note = f"; wobble {wobble:.0f} dB, so only the fixed threshold is used"
            else:
                # end a beep on a drop clearly deeper than this buzzer's own wobble
                self.drop_var.set(round(max(6.0, wobble + 4.0)))
                note = f"; wobble {wobble:.0f} dB"
            self.apply_thr()
            drop = (f" or {self.engine.drop_db:.0f} dB under the beep's peak"
                    if self.engine.drop_db > 0 else "")
            self.status.config(text=f"Tone {f0:.0f} Hz, on above {thr:.0f} dB, off below "
                                    f"{thr - self.engine.hysteresis_db:.0f} dB{drop}{note}",
                               foreground="green")
        else:
            self.status.config(text=f"Tone {f0:.0f} Hz (weak signal - move the buzzer closer)",
                               foreground="orange")

    @staticmethod
    def _two_levels(levels):
        """Silence and beep levels (dB). Beep = median of the blocks within 15 dB of the
        loudest ones; silence = median of the blocks more than 25 dB under the beep.
        Works whatever share of the capture the beep takes, and with several kinds of
        'quiet' (digital zero, faint room sound)."""
        lv = np.asarray(levels, dtype=float)
        top = float(np.percentile(lv, 99))
        hi = float(np.median(lv[lv >= top - 15]))
        rest = lv[lv < hi - 25]
        lo = float(np.median(rest)) if len(rest) >= 20 else float(np.percentile(lv, 10))
        return lo, hi

    @staticmethod
    def _beep_wobble_db(levels, on_db, off_db):
        """How far the level dips inside the longest beep (deepest dip, dB below its running
        peak), as the engine sees it (median of MEDIAN_BLOCKS blocks, so 1-block blips do not count).
        None if the longest beep is under ~0.3 s, too short to measure."""
        n = AudioEngine.MEDIAN_BLOCKS
        med = np.array([np.median(levels[max(0, i - n + 1):i + 1]) for i in range(len(levels))])
        best, start, on = None, None, False
        for i, v in enumerate(np.append(med, -200.0)):   # sentinel closes the last beep
            if not on and v > on_db:
                on, start = True, i
            elif on and v < off_db:
                on = False
                trim = max(3, (i - start) // 8)            # skip the rise and the echo tail
                seg = med[start + trim:i - trim]
                if best is None or len(seg) > len(best):
                    best = seg
        if best is None or len(best) < 50:
            return None
        return float(np.max(np.maximum.accumulate(best) - best))

    # -- manual test key -------------------------------------------------
    def _manual(self, down):
        if self.engine.running:
            if down:
                self.status.config(text="Stop listening to use the manual key", foreground="orange")
            return
        if down and not self.manual_active:
            self.decoder.reset()
            self.apply_timing()
            self.manual_active = True
        self.manual_down = down

    # -- text ops --------------------------------------------------------
    def append(self, s):
        self.out_txt.insert("end", s)
        self.out_txt.see("end")

    def clear(self):
        self.out_txt.delete("1.0", "end")
        self.raw_txt.delete("1.0", "end")
        self.cur_lbl.config(text="")

    def backspace(self):
        self.out_txt.delete("end-2c", "end-1c")

    def copy(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.out_txt.get("1.0", "end-1c"))
        self.status.config(text="Copied to clipboard", foreground="green")

    def save(self):
        path = filedialog.asksaveasfilename(defaultextension=".txt",
                                            filetypes=[("Text", "*.txt"), ("All files", "*.*")])
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self.out_txt.get("1.0", "end-1c"))

    def _toggle_raw(self):
        if self.show_raw.get():
            self.raw_txt.pack(fill="x", padx=6, pady=(4, 2), before=self.out_txt)
        else:
            self.raw_txt.pack_forget()

    # -- main loop -------------------------------------------------------
    def poll(self):
        if self.manual_active and not self.engine.running:
            self.decoder.update(time.monotonic(), self.manual_down)
        while True:
            try:
                kind, val = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "key":
                self.led.itemconfig(self.led_dot, fill="#30d158" if val else "#333")
            elif kind == "symbols":
                self.cur_lbl.config(text=val.replace(".", "·").replace("-", "−"))
            elif kind == "char":
                ch, code = val
                self.append(ch)
                self.raw_txt.insert("end", (code + " ") if code else "/ ")
                self.raw_txt.see("end")
            elif kind == "wpm":
                if self.auto_var.get():
                    self.wpm_lbl.config(text=f"{float(self.wpm_var.get()):.0f} WPM (~{val:.0f} detected)")
            elif kind == "capture_done":
                self._capture_done(val)
            elif kind == "edge":
                if self.tune_win is not None:
                    self.tune_win.on_edge(*val)
        if self.tune_win is not None:
            self.tune_win.tick()
        self._draw_meter()
        self.root.after(15, self.poll)

    def _draw_meter(self):
        c = self.meter
        w, h = c.winfo_width(), c.winfo_height()
        c.delete("all")
        to_x = lambda db: max(0, min(w, (db + 100) / 100 * w))
        lvl = self.engine.level if self.engine.running else -120
        self.engine.peak = max(self.engine.peak - 0.6, lvl)
        color = "#30d158" if self.engine.raw_on else "#0a84ff"
        c.create_rectangle(0, 0, to_x(lvl), h, fill=color, outline="")
        c.create_line(to_x(self.engine.peak), 0, to_x(self.engine.peak), h, fill="#aaa")
        tx = to_x(self.engine.threshold_db)
        ox = to_x(self.engine.threshold_db - self.engine.hysteresis_db)
        c.create_line(ox, 0, ox, h, fill="#ff9f0a", width=1, dash=(3, 2))  # off level
        dyn = self.engine.dyn_level
        if self.engine.running and dyn is not None:  # dynamic level that would flip the state now
            dx = to_x(dyn)
            c.create_line(dx, 0, dx, h, fill="white", width=2)
        c.create_line(tx, 0, tx, h, fill="#ff453a", width=2)                # on level
        c.create_text(6, h / 2, anchor="w", fill="white", font=("Arial", 9),
                      text=f"{lvl:.0f} dB" if self.engine.running else "level")

    def on_close(self):
        try:
            self.engine.stop()
        finally:
            self.root.destroy()


class TuneWindow:
    """'Tune to my keying': shows phrases to key, learns your timing, applies the fit."""

    GREEN, BLUE, ORANGE, GRAY = "#1f9d55", "#0a64d6", "#d97706", "#9a9a9a"

    def __init__(self, app):
        self.app = app
        self.tuner = Tuner()
        self.last_edge_wall = None
        w = self.win = tk.Toplevel(app.root)
        w.title("Tune to my keying")
        w.geometry("820x720")
        w.minsize(700, 600)
        w.protocol("WM_DELETE_WINDOW", self.close)
        pad = dict(padx=8, pady=4)

        ttk.Label(w, wraplength=780, justify="left", text=(
            "Key the phrase below at your normal speed: with the buzzer (press Start in the main "
            "window first) or with the manual key (main window stopped). The highlighted symbol is "
            "the one to key next. Each mark is matched to the symbol it should be, so the app learns "
            "how long YOUR dots, dashes and pauses are. Pause a second between phrases. "
            "3 or more phrases give a good fit.")).pack(fill="x", **pad)

        self.round_lbl = ttk.Label(w, text="", foreground=self.GRAY)
        self.round_lbl.pack(anchor="w", padx=8)
        self.code_txt = tk.Text(w, height=4, wrap="word", font=("Consolas", 20), relief="flat",
                                bg=w.cget("bg"), cursor="arrow")
        self.code_txt.pack(fill="x", **pad)
        t = self.code_txt
        t.tag_configure("letter", font=("Consolas", 22, "bold"), foreground="#444")
        t.tag_configure("letter_now", font=("Consolas", 22, "bold"), foreground=self.BLUE)
        t.tag_configure("letter_done", font=("Consolas", 22, "bold"), foreground=self.GREEN)
        t.tag_configure("todo", foreground=self.GRAY)
        t.tag_configure("done", foreground=self.GREEN)
        t.tag_configure("now", foreground="black", background="#ffd84d")

        row = ttk.Frame(w)
        row.pack(fill="x", **pad)
        self.next_lbl = tk.Label(row, text="", font=("Arial", 22, "bold"), anchor="w")
        self.next_lbl.pack(side="left")
        self.last_lbl = tk.Label(row, text="", font=("Arial", 12), anchor="e")
        self.last_lbl.pack(side="right")
        self.msg_lbl = tk.Label(w, text="", font=("Arial", 11), anchor="w", justify="left")
        self.msg_lbl.pack(fill="x", padx=8)

        btns = ttk.Frame(w)
        btns.pack(fill="x", **pad)
        ttk.Button(btns, text="Restart phrase", command=self.restart).pack(side="left", padx=4)
        ttk.Button(btns, text="Skip phrase", command=self.skip).pack(side="left", padx=4)
        ttk.Button(btns, text="Forget everything", command=self.reset_all).pack(side="left", padx=4)
        self.apply_btn = ttk.Button(btns, text="Apply tuned settings", command=self.apply,
                                    state="disabled")
        self.apply_btn.pack(side="right", padx=4)

        f = ttk.LabelFrame(w, text="Phrases to key (comma-separated)")
        f.pack(fill="x", **pad)
        self.phr_var = tk.StringVar(value=", ".join(TUNE_PHRASES))
        e = ttk.Entry(f, textvariable=self.phr_var)
        e.pack(side="left", fill="x", expand=True, padx=6, pady=4)
        e.bind("<Return>", lambda _e: self.use_phrases())
        ttk.Button(f, text="Use these", command=self.use_phrases).pack(side="right", padx=6, pady=4)

        f = ttk.LabelFrame(w, text="What I learned about your keying")
        f.pack(fill="x", **pad)
        self.stats_lbl = tk.Label(f, text="", font=("Consolas", 11), justify="left", anchor="w")
        self.stats_lbl.pack(fill="x", padx=6, pady=4)

        f = ttk.LabelFrame(w, text="Your phrases decoded: current settings vs tuned")
        f.pack(fill="both", expand=True, **pad)
        self.replay_txt = tk.Text(f, height=6, font=("Consolas", 11), wrap="none")
        self.replay_txt.pack(fill="both", expand=True, padx=6, pady=4)
        self.replay_txt.tag_configure("ok", foreground=self.GREEN)
        self.replay_txt.tag_configure("bad", foreground="#d0342c")

        self.refresh()
        self.update_stats()

    # -- events from App.poll ---------------------------------------------
    def on_edge(self, t, down):
        self.last_edge_wall = time.monotonic()
        ev = self.tuner.edge(t, down)
        if ev == "mark":
            d = self.tuner.durations[-1]
            sym = self.tuner.marks[self.tuner.pos - 1][0]
            self.last_lbl.config(text=f"last: {'dot' if sym == '.' else 'dash'} {d * 1000:.0f} ms",
                                 fg=self._mark_color(sym, d))
        elif ev in ("done", "rejected"):
            self.msg_lbl.config(text=self.tuner.message,
                                fg=self.GREEN if ev == "done" else "#d0342c")
            self.last_lbl.config(text="")
            self.update_stats()
        self.refresh()

    def tick(self):
        tu = self.tuner
        if (tu.in_progress and self.last_edge_wall is not None
                and time.monotonic() - self.last_edge_wall > Tuner.TIMEOUT):
            tu.restart()
            self.msg_lbl.config(text="Paused too long in the middle of the phrase: "
                                     "start it again from the beginning.", fg=self.ORANGE)
            self.refresh()

    def _mark_color(self, sym, d):
        """Orange if this mark would be read as the other symbol with the current fit."""
        fit = self.tuner.fit()
        if fit is None:
            return "black"
        cut = fit["split"] * 1.2 / fit["wpm"]
        return self.ORANGE if (sym == ".") == (d >= cut) else self.GREEN

    # -- buttons ------------------------------------------------------------
    def restart(self):
        self.tuner.restart()
        self.msg_lbl.config(text="Start the phrase from the beginning.", fg="black")
        self.refresh()

    def skip(self):
        self.tuner.skip()
        self.msg_lbl.config(text="", fg="black")
        self.refresh()

    def reset_all(self):
        self.tuner = Tuner(self.tuner.phrases)
        self.msg_lbl.config(text="Forgot everything. Start again.", fg="black")
        self.refresh()
        self.update_stats()

    def use_phrases(self):
        phrases = [p.strip().upper() for p in self.phr_var.get().split(",") if p.strip()]
        try:
            tuner = Tuner(phrases)
        except (ValueError, IndexError) as e:
            messagebox.showerror("Phrases", f"Can't use these phrases: {e}", parent=self.win)
            return
        tuner.samples, tuner.accepted = self.tuner.samples, self.tuner.accepted  # keep learning
        self.tuner = tuner
        self.msg_lbl.config(text="New phrases loaded (what was learned is kept).", fg="black")
        self.refresh()

    def apply(self):
        fit = self.tuner.fit()
        if fit is None:
            return
        self.app.apply_settings(fit)
        self.app.status.config(text=f"Tuned: {fit['wpm']:.0f} WPM, auto-adapt off", foreground="green")
        self.msg_lbl.config(text="Applied. Auto-adapt is now off so these settings stay fixed. "
                                 "Turn it back on in the main window if your speed varies a lot.",
                            fg=self.GREEN)
        self.update_stats()

    def close(self):
        self.app.tune_win = None
        self.win.destroy()

    # -- drawing ------------------------------------------------------------
    def refresh(self):
        tu = self.tuner
        self.round_lbl.config(text=f"Phrase {tu.round + 1}   ({len(tu.accepted)} learned so far)")
        t = self.code_txt
        t.config(state="normal")
        t.delete("1.0", "end")
        cur_letter = tu.marks[tu.pos][1] if tu.pos < len(tu.marks) else -1
        mi = 0
        for li, (ch, code) in enumerate(tu.letters):
            ltag = "letter_now" if li == cur_letter else ("letter_done" if li < cur_letter else "letter")
            t.insert("end", ch, ltag)
            t.insert("end", " ")
            for sym in code:
                tag = "done" if mi < tu.pos else ("now" if mi == tu.pos else "todo")
                t.insert("end", "·" if sym == "." else "−", tag)
                mi += 1
            t.insert("end", "     " if tu.marks[mi - 1][2] == "word" else "   ")
        t.config(state="disabled")
        if tu.wait_quiet:
            self.next_lbl.config(text="Pause a second, then key the next phrase", fg=self.GRAY)
        elif tu.down_t is not None:
            self.next_lbl.config(text="holding...", fg=self.GRAY)
        else:
            sym = tu.marks[tu.pos][0]
            self.next_lbl.config(text="Next:  ·  DOT (short)" if sym == "." else
                                 "Next:  −  DASH (long)", fg=self.BLUE if sym == "." else self.ORANGE)

    def update_stats(self):
        tu = self.tuner
        fit = tu.fit()
        n = {k: len(v) for k, v in tu.samples.items()}
        if fit is None:
            self.stats_lbl.config(text=f"Not enough yet: key at least one whole phrase.\n"
                                       f"(dots {n['dot']}, dashes {n['dash']}, "
                                       f"gaps {n['intra'] + n['letter'] + n['word']})")
            self.apply_btn.config(state="disabled")
        else:
            ms = fit["ms"]
            fmt = lambda k: "    -" if ms[k] is None else f"{ms[k]:4.0f} ms = {ms[k] / ms['dot']:3.1f}x your dot"
            marks = n["dot"] + n["dash"]
            gaps = n["intra"] + n["letter"] + n["word"]
            self.stats_lbl.config(text=(
                f"Your dot            {ms['dot']:4.0f} ms\n"
                f"Your dash           {fmt('dash')}   (textbook 3x)\n"
                f"Gap inside letter   {fmt('intra')}   (textbook 1x)\n"
                f"Gap between letters {fmt('letter')}   (textbook 3x)\n"
                f"Gap between words   {fmt('word')}   (textbook 7x)\n\n"
                f"Tuned:  {fit['wpm']:.1f} WPM  |  dash from {fit['split']:.2f} dots  |  "
                f"letter gap {fit['letter_gap']:.2f}  |  word gap {fit['word_gap']:.2f}\n"
                f"Ambiguous: {fit['ambiguous_marks']} of {marks} marks, "
                f"{fit['ambiguous_gaps']} of {gaps} gaps "
                f"({len(tu.accepted)} phrases)"))
            self.apply_btn.config(state="normal")
        self._update_replay(fit)

    def _update_replay(self, fit):
        r = self.replay_txt
        r.delete("1.0", "end")
        if not self.tuner.accepted:
            r.insert("end", "Phrases you key will be decoded here with the current settings "
                            "and with the tuned ones.")
            return
        cur = self.app.current_settings()
        r.insert("end", f"{'expected':<18}{'current settings':<22}tuned\n")
        for text, edges in self.tuner.accepted[-12:]:
            a = replay(edges, cur)
            b = replay(edges, fit) if fit else ""
            r.insert("end", f"{text:<18}")
            r.insert("end", f"{a:<22}", "ok" if a == text else "bad")
            r.insert("end", f"{b}\n", "ok" if b == text else "bad")


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
