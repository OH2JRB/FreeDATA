from fastapi import APIRouter, Depends
from fastapi.responses import Response

import asyncio
import structlog

from freedata_server.api.common import api_response, api_abort
from freedata_server.api.command_helpers import enqueue_tx_command, start_tx_command
from freedata_server.message_system_db_messages import DatabaseManagerMessages
from freedata_server.message_system_db_attachments import DatabaseManagerAttachments
from freedata_server.message_system_db_beacon import DatabaseManagerBeacon
from freedata_server.message_system_db_station import DatabaseManagerStations
from freedata_server.message_system_db_broadcasts import DatabaseManagerBroadcasts
from freedata_server.message_system_db_encryption import DatabaseManagerEncryption
from freedata_server.message_p2p import (
    decrypt_pending_messages,
    encryption_wanted,
    common_key_changed,
    disable_reporting,
    encryption_log,
)
from freedata_server import api_validations
from freedata_server import encryption
from freedata_server import command_message_send
from freedata_server import adif_udp_logger
from freedata_server import wavelog_api_logger
from freedata_server import command_norm
from freedata_server.context import AppContext, get_ctx
from freedata_server.norm.norm_transmission_iss import NormTransmissionISS


router = APIRouter()
broadcast_log = structlog.get_logger("broadcast")


def _retransmit_broadcast(ctx: AppContext, msg, message_id: str):
    """Runs in a worker thread that nothing waits for: log what fails."""
    try:
        NormTransmissionISS(ctx).retransmit_data(msg)
    except Exception as e:
        broadcast_log.error("[BROADCAST] Retransmit failed", message_id=message_id, error=str(e))


def _mgr_msgs(ctx: AppContext):
    return DatabaseManagerMessages(ctx)


def _mgr_attach(ctx: AppContext):
    return DatabaseManagerAttachments(ctx)


def _mgr_beacon(ctx: AppContext):
    return DatabaseManagerBeacon(ctx)


def _mgr_stations(ctx: AppContext):
    return DatabaseManagerStations(ctx)


def _mgr_broadcasts(ctx: AppContext):
    return DatabaseManagerBroadcasts(ctx)


# before GET /messages/{message_id}, which would take "log" as a message id
@router.get(
    "/messages/log",
    summary="Download the Message Log as CSV",
    tags=["FreeDATA"],
    response_class=Response,
    responses={
        200: {
            "description": "The CSV file, as a download (nothing is stored on the server). "
            "X-Total-Messages holds the number of messages in it.",
            "content": {
                "text/csv": {
                    "example": "Date/time (UTC);Sender;Receiver;Message;Attachments\r\n"
                    "2026-11-04 15:30:12;AA1AAA-1;QU1AAA-1;Hello;\r\n"
                }
            },
        },
        500: {
            "description": "The log could not be made.",
            "content": {"application/json": {"example": {"detail": {"error": "Could not make the message log."}}}},
        },
    },
)
async def get_freedata_message_log(ctx: AppContext = Depends(get_ctx)):
    """The successfully completed messages (sent: "transmitted", received:
    "received"), oldest first, as a semicolon separated CSV file in UTF-8
    with a byte order mark: date and time in UTC, sender, receiver, message
    text, attachment file names. The GUI saves it on the browser's computer."""
    try:
        log = await asyncio.to_thread(_mgr_msgs(ctx).message_log_csv)
    except Exception as e:
        api_abort(f"Could not make the message log: {e}", 500)
    return Response(
        content=log["csv"].encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{log["file_name"]}"',
            "X-Total-Messages": str(log["total_messages"]),
        },
    )


@router.get(
    "/messages/{message_id}",
    summary="Get Message by ID",
    tags=["FreeDATA"],
    responses={
        200: {"description": "Message found and returned."},
        404: {"description": "Message not found."},
    },
)
async def get_freedata_message(message_id: str, ctx: AppContext = Depends(get_ctx)):
    message = _mgr_msgs(ctx).get_message_by_id(message_id)
    if message is None:
        api_abort("Message not found", 404)
    return api_response(message)


@router.post(
    "/messages",
    summary="Transmit Message",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "Message stored as queued; it is sent in the background (listen before talk first). Its status follows as message-db events.",
            "content": {"application/json": {"example": {"destination": "XX1XXX-6", "body": "Hello FreeDATA"}}},
        },
        404: {
            "description": "The requested resource was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Resource not found."}}}},
        },
    },
)
async def post_freedata_message(payload: dict, ctx: AppContext = Depends(get_ctx)):
    # Store the message and send it in the background: the answer does not
    # wait for a clear channel. Its status (transmitting, transmitted, failed,
    # or still queued) follows as message-db events.
    try:
        api_validations.validate_message(payload)
    except ValueError as e:
        api_abort(str(e), 400)
    if not await start_tx_command(ctx, command_message_send.SendMessageCommand, payload):
        api_abort("Failed to store message.", 500)
    return api_response(payload)


