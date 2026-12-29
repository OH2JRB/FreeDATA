# Modem, Audio and Radio Control

This document covers the signal-processing core of `freedata_server`: audio capture and playback, the codec2 binding, the modulator and demodulators, CW identification, and the radio control backends.

Files covered:

| Area | Files |
|---|---|
| Modem orchestration | [modem.py](../modem.py) |
| TX / RX DSP | [modulator.py](../modulator.py), [demodulator.py](../demodulator.py), [fsk_early.py](../fsk_early.py), [signal_detector.py](../signal_detector.py) |
| codec2 binding | [codec2.py](../codec2.py), [codec2_filter_coeff.py](../codec2_filter_coeff.py), `lib/codec2/` |
| Audio | [audio.py](../audio.py), [audio_buffer.py](../audio_buffer.py), [audio_backend.py](../audio_backend.py) |
| CW / test tone | [cw.py](../cw.py), [command_transmit_sine.py](../command_transmit_sine.py) |
| Radio control | [radio_manager.py](../radio_manager.py), [rigctld.py](../rigctld.py), [flrig.py](../flrig.py), [serial_ptt.py](../serial_ptt.py), [rigdummy.py](../rigdummy.py) |

---

## 1. Overview and signal flow

`modem.RF` ([modem.py](../modem.py)) is the central object. `ServiceManager` creates it (`ctx.rf_modem = modem.RF(ctx)`), starts the frame dispatcher, then calls `start_modem()`. `RF` owns one `Demodulator` and one `Modulator`.

Fixed rates:

| Constant | Value | Where |
|---|---|---|
| `AUDIO_SAMPLE_RATE` | 48000 Hz (sound card side) | `modem.RF` |
| `modem_sample_rate` | `codec2.api.FREEDV_FS_8000` = 8000 Hz (codec2 side) | `modem.RF`, `Modulator` |
| `FDMDV_OS_48` | 6 (48k/8k ratio; asserted at `RF.__init__`) | [codec2.py](../codec2.py) |
| `RX_DSP_BLOCK_48K` | 4800 samples (100 ms, 800 samples at 8 kHz) | `modem.RF` |
| Output stream blocksize | 2400 samples (50 ms) | `RF.init_audio` |
| `AUDIO_STREAMING_CHUNK_SIZE` | 800 samples (one RX DSP block at 8 kHz, 100 ms) | `modem.RF` |

### RX path

```mermaid
flowchart TD
    A[sounddevice InputStream<br/>48 kHz int16 mono, blocksize=0, latency=AUDIO.rx_buffer_ms] -->|sd_input_audio_callback<br/>copy + put_nowait| B[rx_audio_in_queue<br/>maxsize=100, drops counted]
    B --> C[rx_audio_processing_worker thread]
    C --> D[process_rx_audio_block<br/>append to rx_audio_carry_48k,<br/>cut whole 4800-sample blocks]
    D --> E[run_rx_audio_dsp]
    E --> F[resampler.resample48_to_8<br/>4800 -> 800 samples]
    F --> G[ctx.audio_rx_queue<br/>websocket audio stream /audio_rx,<br/>not while transmitting,<br/>put_nowait, dropped when full]
    F --> H[optional normalize_audio<br/>+ set_audio_volume rx_audio_level]
    H --> I[audio.calculate_fft<br/>if not transmitting]
    I --> J[ctx.modem_fft + channel busy / slot busy state]
    H --> K[push into each mode's audio_buffer<br/>where decode == True]
    K --> L[Demodulator thread per mode<br/>freedv_rawdatarx]
    L -->|full frame| M[rf_modem.data_queue_received]
    M --> N[frame_dispatcher.worker_receive]
```

### TX path

```mermaid
flowchart TD
    A[caller: rf_modem.transmit mode, repeats, repeat_delay, frames] --> B[demodulator.reset_data_sync<br/>state_manager.waitForTransmission / setTransmitting True]
    B --> C[Modulator.create_burst<br/>tx_delay silence + preamble + frame+CRC16 + postamble + repeat_delay silence<br/>8 kHz int16]
    C --> D[optional normalize_audio tx_auto_audio_level<br/>set_audio_volume tx_audio_level]
    D --> E[tx_resampler.resample8_to_48]
    E --> F[enqueue_audio_out]
    F --> G[radio_manager.set_ptt True<br/>event_manager.send_ptt_change True]
    F --> H[pad + slice into 2400-sample blocks<br/>audio_out_queue]
    H --> I[sd_output_audio_callback<br/>plays one block per callback,<br/>FFT of TX audio]
    I -->|queue empty| J[state_manager.setTransmitting False]
    J --> K[enqueue_audio_out wakes on transmitting_event<br/>radio_manager.set_ptt False, send_ptt_change False]
```

Other TX sources that go through `enqueue_audio_out` (already at 48 kHz, no resampling):

- `RF.transmit_sine()` - 30 s, 1500 Hz tone, normalized then scaled by `tx_audio_level`. Triggered by `TransmitSine` in [command_transmit_sine.py](../command_transmit_sine.py); `RF.stop_sine()` clears `audio_out_queue` and resets the transmitting state.

In test mode (`ctx.TESTMODE`), `transmit()` only puts `[mode, frames]` into `ctx.TESTMODE_TRANSMIT_QUEUE` and returns; `start_modem()` skips audio init, creates the `resampler` and `tx_resampler`, and starts the demodulator threads with no stream.

`RF` uses two `codec2.resampler` instances because a resampler keeps filter memory between calls: `resampler` for the RX worker (`resample48_to_8`), and `tx_resampler` for the TX path (`resample8_to_48` in `transmit()`, `resample48_to_8` for the TX FFT in `sd_output_audio_callback`).

---

## 2. codec2 ctypes binding ([codec2.py](../codec2.py))

### Library location and loading

The module loads the shared library at import time:

1. Search directory `codec2_dir`: `install_paths.lib_dir("codec2")`, the `lib/codec2/` folder of the
   install. From source or pip that is `freedata_server/lib/codec2/`; in a Nuitka standalone build,
   where the modules are in `<dist>/freedata_server/` and `--include-data-dir=lib=lib` puts the files
   in `<dist>/lib/`, it is `<dist>/lib/codec2/`. (`__compiled__.containing_dir` is not used: it is the
   folder that holds the `.dist` folder, one level above the build.)
2. Recursive glob under `codec2_dir`, by `sys.platform`:

   | Platform | Glob |
   |---|---|
   | `linux` | `**/*libcodec2*` |
   | `darwin` | `**/*libcodec2*.dylib` |
   | `win32` / `win64` | `**/*libcodec2*.dll` |
   | other | none |

3. Each match is tried with `ctypes.CDLL()`; the first that loads wins. The `OSError` of each one that
   does not load is kept.
