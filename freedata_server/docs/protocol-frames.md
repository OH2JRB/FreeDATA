# Protocol frames, frame handlers and TX commands

This document describes the on-air frame formats used by the FreeDATA server, how received frames are
dispatched to handlers, and how transmit commands produce frames.

Scope:
[modem_frametypes.py](../modem_frametypes.py),
[data_frame_factory.py](../data_frame_factory.py),
[frame_dispatcher.py](../frame_dispatcher.py),
[frame_handler.py](../frame_handler.py) and `frame_handler_*.py`,
[command.py](../command.py) and `command_*.py`.

ARQ session, P2P connection and NORM state machines that consume these frames are covered in
[arq-sessions.md](arq-sessions.md).

---

## 1. Frame types

Defined in [modem_frametypes.py](../modem_frametypes.py) as `FRAME_TYPE(Enum)`. The numeric value is the
first byte of every frame (except `ARQ_BURST_ACK`, see [section 3.1](#31-the-headerless-arq_burst_ack)).

"TX mode" is the codec2 mode (`FREEDV_MODE` in [codec2.py](../codec2.py)) passed to `rf_modem.transmit()`
by the code that sends the frame. `signalling` has value 19 (alias `datac13`) and `signalling_ack` has value
20 (alias `datac14`).

| Name | Value | Purpose | Sent by | TX mode | Handler class |
|---|---:|---|---|---|---|
| `ARQ_STOP` | 10 | ISS asks IRS to stop the ARQ session | `ARQSessionISS.send_stop` (repeated by `transmit_stop_and_wait`) | `signalling` | `ARQFrameHandler` |
| `ARQ_STOP_ACK` | 11 | IRS confirms stop | `ARQSessionIRS.send_stop_ack` | `signalling` | `ARQFrameHandler` |
| `ARQ_SESSION_OPEN` | 12 | ISS opens an ARQ session | `ARQSessionISS.start` | `signalling` | `ARQFrameHandler` |
| `ARQ_SESSION_OPEN_ACK` | 13 | IRS accepts/rejects the open | `ARQSessionIRS.send_open_ack` | `signalling` | `ARQFrameHandler` |
| `ARQ_SESSION_INFO` | 14 | ISS announces total length, CRC32 and data type | `ARQSessionISS.send_info` | `signalling` | `ARQFrameHandler` |
| `ARQ_SESSION_INFO_ACK` | 15 | IRS confirms info, returns resume offset and speed level | `ARQSessionIRS.send_info_ack` | `signalling` | `ARQFrameHandler` |
| `ARQ_BURST_FRAME` | 20 | ARQ payload chunk | `ARQSessionISS.send_data` | mode of current speed level (see [arq-sessions.md](arq-sessions.md#4-speed-level-and-bandwidth-adaptation)) | `ARQFrameHandler` |
| `ARQ_BURST_ACK` | 21 | IRS acknowledges a burst / final ACK | `ARQSessionIRS.receive_data` | `signalling_ack` | `ARQFrameHandler` |
| `P2P_CONNECTION_CONNECT` | 30 | Open a P2P connection | `P2PConnection.connect` | `signalling` | `P2PConnectionFrameHandler` |
| `P2P_CONNECTION_CONNECT_ACK` | 31 | Accept a P2P connection | `P2PConnection.connected_irs` | `signalling` | `P2PConnectionFrameHandler` |
| `P2P_CONNECTION_HEARTBEAT` | 32 | Keep-alive, carries HAS_DATA / ANNOUNCE_ARQ flags | `P2PConnection.transmit_heartbeat` | `signalling` | `P2PConnectionFrameHandler` |
| `P2P_CONNECTION_HEARTBEAT_ACK` | 33 | Keep-alive reply | `P2PConnection.transmit_heartbeat_ack` | `signalling` | `P2PConnectionFrameHandler` |
| `P2P_CONNECTION_PAYLOAD` | 34 | Small compressed payload inside a P2P connection | `P2PConnection.process_data_queue` | `signalling` (data <= 11 B) or `datac4` (12-32 B) | `P2PConnectionFrameHandler` |
| `P2P_CONNECTION_PAYLOAD_ACK` | 35 | ACK for a payload frame | `P2PConnection.received_data` | `signalling_ack` | `P2PConnectionFrameHandler` |
| `P2P_CONNECTION_DISCONNECT` | 36 | Close the P2P connection | `P2PConnection.disconnect` | `signalling` | `P2PConnectionFrameHandler` |
| `P2P_CONNECTION_DISCONNECT_ACK` | 37 | Confirm disconnect | `P2PConnection.received_disconnect` | `signalling` | `P2PConnectionFrameHandler` |
| `NORM_DATA` | 100 | Broadcast data burst | `NormTransmissionISS.transmit_bursts` | `datac4` | `NORMFrameHandler` |
| `NORM_NACK` | 101 | Request missing broadcast bursts | `NormTransmission.create_and_transmit_nack_burst` | `datac4` | `NORMFrameHandler` |
| `NORM_REPAIR` | 102 | Retransmitted broadcast burst | `NormTransmissionISS.transmit_bursts` (after `create_repair`) | `datac4` | `NORMFrameHandler` |
| `NORM_CMD` | 103 | Template only (`# FIXME`); `build_norm_cmd()` is `pass` | - | - | none (dispatcher logs "unknown burst") |
| `CQ` | 200 | General call | `CQCommand` | `TxCommand.get_tx_mode()` | `CQFrameHandler` |
| `QRV` | 201 | Answer to CQ | `CQFrameHandler.send_ack` | `signalling` | base `FrameHandler` |
| `PING` | 210 | Directed ping | `PingCommand` | `TxCommand.get_tx_mode()` | `PingFrameHandler` |
| `PING_ACK` | 211 | Ping reply | `PingFrameHandler.send_ack` | `signalling` | base `FrameHandler` |
| `BEACON` | 250 | Periodic station beacon | `BeaconCommand` | `TxCommand.get_tx_mode()` | `BeaconFrameHandler` |
| `IDENT` | 254 | Enum value only, no template, builder or handler | - | - | none |
| `TEST_FRAME` | 255 | Test transmission (type byte + zero fill) | `TestCommand` | `datac4` (or `data_vhf_1`), which every station decodes; `data_ofdm_500` before | `FrameHandler`: logged, listed under activity and sent to the GUI with its SNR |

An ARQ session or P2P connection that has fallen back to FSK sends its frames in `data_fsk4_50` instead
([arq-sessions.md](arq-sessions.md), section 4.1).

`TxCommand.get_tx_mode()` returns `FREEDV_MODE.data_vhf_1` when `config["EXP"]["enable_vhf"]` is set,
otherwise `FREEDV_MODE.signalling`. Replies sent by frame handlers use `FrameHandler.get_tx_mode()`, which
always returns `signalling`.

Commented-out enum members: `MESH_BROADCAST` (100), `MESH_SIGNALLING_PING` (101),
`MESH_SIGNALLING_PING_ACK` (102), `IS_WRITING` (215), `FEC` (251), `FEC_WAKEUP` (252).

---

## 2. Frame construction (`DataFrameFactory`)

[data_frame_factory.py](../data_frame_factory.py) keeps one template per frame type in `self.template_list`
(an ordered `dict` of `field -> size in bytes`). `construct(frametype, content, frame_length)`:

1. If the template's `frame_length` is an `int`, the frame buffer has that size. Otherwise (dynamic frames)
   the buffer size is the `frame_length` argument minus 2. Burst and P2P payload builders pass
   `get_bytes_per_frame(mode)` (codec2 `bits_per_modem_frame / 8`), so the buffer is the mode's payload
   size without the CRC16.
2. Byte 0 is the frame type, except for `ARQ_BURST_ACK`, which starts at byte 0 with the first field.
3. Fields are copied in template order. A field whose size is not an `int` (`"dynamic"`) takes the length
   of the supplied content. Exceeding the buffer raises `OverflowError`.
4. Unused trailing bytes stay `0x00`.

The modulator ([modulator.py](../modulator.py)) then pads the frame to `bytes_per_frame - 2` and appends a
2-byte CRC16 from `codec2.api.freedv_gen_crc16`. This CRC is not part of the factory templates.

### 2.1 Field encodings

| Field (template key) | Size | Encoding when building | Decoding in `deconstruct()` |
|---|---:|---|---|
| frame type | 1 | `FRAME_TYPE.value` | `frame_type` (name) and `frame_type_int` |
| `origin`, `destination`, `domain` | 6 | `helpers.callsign_to_bytes()` (callsign + SSID packed into 6 bytes) | `helpers.bytes_to_callsign().decode()` -> `str` |
| `origin_crc`, `destination_crc` | 3 | `helpers.get_crc_24("CALL-SSID")` (CRC-24/OpenPGP) | `bytes.hex()` -> `str` |
| `total_crc` | 4 | `helpers.get_crc_32(data)` | `bytes.hex()` |
| `checksum` (NORM) | 3 | CRC-24 of the full broadcast payload | `bytes.hex()` |
| `gridsquare` | 4 | `helpers.encode_grid()` (6-char locator packed into 26 bits) | `helpers.decode_grid()` |
| `snr` | 1 | `helpers.snr_to_bytes()`: `int(clip(snr*10, -127, 127))`, signed | `helpers.snr_from_bytes()`: signed / 10 |
| `session_id`, `speed_level`, `frames_per_burst`, `version`, `protocol_version`, `type`, `burst_info`, `burst_id`, `sequence_id` | 1 | `int.to_bytes(1, "big")` | `int` (big-endian), except `sequence_id` (stays `bytes`, it is not in the int list) |
| `maximum_bandwidth`, `payload_size`, `frames_received` | 2 | big-endian int | `int` |
| `offset`, `total_length`, `timestamp` | 4 | big-endian int | `int` |
| `flag` | 1 | bit field (see 2.2) | `dict` of booleans for ARQ ACK, BEACON and P2P frames; raw `int` for NORM frames; empty `dict` for any other frame type (e.g. `ARQ_SESSION_INFO`) |
| `burst_numbers` | 8 | list of burst numbers zero-padded to 8 bytes | list with zeros removed |
| `data` | dynamic | raw bytes | `frame[pos:-2]` (everything up to the trailing CRC16) |
| `payload_data`, `id`, other | fixed | raw bytes | raw bytes |

### 2.2 Flag bits

`helpers.set_flag` / `helpers.get_flag` with these bit positions:

| Dict | Bit 0 | Bit 1 | Bit 2 | Used for |
|---|---|---|---|---|
| `ARQ_FLAGS` | `FINAL` (bit 0) | `ABORT` (bit 1) | `CHECKSUM` (bit 2); `FSK` (bit 3) and `CAPS` (bit 4) in `ARQ_SESSION_OPEN_ACK` only (arq-sessions.md, 4.1) | `ARQ_SESSION_OPEN_ACK`, `ARQ_SESSION_INFO_ACK`, `ARQ_BURST_ACK` (decoded); `ARQ_SESSION_INFO` carries a flag byte that is always 0 and is not decoded |
| `BEACON_FLAGS` | `AWAY_FROM_KEY` | - | - | `BEACON` |
| `P2P_FLAGS` | `HAS_DATA` (bit 0) | `ANNOUNCE_ARQ` (bit 1) | `FSK` (bit 2), `CAPS` (bit 3): the station has the FSK modes on, and says so (arq-sessions.md, 4.1) | `P2P_CONNECTION_HEARTBEAT`, `_HEARTBEAT_ACK`, `_PAYLOAD` (bits 0 and 1 only), `_CONNECT_ACK` (bits 2 and 3) |
| `NORM_FLAGS` | `LAST_DATA` | - | - | defined but unused. NORM frames use their own layout (see 2.3.5) |

### 2.3 Byte layouts

Offsets include the type byte at offset 0. The "Size" column is the buffer that `construct()` creates
(before modulator padding and CRC16).

`LENGTH_SIG0_FRAME = LENGTH_SIG1_FRAME = 14`, `LENGTH_ACK_FRAME = 3`, `LENGTH_NORM_FRAME = LENGTH_NORM_NACK_FRAME = 54`.

#### 2.3.1 Broadcast / ping frames (14-byte buffer)

| Frame | Layout (offset:size field) | Builder |
|---|---|---|
| `CQ` | 0:1 type, 1:6 origin, 7:4 gridsquare, 11:1 protocol_version | `build_cq()` |
| `QRV` | 0:1 type, 1:6 origin, 7:4 gridsquare, 11:1 snr, 12:1 protocol_version | `build_qrv(snr)` |
| `BEACON` | 0:1 type, 1:6 origin, 7:4 gridsquare, 11:1 flag, 12:1 protocol_version | `build_beacon(flag_away_from_key)` |
| `PING` | 0:1 type, 1:3 destination_crc, 4:3 origin_crc, 7:6 origin, 13:1 protocol_version | `build_ping(destination)` |
| `PING_ACK` | 0:1 type, 1:3 destination_crc, 4:3 origin_crc, 7:4 gridsquare, 11:1 snr | `build_ping_ack(destination, snr)` |

`origin` and `gridsquare` are always the local station (`STATION.mycall-myssid`, `STATION.mygrid`).

`protocol_version` in `CQ`, `QRV`, `BEACON` and `PING` is the sender's `ARQ_PROTOCOL_VERSION`. It sits in what
used to be padding, so versions from before the field send `0` there and ignore the byte when they decode:
adding it changed nothing for them. `FrameHandler.sender_protocol_version()` reads it (`0` as protocol 1),
and from `ARQ_SESSION_OPEN` (`protocol_version`) and `ARQ_SESSION_OPEN_ACK` (`version`), and puts it on the
received activity. The GUI's heard stations list keeps the last version a station's frames told and shows
protocol 1 stations in red, since they cannot exchange ARQ sessions with protocol 2
([protocol-overview.md](protocol-overview.md)).

#### 2.3.2 ARQ frames

| Frame | Size | Layout | Builder |
|---|---:|---|---|
| `ARQ_SESSION_OPEN` | 14 | 0:1 type, 1:3 destination_crc, 4:6 origin, 10:1 session_id, 11:2 maximum_bandwidth (bits 15, 14, 13: `HIGH_RATE_FLAG`, `FSK_FLAG`, `CAPS_FLAG`), 13:1 protocol_version | `build_arq_session_open(destination, session_id, maximum_bandwidth, protocol_version)` |
| `ARQ_SESSION_OPEN_ACK` | 14 | 0:1 type, 1:1 session_id, 2:6 origin, 8:3 destination_crc, 11:1 version, 12:1 snr, 13:1 flag | `build_arq_session_open_ack(session_id, destination, version, snr, flag_abort, fsk)` |
| `ARQ_SESSION_INFO` | 14 | 0:1 type, 1:1 session_id, 2:4 total_length, 6:4 total_crc, 10:1 snr, 11:1 flag, 12:1 type (data type) | `build_arq_session_info(session_id, total_length, total_crc, snr, type)` |
| `ARQ_SESSION_INFO_ACK` | 14 | 0:1 type, 1:1 session_id, 2:4 offset, 6:1 snr, 7:1 speed_level, 8:1 frames_per_burst, 9:1 flag | `build_arq_session_info_ack(session_id, offset, snr, speed_level, frames_per_burst, flag_final, flag_abort)` |
| `ARQ_STOP` | 14 | 0:1 type, 1:1 session_id | `build_arq_stop(session_id)` |
| `ARQ_STOP_ACK` | 14 | 0:1 type, 1:1 session_id | `build_arq_stop_ack(session_id)` |
| `ARQ_BURST_FRAME` | `bytes_per_frame(mode) - 2` | 0:1 type, 1:1 session_id, 2:1 speed_level, 3:4 offset, 7:1 burst_info (number in the burst << 4 \| frames in the burst), 8:1 burst_id, 9:n data | `build_arq_burst_frame(freedv_mode, session_id, offset, data, speed_level, burst_number, burst_total, burst_id)` |
| `ARQ_BURST_ACK` | 3 (11 in `data_fsk4_50`) | 0:1 session_id, 1:1 speed_level, 2:1 flag (**no type byte**). In `data_fsk4_50`: 0:1 type, 1:1 session_id, 2:1 speed_level, 3:1 flag, 4:4 offset (bytes received in a row), 8:1 burst_id (of the burst answered), 9:2 frames_received (bit i: the frame i + 1 frames after offset is held) | `build_arq_burst_ack(session_id, speed_level, flag_final, flag_checksum, flag_abort, offset, burst_id, frames_received)` |

The available payload per burst is
`get_available_data_payload_for_mode(type, mode) = bytes_per_frame - 2 (CRC16) - 1 (type) - sum(fixed template fields)`,
which is `bytes_per_frame - 11` for `ARQ_BURST_FRAME`.

`build_arq_session_open_ack`, `build_arq_session_info` and `build_arq_session_info_ack` encode the SNR the
session last measured (`DataFrameFactory.session_snr_byte`; 0 before it has measured one). Like every SNR byte
(`helpers.snr_to_bytes`) it holds -12.7 to 12.7 dB in steps of 0.1 dB. FreeDATA versions before this change
always sent 0.1 dB here. The receiver only keeps the value (`ARQSession.dx_snr`).

#### 2.3.3 P2P connection frames

| Frame | Size | Layout | Builder |
|---|---:|---|---|
| `P2P_CONNECTION_CONNECT` | 14 | 0:1 type, 1:6 destination, 7:6 origin, 13:1 session_id | `build_p2p_connection_connect(destination, origin, session_id)` |
| `P2P_CONNECTION_CONNECT_ACK` | 14 | 0:1 type, 1:3 destination_crc, 4:6 origin, 10:1 session_id, 11:1 flag (`P2P_FLAGS` FSK, CAPS; 0 from an older station) | `build_p2p_connection_connect_ack(destination, origin, session_id, fsk)` |
| `P2P_CONNECTION_HEARTBEAT` | 14 | 0:1 type, 1:1 session_id, 2:1 flag | `build_p2p_connection_heartbeat(session_id, flag_has_data, flag_announce_arq, fsk)` |
| `P2P_CONNECTION_HEARTBEAT_ACK` | 14 | 0:1 type, 1:1 session_id, 2:1 flag | `build_p2p_connection_heartbeat_ack(...)` |
| `P2P_CONNECTION_PAYLOAD` | `bytes_per_frame(mode) - 2` | 0:1 type, 1:1 session_id, 2:1 sequence_id, 3:1 flag, 4:n data | `build_p2p_connection_payload(freedv_mode, session_id, sequence_id, data, flag_has_data, flag_announce_arq)` |
| `P2P_CONNECTION_PAYLOAD_ACK` | 3 | 0:1 type, 1:1 session_id, 2:1 sequence_id | `build_p2p_connection_payload_ack(session_id, sequence_id)` |
| `P2P_CONNECTION_DISCONNECT` | 14 | 0:1 type, 1:1 session_id | `build_p2p_connection_disconnect(session_id)` |
| `P2P_CONNECTION_DISCONNECT_ACK` | 14 | 0:1 type, 1:1 session_id | `build_p2p_connection_disconnect_ack(session_id)` |

The `P2P_CONNECTION_PAYLOAD` template is assigned twice with identical content in
`_load_p2p_connection_templates()`.

#### 2.3.4 NORM frames

| Frame | Size | Layout | Builder |
|---|---:|---|---|
| `NORM_DATA` | 54 | 0:1 type, 1:6 origin, 7:6 domain, 13:4 gridsquare, 17:1 flag, 18:4 timestamp, 22:1 burst_info, 23:3 checksum, 26:2 payload_size, 28:26 payload_data | `build_norm_data(origin, domain, gridsquare, timestamp, burst_info, payload_size, payload_data, flag, checksum)` |
| `NORM_REPAIR` | 54 | same as `NORM_DATA` | `build_norm_repair(...)` |
| `NORM_NACK` | 54 | 0:1 type, 1:6 origin, 7:10 id (ASCII broadcast id), 17:8 burst_numbers | `build_norm_nack(origin, id, burst_numbers)` |
| `NORM_CMD` | 54 | 0:1 type, 1:6 origin, 7:4 domain, 11:1 flag | `build_norm_cmd()` is not implemented |

`domain` is 6 bytes in `NORM_DATA`/`NORM_REPAIR` but 4 bytes in the unused `NORM_CMD` template.

#### 2.3.5 NORM `flag` and `burst_info` bytes

Set in [norm/norm_transmission.py](../norm/norm_transmission.py), not in the factory:

| Byte | Bits | Meaning |
|---|---|---|
| `flag` | 7 | `is_last` (last burst) |
| | 6-3 | `NORMMsgType` (0 UNDEFINED, 1 MESSAGE, 2 POSITION, 3 SITREP, 4 METAR) |
| | 2-0 | priority (`NORMMsgPriority` 0 LOW ... 5 EMERGENCY) |
| `burst_info` | 7-4 | burst number (1-based) |
| | 3-0 | total bursts |

#### 2.3.6 Other builders

| Builder | Result |
|---|---|
| `build_test(mode)` | `bytes_per_frame(mode) - 2` buffer, byte 0 = `TEST_FRAME` (255), rest zero |
| `build_fec(mode, payload)` | references `FR_TYPE.FEC`, which is commented out in the enum (raises `AttributeError`) |
| `build_fec_wakeup(mode)` | references `FR_TYPE.FEC_WAKEUP` (commented out) |
| `build_fec_is_writing()` | references `FR_TYPE.IS_WRITING` (commented out) |

---

## 3. Frame reception and dispatch

[frame_dispatcher.py](../frame_dispatcher.py), class `DISPATCHER`.

```mermaid
flowchart LR
    A[rf_modem.data_queue_received] -->|worker_receive thread, get timeout=1s| B[process_data]
    B --> C[DataFrameFactory.deconstruct bytes, mode_name]
    C --> D{frame_type_int in FRAME_HANDLER?}
    D -- no --> E[log warning 'unknown burst']
    D -- yes --> F[new handler_class ctx, name]
    F --> G[handler.handle frame, snr, freq_offset, freedv, bytes_per_frame]
```

* `start()` launches the daemon thread `"Receive Worker"` running `worker_receive()`. `stop()` sets
  `stop_event`.
* Each queue item is a dict with `payload`, `freedv`, `bytes_per_frame`, `snr`, `frequency_offset`,
  `mode_name`.
* Any exception in `worker_receive` (including from deconstruction or a handler) is caught and dropped
  silently (`except Exception: continue`).
* A **new handler instance** is created for every received frame.
* `FRAME_HANDLER` mapping:

| Handler class | Frame types |
|---|---|
| `ARQFrameHandler` ([frame_handler_arq_session.py](../frame_handler_arq_session.py)) | `ARQ_SESSION_OPEN`, `_OPEN_ACK`, `_INFO`, `_INFO_ACK`, `ARQ_BURST_FRAME`, `ARQ_BURST_ACK`, `ARQ_STOP`, `ARQ_STOP_ACK` |
| `P2PConnectionFrameHandler` ([frame_handler_p2p_connection.py](../frame_handler_p2p_connection.py)) | all `P2P_CONNECTION_*` (30-37) |
| `BeaconFrameHandler` ([frame_handler_beacon.py](../frame_handler_beacon.py)) | `BEACON` |
| `CQFrameHandler` ([frame_handler_cq.py](../frame_handler_cq.py)) | `CQ` |
| `PingFrameHandler` ([frame_handler_ping.py](../frame_handler_ping.py)) | `PING` |
| `NORMFrameHandler` ([frame_handler_norm.py](../frame_handler_norm.py)) | `NORM_DATA`, `NORM_NACK`, `NORM_REPAIR` |
| `FrameHandler` (base, no protocol action) | `PING_ACK`, `QRV`, `TEST_FRAME` |

`get_id_from_frame()` is documented as unused.

### 3.1 The headerless `ARQ_BURST_ACK`

`deconstruct(frame, mode_name)` treats any frame received with `mode_name == "SIGNALLING_ACK"` as an
`ARQ_BURST_ACK` and prepends byte `21`, **unless** byte 0 equals `35` (`P2P_CONNECTION_PAYLOAD_ACK`). For
every other frame, byte 0 is read as the frame type.

An ARQ session that has fallen back to FSK ([arq-sessions.md](arq-sessions.md), section 4.1) sends its
burst ACKs in `data_fsk4_50`, whose frames are not known by their mode, so there the ACK carries the type
byte, followed by the offset up to which the IRS has the data in a row, the burst's id and which frames
after the offset it holds, since an FSK burst has several frames (`build_arq_burst_ack(..., offset=...)`). `deconstruct()` reads every burst ACK that comes with its
type byte this way (`arq_burst_ack_with_offset_template`). All other ARQ
signalling frames of such a session go in `data_fsk4_50` too, unchanged (padded to its 30 bytes). On the
air every `data_fsk4_50` payload is whitened with PRBS9 (`codec2.whiten`, see
[modem-audio-radio.md](modem-audio-radio.md)); the frame layouts here are those before whitening.

Consequences:

* A frame with a type byte sent in `signalling_ack` mode would be parsed as an `ARQ_BURST_ACK` whose
  `session_id` is its type, so `ARQ_STOP_ACK` (type `11`) goes in `signalling` (`ARQSessionIRS.send_stop_ack`).
  FreeDATA versions before this change sent it in `signalling_ack`; their stop acknowledgements still get lost.
* An `ARQ_BURST_ACK` whose `session_id` is `35` is parsed as a `P2P_CONNECTION_PAYLOAD_ACK`.

Other `deconstruct()` behaviour:

* A frame type that has no template (`IDENT`; `TEST_FRAME` had none before 2026-11-09) raises `AttributeError` (`None.items()`). A
  byte value not in `FRAME_TYPE` raises `ValueError`. Both exceptions are dropped by the worker, so the
  "unknown burst" warning only appears for `NORM_CMD`, the one type that has a template but no handler.

---

## 4. Base `FrameHandler` lifecycle

[frame_handler.py](../frame_handler.py). `handle(frame, snr, frequency_offset, freedv_inst, bytes_per_frame)`
runs these steps in order:

| # | Step | Details |
|---|---|---|
| 1 | Store details | `self.details = {frame, snr, frequency_offset, freedv_inst, bytes_per_frame}` |
| 2 | Resolve origin from session | If the frame has no `origin` but has `session_id`, `state_manager.get_dxcall_by_session_id()` is used |
| 3 | Resolve origin from CRC | If there is still no `origin` but there is an `origin_crc`, `DatabaseManager.get_callsign_by_checksum()` is used |
| 4 | Location update | Calls `update_station_location` only if the frame has a `location` key with `gridsquare`. No frame template has a `location` field, so this branch never runs |
| 5 | Gridsquare fill-in | If `origin` is known, looks up the station in `DatabaseManagerStations`. If the frame has no `gridsquare`, it uses the stored one or `"------"` |
| 6 | Blacklist | If `STATION.enable_callsign_blacklist` is set: blocked when an entry of `callsign_blacklist`, a case-insensitive regular expression, matches the whole origin or the origin without its SSID (`callsign_blacklist.matching_entry`). A frame whose origin is not known (only an `origin_crc` this station has not heard) is compared by CRC-24 with the entries that are plain call signs (without SSID: SSIDs 0-15). A blocked frame returns `False` and processing stops |
| 7 | `log()` | `"[Frame Handler] Handling frame <type>"` |
| 8 | `add_to_heard_stations()` | Only if `origin` is present. Computes distance to own grid via `maidenhead.distance_between_locators`, takes `away_from_key` from flags, calls `helpers.add_to_heard_stations(..., state_manager.heard_stations)` and `ctx.pskreporter.add_spot(...)` |
| 9 | `add_to_activity_list()` | `state_manager.add_activity({direction: "received", snr, frequency_offset, activity_type, origin?, destination?, gridsquare?, session_id?, away_from_key?, protocol_version?})`; `protocol_version` from `sender_protocol_version()` (below) |
| 10 | `emit_event()` | `event_manager.broadcast(make_event())`, see below |
| 11 | `follow_protocol()` | Subclass hook. The base implementation does nothing |

The base class does **not** de-duplicate frames. Repeated frames are handled again (ARQ/P2P sessions handle
repeats through their state tables and byte offsets).

The signal report comes from the demodulator's `snr` in the queue item. It is stored in `details["snr"]` and
used for heard stations, activity, the event, the `QRV` / `PING_ACK` replies and the auto-repeat check.
SNR values carried inside frames are only decoded into the frame dict. A frame without an SNR reading gets 0
for these uses but is marked (`snr_known`), so ARQ sessions and P2P connections do not count it as 0 dB
(`session_snr()`).

`make_event()` produces:

```text
{type: "frame-handler", received: <frame_type name>, timestamp, mycallsign, myssid, snr: str(snr),
 dxcallsign?: origin, gridsquare?, distance_kilometers?, distance_miles?}
```

The `away_from_key` branch in `make_event()` checks `"flag" in self.details` rather than in the frame, so
`away_from_key` never appears in this event.

Helpers:

* `is_frame_for_me()` decides whether a frame is addressed to us:
  * `ARQ_SESSION_OPEN`, `ARQ_SESSION_OPEN_ACK`, `PING`, `PING_ACK`: `helpers.check_callsign(mycall-myssid, destination_crc, STATION.ssid_list)`.
    An `ARQ_SESSION_OPEN` whose `session_id` is a P2P connection's is also accepted for the
    `socket_interface_callsigns` (set by `MYCALL`): it carries larger data inside that connection, addressed
    to the callsign the connection was made to.
  * `ARQ_SESSION_INFO`, `ARQ_BURST_FRAME`, `ARQ_STOP`: `session_id` in `state_manager.arq_irs_sessions`.
  * `ARQ_SESSION_INFO_ACK`, `ARQ_BURST_ACK`, `ARQ_STOP_ACK`: `session_id` in `state_manager.arq_iss_sessions`.
  * `NORM_DATA`: always true.
  * `P2P_CONNECTION_CONNECT`: computes CRC-24 of the frame's `destination`. If the socket interface has
    `socket_interface_callsigns` (set by `MYCALL`), it checks against each of them, otherwise against own
    `mycall-myssid`.
  * Other `P2P_CONNECTION_*`: `session_id` in `state_manager.p2p_connection_sessions`.
  * Anything else: false.
* `should_respond()` returns `is_frame_for_me()`.
* `transmit(frame)` calls `rf_modem.transmit(signalling, 1, 0, frame)`. If the module-level
  `TESTMODE = True`, it calls `event_manager.broadcast(frame)` instead.
* `check_for_queued_message()`: if `MESSAGES.enable_auto_repeat` is set and `snr >= -2`, it calls
  `DatabaseManagerMessages.set_message_to_queued_for_callsign(origin)`.

### 4.1 Handler subclasses (`follow_protocol`)

| Handler | Behaviour |
|---|---|
| `ARQFrameHandler` | Returns if `should_respond()` is false. For `ARQ_SESSION_OPEN`: if `session_id` is already an IRS session, it keeps the session in `NEW`/`OPEN_ACK_SENT`, resets `FAILED`/`ABORTED` to `NEW`, or calls `reset_session()` + `NEW` for `ENDED`. Otherwise it discards the open if `state_manager.check_if_running_arq_session()` (ISS sessions) is true or `make_room_for_irs_session()` is false (too many receive sessions), or creates `ARQSessionIRS(ctx, origin, session_id)` and registers it. INFO/BURST/STOP go to the IRS session (`get_arq_irs_session`). The ACK types go to the ISS session (`get_arq_iss_session`). If the lookup returns `None`, the frame is discarded with a warning. Then `session.set_details(snr, freq_offset)` and `session.on_frame_received(frame)` |
| `P2PConnectionFrameHandler` | Returns if `should_respond()` is false. For `P2P_CONNECTION_CONNECT`: the frame is discarded while a connection with another station is active; another station's closed connection with the same id is dropped. If `session_id` is already in `state_manager.p2p_connection_sessions` (lost `CONNECT_ACK`, peer retries), that session is reused. Otherwise it creates `P2PConnection(ctx, origin, destination)`, overwrites `session_id` with the frame's, and registers it. Other P2P frames go to `get_p2p_connection_session(session_id)`. If that returns `None`, the frame is discarded with a warning. Then `set_details` + `on_frame_received` |
| `BeaconFrameHandler` | `DatabaseManagerBeacon.add_beacon(now, origin, snr, gridsquare)`, then `check_for_queued_message()` |
| `CQFrameHandler` | Returns if `state_manager.getARQ()` is set. Otherwise, if `should_respond()` (`STATION.respond_to_cq`, default on, read at every CQ), `send_ack()` runs in its own thread: it builds `QRV` with the received SNR, waits for a clear channel (`channel_gate.wait_for_clear_channel` with the `cq_reply_holdoff`, `cq_reply_max_wait` and `cq_reply_random_delay` settings; the reply is dropped after `cq_reply_max_wait` s of FreeDATA traffic), then transmits. With the setting off it only logs that the CQ was not answered. Either way `check_for_queued_message()` follows |
| `PingFrameHandler` | Requires `is_frame_for_me()` and not `getARQ()`. Sends `PING_ACK` via `build_ping_ack(frame["origin_crc"], snr)`, then `check_for_queued_message()` |
| `NORMFrameHandler` | Does not call `should_respond()`. `NORM_DATA` / `NORM_REPAIR` -> `NormTransmissionIRS(ctx, frame)`. `NORM_NACK` -> looks up the broadcast by `id`. If found, its `direction` is `"transmit"` (sent by this station) and `attempts < MAX_ATTEMPTS` (20, as for scheduled resends), it increments attempts and transmits `create_repair(broadcast, burst_numbers)` from a separate thread (`answer_nack`), after `wait_for_channel()`. NACKs for broadcasts this station only received are logged and ignored. The NACK's sender is not checked |

`PingFrameHandler.send_ack()` passes the received `origin_crc` (a hex string) to `build_ping_ack`. That
builder runs `get_crc_24()` over its `destination` argument, so the `PING_ACK.destination_crc` on the wire
is a CRC of the hex string rather than of a callsign. `PING_ACK` is handled by the base `FrameHandler`,
which never calls `is_frame_for_me()`.

---

## 5. Transmit commands

### 5.1 Base `TxCommand` lifecycle

[command.py](../command.py). Commands are usually created and run by `enqueue_tx_command(ctx, cmd_class, params)`
in [api/command_helpers.py](../api/command_helpers.py). It instantiates `cmd_class(ctx, params)`, runs
`command.run` in `asyncio.to_thread`, and returns `True` if neither step raised and `run()` did not return
`False`. Exceptions and a `False` result return `False`, and the calling API endpoints then abort with 500.
When the channel gate did not let the command send, it answers 503 (FreeDATA traffic did not end) or 409
(Stop) instead. `start_tx_command` only creates the command and runs it in a background thread; `POST
/messages` uses it.

| Stage | Method | Default behaviour |
|---|---|---|
| construct | `__init__(ctx, apiParams={})` | logger -> **`set_params_from_api(apiParams)`** -> `DataFrameFactory(ctx)` -> `ARQDataTypeHandler(ctx)` (the factory is created *after* params are parsed) |
| run | `run()` | `emit_event()` (no-op) -> `logger.info(log_message())` -> `wait_for_clear_channel()` (listen before talk, [channel_gate.py](../channel_gate.py); returns `False` if not sent) -> `transmit()` |
| transmit | `transmit()` | `frame = build_frame()` -> `rf_modem.transmit(get_tx_mode(), 1, 0, frame)` |
| frame | `build_frame()` | returns `None` (override) |
| mode | `get_tx_mode()` | `data_vhf_1` if `EXP.enable_vhf`, else `signalling` |
| test | `test(event_queue)` | emits, logs, returns `build_frame()` without transmitting |
| helpers | `make_modem_queue_item(mode, repeat, repeat_delay, frame)`, `log()`, `get_name()` | |

### 5.2 Commands

| Command (file) | Invoked from | API params read | Frames / action |
|---|---|---|---|
| `ARQRawCommand` ([command_arq_raw.py](../command_arq_raw.py)) | `POST /send_arq_raw` ([api/modem.py](../api/modem.py)) | `dxcall` (`-0` appended if not a valid FreeDATA callsign), `type` (`ARQ_SESSION_TYPES` name, `KeyError` -> `raw`; the endpoint only allows `raw`, `raw_lzma`, `raw_gzip`), `data` (base64) | Overrides `run()`: waits for a clear channel (channel gate), `arq_data_type_handler.prepare(data, type)`, creates `ARQSessionISS`, registers it and calls `start()` (sends `ARQ_SESSION_OPEN`...). Returns the ISS or `False` |
| `BeaconCommand` ([command_beacon.py](../command_beacon.py)) | `POST /beacon`, `ScheduleManager` (every 600 s) | none (uses `state_manager.is_away_from_key`) | `BEACON` |
| `CQCommand` ([command_cq.py](../command_cq.py)) | `POST /cqcqcq` | none | `CQ` |
| `SendMessageCommand` ([command_message_send.py](../command_message_send.py)) | `POST /messages` ([api/freedata.py](../api/freedata.py)), `ScheduleManager.check_for_queued_messages` (every 15 s, passes a DB message dict and calls `transmit()` directly) | `MessageP2P.from_api_params` fields: `destination`, `body`, optional `attachments`, `id` | `set_params_from_api` stores the message in the DB with `status="queued"` (`key_required` if it is to be encrypted and there is no key; an existing message is not added again). `transmit()`: returns if `getARQ()` or no modem; loads the **first queued message** from the DB; claims its id with `state_manager.claim_message_transmit()` and returns if another command (API or scheduler) is already sending it, releasing the claim when `transmit()` ends; goes through the channel gate (`channel_gate.wait_for_clear_channel`, max wait `freedata_max_wait`, from the scheduler `beacon_max_wait`) right before the session, and returns with the message still queued if the gate drops it or Stop is pressed; returns if another ARQ session started meanwhile; `run()` does not gate again (`LISTEN_BEFORE_TALK = False`); sets status `transmitting`; JSON -> `prepare(..., p2pmsg_zlib)` (`p2pmsg_zlib_aesgcm` when encrypted; an encrypted message is set to failed on an amateur band) -> `ARQSessionISS(ctx, message.destination, ...)`. Destination and payload both come from the same (first queued) message |
| `Norm` ([command_norm.py](../command_norm.py)) | `POST /broadcasts` | `origin`, `domain` (normalized by `api_validations.broadcast_address`: upper case with `-SSID`; `ValueError` if they cannot be sent), `data` (base64, truncated to 15 x 26 = 390 bytes), `priority` (default 1), `type` (`NORMMsgType` name), `gridsquare` | Returns `False` unless `EXP.enable_groupchat` (the endpoint answers 409 before that, and 400 for an origin or domain that cannot be sent). Starts a thread running `NormTransmissionISS.prepare_and_transmit_data(...)` (`NORM_DATA` bursts) and returns `True` |
| `P2PConnectionCommand` ([command_p2p_connection.py](../command_p2p_connection.py)) | socket interface `CONNECT` | `origin`, `destination` (`-0` appended if invalid) | `run()`: waits for a clear channel, `P2PConnection(ctx, origin, destination)`, registers it, `connect()` (sends `P2P_CONNECTION_CONNECT`). Returns the session or `False`. `connect()` on the command is an empty placeholder |
| `PingCommand` ([command_ping.py](../command_ping.py)) | `POST /ping_ping` | `dxcall` (`-0` appended if invalid). Also calls `DatabaseManager.get_or_create_station(dxcall)` | `PING` |
| `TestCommand` ([command_test.py](../command_test.py)) | `POST /send_test_frame` | none | `TEST_FRAME` in `datac4` (or `data_vhf_1`) |
| `TransmitSine` ([command_transmit_sine.py](../command_transmit_sine.py)) | `/tune` in [api/radio.py](../api/radio.py) | none | Overrides `transmit()` with `rf_modem.transmit_sine()`. No frame |

`rf_modem.transmit(mode, repeats, repeat_delay, frames)` is the common sink. ARQ and P2P sessions call it
with `(mode, 1, 1, frame)`, NORM calls it with `(datac4, 1, 200, burst)`, and commands and handlers call it
with `(mode, 1, 0, frame)`.
