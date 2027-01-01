# Screens, Modals and Settings

This document covers the GUI shell (screen layout and navigation), the startup check / loading screen, the global modals, the settings screen and its persistence, and the footer/navbar status indicators.

Source files covered:
[App.vue](../src/App.vue),
[main_screen.vue](../src/components/main_screen.vue),
[main_left_navbar.vue](../src/components/main_left_navbar.vue),
[main_footer_navbar.vue](../src/components/main_footer_navbar.vue),
[main_modals.vue](../src/components/main_modals.vue),
[main_startup_check.vue](../src/components/main_startup_check.vue),
[main_loading_screen.vue](../src/components/main_loading_screen.vue),
all `settings_*.vue` components,
[settingsStore.js](../src/store/settingsStore.js),
[serialStore.js](../src/store/serialStore.js).

---

## 1. Screen structure and navigation

### No router

There is no `vue-router` (not in `package.json`, not imported anywhere in `src/`). All "screens" are rendered at once and switched with **Bootstrap tab panes** (`data-bs-toggle="list"` / `data-bs-toggle="tab"`). Hidden screens stay mounted; only their CSS visibility changes.

### Bootstrapping

1. [main.js](../src/main.js) creates the app, installs i18next and the shared Pinia instance, mounts `#app`, sets the i18n language and applies the colour mode from `settings.local` right away, then calls `getRemote()` and, when it settles (success or failure), `initConnections()` (WebSockets). The modem state is fetched by `loadAllData()` when the `/states` socket opens.
2. [App.vue](../src/App.vue) wraps the main screen in `<Suspense>`. `main_screen.vue` is loaded with `defineAsyncComponent`, so the fallback [main_loading_screen.vue](../src/components/main_loading_screen.vue) (a CSS spinner and "Loading...") is shown only while the JS chunk for the main screen is being fetched. It does **no** server checks.
3. `App.vue` `onMounted` sets `<html lang>` from the current i18next language and keeps it in sync on `languageChanged`, sets `data-bs-theme="light"` only if no theme is set yet, and installs the delegated Bootstrap `Tooltip` on `document.body` and the delegated `Popover` on `<html>` (one Bootstrap instance per element). Settings components rely on these delegates and do not create their own tooltips.

### Main layout ([main_screen.vue](../src/components/main_screen.vue))

| Region | Component | Notes |
|---|---|---|
| Global modals | `main_modals` | Rendered once at the top; includes the startup check modal |
| Toasts | `#mainToastContainer` | Target container for toast popups (created elsewhere) |
| Left column | `main_left_navbar` | Health button + tab list |
| Tab pane `#list-grid` (default active) | `dynamic_components.vue` | Home / grid dashboard |
| Tab pane `#list-chat` | `chat_screen.vue` | P2P chat |
| Tab pane `#list-queue` | `queue_screen.vue` | Message queue: messages waiting to be sent |
| Tab pane `#list-heard` | `heard_stations_screen.vue` | Heard stations: callsign, local date and time, frequency; sortable |
| Tab pane `#list-broadcasts` | `broadcasts_screen.vue` | Broadcast / group chat |
| Tab pane `#list-settings` | `settings_screen.vue` | Settings |
| Bottom | `main_footer_navbar` | Status indicators and progress bar |

### Component tree

```mermaid
graph TD
  App[App.vue] -->|Suspense default| Main[main_screen.vue]
  App -->|Suspense fallback| Loading[main_loading_screen.vue]
  Main --> Modals[main_modals.vue]
  Modals --> Startup[main_startup_check.vue  #modemCheck]
  Modals --> BModal[broadcast_modal.vue  #newBroadcastModal]
  Main --> Left[main_left_navbar.vue]
  Main --> Grid[dynamic_components.vue  #list-grid]
  Main --> Chat[chat_screen.vue  #list-chat]
  Main --> Queue[queue_screen.vue  #list-queue]
  Main --> Heard[heard_stations_screen.vue  #list-heard]
  Main --> Bc[broadcasts_screen.vue  #list-broadcasts]
  Main --> Set[settings_screen.vue  #list-settings]
  Main --> Foot[main_footer_navbar.vue]
  Set --> S1[settings_station.vue]
  Set --> S2[settings_gui.vue]
  Set --> S3[settings_chat.vue]
  Set --> S4[settings_rigcontrol.vue]
  S4 --> S41[settings_hamlib.vue]
  S4 --> S42[settings_serial_ptt.vue]
  S4 --> S43[settings_flrig.vue]
  Set --> S5[settings_modem.vue]
  Set --> S6[settings_web.vue]
  Set --> S7[settings_exp.vue]
  Set --> S8[settings_url.vue]
```

