#!/usr/bin/env python3
"""Regenerates the README images in docs/ (Windows: uses PIL.ImageGrab for screenshots).

No microphone needed: a buzzer is synthesized and pushed through the real
AudioEngine.process() in 5 ms blocks, exactly as the sound card would.

    python docs/make_assets.py
"""
import ctypes
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # screenshot coordinates = real pixels
except Exception:
    pass

import numpy as np  # noqa: E402
import app as A  # noqa: E402

SR = 44100
PITCH = 2800.0
BLOCK = int(SR * A.AudioEngine.BLOCK_SEC)


# ---------------------------------------------------------------- fake buzzer
def keying(text, wpm=18, dash=3.0, intra=1.0, letter=3.0, word=7.0, jitter=0.08, seed=0):
    """[(start, end)] of each beep for `text`, with human-ish timing jitter."""
    rng = np.random.default_rng(seed)
    dot = 1.2 / wpm
    j = lambda: 1 + rng.uniform(-jitter, jitter)
    t, out = 0.0, []
    words = text.upper().split()
    for wi, w in enumerate(words):
        for ci, ch in enumerate(w):
            code = A.CODE_OF[ch]
            for k, s in enumerate(code):
                d = dot * (1 if s == "." else dash) * j()
                out.append((t, t + d))
                t += d
                if k < len(code) - 1:
                    t += dot * intra * j()
            if ci < len(w) - 1:
                t += dot * letter * j()
        if wi < len(words) - 1:
            t += dot * word * j()
    return out


def render(beeps, lead=0.5, tail=1.2, amp=0.12, seed=1):
    """Audio of a passive buzzer: tone + harmonics, soft edges, wobble, room noise."""
    rng = np.random.default_rng(seed)
    n = int((beeps[-1][1] + lead + tail) * SR)
    t = np.arange(n) / SR
    env = np.zeros(n)
    ramp = int(0.004 * SR)
    for s, e in beeps:
        a, b = int((s + lead) * SR), int((e + lead) * SR)
        env[a:b] = 1.0
        env[a:a + ramp] = np.linspace(0, 1, ramp)
        env[b - ramp:b] = np.linspace(1, 0, ramp)
    # echo tail: the room keeps ringing a little after each beep
    k = np.exp(-np.arange(int(0.02 * SR)) / (0.006 * SR))
    env = np.convolve(env, k / k.sum(), "full")[:n] * 0.25 + env * 0.75
    wob = 1 + 0.15 * np.sin(2 * np.pi * 7 * t)
    tone = (np.sin(2 * np.pi * PITCH * t) + 0.3 * np.sin(2 * np.pi * 2 * PITCH * t)
            + 0.5 * np.sin(2 * np.pi * PITCH / 4 * t))
    hum = 0.01 * np.sin(2 * np.pi * 50 * t)
    return (amp * env * wob * tone + hum + rng.normal(0, 0.004, n)).astype(np.float32), lead


def set_detection(engine):
    engine.sr = SR
    engine.det = A.LevelDetector(SR, "tone", PITCH)
    engine.threshold_db = -42.0
    engine.hysteresis_db = 6.0
    engine.drop_db = 8.0


