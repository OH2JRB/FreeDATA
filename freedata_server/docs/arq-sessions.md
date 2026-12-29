# ARQ sessions, P2P connections, socket interface and NORM broadcasts

This document covers the stateful protocols built on top of the frames described in
[protocol-frames.md](protocol-frames.md).

Scope:
[arq_session.py](../arq_session.py),
[arq_session_iss.py](../arq_session_iss.py),
[arq_session_irs.py](../arq_session_irs.py),
[arq_data_type_handler.py](../arq_data_type_handler.py),
[p2p_connection.py](../p2p_connection.py),
[socket_interface.py](../socket_interface.py),
[socket_interface_commands.py](../socket_interface_commands.py),
[socket_interface_data.py](../socket_interface_data.py),
[norm/](../norm/).

Terminology: **ISS** = Information Sending Station (sender), **IRS** = Information Receiving Station (receiver).

---

## 1. Common ARQ session base (`ARQSession`)

[arq_session.py](../arq_session.py)

| Aspect | Behaviour |
|---|---|
| Creation | `__init__` calls `state_manager.setARQ(True)` (modem "busy" flag) and sets `protocol_version = constants.ARQ_PROTOCOL_VERSION` (= 2 in [constants.py](../constants.py); 2 since `data_fsk4_50` became level 0), `speed_level = 1` (datac4), `fsk = False` (section 4.1), `frames_per_burst = 1` and `session_max_age = 500` s |
| Frame input | `on_frame_received(frame)` sets `event_frame_received`, then looks up `STATE_TRANSITION[state][frame_type_int]` and calls the named method. Each action returns `(data, type_byte)`. If `data` is a `bytearray` and `type_byte` an `int`, `ARQDataTypeHandler.dispatch(type_byte, data, stats, session_id=self.id, dxcall=self.dxcall)` is called. Unknown (state, frame) pairs are logged and ignored. A frame received in `data_fsk4_50` first moves the session to FSK (`fall_back_to_fsk()`, section 4.1) |
| Output | `transmit_frame(frame, mode="auto")` waits while the other station is still on the air (`wait_for_clear_channel`, section 4.1), then calls `rf_modem.transmit(mode, 1, 1, frame)`. `"auto"` means the mode of the current speed level. Without a modem (stopped or restarting) it returns `False` and the caller ends the session |
| State | `set_state()` updates `last_state_change_timestamp` (used by the scheduler, see 2.4) |
| Statistics | `calculate_session_statistics(confirmed, total)` returns `total_bytes`, `duration`, `bytes_per_minute`, `bits_per_second` and time/SNR/BPM/BPS histograms. `update_histograms()` appends one sample and keeps the last 20 |
| Cleanup | `is_session_outdated()`: state in `FAILED/ENDED/ABORTED` and `session_ended` older than 500 s. It is used by `state_manager.check_if_running_arq_session()`, which removes such sessions while it looks for a running one (iterating over a copy of the ids) |
| `reset_session()` | Clears received data/CRC/length, `delivered_crc`, histograms, `maximum_bandwidth`, `abort`, and the FSK, higher-code-rate and SNR history state |

---

## 2. ARQ ISS (sender) state machine

[arq_session_iss.py](../arq_session_iss.py), class `ARQSessionISS`, states `ISS_State`.

### 2.1 Constants

| Constant | Value | Used for |
|---|---:|---|
| `RETRIES_CONNECT` | 5 | `ARQ_SESSION_OPEN` |
| `RETRIES_INFO` | 10 | `ARQ_SESSION_INFO` |
| `RETRIES_DATA` | 25 | each burst |
| `RETRIES_STOP` | 5 | `ARQ_STOP` |
| `TIMEOUT_CONNECT_ACK` | 4.5 s | wait after OPEN and after INFO |
| `TIMEOUT_TRANSFER` | 3.5 s | wait after a burst |
| `TIMEOUT_STOP_ACK` | 4.5 s | wait after STOP, and the delay before sending STOP |
| `TIMEOUT_CHANNEL_BUSY` | 0 | added to all of the above |

`transmit_wait_and_retry()` waits `get_response_timeout(timeout, mode)`: the timeout plus
`codec2.get_decode_delay()` of the mode the frame went out in. That is 0 for the OFDM modes, and one frame
length for the FSK modes, whose receiver decodes a frame only once it has collected the frame length after it
(5.44 s for `data_fsk4_50`; see [fading-channels.md](fading-channels.md), section 8). After a `data_fsk4_50` frame
the IRS answers in FSK as well, so that answer's airtime and decoding delay are added too (section 4.1).

### 2.2 Session id and resume

`generate_id()`:

1. If an existing ISS session has the same `data_crc` (CRC-32 of the prepared data) and is `FAILED` or
   `ABORTED`, that session is removed and its id reused. This is the resume path. The IRS still holds its
   session under that id and reports its received byte offset in `ARQ_SESSION_INFO_ACK`.
2. Otherwise: `int.from_bytes(crc32, "little") % 256` if unused, else random 1-255. Returns `False` when all
   254 usable ids are taken. It never gives `0`: callers take a falsy id for "no id", and `ARQRawCommand`
   would not start the session (1 in 256 messages, those whose CRC-32 ends in a zero byte, before this was
   fixed).
3. It never gives `35` either (`ARQSession.RESERVED_SESSION_IDS`). A burst ACK in `signalling_ack` has no
   type byte and starts with the session id, and `deconstruct()` reads a 3-byte frame starting with `35`
   (`P2P_CONNECTION_PAYLOAD_ACK`) as a P2P payload ACK. A session with id 35 never got its OFDM burst ACKs,
   and a message whose CRC-32 ends in `0x23` got that id again on every resend.

The constructor also calls `rf_modem.demodulator.set_decode_mode(modes_to_decode=None, is_arq_irs=False)`.

### 2.3 Retry engine

`launch_twr()` runs `transmit_wait_and_retry(frame_or_burst, timeout, retries, mode, isARQBurst)` in a
daemon thread:

* Loop while `retries > 0` and state is not `ABORTED`/`ABORTING`: transmit all frames, clear the event,
  wait `get_response_timeout(timeout, mode)` (see 2.1). If any frame arrives, return. `mode=signalling`
  stands for the session's signalling mode: `signalling`, or `data_fsk4_50` once the session is on FSK.
* Signalling fallback: after `RETRIES_BEFORE_FSK` (2) unanswered attempts of a signalling frame, the session
  moves to FSK and the remaining attempts go in `data_fsk4_50` (section 4.1).
* Burst fallback: when `isARQBurst`, the session is not on FSK and two timeouts have occurred
  (`retries == RETRIES_DATA - 2`), it steps down: from a higher-code-rate level to its fallback level
  (section 4.2), from another level above datac4 to datac4 (level 1), from
  datac4 to the FSK level 0 (`fall_back_to_fsk()`). Then it calls `send_data(..., fallback=True)` (rebuilds
  the burst at the new level from `confirmed_bytes` with a fresh retry thread), and returns. On FSK there is
  no further fallback.
* A retry of `ARQ_SESSION_OPEN` first goes through the channel gate (`open_retry_clear`); if FreeDATA
  traffic does not end, the session fails. It also fails at once if the modem is gone.
* When the loop ends: if the state is `ABORTED`/`ABORTING` nothing more happens (an abort is not
  overridden). Otherwise `set_state(FAILED)` and `transmission_failed()`.

### 2.4 Transitions

| Current state | Trigger | Action | Next state |
|---|---|---|---|
| `NEW` | `start()` (from a command) | event `arq_session_new`; send `ARQ_SESSION_OPEN(dxcall, id, MODEM.maximum_bandwidth, protocol_version)` in `signalling`, 4.5 s x 5 | `OPEN_SENT` |
| `OPEN_SENT` | `ARQ_SESSION_OPEN_ACK` | `send_info`: if `ABORT` flag, `aborted_by_peer`. Otherwise send `ARQ_SESSION_INFO(id, total_length, crc32, type_byte)` in `signalling`, 4.5 s x 10 | `INFO_SENT` (or `ABORTED`) |
| `INFO_SENT` | `ARQ_SESSION_OPEN_ACK` | `send_info` again | `INFO_SENT` |
| `INFO_SENT` | `ARQ_SESSION_INFO_ACK` | `send_data` (see below) | `BURST_SENT` |
| `BURST_SENT` | `ARQ_SESSION_INFO_ACK` or `ARQ_BURST_ACK` | `send_data` | `BURST_SENT` / `ENDED` / `FAILED` / `ABORTED` |
| `FAILED`, `ABORTING`, `ABORTED` | `ARQ_STOP_ACK` | `transmission_aborted` (no-op if already `ABORTED`/`ENDED`) | `ABORTED` |
| any waiting state (not `ABORTING`/`ABORTED`) | retries exhausted | `transmission_failed` | `FAILED` |
| any | `abort_transmission(send_stop)` | event `arq_session_finished(success=False)`; clear `rf_modem.audio_out_queue`; break retries; wait until not transmitting; if `send_stop` and the state was `INFO_SENT` or `BURST_SENT` (`STOPPABLE_STATES`: the IRS has answered the open), `send_stop()` and ARQ stays busy, else `setARQ(False)`. Returns whether a stop is sent | `ABORTING` |
| `ABORTING` | no `ARQ_STOP_ACK` after `RETRIES_STOP` stop frames (only when `send_stop`) | `transmission_aborted` | `ABORTED` |

`send_data(irs_frame, fallback=None)`:

1. If the ACK has `offset`, set `expected_byte_offset = offset`. If the state is `ABORTED`/`ABORTING`,
   return.
