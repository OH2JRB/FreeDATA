from datetime import datetime, timezone
from freedata_server import api_validations
from freedata_server import encryption
from freedata_server import limits
import base64
import json
import os
import re

import structlog
from freedata_server.message_system_db_messages import DatabaseManagerMessages
from freedata_server.message_system_db_encryption import DatabaseManagerEncryption
from freedata_server.message_system_db_station import DatabaseManagerStations


def message_received(ctx, data, statistics, encrypted=False, frequency=None, sender=None):
    """Handles a received P2P message.

    This function processes a received P2P message by decoding the data,
    converting it to a dictionary, and adding it to the message database.

    Args:
        ctx (AppContext): The application context.
        data (bytes): The received message data.
        statistics (dict): Statistics about the message transmission.
        encrypted (bool): Whether the message was received encrypted.
        frequency (int, optional): Frequency the message was received on,
            defaults to the current radio frequency.
        sender (str, optional): Callsign of the station an encrypted message
            came from.
    """
    decompressed_json_string = data.decode("utf-8")
    received_message_obj = MessageP2P.from_payload(decompressed_json_string)
    received_message_dict = MessageP2P.to_dict(received_message_obj)
    received_message_dict["id"] = safe_message_id(received_message_obj)
    # "encrypted" tells the user the sender holds the key of the station named:
    # not so if the message names another station than the one that sent it
    if encrypted and sender and str(received_message_dict["origin"]).upper() != sender.upper():
        encryption_log.warning(
            f"[ENCRYPTION] Message sent by {sender} names {received_message_dict['origin']} as its origin: "
            "not marked as encrypted"
        )
        encrypted = False
    database = DatabaseManagerMessages(ctx)
    message_id = database.add_message(
        received_message_dict,
        statistics,
        direction="receive",
        status="received",
        is_read=False,
        frequency=frequency if frequency is not None else ctx.state_manager.radio_frequency,
        encrypted=encrypted,
    )
    # add_message also returns None for a message that is there already
    if message_id is None and database.get_message_by_id(received_message_dict["id"]) is not None:
        return received_message_dict["id"]
    return message_id


def save_unstored_message(ctx, data):
    """Writes a received message the database would not take to a file next to
    it: the sender has it as delivered, so this may be the only copy."""
    try:
        database = os.path.abspath(DatabaseManagerMessages(ctx).get_database_path())
        folder = os.path.join(os.path.dirname(database), "unstored_messages")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}.json")
        with open(path, "xb") as file:
            file.write(bytes(data))
    except OSError as e:
        message_log.error("[MESSAGE] Received message could not be stored or saved, it is lost", error=str(e))
        return None
    message_log.warning("[MESSAGE] Received message could not be stored, saved to a file", path=path)
    return path


# what the ids FreeDATA makes consist of (origin_destination_isotimestamp)
MESSAGE_ID_RE = re.compile(r"[A-Za-z0-9_\-:.+]{1,200}")


def safe_message_id(message):
    """The id of a received message, which its sender chose. It becomes part of
    API URLs: with "/", "?" or "%" in it, deleting the message could reach
    another endpoint. Unsafe characters are replaced."""
    message_id = message.id if isinstance(message.id, str) else ""
    if MESSAGE_ID_RE.fullmatch(message_id) and message_id not in (".", ".."):
        return message_id
    cleaned = re.sub(r"[^A-Za-z0-9_\-:.+]", "-", message_id)[:200]
    return cleaned if cleaned.strip(".") else message.get_id()


def decompress_p2pmsg(data):
    """Decompresses a headerless zlib P2P message payload."""
    return limits.inflate(data)


def encryption_wanted(ctx, callsign):
    """True if messages to callsign are to be encrypted: encryption is on for the
    station, or the common key setting is on."""
    return ctx.station_keys.common_enabled() or DatabaseManagerStations(ctx).is_encryption_enabled(callsign)


# encryption events (keys entered or removed, settings, blocked messages) go to
# the server log; key material never does
encryption_log = structlog.get_logger("Encryption")
message_log = structlog.get_logger("message")