### Left navbar ([main_left_navbar.vue](../src/components/main_left_navbar.vue))

| Item | Target | Click action (API) | Visible / enabled when |
|---|---|---|---|
| Health button (`bi-activity`, or spinner) | opens modal `#modemCheck` | - | always |
| Home (`bi-columns-gap`) | `#list-grid` | `loadAllData()` (via list click handler) | disabled if `state.modem_connection !== "connected"` |
| Chat (`bi-chat-text`) + unread badge | `#list-chat` | `getFreedataMessages()` + `loadAllData()` | same |
| Message queue (`bi-hourglass-split`) + badge with the number of waiting messages | `#list-queue` | `getFreedataQueue()` + `loadAllData()` | disabled when disconnected |
| Heard stations (`bi-list-columns-reverse`) | `#list-heard` | `loadAllData()` (via list click handler) | disabled when disconnected |
| Broadcasts (`bi-broadcast`) + unread badge | `#list-broadcasts` | `getFreedataDomains()` + `loadAllData()` | only rendered if `settings.remote.EXP.enable_groupchat` |
| Settings (`bi-gear-wide-connected`) | `#list-settings` | `loadAllData()` (via list click handler only) | disabled when disconnected |
| Station button (`bi-person-circle`, bottom) | `#stationInfoModal` | - | hard-coded `disabled` |

The whole `#main-list-tab` container has `@click="loadAllData()"` (when connected), so **any** click on a nav item reloads modem state, sysinfo, audio/serial device lists, radio status, the remote config, messages and broadcast domains ([eventHandler.js](../src/js/eventHandler.js) `loadAllData`).

### Message queue screen ([queue_screen.vue](../src/components/queue_screen.vue))

A table of `chatStore.queue` (`GET /freedata/queue`, loaded by `loadAllData`, on opening the tab, by the
Refresh button and on every `message-db` `changed` event): position, destination (with a lock if
encrypted), the body as plain text cut at 80 characters, attachment names, creation time (UTC), attempt and
status. The message being sent comes first and has no buttons. A queued message has:

- **Send last**: `PATCH /freedata/queue/{id}` `{"action": "send_last"}`; disabled on the last row.
- **Delete**: asks for confirmation, then `DELETE /freedata/queue/{id}`. The server refuses (409, shown as
  an error toast) while the message is being sent.

### Heard stations screen ([heard_stations_screen.vue](../src/components/heard_stations_screen.vue))

A table of `stateStore.heard_stations`, the same list the heard stations widgets on the home grid show. It is
built in the GUI by `build_HSL()` ([eventHandler.js](../src/js/eventHandler.js)) from the received entries of
the server's activity list (`activities` in every `state` / `state-change` event):
one row per station (`origin`) with its newest entry. Columns:

| Column | Source | Shown as |
|---|---|---|
| Station | `origin` | callsign badge |
| Date and time | `timestamp` (seconds since the epoch, UTC) | the browser's local date and time (`toLocaleString`, 24 h) |
| Frequency | `frequency` (Hz, the radio frequency when the frame came in) | kHz, `-` if unknown |

Clicking the Station or Date and time header sorts by that column; clicking it again reverses the order. The
default is newest first; switching to Station starts A-Z. The arrow icon and `aria-sort` show the current
order. Sorting works on a copy, so the widgets' newest-first order is not changed.

### Settings screen ([settings_screen.vue](../src/components/settings_screen.vue))

A Bootstrap card with nested `nav-tabs`: Station, GUI, Chat, Radio control, Modem, Web, Experimental, Links. The Radio control tab ([settings_rigcontrol.vue](../src/components/settings_rigcontrol.vue)) has its own sub-tabs: Hamlib, Serial PTT, flrig.

---

## 2. Startup check and loading screen

### Loading screen

[main_loading_screen.vue](../src/components/main_loading_screen.vue) is purely visual (spinner + "Loading..."), shown by `<Suspense>` while `main_screen.vue` loads. It is not related to server health.

### Startup check modal ([main_startup_check.vue](../src/components/main_startup_check.vue))

Rendered inside `main_modals`, id `#modemCheck`, static backdrop (cannot be closed with Esc or backdrop click; only the X button).