2. Update histograms. `update_speed_level(frame)` adopts the ACK's `speed_level` if it is in range.
3. Refresh `running_p2p_connection.last_data_timestamp` if the session belongs to a P2P connection.
4. `confirmed_bytes = expected_byte_offset` (capped at `total_length`, unchanged for fallback); a `FINAL`
   ACK with `CHECKSUM` confirms `total_length`. The IRS holds all data then, while `expected_byte_offset`
   may be short of the end: an OFDM ACK has no offset, and a final ACK the IRS repeats may answer a burst
   resent from an earlier offset (its first final ACK lost, then the fallback speed level). Emit
   `arq_session_progress`.
5. `ABORT` flag -> `aborted_by_peer`: `transmission_aborted`, then `arq_data_type_handler.aborted`, which marks a
   message `aborted`.
6. `FINAL` flag -> `transmission_ended` if `confirmed_bytes == total_length` and `CHECKSUM` is set,
   otherwise `transmission_failed`.
7. Otherwise build `ARQ_BURST_FRAME`s of `get_data_payload_size()` bytes starting at `confirmed_bytes`, in
   the speed-level mode: `frames_per_burst` (always 1) of them, or `FSK_FRAMES_PER_BURST` (4) on FSK
   (section 4.1), fewer at the end of the data. Each carries its place in the burst (`burst_info`). Send
   them with 3.5 s x 25 and `isARQBurst=True`, several frames in one transmission.

Burst ACKs in `signalling_ack` carry no offset (the field is commented out in the template). After such a
burst ACK, `expected_byte_offset` therefore keeps the value set when the burst was built, i.e. the end of
the transmitted chunk. FSK burst ACKs carry the offset up to which the IRS has the data in a row, and the
ISS continues from there.

Terminal handlers:

| Handler | Effects |
|---|---|
| `transmission_ended` | `ENDED`, event `arq_session_finished(success=True)`, `arq_data_type_handler.transmitted(type, data, stats, session_id=id)`, removes the ISS session, `setARQ(False)` |
| `transmission_failed` | `FAILED`, event `arq_session_finished(success=False)`, `setARQ(False)`, `arq_data_type_handler.failed(..., session_id=id)`. The session stays registered so it can be resumed |
| `transmission_aborted` | `ABORTED`, sets the event, event `arq_session_finished(success=False)`, `setARQ(False)` |

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> OPEN_SENT: start() / tx OPEN
    OPEN_SENT --> INFO_SENT: OPEN_ACK / tx INFO
    OPEN_SENT --> ABORTED: OPEN_ACK[ABORT]
    INFO_SENT --> INFO_SENT: OPEN_ACK / tx INFO
    INFO_SENT --> BURST_SENT: INFO_ACK / tx BURST
    BURST_SENT --> BURST_SENT: BURST_ACK or INFO_ACK / tx next BURST
    BURST_SENT --> ENDED: ACK[FINAL+CHECKSUM] and all bytes confirmed
    BURST_SENT --> FAILED: ACK[FINAL] without CHECKSUM or bytes missing
    INFO_SENT --> ABORTED: ACK[ABORT]
    BURST_SENT --> ABORTED: ACK[ABORT]
    OPEN_SENT --> FAILED: retries exhausted
    INFO_SENT --> FAILED: retries exhausted
    BURST_SENT --> FAILED: retries exhausted
    NEW --> ABORTING: abort_transmission()
    OPEN_SENT --> ABORTING: abort_transmission()
    INFO_SENT --> ABORTING: abort_transmission()
    BURST_SENT --> ABORTING: abort_transmission()
    ABORTING --> ABORTED: STOP_ACK or stop retries exhausted
    FAILED --> ABORTED: STOP_ACK
    ENDED --> [*]