# STATION settings that publish station activity to the FreeDATA Explorer
EXPLORER_SETTINGS = ("enable_explorer", "enable_stats")


def encryption_in_use(ctx):
    """True if encryption is on for any station or the common key setting is on.
    Explorer publishing and PSK Reporter uploads are kept off while it is."""
    return ctx.station_keys.common_enabled() or DatabaseManagerStations(ctx).any_encryption_enabled()


def disable_reporting(ctx):
    """Switches Explorer publishing (saved in the config) and PSK Reporter
    uploads off, because encryption is in use."""
    station = ctx.config_manager.config.get("STATION", {})
    off = {key: False for key in EXPLORER_SETTINGS if station.get(key)}
    if off:
        ctx.config_manager.write({"STATION": off})
        encryption_log.info("[ENCRYPTION] Explorer reporting switched off, encryption is in use", settings=sorted(off))
    if ctx.pskreporter.status()["enabled"]:
        ctx.pskreporter.set_enabled(False)
        encryption_log.info("[ENCRYPTION] PSK Reporter switched off, encryption is in use")


def encrypted_message_received(ctx, callsign, data, statistics):
    """Handles an encrypted P2P message received from a station.

    Decrypts and stores the message if the station's key, or the common key,
    fits. Otherwise the encrypted data is kept until the user enters the right
    key, and the GUI is asked for it.

    Returns:
        bytes or None: The decrypted, decompressed message, or None if it is pending.
    """
    keys = ctx.station_keys.keys_for(callsign) if callsign else []
    if keys:
        try:
            plaintext = decompress_p2pmsg(encryption.decrypt_any(keys, data))
            if message_received(ctx, plaintext, statistics, encrypted=True, sender=callsign) is None:
                # the only copy: kept as pending, stored when a key is next entered
                encryption_log.warning(f"[ENCRYPTION] Message from {callsign} could not be stored, keeping it")
                DatabaseManagerEncryption(ctx).add_pending(
                    callsign, data, statistics=statistics, frequency=ctx.state_manager.radio_frequency
                )
            return plaintext
        except encryption.DecryptionError:
            reason = "wrong_key"
        except limits.DecompressionError as e:
            encryption_log.warning(f"[ENCRYPTION] Message from {callsign} dropped: {e}")
            return None
    else:
        reason = "receive"

    DatabaseManagerEncryption(ctx).add_pending(
        callsign, data, statistics=statistics, frequency=ctx.state_manager.radio_frequency
    )
    ctx.event_manager.send_encryption_key_required(callsign, reason)
    return None


def decrypt_pending_messages(ctx, callsign, key):
    """Decrypts the stored encrypted messages of a station with a key.

    Successfully decrypted messages are added to the message database and
    removed from the pending list. Messages the key doesn't fit stay pending.

    Returns:
        tuple: (number decrypted, number still pending)
    """
    db = DatabaseManagerEncryption(ctx)
    decrypted = failed = 0
    for pending in db.get_pending(callsign):
        try:
            plaintext = decompress_p2pmsg(encryption.decrypt(key, pending["data"]))
        except encryption.DecryptionError:
            failed += 1
            continue
        except limits.DecompressionError as e:
            # decrypted, but not usable - nothing a different key would fix
            db.log(f"Dropping encrypted message from {callsign}: {e}", isWarning=True)
            db.delete_pending(pending["id"])
            continue
        try:
            stored = message_received(
                ctx, plaintext, pending["statistics"], encrypted=True, frequency=pending["frequency"], sender=callsign
            )
            if stored is None:
                # the only copy: tried again when a key is next entered
                db.log(f"Encrypted message from {callsign} could not be stored, keeping it", isWarning=True)
                continue
        except (ValueError, KeyError) as e:
            # decrypted, but not a valid message - nothing a different key would fix
            db.log(f"Dropping undecodable encrypted message from {callsign}: {e}", isWarning=True)
        db.delete_pending(pending["id"])
        decrypted += 1
    return decrypted, failed


