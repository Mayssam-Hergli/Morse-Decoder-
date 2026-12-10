# Morse Listener: architecture

Everything lives in `app.py`. Run: `.venv/bin/python app.py`. Deps: `sounddevice`, `numpy`, tkinter (stdlib). No tests, no build step.

## Data flow

```
mic -> sd.InputStream callback (audio thread, 5 ms blocks)
    -> AudioEngine.process(): LevelDetector.level_db() -> threshold + hysteresis -> raw_on (bool)
    -> MorseDecoder.update(t, raw_on) -> emit(kind, value)
    -> queue.Queue  ->  App.poll() (Tk main thread, every ~15 ms) -> widgets
```

The queue is the only bridge between the audio thread and Tk. Never touch widgets from the audio callback.

## Classes

- `LevelDetector`: block -> dB. `tone` mode = single-frequency (Goertzel-style, Hann-windowed) energy at the buzzer pitch; `volume` mode = RMS. Reference vectors are cached per block length; `set_freq` clears the cache.
- `MorseDecoder`: timing state machine. Fed `(time, key_down)`; debounces (12 ms), measures mark/gap durations, classifies dot/dash, ends letters/words on silence (`letter_gap`/`word_gap` in dot units). With `auto` on it re-estimates the dot length from recent marks/gaps and splits dot/dash using 2-means over the log of recent marks (log: one very long beep must not drag dashes into the dot group). Emits `key`, `symbols`, `char`, `wpm`. Time is injected, so it is testable without audio.
- `AudioEngine` key decision (`_decide`, on the median of the last `MEDIAN_BLOCKS` 5 ms levels): on above `threshold_db`; off below `threshold_db - hysteresis_db` OR `drop_db` under the current beep's peak (`mark_peak`, decays slowly). After a drop-off whose gap stayed above the fixed off level, it restarts on a rise of `drop_db` out of the valley or on getting back within `drop_db/2` of the previous peak. `drop_db = 0` = fixed threshold only. The decoder then ignores offs shorter than `dip` (capped at 0.6 dot), keeping the change's start time so durations are unbiased.
- Learn tone (`_capture_done`, 4 s, user holds one ~2 s beep; its beeps are kept out of the decoder and the decoder is reset after): pitch from FFT (a passive buzzer is often loudest at a harmonic, e.g. 2800 Hz for a 700 Hz keyer, which is fine); levels via `_two_levels` ignoring digital-zero blocks (Windows noise suppression sends exact zeros between beeps); threshold = max(35 % of the span, room-sound p99 + 6 dB) clamped to [beep - 40, beep - 10]; hysteresis = 25 % of beep-minus-threshold, 4..10 dB (a span-based value was 16 dB and merged dot+dash); `_beep_wobble_db` = deepest dip inside the middle of the longest beep -> `drop_db = max(6, wobble + 4)`, or 0 if that exceeds 20 (sags to near silence: depth can't tell gaps from wobble).
- `AudioEngine`: owns the stream, threshold/hysteresis, a level meter value, and `begin_capture(kind, seconds)` for calibration (`levels` = record dB values, `audio` = record raw samples; result arrives as a `capture_done` event). `process(x)` takes one mono block and can be called directly without a mic.
- `App`: Tk GUI. `apply_*` methods push widget settings into the engine/decoder. `_capture_done` implements Auto calibrate (threshold = 95th-percentile noise + 12 dB) and Learn tone (FFT peak 250 Hz..8 kHz -> pitch, threshold between beep and silence levels). The manual key feeds the decoder from `time.monotonic()` inside `poll` when not listening.

- `Tuner` (pure logic, no Tk): "Tune to my keying". Fed the decoder's `edge` events `(t, down)`; labels each mark/gap with what the current phrase (`TUNE_PHRASES`, `phrase_plan`) expects, discards phrases whose timing contradicts the code (missed/extra symbol), waits for `QUIET` s of silence before the next phrase, and `fit()` returns decoder settings (`wpm`, `split`, `letter_gap`, `word_gap`, `auto=False`) from percentile boundaries between the groups. `replay(edges, settings)` re-decodes recorded edges for before/after comparison.
- `TuneWindow`: Toplevel GUI around `Tuner`; `App.poll` forwards `edge` events and calls `tick()` (abandons a phrase after `Tuner.TIMEOUT` s of wall-clock silence). `App.apply_settings` pushes a fit into the Timing panel.

`MORSE` at the top is the code table (`<ERR>`, `<SK>` prosigns included).

## Gotchas

- Debugging real hardware: "Save last 30 s" writes `recordings/rec_*.wav` + `.json` (all settings, decoded text). Replay the wav through `AudioEngine.process` in 5 ms blocks to reproduce exactly what the app did.

- Decoder time comes from the audio frame count (`frames / sr`), not the wall clock, so it is immune to GUI lag.
- Unknown codes decode as `?`.
- Changing sample rate = restarting the engine (`start` rebuilds the detector).