On mount, in this order:
1. `getSysInfo()` (a single `GET /version`) fills `state.api_version`, `modem_version`, `os_info`, `python_info`. If the request fails (all fields `"N/A"`) and values were already loaded (for example by `loadAllData()`), they are not overwritten.
2. After 5 s (`STARTUP_CHECK_DELAY_MS`, so the `/states` frame and the config have time to arrive) the modal opens **only if a check is not green**: the network is not `"connected"`, the modem is not running, or radio control is offline (the same tests as the badges below). When all three are green it stays closed.

It can be reopened at any time via the health button in the left navbar.

The modal is an accordion; each section header carries a badge:

| Section | Badge source | Green when | Contents / actions |
|---|---|---|---|
| Network | `state.modem_connection` | `"connected"` | Info alert; read-only API URL (`window.location` protocol/host/port) |
| Modem | `state.is_modem_running` | truthy | Audio input/output selects (`AUDIO.input_device` / `output_device`, options from `audioStore`, `@change=onChange`); "Lost RX audio": badges for `state.rx_audio_loss` driver / queue / decoder (yellow when not 0, from the state events); "Manual modem restart" button: `stopModem()` (`POST /modem/stop`), then `startModem()` (`POST /modem/start`) after 5 s |
| Radio control | `getRigControlStatus()` | `RADIO.control == "disabled"`, otherwise `state.radio_status`; an unknown control type returns `false` (red) | `RADIO.control` select (same 5 options as settings); when `rigctld_bundle`: `RADIO.serial_port` select from `serialStore` and a "Test Hamlib" button. The test only reads the radio status (`getRadioStatus()`, `GET /radio`) and never transmits; while it runs the button is disabled, afterwards an online/offline badge shows, with frequency and mode when the rig answers |
| System info | - | - | API/modem versions, OS info, Python info from `state` |

There is a "Reload GUI" button (`location.reload()`).

What the user sees on failure: the modal just shows red badges ("disconnected", "inactive", "offline"); there is no blocking error, retry loop, or guided fix. Connection state itself comes from the WebSocket layer ([event_sock.js](../src/js/event_sock.js): opening the `/states` socket sets `connected`, an error on the `/states` or `/events` socket sets `disconnected`, `close` reconnects after 1 s). A modem `failed` event (`{"freedata_server": "failed"}`) shows a "startup failed" toast ([eventHandler.js](../src/js/eventHandler.js)). Failed modem start/stop requests show an error toast with the server's message.

---

## 3. Modals ([main_modals.vue](../src/components/main_modals.vue))

| Modal id | Opened by | What it does | API |
|---|---|---|---|
| `#modemCheck` | on page load when a check is not green (section 2); left-navbar health button | Startup/system check (section 2) | `GET /version`, `/modem/start`, `/modem/stop`, `GET /radio` (Test Hamlib), `POST /config` |
| `#dxStationInfoModal` | `chat_screen.vue`, `grid/grid_active_heard_stations.vue` (both buttons are hard-coded `disabled`) | Read-only list of `station.stationInfo.info` for a remote station, plus a "preview" note | (data loaded by the opener) |
| `#deleteChatModal` | graph button in the `chat_screen.vue` header (also reloads the beacon data of the selected callsign with `loadBeaconData()`) | Beacon SNR histogram (Bar chart from `chat.beaconLabelArray` / `beaconDataArray`) and "Delete chat" button -> `deleteCallsignFromDB(chat.selectedCallsign)` | via [messagesHandler.js](../src/js/messagesHandler.js) |
| `#deleteBroadcastModal` | graph button in the `broadcasts_screen.vue` header (opens the modal only) | Header shows `broadcast.selectedDomain`; "Delete broadcast domain" -> `deleteBroadcastDomainFromDB(broadcast.selectedDomain)` | via [broadcastsHandler.js](../src/js/broadcastsHandler.js) |
| `#messageInfoModal` | `chat_messages_sent.vue`, `chat_messages_received.vue` (clear `messageInfoById`, then await `requestMessageInfo()`) | Statistics of `chat.messageInfoById` (bpm/bps, duration, size) and SNR/speed line+bar chart | `GET /freedata/messages/{id}` |
| `#newChatModal` | `chat_conversations.vue`, heard-stations grid widget | Callsign (max 9 chars, uppercased) + first message; Enter or button -> `newMessage(call, msg)`. Heading id `newChatModalLabel` | via messagesHandler |
| `#broadcastMessageInfoModal` | `broadcast_message_*` components | Details of `broadcast.selectedMessage` (id, type, timestamps, origin, grid, payload size, bursts) | - |
| `#audioModal` | `grid/grid_tune.vue` | Audio tuning: "Transmit test frame" (`#audioModalSendTestFrame`, `sendModemTestFrame()`, `POST /modem/send_test_frame`), RX/TX level sliders (`#audioModalLevelRX` / `#audioModalLevelTX`, -30..20 dB, `AUDIO.rx_audio_level` / `tx_audio_level`, `@change=onChange`), sine tone start/stop (`#audioModalSineToneStart` / `Stop`, `sendSineTone(true/false)`) | `POST /config` on slider release |
| `#stationInfoModal` | left-navbar station button (disabled) | Edit own station info (name, city, age, radio, antenna, website, email, social media, comments); fetch on `show.bs.modal` and on mount; Save -> `setStationInfoByCallsign("<mycall>-<myssid>")` | `GET/POST /freedata/station/{callsign}` via [stationHandler.js](../src/js/stationHandler.js) |
| `#encryptionModal` | the lock button in the chat header, *key required* badges, `key_required` events | Separate component [chat_encryption_modal.vue](../src/components/chat_encryption_modal.vue) (documented with chat) | `/freedata/station/{callsign}/encryption` |
| `#newBroadcastModal` | `broadcast_domains.vue` | Separate component [broadcast_modal.vue](../src/components/broadcast_modal.vue) (documented with broadcasts) | - |