def common_key_changed(ctx):
    """Uses the common key after it was entered or its setting was switched on:
    decrypts the received messages of all stations it fits and queues the
    messages that waited for a key again.

    Returns:
        tuple: (number decrypted, number re-queued)
    """
    key = ctx.station_keys.get_common()
    if key is None or not ctx.station_keys.common_enabled():
        return 0, 0
    db = DatabaseManagerEncryption(ctx)
    decrypted = sum(decrypt_pending_messages(ctx, callsign, key)[0] for callsign in db.pending_callsigns())
    # every station has a key now, either its own or the common one
    requeued = sum(db.requeue_key_required(callsign) for callsign in db.key_required_callsigns())
    if decrypted:
        ctx.event_manager.freedata_message_db_change()
    return decrypted, requeued


def message_transmitted(ctx, data, statistics, encrypted=False):
    """Handles a transmitted P2P message.

    This function processes a transmitted P2P message by decoding the
    data, converting it to a dictionary, and updating the message status
    and statistics in the database.

    Args:
        ctx (AppContext): The application context.
        data (bytes): The transmitted message data.
        statistics (dict): Statistics about the message transmission.
        encrypted (bool): Whether the message was sent encrypted.
    """
    decompressed_json_string = data.decode("utf-8")
    payload_message_obj = MessageP2P.from_payload(decompressed_json_string)
    payload_message = MessageP2P.to_dict(payload_message_obj)
    # one update: one commit and one change event for the GUI
    DatabaseManagerMessages(ctx).update_message(
        payload_message["id"],
        update_data={"status": "transmitted", "encrypted": encrypted, "statistics": statistics},
        frequency=ctx.state_manager.radio_frequency,
    )


def message_aborted(ctx, data, statistics):
    """Marks a message the receiving station aborted or refused.

    'aborted', not 'failed': a failed message is queued again once its station
    is heard (MESSAGES.enable_auto_repeat), and one the other side turned down
    must only go out when it is retransmitted by hand.

    Args:
        ctx (AppContext): The application context.
        data (bytes): The message data.
        statistics (dict): Statistics related to the transmission.
    """
    message = MessageP2P.from_payload(data.decode("utf-8"))
    DatabaseManagerMessages(ctx).update_message(
        message.id,
        update_data={"status": "aborted", "statistics": statistics},
        frequency=ctx.state_manager.radio_frequency,
    )


def message_failed(ctx, data, statistics):
    """Handles a failed P2P message transmission.

    This function processes a failed P2P message transmission by decoding
    the data, converting it to a dictionary, and updating the message
    status and statistics in the database.

    Args:
        event_manager (EventManager): The event manager instance.
        state_manager (StateManager): The state manager instance.
        data (bytes): The message data that failed to transmit.
        statistics (dict): Statistics related to the failed transmission.
    """
    decompressed_json_string = data.decode("utf-8")
    payload_message_obj = MessageP2P.from_payload(decompressed_json_string)
    payload_message = MessageP2P.to_dict(payload_message_obj)
    DatabaseManagerMessages(ctx).update_message(
        payload_message["id"],
        update_data={"status": "failed", "statistics": statistics},
        frequency=ctx.state_manager.radio_frequency,
    )


