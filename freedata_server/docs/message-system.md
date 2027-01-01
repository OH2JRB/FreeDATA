# Message System

The message system stores and moves FreeDATA peer-to-peer (P2P) chat messages, their attachments, received beacons, known stations and group broadcast messages. It is a set of SQLAlchemy models plus one manager class per table, all derived from a common `DatabaseManager`.

| File | Contents |
|---|---|
| [message_system_db_model.py](../message_system_db_model.py) | SQLAlchemy declarative models |
| [message_system_db_manager.py](../message_system_db_manager.py) | `DatabaseManager` base class: engine, sessions, versioning, repair |
| [message_system_db_messages.py](../message_system_db_messages.py) | `DatabaseManagerMessages`: P2P message CRUD, queueing, ADIF export |
| [message_system_db_attachments.py](../message_system_db_attachments.py) | `DatabaseManagerAttachments`: deduplicated attachment storage |
| [message_system_db_beacon.py](../message_system_db_beacon.py) | `DatabaseManagerBeacon`: received beacons |
| [message_system_db_broadcasts.py](../message_system_db_broadcasts.py) | `DatabaseManagerBroadcasts`: burst-based group broadcast messages |
| [message_system_db_station.py](../message_system_db_station.py) | `DatabaseManagerStations`: station info/location, per-station encryption switch |
| [message_system_db_encryption.py](../message_system_db_encryption.py) | `DatabaseManagerEncryption`: received messages waiting for a key ([encryption.md](encryption.md)) |
| [message_p2p.py](../message_p2p.py) | `MessageP2P` wire object and ARQ callbacks (`message_received`, `message_transmitted`, `message_failed`) |
| [command_message_send.py](../command_message_send.py) | `SendMessageCommand`: queues a message and starts an ARQ transfer |

---

## 1. Database

### Engine and location

- Backend: **SQLite** via SQLAlchemy `create_engine(..., echo=False)` ([message_system_db_manager.py](../message_system_db_manager.py)).
- Path resolution (`DatabaseManager.get_database_path()`, which `get_database()` turns into a URL):
  1. If the environment variable `FREEDATA_DATABASE` is set, its value is the file path.
  2. Otherwise `DEFAULT_APP_DIR/freedata-messages.db` (`DEFAULT_APP_DIR` comes from [constants.py](../constants.py)).
  
  The parent directory is created with `os.makedirs(..., exist_ok=True)`; the returned URL is `"sqlite:///" + path`.
- All managers share **one engine per database URL** (`get_engine()`, which also runs `Base.metadata.create_all(engine)` the first time); each manager instance has its own sessionmaker. Managers are instantiated frequently (often per call, e.g. `DatabaseManagerMessages(ctx).update_message(...)`), and composite managers create nested managers (`DatabaseManagerMessages` creates a `DatabaseManagerAttachments` and a `DatabaseManagerStations`).

### Session handling and thread safety

- `get_thread_scoped_session()` stores a `scoped_session(self.session_factory)` on a `threading.local()` object of the manager instance and returns it. `scoped_session` itself is thread-local, so each thread gets its own `Session`.
- Public methods follow the pattern: obtain session -> query/modify -> `commit()` (or `rollback()` on exception) -> `session.remove()` in `finally`.
- Helpers that accept an optional `session` argument (`get_or_create_station`, `increment_message_attempts`) only commit/remove when they created the session themselves (`own_session`). Callers such as `add_message` pass their session so the station/attachment rows share the message transaction.
- `DatabaseManagerBeacon.add_beacon`, `get_all_beacons` and `beacon_cleanup_older_than_days` always call `session.remove()` in `finally`.
- No explicit SQLite pragmas (WAL, busy timeout, `check_same_thread`) are configured.

### Startup sequence

Called from `AppContext.startup()` in [context.py](../context.py):

```python
db = DatabaseManager(self)
db.check_database_version()
db.initialize_default_values()
db.database_repair_and_cleanup()
DatabaseManagerAttachments(self).clean_orphaned_attachments()
```

### Schema versioning / migration