Note: `main_modals.vue` calls `fetchMyStationInfo()` in `onMounted`, i.e. a `GET /freedata/station/<mycall>-<myssid>` at startup (with whatever `mycall` is in the store at that time).

---

## 4. Settings

### 4.1 Storage model

[settingsStore.js](../src/store/settingsStore.js) exports a plain `reactive()` object (not a Pinia store):

```
settingsStore = { local: {...}, remote: {...} }
```

| Part | Persisted where | Loaded | Saved |
|---|---|---|---|
| `settings.local` | Browser `localStorage["localConfig"]` (JSON) | Module load: stored JSON deep-merged over `defaultConfig.local` (missing keys get their default; unreadable data falls back to the defaults) | Automatically by a deep `watch` on `settingsStore.local` -> `saveLocalSettingsToConfig()` on every change (errors caught and logged) |
| `settings.remote` | Server `config.ini` | Starts as a deep copy of `defaultConfig.remote`; `getRemote()` -> `getConfig()` (`GET /config`); another tab's save -> `refreshRemote()` | `onChange()` -> `setConfig(changed settings only)` (`POST /config`) |

GUI-only (`local`) keys: `spectrum`, `wf_theme`, `enable_sys_notification`, `grid_layout`, `grid_preset`, `grid_enabled`, `language`, `colormode`. Only `language`, `colormode` and `wf_theme` are edited in the settings screen; the grid keys are used by the dashboard.

Server-side keys exposed in the GUI but stored in `config.ini`: `GUI.auto_run_browser` and `GUI.distance_unit` (despite the GUI name, they live in `remote`).

### 4.2 Load / save flow

- **`getRemote()`**: `GET /config` only; it never POSTs. On success replaces `settingsStore.remote`, keeps a copy of the config as the server sent it (`serverConfig`, the base for the next save), converts `STATION.callsign_blacklist` from array to a newline-joined string (for the textarea) and marks the config as loaded. On failure (`undefined`) it keeps the current values, which are the defaults until the first successful load.
- **`onChange()`**:
  - If no config has been loaded from the server yet, it does **not** POST. It shows a "Settings not saved: configuration not loaded from server yet" warning toast and calls `getRemote()`. This prevents the GUI defaults (for example `mygrid: ""`) from overwriting the server config.
  - Otherwise it deep-copies `remote`, converts `callsign_blacklist` in the copy back to an array (split on `\n`, trim, drop empties; non-arrays become `[]`), drops `FREQUENCIES` (the presets are saved on their own) and POSTs only the settings that differ from `serverConfig` (`changedSettings()`); if none differ, nothing is posted. The server merges them into the stored config and answers with the whole config, other tabs' changes included; `settingsStore.remote` and `serverConfig` are replaced with it and the blacklist re-joined.
  - On failure, api.js shows an error toast with the server's message (for example 400 "Invalid configuration") and `onChange()` reloads the config with `getRemote()`, so the form shows what the server actually stored.
