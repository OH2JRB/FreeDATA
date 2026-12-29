# FreeDATA GUI architecture

This page covers how the Vue 3 GUI is built, how it boots, how it finds and talks to the FreeDATA server (REST and WebSocket), the shared state stores, and where the GUI and the server disagree.

Server-side reference: [freedata_server/docs/api.md](../../freedata_server/docs/api.md). Component-level docs live next to this file (for example [dashboard-grid.md](dashboard-grid.md) and [screens-and-settings.md](screens-and-settings.md)).

---

## 1. Tech stack and build

### 1.1 Runtime dependencies

From [package.json](../package.json), except `@vue/devtools-api` (listed there, not imported in `src/`). "Used in" lists the files that import the package (found by grepping `src/`).

| Package | Used for | Used in |
|---|---|---|
| `vue` | UI framework (Vue 3, Composition API and `<script setup>`) | everywhere |
| `pinia` | State stores | [src/store/](../src/store/), most components |
| `i18next`, `i18next-vue` | Translations, `$t()` in templates | [i18n.js](../src/js/i18n.js), [main.js](../src/main.js) |
| `bootstrap` | CSS, plus JS `Tooltip`, `Popover`, `Toast`, `Modal` | [App.vue](../src/App.vue), [popupHandler.js](../src/js/popupHandler.js), components |
| `bootstrap-icons` | Icon font (`bi-*` classes) | [App.vue](../src/App.vue) |
| `@popperjs/core` | Not imported directly. Peer dependency of Bootstrap's tooltips/popovers | none |
| `chart.js`, `vue-chartjs` | Charts (speed, SNR, scatter, beacon history). `Filler` is registered globally in `main.js` | `chat_screen.vue`, `grid_active_stats.vue`, `grid_scatter.vue`, `grid_stats_chart.vue`, `main_modals.vue` |
| `chartjs-plugin-annotation` | Chart annotations | `chat_screen.vue` |
| `gridstack` | Draggable dashboard grid | `dynamic_components.vue` |
| `d3`, `topojson-client` | Station map rendering | `grid_stations_map.vue` |
| `qth-locator` | Maidenhead locator to lat/lon and distance | `grid_stations_map.vue`, `grid_active_heard_stations.vue` |
| `marked` | Markdown rendering of chat/broadcast text | chat and broadcast message components |
| `dompurify` | Sanitising user input / rendered HTML; shown messages through [sanitize.js](../src/js/sanitize.js) | chat and broadcast components |
| `js-image-compressor` | Shrinking image attachments before sending | `chat_new_message.vue` |
| `vuemoji-picker` | Emoji picker | `chat_new_message.vue` |
| `uuid` | Unique DOM ids for toasts (`v4()`), version `^14` | [popupHandler.js](../src/js/popupHandler.js) |

### 1.2 Dev dependencies and scripts

Dev dependencies: `vite` and `@vitejs/plugin-vue` (build and dev server), `eslint`, `eslint-plugin-vue`, `globals`, `@cyclonedx/cyclonedx-npm` (SBOM). Vite needs Node `^20.19` or `>=22.12`. `package.json` has `"type": "module"`.

| Script | Command | Notes |
|---|---|---|
| `npm run serve` | `vite` | Dev server with hot reload at `http://localhost:8080/gui/`. Port 8080 is set in `vite.config.js`, which the URL logic in 3 relies on |
| `npm run build` | `vite build` | Writes the production bundle to `dist/`. Installs nothing: run `npm ci` first, as the install scripts and release workflows do |
| `npm run preview` | `vite preview` | Serves the built `dist/` locally (without the FreeDATA server) |
| `npm run lint` | `npx eslint .` | Uses [eslint.config.js](../eslint.config.js) |
| `npm run sbom` | `cyclonedx-npm --omit dev ... --output-file freedata-gui.cdx.json` | CycloneDX bill of materials of the runtime dependencies |