```

An abort is final. `abort_transmission()` runs on the API thread while the frame thread may be answering
an ACK, so `set_state()` holds `state_lock` and, once the session is `ABORTING`, only allows `ABORTED`, or
`ENDED` when the IRS confirms all data meanwhile; once `ABORTED`, nothing else (`STATES_AFTER_ABORT`).
A refused change is logged ("Keeping state ...") and the caller stops: `start()`, `send_info()`,
`send_data()` and `send_probe()` set their state before `launch_twr`, and launch nothing when it is refused;
`transmission_ended()` and `transmission_failed()` return without their events. Without this, a burst
answering an ACK that came just before the stop set `BURST_SENT` over `ABORTING`: no `ARQ_STOP` was sent,
and the session stayed in `BURST_SENT` with ARQ busy.

`ARQ_STOP` path: `send_stop()` builds `ARQ_STOP(id)` and starts `transmit_stop_and_wait()` in a daemon
thread (it does not use `launch_twr`, whose loop stops as soon as the state is `ABORTING`), so the caller
is not held up. That thread first waits `TIMEOUT_STOP_ACK` (4.5 s), against a collision with a frame of
the IRS, then sends the stop frame in the signalling mode (`data_fsk4_50` on FSK) and waits
`TIMEOUT_STOP_ACK`, up to `RETRIES_STOP` (5) times (`stop_retries` if given), while the state stays `ABORTING`. If the state is still
`ABORTING` afterwards, it calls `transmission_aborted()` anyway. The IRS answers with `ARQ_STOP_ACK` in the
signalling mode (`data_fsk4_50` on FSK), and the ISS ends with `transmission_aborted()` (`ABORTED`,
`setARQ(False)`).

Callers: `state_manager.stop_transmission()` passes `send_stop=True`. The user's Stop
(`POST /modem/stop_transmission`, [stop_all.py](../stop_all.py)) calls it with `stop_retries=1`: one stop
frame, since each attempt keeps the transmitter busy for about 30 s on FSK; if it is lost, the IRS ends on
its own timeout. A session that sends the stop is left in the session list; it ends itself and
the schedule manager removes it (section 2.5). A session that was not stoppable is ended with
`transmission_aborted()` and removed at once, as before. Shutdown ([context.py](../context.py)) and
[p2p_connection.py](../p2p_connection.py) abort without a stop frame.

### 2.5 Scheduler interaction

`ScheduleManager.update_transmission_state` ([schedule_manager.py](../schedule_manager.py), every 10 s)
removes ISS sessions in `ABORTED`/`FAILED` whose last state change is more than 90 s old.

---

## 3. ARQ IRS (receiver) state machine

[arq_session_irs.py](../arq_session_irs.py), class `ARQSessionIRS`, states `IRS_State`.

### 3.1 Constants and waiting

| Constant | Value | Used after sending |
|---|---:|---|
| `TIMEOUT_CONNECT` | 55 s | `ARQ_SESSION_OPEN_ACK`, `ARQ_SESSION_INFO_ACK`, `ARQ_STOP_ACK` |
| `TIMEOUT_DATA` | 90 s | non-final `ARQ_BURST_ACK` |

The IRS never retries. `launch_transmit_and_wait()` sends once in a thread, then waits on
`event_frame_received`. On timeout, unless the state is `ABORTED`/`FAILED`, it calls `transmission_failed()`.
The final ACKs (success or CRC failure) are sent with `transmit_frame()` and no wait.

On creation, if a P2P connection with the same session id exists, the IRS links itself
(`running_p2p_connection.running_arq_session = self`) and sets that connection to `ARQ_SESSION`
(`get_p2p_connection_session` returns `None` when there is none). It also creates
`self.statistics = stats.stats(ctx)` for the optional statistics push, and initializes `delivered_crc = None`.

### 3.2 Transitions

| State | `ARQ_SESSION_OPEN` | `ARQ_SESSION_INFO` | `ARQ_BURST_FRAME` | `ARQ_STOP` |
|---|---|---|---|---|
| `NEW` | `send_open_ack` | - | - | `send_stop_ack` |
| `OPEN_ACK_SENT` | `send_open_ack` | `send_info_ack` | - | `send_stop_ack` |
| `INFO_ACK_SENT` | - | `send_info_ack` | `receive_data` | `send_stop_ack` |
| `BURST_REPLY_SENT` | - | - | `receive_data` | `send_stop_ack` |
| `ENDED` | - (handler resets, see 3.3) | - | `receive_data` | `send_stop_ack` |
| `FAILED` | - (handler resets to `NEW`) | `send_info_ack` | `receive_data` | `send_stop_ack` |
| `ABORTED` | - (handler resets to `NEW`) | `answer_aborted` | `answer_aborted` | `send_stop_ack` |
| `RESUME` | `send_open_ack` | - | `receive_data` | `send_stop_ack` |

Actions:

| Action | Behaviour | Resulting state |
|---|---|---|
| `send_open_ack` | Negotiated bandwidth = `min(frame.maximum_bandwidth, MODEM.maximum_bandwidth)`. Event `arq_session_new`. If `protocol_version` differs, `abort = True` and state `ABORTED`. Sends `ARQ_SESSION_OPEN_ACK(id, dxcall, version, flag_abort)` in `signalling`, waits 55 s. On a version mismatch it then ends the session like the other aborts: `arq_session_finished` event (success false, state `ABORTED`) and `setARQ(False)` | `OPEN_ACK_SENT` (or `ABORTED`) |
| `send_info_ack` | A `total_length` above `limits.MAX_TRANSFER_BYTES` (10 MiB, [limits.py](../limits.py)) is refused before any buffer is allocated (`refuse_transfer`): state `ABORTED`, an `ARQ_SESSION_INFO_ACK` with the `ABORT` flag, `arq_session_finished` (success false) and `setARQ(False)`. A session that already holds data resumes only the same data: if `total_length` or `total_crc` differ from what it holds, it starts over (`received_bytes = 0`, warning logged). Session ids repeat, so a new transfer can get the id of a session still held aborted or failed; on the air (2026-11-09) such a transfer was told 8428 of its bytes were in, which were another message's. If nothing has been received yet, allocates `received_data = bytearray(total_length)`. Stores `total_length`, `total_crc` (hex), `type_byte`. `calibrate_speed_settings()`. Sends `ARQ_SESSION_INFO_ACK(id, offset=received_bytes, speed_level, frames_per_burst=1, flag_abort)` in `signalling`, waits 55 s | `INFO_ACK_SENT` (unless `abort`) |
| `receive_data` (already delivered) | If `delivered_crc == total_crc`, the data was already handed to the data-type handler (the ISS probably missed the final ACK and repeats its last burst): resend `ARQ_BURST_ACK(FINAL, CHECKSUM)` in `signalling_ack`, return `(None, None)` | unchanged |
| `receive_data` (no buffer) | If `received_data is None` (e.g. after `transmission_failed`), the burst is logged and ignored; the ISS has to re-open the session | unchanged |
| `receive_data` (not complete) | `process_incoming_data` (see 3.4), histograms. If the frame is the last of its burst (`burst_info`), `send_burst_ack()`: `calibrate_speed_settings()`, `ARQ_BURST_ACK(id, speed_level, flag_abort)` in `signalling_ack` (in FSK with the offset), waits 90 s. Otherwise a timer sends it one frame length after the last frame should have been decoded (`schedule_burst_ack`, section 4.1) | `BURST_REPLY_SENT` |
| `receive_data` (complete, CRC ok) | `ARQ_BURST_ACK(FINAL, CHECKSUM)`, `delivered_crc = total_crc`, event `arq_session_finished(success=True, data=received_data)`, returns `(received_data, type_byte)` -> data-type dispatch | `ENDED` |
| `receive_data` (complete, CRC bad) | `ARQ_BURST_ACK(FINAL, no CHECKSUM)`, then `transmission_failed()` | `FAILED` |
| `send_stop_ack` | `ARQ_STOP_ACK` in `signalling` (`data_fsk4_50` on FSK; in `signalling_ack` it would be read as an `ARQ_BURST_ACK`), waits 55 s, `setARQ(False)`, event `arq_session_finished(success=False)`; if `STATION.enable_stats`, pushes statistics in a daemon thread (`push_statistics`) | `ABORTED` |
| `transmission_failed` | Clears `received_data` and `received_bytes`, event `arq_session_finished` (outbound `False`), statistics push if enabled, `setARQ(False)` | `FAILED` |
| `abort_transmission()` | Sets `abort = True` only. Later INFO/BURST ACKs carry the `ABORT` flag, and the ISS aborts on receiving it | unchanged |

`state_manager.stop_transmission()` calls `transmission_aborted()` on the API thread. It holds
`burst_ack_lock`, the lock under which `send_burst_ack()` and `answer_undecodable_burst()` check the state
before setting `BURST_REPLY_SENT`, so a burst ACK cannot set its state over `ABORTED` (the session would
otherwise wait 90 s for the ISS and then fail). `send_stop_ack()` sets `ABORTED`, the timeout in
`transmit_and_wait()` its `FAILED`, and `send_open_ack`/`send_info_ack` their states
(`set_state_unless_aborted`) under the same lock. The IRS has no general "abort is final" rule like the
ISS: the frame handler sets an `ABORTED` session back to `NEW` when the ISS re-opens it (section 3.3).

An `ABORTED` IRS answers the ISS's next `ARQ_SESSION_INFO` or `ARQ_BURST_FRAME` with the `ABORT` flag
(`answer_aborted`): an `ARQ_SESSION_INFO_ACK`, or a burst ACK at the end of the burst, in the session's mode
family (FSK on FSK). The ISS's `send_data` then ends with `transmission_aborted`. Before, an `ABORTED` IRS
had no transition for these frames: a user stop on the receiving side never reached the ISS, which went on
retrying, stepped down and fell back to FSK until stopped by hand (on the air, 2026-11-09, test A5).

`ENDED` + `ARQ_BURST_FRAME` runs `receive_data` again. The `delivered_crc` guard resends the final ACK
without returning the data, so the data-type handler does not run a second time for the same data.
`reset_session()` (on a re-opened `ENDED` session) clears `delivered_crc`, so a new transfer under the
same id is delivered normally.

`FAILED` + `ARQ_BURST_FRAME` also runs `receive_data`, but because `transmission_failed` cleared
`received_data`, the burst is ignored until the ISS re-opens the session.

### 3.3 Session (re)creation in `ARQFrameHandler`

See [frame_handler_arq_session.py](../frame_handler_arq_session.py). On `ARQ_SESSION_OPEN` for a known
session id:

| Existing state | Handling before `on_frame_received` |
|---|---|
| `NEW`, `OPEN_ACK_SENT` | unchanged (lost OPEN_ACK, ISS retries) |
| `FAILED`, `ABORTED` | `state = NEW` |
| `ENDED` | `reset_session()`, `state = NEW` |
| others (e.g. `RESUME`) | unchanged |

For an unknown id, the open is discarded when `state_manager.check_if_running_arq_session()` reports a
running **ISS** session (the default `irs=False`), or when `state_manager.make_room_for_irs_session()` finds
`MAX_RUNNING_RECEIVE_SESSIONS` (4) receive sessions still running. That call also removes outdated IRS
sessions and all but the newest `MAX_KEPT_RECEIVE_SESSIONS` (4) done ones (`ENDED`, `FAILED`, `ABORTED`,
`RESUME`). Otherwise a new IRS is created.

For `ARQ_SESSION_INFO`, `ARQ_BURST_FRAME` and `ARQ_STOP` (IRS) and the ACK frames (ISS), the session is
looked up with `get_arq_irs_session` / `get_arq_iss_session`. These return `None` for unknown ids, and
the handler then discards the frame with a warning.

`ScheduleManager.update_transmission_state` (every 10 s) looks at IRS sessions whose last state change is
more than 90 s old. Sessions in `ENDED` are removed from the state manager; all others are set to
`RESUME` (unless already `RESUME`).

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> OPEN_ACK_SENT: OPEN / tx OPEN_ACK
    NEW --> ABORTED: OPEN with wrong protocol_version / tx OPEN_ACK[ABORT]
    OPEN_ACK_SENT --> OPEN_ACK_SENT: OPEN / tx OPEN_ACK
    OPEN_ACK_SENT --> INFO_ACK_SENT: INFO / tx INFO_ACK(offset, speed)
    INFO_ACK_SENT --> INFO_ACK_SENT: INFO / tx INFO_ACK
    INFO_ACK_SENT --> BURST_REPLY_SENT: BURST (incomplete) / tx BURST_ACK
    BURST_REPLY_SENT --> BURST_REPLY_SENT: BURST (incomplete) / tx BURST_ACK
    INFO_ACK_SENT --> ENDED: BURST (complete, CRC ok) / tx ACK[FINAL,CHECKSUM]
    BURST_REPLY_SENT --> ENDED: BURST (complete, CRC ok)
    BURST_REPLY_SENT --> FAILED: BURST (complete, CRC bad) / tx ACK[FINAL]
    OPEN_ACK_SENT --> FAILED: 55 s timeout
    INFO_ACK_SENT --> FAILED: 55 s timeout
    BURST_REPLY_SENT --> FAILED: 90 s timeout
    NEW --> ABORTED: STOP / tx STOP_ACK
    OPEN_ACK_SENT --> ABORTED: STOP
    INFO_ACK_SENT --> ABORTED: STOP
    BURST_REPLY_SENT --> ABORTED: STOP
    ENDED --> ABORTED: STOP
    ENDED --> ENDED: BURST / resend final ACK (no re-delivery)
    FAILED --> NEW: OPEN (frame handler)
    FAILED --> INFO_ACK_SENT: INFO / tx INFO_ACK
    OPEN_ACK_SENT --> ABORTED: INFO over 10 MiB / tx INFO_ACK[ABORT]
    ABORTED --> NEW: OPEN (frame handler)
    ENDED --> NEW: OPEN (frame handler, reset_session)
    ENDED --> [*]: scheduler, 90 s idle (removed)
    NEW --> RESUME: scheduler, 90 s idle
    OPEN_ACK_SENT --> RESUME: scheduler
    INFO_ACK_SENT --> RESUME: scheduler
    BURST_REPLY_SENT --> RESUME: scheduler
    FAILED --> RESUME: scheduler
    ABORTED --> RESUME: scheduler
    RESUME --> OPEN_ACK_SENT: OPEN / tx OPEN_ACK
    RESUME --> BURST_REPLY_SENT: BURST
```

### 3.4 Reassembly (`process_incoming_data`)

* A frame beyond `received_bytes` (one before it was lost, in an FSK burst) is kept in `pending_frames`
  and stored once the gap is filled.
* A frame whose data the IRS already has (repeated after a lost ACK, or in the FSK burst sent from a gap)
  is skipped.
* Otherwise, if `frame.offset != received_bytes`, the mismatch is logged and `received_bytes` is set to the
  frame's offset. The frame is not rejected.
* `data_part` = frame data truncated to `total_length - received_bytes`. This strips the zero padding of
  the final burst.
* `received_data[offset:] = data_part` replaces everything from `offset` to the end, and then
  `received_bytes = len(received_data)`. A retransmitted or lower-speed burst at an earlier offset
  therefore truncates and overwrites the tail.
* Refreshes the linked P2P connection (`last_data_timestamp`, `ARQ_SESSION` state) and emits
  `arq_session_progress`.

---

## 4. Speed-level and bandwidth adaptation

`ARQSession.SPEED_LEVEL_DICT`:

| Level | Mode | `min_snr` (dB) | `duration_per_frame` (s) | Bandwidth (Hz) | Slots (`FREEDV_MODE_USED_SLOTS`) |
|---:|---|---:|---:|---:|---|
| 0 | `data_fsk4_50` | none (only after failures, 4.1) | 5.44 | 500 (about 550) | `[F, F, T, F, F]` |
| 1 | `datac4` | -10 | 5.17 | 250 | `[F, F, T, F, F]` |
| 2 | `data_ofdm_500` | 1 | 3.19 | 500 | `[F, F, T, F, F]` |
| 3 | `datac1` | 4 | 4.18 | 1700 | `[F, T, T, T, F]` |
| 4 | `data_ofdm_2438` | 8 | 5.5 | 2438 | `[T, T, T, T, T]` |
| 5 | `data_ofdm_250_hr` | 2 | 5.17 | 250 | `[F, F, T, F, F]` |
| 6 | `data_ofdm_500_hr` | 7 | 3.52 | 500 | `[F, F, T, F, F]` |
| 7 | `data_ofdm_1700_hr` | 6 | 8.25 | 1700 | `[F, T, T, T, F]` |

