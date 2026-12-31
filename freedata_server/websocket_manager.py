import threading
import json
import queue
import asyncio
import numpy as np
import structlog


class wsm:
    """Manages WebSocket connections and data transmission.

    This class handles WebSocket connections from clients, manages client
    lists for different data types (events, FFT, states), and transmits
    data to connected clients via worker threads. It ensures a clean
    shutdown of WebSocket connections and related resources.
    """

    # seconds a send to one client may take before that client is dropped
    SEND_TIMEOUT = 5

    def __init__(self, ctx):
        """Initializes the WebSocket manager.

        This method sets up the logger, shutdown flag, client lists for
        different data types, and worker threads.
        """
        self.log = structlog.get_logger("WEBSOCKET_MANAGER")
        self.shutdown_flag = threading.Event()

        self.ctx = ctx

        # WebSocket client sets
        self.events_client_list = set()
        self.fft_client_list = set()
        self.states_client_list = set()
        self.audio_rx_client_list = set()

        self.events_thread = None
        self.states_thread = None
        self.fft_thread = None
        self.audio_rx_thread = None

        # the server's event loop, where the websockets live; the worker
        # threads schedule their sends on it (handle_connection sets it)
        self.loop = None

    async def handle_connection(self, websocket, client_list, event_queue):
        """Handles a WebSocket connection.

        This method adds the new client to the provided list and continuously
        listens for incoming messages. If a client disconnects, it removes
        the client from the list and logs the event.

        Args:
            websocket: The WebSocket object representing the client connection.
            client_list (set): The set of connected WebSocket clients.
            event_queue (queue.Queue): The event queue. Currently unused.
        """
        self.loop = asyncio.get_running_loop()
        client_list.add(websocket)
        self.log.info("Client websocket connection established", ws=websocket)
        while not self.shutdown_flag.is_set():
            try:
                await websocket.receive_text()
            except Exception as e:
                self.log.warning("Client connection lost", e=e)
                # send_to_clients may have dropped it already
                client_list.discard(websocket)
                break

    def transmit_sock_data_worker(self, client_list, event_queue):
        """Worker thread function for transmitting data to WebSocket clients.

        This method continuously retrieves events from the provided queue and
        sends them as JSON strings to all connected clients in the specified
        list. It handles client disconnections gracefully.

        Args:
            client_list (set): The set of connected WebSocket clients.
            event_queue (queue.Queue): The queue containing events to be transmitted.
        """
        while not self.shutdown_flag.is_set():
            try:
                event = event_queue.get(timeout=1)
                # with no client connected the event is only taken off the queue
                if event and client_list:
                    self.send_to_clients(client_list, "send_text", json.dumps(event))
            except queue.Empty:
                continue
            except Exception as e:
                self.log.warning("Could not send to websocket clients", e=repr(e))

    def transmit_sock_audio_worker(self, client_list, audio_queue):
        """Worker thread function for transmitting data to WebSocket clients.

        This method continuously retrieves events from the provided queue and
        sends them as JSON strings to all connected clients in the specified
        list. It handles client disconnections gracefully.

        Args:
            client_list (set): The set of connected WebSocket clients.
            event_queue (queue.Queue): The queue containing events to be transmitted.
        """
        while not self.shutdown_flag.is_set():
            # loop = asyncio.get_event_loop()
            try:
                audio = audio_queue.get(timeout=1)
                if isinstance(audio, np.ndarray) and client_list:
                    self.send_to_clients(client_list, "send_bytes", audio.tobytes())
            except queue.Empty:
                continue
            except Exception as e:
                self.log.warning("Could not send to websocket clients", e=repr(e))

    def send_to_clients(self, client_list, method, payload):
        """Sends payload to every client in client_list with the websocket's
        method ("send_text" or "send_bytes"), on the server's event loop.

        A websocket belongs to the loop that accepted it. Each send used to run
        in a new loop of its own (asyncio.run), which cost about 0.5 ms per
        message and client, several times the FFT it carried. A client whose
        send fails or takes longer than SEND_TIMEOUT is dropped and its
        websocket closed: a browser in the background or a sleeping computer
        can hold up a send that long. Dropped but left open, the socket got no
        more data and the browser never reconnected, so the waterfall froze.
        """
        for client in client_list.copy():
            future = None
            try:
                future = asyncio.run_coroutine_threadsafe(getattr(client, method)(payload), self.loop)
                future.result(self.SEND_TIMEOUT)
            except Exception as e:
                client_list.discard(client)
                if future is not None:
                    future.cancel()
                self.log.warning("Dropping websocket client", method=method, e=repr(e))
                asyncio.run_coroutine_threadsafe(self.close_client(client), self.loop)

    @staticmethod
    async def close_client(client):
        """Closes a dropped client's websocket, so the browser reconnects."""
        try:
            await client.close()
        except Exception:
            pass

    def startWorkerThreads(self, app):
        """Starts worker threads for handling WebSocket data transmission.

        This method creates and starts daemon threads for transmitting modem
        events, state updates, and FFT data to connected WebSocket clients.
        Each thread uses the transmit_sock_data_worker method to send data
        from the respective queues to the appropriate client lists.

        Args:
            app: The main application object containing the event queues and client lists.
        """
        self.events_thread = threading.Thread(
            target=self.transmit_sock_data_worker,
            daemon=True,
            args=(self.events_client_list, self.ctx.modem_events),
        )
        self.events_thread.start()

        self.states_thread = threading.Thread(
            target=self.transmit_sock_data_worker,
            daemon=True,
            args=(self.states_client_list, self.ctx.state_queue),
        )
        self.states_thread.start()

        self.fft_thread = threading.Thread(
            target=self.transmit_sock_data_worker,
            daemon=True,
            args=(self.fft_client_list, self.ctx.modem_fft),
        )
        self.fft_thread.start()

        self.audio_rx_thread = threading.Thread(
            target=self.transmit_sock_audio_worker,
            daemon=True,
            args=(self.audio_rx_client_list, self.ctx.audio_rx_queue),
        )
        self.audio_rx_thread.start()

    def shutdown(self):
        """Shuts down the WebSocket manager.

        This method sets the shutdown flag, waits for worker threads to
        finish, and logs the shutdown process. It ensures a clean shutdown
        of WebSocket connections and related threads.
        """
        self.log.warning("[SHUTDOWN] closing websockets...")
        self.shutdown_flag.set()
        if self.events_thread:
            self.events_thread.join(0.5)
        if self.states_thread:
            self.states_thread.join(0.5)
        if self.fft_thread:
            self.fft_thread.join(0.5)
        if self.audio_rx_thread:
            self.audio_rx_thread.join(0.5)
        self.log.warning("[SHUTDOWN] websockets closed")
