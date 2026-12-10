<p align="center">
  <img src="docs/banner.svg" alt="Morse Listener: hold a buzzer up to your PC, read the text" width="100%">
</p>

<p align="center">
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-3776AB?logo=python&logoColor=white">
  <img alt="numpy" src="https://img.shields.io/badge/numpy-DSP-013243?logo=numpy&logoColor=white">
  <img alt="tkinter GUI" src="https://img.shields.io/badge/GUI-tkinter-2ea44f">
  <img alt="Windows | Linux | macOS" src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-555">
  <img alt="single file" src="https://img.shields.io/badge/app.py-one%20file-ff9f0a">
</p>

<p align="center">
  <b>Decode Morse code from a real buzzer, live, using nothing but your PC's microphone.</b><br>
  Key a message on a cheap passive buzzer and the letters appear on screen as you send them.
</p>

---

<p align="center">
  <img src="docs/decoding.gif" alt="Morse Listener decoding HELLO WORLD in real time" width="760">
  <br><sub>Real-time decode of <code>HELLO WORLD</code>: the meter turns green on each beep, the dots and dashes build up under <i>Current</i>, and each letter is written once the pause after it is long enough.</sub>
</p>

## ✨ Features

| | |
|---|---|
| 🎯 **Listens for one pitch** | *Tone* mode measures energy only at the buzzer's pitch, so voices, fans and keyboard clicks are ignored. *Volume* mode reacts to any loud sound. |
| 🎓 **Learn tone** | Hold one ~2 s beep. The app finds the pitch with an FFT, sets the threshold between beep and silence, and measures how much your buzzer wobbles. |
| 🏃 **Adapts to your speed** | Re-estimates the dot length as you key and separates dots from dashes with 2-means clustering on log durations. |
| 🎹 **Tune to my keying** | Key a few known phrases. The app measures *your* dots, dashes and pauses and fits the decoder to them. |
| 🔊 **Handles echo** | A beep also ends when the level falls well below its own peak, so `dot dot` doesn't merge into one dash in a room with echo. |
| 🧪 **Manual key** | No buzzer? Hold the on-screen key with your mouse to test the decoder. |
| 💾 **Flight recorder** | *Save last 30 s* writes a `.wav` plus every setting, so a bad decode can be replayed offline exactly as it happened. |

## 🚀 Quick start

You need Python 3.9+ with tkinter, and PortAudio (bundled with `sounddevice` on Windows and macOS).

```bash
git clone https://github.com/Mayssam-Hergli/Morse-Decoder-.git
cd Morse-Decoder-
python -m venv .venv
```

<table>
<tr><th>Windows</th><th>Linux / macOS</th></tr>
<tr><td>

```powershell
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app.py
```

</td><td>

```bash
# Debian/Ubuntu: sudo apt install python3-tk libportaudio2
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

</td></tr>
</table>

## 🎛️ Using it

<p align="center">
  <img src="docs/screenshot-main.png" alt="Main window: input, detection, timing and output panels" width="820">
</p>

1. **Pick your microphone** and press **Start** (`F5`).
2. **Stay quiet** and press **Auto calibrate**. It sets the threshold from the background noise.
3. **Recommended: Learn tone.** Press it, hold the buzzer on for about 2 s, then let go. This sets the pitch, threshold, hysteresis and *End beep on drop*.
4. **Send Morse.** Letters appear as you go. `Ctrl+L` clears the text.

**Reading the level meter:** the bar is the live level at the buzzer's pitch (blue = silence, green = key down). The **red** line is where a beep starts, the **dashed orange** line is where it ends (threshold minus hysteresis), and the **white** line is the level that would flip the state right now, including the echo-aware drop.

## 🎹 Tune it to your keying

Everyone's fist is different: some people send short dashes, others barely pause between letters. **Timing → Tune to my keying…** gives you phrases to key and highlights the next dot or dash. Because it knows what each beep *should* be, it can measure your real timing.

<p align="center">
  <img src="docs/screenshot-tune.png" alt="Tune window: learned timing and before/after comparison" width="720">
</p>

In this example the sender's dashes are 2.8× a dot (textbook: 3×) and their pauses between letters are short (2.6× instead of 3×). The default settings read `PARIS MORSE` as `?RISMORH`. The tuned settings decode all three phrases correctly. Press **Apply tuned settings** to push WPM, dash split, letter gap and word gap into the main window (auto-adapt turns off so they stay fixed).

Phrases that contradict their own code (a missed or extra beep) are discarded automatically, so mistakes while tuning don't skew the result. You can also type in your own phrases.

## 🔬 How it works

```mermaid
flowchart LR
    A["🎤 Microphone<br/>5 ms blocks"] --> B["LevelDetector<br/>Goertzel at buzzer pitch → dB"]
    B --> C["Key decision<br/>median of 3 blocks<br/>threshold + hysteresis<br/>+ drop from peak"]
    C -->|"key up / down"| D["MorseDecoder<br/>debounce · mark/gap timing<br/>dot vs dash · letter/word gaps"]
    D -->|"events"| Q[["queue"]]
    Q --> E["🖥️ Tk GUI<br/>polls every 15 ms"]
    D -.->|"edges"| T["Tuner<br/>fits timing to you"]
