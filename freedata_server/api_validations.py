"""This module provides a set of validation functions used within the FreeData system. It includes:

validate_remote_config: Ensures that a remote configuration is present.
validate_freedata_callsign: Checks if a callsign conforms to a defined pattern. Note: The current regular expression allows 1 to 7 alphanumeric characters followed by a hyphen and 1 to 3 digits, but it may require adjustment to fully support all SSID values from 0 to 255.
validate_message_attachment: Validates that a message attachment (represented as a dictionary) includes the required fields ('name', 'type', 'data') and that the 'name' and 'data' fields are not empty.

"""

import base64
import re

GRID_RE = re.compile(r"^[A-Ra-r]{2}[0-9]{2}([A-Xa-x]{2})?$")
CALL_RE = re.compile(r"^[A-Z0-9]{1,7}(-[0-9]{1,3})?$", re.IGNORECASE)


def validate_gridsquare(value: str):
    """Validate and normalize a Maidenhead grid locator (4 or 6 characters)."""
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not GRID_RE.match(raw):
        return None
    return raw[0:2].upper() + raw[2:4] + (raw[4:6].lower() if len(raw) == 6 else "")


def validate_freedata_callsign(value: str):
    """
    Validate a ham radio callsign.

    Rules:
      - Up to 7 alphanumeric characters for the base.
      - Optional -SSID with a number 0–255.
    """
    if not value or not isinstance(value, str):
        return None
    raw = value.strip().upper()
    match = CALL_RE.fullmatch(raw)
    if not match:
        return None

    if "-" in raw:
        base, ssid = raw.split("-", 1)
        try:
            ssid_num = int(ssid)
            if 0 <= ssid_num <= 255:
                return f"{base}-{ssid_num}"
            return None
        except ValueError:
            return None
    return raw


def broadcast_address(value: str):
    """
    A broadcast origin or domain as the receiving stations will see it, or
    None if it cannot be sent.

    Broadcast frames carry both like a call sign (helpers.callsign_to_bytes):
    up to 7 letters or digits and an SSID of 0-63, decoded in upper case with
    "-SSID". The sending station must store the same form, or its broadcast
    id (computed from the domain) differs from the receivers' and their repair
    requests find nothing: "test" is "TEST-0" on the air.
    """
    call = validate_freedata_callsign(value)
    if call is None:
        return None
    base, _, ssid = call.partition("-")
    ssid_num = int(ssid) if ssid else 0
    if ssid_num > 63:
        return None
    return f"{base}-{ssid_num}"


def validate_remote_config(config: dict) -> bool:
    """
    Validate 'mycall' and 'mygrid' in STATION.
    Returns False if either one is invalid.
    """
    if not config or "STATION" not in config:
        return False

    station = config["STATION"]

    call = validate_freedata_callsign(station.get("mycall"))
    grid = validate_gridsquare(station.get("mygrid"))

    if not call or not grid:
        return False

    # Write back normalized values
    station["mycall"] = call
    station["mygrid"] = grid
    return True


def validate_message_attachment(attachment):
    """Validates a message attachment.

    This function checks if the attachment includes the required fields ('name', 'type', 'data')
    and that the 'name' and 'data' fields are not empty. It raises a ValueError if
    any of these conditions are not met. Note: The 'type' field is not checked for
    emptiness as some files may not have a MIME type.

    Args:
        attachment: The message attachment to validate (represented as a dictionary).

    Raises:
        ValueError: If it is not a dictionary, a field is missing or not a string, the 'name' or
        'data' field is empty, or 'data' is not base64.
    """
    if not isinstance(attachment, dict):
        raise ValueError("Attachment must be an object")
    for field in ["name", "type", "data"]:
        if field not in attachment:
            raise ValueError(f"Attachment missing '{field}'")
        # a null type is as good as an empty one
        if field == "type" and attachment[field] is None:
            continue
        if not isinstance(attachment[field], str):
            raise ValueError(f"Attachment '{field}' must be a string")

        # check for content length, except type
        # there are some files out there, don't having a mime type
        if len(attachment[field]) < 1 and field not in ["type"]:
            raise ValueError(f"Attachment has empty '{field}'")
    try:
        # line breaks are fine: the base64 command wraps its output
        base64.b64decode("".join(attachment["data"].split()), validate=True)
    except ValueError as e:
        raise ValueError("Attachment 'data' must be base64") from e


def validate_message(message: dict):
    """What POST /freedata/messages needs of a message to send.

    Raises:
        ValueError: If the destination, body or an attachment is not usable.
    """
    destination = message.get("destination")
    if not isinstance(destination, str) or not (
        validate_freedata_callsign(destination) or validate_freedata_callsign(f"{destination}-0")
    ):
        raise ValueError("Invalid 'destination'")
    if not isinstance(message.get("body"), str):
        raise ValueError("'body' must be a string")
    attachments = message.get("attachments", [])
    if not isinstance(attachments, list):
        raise ValueError("'attachments' must be a list")
    for attachment in attachments:
        validate_message_attachment(attachment)