4. If none loads, it writes `[FATAL] Libcodec2 not loaded - exiting with code 3` to stderr, with each
   file and its error (or the folder searched when nothing matched), and calls
   `sys.exit(constants.EXIT_CODEC2_NOT_LOADED)`, exit code 3. This happens while `server.py` imports,
   before logging is set up, so the message is on stderr, not in the log file.

Bundled binaries in `lib/codec2/`:

| File | Notes |
|---|---|
| `libcodec2.dll` | Windows |
| `libcodec2.so` | Linux |
| `libcodec2.1.3.dylib` | macOS |
| `arm64_libcodec2.1.3.dylib` | macOS arm64 |

On macOS both `.dylib` files match the glob; whichever `CDLL` accepts first is used.

### FREEDV_MODE enum

| Member | Value | How it is opened | Use in this subsystem |
|---|---|---|---|
| `signalling` | 19 | `freedv_open(19)` | Signalling frames; always decoded. Same value as `datac13`. |
| `signalling_ack` | 20 | `freedv_open(20)` | Signalling ACKs. Same value as `datac14`. |
| `datac0` | 14 | `freedv_open` | TX instance opened; RX instance opened, not enabled by default |
| `datac1` | 10 | `freedv_open` | ARQ speed level 3 ([arq_session.py](../arq_session.py)) |
| `datac3` | 12 | `freedv_open` | Opened for TX/RX |
| `datac4` | 18 | `freedv_open` | ARQ speed level 1, the lowest chosen by SNR; decoded by default and always re-enabled by `set_decode_mode` |
| `datac13` | 19 | alias of `signalling` | |
| `datac14` | 20 | alias of `signalling_ack` | |
| `data_ofdm_200` | 21200 | `freedv_open_advanced(21, ofdm config)` | Custom OFDM |
| `data_ofdm_250` | 21250 | advanced, custom OFDM | |
| `data_ofdm_500` | 21500 | advanced, custom OFDM | ARQ speed level 2 |
| `data_ofdm_1700` | 211700 | advanced, custom OFDM | |
| `data_ofdm_2438` | 2124381 | advanced, custom OFDM | ARQ speed level 4 |
| `data_vhf_1` | 201 | `freedv_open_advanced(9, fsk config)` | 4-FSK; decoded when `EXP.enable_vhf` |
| `data_fsk4_50` | 202 | `freedv_open_advanced(9, fsk config)` | HF 4-FSK for auroral paths ([fading-channels.md](fading-channels.md), section 8); ARQ speed level 0, which sessions fall back to after failures, signalling included ([arq-sessions.md](arq-sessions.md), section 4.1); decoded by default unless `EXP.enable_vhf` |

Because `datac13`/`datac14` share values with `signalling`/`signalling_ack`, Python's `Enum` makes them aliases: iterating `FREEDV_MODE` (and `len(FREEDV_MODE)`) yields 13 members, and `FREEDV_MODE.datac13 is FREEDV_MODE.signalling`.

Helpers: `freedv_get_mode_value_by_name(name)`, `freedv_get_mode_name_by_value(value)`, `open_instance(mode)`, `get_bytes_per_frame(mode)` (opens an instance for the query and closes it).

`FREEDV_MODE_USED_SLOTS` maps modes to a 5-element boolean list matching the 5 FFT slots in `audio.SLOT_RANGES`; used by ARQ speed levels.

### Custom mode configurations

`OFDM_CONFIG` mirrors codec2's `struct OFDM_CONFIG` (centre freqs, `fs`, `rs`, `ts`, `tcp`, `nc`, `ns`, `np`, `bps`, `nuwbits`, `tx_uw[64]`, LDPC `codename`, clipping, TX/RX BPF, `amp_scale`, `fmin`/`fmax`, etc.). `FREEDV_ADVANCED` holds FSK parameters plus a pointer to an `OFDM_CONFIG`.

`create_default_ofdm_config()` builds a 1500 Hz centred, 8 kHz, `streaming` data-mode config; each OFDM mode then overrides fields:

| Mode | nc | np | tcp | nuwbits | LDPC code | TX BPF | BPF bandwidth / taps |
|---|---|---|---|---|---|---|---|
| `data_ofdm_200` | 3 | 18 | 0.006 | 48 | `H_256_512_4` | off | 400 Hz / 101 |
| `data_ofdm_250` | 4 | 47 | 0.006 | 32 | `H_1024_2048_4f` | on | 400 Hz / 101 |
| `data_ofdm_500` | 8 | 32 | 0.006 | 56 | `H_1024_2048_4f` | on | 600 Hz / 100 |
| `data_ofdm_1700` | 27 | 38 | 0.006 | 16 | `H_4096_8192_3d` | off | 2000 Hz / 100 |
| `data_ofdm_2438` | 39 | 52 | 0.004 | 24 | `H_16200_9720` | on | 2700 Hz / 100 |

`data_vhf_1`: FSK with `M=4`, `Rs=200`, `tone_spacing=400`, `interleave_frames=1`, `H_256_512_4`, `first_tone` centred on 1500 Hz via `get_centered_first_tone`.

`data_fsk4_50`: the same with `Rs=50` and `tone_spacing=150` (tones 1275 to 1725 Hz, about 550 Hz wide, slot 3): 32-byte frames (30 bytes of payload) of 5.44 s, 44 bps. Its payload is whitened: `codec2.whiten(mode, payload)` XORs it with PRBS9 (x^9 + x^5 + 1, all ones at the start) for the modes in `WHITENED_MODES`. FSK_LDPC has no scrambler, so a zero-padded frame would otherwise come out nearly all one tone, which the receiver cannot follow on a fading path ([fading-channels.md](fading-channels.md), section 8). The modulator whitens the whole 30-byte payload, padding included, before the CRC; the demodulator undoes it on every frame it passes on (`unwhiten`).

Both are listed in `fsk_configurations`, which `open_instance()` and the demodulator's FSK handling go by.

BPF prototypes come from `codec2_filter_coeff.generate_filter_coefficients(Fs, bandwidth, taps)` ([codec2_filter_coeff.py](../codec2_filter_coeff.py)): a sinc low-pass `B*sinc(n*B)` returned as a ctypes float array with all real parts followed by all imaginary parts (`np.hstack`), length `2*taps`. `testFilter` is a 3-tap placeholder used by the default config.

### Wrapped C functions

| C function | Used by |
|---|---|
| `freedv_open`, `freedv_open_advanced` | `open_instance` |
| `freedv_get_bits_per_modem_frame` | bytes per frame (TX and RX) |
| `freedv_get_n_tx_modem_samples`, `..._preamble_...`, `..._postamble_...` | modulator buffer sizing |
| `freedv_rawdatatx`, `freedv_rawdatapreambletx`, `freedv_rawdatapostambletx` | modulator |
| `freedv_gen_crc16` | modulator CRC (`argtypes = [c_char_p, c_int]`, `restype = c_ushort`) |
| `freedv_nin`, `freedv_rawdatarx`, `freedv_get_rx_status` | demodulator loop |
| `freedv_set_frames_per_burst`, `freedv_set_sync` | demodulator setup / sync reset (OFDM modes only) |
| `freedv_close` | closing FSK instances replaced by the receiver restart, and the one `get_bytes_per_frame` opens |
| `freedv_get_modem_stats` | SNR |
| `freedv_get_mode`, `freedv_get_modem_symbol_rate` | converting the FSK modes' SNR to 3 kHz (`snr_correction_db`) |
| `freedv_get_modem_extended_stats` (`MODEMSTATS` struct) | frequency offset (`foff`) and scatter (`rx_symbols`) |
| `fdmdv_48_to_8_short`, `fdmdv_8_to_48_short` | `resampler` |