- **When the POST happens**: every settings input uses `@change` (fires on blur/select, not on each keystroke). There is **no debounce**; each change posts the settings changed since the last config received (normally just the one edited).
- **Several tabs or clients**: after a save that changed something, the server sends `{"type":"config","config":"changed"}` on `/events`. Every open tab then calls `refreshRemote()`: `GET /config` and `mergeRemoteConfig()`, which takes over the new value of every setting the tab has not changed itself since it last received the config, so an edit in progress there is kept. Together with the partial saves, two tabs no longer undo each other's changes (on 2026-11-20 an older tab put an old call sign back when the SSID was changed in it). Checked by hand with two tabs on 2026-11-26.
- **Number fields** (`NETWORK.modemport`, `RIGCTLD.port`, `FLRIG.port`, `QSO_LOGGING.adif_udp_port`) use `@focus="rememberNumber(...)"` and `@change="onNumberChange(...)"` instead of plain `onChange`. A cleared or non-numeric field (`v-model.number` gives `""`) is restored to the value remembered on focus (or reloaded with `getRemote()` if there is none) and nothing is posted. Valid values are rounded to an integer and clamped to the input's `min`/`max` before `onChange()`. The helper lives in `settingsStore.js` and is shared by `settings_modem.vue`, `settings_hamlib.vue`, `settings_flrig.vue` and `settings_chat.vue`.
- **Callers of `getRemote()`**: `main.js` at startup, `loadAllData()` (`/states` socket open, `hello-client` event, modem `started`/`restarted` events, every left-navbar click), `onChange()` (config not loaded yet, or save failed), `settings_station.vue` to revert an invalid callsign, and the number-field handler when there is no previous value.
- **Server side** ([../freedata_server/api/config.py](../../freedata_server/api/config.py) `post_config`): merges a partial config into the stored one, then validates `STATION.mycall` and `STATION.mygrid` of the merged result (400 "Invalid configuration" if either is invalid) and keeps Explorer and PSK Reporter reporting off while encryption is in use; returns early without writing (and without the `config changed` event) if the result equals the current config; otherwise writes `config.ini` (type-checked against `config_types`, raising `ValueError` on a type mismatch), sends the `config changed` event and **queues a modem restart** (`modem_service.put("restart")`) when any section other than `GUI` differs from the stored config. Changes that only touch `GUI.*` (`distance_unit`, `auto_run_browser`) or `STATION.enable_log_to_temp` / `STATION.respond_to_cq` are written without a restart; the temp-folder log is started or stopped at once and the new path goes out in the state event (`temp_log_file`).
- The Modem tab shows a red notice that changes restart the server/modem, and offers a "Reload" button (`stopModem()` then `startModem()` after 5 s).

### 4.3 Per-component field tables

Path = `settingsStore` path. "Server" column cross-checks against [config.ini.example](../../freedata_server/config.ini.example) and `config_types` in [config.py](../../freedata_server/config.py) (all `remote` keys used by the GUI exist there).

#### [settings_station.vue](../src/components/settings_station.vue) - Station

| Field | Path | Input / validation |
|---|---|---|
| Callsign | `remote.STATION.mycall` | text, displayed uppercase; on change: uppercased, `validateCallsignWithoutSSID()`; valid -> `onChange`, invalid -> `getRemote()` (silently reverts) |
| SSID | `remote.STATION.myssid` | select 0-15, `v-model.number` |
| Grid locator | `remote.STATION.mygrid` | text, maxlength 6; regex `^[A-Ra-r]{2}[0-9]{2}([A-Xa-x]{2})?$`, normalised (`JN48ea`) then `onChange`; invalid -> `alert()` and the field is reverted to the last valid value (remembered on focus), so the invalid value never reaches the store or the server |
| IARU region | `remote.STATION.iaru_region` | select 0-3, `v-model.number`; 0 = not set (all regions). Encrypted messages are not sent on the amateur bands of this region |
| Respond to CQ | `remote.STATION.respond_to_cq` | switch, `onChange`. Off: received CQs are not answered with QRV (the caller is still listed as heard). Read by the server at every CQ, so it applies at once without a modem restart |
| Enable callsign blacklist | `remote.STATION.enable_callsign_blacklist` | switch |
| Debug logging | `remote.STATION.enable_debug_log` | switch, `onChange`; applied at once without a modem restart |
| Also log into a file in the temp directory | `remote.STATION.enable_log_to_temp` | switch, `onChange`; applied at once without a modem restart. While the log is on, its path (`state.temp_log_file`) is shown next to the switch. Starting the server with `--log-to-temp` or `FREEDATA_LOG_TO_TEMP` turns this setting on |
| Callsign blacklist | `remote.STATION.callsign_blacklist` | textarea, one call or regular expression per line, case-insensitive (string in GUI, list on server; the server refuses an invalid expression) |