@router.post(
    "/messages/{message_id}/adif",
    summary="Send Message ADIF Log",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "ADIF log sent successfully.",
            "content": {"application/json": {"example": {"adif_output": "ADIF data..."}}},
        },
        400: {
            "description": "Bad Request: The request was malformed or missing required parameters.",
            "content": {"application/json": {"example": {"detail": {"error": "Invalid message ID."}}}},
        },
        404: {
            "description": "The requested resource was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Message not found."}}}},
        },
    },
)
async def post_freedata_message_adif_log(message_id: str, ctx: AppContext = Depends(get_ctx)):
    adif = _mgr_msgs(ctx).get_message_by_id_adif(message_id)
    if not adif:
        api_abort("Message not found or ADIF unavailable", 404)
    # send logs
    adif_udp_logger.send_adif_qso_data(ctx, adif)
    wavelog_api_logger.send_wavelog_qso_data(ctx, adif)
    return api_response({"adif_output": adif})


@router.patch(
    "/messages/{message_id}",
    summary="Update Message by ID",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "Message updated successfully.",
            "content": {"application/json": {"example": {"is_read": True}}},
        },
        400: {
            "description": "Bad Request: The request was malformed or missing required parameters.",
            "content": {"application/json": {"example": {"detail": {"error": "Invalid parameters."}}}},
        },
        404: {
            "description": "Message not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Message not found."}}}},
        },
    },
)
async def patch_freedata_message(message_id: str, payload: dict, ctx: AppContext = Depends(get_ctx)):
    # update_message() returns a {"status": "failure"} dict (never None) for
    # unknown ids, so check existence explicitly before updating.
    if _mgr_msgs(ctx).get_message_by_id(message_id) is None:
        api_abort("Message not found", 404)
    if payload.get("action") == "retransmit":
        # a message moved to the end of the queue (send_last) goes back to its place
        update_result = _mgr_msgs(ctx).update_message(
            message_id, {"status": "queued", "priority": DatabaseManagerMessages.DEFAULT_PRIORITY}
        )
        if not update_result or update_result.get("status") != "success":
            api_abort("Error updating message", 500)
        _mgr_msgs(ctx).increment_message_attempts(message_id)
        result = {"message_id": message_id, "status": "queued"}
    else:
        result = _mgr_msgs(ctx).update_message(message_id, update_data=payload)
        if not result or result.get("status") != "success":
            api_abort("Error updating message", 500)
    return api_response(result)


@router.get(
    "/messages",
    summary="Get All Messages",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "List of all messages.",
            "content": {
                "application/json": {
                    "example": {
                        "total_messages": 1,
                        "messages": [
                            {
                                "id": "DXCALL-6_MYCALL-0_2024-04-12T20:39:05.302479",
                                "timestamp": "2024-04-12T20:39:05.302479",
                                "origin": "DXCALL-6",
                                "via": None,
                                "destination": "MYCALL-0",
                                "direction": "receive",
                                "body": "Hello !",
                                "attachments": [],
                                "status": "received",
                                "priority": 10,
                                "is_read": False,
                                "statistics": {
                                    "total_bytes": 120,
                                    "duration": 29.76698660850525,
                                    "bytes_per_minute": 241,
                                    "time_histogram": {
                                        "0": "2024-04-12T20:39:23.423169",
                                        "1": "2024-04-12T20:39:30.504638",
                                        "2": "2024-04-12T20:39:37.745075",
                                    },
                                    "snr_histogram": {"0": -6, "1": -6, "2": -6},
                                    "bpm_histogram": {"0": 198, "1": 265, "2": 252},
                                },
                            }
                        ],
                    }
                }
            },
        },
        404: {
            "description": "The requested resource was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Resource not found."}}}},
        },
    },
)
async def get_freedata_messages(attachment_data: bool = True, ctx: AppContext = Depends(get_ctx)):
    # ?attachment_data=false leaves out the attachments' base64 data (the GUI
    # reloads this list on every message-db event; it fetches an attachment's
    # data by its hash when it shows or saves it)
    result = _mgr_msgs(ctx).get_all_messages_json(attachment_data=attachment_data)
    return api_response(result)