All wrapped functions declare `argtypes` (the `fdmdv_*` resampler functions declare no `restype`). Instance handles and data/sample buffers are declared as `c_void_p` (so NumPy `.ctypes` objects and `ctypes` string buffers can be passed). Functions returning `void` (`freedv_set_sync`, `freedv_rawdatatx`, `freedv_set_frames_per_burst`, `freedv_get_modem_stats`, `freedv_ofdm_print_info`) have `restype = None`. `freedv_rawdatapreambletx` / `freedv_rawdatapostambletx` take two arguments (`freedv`, output buffer). `freedv_open_advanced.argtypes = [c_int, POINTER(FREEDV_ADVANCED)]` is set after the `FREEDV_ADVANCED` struct is defined.

`api.rx_sync_flags_to_text` maps the 4-bit rx status (`E`rrors, `B`its, `S`ync, `T`rial) to text for logging.

### `codec2.resampler`

Keeps filter memory between calls (`filter_mem48` 48 taps, `filter_mem8` 8 taps).

- `resample48_to_8(in48)`: asserts `int16` and `len % 6 == 0`; returns `len/6` samples.
- `resample8_to_48(in8)`: returns `6*len` samples.

### `codec2.audio_buffer`

Linear, mutex-protected int16 buffer by David Rowe. `push()` asserts it does not overflow; `pop(n)` shifts the remaining samples to the start. Data always starts at index 0, which is what `freedv_rawdatarx(..., audiobuffer.buffer.ctypes)` relies on.

---

## 3. Modulator ([modulator.py](../modulator.py))

`init_codec2()` opens one TX instance per mode (`datac0/1/3/4/13/14`, `data_ofdm_200/250/500/1700/2438`, `data_vhf_1`, `data_fsk4_50`).

`create_burst(mode, repeats, repeat_delay, frames)`:

1. Looks up the instance; `signalling_ack` -> DATAC14 instance, `signalling` -> DATAC13 instance. An unknown mode only prints `"wrong mode"` and then fails on the unbound `freedv`.
2. Prepends `MODEM.tx_delay` ms of silence (for PTT switching time).
3. For each repeat, for each frame (a single `bytearray` is wrapped in a list):
   - preamble (`freedv_rawdatapreambletx`) - skipped if `EXP.enable_vhf`, and always for `data_fsk4_50` (codec2's FSK preamble would add 2 s per frame)
   - frame (`transmit_create_frame`): pads to `bytes_per_frame - 2`, appends big-endian CRC16 from `freedv_gen_crc16`, modulates with `freedv_rawdatatx`
   - postamble - skipped likewise
4. After each repeat appends `repeat_delay` ms of silence.

Returns raw bytes of 8 kHz int16 samples.

---

## 4. Demodulators ([demodulator.py](../demodulator.py))

### Per-mode state

`Demodulator.MODE_DICT` is a class attribute keyed by mode value (13 entries, see aliasing above), which `__init__` deep-copies into the instance, so every demodulator has its own table. Each entry: `decode`, `bytes_per_frame`, `bytes_out`, `audio_buffer`, `nin`, `instance`, `state_buffer`, `name`, `decoding_thread`, `decode_failures` (frames found but not decoded, rx status 10, counted when the status turns to 10 and read and reset by `take_decode_failures(modes)` for the ARQ IRS), and for the FSK receiver restart and early decoding (below) `frame_samples`, `fsk_history`, `fsk_replay`, `fsk_reset`, `retired_instance`, `fsk_early`, `fsk_seen`, `fsk_pending`.

`init_codec2_mode(mode)` opens an instance, sets frames-per-burst to 1, reads `freedv_nin`, and allocates an RX buffer of `2 * AUDIO_FRAMES_PER_BUFFER_RX` = 9600 samples (1.2 s at 8 kHz), or `freedv_get_n_max_modem_samples() + AUDIO_FRAMES_PER_BUFFER_RX` when that is more. The buffer must hold the most the mode asks for at once (`nin`) plus an incoming block: `data_fsk4_50` asks for up to 8160 samples and gets 12960; with 9600 an incoming block would be dropped as overflow while the decoder still waits for samples, and decoding would stop.

| `EXP.enable_ring_buffer` | Buffer class |
|---|---|
| false (default path) | `codec2.audio_buffer` |
| true | `audio_buffer.CircularBuffer` ([audio_buffer.py](../audio_buffer.py)) - condition-variable ring buffer whose `push` blocks when full and `pop` blocks until `n` samples exist; after each pop it re-packs valid data to index 0 so codec2 can read from the start of the array |

### Threads

`start(stream)` starts one daemon thread per `MODE_DICT` entry (named after the mode) running `demodulate_audio(mode)`. **All modes get a thread**, but only modes with `decode == True` receive audio from `RF.run_rx_audio_dsp`, so the others idle.

Loop (every 10 ms, while the stream is active and `shutdown_flag` unset, or in TESTMODE):

1. FSK modes only: if `fsk_reset` is set and the modem is not transmitting, `restart_fsk(mode, replay=False)`.
2. When `nin` samples are available (FSK modes take them from `fsk_replay` first, completing its last block with new audio):
   - If not transmitting: `nbytes = freedv_rawdatarx(...)`, read `rx_status`. Any non-zero status sets `is_codec2_traffic_counter = 5` (shared across threads); the counter decrements per iteration and drives `state_manager.set_channel_busy_condition_codec2(True/False)`. Status 10 is appended to `state_buffer`, and counted in `decode_failures` when the status turns to 10.
   - If transmitting: `nbytes = 0` and `reset_data_sync()` (sets sync 0 on every OFDM instance and `fsk_reset` on every FSK mode).
   - FSK modes keep the last 1.5 frame lengths of samples in `fsk_history`, and feed the new samples to the early decoder (`decode_fsk_early`, below), which passes on the frames it has decoded once their audio has ended; `pop` the samples taken from the audio buffer and refresh `nin = freedv_nin()`.
3. If `nbytes == bytes_per_frame`: compute SNR and scatter, then put onto `ctx.rf_modem.data_queue_received`:

   ```python
   {
       "payload": bytes(bytes_out),
       "freedv": freedv,
       "bytes_per_frame": ...,
       "snr": ...,
       "frequency_offset": ...,
       "mode_name": ...,
   }
   ```

   The payload is a copy, because `bytes_out` is overwritten by the next decode. For FSK modes, a frame already decoded within the last two frame lengths of audio (by the early decoder or the replay, `fsk_is_new`) is not put on the queue again, and `restart_fsk(mode, replay=True)` follows.

   `frame_dispatcher.DISPATCHER.worker_receive` ([frame_dispatcher.py](../frame_dispatcher.py)) consumes this queue.

On an unexpected exception the loop logs and calls `audio.sd._terminate()`; PortAudio "not initialized" / "invalid stream pointer" errors are treated as normal shutdown.

### FSK receiver restart

codec2's FSK_LDPC receiver (`data_vhf_1`), once it has decoded a frame, checks for the next one only at the same position and searches again one frame length later, so a burst that starts within about a frame of the previous one is lost. `freedv_set_sync()` and `freedv_set_frames_per_burst()` only act on OFDM modes, so they cannot reset it. See [fading-channels.md](fading-channels.md), section 7.

`restart_fsk(mode, replay)` therefore opens the codec2 instance again (frames per burst 1). With `replay`, after every decoded FSK frame, the last `FSK_REPLAY_FRAMES` (1.5) frame lengths of audio (`fsk_history`) are decoded again by the new instance, so a burst that has already begun is still found, even when codec2 decoded the frame before it a little more than a frame length after its end. Without replay, after transmitting, the receiver and the early decoder simply start afresh. The restart runs only in the mode's own decoding thread; the replaced instance is kept in `retired_instance` and closed (`freedv_close`) at the next restart, so a pointer another thread has just read stays valid meanwhile.

The replay decodes some frames twice. `fsk_is_new(mode, payload)` drops a frame decoded again within `FSK_DUPLICATE_FRAMES` (2) frame lengths of audio (`fsk_seen`, by sample time); ARQ repeats a frame only after its timeout, 20 s or more on `data_fsk4_50`. `fsk_seen_recently` prunes older entries first, also for the early decoder, so such a repeat counts as new.

### Signal detector

`Demodulator.signal_detector` ([signal_detector.py](../signal_detector.py)) finds transmissions on the channel by their power, for the ARQ sessions: on a strongly fading path the OFDM modes do not sync on a frame, so codec2 reports nothing. `RF.run_rx_audio_dsp` ([modem.py](../modem.py)) pushes every 8 kHz block to it, before the auto level (which would hide the steps in power), marked while transmitting. It keeps 0.1 s block powers for a minute; the noise floor is the lowest 0.5 s average, signal is 3 dB above it. `segments(since)` lists the signals as (start, end) in `time.monotonic()`, `receiving()` tells whether one is on now. See [fading-channels.md](fading-channels.md), section 8.

### Early FSK decoding

The FSK_LDPC receiver decodes a frame only after another frame length of audio, up to 5.4 s after the end of a `data_fsk4_50` frame. `FskEarlyDecoder` ([fsk_early.py](../fsk_early.py)), one per FSK mode (`fsk_early`), gets most frames within a second of their end:

1. `push(samples, stats, known)` keeps the last 1.25 frame lengths of audio and its sample time (`time`). About once a second it opens a fresh codec2 instance on that audio followed by a frame length of zeros. The LDPC decoder takes the zeros as erasures, so a frame decodes from its end on, sometimes before.
2. For each frame decoded and not yet `known`, `locate_end()` modulates it again (`codec2.modulate_frame`), computes the energy at each tone over one symbol for every sample of the received audio and of the frame, and correlates the received tone energies (normalised per sample) with the frame's tone sequence. The best offset gives the frame's end; the score is the mean share of the tone energy on the frame's tones. Frames below `MIN_SCORE` (0.6) are dropped and left to the regular receiver.
3. `decode_fsk_early` puts the frame into `fsk_pending` with a release time of its end plus `FSK_RELEASE_MARGIN` (0.2 s), and onto `data_queue_received` once the mode's audio has reached it, so the station never answers a frame that is still on the air. While transmitting, the early decoder only counts the time and forgets its audio.

In the channel simulator the end is located within 1 ms on `awgn`, 2 ms on `hl_moderate` and 6 ms on `hl_disturbed`, and 10, 8 and 5 to 6 of 10 frames are decoded early. It costs about 1% of one CPU core per FSK mode. See [fading-channels.md](fading-channels.md), section 8.

### Signal reports

| Function | Source | Output |
|---|---|---|
| `calculate_snr` | `freedv_get_modem_stats` | SNR in a 3 kHz noise bandwidth for every mode: the OFDM modes give it so, the FSK_LDPC modes give it in about the symbol rate and get `codec2.snr_correction_db` = -10·log10(3000/Rs) added (-17.8 dB for `data_fsk4_50`, -11.8 dB for `data_vhf_1`; they used to read that much too high). Rounded to whole dB (`int`; it used to be cut toward 0, so -0.9 dB read 0), `None` on error (it used to be 0). `FrameHandler.handle` passes 0 to the frame's other uses as before and marks it (`snr_known`); ARQ sessions and P2P connections get `None` (`session_snr`) and leave it out of the SNR their speed level goes by |
| `get_frequency_offset` | `MODEMSTATS.foff` | `-round(foff)` Hz |
| `get_scatter` | `MODEMSTATS.rx_symbols` | non-zero points (scaled `//1000`) sent via `event_manager.send_scatter_change`; all points if fewer than 150, else every 10th |

### Enabling / disabling modes

Initial state (constructor):

| `EXP.enable_vhf` | Decoded modes |
|---|---|
| false | `signalling`, `signalling_ack`, `datac4`, and `data_fsk4_50` with `MODEM.enable_fsk` |
| true | `data_vhf_1`, `signalling`, `signalling_ack` |

`set_decode_mode(modes_to_decode=None, is_arq_irs=False, is_p2p_connection=False)` resets all to false, then:

- `signalling` always on; `data_vhf_1` on if `enable_vhf`
- `signalling_ack` off only when `is_arq_irs and not is_p2p_connection`
- `datac4` always on; `data_fsk4_50` on unless `enable_vhf` (0.05 s of CPU per minute of audio, `datac4` 0.31 s)
- applies the `{mode_value: bool}` overrides in `modes_to_decode`
- `data_fsk4_50` off whatever was asked when `MODEM.enable_fsk` is off (`config.fsk_modes_enabled`)

Callers: [arq_session_irs.py](../arq_session_irs.py), [arq_session_iss.py](../arq_session_iss.py), [p2p_connection.py](../p2p_connection.py).

`shutdown()` sets `shutdown_flag` and joins each thread with a 3 s timeout.

---

## 5. Audio ([audio.py](../audio.py), [modem.py](../modem.py))

### Loading PortAudio ([audio_backend.py](../audio_backend.py))

Importing `sounddevice` initializes PortAudio and raises if that fails (libportaudio
missing, or no PulseAudio/PipeWire server on Linux). So no module imports it at load
time: `audio_backend.get_sounddevice()` imports it on first use and raises
`AudioUnavailableError` on failure. A failed import is retried on the next call.
Without audio the server, API and GUI keep running: `get_audio_devices()` returns
empty lists, `test_audio_devices()` returns `[False, False]`, so `ServiceManager`
doesn't start the modem and sends the `modem failed` event. Shutdown and cleanup code
use `loaded_sounddevice()`, which never triggers a load.

### Device enumeration and selection

- `get_audio_devices()` runs `fetch_audio_devices` in a separate `multiprocessing.Process` (comment: to avoid PortAudio crashes on Raspberry Pi), joined with a 3 s timeout, and returns `(inputs, outputs)` lists. Used by the devices API ([api/devices.py](../api/devices.py)).
- `fetch_audio_devices` iterates `sd.query_devices()`, skips names starting with `DAX RESERVED` or `DAX IQ` (Flex Radio), and emits `{"id", "name", "api", "native_index"}` for devices with input or output channels.
- `id` = `device_crc(device)`: hex CRC16 (`helpers.get_crc_16`) of `"<name>.<hostapi>"`. The config stores these IDs (`AUDIO.input_device`, `AUDIO.output_device`), not PortAudio indices.
- `get_device_index_from_crc(crc, isInput)` re-enumerates in-process and returns `(native_index, name)`; it returns `None` when no device matches or enumeration raises (logged as a warning).
- On Linux the name holds the ALSA card number (`USB Audio CODEC: - (hw:1,0)`), which follows the order USB sound cards appear, so a radio's codec can come back as another card after a reconnect or a reboot and its saved ID is not found. `find_renumbered_device(crc, isInput)` then tries the other card numbers (0 to 31, same device number) in each present device's name; the one device whose name gives the saved ID that way is used, with a warning. With none or several such devices it returns `None` as before.
- `test_audio_devices(input_id, output_id)` checks each with `sd.check_input_settings` / `check_output_settings` (1 ch, int16, 48 kHz) and returns `[in_ok, out_ok]`, then re-initializes PortAudio. `ServiceManager` runs this before starting the modem.

### Streams (`RF.init_audio`)

| | Input | Output |
|---|---|---|
| Class | `sd.InputStream` | `sd.OutputStream` |
| Format | 1 ch, int16, 48 kHz | 1 ch, int16, 48 kHz |
| blocksize | `0` (PortAudio chooses) | `2400` |
| latency | `rx_buffer_ms(config) / 1000` (`AUDIO.rx_buffer_ms`, default 0.2 s) | default |
| Callback | `sd_input_audio_callback` | `sd_output_audio_callback` |

Failure in `init_audio` calls `stop_modem()` and returns `False`; `start_modem()` then raises `RuntimeError("Unable to init audio devices")`.

### RX blocking and latency

The comments in [modem.py](../modem.py) explain the design:

- `blocksize=0` is deliberate: a fixed 4800 blocksize starved/overflowed on some virtual devices (measured on `snd-aloop`). The latency makes the PortAudio ring deep: `AUDIO.rx_buffer_ms` (`modem.rx_buffer_ms()`), 0 or missing = `RX_BUFFER_MS_DEFAULT` (200 ms), limited to `RX_BUFFER_MS_MIN`..`RX_BUFFER_MS_MAX` (100..1000 ms). A deeper ring rides out longer stalls of the computer or its USB audio before the driver flags an input overflow, at up to that much more RX delay. Releases up to 0.18.1 used `blocksize=4800` and ran the DSP inside the callback; their per-block `[AUDIO STATUS] frames=4800 ... input overflow` log lines come from that.
- The input callback only copies the block into `rx_audio_in_queue` (`maxsize=100`). If the queue is full the block is dropped and `rx_audio_dropped_blocks` is incremented. If PortAudio flags a block (`status`, such as an input overflow: audio was lost before it), the block is still queued and only counted in `rx_audio_status_blocks`. The worker logs one "[AUDIO] RX audio lost" warning at most every `RX_AUDIO_LOSS_LOG_INTERVAL` (10 s) with the flagged and dropped block counts and the input device and its host API. The same check calls `publish_rx_audio_loss()`, which puts the counts since the modem started into `state_manager.rx_audio_loss` (`driver`: flagged by PortAudio, `queue`: dropped from `rx_audio_in_queue`, `decoder`: the sum of `demodulator.buffer_overflow_counter`), sent with the state events and shown in the GUI's System check (Modem: Lost RX audio). It is also published when the input stream starts, so a restarted modem shows zeros.
- On Windows `server.main()` calls `helpers.raise_process_priority()`: a process at normal priority goes to above normal (not high or realtime, which can starve the rest of the computer), so busy programs delay the RX worker less. A priority the user set is kept; other systems are unchanged (raising it there needs root rights).
- `rx_audio_processing_worker` (daemon thread) drains the queue; `None` is the shutdown sentinel posted by `stop_modem()`.
- `stop_modem()` closes `sd_input_stream` / `sd_output_stream` only if they exist, so it is safe in TESTMODE or after a failed audio init.
- `process_rx_audio_block` re-blocks: captured samples are appended to `rx_audio_carry_48k`, the DSP runs once per complete 4800-sample block, and any remainder is carried to the next call. This keeps the resampler input gapless and a multiple of 6 regardless of capture size (e.g. 512/1024-sample blocks).
- `RX_DSP_BLOCK_48K` stays at 4800 because the resampler assertion, the 800-sample FFT, the streaming chunk padding and per-block AGC all assume it.

### Levels

| Setting | Effect |
|---|---|
| `AUDIO.rx_audio_level` | dB gain via `set_audio_volume` on RX 8 kHz audio |
| `AUDIO.tx_audio_level` | dB gain on TX 8 kHz audio (data) or 48 kHz tone (sine) |
| `AUDIO.rx_auto_audio_level` | `normalize_audio` per 800-sample RX block before gain |
| `AUDIO.tx_auto_audio_level` | `normalize_audio` on the whole burst before gain |
| `AUDIO.rx_buffer_ms` | input stream latency (capture ring depth), see RX blocking and latency |

Both levels are read once in `RF.__init__`.

- `set_audio_volume(data, dB)`: clips dB to **[-30, +20]**, scales by `10**(dB/20)`, clips to int16.
- `normalize_audio(data)`: scales so the peak reaches `int(32767*0.85)`.

### FFT, audio level and channel busy detection (`audio.calculate_fft`)

Called with RX audio (when not transmitting) and with each played TX block (resampled to 8 kHz in the output callback).

1. Pad/truncate to 800 samples, `rfft` -> 401 bins (10 Hz/bin), `dfft = 10*log10(|X|)`.
2. Threshold = mean(dfft) + 13 dB.
3. When not transmitting: bins above threshold are set to 100 for display, and `audio_dbfs` (RMS dBFS) is updated at most once per second.
4. Slot busy: 5 bin ranges `SLOT_RANGES` = (0-65), (65-120), (120-176), (176-231), (231-315), i.e. roughly 0-3150 Hz. A slot is busy when it has an above-threshold bin while neither transmitting nor receiving a codec2 signal, and not in an ARQ session or P2P connection (`StateManager.is_in_session()`, which is false while this station's ISS waits for the answer to its `ARQ_SESSION_OPEN`, so the channel gate before a retry hears other traffic: the traffic then is the other station's own frames, counted until a receiver synced on them, which made the speed level see a busy channel after each burst; earlier marks still fade); per-slot hold counters add 2 per busy block and decay by 1 (max 200). Result -> `state_manager.set_channel_slot_busy`.
5. Channel busy: a global `CHANNEL_BUSY_DELAY` with the same increment/decay drives `set_channel_busy_condition_traffic`.
6. The FFT queue (`ctx.modem_fft`) is emptied and the first 315 bins are put on it; the websocket manager streams it to clients.

Codec2-based busy detection (`set_channel_busy_condition_codec2`) comes from the demodulator rx status, see section 4.

### RX audio streaming

Each 800-sample 8 kHz block (before AGC/gain) is passed to `enqueue_streaming_audio_chunks`, which zero-pads it to a multiple of `AUDIO_STREAMING_CHUNK_SIZE` (800, so normally no padding) and puts each chunk on `ctx.audio_rx_queue` (`maxsize=10`) with `put_nowait()`. When the queue is full (no consumer draining it) the chunk is dropped rather than stalling the RX DSP. While transmitting nothing is queued: the input then carries whatever the radio returns during TX, and the listener should hear the receiver only. [websocket_manager.py](../websocket_manager.py) drains the queue to the `/audio_rx` websocket clients (see [api.md](api.md) 3.4), which the GUI's Audio Stream widget plays.

Cost: the resampling is done for the modem anyway; the stream adds one 1600-byte websocket send per 100 ms per listener (about 0.04 ms each), and nothing with nobody listening. Delay from the antenna to the browser's speaker is about 0.3 to 0.6 s: the 100 ms DSP block, the `rx_buffer_ms` capture buffer, the network and the player's 150 ms start headroom.

### TX output

- `enqueue_audio_out(audio_48k)` sets `enqueuing_audio`, sets transmitting, keys PTT, sends a PTT event, pads/slices to the output blocksize (2400; also 2400 in TESTMODE), queues the blocks, then **blocks** on `state_manager.transmitting_event` before un-keying PTT.
- `sd_output_audio_callback` plays one queued block per callback (not while `enqueuing_audio` is true), computing a TX FFT from it (resampled with `tx_resampler`). When the queue is empty and nothing is being enqueued it calls `setTransmitting(False)` and outputs silence.

---

## 6. CW identification ([cw.py](../cw.py))

`MorseCodePlayer(wpm=25, f=1500, fs=48000)`:

- Timing: dot = `1.2/wpm` s, dash = 3 dots, element gap = 1 dot, word gap = 7 dots.
- `text_to_morse` handles letters, digits and common punctuation (case-insensitive); unknown characters are dropped.
- `morse_to_signal` produces a 48 kHz int16 signal (half-scale sine, element gap after every element; a space adds 7+1 dot gaps).

Nothing sends CW at the moment: the unused `RF.transmit_morse()` was removed, so `MorseCodePlayer` has no caller and `MODEM.enable_morse_identifier` (still in the config schema) has no effect.

---

## 7. Radio control

### RadioManager ([radio_manager.py](../radio_manager.py))

Created only by `ServiceManager.start_radio_manager()` (on `start` / `restart`), which first stops any running instance. Until then, and after a stop, `ctx.radio_manager` is `None` ([context.py](../context.py)); `RF` checks for `None` before keying PTT, and `POST /radio/` returns 503. Backend selection by `RADIO.control`:

| `RADIO.control` | Backend |
|---|---|
| `rigctld`, `rigctld_bundle` | `rigctld.radio(ctx)` |
| `serial_ptt` | `serial_ptt.radio(ctx)` |
| `flrig` | `flrig.radio(ctx)` |
| anything else | `rigdummy.radio()` |

The backend is constructed synchronously, then the `update_parameters` daemon thread starts. rigctld connects in a background thread, so its construction returns at once.

Public API:

| Method | Behaviour |
|---|---|
| `set_ptt(state)` | `radio.set_ptt(state)`; on un-key it is called **twice** "for reducing chance of stuck PTT" (logged once: success if either call worked). Then, if `SOCKET_INTERFACE.enable`, notifies the socket command client via `ctx.socket_interface_manager...socket_respond_ptt(state)` (an exception is logged as a warning). |
| `set_frequency`, `set_mode`, `set_rf_level`, `set_tuner` | forwards to backend and mirrors into `state_manager.set_radio(...)` |
| `set_clock()` | rigctld only, see below |
| `apply(action, call, **values)` | runs one backend call that changes the radio and logs it (see "Logging radio control") |
| `update_parameters()` | every `refresh_rate` = 1 s: `radio.get_parameters()` -> `radio_frequency`, `radio_mode`, `radio_bandwidth`, `radio_rf_level`, `radio_tuner`, `s_meter_strength`; while transmitting also `radio_swr` (ALC is stored only in `self.radio_alc`) |
| `stop()` | stops polling, `radio.disconnect()`, `radio.stop_service()` |

Common backend interface: `connect`, `disconnect`, `set_ptt`, `set_frequency`, `set_mode`, `set_rf_level`, `set_tuner`, `get_parameters` (dict with `frequency`, `mode`, `alc`, `strength`, `bandwidth`, `rf`, `ptt`, `tuner`, `swr`), `stop_service`. The `set_*` return `True` when the radio took the change, `False` when it failed (the backend logs why) and `None` when the backend cannot do it (serial PTT for everything but PTT, the dummy radio for everything).

### Logging radio control

Every action that changes the radio goes through `RadioManager.apply()` and is written to the server log, so it reaches the log file (`<config dir>/freedata_server.log`, set up by `setup_logging(..., level="INFO")` in [server.py](../server.py); the file gets everything at info and above). One entry per action, with `action`, the values asked for and `control` (`RADIO.control`):

| Outcome | Event | Level |
|---|---|---|
| The backend returned `True` (or anything but `False`/`None`) | `[RADIO] Radio control applied` | info |
| The backend returned `False` | `[RADIO] Radio control failed` | warning |
| The backend returned `None` | `[RADIO] Radio control not supported` | info |
| The backend raised | `[RADIO] Radio control failed`, with `error`; the exception is raised again | error |

| Action | Values | From |
|---|---|---|
| `set_ptt` | `ptt` | `RF` keying and un-keying around every transmission |
| `set_frequency` | `frequency` | `POST /radio/` |
| `set_mode` | `mode` | `POST /radio/` |
| `set_rf_level` | `rf_level` | `POST /radio/` |
| `set_tuner` | `tuner` | `POST /radio/` |
| `set_clock` | `set_to`, `radio_clock`; on failure `reason`, `error` | `POST /radio/clock` |
| `tune` | `enable` | `POST /radio/tune` (logged by the route: the tune tone is keyed by the modem, not the radio manager) |

Example line in the log file:

```
2026-11-01T20:06:19.641971Z [info     ] [RADIO] Radio control applied  action=set_frequency control=rigctld frequency=14093000
```

The backends add the details of a failure: rigctld logs `rigctld did not set <what>` with the command and its reply, flrig logs `Set <what> failed` (standard `logging`, which reaches the same file), serial PTT the serial error. Reads are not logged on success. rigctld's polled reads log an error at warning the first time and when the error text changes; the same error again on the next polls goes to debug (not in the file), until a read works again (`poll_failed` / `poll_ok`). Connection attempts, rigctld service starts and stops, and the flrig connection keep their own log lines.

### Capability matrix

| Operation | rigctld | flrig | serial_ptt | rigdummy |
|---|---|---|---|---|
| PTT | `T <mode>` | `rig.set_ptt(0/1)` | RTS + DTR lines | no-op |
| Set frequency | `F` | `main.set_frequency` | no-op | stored locally |
| Set mode | `M <mode> 0` | `rig.set_mode` | no-op | stored locally |
| Set bandwidth | `M <mode> <bw>` | `rig.set_bandwidth` | no-op (no arg) | no-op (no arg) |
| Set RF power | `L RFPOWER <rf/100>` | `rig.set_power(watts)` from `% * get_maxpwr` | no-op | stored locally (`parameters["rf"]`) |
| Tuner | `U TUNER 0/1`, read `u TUNER` | `rig.tune(state)` | no-op | no-op |
| Read freq / mode / bw | `f`, `m` | `rig.get_vfo`, `rig.get_mode` (bw not read) | - | - |
| Read S-meter / ALC / SWR / power | `l STRENGTH`, `l ALC`, `l SWR`, `l RFPOWER` | `rig.get_smeter`, -, `rig.get_swrmeter`, `get_power/get_maxpwr` | - | - |
| Polling | by RadioManager via `get_parameters()` | own 1 s thread; `get_parameters()` returns cache | - | - |

### rigctld ([rigctld.py](../rigctld.py))

- Config: `RIGCTLD.ip`, `RIGCTLD.port`, `RADIO.ptt_mode`; socket timeout 3 s.
- On init, `start_connecting(start_bundled_service=True)` starts the `rigctld connect` daemon thread and returns. In it, `rigctld_bundle` first restarts the service (`restart_service()`: `stop_service()` + `start_service()`, skipped or undone after `disconnect()`), then `connect()` runs.
- `rigctld_bundle`: `start_service` finds `rigctld` via `helpers.find_binary_paths(..., search_system_wide=True)` (the bundled `lib/hamlib/bin/` of the install first, then PATH and the usual system and Hamlib folders) and launches it with `helpers.kill_and_execute(path, args)`. `format_rigctld_args()` builds args from `RADIO` config: `-m model_id`, `-r serial_port`, `-s serial_speed`, `-p ptt_port`, `-P ptt_type` (through `config.normalize_ptt_type`: `USB` and `MICDATA`, which Hamlib does not know and took as NONE, become `RIG`), `-D serial_dcd`, `--set-conf dtr_state/rts_state/data_bits/stop_bits`, `--vfo` if `RIGCTLD.enable_vfo`, `-T RIGCTLD.ip` (`127.0.0.1` when empty or `localhost`; without it rigctld listens on every interface) and `-t RIGCTLD.port`, then `RIGCTLD.arguments` split on whitespace. Arguments that set the listen address (`-T`, `--listen-addr`) or port (`-t`, `--port`) replace FreeDATA's. Values `"ignore"` or integer `0` are skipped (the string `"0"` is not).
- `connect()`: up to 60 attempts (1 s apart), 2 s warm-up after connecting, then `\chk_vfo`, `v` and a PTT release still pending (below). While `\chk_vfo` and `v` run (`setup_running`), `get_parameters()` polls nothing and `set_ptt` waits up to 5 s: a rigctld started with `--vfo` takes the line after a command without a VFO as its VFO, so a poll's `f` swallowed the `\chk_vfo` and neither was answered, connect after connect. In bundle mode, rigctld is restarted every 10 failed attempts (5 s pause). Sets `radio_status` in state. Only one runs at a time (`connect_lock`). `disconnect()` sets `shutdown` and `stop_event`, which ends the attempts and their waits at once.
- `get_parameters()` while not connected calls `start_connecting()`: a new connect thread, unless one is running, so the radio manager's poll loop is never held up.
- Commands that change the radio (`set_ptt`, `set_frequency`, `set_mode`, `set_bandwidth`, `set_rf_level`, `set_tuner`) go through `send_set_command(what, command)`, which sends with `raw=True` and priority (below) and returns `True` only for `RPRT 0`. Any other reply (an error code, `None` on a timeout) logs a warning and the setter returns `False` without updating `parameters`.
- `send_command(command, raw=False, priority=False)`: one command at a time. `command_lock` is held from sending to the end of the reply, since the radio manager polls from its own thread while the modem keys and unkeys from another. The command goes in rigctld's extended response mode (`+cmd\n`), whose reply is a header line, the values (`Key: value` or bare) and a closing `RPRT n` line; `read_reply()` reads up to that line within the 3 s socket timeout, however rigctld splits it (`\chk_vfo` answers one unframed `ChkVFO: n` line). The reply is returned as rigctld's plain mode gives it: the values one per line, or `RPRT n` when there are none or the code is not 0. Without `raw`, replies containing `RPRT` or `None` become `None`. A timeout or error closes the socket (`drop_connection()`), so no late reply can be read for a later command, and marks the backend disconnected; the next `get_parameters()` reconnects in the background. When not connected it returns `None`.
- Priority: PTT and the other set commands wait up to 10 s for the lock (`PRIORITY_WAIT`). Polls wait up to 1 s (`COMMAND_WAIT`) and do not take the lock while a priority command waits (`priority_waiting`); `get_parameters()` skips a poll round meanwhile. A command that does not get the lock in time raises `TimeoutError` without sending anything. Before this (on the air 2026-11-08, IC-7300 at 19200 baud), a poll could hold the socket longer than the 1 s an unkey waited, so the unkey was not sent and the radio stayed keyed; and two commands could be on the socket at once, or a split reply leave its rest for the next command, so values were read from the wrong reply (the mode as the ALC, the RF power as the tuner state).
- VFO: if `\chk_vfo` returned `1`, `insert_vfo()` inserts the current VFO after the command letter (e.g. `F VFOA 14074000`).
- PTT modes (`PTTMode`): `RX=0`, `TX=1`, `TX_MIC=2`, `TX_DATA=3`; `RADIO.ptt_mode` names the key mode, falling back to `TX` if invalid. Un-key always sends `T 0`. An unkey that could not be sent (not connected, the lock not in time, an error) stays pending (`ptt_release_pending`) and is sent as soon as it can be: after reconnecting and before every poll round (`send_pending_ptt_release()`); a keying in between clears it, and `ptt_lock` keeps the two from crossing. An error while keying (an `OSError` from the socket) marks rigctld disconnected; a valid mode used to do that too, through a logging bug (`'int' object has no attribute 'name'`).
- `get_parameters()` reads VFO, frequency, mode+bandwidth, ALC, strength, RF power (x100 as %), tuner, SWR. Failed reads set the field to `"err"`; a read that raises is logged through `poll_failed` (once per error, see "Logging radio control").
- `set_clock(now=None)` (only from `POST /radio/clock`): sends `\set_clock YYYY-MM-DDTHH:MM:SS+HHMM` with the server's local time and UTC offset (`clock_string`; Hamlib reads the offset as one number, `+0200` -> 200), then `\get_clock` to read the radio's clock back. It uses `send_command(..., raw=True)`, which returns the reply with its `RPRT` line instead of `None`, to tell `RPRT 0` from an error. `RPRT -11` (Hamlib's feature not available: the radio's backend has no clock, as on most non-Icom radios) raises `RadioClockError("not_supported")`, other replies `"failed"`, a disconnected radio `"not_connected"`. `RadioManager.set_clock()` raises `"unsupported_backend"` for flrig, serial PTT and the dummy radio. Seconds may be dropped by radios that keep only hours and minutes.

### flrig ([flrig.py](../flrig.py))

XML-RPC via `xmlrpc.client.ServerProxy("http://FLRIG.ip:FLRIG.port")`. Starts its own poll thread in `__init__` (1 s): connects if needed, then reads frequency, mode, RF, PTT, SWR and S-meter. `connect()` asks flrig for `main.get_version`, so it reports connected only when flrig answers; a failed connect is logged once until the next success. Any polling exception marks it disconnected and the next loop reconnects. The `set_*` return `True` once the XML-RPC call returned, `False` when not connected or the call raised. `stop_service()` / `close_rig()` stops and joins the thread. Uses standard `logging` instead of `structlog`.

### Serial PTT ([serial_ptt.py](../serial_ptt.py))

Opens `serial.Serial(RADIO.ptt_port)` with pyserial defaults; `ptt_port == "ignore"` means no port. PTT drives **both** RTS and DTR: when `RADIO.serial_rts` / `RADIO.serial_dtr` is `"ON"` the line follows the PTT state, otherwise it is inverted. PTT is released on init. `set_ptt` returns `True` when the lines were set, `False` with no port or a serial error. Frequency/mode/etc. are no-ops returning `None`; `get_parameters()` returns placeholders. `radio_status` reflects whether the port opened.

### Dummy ([rigdummy.py](../rigdummy.py))

No hardware. Stores frequency, mode and RF level set by the caller; every `set_*`, `set_ptt` included, returns `None`, so the radio manager logs them as not supported.

### Frequency list ([frequency_list.py](../frequency_list.py))

The frequency presets of the GUI's frequency selection are kept in the config file, `FREQUENCIES.presets`, and edited in the GUI (Edit in the frequency selection). They are served by `GET /radio/frequencies` and saved by `POST /radio/frequencies` (see [api.md](api.md)).

- There are `SLOT_COUNT` (10) slots. A slot is `null` (empty: cleared by the user, it keeps its place and can be filled again) or an entry `{"frequency": 14093000, "band": "20m", "notes": "EU / US", "schedule": null}`. `frequency` is in Hz and must be a positive integer of at most 300 GHz (`MAX_FREQUENCY`, a plausibility limit above the amateur bands); `band` (at most 20 characters) and `notes` (at most 200) are strings, trimmed. Saving fills an empty `band` from the IARU band plan of `STATION.iaru_region` (any region for 0); off the amateur bands it stays empty.
- `schedule` (optional) says when the frequency is in use, for example during a contest: `{"days": ["sat", "sun"], "start": "00:00", "end": "00:00", "from": "2026-09-26", "to": "2026-09-27"}`. All in UTC. `days` are the weekdays a window starts on (`mon` .. `sun`; empty = every day). An `end` at or before `start` ends the next day, so equal times are a 24 h window. `from`/`to` (ISO dates, `""` for none) limit the days a window may start on; without them the schedule repeats every week. It is information only: nothing tunes the radio by it.
- `schedule_state()` tells where a schedule is at: `active` (a window is open; with its start and end), `upcoming` (the next window starts within 8 days), `ended` (the last day is past and its window over) or `idle` (a first day further ahead). The GUI shows it as a badge ("Now · until 18:00 UTC", "in 3 h 20 min", "Ended") and lists active presets first.
- In the config file the slots are one JSON line. `#` and `%` are written as JSON escapes (`\u0023`, `\u0025`; `CONFIG.list_to_ini()`, for every list setting): `#` would start an inline comment and cut the value off, `%` is configparser interpolation syntax. An invalid value in the file logs `[FRQ] Frequency presets in the config not valid` at warning and gives empty slots.
- When a config has no `FREQUENCIES.presets` yet (first start, or an update from a version that used frequencies.json), `CONFIG.validate_config()` fills it once: from `frequencies.json` next to the config file if there is a valid one (the list of earlier versions; entries beyond 10 are dropped, logged), otherwise from the default list `data/frequencies.json` shipped with the server (found through `install_paths.data_dir()`). After that the config is used and frequencies.json is no longer read. "Defaults" in the GUI (`POST /radio/frequencies/reset`) puts the shipped list back.
- `POST /config` ignores a `FREQUENCIES` section: the GUI's settings send the whole config back, and their copy of the presets may be older than what is stored.
- Every save (`save_slots()`, from the GUI's Save or Defaults) logs at info, so it is in the log file: one line per slot that differs from what was stored, `[FRQ] Frequency preset added` / `cleared` / `changed` with `slot` (numbered from 1, as in the GUI), `old` and `new` (as text, e.g. `14.093 MHz 20m 'EU / US' sat,sun 00:00-00:00 UTC`, or `empty`), then `[FRQ] Frequency presets saved` with `reason` (`edit` or `reset`), `changed` (number of slots) and `filled`. Moving a preset shows as a change of both slots. A save with nothing changed logs only the summary, with `changed=0`.
- At server start, `check_frequency_list()` logs `[FRQ] Frequency presets loaded` with `filled` and `slots`.

---

## 8. Known oddities in the code

Observations from reading the current source:

| Location | Observation |
|---|---|
| [codec2.py](../codec2.py) | `datac13`/`datac14` are Enum aliases of `signalling`/`signalling_ack`; `FREEDV_MODE_USED_SLOTS` members with identical lists are aliases too. |