# ---------------------------------------------------------------- signal plot
def plot_signal(path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    text = "SOS"
    audio, lead = render(keying(text, wpm=16, seed=3), lead=0.25, tail=0.6)
    chars, edges, cur = [], [], []

    def emit(kind, v):
        if kind == "edge":
            edges.append(v)
            if v[1]:
                cur.append(v[0])
        elif kind == "char" and v[0].strip():
            chars.append((v[0], v[1], cur[0], edges[-1][0]))
            cur.clear()

    dec = A.MorseDecoder(emit)
    eng = A.AudioEngine(dec, None)
    set_detection(eng)
    lv, on, dyn = [], [], []
    for i in range(0, len(audio) - BLOCK, BLOCK):
        eng.process(audio[i:i + BLOCK])
        lv.append(eng.level)
        on.append(eng.raw_on)
        dyn.append(eng.dyn_level)
    dec.flush()
    tb = (np.arange(len(lv)) + 1) * BLOCK / SR

    bg, fg, grid = "#0d1117", "#e6edf3", "#30363d"
    green, blue, red, orange = "#3fb950", "#58a6ff", "#ff7b72", "#d29922"
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11, "text.color": fg,
                         "axes.labelcolor": fg, "xtick.color": "#8b949e", "ytick.color": "#8b949e"})
    fig, (ax0, ax1, ax2) = plt.subplots(3, 1, figsize=(12, 6.4), sharex=True, dpi=130,
                                        gridspec_kw={"height_ratios": [1.1, 2, 0.8]})
    fig.patch.set_facecolor(bg)
    for ax in (ax0, ax1, ax2):
        ax.set_facecolor(bg)
        for s in ax.spines.values():
            s.set_color(grid)
        ax.grid(color=grid, lw=0.6, alpha=0.7)

    ta = np.arange(len(audio)) / SR
    step = 20
    ax0.plot(ta[::step], audio[::step], color=blue, lw=0.4, alpha=0.9)
    ax0.set_ylabel("mic")
    ax0.set_yticks([])
    ax0.set_title("What the app hears: a buzzer keying  S O S", loc="left", color=fg,
                  fontsize=14, fontweight="bold", pad=10)

    ax1.plot(tb, lv, color=blue, lw=1.2, label=f"level at {PITCH:.0f} Hz (dB)")
    ax1.axhline(eng.threshold_db, color=red, lw=1.6, label="on threshold")
    ax1.axhline(eng.threshold_db - eng.hysteresis_db, color=orange, lw=1.2, ls="--",
                label="off level (hysteresis)")
    ax1.fill_between(tb, -110, 0, where=np.array(on), color=green, alpha=0.13, step="pre",
                     label="key down")
    ax1.set_ylim(min(lv) - 3, max(lv) + 8)
    ax1.set_ylabel("dB")
    leg = ax1.legend(loc="lower right", ncol=4, fontsize=9, facecolor=bg, edgecolor=grid)
    for t_ in leg.get_texts():
        t_.set_color(fg)

    ax2.fill_between(tb, 0, np.array(on, float), color=green, step="pre", alpha=0.85)
    ax2.set_ylim(-0.2, 1.9)
    ax2.set_yticks([])
    ax2.set_ylabel("key")
    ax2.set_xlabel("seconds")
    for ch, code, s, e in chars:
        mid = (s + e) / 2
        ax2.text(mid, 1.45, f"{code.replace('.', '·').replace('-', '−')}   →  {ch}",
                 ha="center", va="center", color=fg, fontsize=12, fontweight="bold",
                 bbox=dict(boxstyle="round,pad=0.3", fc="#161b22", ec=grid))
    ax2.set_xlim(tb[0], tb[-1])
    fig.tight_layout()
    fig.savefig(path, facecolor=bg)
    plt.close(fig)
    print("wrote", path, "decoded:", "".join(c for c, *_ in chars))


# ---------------------------------------------------------------- GUI shots
class FakeStream:
    def stop(self):
        pass

    def close(self):
        pass


def window_bbox(win):
    """Screen rectangle of a Tk window including its title bar (DWM frame bounds)."""
    win.update()
    hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
    rect = (ctypes.c_long * 4)()
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, rect, ctypes.sizeof(rect)) == 0:
        return tuple(rect)
    return (win.winfo_rootx(), win.winfo_rooty(),
            win.winfo_rootx() + win.winfo_width(), win.winfo_rooty() + win.winfo_height())


def grab(win):
    from PIL import ImageGrab
    return ImageGrab.grab(window_bbox(win), all_screens=True)