#### [settings_gui.vue](../src/components/settings_gui.vue) - GUI

| Field | Path | Input / action |
|---|---|---|
| Language | `local.language` | select from `availableLanguages` ([i18n.js](../src/js/i18n.js)); `i18next.changeLanguage()` |
| Colour mode | `local.colormode` | select `light` / `dark` / `auto`; `applyColorMode()` sets `data-bs-theme` |
| Waterfall theme | `local.wf_theme` | select 0-9 (`v-model.number`, stored as a number like its default), `setColormap()` |
| Auto-launch browser | `remote.GUI.auto_run_browser` | switch, `onChange` |
| Distance unit | `remote.GUI.distance_unit` | select `km` / `mi` / `nm`, `onChange`. When the component is created, a value that is not one of these three is set to `km` locally (not posted) |

#### [settings_chat.vue](../src/components/settings_chat.vue) - Chat / logging

| Field | Path | Input / validation |
|---|---|---|
| Message auto repeat | `remote.MESSAGES.enable_auto_repeat` | switch |
| Common encryption key | `remote.MESSAGES.enable_common_key` | switch; turning it on needs the legal confirmation. When on, a key field (password input, *Generate*, *Save key*, *Forget key*) and the key fingerprint; the key goes to `/freedata/encryption/common-key`, not to the config |
| ADIF UDP logging | `remote.QSO_LOGGING.enable_adif_udp` | switch |
| ADIF UDP host | `remote.QSO_LOGGING.adif_udp_host` | text |
| ADIF UDP port | `remote.QSO_LOGGING.adif_udp_port` | number, `min=1025 max=65534`, enforced by the number-field handler (4.2) |
| Wavelog logging | `remote.QSO_LOGGING.enable_adif_wavelog` | switch |
| Wavelog host | `remote.QSO_LOGGING.adif_wavelog_host` | text |
| Wavelog API key | `remote.QSO_LOGGING.adif_wavelog_api_key` | password input (`autocomplete="off"`) with a show/hide eye button |

#### [settings_rigcontrol.vue](../src/components/settings_rigcontrol.vue) - Radio control

| Field | Path | Input |
|---|---|---|
| Rig control type | `remote.RADIO.control` | select `disabled` / `serial_ptt` / `rigctld` / `rigctld_bundle` / `flrig` |

Sub-tabs are always all visible regardless of the selected control type (only part of the Hamlib tab is conditional).

#### [settings_hamlib.vue](../src/components/settings_hamlib.vue) - Hamlib

Always visible:

| Field | Path | Input |
|---|---|---|
| Rigctld host | `remote.RIGCTLD.ip` | text |
| Rigctld port | `remote.RIGCTLD.port` | number, `min=1 max=65535`, number-field handler (4.2) |
| Enable VFO | `remote.RIGCTLD.enable_vfo` | switch |

Visible only when `RADIO.control == "rigctld_bundle"` (`d-none` otherwise):

| Field | Path | Input / options |
|---|---|---|
| Radio model | `remote.RADIO.model_id` | select, number; `0` = ignore, plus hard-coded Hamlib model list |
| Radio port | `remote.RADIO.serial_port` | select from `serialStore.serialDevices` |
| Custom radio port | `remote.RADIO.serial_port` | text (same key as above), id `hamlibCustomSerialPort`, placeholder "e.g. /dev/ttyUSB0 or COM3" |
| Serial speed | `remote.RADIO.serial_speed` | select `0` (ignore), 1200-115200, number |
| Data bits | `remote.RADIO.data_bits` | select `0` (ignore), 7, 8 |
| Stop bits | `remote.RADIO.stop_bits` | select `0` (ignore), 1, 2 |
| Serial handshake | `remote.RADIO.serial_handshake` | select `ignore`, `None` |
| PTT device port | `remote.RADIO.ptt_port` | select from `serialStore` |
| PTT type | `remote.RADIO.ptt_type` | `ignore`, NONE, RIG (CAT), DTR, RTS, PARALLEL, CM108: the Hamlib PTT types. `USB` and `MICDATA`, offered before, are not Hamlib types (rigctld used NONE, so nothing keyed); the server changes them to RIG |
| PTT mode | `remote.RADIO.ptt_mode` | `ignore`, TX, TX_MIC, TX_DATA |
| DCD | `remote.RADIO.serial_dcd` | `ignore`, NONE, RIG, DSR, CTS, CD, PARALLEL |
| DTR | `remote.RADIO.serial_dtr` | `ignore`, OFF, ON |
| RTS | `remote.RADIO.serial_rts` | `ignore`, OFF, ON |
| Rigctld command | (none) | disabled text input; copy button has no handler |
| Custom arguments | `remote.RIGCTLD.arguments` | text |