The `min_snr` values were measured (4.3). Levels 5 to 7 are the higher code rates (4.2), used only when both stations have them. Their numbers come
after the others so that a station without them never meets one; `SPEED_LEVEL_ORDER`
`(0, 1, 5, 2, 6, 3, 7, 4)` ranks all levels by payload bit rate. Until protocol version 2 the levels were
numbered from `datac4` = 0.

**Bandwidth negotiation**: the ISS sends `MODEM.maximum_bandwidth` in `ARQ_SESSION_OPEN`. The IRS uses the
lower of that and its own `MODEM.maximum_bandwidth`. A value of `0` means "max of the table" (2438) inside
`get_appropriate_speed_level`. Bit 15 of the field is `HIGH_RATE_FLAG` (4.2), masked off before the comparison.

**Level selection** is done by the IRS only, in `calibrate_speed_settings()` on `ARQ_SESSION_INFO` and on
every non-final `ARQ_BURST_FRAME`:

1. `latest_snr = self.latest_snr()`: the median of the last 3 frames' SNR readings (`recent_snrs`, filled by
   `set_details` from the frame handler), or `-10` before any. 0 dB counts as a reading; it used to become
   `-10` (`self.snr or -10`), and one frame with an SNR near 0 among 12 dB frames (codec2's estimate for
   data_ofdm_250_hr after datac4 traffic, on the air 2026-11-08) dropped the session to the lowest level.
2. `get_appropriate_speed_level(snr, maximum_bandwidth, high_rate)` walks `SPEED_LEVEL_ORDER` from the fastest
   level down (levels 5 to 7 only with `high_rate`, 4.2) and picks
   the first with `snr >= min_snr`, `bandwidth <= maximum_bandwidth`, and
   `check_channel_busy(state_manager.channel_busy_slot, mode_slots)`. That check fails if any slot is both
   busy and used by the mode. If busy slots rule out every level, the centre slot is busy, which every
   mode uses (datac4 only it), so the slowest level would avoid nothing: the choice is then made again by
   SNR and bandwidth alone. A busy centre slot was mostly the other station's own frames before a receiver
   synced on them, and it made sessions drop to datac4 at 13 dB (on the air 2026-11-08, 500 Hz limit); the
   FFT now counts no new traffic during a session or P2P connection, from the IRS's first answer on (`StateManager.is_in_session()`,
   modem-audio-radio.md), so the slots mostly hold what was heard before it. If no level qualifies even
   so (low SNR), it falls back to datac4 (level 1). The FSK level is
   never chosen here. On a session that is on FSK, `calibrate_speed_settings()` returns level 0 at once.
3. The demodulator is set to decode the current, previous and newly selected modes, and the fallback modes
   of the current and selected levels (`rf_modem.demodulator.set_decode_mode({...})`).
4. `speed_level` jumps directly to the selected level. The one-step-at-a-time logic is commented out.

The IRS reports the level in `ARQ_SESSION_INFO_ACK.speed_level` / `ARQ_BURST_ACK.speed_level`. The ISS
adopts it in `update_speed_level()` and builds the next burst in that level's mode.

**ISS fallback**: after two consecutive burst timeouts, the ISS steps down on its own: from a high-rate level
to its fallback level (4.2), to datac4 from the other higher levels, to FSK from datac4 (section 2.3).

### 4.1 FSK fallback

Auroral and other strongly fading paths defeat every OFDM mode, signalling included, from a few Hz of
Doppler spread, while the SNR still looks good ([fading-channels.md](fading-channels.md)). The 50 baud 4FSK
mode `data_fsk4_50` (level 0, 44 bps, 21 bytes of data per frame) still gets through, so sessions fall back to
it on failures, not on SNR.

Both stations say whether they have the FSK modes on (`MODEM.enable_fsk`), and a session falls back only if the
other one has them too: `fsk_allowed()` is `fsk_modes_enabled(ctx)` and `peer_fsk` not `False`. The ISS sets
`CAPS_FLAG` (`0x2000`) and, with FSK on, `FSK_FLAG` (`0x4000`) in the `maximum_bandwidth` field of
`ARQ_SESSION_OPEN`, next to `HIGH_RATE_FLAG` (4.2); the IRS masks all three off the bandwidth
(`CAPABILITY_FLAGS`). The IRS answers with the `CAPS` and `FSK` bits of the `ARQ_SESSION_OPEN_ACK` flag byte.
Without `CAPS` (an older station) `peer_fsk` stays `None` and the session may fall back as before, and so may the
ISS's signalling before any open-ack has come (it does not know the IRS yet). On 2026-11-08, before this, an ISS
with FSK on fell back to FSK with an IRS that had it off and went on sending what the IRS could not hear until
stopped by hand. P2P connections do the same with the `FSK` and `CAPS` bits of their own flag byte
(`P2P_FLAGS`): the answering station sends them in `P2P_CONNECTION_CONNECT_ACK`, both send them in every
heartbeat and heartbeat ACK (`P2PConnection.note_peer_fsk`), and `fall_back_to_fsk()` does nothing while
`peer_fsk` is `False`. `P2P_CONNECTION_CONNECT` is full (14 bytes), so the answering station learns the
caller's setting from its first heartbeat.

The FSK modes are used only when `MODEM.enable_fsk` is on ("Enable FSK modes" in the GUI's modem settings;
off by default, also in configs from before it existed). Off, the demodulator does not decode
`data_fsk4_50` (`set_decode_mode` leaves it out whatever asks for it), `fall_back_to_fsk()` of ARQ sessions
and P2P connections does nothing, and the triggers below keep the session on OFDM: failed datac4 bursts are
retried at datac4. Both stations need it on, since a station without it cannot hear the other's FSK frames.
A change through the config API is logged (`[MODEM] FSK modes enabled` / `disabled`), saved to the config
file and restarts the modem, which logs the state again as it starts (`[MDM] FSK modes ...`).

The triggers:

| Trigger | Where |
|---|---|
| A signalling frame (`ARQ_SESSION_OPEN`, `ARQ_SESSION_INFO`) unanswered `RETRIES_BEFORE_FSK` (2) times | ISS `transmit_wait_and_retry` |
| Two failed bursts at datac4 | ISS `transmit_wait_and_retry` |
| `DECODE_FAILURES_TO_STEP_DOWN` (2) frames found but not decoded (rx status 10, `Demodulator.take_decode_failures`) in the current mode since the last answer, at datac4. At a higher level this steps down one level (`next_slower_level`: `data_ofdm_2438` > `datac1` > `data_ofdm_500` > `datac4`) and keeps the level there or below for `STEP_DOWN_HOLD` (3) answers; failures there step down again. It used to step straight to datac4, so a session that had gone above `data_ofdm_500` never came back to it | IRS `calibrate_speed_settings` |
| A burst heard (`SignalDetector`) for at least `HEARD_FRAME_SHARE` (0.6) of its frame length, with nothing decoded `DECODE_ALLOWANCE` (1 s) after it: the OFDM modes do not even sync on `hl_disturbed`. All signal since the IRS's own answer counts as one burst, judged only once the channel has been quiet for `DECODE_ALLOWANCE` and a whole frame has passed since it began: a dip in the received level split a burst, and the first part alone made the IRS fall back to FSK while the rest still came (on the air 2026-11-17, at 13-14 dB). The IRS answers in FSK (`answer_undecodable_burst`) | IRS `transmit_and_wait` (`burst_heard_not_decoded`) |
| An answer heard (`SignalDetector`, at least `HEARD_ANSWER_SECONDS`, 0.5 s) but not decoded | ISS `transmit_wait_and_retry` (`answer_heard`) |
| Any ARQ frame received in `data_fsk4_50` | `ARQSession.on_frame_received`, both sides |

`fall_back_to_fsk()` sets `fsk = True` and `speed_level = 0` (`reset_session()` clears it). From then on:

* every frame goes in `data_fsk4_50`: bursts by their level, signalling through `get_signalling_mode()`,
  which returns `data_fsk4_50` instead of `signalling` / `signalling_ack`. So the IRS answers in FSK as soon
  as a request arrives in FSK;
* a burst has several frames, sent in one transmission, so the IRS's decoding delay and the ACK come once per
  burst instead of once per frame: `FSK_FRAMES_PER_BURST` (4) at first, one more after a burst without
  losses (up to `FSK_FRAMES_PER_BURST_MAX`, 8), half as many when more than a quarter was lost (down to
  `FSK_FRAMES_PER_BURST_MIN`, 2; `adapt_fsk_burst`). Each frame carries its place in the burst (`burst_info`:
  number << 4 | total) and the burst's id (`burst_id`). The IRS answers after the last frame, or, if that one
  is lost, from a timer set at each earlier frame to one frame length more than the frames still to come
  (`schedule_burst_ack`, `send_burst_ack`). The final ACK, and the final ACK repeated when the ISS repeats a
  burst the IRS already has, also come at the end of the burst (`answer_at_burst_end`, `send_final_ack`): the
  ISS cannot hear while it still sends the burst. Frames after a lost one are kept (`pending_frames`) until the
  gap is filled, frames it already has are skipped;