@router.delete(
    "/messages/{message_id}",
    summary="Delete Message by ID",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "Message deleted successfully.",
            "content": {
                "application/json": {
                    "example": {
                        "message": "DXCALL-0_MYCALL-5_2024-04-04T17:22:14.002502 deleted",
                        "status": "success",
                    }
                }
            },
        },
        404: {
            "description": "Message not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Message not found"}}}},
        },
    },
)
async def delete_freedata_message(message_id: str, ctx: AppContext = Depends(get_ctx)):
    result = _mgr_msgs(ctx).delete_message(message_id)
    if result.get("status") != "success":
        if result.get("message") == "Message not found":
            api_abort("Message not found", 404)
        api_abort(result.get("message", "Error deleting message"), 409)
    return api_response({"message": f"{message_id} deleted", "status": "success"})


@router.get(
    "/queue",
    summary="Get the Message Queue",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "The messages waiting to be sent, in sending order; position counts from 1. "
            "Attachments are listed without their data.",
            "content": {
                "application/json": {
                    "example": {
                        "total_messages": 1,
                        "messages": [
                            {
                                "position": 1,
                                "id": "XX1XXX-0_XX2XXX-0_2026-01-01T12:00:00",
                                "timestamp": "2026-01-01T12:00:00",
                                "destination": "XX2XXX-0",
                                "body": "Hello",
                                "attachments": [{"name": "photo.jpg", "type": "image/jpeg"}],
                                "status": "queued",
                                "attempt": 0,
                                "priority": 10,
                                "encrypted": False,
                            }
                        ],
                    }
                }
            },
        }
    },
)
async def get_freedata_queue(ctx: AppContext = Depends(get_ctx)):
    """The messages waiting to be sent, in the order they go out: the one being
    sent ('transmitting') first, then the queued ones."""
    queue = await asyncio.to_thread(_mgr_msgs(ctx).get_queue)
    return api_response({"total_messages": len(queue), "messages": queue})


@router.delete(
    "/queue/{message_id}",
    summary="Delete a Queued Message",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "The message was deleted.",
            "content": {"application/json": {"example": {"message": "<message_id> deleted", "status": "success"}}},
        },
        404: {"description": "Message not found."},
        409: {"description": "The message is being sent, or could not be deleted."},
    },
)
async def delete_freedata_queued_message(message_id: str, ctx: AppContext = Depends(get_ctx)):
    """Deletes a queued message. Refused (409) while it is being sent, including
    while SendMessageCommand waits for a free channel to send it."""
    if not ctx.state_manager.claim_message_transmit(message_id):
        api_abort("Message is being sent", 409)
    try:
        result = await asyncio.to_thread(_mgr_msgs(ctx).delete_message, message_id, True)
    finally:
        ctx.state_manager.release_message_transmit(message_id)
    if result.get("status") != "success":
        if result.get("message") == "Message not found":
            api_abort("Message not found", 404)
        api_abort(result.get("message", "Error deleting message"), 409)
    return api_response({"message": f"{message_id} deleted", "status": "success"})


@router.patch(
    "/queue/{message_id}",
    summary="Reorder a Queued Message",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "The message was moved behind the other queued ones.",
            "content": {
                "application/json": {"example": {"message_id": "<message_id>", "status": "queued", "position": "last"}}
            },
        },
        400: {"description": "Invalid action."},
        404: {"description": "Message not found."},
        409: {"description": "Only a queued message can be moved."},
    },
)
async def patch_freedata_queued_message(message_id: str, payload: dict, ctx: AppContext = Depends(get_ctx)):
    """{"action": "send_last"} moves a queued message behind every other one."""
    if payload.get("action") != "send_last":
        api_abort("Invalid action", 400)
    result = await asyncio.to_thread(_mgr_msgs(ctx).send_last, message_id)
    if result.get("status") != "success":
        if result.get("message") == "Message not found":
            api_abort("Message not found", 404)
        api_abort(result.get("message", "Error moving message"), 409)
    return api_response({"message_id": message_id, "status": "queued", "position": "last"})


@router.get(
    "/messages/{message_id}/attachments",
    summary="Get Attachments by Message ID",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "List of attachments for the specified message.",
            "content": {
                "application/json": {
                    "example": {
                        "attachments": [
                            {
                                "id": "attachment1",
                                "filename": "file1.txt",
                                "file_size": 1024,
                                "file_type": "text/plain",
                                "data_sha512": "abcdef1234567890...",
                            },
                            {
                                "id": "attachment2",
                                "filename": "image.png",
                                "file_size": 2048,
                                "file_type": "image/png",
                                "data_sha512": "123456abcdef7890...",
                            },
                        ]
                    }
                }
            },
        },
        404: {
            "description": "The requested resource was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Resource not found."}}}},
        },
    },
)
async def get_message_attachments(message_id: str, ctx: AppContext = Depends(get_ctx)):
    attachments = _mgr_attach(ctx).get_attachments_by_message_id_json(message_id)
    return api_response({"attachments": attachments})