#### [settings_serial_ptt.vue](../src/components/settings_serial_ptt.vue) - Serial PTT

| Field | Path | Input |
|---|---|---|
| PTT COM port | `remote.RADIO.ptt_port` | select from `serialStore` |
| Custom PTT port | `remote.RADIO.ptt_port` | text (same key), id `serialPttCustomPort`, placeholder "e.g. /dev/ttyUSB0 or COM3" |
| PTT via DTR | `remote.RADIO.serial_dtr` | `ignore` (Disabled), `OFF` (LOW), `ON` (HIGH) |
| PTT via RTS | `remote.RADIO.serial_rts` | same options |

`ptt_port`, `serial_dtr`, `serial_rts` are shared with the Hamlib tab.

#### [settings_flrig.vue](../src/components/settings_flrig.vue) - flrig

| Field | Path | Input |
|---|---|---|
| flrig host | `remote.FLRIG.ip` | text |
| flrig port | `remote.FLRIG.port` | number, `min=1 max=65535`, number-field handler (4.2) |

#### [settings_modem.vue](../src/components/settings_modem.vue) - Modem / audio

| Field | Path | Input / validation |
|---|---|---|
| Reload modem | - | button: `stopModem()` then `startModem()` after 5 s |
| Modem port | `remote.NETWORK.modemport` | number, `min=1025 max=65534`, number-field handler (4.2) |
| Modem host | `remote.NETWORK.modemaddress` | select `127.0.0.1` / `localhost` / `0.0.0.0` |
| Audio input | `remote.AUDIO.input_device` | select from `audioStore.audioInputs` (`device.id`) |
| Audio output | `remote.AUDIO.output_device` | select from `audioStore.audioOutputs` |
| RX audio level | `remote.AUDIO.rx_audio_level` | range -30..20 |
| TX audio level | `remote.AUDIO.tx_audio_level` | range -30..20 |
| RX auto level | `remote.AUDIO.rx_auto_audio_level` | switch |
| RX buffer | `remote.AUDIO.rx_buffer_ms` | select Default (0 = 200) / 100 / 300 / 400 / 500 / 750 / 1000 ms |
| TX auto level | `remote.AUDIO.tx_auto_audio_level` | switch |
| TX delay | `remote.MODEM.tx_delay` | select 0-1000 ms in 50 ms steps |
| Maximum bandwidth | `remote.MODEM.maximum_bandwidth` | select 250 / 500 / 1700 / 2438 Hz |
| Enable FSK modes | `remote.MODEM.enable_fsk` | switch |
| Enable higher code rates | `remote.MODEM.enable_high_rate` | switch |

#### [settings_web.vue](../src/components/settings_web.vue) - Web / Explorer

| Field | Path | Input |
|---|---|---|
| Publish to explorer | `remote.STATION.enable_explorer` | switch |
| Report heard stations to PSK Reporter | none, server runtime state | switch; reads `GET /modem/pskreporter` on mount, writes `POST /modem/pskreporter` on change and shows the state the server returns (`encryptionStore.pskreporter`). Not part of the config, so it is off after every server start |

While encryption is in use (`blocked_by_encryption` from `GET /modem/pskreporter`), both switches
are disabled and a note explains why. `encryptionHandler.js` reloads the config and the PSK
Reporter state after turning station encryption or the common key setting on or off, because the
server switches both off.

#### [settings_exp.vue](../src/components/settings_exp.vue) - Experimental

| Field | Path | Input |
|---|---|---|
| Ring buffer | `remote.EXP.enable_ring_buffer` | switch |
| VHF | `remote.EXP.enable_vhf` | switch |
| Group chat | `remote.EXP.enable_groupchat` | switch (also shows/hides the Broadcasts nav item) |

#### [settings_url.vue](../src/components/settings_url.vue) - Links

No settings; buttons open external sites with `window.open(url, "_blank")` (website, wiki, explorer map, statistics, GitHub, Discord).

### 4.4 Server keys not editable in the GUI