* `ARQ_BURST_ACK` carries its frame type byte, the offset up to which the IRS has the data in a row, the id of
  the burst it answers and a map of the frames it holds after that offset (bit i: the frame i + 1 frames
  after it); only in `signalling_ack` can the receiver tell a burst ACK by its mode. The ISS continues from
  that offset and leaves out the frames the IRS holds (`irs_holds`). It ignores a burst ACK for an earlier
  burst (`is_stale_frame`), such as a timer ACK followed by a late one for the same burst, which would
  otherwise start a second burst; a final ACK is never ignored;
* the IRS stays at level 0 and the ISS ignores higher levels in ACKs, except for the probe: every
  `FSK_PROBE_INTERVAL` (5) bursts the ISS sends a single datac4 frame instead (`send_probe`). If the IRS hears
  it, it leaves FSK (`leave_fsk`) and answers in DATAC14 at the level its SNR gives; when that answer arrives,
  the ISS leaves FSK too. Without an answer (one try, `TIMEOUT_TRANSFER`) the ISS goes on with FSK at once,
  and its next FSK burst brings the IRS back to FSK;
* the ISS waits `TIMEOUT_* + 3 x 5.44 s` for an answer (`get_response_timeout`): the IRS may decode an FSK
  frame up to one frame length after its end, and its FSK answer takes 5.44 s on the air and may be decoded as
  late. After a burst of several frames one more frame length is added for the IRS's ACK timer: 25.3 s. The
  demodulator's early FSK decoder usually passes frames on within a second of their end
  ([modem-audio-radio.md](modem-audio-radio.md), "Early FSK decoding"), so answers come sooner;
* the session signalling (`ARQ_SESSION_OPEN`, `ARQ_SESSION_INFO`, `ARQ_STOP` and their answers) goes out
  `FSK_SIGNALLING_COPIES` (2) times in one transmission (`signalling_frames`); the receiver drops the second
  copy when it decoded the first (`Demodulator.fsk_is_new`). The ISS waits one more frame length for the
  doubled answer, and another one because its own request has two frames. Once the signalling falls back to FSK it gets at least `RETRIES_FSK_SIGNALLING` (4)
  attempts there. Since both copies may be answered, each `launch_twr` starts a new generation
  (`twr_generation`), and an older retry loop stops instead of retransmitting or failing the session;
* when a burst goes unanswered, the ISS sends only its last frame again: the IRS answers it with what it
  holds, and the ISS then sends what is missing. The IRS takes a frame it already has, or already holds after
  a gap, as a sign that its last answer was lost (`answer_lost`), and sends its next burst or final ACK twice
  in one transmission (`answer_frames`); the ISS waits for two answer frames on such a retry;
* before transmitting, a station waits while the `SignalDetector` shows the other station still on the air,
  at most `CLEAR_CHANNEL_SECONDS` (12 s; `wait_for_clear_channel`): the early decoder passes a frame on at its
  end, but more frames of the same transmission may follow. Not before the ISS's first `ARQ_SESSION_OPEN`,
  which follows the channel gate (`channel_gate`) at once (`skip_next_clear_channel_wait`, set by
  `ARQRawCommand`, `SendMessageCommand` and `P2PConnection.transmit_arq`); a retry of the open, before the IRS
  has answered, goes through the channel gate again (`ARQSessionISS.open_retry_clear`), and FreeDATA traffic
  that does not end there fails the session instead of being sent over;
* the IRS waits `FSK_TIMEOUT_FACTOR` (4) times its `TIMEOUT_CONNECT` / `TIMEOUT_DATA` on FSK, since one ISS
  attempt there takes about 43 s; a session that failed in the meantime takes up an `ARQ_SESSION_INFO` again
  (`FAILED` -> `send_info_ack`). The schedule manager's 90 s limit, after which it sets a quiet IRS session
  to `RESUME`, is also four times longer for FSK sessions.

When the ISS's wait runs out while the `SignalDetector` shows the other station still transmitting, the ISS
waits on for the end of that transmission and its decoding, at most three FSK frame lengths
(`wait_for_answer_on_air`): the IRS's FSK answer to an OFDM burst comes later than an OFDM answer would. See
[fading-channels.md](fading-channels.md), section 8, "Detecting frames codec2 does not see".

With the FSK modes on, the demodulator decodes `data_fsk4_50` at all times (unless `EXP.enable_vhf`); it costs less CPU than
`datac4`. A session that cannot reach the other station at all now takes longer to fail: two `signalling`
attempts (2.2 s of airtime + 4.5 s each) and four FSK attempts (2 x 5.44 s of airtime + 4.5 + 5 x 5.44 s
each), about 184 s instead of about 34 s.

P2P connections ([p2p_connection.py](../p2p_connection.py)) fall back the same way for their own frames:
after `RETRIES_BEFORE_FSK` (2) unanswered attempts of a frame that fits an FSK frame (then at least
`RETRIES_FSK`, 3, attempts in FSK), and when a frame arrives in FSK. On FSK, data up to `FSK_PAYLOAD_SIZE` (26)
bytes goes in one FSK payload frame, larger data in an ARQ session that starts on FSK.

---

### 4.2 Higher code rates

Levels 5 to 7 send the waveforms of `data_ofdm_250`, `data_ofdm_500` and `data_ofdm_1700` with an LDPC code of
a higher rate (`codec2.create_high_rate_config`). The libcodec2 that FreeDATA ships has no long code of a high
rate, so:

| Level | Mode | LDPC code | Code rate | Bytes per frame | Payload bps | Fallback level |
|---:|---|---|---:|---:|---:|---|
| 5 | `data_ofdm_250_hr` | `HRAa_1536_512`, shortened | 0.65 | 120 (`datac4`: 56) | 186 | 1 (`datac4`) |
| 6 | `data_ofdm_500_hr` | `HRAa_1536_512`, shortened | 0.74 | 185 (`data_ofdm_500`: 121) | 420 | 2 (`data_ofdm_500`) |
| 7 | `data_ofdm_1700_hr` | `H_16200_9720` over 75 modem frames | 0.6 | 1211 (`datac1`: 510) | 1174 | 3 (`datac1`) |

Measured offline with `tools/channel_sim.py` (20 frames per cell; 3 kHz SNR at which all frames decoded,
AWGN / mid-latitude disturbed): `data_ofdm_250_hr` -3 / 6 dB against `datac4` -5 / -3 dB;
`data_ofdm_500_hr` -1 / 9 dB against `data_ofdm_500` -3 / 3 dB; `data_ofdm_1700_hr` 2 / 10 dB, the same as
`datac1`. `min_snr` followed: 2, 5 and 6 dB (now 2, 7 and 6, 4.3). With the bandwidth they need, levels 2 and 3 are faster than 5
and 6, so 5 is chosen only when the bandwidth is limited to 250 Hz, 6 only at 500 Hz (or when the slots of
`datac1` are busy), and 7 below the `min_snr` of `data_ofdm_2438` or when it cannot be used.
`data_ofdm_2438` has no high-rate level: a 2048-bit code fits only 6 of its modem frames, and the preamble of
each short frame costs more than the code rate gains.

**Unique words.** A high-rate mode and its fallback have the same preamble and carriers. Each high-rate mode
has a unique word of its own (`codec2.high_rate_uw`, PRBS9), and `data_ofdm_1700_hr` a longer one (32 bits
instead of 16): with the sibling's unique word, the receiver of either mode synced on every frame of the
other and failed to decode it. Even so, about one frame in seven of a high-rate mode still makes its
sibling's receiver sync and fail. `ARQSessionIRS.take_decode_failures()` therefore leaves out the failures of
the sibling of the mode the last burst came in (`last_burst_level`, `get_sibling_levels`).

**Negotiation.** `ARQ_SESSION_OPEN` has no room left, so an ISS with `MODEM.enable_high_rate` on sets bit 15
(`HIGH_RATE_FLAG`, `0x8000`) of its `maximum_bandwidth` field. The IRS masks it off and sets `high_rate` when
the flag is there and its own `MODEM.enable_high_rate` is on. Only the IRS chooses levels, so an ISS without
them never gets one. An IRS without them reads the flagged field as a bandwidth above its own and uses its
own, as for any larger ISS bandwidth; before, an ISS with `maximum_bandwidth = 0` made such an IRS use the
whole table whatever its own setting. The protocol version stays 2.

**Fallback**, to the same waveform at the lower code rate first:

- The ISS, after two lost bursts at a high-rate level, goes on at its fallback level (then, after two more,
  at datac4 and on to FSK as before).
- The IRS, at a high-rate level, steps to the fallback after `DECODE_FAILURES_TO_STEP_DOWN` frames that synced
  but did not decode, and also when a burst arrives at the fallback level of the high-rate level it asked
  for (the ISS has fallen back). It then leaves the high-rate levels out for `HIGH_RATE_HOLD` (5) answers,
  whatever the SNR says, and may choose them again after that.

`MODEM.enable_high_rate` ("Enable higher code rates" in the GUI) is on by default, also when it is added to
a config from before it existed (`CONFIG.setting_defaults`).

### 4.3 Measured `min_snr`

Users reported that `data_ofdm_500` was seldom used on the air. With the old values a session chose it only
for a reported SNR from 0 to below 3 dB, and frames that failed to decode stepped the session straight down
to datac4, past it. At its old `min_snr` of 3 dB, `datac1` decoded only 40-66 % of its frames on the
mid-latitude fading channels, so those step-downs were common.

`tools/speed_level_sweep.py` (2026-11-17) sends 30 frames per cell of each ARQ mode through
`tools/channel_sim.py`, as single bursts with 500 ms gaps, at whole-dB true SNRs, and records the share
decoded and the SNR the receiver reported for them (`freedv_get_modem_stats` plus `snr_correction_db`, as
`Demodulator.calculate_snr`). True SNR (3 kHz) at which at least 90 % of the frames decoded:

| Mode | Payload bps | AWGN | `mid_moderate` | `mid_disturbed` | Reported there (fading) | `min_snr` old → new |
|---|---:|---:|---:|---:|---:|---|
| `datac4` | 80 | -8 | -3 | -4 | about -3 | -10 (last resort) |
| `data_ofdm_250_hr` | 175 | -4 | 6 | 4 | about 3 | 2 |
| `data_ofdm_500` | 255 | -4 | 2 | 1 | about 1 | 0 → 1 |
| `data_ofdm_500_hr` | 391 | -2 | 9 | 8 | about 7 | 5 → 7 |
| `datac1` | 927 | 2 | 5 | 5 | about 4 | 3 → 4 |
| `data_ofdm_1700_hr` | 1142 | 2 | 9 | 7 | about 6 (read in `datac1`) | 6 |
| `data_ofdm_2438` | 1797 | 4 | 9 | 8 | about 8 | 8.5 → 8 |

`min_snr` is compared with the reported SNR of the mode the session is in, which differs from the true SNR:
`datac1` and `data_ofdm_2438` read low at higher SNRs (`datac1` 5.9 dB at a true 9 dB on fading), the
narrow modes close to the true value. A session therefore climbs from `datac1` to `data_ofdm_1700_hr` at a
true SNR of about 9 dB, where that mode decodes 90 % on fading.

`data_ofdm_250_hr` is slower than `data_ofdm_500` and decodes worse on fading, so it stays a level only for a
250 Hz bandwidth limit. Reported SNRs within about 1 dB of a threshold can switch between two neighbouring
levels from answer to answer; the session moves only between those two.

```
python -I tools/speed_level_sweep.py sweep.json            # all ARQ modes, 5 to 10 minutes per mode
python -I tools/speed_level_sweep.py sweep.json --frames 10 --modes data_ofdm_500 datac1
```

## 5. Data integrity

| Layer | Mechanism | Where |
|---|---|---|
| Per modem frame | CRC16 from codec2 (`freedv_gen_crc16`), appended by the modulator | [modulator.py](../modulator.py) |
| Per session | CRC-32 (`helpers.get_crc_32`) of the **prepared** (possibly compressed) data, sent in `ARQ_SESSION_INFO.total_crc` | ISS `__init__`, IRS `final_crc_matches()` compares `total_crc` (hex) with the CRC-32 of `received_data` |
| Result signalling | `ARQ_BURST_ACK` with `FINAL` + `CHECKSUM` = success; `FINAL` without `CHECKSUM` = CRC failure | IRS `receive_data`, ISS `send_data` |
| Addressing | CRC-24 of `CALL-SSID` in `destination_crc`; `session_id` for all later frames | [frame_handler.py](../frame_handler.py) |

---

## 6. Data-type handlers (`ARQDataTypeHandler`)

[arq_data_type_handler.py](../arq_data_type_handler.py). The type byte travels in
`ARQ_SESSION_INFO.type`.

| `ARQ_SESSION_TYPES` | Value | `prepare` (ISS, before CRC) | `handle` (IRS, on success) | `failed` (ISS) | `transmitted` (ISS) |
|---|---:|---|---|---|---|
| `raw` | 0 | unchanged | returns data | no-op | returns data |
| `raw_lzma` | 10 | `lzma.compress` | `lzma.decompress`, returned only | no-op | decompress, returned only |
| `raw_gzip` | 11 | `gzip.compress` | `gzip.decompress`, returned only | no-op | decompress, returned only |
| `p2pmsg_zlib` | 20 | raw deflate (`zlib.compressobj(level=6, wbits=-MAX_WBITS, Z_FILTERED)`, no header) | inflate, then `message_p2p.message_received(ctx, data, stats)` (stores the message in the DB) | inflate, then `message_failed` | inflate, then `message_transmitted` |
| `p2pmsg_zlib_aesgcm` | 21 | as `p2pmsg_zlib`, then AES-256-GCM with the destination's key (`KeyMissingError` without a key), see [encryption.md](encryption.md) | decrypt with the key of `dxcall`, inflate, `message_received(..., encrypted=True)`; without a fitting key the payload is stored in `pending_encrypted_message` | decrypt own payload, inflate, then `message_failed` | decrypt own payload, inflate, then `message_transmitted(..., encrypted=True)` |
| `p2p_connection` | 30 | raw deflate (as above) | inflate, then `received_arq(data)` on the owning P2P connection | `failed_arq()` on the owning P2P connection | `transmitted_arq(data)` on the owning P2P connection |

Entry points:

* `prepare(data, session_type, dxcall=None)` returns `(prepared_bytes, session_type.value)`; `dxcall` selects
  the encryption key. It is called by
  `ARQRawCommand`, `SendMessageCommand` and `P2PConnection.transmit_arq`.
* `dispatch(type_byte, data, stats, session_id=None, dxcall=None)` is called from `ARQSession.on_frame_received` when
  the IRS returns data. `failed(...)` and `transmitted(...)` are called from the ISS terminal handlers.
  All three call `state_manager.setARQ(False)` first. Unknown types are logged as warnings.
* All three pass the ARQ session id through `call_handler()`. Only `p2p_connection` handlers receive it
  (as `session_id=`), and only `p2pmsg_zlib_aesgcm` handlers receive `dxcall`. The ARQ session id equals the id of the owning P2P connection, so
  `get_p2p_connection_sessions(session_id)` returns just that connection. If the id is not registered,
  or is `None`, a warning is logged and no connection is notified.

For `raw*` types, the decompressed result of `handle_*` is returned to `on_frame_received` and discarded.
The IRS's `arq_session_finished` event carries `received_data`, which is the bytes as received (still
compressed for `raw_lzma`/`raw_gzip`).

Decompression goes through [limits.py](../limits.py): data that is invalid or expands beyond
`MAX_DECOMPRESSED_BYTES` (32 MiB) raises `DecompressionError`; `dispatch()` logs it and drops the received
data.

---

## 7. P2P connection

[p2p_connection.py](../p2p_connection.py), class `P2PConnection`, states `States`.

### 7.1 Parameters

| Attribute | Value |
|---|---|
| `RETRIES_CONNECT` / `TIMEOUT_CONNECT` | 3 / 5 s (CONNECT, DISCONNECT) |
| `RETRIES_DATA` / `TIMEOUT_DATA` | 5 / 5 s (PAYLOAD) |
| `TIMEOUT_HEARTBEAT` | 10 s, 10 retries |
| `ENTIRE_CONNECTION_TIMEOUT` | 180 s |
| `bandwidth` | fixed 2300 (reported in `CONNECTED`) |
| `session_id` | random 1-255 not in `p2p_connection_sessions` and never `35` (`ARQSession.RESERVED_SESSION_IDS`: the ARQ session inside the connection takes this id); the IRS side overwrites it with the received id |

The constructor calls `rf_modem.demodulator.set_decode_mode(is_p2p_connection=True)` and starts a
background worker thread.

Retry behaviour: `transmit_wait_and_retry` sets `transmission_in_progress = True` and resets it when a
frame is received. When retries are exhausted it resets `transmission_in_progress = False` and logs a
warning. If the state is `DISCONNECTING`, it calls `received_disconnect_ack(None)` (the connection is
treated as closed, `DISCONNECTED`). If the state is not `DISCONNECTED`, `ABORTED`, `FAILED` or
`ARQ_SESSION`, it calls `session_failed()`, which sets `FAILED` and sends `DISCONNECTED` on the command
socket. Responses from the passive side
(`CONNECT_ACK`, `PAYLOAD_ACK`, `HEARTBEAT_ACK`, `DISCONNECT_ACK`) are sent once via `launch_twr_irs` with
no wait.

A retry loop stops before each attempt, and when its retries run out, if `stop_retrying(generation)`
gives a reason: the connection is closed (`CLOSED_STATES`: `DISCONNECTED`, `ABORTED`, `FAILED`), or a
newer frame has taken over (each `launch_twr` starts a new `twr_generation`, as in the ISS). Only the
newest loop resets `transmission_in_progress`. Before this, a heartbeat sent just before `DISCONNECT`
went on retrying, in FSK, every ~32 s after the connection had closed, through a modem stop and start,
until the server was restarted (on-air test P4, 2026-11-12). `received_disconnect` and
`received_disconnect_ack` send `DISCONNECTED` on the command socket only on the way into `DISCONNECTED`;
a repeated `DISCONNECT` is still answered with a `DISCONNECT_ACK`.

### 7.2 Worker loop (every 100 ms, both sides)