```

### 1. Hearing the beep

Every 5 ms block of audio becomes a single number: how loud the buzzer's pitch is, in dB. Above the **threshold** the key is down. It only counts as released once the level falls below **threshold − hysteresis**, so a level hovering near the line doesn't flicker on and off.

<p align="center">
  <img src="docs/signal.png" alt="Waveform, level in dB with thresholds, and decoded key state for SOS" width="100%">
  <br><sub>Generated by running a buzzer signal through the app's own <code>AudioEngine</code>: raw mic signal, level at the buzzer pitch with the on/off thresholds, and the resulting key state, decoded as <b>S O S</b>.</sub>
</p>

Real rooms make this harder than it looks. A few things the detector handles:

- **Echo and mic AGC:** between two quick dots the sound may never get quiet. So a beep also ends when the level drops `drop_db` below *that beep's own peak*. The next beep starts on a rise out of that valley.
- **Buzzer wobble:** cheap buzzers flutter. Dips shorter than ~25 ms (and never more than 0.6 of a dot) are ignored, and *Learn tone* measures the wobble so the drop setting stays deeper than it.
- **Harmonics:** a passive buzzer driven at 700 Hz is often loudest at 2800 Hz. *Learn tone* just locks onto whichever peak is strongest.
- **Windows noise suppression** sends exact digital zeros between beeps. Calibration ignores them so they don't fake a "silence" level.

### 2. Turning beeps into letters

<p align="center">
  <img src="docs/timing.svg" alt="Morse timing: dot 1, dash 3, gaps 1, 3 and 7 units" width="100%">
</p>

The decoder only ever sees *key down at time t* and *key up at time t*. Its clock is the audio sample count rather than the wall clock, so GUI lag can't distort timing. From the durations:

- **Dot length:** the shortest recent beeps and gaps are about 1 dot. Their average gives the speed (WPM = 1.2 / dot seconds).
- **Dot or dash?** With auto-adapt on, recent beeps are split into two clusters on a **log** scale. Dot vs dash is a ratio, and on a linear scale one very long beep would drag real dashes into the "dot" group.
- **End of letter / word:** silence longer than *letter gap* (default 2.5 dots) ends the letter. Longer than *word gap* (5.5 dots) adds a space.

## 🩺 Troubleshooting

| Symptom | Fix |
|---|---|
| `sounddevice unavailable` | PortAudio is missing: `sudo apt install libportaudio2` on Linux. |
| Random letters when nobody is keying | Raise the threshold, or switch to **Tone** mode and set the buzzer's pitch (or use *Learn tone*). |
| One beep read as several | Raise **Hysteresis** / **Ignore dips**, or raise **End beep on drop**. |
| `dot dot` read as a dash | The sound never gets quiet between them: lower **End beep on drop** (6 dB = half the amplitude). |
| Letters split or merged | Run **Tune to my keying**, or adjust *Letter gap* / *Word gap* by hand with auto-adapt off. |

### Debugging with recordings

**Save last 30 s** writes `recordings/rec_<date>_<time>.wav` plus a `.json` holding every detection and timing setting and the decoded text. To reproduce exactly what the app did, feed the wav through `AudioEngine.process()` in 5 ms blocks. No microphone is needed.

<details>
<summary><b>📖 Morse code table</b></summary>

| | | | | | |
|---|---|---|---|---|---|
| A `·−` | B `−···` | C `−·−·` | D `−··` | E `·` | F `··−·` |
| G `−−·` | H `····` | I `··` | J `·−−−` | K `−·−` | L `·−··` |
| M `−−` | N `−·` | O `−−−` | P `·−−·` | Q `−−·−` | R `·−·` |
| S `···` | T `−` | U `··−` | V `···−` | W `·−−` | X `−··−` |
| Y `−·−−` | Z `−−··` | 0 `−−−−−` | 1 `·−−−−` | 2 `··−−−` | 3 `···−−` |
| 4 `····−` | 5 `·····` | 6 `−····` | 7 `−−···` | 8 `−−−··` | 9 `−−−−·` |
| . `·−·−·−` | , `−−··−−` | ? `··−−··` | / `−··−·` | = `−···−` | @ `·−−·−·` |

Prosigns: `<SK>` `···−·−` (end of contact), `<ERR>` `········` (error). Unknown codes show as `?`.

</details>

## 🗂️ Project layout

```
app.py              the whole app: DSP, decoder, tuner, GUI
requirements.txt    sounddevice, numpy
CLAUDE.md           architecture notes for contributors
docs/               README images
docs/make_assets.py regenerates the screenshots, GIF and signal plot
recordings/         "Save last 30 s" output (git-ignored)
```

The screenshots and GIF in this README come from the real app. `docs/make_assets.py` synthesizes a buzzer, pushes it through `AudioEngine.process()` block by block as a sound card would, and captures the window (Windows). Run `python docs/make_assets.py` to refresh them after UI changes.

---

<p align="center"><code>−−··· &nbsp; ···−−</code><br><sub>73 and happy keying</sub></p>