@router.get(
    "/messages/attachment/{data_sha512}",
    summary="Get Attachment by SHA512",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "Retrieve a specific attachment by its SHA512 hash.",
            "content": {
                "application/json": {
                    "example": {
                        "id": "attachment1",
                        "filename": "file1.txt",
                        "file_size": 1024,
                        "file_type": "text/plain",
                        "data_sha512": "abcdef1234567890...",
                    }
                }
            },
        },
        404: {
            "description": "The requested attachment was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Attachment not found."}}}},
        },
    },
)
async def get_message_attachment(data_sha512: str, ctx: AppContext = Depends(get_ctx)):
    attachment = _mgr_attach(ctx).get_attachment_by_sha512(data_sha512)
    if attachment is None:
        api_abort("Attachment not found", 404)
    return api_response(attachment)


@router.get(
    "/beacons",
    summary="Get Received Beacons",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "List of received beacons.",
            "content": {
                "application/json": {
                    "example": {
                        "total_beacons": 2,
                        "beacons": [
                            {
                                "id": "DXCALL-0_MYCALL-5_2024-04-04T17:22:14.002502",
                                "timestamp": "2024-04-04T17:22:14.002502",
                                "origin": "DXCALL-0",
                                "via": None,
                                "destination": "MYCALL-5",
                                "direction": "receive",
                                "body": "Hello FreeDATA",
                                "attachments": [],
                                "status": "received",
                                "priority": 10,
                                "is_read": False,
                                "statistics": {
                                    "total_bytes": 120,
                                    "duration": 29.77,
                                    "bytes_per_minute": 241,
                                    "time_histogram": {
                                        "0": "2024-04-04T17:22:23.423169",
                                        "1": "2024-04-04T17:22:30.504638",
                                        "2": "2024-04-04T17:22:37.745075",
                                    },
                                    "snr_histogram": {"0": -6, "1": -6, "2": -6},
                                    "bpm_histogram": {"0": 198, "1": 265, "2": 252},
                                },
                            }
                        ],
                    }
                }
            },
        },
        400: {
            "description": "Bad Request: The request was malformed or missing required parameters.",
            "content": {"application/json": {"example": {"detail": {"error": "Invalid request."}}}},
        },
        404: {
            "description": "The requested resource was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Resource not found."}}}},
        },
        500: {
            "description": "Internal Server Error: An unexpected error occurred on the server.",
            "content": {"application/json": {"example": {"detail": {"error": "Internal server error."}}}},
        },
    },
)
async def get_all_beacons(ctx: AppContext = Depends(get_ctx)):
    beacons = _mgr_beacon(ctx).get_all_beacons()
    return api_response(beacons)


@router.get(
    "/beacons/{callsign}",
    summary="Get Beacon by Callsign",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "List of beacons from the specified callsign.",
            "content": {
                "application/json": {
                    "example": {
                        "beacons": [
                            {
                                "id": "DXCALL-0_MYCALL-5_2024-04-04T17:22:14.002502",
                                "timestamp": "2024-04-04T17:22:14.002502",
                                "origin": "DXCALL-0",
                                "via": None,
                                "destination": "MYCALL-5",
                                "direction": "receive",
                                "body": "Hello FreeDATA",
                                "attachments": [],
                                "status": "received",
                                "priority": 10,
                                "is_read": False,
                                "statistics": {
                                    "total_bytes": 120,
                                    "duration": 29.77,
                                    "bytes_per_minute": 241,
                                    "time_histogram": {
                                        "0": "2024-04-04T17:22:23.423169",
                                        "1": "2024-04-04T17:22:30.504638",
                                        "2": "2024-04-04T17:22:37.745075",
                                    },
                                    "snr_histogram": {"0": -6, "1": -6, "2": -6},
                                    "bpm_histogram": {"0": 198, "1": 265, "2": 252},
                                },
                            }
                        ]
                    }
                }
            },
        },
        400: {
            "description": "Bad Request: The request was malformed or missing required parameters.",
            "content": {"application/json": {"example": {"detail": {"error": "Invalid request."}}}},
        },
        404: {
            "description": "The requested resource was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Resource not found."}}}},
        },
        500: {
            "description": "Internal Server Error: An unexpected error occurred on the server.",
            "content": {"application/json": {"example": {"detail": {"error": "Internal server error."}}}},
        },
    },
)
async def get_beacons_by_callsign(callsign: str, ctx: AppContext = Depends(get_ctx)):
    beacons = _mgr_beacon(ctx).get_beacons_by_callsign(callsign)
    return api_response(beacons)