class MessageP2P:
    """Represents a P2P message.

    This class encapsulates a peer-to-peer (P2P) message, including its ID,
    timestamp, origin, destination, message body, and attachments. It
    provides methods for creating messages from API parameters or payloads,
    encoding and decoding attachments, converting messages to dictionaries
    or payloads, and generating unique message IDs.
    """

    def __init__(self, id: str, origin: str, destination: str, body: str, attachments: list) -> None:
        """Initializes a new MessageP2P instance.

        Args:
            id (str): The unique ID of the message.
            origin (str): The callsign of the originating station.
            destination (str): The callsign of the destination station.
            body (str): The message body text.
            attachments (list): A list of attachments, where each attachment
                is a dictionary with 'name', 'data', and 'mime_type' keys.
        """
        self.id = id
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self.origin = origin
        self.destination = destination
        self.body = body
        self.attachments = attachments

    @classmethod
    def from_api_params(cls, origin: str, params: dict):
        """Creates a MessageP2P object from API parameters.

        This method creates a new P2P message object from the given API
        parameters, including origin, destination, message body, and
        attachments. It validates the destination callsign and attachments,
        decodes attachments, generates a message ID if not provided, and
        returns a new MessageP2P instance.

        Args:
            origin (str): The callsign of the originating station.
            params (dict): A dictionary containing the message parameters
                ('destination', 'body', and optionally 'attachments' and 'id').

        Raises:
            ValueError: If the destination callsign is invalid.

        Returns:
            MessageP2P: A new MessageP2P object.
        """

        destination = params["destination"]
        if not api_validations.validate_freedata_callsign(destination):
            destination = f"{destination}-0"

        if not api_validations.validate_freedata_callsign(destination):
            raise ValueError(f"Invalid destination given ({params['destination']})")

        body = params["body"]

        attachments = []
        if "attachments" in params:
            for a in params["attachments"]:
                api_validations.validate_message_attachment(a)
                attachments.append(cls.__decode_attachment__(a))

        timestamp = datetime.now(timezone.utc).isoformat()
        if "id" not in params:
            msg_id = f"{origin}_{destination}_{timestamp}"
        else:
            msg_id = params["id"]

        return cls(msg_id, origin, destination, body, attachments)

    @classmethod
    def from_payload(cls, payload):
        """Creates a MessageP2P object from a payload string.

        This method creates a new P2P message object from the given payload
        string. It decodes the JSON payload, decodes any attachments, and
        returns a new MessageP2P instance.

        Args:
            payload (str): The JSON payload string.

        Returns:
            MessageP2P: A new MessageP2P object.
        """
        payload_message = json.loads(payload)
        attachments = list(map(cls.__decode_attachment__, payload_message["attachments"]))
        return cls(
            payload_message["id"],
            payload_message["origin"],
            payload_message["destination"],
            payload_message["body"],
            attachments,
        )

    def get_id(self) -> str:
        """Generates a unique message ID.

        This method generates a unique ID for the message based on the
        origin, destination, and timestamp. It is used if no ID is provided
        during message creation.

        Returns:
            str: The generated message ID.
        """
        return f"{self.origin}_{self.destination}_{self.timestamp}"

    def __encode_attachment__(self, binary_attachment: dict):
        """Encodes an attachment using base64.

        This method takes a binary attachment dictionary (containing 'name',
        'data', and 'mime_type' keys) and base64-encodes the 'data' field.

        Args:
            binary_attachment (dict): The attachment dictionary to encode.

        Returns:
            dict: The encoded attachment dictionary.
        """
        encoded_attachment = binary_attachment.copy()
        encoded_attachment["data"] = str(base64.b64encode(binary_attachment["data"]), "utf-8")
        return encoded_attachment

    def __decode_attachment__(encoded_attachment: dict):
        """Decodes a base64-encoded attachment.

        This method takes an encoded attachment dictionary (containing
        'name', 'data', and 'mime_type' keys) and base64-decodes the
        'data' field.

        Args:
            encoded_attachment (dict): The attachment dictionary to decode.

        Returns:
            dict: The decoded attachment dictionary.
        """
        decoded_attachment = encoded_attachment.copy()
        if decoded_attachment.get("type", "") is None:
            decoded_attachment["type"] = ""
        decoded_attachment["data"] = base64.b64decode(encoded_attachment["data"])
        return decoded_attachment

    def to_dict(self):
        """Converts the message to a dictionary.

        This method converts the message object to a dictionary, encoding
        any attachments using base64. The resulting dictionary can be
        easily serialized to JSON or used for storage in a database.

        Returns:
            dict: A dictionary representation of the message.
        """

        return {
            "id": self.id,
            "origin": self.origin,
            "destination": self.destination,
            "body": self.body,
            "attachments": list(map(self.__encode_attachment__, self.attachments)),
        }

    def to_payload(self):
        """Make a byte array ready to be sent out of the message data"""
        json_string = json.dumps(self.to_dict())
        return json_string