def gui_shots():
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    ttk.Style().theme_use("clam")
    app = A.App(root)
    sc = root.winfo_fpixels("1i") / 96
    root.geometry(f"{int(900 * sc)}x{int(760 * sc)}+20+10")
    root.attributes("-topmost", True)

    eng = app.engine
    eng.stream = FakeStream()  # engine.running -> True; audio comes from process() below
    set_detection(eng)
    app.freq_var.set(PITCH)
    app.thr_var.set(eng.threshold_db)
    app.hyst_var.set(eng.hysteresis_db)
    app.drop_var.set(eng.drop_db)
    app.apply_thr()
    app.dev_box["values"] = ["[1] Microphone Array (Realtek(R) Audio)"]
    app.dev_box.current(0)
    app.start_btn.config(text="Stop (F5)")
    app.status.config(text=f"Listening @ {SR} Hz", foreground="green")

    def pump(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            root.update()
            time.sleep(0.01)

    def feed_instant(audio):
        for i in range(0, len(audio) - BLOCK, BLOCK):
            eng.process(audio[i:i + BLOCK])
        pump(0.3)

    pump(0.5)

    # 1) some text already decoded, then a real-time take recorded as a GIF
    warm, _ = render(keying("CQ DE MAYSSAM", wpm=18, seed=5), seed=5)
    feed_instant(warm)
    live, _ = render(keying("HELLO WORLD", wpm=16, seed=7), lead=0.4, tail=1.4, seed=7)
    frames, pos, t0, next_shot = [], 0, time.monotonic(), 0.0
    n = len(live) - BLOCK
    while pos < n:
        now = time.monotonic() - t0
        target = min(n, int(now * SR))
        while pos < target:
            eng.process(live[pos:pos + BLOCK])
            pos += BLOCK
        root.update()
        if now >= next_shot:
            frames.append(grab(root))
            next_shot += 0.1
        time.sleep(0.005)
    pump(0.4)
    frames.append(grab(root))
    print("main text:", repr(app.out_txt.get("1.0", "end-1c")))
    final = grab(root)
    final.save(os.path.join(HERE, "screenshot-main.png"))
    save_gif(frames, os.path.join(HERE, "decoding.gif"))

    # 2) Tune to my keying: someone with short letter gaps and long-ish dashes
    app.clear()
    app.open_tune()
    tw = app.tune_win
    tw.win.geometry(f"{int(820 * sc)}x{int(740 * sc)}+60+30")
    tw.win.attributes("-topmost", True)
    style = dict(wpm=14, dash=2.7, letter=2.6, word=5.2, jitter=0.12)
    for i, phrase in enumerate(["MAYSSAM COFFEE", "PARIS MORSE", "HELLO WORLD"]):
        audio, _ = render(keying(phrase, seed=20 + i, **style), lead=1.3, tail=1.4, seed=20 + i)
        feed_instant(audio)
    # half of the next phrase, so the "next symbol" highlight is visible
    beeps = keying("GOOD COFFEE", seed=40, **style)[:9]
    audio, _ = render(beeps, lead=1.3, tail=0.05, seed=40)
    feed_instant(audio)
    tw.update_stats()
    pump(0.5)
    grab(tw.win).save(os.path.join(HERE, "screenshot-tune.png"))
    print("tune:", tw.tuner.fit() and {k: round(v, 2) for k, v in tw.tuner.fit().items()
                                       if isinstance(v, float)})
    root.destroy()


def save_gif(frames, path, width=760):
    from PIL import Image
    w, h = frames[0].size
    size = (width, int(h * width / w))
    small = [f.convert("RGB").resize(size, Image.LANCZOS) for f in frames]
    # palette from frames across the whole take, so the green "key down" colors are in it
    pick = small[::max(1, len(small) // 12)]
    sheet = Image.new("RGB", (size[0], size[1] * len(pick)))
    for i, f in enumerate(pick):
        sheet.paste(f, (0, i * size[1]))
    pal = sheet.quantize(colors=160, method=Image.MEDIANCUT)
    q = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in small]
    dur = [100] * (len(q) - 1) + [2500]
    q[0].save(path, save_all=True, append_images=q[1:], duration=dur, loop=0, optimize=True)
    print("wrote", path, len(q), "frames", os.path.getsize(path) // 1024, "KB")


if __name__ == "__main__":
    plot_signal(os.path.join(HERE, "signal.png"))
    gui_shots()