@router.get(
    "/station/{callsign}",
    summary="Get Station Info",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "Retrieve station information by callsign.",
            "content": {
                "application/json": {
                    "example": {
                        "callsign": "MYCALL-0",
                        "location": "Springfield",
                        "frequency": "14093000",
                        "mode": "PKTUSB",
                        "status": "active",
                        "additional_info": "Station details here.",
                    }
                }
            },
        },
        400: {
            "description": "Bad Request: The request was malformed or missing required parameters.",
            "content": {"application/json": {"example": {"detail": {"error": "Invalid callsign parameter."}}}},
        },
        404: {
            "description": "The requested station was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Station not found."}}}},
        },
        500: {
            "description": "Internal Server Error: An unexpected error occurred on the server.",
            "content": {"application/json": {"example": {"detail": {"error": "Internal server error."}}}},
        },
    },
)
async def get_station_info(callsign: str, ctx: AppContext = Depends(get_ctx)):
    station = _mgr_stations(ctx).get_station(callsign)
    if station is None:
        api_abort("Station not found", 404)
    return api_response(station)


@router.post(
    "/station/{callsign}",
    summary="Set Station Info",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "Station information updated successfully.",
            "content": {
                "application/json": {
                    "example": {
                        "callsign": "MYCALL-0",
                        "location": "Springfield",
                        "frequency": "14093000",
                        "mode": "PKTUSB",
                        "status": "active",
                        "additional_info": "Updated station details.",
                    }
                }
            },
        },
        400: {
            "description": "Bad Request: The request was malformed or missing required parameters.",
            "content": {"application/json": {"example": {"detail": {"error": "Invalid input data."}}}},
        },
        404: {
            "description": "The requested station was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Station not found."}}}},
        },
        500: {
            "description": "Internal Server Error: An unexpected error occurred on the server.",
            "content": {"application/json": {"example": {"detail": {"error": "Internal server error."}}}},
        },
    },
)
async def set_station_info(callsign: str, payload: dict, ctx: AppContext = Depends(get_ctx)):
    info = payload.get("info")
    if not isinstance(info, dict):
        api_abort("Invalid input data", 400)
    # update_station_info() creates unknown stations and returns True/False
    result = _mgr_stations(ctx).update_station_info(callsign, new_info=info)
    if not result:
        api_abort("Error updating station info", 500)
    return api_response(result)


def _encryption_callsign(callsign: str) -> str:
    """Validates a callsign the same way message destinations are
    (MessageP2P.from_api_params), so keys match the stored destination."""
    callsign = callsign.strip()
    if not api_validations.validate_freedata_callsign(callsign):
        callsign = f"{callsign}-0"
    if not api_validations.validate_freedata_callsign(callsign):
        api_abort("Invalid callsign", 400)
    return callsign


def _encryption_status(ctx: AppContext, callsign: str) -> dict:
    db = DatabaseManagerEncryption(ctx)
    keys = ctx.station_keys
    if keys.has(callsign):
        key_source = "station"
    elif keys.key_for(callsign) is not None:
        key_source = "common"
    else:
        key_source = None
    return {
        "callsign": callsign,
        "enabled": _mgr_stations(ctx).is_encryption_enabled(callsign),
        # messages to the station are encrypted (its own setting or the common key setting)
        "encrypted": encryption_wanted(ctx, callsign),
        "common_key_enabled": keys.common_enabled(),
        "key_loaded": keys.has(callsign),
        "fingerprint": keys.fingerprint(callsign),
        "key_source": key_source,
        "pending_received": db.count_pending(callsign),
        "waiting_to_send": db.count_key_required(callsign),
    }


@router.get(
    "/station/{callsign}/encryption",
    summary="Get Station Encryption Status",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "Encryption setting and key state of a station.",
            "content": {
                "application/json": {
                    "example": {
                        "callsign": "XX1XXX-0",
                        "enabled": True,
                        "encrypted": True,
                        "common_key_enabled": False,
                        "key_loaded": False,
                        "fingerprint": None,
                        "key_source": None,
                        "pending_received": 1,
                        "waiting_to_send": 0,
                    }
                }
            },
        },
        400: {"description": "Invalid callsign."},
    },
)
async def get_station_encryption(callsign: str, ctx: AppContext = Depends(get_ctx)):
    return api_response(_encryption_status(ctx, _encryption_callsign(callsign)))