`STATION.ssid_list`, `STATION.enable_stats`, `RIGCTLD.path`, `RIGCTLD.command`, `MODEM.enable_morse_identifier`, `NETWORK.allowed_hosts`, the whole `SOCKET_INTERFACE` and `CHANNEL` sections (`FREQUENCIES` is edited in the dashboard's frequency selection, not here). They round-trip unchanged through `GET`/`POST /config`. (`STATION.enable_stats` is in the GUI `defaultConfig` as `false`.)

### 4.5 serialStore ([serialStore.js](../src/store/serialStore.js))

Pinia store with `serialDevices` and `loadSerialDevices()` (`getSerialDevices()`, `GET /devices/serial`). On empty/failed response it uses a placeholder `{description: "No devices received from modem", port: "ignore"}`; it always appends `{description: "-- ignore --", port: "ignore"}` if no `ignore` entry exists. Loaded from `loadAllData()`.

---

## 5. Footer and navbar indicators

### Left navbar health button

| Visual | Source |
|---|---|
| Spinner instead of `bi-activity` icon | `state.is_network_traffic` (reference-counted in `apiRequest()` in [api.js](../src/js/api.js); stays on until the last concurrent request finishes) |
| Background colour | `getOverallHealth()` ([eventHandler.js](../src/js/eventHandler.js)): +5 not connected, +3 modem not running, +2 `radio_status === false`. `> 4` red, `2..4` yellow, `< 2` none |

`getOverallHealth()` also writes state (sets `is_modem_running` and `radio_status` to `false` when disconnected) and is called directly from the template.

Chat / Broadcast badges: `chat.totalUnreadMessages`, `broadcast.totalUnreadMessages`.

### Footer ([main_footer_navbar.vue](../src/components/main_footer_navbar.vue))

| Indicator | Source | Display |
|---|---|---|
| PTT (`bi-broadcast-pin`) | `state.ptt_state` | red when true |
| Modem busy (`bi-cpu`) | `state.busy_state` | red when true |
| Temp-folder log (`bi-journal-text`) | `state.temp_log_file` | green with "Logging also to <path>" in its tooltip while the server's temp-folder log is on, grey otherwise (Settings, Station) |
| Frequency (lg+ only) | `state.frequency / 1000` | "N kHz"; red while `state.encryption_band_blocked` (an encrypted message was held back on an amateur band) |
| Speed level (lg+ only) | `state.speed_level` 0-7 | `bi-reception-0..4` icon; the high-rate levels 5, 6, 7 show the bars of their fallback levels 1, 2, 3 |
| Total bytes (lg+ only) | `state.arq_total_bytes` | number |
| Direction | `state.arq_is_receiving` | "from" / "to" |
| DX callsign | `state.dxcallsign` | or `-----` |
| Progress bar | `state.arq_transmission_percent`, `arq_bytes_per_minute`, `arq_bits_per_second` | "% [ bpm / bps ]" (mobile: % only) |

---

## 6. Known issues

Observed in code; not runtime-verified unless stated.

1. **Every non-GUI setting change restarts the modem.** `POST /config` queues a restart whenever a section other than `GUI` changed (server side, [config.py](../../freedata_server/api/config.py)); GUI-only keys, the temp-folder log switch and Respond to CQ do not restart. There is no debounce or batching; each `@change` posts the changed settings at once, and the resulting `restarted` event runs `loadAllData()` again.
2. **Config reloads are frequent.** `getRemote()` no longer POSTs, but it still runs through `loadAllData()` on every `/states` (re)connect, on modem `started`/`restarted` and on every left-navbar click, so the full config (and messages, devices, radio status) is re-fetched each time.
3. **Unreachable or dead UI**: the station info button in the left navbar is hard-coded `disabled`, so `#stationInfoModal` cannot be opened from the UI; the callsign buttons that would open `#dxStationInfoModal` are disabled too. The Hamlib "Rigctld command" field is disabled and never filled, and its copy button has no handler.
4. **Shared keys across tabs**: `RADIO.ptt_port`, `serial_dtr` and `serial_rts` are edited both in Hamlib and in Serial PTT, with different labels (`OFF`/`ON` vs `LOW`/`HIGH`). `RADIO.serial_port` / `ptt_port` each have both a select and a free-text input bound to the same key.
5. **Invalid callsign revert depends on the server.** `validateCall()` reverts an invalid callsign by calling `getRemote()`. If that GET fails, the invalid value stays in the store; the next save is then rejected by the server (400, shown as a toast) and the config is reloaded.
6. **Number fields**: only the four port fields use the shared `rememberNumber` / `onNumberChange` helper; other numeric values are selects or ranges and are not covered.