- The `config` table holds one row with `db_variable = "database_version"`; `db_version` is a string.
- Expected version: `MESSAGE_SYSTEM_DATABASE_VERSION = 2` ([constants.py](../constants.py)). Version 2 added the encryption columns, the `pending_encrypted_message` table and the `key_required` status, see [encryption.md](encryption.md#database-schema-version-2).
- `check_database_version()`:
  - No row -> inserts version `"0"`.
  - `current < expected` -> `update_database_schema()` then stores the expected version.
  - `current > expected` -> warning only ("Manual intervention might be required").
  - Then, whatever the version, `update_indexes_schema()` creates every model index an existing table lacks
    (`create_all()` only creates indexes together with a new table).
- `update_database_schema()` = `update_tables_schema()` + `update_columns_schema()`:
  - **Tables**: creates any table in `Base.metadata` missing from the DB (`inspect(engine).get_table_names()`).
  - **Columns**: for each existing table, every model column absent in the DB is added with `ALTER TABLE <t> ADD COLUMN <name> <type> [NOT NULL] [DEFAULT ...]`, executed inside `engine.begin()` (committed on success). A `DEFAULT` clause is only rendered for static scalar defaults; callable (e.g. lambda) and SQL-expression defaults are skipped.
  - Additive only: no column drops, renames or type changes.

### Default values

`initialize_default_values()` inserts any missing rows in `status`:
`transmitting`, `transmitted`, `received`, `failed`, `failed_checksum`, `aborted`, `queued`, `receiving`, `assembling`, `key_required`.

Additional statuses are created on demand by `get_or_create_status()`: the broadcast manager uses `expired` and `max_attempts_reached`.

### Repair and cleanup

`database_repair_and_cleanup()`:

1. Requires the `failed` status (raises `ValueError` -> logged otherwise).
2. Every `P2PMessage` with status `transmitting` is set to `failed` (recovers from a server interrupted mid-transmission).
3. `VACUUM`, `REINDEX`, `PRAGMA integrity_check` (logs pass/fail).

`DatabaseManagerAttachments.clean_orphaned_attachments()` deletes attachments with no `message_attachment` link (see section 5).

`DatabaseManagerBeacon.beacon_cleanup_older_than_days(days)` is run by the scheduler every 600 s with `days=2` ([schedule_manager.py](../schedule_manager.py)).

---

## 2. Data model

### ER diagram

```mermaid
erDiagram
    station ||--o{ beacon : "callsign"
    station ||--o{ p2p_message : "origin_callsign"
    station ||--o{ p2p_message : "destination_callsign"
    station |o--o{ p2p_message : "via_callsign"
    station ||--o{ broadcast_messages : "origin"
    status |o--o{ p2p_message : "status_id"
    status |o--o{ broadcast_messages : "status_id"
    p2p_message ||--o{ message_attachment : "message_id"
    attachment ||--o{ message_attachment : "attachment_id"

    config {
        String db_variable PK
        String db_version
    }
    station {
        String callsign PK
        String checksum
        JSON location
        JSON info
        Boolean encryption_enabled
    }
    beacon {
        Integer id PK
        DateTime timestamp
        Integer snr
        String callsign FK
    }
    status {
        Integer id PK
        String name UK
    }
    p2p_message {
        String id PK
        String origin_callsign FK
        String via_callsign FK
        String destination_callsign FK
        String body
        Integer attempt
        DateTime timestamp
        Integer status_id FK
        Integer priority
        String direction
        JSON statistics
        Boolean is_read
        Boolean encrypted
    }
    pending_encrypted_message {
        Integer id PK
        String callsign
        LargeBinary data
        JSON statistics
        Integer frequency
        DateTime received_at
    }
    attachment {
        Integer id PK
        String name
        String data_type
        String data
        String checksum_crc32
        String hash_sha512
    }
    message_attachment {
        String message_id PK,FK
        Integer attachment_id PK,FK
    }
    broadcast_messages {
        String id PK
        String origin FK
        Float timestamp
        JSON repairing_callsigns
        String domain
        String gridsquare
        Integer frequency
        Integer priority
        Boolean is_read
        String direction
        Integer payload_size
        JSON payload_data
        String msg_type
        Integer total_bursts
        String checksum
        Float received_at
        Float nexttransmission_at
        Float expires_at
        Integer status_id FK
        String error_reason
        Integer attempts
    }
```

### `config` (`Config`)

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `db_variable` | String | PK | Only `"database_version"` is used |
| `db_version` | String | | Integer stored as string |

### `station` (`Station`)

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `callsign` | String | PK | Full callsign incl. SSID, e.g. `XX1XXX-6` |
| `checksum` | String | nullable | `helpers.get_crc_24(callsign).hex()`, set on creation; used to resolve CRC-only frame origins (`get_callsign_by_checksum`) |
| `location` | JSON | nullable | Dict; manager code writes `{"gridsquare": ...}` |
| `info` | JSON | nullable | Free-form, set via `update_station_info` |
| `encryption_enabled` | Boolean | default False | Encrypt messages sent to this station |

Relationship: `beacons` -> `Beacon` (ordered by `Beacon.id`, back-populates `station`).

### `beacon` (`Beacon`)

| Column | Type | Constraints |
|---|---|---|
| `id` | Integer | PK |
| `timestamp` | DateTime | |
| `snr` | Integer | |
| `callsign` | String | FK -> `station.callsign` |

### `status` (`Status`)

| Column | Type | Constraints |
|---|---|---|
| `id` | Integer | PK |
| `name` | String | UNIQUE |

Backrefs: `p2p_messages`, `broadcast_messages`.

### `p2p_message` (`P2PMessage`)

| Column | Type | Constraints / default | Notes |
|---|---|---|---|
| `id` | String | PK | `"{origin}_{destination}_{iso8601 timestamp}"` (see section 4) |
| `origin_callsign` | String | FK -> `station.callsign` | |
| `via_callsign` | String | FK -> `station.callsign`, nullable | Never set by the managers in scope |
| `destination_callsign` | String | FK -> `station.callsign` | |
| `body` | String | nullable | |
| `attempt` | Integer | default 0 | Retry counter |
| `timestamp` | DateTime | | Parsed from the part of `id` after the last `_`; current UTC time if that fails |
| `status_id` | Integer | FK -> `status.id`, nullable | |
| `priority` | Integer | default 10 | |
| `direction` | String | | `"transmit"` or `"receive"` |
| `statistics` | JSON | nullable | ARQ session statistics; `frequency` merged in |
| `is_read` | Boolean | default True | Local UI read flag |
| `encrypted` | Boolean | default False | Sent or received encrypted |

Relationships: `message_attachments` -> `MessageAttachment` (`cascade="all, delete-orphan"`), `status` -> `Status`.

`to_dict(attachment_data=True)` returns `id, timestamp (ISO), attempt, origin, via, destination, direction, body, attachments[], status (name), priority, is_read, statistics, encrypted`. Without `attachment_data` the attachments carry their `size` instead of `data`.

### `attachment` (`Attachment`)

| Column | Type | Notes |
|---|---|---|
| `id` | Integer PK | |
| `name` | String | |
| `data_type` | String | Exposed as `type` in `to_dict()` |
| `data` | String | Base64 text (see section 5) |
| `checksum_crc32` | String | Taken from input, `""` if absent |
| `hash_sha512` | String | SHA-512 hex of the `data` string; used for deduplication |

### `message_attachment` (`MessageAttachment`)

Association table (many-to-many between messages and attachments).

| Column | Type | Constraints |
|---|---|---|
| `message_id` | String | PK, FK -> `p2p_message.id` `ON DELETE CASCADE` |
| `attachment_id` | Integer | PK, FK -> `attachment.id` `ON DELETE CASCADE` |

### `pending_encrypted_message` (`PendingEncryptedMessage`)

Received encrypted messages kept until the key is entered: `id` (PK), `callsign` (indexed), `data` (still encrypted), `statistics`, `frequency`, `received_at`.

### `broadcast_messages` (`BroadcastMessage`)

| Column | Type | Default | Notes |
|---|---|---|---|
| `id` | String PK | | |
| `origin` | String | | FK -> `station.callsign` |
| `timestamp` | Float | `datetime.now(timezone.utc).timestamp()` | POSIX timestamp |
| `repairing_callsigns` | JSON | nullable | |
| `domain` | String | | Group/domain key (e.g. `BB1AA-2` in docstring) |
| `gridsquare` | String | | |
| `frequency` | Integer | 0 | |
| `priority` | Integer | 1 | |
| `is_read` | Boolean | True | |
| `direction` | String | nullable | `"transmit"` / `"receive"` used in queries |
| `payload_size` | Integer | 0 | Bytes of assembled payload |
| `payload_data` | JSON | nullable | `{"bursts": {"1": b64, ...}, "final": b64}` |
| `msg_type` | String | | |
| `total_bursts` | Integer | 0 | |
| `checksum` | String | | CRC-24 hex of assembled payload |
| `received_at`, `nexttransmission_at`, `expires_at` | Float | `datetime.now(timezone.utc).timestamp()` | Used as POSIX timestamps in queries |
| `status_id` | Integer | nullable | FK -> `status.id` |
| `error_reason` | String | nullable | |
| `attempts` | Integer | 0 | |

Index: `idx_broadcast_domain_received (domain, received_at)` via `__table_args__`.

### Indexes

The indexes are declared in the models (`__table_args__`, or `index=True`), so `create_all` creates them with their tables:

| Table | Index | Columns |
|---|---|---|
| `beacon` | `idx_beacon_callsign` | `callsign` |
| `station` | `idx_station_callsign_checksum` | `callsign`, `checksum` |
| `p2p_message` | `idx_p2p_message_origin_timestamp` | `origin_callsign`, `via_callsign`, `destination_callsign`, `timestamp` |
| `attachment` | `idx_attachments_id_message_id` | `id`, `hash_sha512` |
| `pending_encrypted_message` | `ix_pending_encrypted_message_callsign` | `callsign` |
| `broadcast_messages` | `idx_broadcast_domain_received` | `domain`, `received_at` |

`create_all` only creates indexes for tables it creates. On an existing database `update_indexes_schema()` adds the missing ones at every start (section 1).

---

## 3. P2P message lifecycle

### Status values used for P2P messages

| Status | Set by |
|---|---|
| `key_required` | `SendMessageCommand` (`set_params_from_api`, `transmit`): the message is to be encrypted and no key is known; queued again once it is entered ([encryption.md](encryption.md)) |
| `queued` | `SendMessageCommand.set_params_from_api` (new outgoing); `set_message_to_queued_for_callsign` (auto-repeat); API PATCH `action: retransmit` ([api/freedata.py](../api/freedata.py)) |
| `transmitting` | `SendMessageCommand.transmit` once the channel is free |
| `transmitted` | `message_transmitted` (ARQ ISS success callback) |
| `failed` | `message_failed` (ARQ ISS failure callback); `blocked_on_amateur_band` (encrypted message on an amateur band); `database_repair_and_cleanup` for stale `transmitting`; `SendMessageCommand.transmit` for a queued message it can't read |
| `received` | `message_received` (ARQ IRS success callback) |
| `aborted` | `abort_unsent_messages` (the Stop button) for `queued` and `transmitting` messages; `message_aborted` when the receiving station aborts or refuses the transfer (not queued again by auto-repeat) |
| `failed_checksum`, `receiving`, `assembling` | Seeded, but not assigned to P2P messages by the files in scope |

### State transitions

```mermaid
stateDiagram-v2
    [*] --> queued: POST /messages (add_message, direction=transmit)
    queued --> queued: channel busy / codec2 signal seen (transmit returns)
    queued --> transmitting: channel gate passed
    [*] --> key_required: encryption on, no key
    queued --> key_required: key gone
    key_required --> queued: key entered
    queued --> failed: encrypted, on an amateur band
    transmitting --> transmitted: ARQ ISS success (message_transmitted)
    transmitting --> failed: ARQ ISS failure (message_failed)
    transmitting --> failed: server restart (database_repair_and_cleanup)
    failed --> queued: heard beacon/CQ/ping from destination, attempt < 10 (set_message_to_queued_for_callsign)
    queued --> aborted: Stop button (abort_unsent_messages)
    transmitting --> aborted: Stop button (abort_unsent_messages)
    transmitting --> aborted: receiver aborted or refused (message_aborted)
    aborted --> queued: PATCH action=retransmit
    failed --> queued: PATCH action=retransmit
    transmitted --> queued: PATCH action=retransmit
    [*] --> received: ARQ IRS success (message_received, direction=receive, is_read=False)
```

### Creation via API

1. `POST /messages` ([api/freedata.py](../api/freedata.py)) calls `start_tx_command(ctx, SendMessageCommand, payload)` ([api/command_helpers.py](../api/command_helpers.py)), which instantiates the command in a worker thread (step 2 stores the message), answers, and runs `command.run` in a background thread: the answer does not wait for the channel gate. If creating the command raises (e.g. a validation `ValueError`), it returns `False` and the endpoint answers 500; errors in `run()` are only logged, and the message's status follows as `message-db` events.
2. `TxCommand.__init__` ([command.py](../command.py)) calls `set_params_from_api(payload)`:
   - origin = `"{STATION.mycall}-{STATION.myssid}"` from config,
   - `MessageP2P.from_api_params(origin, payload)` validates and builds the message,
   - `DatabaseManagerMessages.add_message(msg.to_dict(), statistics={}, direction="transmit", status="queued", frequency=radio_frequency)` (status `key_required` when the message is to be encrypted and the key is unknown).
3. `TxCommand.run()` -> `SendMessageCommand.transmit()` (see below).

`add_message` creates/gets origin and destination `Station` rows, resolves the `Status`, parses `timestamp` with `datetime.fromisoformat(id.rsplit("_", 1)[1])` (falling back to the current UTC time, with a warning, if the id does not have that shape), stores `frequency` into `statistics` (unless `None` or `"---"`), adds attachments, commits and fires `event_manager.freedata_message_db_change(message_id=...)`. A duplicate `id` raises `IntegrityError` -> rollback, warning, returns `None`.

### Transmission (`SendMessageCommand.transmit`)

1. Return early if an ARQ session is active (`state_manager.getARQ()`) or `ctx.rf_modem` is not set.
2. `get_first_queued_message()` - the next `queued` message in `QUEUE_ORDER`: highest `priority` first, then oldest `timestamp`. Every message has priority 10 unless it was moved with send last.
3. Claim its id (`state_manager.claim_message_transmit`; return if another command is sending it), reload it with `get_message_by_id` and rebuild a `MessageP2P` with `from_api_params(message_dict["origin"], message_dict)` (keeps the stored `id`). Without the key it needs, the message becomes `key_required`; an encrypted one on an amateur band becomes `failed`.
4. `payload = message.to_payload().encode("utf-8")`, then `arq_data_type_handler.prepare(payload, session_type, destination)` with `ARQ_SESSION_TYPES.p2pmsg_zlib`, or `p2pmsg_zlib_aesgcm` when it is to be encrypted.
5. Listen before talk, right before the session ([protocol-overview.md](protocol-overview.md#listen-before-talk)): `channel_gate.wait_for_clear_channel`, with `freedata_max_wait` (60 s) when sent from the API and `beacon_max_wait` (10 s) from the scheduler, whose thread it holds. If FreeDATA traffic goes on that long, or Stop is pressed, return and leave the message `queued`. `run()` does not gate before `transmit()` (`LISTEN_BEFORE_TALK = False`), so the decision is not stale when the session opens. Until 2026-11-20 this step was a random 0-9 s wait and a 10 s codec2 check after the gate, and the session then waited up to 12 s more on the SignalDetector: a message keyed up over another station's ping on the air.
6. Return with the message `queued` if another ARQ session started meanwhile; set status `transmitting`.
7. Create `ARQSessionISS(ctx, message.destination, data, data_type)` - the destination comes from the same queued message as the payload - set `skip_next_clear_channel_wait` (its first `ARQ_SESSION_OPEN` goes out at once), register it with the state manager and `start()` it.

### Scheduler involvement ([schedule_manager.py](../schedule_manager.py))

| Job | Interval | Behaviour |
|---|---|---|
| `check_for_queued_messages` | 15 s | If no ARQ, modem running and the channel allows it (`queue_channel_free`: free, i.e. `channel_busy_event` set, or busy only from signals that are not codec2 traffic for `QUEUE_BUSY_MAX_WAIT` = 60 s in a row, after which it logs "sending queued message anyway"; codec2 traffic from another FreeDATA station always holds the queue): take `get_first_queued_message()`, construct `SendMessageCommand(ctx, first_queued_message, from_scheduler=True)` and call `transmit()`, which then goes through the channel gate with `beacon_max_wait` |
| `beacon_cleanup` | 600 s | `beacon_cleanup_older_than_days(2)` |
| `check_missing_broadcast_bursts` | 20 s | Broadcast NACK handling (section 7) |
| `check_queued_messages` | 20 s | Broadcast (re)transmission (section 7) |

When the scheduler constructs `SendMessageCommand` with an existing queued message dict, `set_params_from_api` finds its `id` in the database and does not add it again.

### Retries

- `attempt` starts at 0.
- **Auto-repeat**: `FrameHandler.check_for_queued_message()` ([frame_handler.py](../frame_handler.py)) is called by the beacon, CQ and ping frame handlers. If `MESSAGES.enable_auto_repeat` is on and the frame SNR >= -2, it calls `set_message_to_queued_for_callsign(origin)`: the **first** `failed` message to that destination with `attempt < 10` gets `attempt += 1` and status `queued`.
- **Manual**: `PATCH /messages/{id}` with `{"action": "retransmit"}` checks the message exists (404 otherwise), sets status `queued` and calls `increment_message_attempts`.
- There is no time-based retry for P2P messages; queued messages are picked up by the 15 s scheduler job.

### Message queue tab

The GUI's queue tab ([queue_screen.vue](../../freedata_gui/src/components/queue_screen.vue)) shows `get_queue()`: the `transmitting` message, then the `queued` ones in `QUEUE_ORDER`.

- **Send last** (`send_last`): sets the message's `priority` one below the lowest of the other queued messages, so it goes after all of them, also after messages queued later (those get priority 10). A manual retransmit sets priority 10 again.
- **Delete** (`DELETE /freedata/queue/{id}`): claims the message with `state_manager.claim_message_transmit` first, as `SendMessageCommand.transmit` does, then `delete_message(id, allow_queued=True)`. While the message is claimed (being prepared or waiting for a free channel) or `transmitting`, the delete is refused. The chat's own delete still refuses queued messages.

### Message log

`GET /freedata/messages/log` ("Message log" button above the chat list) returns `DatabaseManagerMessages.message_log_csv()`, the successfully completed P2P messages as a CSV download: `Content-Disposition: attachment; filename="freedata-message-log_<server local YYYYMMDD-HHMMSS>.csv"`, and `X-Total-Messages` with the number of messages (exposed through CORS for the GUI dev server). Nothing is stored on the server.

- Saving: the GUI asks the browser for the folder and file name with `showSaveFilePicker` (Chrome and Edge, in a secure context: `127.0.0.1`, `localhost` or HTTPS), before it fetches the log, because the dialog needs the click's user activation. Other browsers (Firefox, Safari, or the GUI opened over plain HTTP by a network address) get a normal download, which the browser saves in its download folder or asks where, depending on its settings. The GUI then shows the file name and the number of messages; a browser does not tell a page the folder.
- Order: oldest first by `P2PMessage.timestamp`, which `add_message` takes from the message ID (`origin_destination_<UTC ISO time>`), so a message received late still sorts by when it was made.

- Only completed transfers (`MESSAGE_LOG_COMPLETED`): `direction=transmit` with status `transmitted` (the ARQ session finished) and `direction=receive` with status `received`. `queued`, `transmitting`, `failed` and `aborted` messages are left out, and so is a transmitted message that was sent again (back to `queued`) until the new transmission finishes. Encrypted messages still waiting for a key are not P2P messages yet (they are in the pending table) and are not logged.
- Columns: `Date/time (UTC)` (`YYYY-MM-DD HH:MM:SS`), `Sender`, `Receiver`, `Message`, `Attachments` (file names joined with `; `, empty when there are none). Only the attachment names are read, not their data.
- UTF-8 with a byte order mark, semicolon separated, quoted as in RFC 4180 (semicolons, quotes and line breaks stay in their cell), CRLF row ends.
- A cell that starts with `=`, `+`, `-`, `@`, tab or CR gets a leading `'`, so a spreadsheet does not run text from another station as a formula.
- Why `;`: Excel splits a double-clicked `.csv` at the Windows list separator, which is `;` where the decimal mark is a comma (for example Finnish or German settings). Where it is `,` (for example US English), Excel puts each row in one column on double-click; use Data > From Text/CSV, which detects the semicolon, as LibreOffice's import dialog lets you pick it. A `sep=;` first line would make every Excel split right, but Excel then ignores the byte order mark and garbles non-ASCII text.

### Stop button

`POST /modem/stop_transmission` runs `stop_all(ctx)` ([stop_all.py](../stop_all.py)):

1. `state_manager.stop_count += 1`, so a `SendMessageCommand.transmit` waiting for a free channel and a broadcast burst loop (`NormTransmissionISS.transmit_bursts`) send nothing more.
2. The beacon is switched off (`is_beacon_running = False`).
3. `rf_modem.audio_out_queue` is emptied, which ends whatever is on air; PTT drops when the output callback finds the queue empty.
4. Every P2P connection is aborted (`abort_connection`, no disconnect frame) and its send and receive queues and `ctx.p2p_data_queue` are emptied.
5. `state_manager.stop_transmission(stop_retries=1)` aborts the ARQ sessions; an ISS sends one `ARQ_STOP`.
6. `abort_unsent_messages()` sets every `queued` and `transmitting` P2P message to `aborted`. Not `failed`: auto-repeat queues failed messages again when their station is heard, and a stopped message goes out again only on a manual retransmit.
7. `abort_queued_broadcasts()` sets every transmit broadcast that has attempts left and has not expired to `aborted` with `attempts = MAX_ATTEMPTS`, since `get_first_queued_message` selects broadcasts by attempts and times, not status. A manual retransmit still sends it.

Messages and broadcasts received meanwhile are not touched, and nothing is held: messages sent after the stop go out as usual.

### Delivery, ACK and receipts

- Reliability is provided by the ARQ session. The ISS computes a CRC-32 over the (compressed) data (`helpers.get_crc_32`, [arq_session_iss.py](../arq_session_iss.py)); the IRS verifies it (`final_crc_matches()`, [arq_session_irs.py](../arq_session_irs.py)) and sends a final burst ACK with `flag_checksum=True` on success.
- On ISS success, `ARQDataTypeHandler.transmitted()` -> `transmitted_p2pmsg_zlib` -> `message_transmitted()`: status `transmitted`, `encrypted` and `statistics` in one `update_message` call (one commit, one change event).
- On ISS failure, `ARQDataTypeHandler.failed()` -> `failed_p2pmsg_zlib` -> `message_failed()`: status `failed` and statistics updated.
- There is **no end-to-end read receipt** in the code in scope. `is_read` is a local flag: received messages are stored with `is_read=False`; the client flips it via `PATCH /messages/{id}` (`update_message` accepts `is_read`). Outgoing messages default to `is_read=True`.

### Storage of received messages

On IRS success, `ARQSession` dispatches to `ARQDataTypeHandler.dispatch()` -> `handle_p2pmsg_zlib` (raw-deflate decompress, at most `limits.MAX_DECOMPRESSED_BYTES`) -> `message_received(ctx, data, statistics)`, which decodes UTF-8 JSON via `MessageP2P.from_payload`, re-encodes with `to_dict()`, replaces characters in the sender's `id` that are unsafe in a URL (`safe_message_id`), and calls `add_message(..., direction="receive", status="received", is_read=False, frequency=state_manager.radio_frequency)`. A re-received message with the same `id` is rejected by the PK (`IntegrityError` path).

### Sequence diagram

```mermaid
sequenceDiagram
    participant UI as Client (REST)
    participant API as api/freedata.py
    participant Cmd as SendMessageCommand
    participant DB as DatabaseManagerMessages
    participant H as ARQDataTypeHandler
    participant ISS as ARQSessionISS
    participant IRS as Remote ARQSessionIRS
    participant RDB as Remote DB

    UI->>API: POST /messages {destination, body, attachments}
    API->>Cmd: SendMessageCommand(ctx, payload)
    Cmd->>DB: add_message(direction=transmit, status=queued)
    API-->>UI: 200 (message stored as queued)
    API->>Cmd: run() in background thread -> transmit()
    Cmd->>DB: get_first_queued_message()
    Note over Cmd: claim the message id (state_manager.claim_message_transmit),<br/>return if another command is already sending it
    Cmd->>H: prepare(json bytes, p2pmsg_zlib)
    H-->>Cmd: raw-deflate data, type 20
    Note over Cmd: listen before talk (channel_gate)
    alt FreeDATA traffic did not end, or Stop
        Cmd-->>Cmd: return (stays queued, scheduler retries every 15 s)
    else channel clear
        Cmd->>DB: update_message(status=transmitting)
        Cmd->>ISS: start() (first open at once)
        ISS->>IRS: ARQ bursts (CRC-32 of data in session open)
        IRS->>IRS: final_crc_matches()
        IRS->>RDB: dispatch -> message_received -> add_message(receive, received, is_read=False)
        IRS-->>ISS: final ACK (flag_checksum=True)
        ISS->>H: transmitted(type, data, stats)
        H->>DB: message_transmitted -> status=transmitted, statistics
    end
    opt ARQ failure
        ISS->>H: failed(type, data, stats)
        H->>DB: message_failed -> status=failed
        Note over DB: later beacon/CQ/ping from destination -> set_message_to_queued_for_callsign
    end
```

---

## 4. Wire format (`MessageP2P`)

Defined in [message_p2p.py](../message_p2p.py).

### Fields

| Field | Source | Notes |
|---|---|---|
| `id` | `params["id"]` or `"{origin}_{destination}_{datetime.now(timezone.utc).isoformat()}"` | `add_message` parses the timestamp back from the part after the last `_` (current time as fallback) |
| `origin` | Caller (`mycall-myssid`) | |
| `destination` | `params["destination"]` | If `validate_freedata_callsign` fails, `-0` is appended and re-validated; still invalid -> `ValueError` |
| `body` | `params["body"]` | |
| `attachments` | `params["attachments"]` | Each validated by `api_validations.validate_message_attachment`, kept as dicts |

`MessageP2P.__init__` also sets `self.timestamp` (current UTC ISO time), but it is **not** serialized; only `get_id()` uses it.

### Serialization

- `to_dict()` -> `{"id", "origin", "destination", "body", "attachments": [...]}`, with each attachment's `data` base64-encoded to a UTF-8 string (`__encode_attachment__`). All other attachment keys are copied as-is.
- `to_payload()` -> `json.dumps(to_dict())` (a `str`; `SendMessageCommand` encodes it as UTF-8).
- `from_payload(str)` -> `json.loads`, base64-decodes each attachment `data` back to bytes (`__decode_attachment__`).
- `from_api_params` also base64-decodes attachment `data`, so in memory attachments hold raw bytes and on the wire / in the DB they hold base64 text.

### Transport encoding

`ARQ_SESSION_TYPES.p2pmsg_zlib = 20` ([arq_data_type_handler.py](../arq_data_type_handler.py)):

- Compress: `zlib.compressobj(level=6, wbits=-zlib.MAX_WBITS, strategy=zlib.Z_FILTERED)` - raw DEFLATE, no zlib header/trailer.
- Decompress: `limits.inflate()` (`zlib.decompressobj(wbits=-zlib.MAX_WBITS)`, at most 32 MiB, else `DecompressionError` and the data is dropped).
- A receiving station refuses a transfer of more than 10 MiB compressed (`limits.MAX_TRANSFER_BYTES`).
- `p2pmsg_zlib_aesgcm = 21` is the same, then encrypted ([encryption.md](encryption.md)).

### Checksum

`MessageP2P` carries no checksum field. Integrity is provided by the ARQ session CRC-32 over the compressed bytes (section 3). Attachments may carry a client-provided `checksum_crc32`, stored verbatim in the DB; it is not verified by code in scope.

Example payload (before compression):

```json
{"id": "AA1AAA-0_BB1BBB-0_2026-01-01T12:00:00.000000+00:00",
 "origin": "AA1AAA-0", "destination": "BB1BBB-0", "body": "Hello",
 "attachments": [{"name": "a.txt", "type": "text/plain", "data": "SGVsbG8="}]}
```

---

## 5. Attachments

Managed by `DatabaseManagerAttachments` ([message_system_db_attachments.py](../message_system_db_attachments.py)).

- **Storage**: inside the SQLite DB (`attachment.data`, String) as the base64 text produced by `MessageP2P.to_dict()`. No filesystem storage.
- **Deduplication**: `add_attachment` computes `sha512(attachment_data["data"].encode()).hexdigest()` (hash of the base64 string). If an `Attachment` with that hash exists it is reused; otherwise a new row is inserted (`name`, `type` -> `data_type`, `data`, `checksum_crc32` or `""`). A `MessageAttachment` link is always added. It runs inside the caller's session and does not commit.
- **Deletion with a message**: `DatabaseManagerMessages.delete_message` first checks the `queued`/`transmitting` guard and only then calls `delete_attachments_by_message_id` (a refused delete keeps the attachments): for each link, if the attachment has more than one link only the link is deleted, otherwise link and attachment are deleted.
- **Orphan cleanup**: `clean_orphaned_attachments()` loads all attachments, counts links for each, deletes those with zero links, commits and returns `{"status": "success", "deleted_count": n}` (`None` on error). Run at startup. The docstring mentions a `cleanup` parameter that does not exist; the method always deletes.

---

## 6. Beacons and stations

### Beacons ([message_system_db_beacon.py](../message_system_db_beacon.py))

Stores one row per received beacon (`timestamp`, `snr`, `callsign`). `add_beacon` is called from [frame_handler_beacon.py](../frame_handler_beacon.py). It also creates the station if needed and updates `station.location["gridsquare"]` when it differs (marked with `flag_modified`, so the in-place JSON change is persisted). Reads return dicts with `gridsquare` taken from the station's current location (not stored per beacon). Cleanup deletes rows older than N days.

### Stations ([message_system_db_station.py](../message_system_db_station.py))

`station` rows are created implicitly (`get_or_create_station`) whenever a message, beacon or broadcast references a callsign, with a CRC-24 checksum of the callsign. The checksum lets frames that carry only `origin_crc` be mapped back to a callsign (`get_callsign_by_checksum`, used in [frame_handler.py](../frame_handler.py)). `info` is free-form JSON set via the API (`update_station_info`); `location` is updated from beacons/frames.

---

## 7. Broadcasts

`DatabaseManagerBroadcasts` ([message_system_db_broadcasts.py](../message_system_db_broadcasts.py)) stores group/"domain" broadcasts that are transferred as numbered bursts (used by the NORM transmission code in `norm/`, gated in the scheduler by `EXP.enable_groupchat`).

- Constants: `MAX_ATTEMPTS = 20`, `DEFAULT_EXPIRY_HOURS = 24`.
- **Assembly** (`process_broadcast_message`): first burst creates the row with `payload_data = {"bursts": {"<index>": <b64>}}` and default status `queued`; `expires_at` defaults to now + 24 h. Later bursts are added under `bursts` (`flag_modified`); they are ignored for a broadcast that already has `final`, and received ones for one of our own (`direction == "transmit"`). When bursts `1..total_bursts` are all present they are base64-decoded, concatenated, and the CRC-24 hex compared with `checksum`:
  - mismatch -> status `failed_checksum`;
  - match -> `payload_data["final"]` = base64 of full payload, `payload_size` set, status `received`;
  - `checksum` `None` -> warning only.
- **Transmit queue** (`get_first_queued_message`): first marks every `direction == "transmit"` row whose `expires_at <= now` as `expired`; then returns the `transmit` row with `attempts < 20`, `nexttransmission_at <= now` and not expired, ordered by `nexttransmission_at`. Returns a snapshot (`SimpleNamespace` of `broadcast_to_dict`), as the session is closed before the caller uses it.
- **Backoff** (`increment_attempts_and_update_next_transmission`): `attempts += 1`; next delay in minutes from `[2, 5, 10, 15, 30, 60, 120, 240, 360, 720, 1440, 2880]` (2880 beyond the table); at `attempts >= 20` status becomes `max_attempts_reached`.
- **Missing bursts** (`check_missing_bursts`): for `receive` rows received more than 1 minute ago, not expired, not yet `final`, past `nexttransmission_at` and under `MAX_ATTEMPTS`, returns the first one with missing burst indices; the scheduler then increments attempts/backoff and sends a NACK burst (`NormTransmission.create_and_transmit_nack_burst`).
- **Sending** is done by the NORM code, not this manager: the scheduler's `check_queued_messages` and `check_missing_broadcast_bursts` run only with `EXP.enable_groupchat` on, the modem running and no ARQ session or P2P connection (`norm_may_transmit`); how each transmission waits for the channel is in [arq-sessions.md](arq-sessions.md), section 9, and [protocol-overview.md](protocol-overview.md). A repair answers a NACK only while the sent broadcast's attempts are under `MAX_ATTEMPTS`.

---

## 8. Public method reference

All managers take `ctx` (the `AppContext`) in `__init__`. Methods marked "event" call `ctx.event_manager.freedata_message_db_change(message_id=...)` on success.

### `DatabaseManager` ([message_system_db_manager.py](../message_system_db_manager.py))

| Method | Args | Returns | Purpose |
|---|---|---|---|
| `get_database_path()` | - | `str` file path | `FREEDATA_DATABASE` or the app dir |
| `get_database()` | - | `str` SQLAlchemy URL | Resolve DB path from `FREEDATA_DATABASE` or app dir |
| `initialize_default_values()` | - | `None` | Seed `status` rows |
| `database_repair_and_cleanup()` | - | `None` | `transmitting`->`failed`, VACUUM, REINDEX, integrity check |
| `log(message, isWarning=False)` | str, bool | `None` | structlog info/warn with class prefix |
| `get_thread_scoped_session()` | - | `scoped_session` | Per-thread session |
| `get_or_create_station(callsign, session=None)` | str, session | `Station` or `None` | Fetch or insert a station with CRC-24 checksum |
| `get_callsign_by_checksum(checksum)` | str | `str` or `None` | Reverse CRC-24 lookup |
| `get_or_create_status(session, status_name)` | session, str | `Status` | Fetch or insert (flushes) a status |
| `check_database_version()` | - | `None` | Compare stored vs expected schema version, migrate |
| `update_database_schema()` | - | `bool` | Add missing tables and columns |
| `update_tables_schema()` | - | `bool` | Create missing tables |
| `update_columns_schema()` | - | `bool` | `ALTER TABLE ADD COLUMN` for missing columns |
| `update_indexes_schema()` | - | `bool` | Create model indexes an existing table lacks |

### `DatabaseManagerMessages` ([message_system_db_messages.py](../message_system_db_messages.py))

| Method | Args | Returns | Purpose |
|---|---|---|---|
| `add_message(message_data, statistics, direction="receive", status=None, is_read=True, frequency=None, encrypted=False)` | dict, dict, str, str, bool, float, bool | `str` id or `None` | Insert message + stations + attachments (event) |
| `get_all_messages(filters=None, attachment_data=True)` | dict, bool | `list[dict]` | All messages; filters `id` (exact), `callsign` (substring in origin/via/destination), `origin_callsign`/`via_callsign`/`destination_callsign`/`direction` (substring) |
| `get_all_messages_json(filters=None, attachment_data=True)` | dict, bool | `dict` `{total_messages, messages}` | Wrapper with count |
| `get_message_by_id(message_id)` | str | `dict` or `None` | Single message |
| `get_message_by_id_adif(message_id)` | str | `str` ADIF or `None` | ADIF record: CALL (remote base call), QSO_DATE, TIME_ON, TIME_OFF (+`statistics.duration`), FREQ (MHz, default `14.000000`), MODE `DYNAMIC`, SUBMODE `FREEDATA`, COMMENT, GRIDSQUARE (origin station) |
| `delete_message(message_id, allow_queued=False)` | str, bool | `dict` `{status, message}` | Refuse with `{"status": "failure", "message": "Message is queued or transmitting"}` if `transmitting`, or `queued` without `allow_queued`; otherwise delete attachments/links, then the message (event). Unknown id -> `"Message not found"` |
| `update_message(message_id, update_data, frequency=None)` | str, dict, float | `dict` `{status, message}` | Update `status` (by name), `statistics` (+frequency), `body`, `is_read`, `attempt`, `priority`, `encrypted` (event) |
| `get_first_queued_message()` | - | `dict` or `None` | Next `queued` message in `QUEUE_ORDER` (priority, then timestamp) |
| `get_queue()` | - | `list[dict]` | `transmitting` and `queued` outgoing messages, in sending order |
| `send_last(message_id)` | str | `dict` `{status, message}` | Lower a queued message's priority below the others (event) |
| `abort_unsent_messages()` | - | `list[str]` ids | `queued`/`transmitting` -> `aborted` (event) |
| `message_log_csv()` | - | `dict` `{csv, file_name, total_messages}` | Message log (section 3) |
| `increment_message_attempts(message_id, session=None)` | str, session | `None` | `attempt += 1` |
| `set_message_to_queued_for_callsign(callsign)` | str | `dict` `{status, message}` | First `failed` message to callsign with `attempt < 10` -> `queued`, `attempt += 1` |

### `DatabaseManagerAttachments` ([message_system_db_attachments.py](../message_system_db_attachments.py))

| Method | Args | Returns | Purpose |
|---|---|---|---|
| `add_attachment(session, message, attachment_data)` | session, `P2PMessage`, dict | `Attachment` | Dedup by SHA-512 and link to message (no commit) |
| `get_attachments_by_message_id(message_id)` | str | `list[dict]` | Attachments of a message |
| `get_attachments_by_message_id_json(message_id)` | str | `str` JSON | JSON of the above |
| `get_attachment_by_sha512(hash_sha512)` | str | `dict` or `None` | Lookup by hash |
| `delete_attachments_by_message_id(message_id)` | str | `bool` | Remove links; delete attachment if it was the only link |
| `clean_orphaned_attachments()` | - | `dict` `{status, deleted_count}` or `None` | Delete attachments with no links |

### `DatabaseManagerBeacon` ([message_system_db_beacon.py](../message_system_db_beacon.py))

| Method | Args | Returns | Purpose |
|---|---|---|---|
| `add_beacon(timestamp, callsign, snr, gridsquare)` | datetime, str, number, str | `None` | Insert beacon; create station; update gridsquare |
| `get_beacons_by_callsign(callsign)` | str | `list[dict]` `{id, timestamp, snr, gridsquare}` | Beacons of one station |
| `get_all_beacons()` | - | `list[dict]` `{id, timestamp, snr, callsign, gridsquare}` | All beacons |
| `beacon_cleanup_older_than_days(days)` | int | `int` deleted count | Purge old beacons |

### `DatabaseManagerStations` ([message_system_db_station.py](../message_system_db_station.py))

| Method | Args | Returns | Purpose |
|---|---|---|---|
| `get_station(callsign)` | str | `dict` or `None` (not found or error) | Station by callsign |
| `update_station_info(callsign, new_info)` | str, any JSON | `bool` | Set `info` (creates station if needed) |
| `update_station_location(callsign, gridsquare)` | str, str | `bool` | Set `location["gridsquare"]` with `flag_modified` (creates station if needed) |
| `is_encryption_enabled(callsign)` | str | `bool` | Encryption switch of a station |
| `any_encryption_enabled()` | - | `bool` | True if it is on for any station |
| `set_encryption_enabled(callsign, enabled)` | str, bool | | Set the switch |

### `DatabaseManagerBroadcasts` ([message_system_db_broadcasts.py](../message_system_db_broadcasts.py))

| Method | Args | Returns | Purpose |
|---|---|---|---|
| `process_broadcast_message(id, origin, timestamp, burst_index, burst_data, total_bursts, checksum, repairing_callsigns=None, domain=None, gridsquare=None, msg_type=None, received_at=None, expires_at=None, nexttransmission_at=None, priority=1, is_read=True, direction=None, status="queued", error_reason=None)` | | `bool` | Create message or add burst; assemble + CRC-24 check when complete (event) |
| `get_all_broadcasts_json()` | - | `list[dict]` | All broadcasts (without `attempts`) |
| `get_first_queued_message()` | - | `BroadcastMessage` or `None` | Expire stale transmit rows, return next due one |
| `get_broadcast_domains_json()` | - | `dict[domain -> stats]` | Per-domain counts, unread count, last message |
| `get_broadcasts_per_domain_json(domain=None)` | str | `dict[domain -> list]` | Messages grouped by domain (items include `priority`). Read-only; does not mark anything read |
| `delete_broadcast_message_or_domain(id)` | str | `dict` | Delete one message by id, else all messages of domain `id` (event). `status` is `success`, `not_found` (neither matched) or `error` (exception) |
| `check_missing_bursts()` | - | `dict` or `None` | First incomplete received broadcast due for a NACK |
| `get_broadcast_per_id(id, get_object=False)` | str, bool | `dict`, with `get_object` a `SimpleNamespace` of the same fields, or `None` | Single broadcast, a snapshot read while the session is open |
| `abort_queued_broadcasts()` | - | `list[str]` ids | Stop button: end the repeats (section 3) |
| `increment_attempts(message_id)` | str | `None` | `attempts += 1` |
| `increment_attempts_and_update_next_transmission(message_id)` | str | `None` | Attempts + backoff schedule; `max_attempts_reached` at 20 |
| `mark_domain_as_read(domain)` | str | `int` | Set `is_read=True` for unread rows in domain (event only if something changed). Called by `PATCH /freedata/broadcasts/{domain}/read` |

### `MessageP2P` and module functions ([message_p2p.py](../message_p2p.py))

| Member | Returns | Purpose |
|---|---|---|
| `MessageP2P(id, origin, destination, body, attachments)` | instance | Construct |
| `MessageP2P.from_api_params(origin, params)` | `MessageP2P` | Validate API input, decode attachments, generate id |
| `MessageP2P.from_payload(payload)` | `MessageP2P` | Parse JSON wire payload |
| `get_id()` | `str` | `origin_destination_timestamp` |
| `to_dict()` | `dict` | Wire/DB dict with base64 attachments |
| `to_payload()` | `str` | JSON string |
| `message_received(ctx, data, statistics, encrypted=False, frequency=None, sender=None)` | `str` id or `None` | Store received message |
| `message_transmitted(ctx, data, statistics, encrypted=False)` | `None` | Mark `transmitted`, store stats |
| `message_failed(ctx, data, statistics)` | `None` | Mark `failed`, store stats |

If the database does not take a received unencrypted message (`handle_p2pmsg_zlib`), `save_unstored_message()` writes its JSON to `unstored_messages/` next to the database and logs the path: the sender already has it as delivered. The file is not imported again by itself. An encrypted one is kept as a pending message instead.

### `SendMessageCommand` ([command_message_send.py](../command_message_send.py))

| Method | Purpose |
|---|---|
| `set_params_from_api(apiParams)` | Build `MessageP2P` and insert it as `queued` (or `key_required`) |
| `transmit()` | Pick the next queued message, check channel, set `transmitting`, start ARQ ISS |

---

## 9. Known issues

None currently known. Fixed: managers used to create an engine each, broadcast lookups returned detached
ORM objects, ARQ results were written in two updates, and existing databases never got indexes added later
(see the sections above).