@router.patch(
    "/station/{callsign}/encryption",
    summary="Turn Station Encryption On or Off",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "Encryption setting updated. Returns the encryption status.",
            "content": {"application/json": {"example": {"enabled": True}}},
        },
        400: {"description": "Invalid callsign or 'enabled' missing."},
        500: {"description": "Database error."},
    },
)
async def patch_station_encryption(callsign: str, payload: dict, ctx: AppContext = Depends(get_ctx)):
    # Most amateur radio licences forbid encrypted messages - the GUI shows a
    # warning before calling this endpoint with enabled=True.
    callsign = _encryption_callsign(callsign)
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        api_abort("'enabled' must be true or false", 400)
    if not _mgr_stations(ctx).set_encryption_enabled(callsign, enabled):
        api_abort("Error updating encryption setting", 500)
    encryption_log.info("[ENCRYPTION] Encryption " + ("on" if enabled else "off"), callsign=callsign)
    if enabled:
        # no Explorer or PSK Reporter reporting while encryption is in use
        disable_reporting(ctx)
    return api_response(_encryption_status(ctx, callsign))


@router.put(
    "/station/{callsign}/encryption/key",
    summary="Enter Station Encryption Key",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": (
                "Key accepted and held in memory. Waiting received messages are decrypted "
                "and messages waiting for the key are queued again."
            ),
            "content": {"application/json": {"example": {"key_loaded": True, "decrypted": 1, "requeued": 0}}},
        },
        400: {"description": "Invalid key, or the key does not decrypt the waiting messages."},
    },
)
async def put_station_encryption_key(callsign: str, payload: dict, ctx: AppContext = Depends(get_ctx)):
    callsign = _encryption_callsign(callsign)
    try:
        # scrypt for passphrases takes a moment, keep it off the event loop
        key = await asyncio.to_thread(encryption.parse_key, payload.get("key"))
    except ValueError as e:
        encryption_log.warning("[ENCRYPTION] Invalid key rejected", callsign=callsign)
        api_abort(str(e), 400)

    decrypted, still_pending = await asyncio.to_thread(decrypt_pending_messages, ctx, callsign, key)
    if still_pending and not decrypted:
        encryption_log.warning("[ENCRYPTION] Key rejected, it does not decrypt the waiting messages", callsign=callsign)
        api_abort("This key does not decrypt the messages received from this station", 400)

    ctx.station_keys.set(callsign, key)
    requeued = DatabaseManagerEncryption(ctx).requeue_key_required(callsign)
    encryption_log.info("[ENCRYPTION] Key entered", callsign=callsign, decrypted=decrypted, requeued=requeued)
    if decrypted:
        ctx.event_manager.freedata_message_db_change()
    result = _encryption_status(ctx, callsign)
    result.update({"decrypted": decrypted, "requeued": requeued})
    return api_response(result)


@router.delete(
    "/station/{callsign}/encryption/key",
    summary="Forget Station Encryption Key",
    tags=["FreeDATA"],
    responses={200: {"description": "Key removed from memory. Returns the encryption status."}},
)
async def delete_station_encryption_key(callsign: str, ctx: AppContext = Depends(get_ctx)):
    callsign = _encryption_callsign(callsign)
    ctx.station_keys.remove(callsign)
    encryption_log.info("[ENCRYPTION] Key removed from memory", callsign=callsign)
    return api_response(_encryption_status(ctx, callsign))


def _common_key_status(ctx: AppContext) -> dict:
    return {
        "enabled": ctx.station_keys.common_enabled(),
        "key_loaded": ctx.station_keys.get_common() is not None,
        "fingerprint": ctx.station_keys.common_fingerprint(),
    }


@router.get(
    "/encryption/common-key",
    summary="Get Common Encryption Key Status",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": (
                "Whether the common key setting ([MESSAGES] enable_common_key) is on and the "
                "common key has been entered."
            ),
            "content": {
                "application/json": {
                    "example": {"enabled": True, "key_loaded": True, "fingerprint": "1A2B 3C4D 5E6F 7A8B"}
                }
            },
        }
    },
)
async def get_common_encryption_key(ctx: AppContext = Depends(get_ctx)):
    return api_response(_common_key_status(ctx))


@router.put(
    "/encryption/common-key",
    summary="Enter Common Encryption Key",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": (
                "Key accepted and held in memory. If the common key setting is on, waiting received "
                "messages it fits are decrypted and messages waiting for a key are queued again."
            ),
            "content": {"application/json": {"example": {"key_loaded": True, "decrypted": 2, "requeued": 1}}},
        },
        400: {"description": "Invalid key."},
    },
)
async def put_common_encryption_key(payload: dict, ctx: AppContext = Depends(get_ctx)):
    try:
        # scrypt for passphrases takes a moment, keep it off the event loop
        key = await asyncio.to_thread(encryption.parse_key, payload.get("key"))
    except ValueError as e:
        encryption_log.warning("[ENCRYPTION] Invalid common key rejected")
        api_abort(str(e), 400)
    ctx.station_keys.set_common(key)
    decrypted, requeued = await asyncio.to_thread(common_key_changed, ctx)
    encryption_log.info("[ENCRYPTION] Common key entered", decrypted=decrypted, requeued=requeued)
    result = _common_key_status(ctx)
    result.update({"decrypted": decrypted, "requeued": requeued})
    return api_response(result)