| Condition | Action |
|---|---|
| state `DISCONNECTED` | worker exits (before, the thread ran for the rest of the server's life) |
| No frame for 180 s and state not in `DISCONNECTING, DISCONNECTED, ARQ_SESSION, FAILED, PAYLOAD_TRANSMISSION` | `disconnect()`, worker exits |
| `is_ISS`, state `CONNECTED`/`PAYLOAD_SENT`, > 5 s since last data, not `transmission_in_progress` | `transmit_heartbeat(has_data = tx queue not empty)`. Skipped if a codec2 signal is being received |
| state `CONNECTED`/`PAYLOAD_SENT` and `is_Master` | wait 0.5 s, `process_data_queue()` |
| every 60 s | `IAMALIVE` on the command socket |

`process_data_queue()`: if the TX queue is empty, `is_Master = False`. Otherwise: send `BUFFER <bytes>` to
the command socket, pop one item, and raw-deflate it (`zlib`, `wbits=-MAX_WBITS`). Then by compressed
length:

| Compressed size | Transport | State |
|---|---|---|
| <= 11 bytes | `P2P_CONNECTION_PAYLOAD` in `signalling` | `PAYLOAD_TRANSMISSION` |
| 12-32 bytes | `P2P_CONNECTION_PAYLOAD` in `datac4` | `PAYLOAD_TRANSMISSION` |
| > 32 bytes | `transmit_arq(raw_data)`: goes through the channel gate with the CQ reply's holdoff and max wait (`cq_reply_holdoff`, `cq_reply_max_wait`; the other station just handed over); if FreeDATA traffic goes on, puts the data back at the front of the queue and returns to `CONNECTED`. Then prepares as `p2p_connection`, creates `ARQSessionISS` with `id = p2p session_id` to the peer, links it and starts it | `ARQ_SESSION` |

The payload frame has a random `sequence_id` (0-255) and `HAS_DATA` set if more items are queued. The
receiver inflates `data` as is, without stripping the `0x00` frame padding. The raw-deflate decompressor
ignores trailing bytes after the end of the stream.

### 7.3 Transitions

| State | Frame / call | Action | Next state |
|---|---|---|---|
| `NEW` | `connect()` (via `P2PConnectionCommand`) | `is_ISS = True`; tx `CONNECT(destination, origin, id)`, 5 s x 3 | `CONNECTING` |
| `NEW` | `CONNECT` | `connected_irs`: register, set the socket command handler's `session` (if a command client exists), store origin/destination from the frame, socket `CONNECTED`, tx `CONNECT_ACK` | `CONNECTED` (`is_ISS = False`, `is_Master = False`) |
| `NEW` | `HEARTBEAT` | `received_heartbeat` (ignored if `is_ISS`) calls `connected_irs(frame)`. Heartbeat frames carry no callsigns, so origin/destination are kept. Then normal heartbeat handling | `CONNECTED` or `ARQ_SESSION` |
| `CONNECTING` | `CONNECT_ACK` | `connected_iss`: socket `CONNECTED origin destination 2300` | `CONNECTED` (`is_ISS`, `is_Master`) |
| `CONNECTED` | `CONNECT` / `CONNECT_ACK` | `connected_irs` / `connected_iss` again | `CONNECTED` |
| `CONNECTED`, `AWAITING_DATA` | `PAYLOAD` | `received_data`: tx `PAYLOAD_ACK(id, 0)`, inflate, send to the data socket | `AWAITING_DATA` if `HAS_DATA`, else `CONNECTED` |
| `PAYLOAD_TRANSMISSION`, `PAYLOAD_SENT`, `ARQ_SESSION` | `PAYLOAD_ACK` | `transmitted_data`: socket `BUFFER <n>` | `CONNECTED` if the queue is empty, else `PAYLOAD_SENT` |
| `CONNECTED`, `PAYLOAD_*`, `AWAITING_DATA`, `FAILED` | `HEARTBEAT` | `received_heartbeat` (ignored if `is_ISS`): `is_Master = not peer HAS_DATA and own queue not empty`; `ANNOUNCE_ARQ` -> `ARQ_SESSION`; tx `HEARTBEAT_ACK(HAS_DATA = own queue)` | unchanged or `ARQ_SESSION` |
| `CONNECTED`, `PAYLOAD_*`, `AWAITING_DATA`, `ARQ_SESSION` | `HEARTBEAT_ACK` | peer has data and we do not -> `is_Master = False`, `AWAITING_DATA`; otherwise `is_Master = True`, `CONNECTED`; `ANNOUNCE_ARQ` -> `ARQ_SESSION` | as described |
| `ARQ_SESSION` | data-type callback `transmitted_arq` / `received_arq` / `failed_arq` (only on the connection whose id equals the ARQ session id) | delete ARQ ISS/IRS sessions with this id; `received_arq` forwards data to the data socket; `transmitted_arq` sets `is_Master = True` | `CONNECTED` |
| not `DISCONNECTING`/`DISCONNECTED`/`ARQ_SESSION` | `disconnect()` | abort a linked ARQ session, tx `DISCONNECT`, 5 s x 3 | `DISCONNECTING` |
| most states | `DISCONNECT` | `received_disconnect`: abort ARQ, socket `DISCONNECTED`, tx `DISCONNECT_ACK` | `DISCONNECTED` |
| `DISCONNECTING`, `DISCONNECTED`, `ABORTED`, `FAILED` | `DISCONNECT_ACK` | socket `DISCONNECTED` | `DISCONNECTED` |
| `DISCONNECTING` | retries of `DISCONNECT` exhausted | `received_disconnect_ack(None)` | `DISCONNECTED` |
| not `DISCONNECTED`/`ABORTED`/`FAILED`/`ARQ_SESSION`/`DISCONNECTING` | retries exhausted (CONNECT, PAYLOAD, HEARTBEAT) | `session_failed()`: socket `DISCONNECTED` | `FAILED` |
| any | `abort_connection()` (socket `ABORT`) | abort ARQ, no frame | `DISCONNECTED` |

`ANNOUNCE_ARQ` is never set by any sender (`flag_announce_arq` is always `False`). The states
`CONNECT_SENT`, `CONNECT_ACK_SENT` and `ABORTED` are never entered. `FAILED` is set by `session_failed()`
when retries are exhausted.

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> CONNECTING: connect() / tx CONNECT
    CONNECTING --> CONNECTED: CONNECT_ACK (ISS, master)
    NEW --> CONNECTED: CONNECT / tx CONNECT_ACK (IRS)
    CONNECTED --> PAYLOAD_TRANSMISSION: master, queued item <= 32 B / tx PAYLOAD
    CONNECTED --> ARQ_SESSION: master, queued item > 32 B / start ARQ ISS
    PAYLOAD_SENT --> PAYLOAD_TRANSMISSION: next item
    PAYLOAD_SENT --> ARQ_SESSION: next item > 32 B
    PAYLOAD_TRANSMISSION --> CONNECTED: PAYLOAD_ACK, queue empty
    PAYLOAD_TRANSMISSION --> PAYLOAD_SENT: PAYLOAD_ACK, queue not empty
    CONNECTED --> AWAITING_DATA: PAYLOAD[HAS_DATA] or HEARTBEAT_ACK[HAS_DATA]
    AWAITING_DATA --> CONNECTED: PAYLOAD without HAS_DATA
    ARQ_SESSION --> CONNECTED: ARQ transmitted / received / failed
    CONNECTED --> DISCONNECTING: disconnect() / tx DISCONNECT
    DISCONNECTING --> DISCONNECTED: DISCONNECT_ACK
    CONNECTED --> DISCONNECTED: DISCONNECT / tx DISCONNECT_ACK
    AWAITING_DATA --> DISCONNECTED: DISCONNECT
    PAYLOAD_TRANSMISSION --> DISCONNECTED: DISCONNECT
    ARQ_SESSION --> DISCONNECTED: DISCONNECT
    CONNECTED --> DISCONNECTED: abort_connection()
    DISCONNECTING --> DISCONNECTED: retries exhausted
    CONNECTING --> FAILED: retries exhausted
    CONNECTED --> FAILED: retries exhausted
    PAYLOAD_TRANSMISSION --> FAILED: retries exhausted
    DISCONNECTED --> [*]
```

Notes from the code:

* On the IRS side, `connected_irs` sets `self.origin = frame["origin"]` (the caller) and
  `self.destination = frame["destination"]` (us), then builds
  `CONNECT_ACK(destination_crc=CRC(self.destination), origin=self.origin)`. The ACK's `origin` field
  therefore carries the initiator's callsign. Receivers only use `session_id` for `CONNECT_ACK`.
* `connected_irs` and `connected_iss` only touch the socket command handler if
  `ctx.socket_interface_manager` exists and its command server has a `command_handler` (a command client
  has connected). Other paths, such as `process_data_queue` and `received_disconnect_ack`, still
  dereference the socket interface without that check.
* `transmit_frame(frame, mode)` takes the mode from its caller; P2P connections have no speed levels.
* The frame handler discards a `CONNECT` while a connection with another station is active (not `NEW`,
  `DISCONNECTED`, `ABORTED` or `FAILED`), and drops another station's closed connection that holds the same
  id. `register_p2p_connection_session` removes connections that have been closed and quiet for
  `CLOSED_KEEP_SECONDS` (500 s).

---

## 8. TCP socket interface

[socket_interface.py](../socket_interface.py),
[socket_interface_commands.py](../socket_interface_commands.py),
[socket_interface_data.py](../socket_interface_data.py). The files are marked "WORK IN PROGRESS". The
command names and responses (`MYCALL`, `BW`, `PUBLIC`, `CWID`, `LISTEN`, `COMPRESSION`, `WINLINK SESSION`,
`IAMALIVE`, `BUFFER`, `REGISTERED`, `CONNECTED`) match a VARA-style TNC text protocol, but the code does
not name a reference protocol. Only the subset listed below is implemented.

### 8.1 Servers

| Item | Value |
|---|---|
| Enabled by | `SOCKET_INTERFACE.enable` ([service_manager.py](../service_manager.py) calls `SocketInterfaceHandler(ctx).start_servers()`) |
| Bind address | `SOCKET_INTERFACE.host` |
| Command port | `SOCKET_INTERFACE.cmd_port` (`0` -> 8300) |
| Data port | `SOCKET_INTERFACE.data_port` (`0` -> 8301) |
| Server class | `CustomThreadedTCPServer` (`ThreadingMixIn` + `TCPServer`, address/port reuse). Each server runs in a daemon thread |
| HTTP requests | A connection that sends an HTTP request line is closed (the ports have no login, and a web page in this computer's browser could reach them): any line on the command port, the first chunk on the data port |
| Handler registration | Each new command connection replaces `command_server.command_handler`. Each new data connection replaces `data_server.data_handler`, so only the most recent client of each port receives server-initiated messages |

`config.ini.example` ships `cmd_port = 9000`, `data_port = 9001`.

### 8.2 Command port

Input is UTF-8 text with lines terminated by **CR** (`\r`) (`TextIOWrapper(newline="\r")`). A line is
matched by `startswith()` against the commands below, in table order. The rest of the line is
whitespace-split into arguments. Unmatched lines get `WRONG \r`. Every response is terminated by `\r`.

| Command | Arguments | Behaviour | Responses |
|---|---|---|---|
| `CONNECT` | `<origin> <destination>` | `P2PConnectionCommand(ctx, {origin, destination}).run()`. The session is stored in the handler, and `connecting_callsign = origin` | `OK`, `REGISTERED <origin>`, `UNENCRYPTED LINK` (sent whether or not the session was created). `ERR: [args]` on exception |
| `DISCONNECT` | - | `session.disconnect()` | `OK` |
| `MYCALL` | `<call> [<call> ...]` | stores the list as `socket_interface_callsigns`. These callsigns are accepted as `P2P_CONNECTION_CONNECT` destinations, and as `ARQ_SESSION_OPEN` destinations for the ARQ session inside a P2P connection (see [protocol-frames.md](protocol-frames.md#4-base-framehandler-lifecycle)) | `OK`, `UNENCRYPTED LINK`, `ENCRYPTION DISABLED` |
| `BW` | `<int>` | stores `socket_interface_bandwidth`. The value is not used anywhere else | `OK` |
| `ABORT` | - | `session.abort_connection()` | `OK`, (`ERR: <e>` on exception), `DISCONNECTED` |
| `PUBLIC` | ignored | none | `OK` |
| `CWID` | ignored | none | `OK` |
| `LISTEN` | ignored | none | `OK` |
| `COMPRESSION` | ignored | none (own compression is always used) | `OK` |
| `WINLINK SESSION` | ignored | none | `OK` |
| `VERSION` | - | none | `VERSION FREEDATA` |

Server-initiated messages (methods of `SocketCommandHandler`):

| Message | Sent by |
|---|---|
| `UNENCRYPTED LINK`, `LINK REGISTERED`, `CONNECTED <origin> <destination> <bandwidth>` | `socket_respond_connected`, from `P2PConnection.connected_iss` / `connected_irs` |
| `DISCONNECTED` | `socket_respond_disconnected`, from P2P disconnect / disconnect-ack / `session_failed` (retry exhaustion) |
| `BUFFER <bytes>` | `socket_respond_buffer_size`, from `process_data_queue` and `transmitted_data` |
| `IAMALIVE` | `socket_respond_iamalive`, P2P worker every 60 s |
| `PTT ON` / `PTT OFF` | `socket_respond_ptt`, from `RadioManager.set_ptt` ([radio_manager.py](../radio_manager.py)) via `ctx.socket_interface_manager` when the socket interface is enabled |

### 8.3 Data port

* Inbound: `select` with a 1 s timeout, then `recv(1024)`. The binary data is used unmodified (nothing is
  stripped). A zero-length result closes the handler. `get_target_sessions()` decides where each chunk
  goes: to the `p2p_data_tx_queue` of the command socket's active session
  (`command_server.command_handler.session`, set on `CONNECT` or when being connected) if that session is
  still registered in `p2p_connection_sessions`. Otherwise it goes to the only registered P2P connection,
  if there is just one. With several and none active, it is not known which one the chunk is for: it is
  dropped with a warning (it used to go to all of them).
* Outbound: `SocketDataHandler.send_data_to_client(data)` sends `data` unmodified (no terminator). It is
  used for P2P payload frames and for completed ARQ transfers of type `p2p_connection`.
* `p2p_data_rx_queue` exists but is unused (its reader is in a disabled string block).

---

## 9. NORM broadcast transmissions

[norm/](../norm/): [norm_transmission.py](../norm/norm_transmission.py) (base + enums + bit packing),
[norm_transmission_iss.py](../norm/norm_transmission_iss.py),
[norm_transmission_irs.py](../norm/norm_transmission_irs.py).

All NORM code returns early unless `EXP.enable_groupchat` is set. Frames are always sent with
`rf_modem.transmit(FREEDV_MODE.datac4, 1, 200, frame)`. Bursts carry a fixed 26-byte payload
(`MAX_PAYLOAD_SIZE`), and `burst_info` uses 4-bit fields, so a broadcast has at most 15 bursts
(`command_norm.Norm` truncates input to 390 bytes). The frame layouts are in
[protocol-frames.md](protocol-frames.md#234-norm-frames).

### 9.1 Identification

* `checksum` = CRC-24 of the full payload (3 bytes on air, hex in the DB).
* Broadcast id = `blake2b(f"{timestamp}:{domain}:{checksum_hex}", digest_size=5).hexdigest()`, which is 10
  hex characters. The ISS computes it in `add_to_database`, and the IRS computes it for every received burst
  from the frame fields. It is sent as ASCII in `NORM_NACK.id`.

### 9.2 ISS (`NormTransmissionISS`)

States `NORM_ISS_State` (`NEW, TRANSMITTING, ENDED, FAILED, ABORTING, ABORTED`) exist, but only `NEW` is
ever set.

| Method | Behaviour |
|---|---|
| `prepare_and_transmit_data(origin, domain, gridsquare, data, priority, message_type)` | Called from `command_norm.Norm` in a thread: `create_data()`, `add_to_database()`, `transmit_bursts()` |
| `create_data()` | Splits into 26-byte chunks. One `NORM_DATA` per chunk with `burst_info = (n << 4) / total`, `flag = encode_flags(type, priority, is_last)`, `payload_size = len(full data)`, the same timestamp and checksum |
| `add_to_database()` | Stores each burst via `DatabaseManagerBroadcasts.process_broadcast_message(direction="transmit", status="assembling", nexttransmission_at=now+1h, expires_at=now+1d, ...)` |
| `transmit_bursts(bursts)` | `wait_for_channel()` first: waits up to `SESSION_WAIT` (300 s) for a running ARQ session or P2P connection to end, then a random delay (0-5 s, or 0-15 s when it waited for a session, since both of the session's stations release their held broadcasts at the same moment), then for `channel_busy_event` (no codec2 traffic and nothing seen by the FFT traffic check), listening 0.5 s more before keying up (`wait_for_free_channel`). A busy channel is waited for up to `BUSY_WAIT` (5 s), or up to `BUSY_WAIT_FREEDATA` (90 s, a 15-burst broadcast) while another FreeDATA station is heard (codec2 traffic within the last 3 s); then it sends anyway. Sends each burst; stops before the next one on Stop or when a session starts. Logs each as `burst n/total` or, after `create_repair`, `repair burst n/total`. Returns `True` when all were sent. Without a modem (`ctx.rf_modem` is `None`, stopped or restarting) it sends nothing and returns `False`; the NACK sender does the same |
| `create_repair(db_msg, burst_numbers)` | Rebuilds the requested bursts from the stored `payload_data["final"]` as `NORM_REPAIR` frames. Raises on missing fields or out-of-range numbers |
| `retransmit_data(msg)` | Rebuilds and resends all `NORM_DATA` bursts of a stored message. Used by the API (`api/freedata.py`) and by `ScheduleManager.check_queued_messages` (every 20 s) |

### 9.3 IRS (`NormTransmissionIRS`)

Instantiated by `NORMFrameHandler` for every `NORM_DATA` and `NORM_REPAIR` frame (no addressing check):

1. Decode `flag` -> `is_last, msg_type, priority`, and `burst_info` -> `burst_number, total_bursts`.
2. Trim the payload: to 26 bytes if `total_bursts == 1`. For the last burst, to
   `26 - (total_bursts*26 - payload_size)` bytes.
3. Compute the broadcast id and store the burst with
   `DatabaseManagerBroadcasts.process_broadcast_message(direction="receive", status="assembling", expires_at=now+1d, ...)`.
   Reassembly happens in the DB layer, which ignores bursts that would change a broadcast this station sent
   itself or one already complete (`final` present).

`NormTransmissionIRS.__init__` does not call the base constructor, so it has no `frame_factory` or `state`.

### 9.4 Repair loop (NACK / REPAIR)

```mermaid
sequenceDiagram
    participant S as Sender (ISS)
    participant R as Receiver (IRS)
    S->>R: NORM_DATA bursts 1..N (datac4)
    Note over R: bursts stored per id
    Note over R: ScheduleManager.check_missing_broadcast_bursts (every 20 s):<br/>receive-direction, incomplete, older than 1 min, not expired, next-transmission time reached
    R->>S: NORM_NACK(origin=own call, id, missing burst numbers <= 8)
    Note over S: NORMFrameHandler: broadcast found by id, direction "transmit", attempts < MAX_ATTEMPTS (20)<br/>increment_attempts, create_repair
    S->>R: NORM_REPAIR bursts
```

* The NACK is sent by `NormTransmission(ctx).create_and_transmit_nack_burst(myfullcall, id, missing)`
  after `increment_attempts_and_update_next_transmission(id)`. It goes through the same
  `wait_for_channel()` as the bursts (random 0-5 s delay, then a free channel: up to 5 s, or 90 s while another FreeDATA station is heard), so
  several receivers missing the same burst do not all answer at once; it is not sent while a session
  runs. The scheduler skips both broadcast jobs while `state_manager.is_in_session()`.
* The NACK handler (`NORMFrameHandler.answer_nack`) sends the repair from its own thread, so the
  wait for a clear channel does not hold up the receive worker.
* The NACK handler answers a NACK only if its id is in the local broadcast DB with
  `direction == "transmit"` (a broadcast this station sent itself), while its attempts are under
  `DatabaseManagerBroadcasts.MAX_ATTEMPTS` (20), the limit scheduled resends use too. NACKs for
  broadcasts that were only received are logged and ignored. The NACK's sender or addressing is not
  checked.
* `NormTransmission.on_frame_received` references `STATE_TRANSITION`, `event_frame_received` and
  `arq_data_type_handler`, none of which exist on NORM classes. It is never called.

---

## 10. Known issues

None currently known. Fixed: P2P connection data without a session id used to reach every P2P
connection (see section 6), and the ARQ session inside a P2P connection was ignored when the
connection was made to a `MYCALL` callsign other than the station callsign (see section 8).
