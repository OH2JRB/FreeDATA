# FreeDATA Server — Developer Documentation

`freedata_server` is the backend of FreeDATA: an HF data modem built on the
[codec2](https://github.com/drowe67/codec2) FreeDV data modes, exposed through a
FastAPI REST/WebSocket API (consumed by `freedata_gui`) and an optional
VARA-style TCP socket interface.

These documents describe the code as it currently is. Most end with a list
of known issues, limitations or gaps that remain in the source.

## Contents

| Document | Covers |
|---|---|
| [use-cases.md](use-cases.md) | What operators and programs do with FreeDATA, step by step: setting up, messages, encryption, stopping, broadcasts, listening, radio control, remote operation, external programs, reporting, testing |
| [architecture.md](architecture.md) | Startup, `AppContext`, threads and queues, managers (event, state, service, radio, schedule, websocket), configuration keys, events, scheduled jobs, utility modules |
| [configuration.md](configuration.md) | Every `config.ini` setting: meaning, type, default, GUI label, when a change takes effect; where the file is and how the server rewrites it |
| [api.md](api.md) | REST endpoint reference, WebSocket streams, validation, how API calls become transmit commands |
| [modem-audio-radio.md](modem-audio-radio.md) | RX/TX audio paths, codec2 ctypes binding and modes, demodulators, audio devices, CW ID, radio control backends (rigctld, flrig, serial PTT, dummy) |
| [protocol-overview.md](protocol-overview.md) | Overview diagrams of the protocols between two stations: discovery, ARQ sessions, speed levels and FSK fallback, P2P connections, NORM broadcasts, listen before talk (`[CHANNEL]` settings), and which mode each frame uses |
| [protocol-frames.md](protocol-frames.md) | Frame types, byte layouts, frame dispatch and handlers, `TxCommand` classes |
| [arq-sessions.md](arq-sessions.md) | ARQ ISS/IRS state machines, speed-level adaptation, data-type handlers, P2P connections, TCP socket interface, NORM broadcasts |
| [message-system.md](message-system.md) | SQLite database and schema, P2P message lifecycle and wire format, attachments, beacons, stations, broadcasts |
| [encryption.md](encryption.md) | Per-station AES-256-GCM message encryption: keys, wire format, send/receive flow, database, API, legal note |
| [pskreporter.md](pskreporter.md) | Reporting heard stations to PSK Reporter: runtime switch, spot sources, upload rules, IPFIX datagram layout |
| [fading-channels.md](fading-channels.md) | Fading channel simulator and how the modes cope with fading, including auroral (high-latitude) paths |
| [uml.md](uml.md) | UML views: components, server core classes, protocol class hierarchies, message database schema |
| [testing.md](testing.md) | Running the test suite, test-mode mechanics, test isolation, writing tests, known gaps |

## Big picture

```mermaid
flowchart LR
    GUI[freedata_gui / clients] -- REST --> API[api/* routers]
    GUI <-- WebSocket events/states/fft --> WSM[WebsocketManager]
    TCP[TCP clients] <--> SOCK[socket_interface]

    API --> CMD[command_*.py TxCommand]
    CMD --> MOD[modem.py / modulator]
    MOD --> AUD[audio.py] --> RIG((Radio))
    RIG --> AUD --> DEMOD[demodulator.py]
    DEMOD --> FD[frame_dispatcher] --> FH[frame_handler_*]
    FH --> ARQ[ARQ / P2P / NORM sessions]
    ARQ --> DB[(message DB)]
    FH & ARQ --> EM[EventManager] --> WSM
    RM[RadioManager] <--> RIG
    SM[ScheduleManager] --> CMD
```

Everything shares a single `AppContext` ([context.py](../context.py)) created
in [server.py](../server.py), which holds the config, managers and inter-thread
queues. Start with [architecture.md](architecture.md).

## Reading order for new contributors

1. [use-cases.md](use-cases.md): what FreeDATA is used for.
2. [architecture.md](architecture.md): how the process is wired together.
3. [protocol-overview.md](protocol-overview.md), then [protocol-frames.md](protocol-frames.md): what goes
   over the air.
4. [arq-sessions.md](arq-sessions.md): reliable transfer on top of those frames.
5. [message-system.md](message-system.md): the main user feature built on ARQ.
6. [api.md](api.md), [configuration.md](configuration.md) and [modem-audio-radio.md](modem-audio-radio.md) as reference.
7. [testing.md](testing.md) before changing behaviour: run the suite, then add a test.