@router.delete(
    "/encryption/common-key",
    summary="Forget Common Encryption Key",
    tags=["FreeDATA"],
    responses={200: {"description": "Common key removed from memory. Returns the common key status."}},
)
async def delete_common_encryption_key(ctx: AppContext = Depends(get_ctx)):
    ctx.station_keys.remove_common()
    encryption_log.info("[ENCRYPTION] Common key removed from memory")
    return api_response(_common_key_status(ctx))


@router.get(
    "/broadcasts",
    summary="Get All Broadcast Messages",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "Every stored broadcast, sent and received. Times are Unix seconds; "
            "payload_data holds base64. An empty list also if the database cannot be "
            "read.",
            "content": {
                "application/json": {
                    "example": [
                        {
                            "id": "0f3a...",
                            "origin": "XX1XXX-0",
                            "timestamp": 1767200000.0,
                            "domain": "TEST-0",
                            "gridsquare": "KP20",
                            "msg_type": "message",
                            "priority": 1,
                            "payload_size": 5,
                            "payload_data": {"bursts": {"1": "aGVsbG8="}, "final": "aGVsbG8="},
                            "direction": "receive",
                            "status": "received",
                            "error_reason": None,
                            "received_at": 1767200005.0,
                            "nexttransmission_at": 1767200005.0,
                            "expires_at": 1767286400.0,
                            "repairing_callsigns": None,
                            "frequency": 7053000,
                            "is_read": False,
                            "total_bursts": 1,
                            "checksum": "3610a686",
                        }
                    ]
                }
            },
        }
    },
)
async def get_freedata_broadcasts(ctx: AppContext = Depends(get_ctx)):
    """All stored broadcast messages, unfiltered."""
    # filters = {k: v for k, v in ctx.config_manager.read().get('FILTERS', {}).items()}
    # use query params if needed
    # filters = dict(ctx.request.query_params)
    result = _mgr_broadcasts(ctx).get_all_broadcasts_json()
    return api_response(result)


@router.get(
    "/broadcasts/{domain}/",
    summary="Get Broadcasts per Domain",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "The domain's broadcasts, oldest first, keyed by the domain as stored. An "
            "empty object if there are none.",
            "content": {
                "application/json": {
                    "example": {
                        "TEST-0": [
                            {
                                "id": "0f3a...",
                                "origin": "XX1XXX-0",
                                "timestamp": 1767200000.0,
                                "domain": "TEST-0",
                                "gridsquare": "KP20",
                                "msg_type": "message",
                                "priority": 1,
                                "payload_size": 5,
                                "payload_data": {"bursts": {"1": "aGVsbG8="}, "final": "aGVsbG8="},
                                "direction": "receive",
                                "status": "received",
                                "error_reason": None,
                                "received_at": 1767200005.0,
                                "nexttransmission_at": 1767200005.0,
                                "expires_at": 1767286400.0,
                            }
                        ]
                    }
                }
            },
        }
    },
)
async def get_freedata_broadcasts_per_domain(domain: str, ctx: AppContext = Depends(get_ctx)):
    """The broadcasts of one domain, matched regardless of case. Read-only."""
    result = _mgr_broadcasts(ctx).get_broadcasts_per_domain_json(domain)
    return api_response(result)


@router.patch(
    "/broadcasts/{domain}/read",
    summary="Mark Broadcast Domain as Read",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "The number of broadcasts that were unread; 0 for an unknown domain.",
            "content": {"application/json": {"example": {"domain": "TEST-0", "marked_read": 2, "status": "success"}}},
        }
    },
)
async def patch_freedata_broadcast_domain_read(domain: str, ctx: AppContext = Depends(get_ctx)):
    """Marks the domain's broadcasts as read."""
    # explicit counterpart of the (side-effect free) GET /broadcasts/{domain}/
    count = _mgr_broadcasts(ctx).mark_domain_as_read(domain)
    return api_response({"domain": domain, "marked_read": count, "status": "success"})


