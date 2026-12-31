"""Errors leave a trace in the log: received frames, thread crashes, caught errors."""

import logging
import os
import queue
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock

sys.path.append("freedata_server")

from freedata_server.command import TxCommand  # noqa: E402
from freedata_server.frame_dispatcher import DISPATCHER  # noqa: E402
from freedata_server.log_handler import setup_logging  # noqa: E402


class TestFrameErrors(unittest.TestCase):
    def run_worker(self, items, process):
        """Runs the receive loop over items (an Exception is raised by get)."""
        ctx = MagicMock()
        # only what the receive loop uses: __init__ needs a whole station config
        dispatcher = DISPATCHER.__new__(DISPATCHER)
        dispatcher.ctx = ctx
        dispatcher.stop_event = threading.Event()
        dispatcher.log = MagicMock()
        dispatcher.process_data = process
        pending = list(items)

        def get(timeout):
            if not pending:
                dispatcher.stop()
                raise queue.Empty
            item = pending.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        ctx.rf_modem.data_queue_received.get = get
        dispatcher.worker_receive()
        return dispatcher.log

    def test_failing_frame_is_logged_and_the_next_one_is_processed(self):
        frame = dict.fromkeys(("payload", "freedv", "bytes_per_frame", "snr", "frequency_offset", "mode_name"), 0)
        process = MagicMock(side_effect=[ValueError("bad frame"), None])
        log = self.run_worker([frame, frame], process)
        self.assertEqual(process.call_count, 2)
        log.error.assert_called_once()
        self.assertTrue(log.error.call_args.kwargs.get("exc_info"))

    def test_empty_queue_is_not_logged(self):
        log = self.run_worker([queue.Empty(), queue.Empty()], MagicMock())
        log.error.assert_not_called()


class TestLogFile(unittest.TestCase):
    def setUp(self):
        hooks = (sys.excepthook, threading.excepthook)
        self.addCleanup(lambda: (setattr(sys, "excepthook", hooks[0]), setattr(threading, "excepthook", hooks[1])))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "server.log")
        setup_logging(filename=self.path, level="INFO")
        self.addCleanup(self.close_handlers)

    def close_handlers(self):
        for handler in list(logging.getLogger().handlers):
            if isinstance(handler, logging.FileHandler):
                logging.getLogger().removeHandler(handler)
                handler.close()

    def read(self):
        with open(self.path, encoding="utf-8") as file:
            return file.read()

    def test_crashing_thread_reaches_the_log_file(self):
        def crash():
            raise RuntimeError("thread went down")

        thread = threading.Thread(target=crash, name="Doomed Worker")
        thread.start()
        thread.join()
        text = self.read()
        self.assertIn("Doomed Worker", text)
        self.assertIn("Traceback", text)
        self.assertIn("thread went down", text)

    def test_warning_while_handling_an_error_has_the_traceback(self):
        command = TxCommand.__new__(TxCommand)
        command.logger = __import__("structlog").get_logger("test")
        try:
            raise KeyError("lost-key")
        except KeyError as error:
            command.log(f"Error: {error}", isWarning=True)
        self.assertIn("Traceback", self.read())

    def test_plain_warning_has_no_traceback(self):
        command = TxCommand.__new__(TxCommand)
        command.logger = __import__("structlog").get_logger("test")
        command.log("just a warning", isWarning=True)
        text = self.read()
        self.assertIn("just a warning", text)
        self.assertNotIn("Traceback", text)


if __name__ == "__main__":
    unittest.main()