The commands in [README.md](README.md#development) and [../README.md](../README.md) use these scripts.

### 1.3 Build configuration

- [vite.config.js](../vite.config.js): `base: "/gui/"`, so every asset URL in the built `index.html` is prefixed with `/gui/`; the `@ -> src` alias; dev server port 8080; `chunkSizeWarningLimit: 2000` (kB), because the main screen and the lazily loaded map data are large chunks on purpose.
- The build was moved from Vue CLI (webpack) to Vite, which removed the old webpack dev-server toolchain and all `npm audit` findings it carried. Vite builds for its default modern browser target; `browserslist` in `package.json` is not used.
- [jsconfig.json](../jsconfig.json) declares the `@/* -> src/*` alias for editors; `vite.config.js` declares it for the build. Code uses it (`@/js/i18n`, `@/js/api`, `@/js/mobile_devices`).
- [index.html](../index.html) (in `freedata_gui/`, as Vite requires): loads `/src/main.js` as a module script; favicons and icons use root paths (`/favicon.ico`), which Vite prefixes with the base;  `manifest.json` link, iOS web-app meta tags, and an inline script that writes `window.visualViewport.height` (or `innerHeight`) into the CSS variable `--app-height` on resize, orientation change and `DOMContentLoaded`.
- [public/manifest.json](../public/manifest.json): PWA manifest (`display: standalone`, `start_url: "."`, 192/512 px icons). No service worker is registered.
- [src/styles.css](../src/styles.css): global styles. Disables body scrolling, applies safe-area insets, centres text in progress bars, sticky table headers, emoji-picker sizing and a `.force-gpu` helper.

### 1.4 Linting

[eslint.config.js](../eslint.config.js) uses only `eslint-plugin-vue`'s `flat/base` config (`flat/recommended` is commented out because of unresolved errors). Two rules are set: `vue/no-unused-vars: error`, `vue/multi-word-component-names: warn`. Browser globals are enabled. No JavaScript rule set (such as `@eslint/js`) is applied. The `ignores` list sits in the same object as `rules`, so in flat config it only limits that object; it is not a global ignore.

### 1.5 How the server serves the build

[server.py](../../freedata_server/server.py) mounts the first existing directory of this list at `/gui` with `StaticFiles(html=True)`:

1. `<freedata_server>/gui` (Nuitka standalone build)
2. `<freedata_server>/../freedata_gui/dist` (pip install / repo layout)
3. `../freedata_gui/dist`, `freedata_gui/dist`, `FreeDATA/freedata_gui/dist` (cwd-relative fallbacks)

If none exists, the server logs a warning and runs API-only. When a GUI directory exists and `GUI.auto_run_browser` is true, `main()` opens `http://<modemaddress>:<modemport>/gui` after 2 s. The GUI build's `base: "/gui/"` matches this mount point.

---

## 2. App bootstrap

### 2.1 [main.js](../src/main.js)

1. `Chart.register(Filler)` (global Chart.js plugin).
2. `createApp(App)`, `app.use(I18NextVue, { i18next })`.
3. `app.use(pinia)` with the shared instance from [store/index.js](../src/store/index.js), then `app.mount("#app")`.
4. Local (browser) settings are applied straight away, without waiting for the server:
   - `i18next.changeLanguage(settings.local.language)`,
   - `applyColorMode(settings.local.colormode)` (sets `data-bs-theme` on `<html>`; `"auto"` follows `prefers-color-scheme`, `""` becomes `light`).
5. `getRemote().finally(() => initConnections())`: load the server config (GET only), then open the four WebSockets whether or not the load succeeded. `getModemState()` is no longer called here; opening the `/states` socket runs `loadAllData()`, which fetches it.

There is a single Pinia instance. [store/index.js](../src/store/index.js) creates it, `main.js` installs it into the app, and every JS module (`api.js`, `eventHandler.js`, `event_sock.js`, `stationHandler.js`, other handlers) and every component calls `setActivePinia(pinia)` / `useXStore(pinia)` with the same object.

### 2.2 [App.vue](../src/App.vue)

Imports `styles.css`, Bootstrap CSS and Bootstrap Icons. Renders `<Suspense>` with `main_screen.vue` (async component) as default and `main_loading_screen.vue` as fallback. On mount it:

- sets `<html lang>` to `i18next.language` and keeps it in sync through i18next's `languageChanged` event (the listener is removed on unmount);
- sets `data-bs-theme="light"` only if no theme is set yet (`applyColorMode()` in `main.js`, called right after mount, sets the stored colour mode);
- creates the delegated Bootstrap `Tooltip` on `document.body` and the delegated `Popover` on `document.documentElement` (`<html>`). Bootstrap allows one component instance per element, so the two delegates live on different elements. These two delegates are the only tooltip/popover set-up in the app; components no longer create their own.

### 2.3 i18n ([i18n.js](../src/js/i18n.js))

- `import.meta.glob("../locales/*.json", { eager: true, import: "default" })` bundles every JSON file in [src/locales/](../src/locales/) at build time.
- Each key (`../locales/en_English.json`) is matched with `/\/([^/_]+)_([^/.]+)\.json$/i`: the part before the first `_` is the language code, the rest is the display name. Files that do not match are skipped.
- Each file becomes `resources[iso] = { translation: <json> }` and is pushed to the exported `availableLanguages` array (`{iso, name}`), which the GUI settings use for the language picker.
- `i18next.init({ lng: "en", fallbackLng: "en", resources })`. `main.js` then switches to `settings.local.language`.

Current locale files:

| File | Code | Name |
|---|---|---|
| `cz_Čeština.json` | `cz` | Čeština |
| `de_Deutsch.json` | `de` | Deutsch |
| `en_English.json` | `en` | English |
| `it_Italiano.json` | `it` | Italiano |
| `nl_Nederlands.json` | `nl` | Nederlands |
| `no_Norsk.json` | `no` | Norsk |

To add a language, drop a `<code>_<Name>.json` file into `src/locales/` and rebuild. The code is used as-is (Czech uses `cz`, not the ISO 639-1 `cs`).

---

## 3. Finding the server

The GUI always talks to the host it was loaded from. There is no configurable server address (the unused `settingsStore.local.host` and `port` defaults were removed; values saved by older versions stay in `localStorage` and are ignored).

REST ([api.js](../src/js/api.js), `buildURL`):

```js
const { protocol, hostname, port } = window.location;
const adjustedPort = port === "8080" ? "5000" : port;
return `${protocol}//${hostname}:${adjustedPort}${endpoint}`;
```

WebSocket ([event_sock.js](../src/js/event_sock.js), `connect`):

```js
const wsProtocol = protocol === "https:" ? "wss:" : "ws:";
const adjustedPort = port === "8080" ? "5000" : port;
new WebSocket(`${wsProtocol}//${hostname}:${adjustedPort}/${endpoint}`);
```

Consequences:

- In production the page is `http://host:5000/gui/`, so calls go to `http://host:5000/...`.
- In development (`npm run serve` on port 8080) calls are redirected to port 5000 on the same hostname. If port 8080 is taken, Vite falls back to another port (8081, ...); then, or if the server runs on a port other than 5000, the dev GUI cannot reach it. There is no dev-server proxy in `vite.config.js`; the server accepts the cross-port calls because the page's origin has the same host name (`request_guard.py`). A GUI served from another host name must be listed in `NETWORK.allowed_hosts`.
- Behind a reverse proxy on a default port, `window.location.port` is `""` and the URL becomes `http://host:/...`, which browsers treat as the default port.

---

## 4. Data flow

```mermaid
flowchart LR
  subgraph Server[freedata_server]
    REST[REST routes]
    EV["/events"]
    ST["/states"]
    FFT["/fft"]
    AUD["/audio_rx"]
  end
  subgraph GUI
    API[api.js]
    ES[event_sock.js]
    EH["eventHandler.js (eventDispatcher, stateDispatcher, loadAllData)"]
    WF[waterfallHandler.js]
    AS[audioStreamHandler.js]
    MH[messagesHandler.js]
    BH[broadcastsHandler.js]
    RH[radioHandler.js]
    S[(stateStore)]
    C[(chatStore)]
    B[(broadcastStore)]
    A[(audioStore)]
    SE[(serialStore)]
    SET[(settingsStore)]
    COMP[Vue components]
  end
  COMP -->|actions| API
  API <-->|fetch| REST
  EV --> ES --> EH
  ST --> ES
  FFT --> ES --> WF --> COMP
  AUD --> ES --> AS --> COMP
  EH --> S
  EH -->|loadAllData| API
  API --> MH --> C
  API --> BH --> B
  RH --> S
  API --> S
  A --> COMP
  SE --> COMP
  SET <--> API
  S --> COMP
  C --> COMP
  B --> COMP
```

---

## 5. WebSocket connections ([event_sock.js](../src/js/event_sock.js))

`initConnections()` opens the first three sockets, each with its own dispatcher. `/audio_rx` is opened by `openAudioStream(dispatcher)` only while the Audio Stream widget plays, and closed (without reconnecting) by the `close()` of the handle it returns:

| Endpoint | Dispatcher | Frame format | Notes |
|---|---|---|---|
| `/states` | `stateDispatcher` ([eventHandler.js](../src/js/eventHandler.js)) | JSON text | Modem and radio state snapshots |
| `/events` | `eventDispatcher` ([eventHandler.js](../src/js/eventHandler.js)) | JSON text | PTT, scatter, modem lifecycle, ARQ, frames, logging, DB changes |
| `/fft` | `addDataToWaterfall` ([waterfallHandler.js](../src/js/waterfallHandler.js)) | JSON array text | `JSON.parse`, ignored unless an array, then `addData()` on every registered `Spectrum` instance |
| `/audio_rx` | `RxAudioPlayer.push` ([audioStreamHandler.js](../src/js/audioStreamHandler.js)), via `grid_audio.vue` | binary | `binaryType = "arraybuffer"` (set for any endpoint containing `"audio"`). Only while listening; see [dashboard-grid.md](dashboard-grid.md#7-rx-audio-playback) |

Per-socket handlers:

- **open**: logs. Only the `/states` socket then sets `stateStore.modem_connection = "connected"` and calls `loadAllData()`, so a fresh start or a server restart loads the data once, not once per socket.
- **message**: `dispatcher(event.data)`.
- **error**: `connectionFailed(endpoint, event)` sets `stateStore.modem_connection = "disconnected"` only for the control sockets (`states`, `events`). Errors on `/fft` or `/audio_rx` are logged and do not change the connection state.
- **close**: logs the code and calls `connect(endpoint, dispatcher)` again after a fixed 1000 ms. No backoff, no cap; each socket reconnects independently. An `/audio_rx` socket whose handle was closed is not reconnected.
- **fft watchdog**: every 2 s the `/fft` socket checks when it last got data. If the modem runs (`state.is_modem_running`) and nothing came for 10 s (`FFT_STALL_MS`), it closes the socket, which reconnects it. This keeps the waterfall from staying frozen if the server stops sending to an open socket.

`modem_connection` is a display value (navbar, startup check, `getOverallHealth()`). REST calls in `api.js` do not depend on it (see 7.1).

### 5.1 `loadAllData()`

Runs when the `/states` socket opens, on `hello-client` (never sent, see 8.4), on modem `started`/`restarted` events, and on clicks in the left navbar.

1. `await getModemState()` (`GET /modem/state`). The full state comes back to this client only (the server no longer pushes it to every `/states` client), so `loadAllData()` passes it to `stateDispatcher` like a pushed `state` frame.
2. `getSysInfo()` -> `stateStore.api_version`, `modem_version`, `os_info`, `python_info`.
3. `audioStore.loadAudioDevices()`, `serialStore.loadSerialDevices()`.
4. `getFreedataQueue()` for the queue tab's badge.
5. `await getRadioStatus()` (result discarded).
6. `getRemote()` (config reload, `GET /config` only, see 6.7).
7. `getOverallHealth()` (result discarded).
8. `getFreedataMessages()` -> chat store.
9. `getFreedataDomains()`, `getFreedataBroadcastsPerDomain(broadcast.selectedDomain)` -> broadcast store.
10. `processRadioStatus()` -> another `GET /radio` and writes `mode`, `frequency`, `rf_level`, `tuner`.

### 5.2 `/states` handling (`stateDispatcher`)

| `type` | stateStore fields written |
|---|---|
| `state` or `state-change` | `modem_connection = "connected"`, `busy_state <- is_modem_busy`, `channel_busy <- channel_busy` (`true` while the channel is busy), `is_codec2_traffic`, `is_modem_running`, `dbfs_level = round(audio_dbfs)`, `dbfs_level_percent = round(10^(audio_dbfs/20) * 100)`, `radio_status`, `channel_busy_slot`, `beacon_state <- is_beacon_running`, `away_from_key <- is_away_from_key`, `rx_audio_loss` (only when sent), `temp_log_file` (`""` when the temp-folder log is off), the PSK Reporter switch in `encryptionStore.pskreporter.enabled <- is_pskreporter_enabled` (when a boolean), `activities = Object.entries(activities).reverse()`, then `build_HSL()` merges received activities into `heard_stations` (one entry per `origin`, newest timestamp wins, sorted newest first) |
| `radio-change` or `radio` | `s_meter_strength_raw = round(s_meter_strength)`, `s_meter_strength_percent = round(10^(s/20) * 100)`, `radio_status`, `frequency <- radio_frequency`, `amateur_band <- radio_amateur_band` (leaving the amateur bands also clears `encryption_band_blocked`), `mode <- radio_mode`, `swr_raw = radio_swr.toFixed(2)`, `swr_percent = swr/6*100` if `0 <= swr <= 6` else `0`, `tuner <- radio_tuner`, `rf_level = round(radio_rf_level/5)*5` |

Other `type` values are ignored.

### 5.3 `/events` handling (`eventDispatcher`)

Checked in this order; the first match returns.

| Match | Action |
|---|---|
| `data.scatter !== undefined` | `stateStore.scatter = JSON.parse(data.scatter)` |
| `data["message-db"] === "changed"` | `getFreedataDomains()`, `getFreedataBroadcastsPerDomain(selectedDomain)`, `getFreedataMessages()` (which also updates the chat store), `getFreedataQueue()`, `loadEncryptionStatus(chat.selectedCallsign)`. `message_id` is ignored |
| `data.ptt` is `true`/`false` | `stateStore.ptt_state = data.ptt` |
| `data.freedata_server ?? data.modem` is `started` / `stopped` / `restarted` / `failed` | Toasts; `started` and `restarted` also call `loadAllData()`; `stopped` and `restarted` clear the ARQ role fields. The server sends `{"freedata_server": ...}`; the `modem` key is kept for older servers |
| `type: "config"`, `config: "changed"` | Another tab or client saved the config: `refreshRemote()` takes over its values for the settings this tab has not changed itself (6.7). No toast |
| `type: "hello-client"` | Toast "connected to server", `modem_connection = "connected"`, `loadAllData()`. **The server never emits `hello-client`** |
| `type: "message-logging"` with `endpoint` `wavelog` or `udp` | Success or warning toast with `data.message` (escaped) |
| `type: "frame-handler"`, `received` = `CQ`, `QRV`, `PING`, `PING_ACK` | Toast with `dxcallsign`, `snr` and (except PING) `gridsquare`, all escaped. Other frame types are logged as `unknown event data received: <received>`. No store writes |
| `type: "encryption"` | `key_required`: warning toast and the encryption dialog for that station. `amateur_band`: `encryption_band_blocked = true` and a red toast |
| `type: "arq"` with `arq-transfer-outbound` | See table below. Sets `arq_is_receiving = false` first |
| `type: "arq"` with `arq-transfer-inbound` | See table below. Sets `arq_is_receiving = true` first |

Every `arq` event also updates `arq_role` (`"ISS"` outbound, `"IRS"` inbound), `arq_remote_call` and `arq_mode` (`updateArqRole`); `ENDED`, `FAILED` and `ABORTED` clear them.

`buffer-overflow` events and any custom events are not handled.

ARQ outbound states (`d = data["arq-transfer-outbound"]`):

| `state` | Toast | stateStore writes |
|---|---|---|
| `NEW` | yes | `dxcallsign = d.dxcall`, `arq_transmission_percent = 0`, `arq_total_bytes = d.total_bytes` |
| `OPEN_SENT` | yes | none |
| `INFO_SENT`, `ABORTING` | no (console only) | none |
| `BURST_SENT` | yes | `arq_transmission_percent = round(received_bytes/total_bytes*100)`, `arq_total_bytes`, `arq_speed_list_timestamp/bpm/snr = statistics.*_histogram` (the arrays are replaced), `arq_bytes_per_minute`, `arq_bits_per_second`, `speed_level` |
| `ABORTED` | yes | percent, total bytes, bytes/min, bits/s reset to 0 |
| `ENDED` | yes | `arq_transmission_percent = 100` (finished events carry no `received_bytes`/`total_bytes`; `ENDED` means success), `arq_total_bytes = d.statistics.total_bytes`, `arq_bytes_per_minute`, `arq_bits_per_second` from `statistics`; all four reset to 0 after 5 s |
| `FAILED` | yes | the same four reset to 0 after 5 s |

ARQ inbound states (`d = data["arq-transfer-inbound"]`):

| `state` | Toast | stateStore writes |
|---|---|---|
| `NEW` | yes | `dxcallsign`, `arq_transmission_percent = 0`, `arq_total_bytes = d.total_bytes` |
| `OPEN_ACK_SENT`, `INFO_ACK_SENT` | yes | `arq_transmission_percent`, `arq_total_bytes = d.total_bytes` |
| `BURST_REPLY_SENT` | yes | percent, `arq_total_bytes = d.received_bytes` (not `total_bytes`), `arq_speed_list_*` arrays replaced from `statistics.*_histogram`, bytes/min, bits/s, `speed_level` |
| `ENDED` | yes | `arq_transmission_percent = 100`, bytes/min, bits/s, `arq_total_bytes = d.statistics.total_bytes`; all reset after 5 s |
| `ABORTED` | yes | percent and total bytes set to 0 |
| `FAILED` | yes | four values reset after 5 s |

### 5.4 Toasts ([popupHandler.js](../src/js/popupHandler.js))

`displayToast(type, icon, content, duration)` appends Bootstrap toast markup to `#mainToastContainer` with `insertAdjacentHTML`, shows it and removes it from the DOM when hidden. If the container does not exist yet, the toast is dropped with a console warning. `content` is still inserted as HTML, so callers must escape untrusted text. `popupHandler.js` exports `escapeHtml(value)` for that (escapes `& < > " '`; `null`/`undefined` become `""`). The event handlers in `eventHandler.js` escape every server field they interpolate (`dxcallsign`, `gridsquare`, `snr`, `session_id`, byte counts, `state`, `data.message`, `data.endpoint`), and so do the API error toasts (7.1) and the attachment toasts in `chat_new_message.vue`.

A toast identical to one still on screen (same type, icon and text, whitespace collapsed) is not stacked again: the one shown gets the longer of the two durations and its timer restarts. A station receiving an ARQ transfer used to report each burst's bytes twice (when it stores the last frame and when it sends the burst ACK), and a burst sent again brings no new bytes; the server now drops a progress event identical to the session's last one (`send_arq_session_progress` in [the server's architecture.md](../../freedata_server/docs/architecture.md)), and this check covers older servers and any other repeated event. The toasts on screen are kept in a map by that key and removed from it when hidden.

---

## 6. Stores

All stores except settings are Pinia setup stores. "Writers" and "Readers" are from grepping `src/`. Fields with no reader outside the store are marked *unused*.

### 6.1 `stateStore` ([stateStore.js](../src/store/stateStore.js))

| Field | Default | Meaning | Writers | Readers |
|---|---|---|---|---|
| `modem_connection` | `"disconnected"` | Server reachability as seen by the `/states` and `/events` sockets. Used by the UI (badges, disabled nav items); REST calls are not gated on it | event_sock.js (`/states` open), eventHandler.js (state frames, `states`/`events` socket errors, hello) | navbar/footer, startup check, `getOverallHealth()` |
| `is_network_traffic` | `false` | At least one REST call is in flight (reference-counted in api.js) | api.js | `main_left_navbar.vue` |
| `busy_state` | | `is_modem_busy` | stateDispatcher | components |
| `temp_log_file` | `""` | Path of the server's temp-folder log while it is on, `""` when off | stateDispatcher | `main_footer_navbar.vue` (log icon), `settings_station.vue` (path under the switch) |
| `is_modem_running` | | modem started | stateDispatcher, `getOverallHealth` (sets false when disconnected) | components |
| `radio_status` | `false` | rig connected | stateDispatcher, `getOverallHealth` | components; the rig-control widget and the frequency offcanvas disable their controls while it is false |
| `channel_busy_slot` | 5 x `false` | per-slot busy | stateDispatcher | components |
| `channel_busy` | `false` | `true` while the channel is busy (server `channel_busy`) | stateDispatcher | *unused* |
| `is_codec2_traffic` | `""` | codec2 traffic detected | stateDispatcher | `grid_active_stats.vue` |
| `dbfs_level`, `dbfs_level_percent` | `0` | RX audio level | stateDispatcher | audio meters |
| `beacon_state`, `away_from_key` | `false` | beacon flags | stateDispatcher | beacon controls |
| `activities` | `[]` | `[id, activity]` pairs, newest first | stateDispatcher | `grid_activities.vue` |
| `heard_stations` | `[]` | derived from activities by `build_HSL` | stateDispatcher | heard-stations grids, station map |
| `frequency`, `mode`, `rf_level`, `tuner` | `0`, `"-"`, `10`, | radio values | stateDispatcher, radioHandler.js | rig control widgets |
| `new_frequency` | `14093000` | frequency input field | components | rig control widgets |
| `s_meter_strength_raw/percent`, `swr_raw`, `swr_percent` | `0` | radio meters | stateDispatcher | S-meter, SWR meter |
| `ptt_state` | `false` | PTT | eventDispatcher | PTT widgets |
| `scatter` | `[]` | constellation points | eventDispatcher | `grid_scatter.vue`, `grid_active_stats.vue` |
| `dxcallsign` | `""` | peer of current ARQ session | eventDispatcher | footer, modals |
| `arq_is_receiving` | `false` | direction of current ARQ | eventDispatcher | components |
| `arq_transmission_percent`, `arq_total_bytes`, `arq_bytes_per_minute`, `arq_bits_per_second`, `speed_level` | | ARQ progress | eventDispatcher | footer/stats |
| `arq_role`, `arq_remote_call`, `arq_mode` | `""` | role, peer and data mode of the running ARQ session | eventDispatcher | `grid_arq_role.vue` |
| `amateur_band` | `false` | radio frequency is inside an amateur band | radioHandler.js (`setAmateurBand`) | *unused* |
| `encryption_band_blocked` | `false` | an encrypted message was held back on an amateur band | eventDispatcher, `setAmateurBand` (clears it) | footer, Frequency widget, Rig control (frequency shown red) |
| `rx_audio_loss` | `{driver: 0, queue: 0, decoder: 0}` | RX audio blocks lost since the modem started | stateDispatcher | `main_startup_check.vue` |
| `arq_speed_list_timestamp/bpm/snr` | `[]` | ARQ histograms | eventDispatcher (replaces the arrays on `BURST_SENT` / `BURST_REPLY_SENT`) | `grid_active_stats.vue`, `grid_stats_chart.vue` (plain arrays, read inside `computed` chart data) |
| `api_version`, `modem_version`, `os_info`, `python_info` | | `/version` data | eventHandler.js, `main_startup_check.vue` | about/startup screens |

### 6.2 `chatStore` ([chatStore.js](../src/store/chatStore.js))

| Field | Meaning | Writers | Readers |
|---|---|---|---|
| `callsign_list` | `{callsign: {timestamp, body, unread_messages}}`, newest first | messagesHandler.js | chat list |
| `sorted_chat_list` | `{callsign: [messages]}` | messagesHandler.js | chat screens; `deleteCallsignFromDB` |
| `totalUnreadMessages` | unread count over all messages | messagesHandler.js | navbars |
| `selectedCallsign` | open conversation; auto-set to the first callsign on desktop | messagesHandler.js, components | chat components |
| `loading` | `GET /freedata/messages` in flight | api.js | chat components |
| `queue` | messages waiting to be sent, in sending order | api.js (`getFreedataQueue`) | `queue_screen.vue`, left navbar badge |
| `messageInfoById` | message detail for the info modal | messagesHandler.js, `chat_messages_*.vue` | `main_modals.vue` |
| `newChatCallsign`, `newChatMessage`, `inputText` | form inputs | components | components |
| `scrollTrigger`, `triggerScrollToBottom()` | counter watched to scroll | messagesHandler.js | chat components |
| `beaconDataArray`, `beaconLabelArray` | beacon SNR chart for the selected callsign | `loadBeaconData()` in messagesHandler.js (called from `chat_conversations.vue`, `chat_screen.vue` and the desktop auto-select) | `main_modals.vue` (`#deleteChatModal`) |
| `arq_speed_list_*`, `chartSpeedPER0/25/75`, `sorted_beacon_list`, `unsorted_beacon_list` | legacy | nobody | *unused* |

### 6.3 `broadcastStore` ([broadcastStore.js](../src/store/broadcastStore.js))

| Field | Meaning | Writers | Readers |
|---|---|---|---|
| `domains` | result of `GET /freedata/broadcasts/domains` | broadcastsHandler.js (`setDomains`) | domain list |
| `totalUnreadMessages` | sum of `unread_count` over domains | broadcastsHandler.js | navbars |
| `selectedDomain` | current domain | components, `deleteBroadcastDomainFromDB` | eventHandler.js, components |
| `domainBroadcasts` | result of `GET /freedata/broadcasts/{domain}/` | broadcastsHandler.js | `broadcast_messages.vue` |
| `loading` | broadcast request in flight | api.js | components |
| `inputText`, `newDomain`, `newMessageType`, `selectedMessage` | form/selection state | components | components |
| `scrollTrigger`, `triggerScrollToBottom()` | scroll trigger | broadcastsHandler.js | components |

### 6.4 `audioStore` ([audioStore.js](../src/store/audioStore.js))

| Field / function | Meaning | Writers | Readers |
|---|---|---|---|
| `audioInputs`, `audioOutputs` | device lists from `GET /devices/audio`; fallback `skel` entry ("No devices received from modem") on error or empty list | `loadAudioDevices()` (called by `loadAllData`, startup check, modem settings) | settings, startup check |

### 6.5 `serialStore` ([serialStore.js](../src/store/serialStore.js))

`serialDevices`: list from `GET /devices/serial`, with a fallback entry on error/empty, and always an extra `{description: "-- ignore --", port: "ignore"}`. Written by `loadSerialDevices()`; read by the hamlib, flrig and serial PTT settings and the startup check.

### 6.6 `stationStore` ([stationStore.js](../src/store/stationStore.js))

`stationInfo`: `{callsign, location: {gridsquare}, info: {name, city, age, radio, antenna, email, website, socialMedia: {...}, comments}}`. Written by `getStationInfoByCallsign()` ([stationHandler.js](../src/js/stationHandler.js)), which resets it to defaults when the server returns nothing. Edited and saved from `main_modals.vue` via `setStationInfoByCallsign()`. `stationHandler.js` uses the shared `pinia` like the other modules.

### 6.7 `settingsStore` ([settingsStore.js](../src/store/settingsStore.js))

Not a Pinia store: a module-level `reactive({ local, remote })`.

- **`local`** (browser-only): `spectrum`, `wf_theme`, `enable_sys_notification`, `grid_layout`, `grid_preset`, `grid_enabled`, `language`, `colormode`. Loaded from `localStorage["localConfig"]` and deep-merged over the defaults, so keys added in newer versions get their default value for existing users. Unparseable stored data falls back to the defaults. A deep watcher writes it back to `localStorage` on every change (write errors are caught and logged).
- **`remote`**: mirror of the server's config (`AUDIO`, `MODEM`, `NETWORK`, `RADIO`, `RIGCTLD`, `FLRIG`, `STATION`, `MESSAGES`, `SOCKET_INTERFACE`, `QSO_LOGGING`, `GUI`, `EXP`). Starts as a deep copy of the defaults, so the defaults object itself is never modified. `STATION.callsign_blacklist` is kept as a newline-separated string for the textarea.

| Function | Behaviour |
|---|---|
| `getRemote()` | `GET /config` only, never POSTs. On success stores the config, keeps a copy of it as the server last sent it (`serverConfig`), joins `callsign_blacklist` into a string and marks the config as loaded. On failure keeps the current values (the defaults until the first successful load) |
| `onChange()` | If no config has been loaded from the server yet, shows a warning toast, does not POST and calls `getRemote()` instead, so the GUI defaults can never overwrite the server config. Otherwise works on a deep copy of `remote`: splits the blacklist string back into an array, drops `FREQUENCIES` (saved on their own with `POST /radio/frequencies`), and `POST /config` with only the settings that differ from `serverConfig` (`changedSettings()`); nothing changed -> no request. The server merges them into the stored config and answers with the whole of it, other tabs' changes included, which replaces `remote` and `serverConfig`. On failure (error toast from api.js) it reloads the config with `getRemote()` so the UI shows what the server actually stored. Returns the promise |
| `changedSettings(current, base)` | The settings in `current` that differ from `base`, by section (values compared as JSON) |
| `refreshRemote()` | Called on the server's `config changed` event (5.3). Before the first load it is `getRemote()`; after it, `GET /config` and `mergeRemoteConfig()` |
| `mergeRemoteConfig(conf)` | Takes over `conf`'s value for every setting this tab has not changed since it last received the config (its value equals `serverConfig`'s), so an edit in progress is kept and saved later as before; then `serverConfig = conf`. Saves nothing |
| `saveLocalSettingsToConfig()` | Writes `local` to `localStorage` |

Sending only the changed settings is what keeps two open tabs from undoing each other: a tab that posted its whole copy wrote back everything it had read earlier, including what another tab had changed meanwhile (on 2026-11-20 an older tab put an old call sign back when the SSID was changed in it). The server also compares the merged config with the stored one; it skips the write, the event and the restart when nothing changed.

### 6.8 `encryptionStore` ([encryptionStore.js](../src/store/encryptionStore.js))

Encryption status per callsign (`status`), common key status (`common`), PSK Reporter status (`pskreporter`) and the encryption dialog request (`dialogCallsign`, `dialogReason`, `dialogRequest`). See [chat-and-broadcasts.md](chat-and-broadcasts.md#encryption).

---

## 7. [api.js](../src/js/api.js) reference

### 7.1 Transport helpers

`apiGet(endpoint, notify = false)`, `apiPost(endpoint, payload = {})`, `apiPatch(...)` and `apiDelete(...)` are thin wrappers around one shared `apiRequest(method, endpoint, payload, notify)`. POST, PATCH and DELETE always use `notify = true`.

1. REST calls are **not** gated on the WebSocket state. The server may be reachable while a socket is reconnecting; a failed `fetch` simply returns `undefined`.
2. A pending-request counter is incremented and `stateStore.is_network_traffic` is set to `counter > 0`, so the indicator stays on until the last concurrent request finishes.
3. `fetch(buildURL(endpoint), {method})`. When there is a payload (POST, PATCH, DELETE; `{}` by default) it is sent as JSON with `Content-Type: application/json`. GET sends no body.
4. If `!response.ok`, `getErrorMessage()` reads the FastAPI error body: `{"detail": {"error": "..."}}` (`api_abort`), `{"detail": "..."}` or a validation list `{"detail": [{"msg": ...}]}`. Non-JSON bodies fall back to `"<status> <statusText>"`. The message is logged, shown as a toast if `notify` is true (a yellow "Not sent" toast for 409 and 503, where the server refused on purpose, otherwise a red "Server error" one), and the function returns `undefined`.
5. Network errors and JSON parse errors are handled the same way (logged; toast if `notify`).
6. Otherwise the parsed JSON body is returned.
7. Finally the counter is decremented.

`showApiError(method, endpoint, message, status)` shows the toast with the method, endpoint and message, all passed through `escapeHtml`. Identical method/endpoint/message combinations are suppressed for 5 s to avoid toast floods. GET requests are mostly background loads and only log errors (no GET call in `src/` currently passes `notify = true`); every failed POST/PATCH/DELETE is reported to the user.

Callers still get `undefined` for any failure and cannot tell an HTTP error from a network error.

### 7.2 Functions

| Function | Method and path | Payload | Response handling |
|---|---|---|---|
| `getSysInfo()` | GET `/version` | | Returns `{api_version, modem_version, os_info{...}, python_info{build, compiler, branch, implementation, revision, version}}` with `"N/A"` fallbacks |
| `getConfig()` | GET `/config` | | Returns body |
| `setConfig(config)` | POST `/config` | full remote config | Returns body |
| `getAudioDevices()` | GET `/devices/audio` | | Returns `{in, out}` |
| `getSerialDevices()` | GET `/devices/serial` | | Returns list |
| `setModemBeacon(enabled=false, away_from_key=false)` | POST `/modem/beacon` | `{enabled, away_from_key}` | Returns body |
| `getPSKReporter()` | GET `/modem/pskreporter` | none | Returns body (`{enabled, pending_spots}`) |
| `setPSKReporter(enabled=false)` | POST `/modem/pskreporter` | `{enabled}` | Returns body |
| `sendModemCQ()` | POST `/modem/cqcqcq` | `{}` | Returns body |
| `sendModemPing(dxcall)` | POST `/modem/ping_ping` | `{dxcall}` | Appends `-0` if no SSID, upper-cases; sends only if it then matches `^[A-Za-z0-9]{1,7}-[0-9]{1,3}$`, else returns `undefined` |
| `stopTransmission()` | POST `/modem/stop_transmission` | `{}` | Returns body |
| `sendModemTestFrame()` | POST `/modem/send_test_frame` | `{}` | Returns body |
| `sendSineTone(state)` | POST `/radio/tune` | `{enable_tuning: state}` | Returns body |
| `startModem()` / `stopModem()` | POST `/modem/start` / `/modem/stop` | `{}` | Returns body |
| `getModemState()` | GET `/modem/state` | | Returns body (callers only log it) |
| `setRadioParametersFrequency(f)` | POST `/radio` | `{radio_frequency}` | Returns body |
| `getRadioFrequencies()` | GET `/radio/frequencies` | | Returns body `{frequencies, source}` (frequency offcanvas presets) |
| `setRadioParametersMode(m)` | POST `/radio` | `{radio_mode}` | Returns body |
| `setRadioParametersRFLevel(l)` | POST `/radio` | `{radio_rf_level}` | Returns body |
| `setRadioParametersTuner(s)` | POST `/radio` | `{radio_tuner}` | Returns body |
| `setRadioClock()` | POST `/radio/clock` | `{}` | Returns body (sets the radio's date and clock; rigctld only) |
| `setRadioFrequencies(slots)` / `resetRadioFrequencies()` | POST `/radio/frequencies` / `/radio/frequencies/reset` | `{slots}` / `{}` | Returns body |
| `getRadioStatus()` | GET `/radio` | | Returns body |
| `getFreedataMessages()` | GET `/freedata/messages?attachment_data=false` | | `chatStore.loading` around the call; passes body to `processFreedataMessages`. The list comes without attachment data (images: [attachmentCache.js](../src/js/attachmentCache.js)) |
| `getFreedataMessageById(id)` | GET `/freedata/messages/{id}` | | Returns the message object (`undefined` for an unknown id, which the server answers with 404) |
| `getFreedataAttachmentBySha512(h)` | GET `/freedata/messages/attachment/{h}` | | Returns body (`data` is base64) |
| `sendFreedataMessage(destination, body, attachments)` | POST `/freedata/messages` | `{destination, body, attachments}` | Returns body |
| `getFreedataMessageLog()` | GET `/freedata/messages/log` | | Returns `{blob, totalMessages}` (CSV); errors show a toast |
| `postFreedataMessageADIF(id)` | POST `/freedata/messages/{id}/adif` | `{action: "retransmit"}` | Returns body |
| `retransmitFreedataMessage(id)` | PATCH `/freedata/messages/{id}` | `{action: "retransmit"}` | Returns body |
| `setFreedataMessageAsRead(id)` | PATCH `/freedata/messages/{id}` | `{is_read: true}` | Returns body |
| `deleteFreedataMessage(id)` | DELETE `/freedata/messages/{id}` | `{}` | Returns body |
| `getFreedataQueue()` | GET `/freedata/queue` | - | Sets `chatStore.queue` to `messages` |
| `deleteFreedataQueuedMessage(id)` | DELETE `/freedata/queue/{id}` | `{}` | Returns body |
| `sendFreedataQueuedMessageLast(id)` | PATCH `/freedata/queue/{id}` | `{action: "send_last"}` | Returns body |
| `getBeaconDataByCallsign(c)` | GET `/freedata/beacons/{c}` | | Returns list |
| `getStationInfo(c)` | GET `/freedata/station/{c}` | | Returns body |
| `getStationEncryption(c)` | GET `/freedata/station/{c}/encryption` | | Returns body |
| `setStationEncryptionEnabled(c, on)` | PATCH `/freedata/station/{c}/encryption` | `{enabled}` | Returns `{ok, data}` or `{ok: false, error}`, no toast (also the four key calls below) |
| `setStationEncryptionKey(c, key)` / `deleteStationEncryptionKey(c)` | PUT / DELETE `/freedata/station/{c}/encryption/key` | `{key}` / none | As above |
| `getCommonEncryptionKey()` | GET `/freedata/encryption/common-key` | | Returns body |
| `setCommonEncryptionKey(key)` / `deleteCommonEncryptionKey()` | PUT / DELETE `/freedata/encryption/common-key` | `{key}` / none | As `setStationEncryptionEnabled` |
| `setStationInfo(c, info)` | POST `/freedata/station/{c}` | the whole `stationInfo` object (`{callsign, location, info}`) | Returns body |
| `getFreedataBroadcastsPerDomain(d)` | GET `/freedata/broadcasts/{d}/` | | `broadcastStore.loading`; `processFreedataBroadcastsPerDomain`. Read-only: does not mark anything read |
| `setFreedataBroadcastDomainAsRead(d)` | PATCH `/freedata/broadcasts/{d}/read` | none | Returns `{domain, marked_read, status}`. Called by `domainSelected()` in `broadcast_domains.vue` when the user opens a domain that has unread broadcasts, and by `processFreedataDomains()` when unread broadcasts arrive in the domain open on the Broadcasts screen |
| `getFreedataDomains()` | GET `/freedata/broadcasts/domains` | | `broadcastStore.loading`; `processFreedataDomains` |
| `sendFreedataBroadcastMessage(params)` | POST `/freedata/broadcasts` | `{origin, domain, gridsquare, type, priority, data}` (built in broadcast components) | Returns body |
| `retransmitFreedataBroadcast(id)` | PATCH `/freedata/broadcasts/{id}` | `{action: "retransmit"}` | Returns body |
| `deleteFreedataBroadcastMessage(id)` | DELETE `/freedata/broadcasts/{id}` | `{}` | Returns body |
| `deleteFreedataBroadcastDomain(id)` | DELETE `/freedata/broadcasts/{id}` | `{}` | Same path as message delete; the server's `delete_broadcast_message_or_domain` handles both |

There is no ADIF call for broadcasts: the server only offers `POST /freedata/messages/{id}/adif` for P2P messages, so the former `postFreedataBroadcastADIF()` and its buttons were removed.

Only `getFreedataMessages`, `getFreedataBroadcastsPerDomain`, `getFreedataDomains` write stores; the rest leave it to the caller. The wrappers in `messagesHandler.js` and `broadcastsHandler.js` now return the API promise, but most callers still do not use the result; errors reach the user through the toast in 7.1.

---

## 8. Cross-check against the server

Compared with `../freedata_server/api/*.py` in the current working tree.

### 8.1 Paths or methods that do not match

| GUI call | Problem |
|---|---|
| GET/POST `/config`, GET/POST `/radio` | Routes are declared as `/config/` and `/radio/`. Requests without the slash get a 307 redirect from FastAPI's `redirect_slashes`; `fetch` follows it (307 keeps method and body). Works, one extra round trip each |

### 8.2 Payload mismatches

| GUI call | GUI sends | Server expects | Effect |
|---|---|---|---|
| `postFreedataMessageADIF` | `{action: "retransmit"}` | no body | Body ignored; harmless but misleading |
| `setStationInfo` | `{callsign, location, info}` | `{info: dict}` | Works; `callsign`/`location` ignored. Unknown stations are created; a database error gives 500 (error toast) |
| `setConfig` | only the changed settings, by section | a partial or full config; `STATION.mycall` and `STATION.mygrid` of the merged result must validate | Match. `onChange()` refuses to POST before a config has been loaded from the server, so the defaults (`mygrid: ""` would fail validation) are not posted |

### 8.3 Response handling per route

Every non-2xx response becomes `undefined` in api.js (7.1). Failed POST/PATCH/DELETE requests show an error toast with the server's message; failed GETs are only logged. Effects per route:

| Route / status | GUI effect |
|---|---|
| `GET /version` | `getSysInfo()` reads `api_version`, `modem_version`, `os_info`, `python_info`. `python_info.branch` and `revision` are not sent by the server, so they show `"N/A"`. The startup check makes this one call and does not overwrite values already loaded with `"N/A"` placeholders if it fails |
| `POST /config/` 400 / 500 | Error toast with the server message (for example "Invalid configuration"). `onChange()` worked on a copy, so the store is not left half-converted, and it reloads the config with `getRemote()` so the form shows the stored values again |
| `GET /config/` 404 / network error | `getRemote()` keeps the current values (handled) |
| `GET /devices/audio` / `/devices/serial` 503 | Fallback "No devices received from modem" entries (handled) |
| `POST /modem/start` 503 (already running), `/modem/cqcqcq`, `/modem/beacon`, `/modem/ping_ping`, `/modem/send_test_frame`, `/radio/tune` 503 "Modem not running" or 500 command failure | Error toast with the text from `detail.error` |
| `POST /radio/` 503 "Radio manager not running" (modem stopped) | Error toast |
| `GET /radio/` | Always 200 in practice; `processRadioStatus` handles `undefined` by writing `mode = "unknown"`, `frequency = 0`, `rf_level = 0`, `tuner = "unknown"` |
| `GET /freedata/station/{c}` 404 (unknown station) | `getStationInfoByCallsign` resets the store to defaults (handled, logs an error) |
| `GET /freedata/beacons/{c}` error | `loadBeaconData()` treats a non-array result as an empty list (handled) |
| `GET /freedata/messages/{id}` 404 (unknown id) | `requestMessageInfo` stores `null` (handled, logged only) |
| `PATCH /freedata/messages/{id}` 404 / 500 | Error toast |
| `DELETE /freedata/messages/{id}` 409 (message queued or transmitting) / 404 | Error toast. `deleteCallsignFromDB` skips `queued`/`transmitting` messages up front and shows one warning toast with the number skipped |
| `POST /freedata/broadcasts` 409 (`EXP.enable_groupchat = false`) / 500 (missing key) | Error toast with the server message |
| `PATCH /freedata/broadcasts/{id}` 404 | Error toast |
| `DELETE /freedata/broadcasts/{id}` 404 (unknown message id or domain) | Error toast |
| `POST /freedata/station/{c}` 400 (no `info` dict) / 500 (database error) | Error toast |
| `POST /modem/fec_transmit` 501 | Not used by the GUI |

### 8.4 WebSocket message mismatches

| Server sends | GUI expects | Effect |
|---|---|---|
| never sends `hello-client` | `type: "hello-client"` | "Connected to server" toast never shows |
| `{"buffer-overflow": ...}` | not handled | dropped silently |
| `message-db` with `message_id` | ignored | full reload of messages and broadcasts on every change |

The modem lifecycle event (`{"freedata_server": "started"|"restarted"|"stopped"|"failed"}` from [event_manager.py](../../freedata_server/event_manager.py)) is now read from the `freedata_server` key (falling back to `modem`), so its toasts show and `started`/`restarted` re-run `loadAllData()`.

### 8.5 Server endpoints the GUI never calls

| Route | Notes |
|---|---|
| GET `/` | API metadata |
| POST `/modem/fec_transmit` | Always 501 |
| GET `/freedata/messages/{id}/attachments` | GUI fetches attachments one by one by SHA-512 instead |
| GET `/freedata/beacons` | All beacons |
| GET `/freedata/broadcasts` | All broadcasts as one list; the GUI loads them per domain |
| POST `/modem/send_arq_raw` | Raw data in an ARQ session, for other programs |

---

## 9. Known issues

- **Fixed 1 s reconnect** for each socket with no backoff.
- **`loadAllData()` still runs often.** It now runs once per `/states` (re)connect instead of once per socket, but also on every left-navbar click and on every modem `started`/`restarted` event. Since the server restarts the modem on every non-GUI config change except the temp-folder log switch (see [screens-and-settings.md](screens-and-settings.md#6-known-issues)), each such change is followed (after the modem restart) by a full reload.
- **`displayToast` still takes HTML.** Server fields in `eventHandler.js`, API error messages and attachment file names are escaped with `escapeHtml`, but the function itself does not escape, so every new caller has to.
- **GET errors are silent.** `apiGet` only logs failures (no call passes `notify = true`), so failed background loads (messages, domains, devices, config) give no user feedback beyond stale data.
- **`getOverallHealth()`**: its result is discarded by `loadAllData()`. (Its `process.env.FDUpdateAvail` check, which nothing defined, was removed with the move to Vite.)
- Server-side mismatches that the GUI cannot fix are listed in section 8 (`hello-client` never sent, `buffer-overflow` not handled).