@router.get(
    "/broadcasts/domains",
    summary="Get Broadcast Domains",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "One entry per domain with its counts and newest broadcast. An empty object "
            "if there are none.",
            "content": {
                "application/json": {
                    "example": {
                        "TEST-0": {
                            "message_count": 3,
                            "unread_count": 1,
                            "last_message_id": "0f3a...",
                            "last_payload": {"bursts": {"1": "aGVsbG8="}, "final": "aGVsbG8="},
                            "last_message_timestamp": 1767200000.0,
                            "last_origin": "XX1XXX-0",
                        }
                    }
                }
            },
        }
    },
)
async def get_freedata_broadcast_domains(ctx: AppContext = Depends(get_ctx)):
    """The domains that have broadcasts, with a summary of each."""
    # filters = {k: v for k, v in ctx.config_manager.read().get('FILTERS', {}).items()}
    # use query params if needed
    # filters = dict(ctx.request.query_params)
    result = _mgr_broadcasts(ctx).get_broadcast_domains_json()
    return api_response(result)


# the per-domain GET without the trailing slash too. Registered after
# /broadcasts/domains, which keeps that path (a domain named "domains" needs
# the slash)
router.add_api_route(
    "/broadcasts/{domain}",
    get_freedata_broadcasts_per_domain,
    methods=["GET"],
    summary="Get Broadcats per Domain",
    tags=["FreeDATA"],
    include_in_schema=False,
)


@router.delete(
    "/broadcasts/{id}",
    summary="Delete Message or Broadcast by ID",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "The broadcast, or every broadcast of the domain, was deleted.",
            "content": {"application/json": {"example": {"message": "<id> deleted", "status": "success"}}},
        },
        404: {"description": "Broadcast message or domain not found."},
        500: {"description": "Database error."},
    },
)
async def delete_freedata_broadcast_domain(id: str, ctx: AppContext = Depends(get_ctx)):
    """The id is tried as a broadcast id first, then as a domain."""
    # delete_broadcast_message_or_domain() always returns a dict; check its status
    result = _mgr_broadcasts(ctx).delete_broadcast_message_or_domain(id)
    if result.get("status") != "success":
        if result.get("status") == "not_found":
            api_abort("Broadcast message or domain not found", 404)
        api_abort(result.get("message", "Error deleting broadcast"), 500)
    return api_response({"message": f"{id} deleted", "status": "success"})


@router.patch(
    "/broadcasts/{id}",
    summary="Retransmit Broadcast by ID",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "The retransmission was started; the response does not wait for it.",
            "content": {"application/json": {"example": {"message_id": "<id>", "status": "retransmit started"}}},
        },
        400: {"description": "Invalid action."},
        404: {"description": "Message not found."},
    },
)
async def patch_freedata_broadcast_domain(id: str, payload: dict, ctx: AppContext = Depends(get_ctx)):
    """{"action": "retransmit"} sends a stored broadcast again."""
    if payload.get("action") == "retransmit":
        # check existence before touching the attempts counter
        if _mgr_broadcasts(ctx).get_broadcast_per_id(id) is None:
            api_abort("Message not found", 404)
        _mgr_broadcasts(ctx).increment_attempts(id)
        msg = _mgr_broadcasts(ctx).get_broadcast_per_id(id, get_object=True)
        if msg:
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, _retransmit_broadcast, ctx, msg, id)
            return api_response({"message_id": id, "status": "retransmit started"})
        else:
            api_abort("Message not found", 404)

    api_abort("Invalid action", 400)


@router.post(
    "/broadcasts",
    summary="Transmit Broadcast",
    tags=["FreeDATA"],
    responses={
        200: {
            "description": "The broadcast was transmitted.",
            "content": {"application/json": {"example": {"message": "broadcast transmitted", "status": "success"}}},
        },
        400: {"description": "Invalid origin or domain."},
        409: {
            "description": "Group chat is disabled, or the transmission was stopped while waiting for a clear channel."
        },
        500: {"description": "Failed to transmit the broadcast."},
        503: {"description": "Not sent: the channel stayed busy with another FreeDATA station's traffic."},
    },
)
async def post_freedata_broadcast(payload: dict, ctx: AppContext = Depends(get_ctx)):
    """Takes origin, domain, data (base64), type, gridsquare and optionally priority.
    Answers 503 if the channel gate dropped the transmission."""
    if not ctx.config_manager.config["EXP"]["enable_groupchat"]:
        api_abort("Group chat is disabled (EXP.enable_groupchat), broadcast not transmitted.", 409)
    # the frame carries origin and domain like a call sign
    for key in ("origin", "domain"):
        if api_validations.broadcast_address(payload.get(key)) is None:
            api_abort(f"Invalid {key}: up to 7 letters or digits, optionally -SSID (0-63).", 400)
    if not await enqueue_tx_command(ctx, command_norm.Norm, payload):
        api_abort("Failed to transmit broadcast.", 500)
    return api_response({"message": "broadcast transmitted", "status": "success"})
