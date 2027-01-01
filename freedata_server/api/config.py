import asyncio

import structlog
from fastapi import APIRouter, Depends
from freedata_server.api.common import api_abort
from freedata_server import api_validations as validations
from freedata_server import callsign_blacklist
from freedata_server import frequency_list
from freedata_server.context import AppContext, get_ctx
from freedata_server.log_handler import set_debug_logging, set_temp_logging
from freedata_server.message_p2p import common_key_changed, encryption_log, EXPLORER_SETTINGS
from freedata_server.message_system_db_station import DatabaseManagerStations

router = APIRouter()
modem_log = structlog.get_logger("Modem")

# settings the server applies while it runs: changing them does not restart the modem
NO_RESTART_SETTINGS = {
    ("STATION", "enable_log_to_temp"),
    ("STATION", "enable_debug_log"),
    # read at every received CQ (CQFrameHandler.should_respond)
    ("STATION", "respond_to_cq"),
}


def modem_settings(cfg: dict) -> dict:
    """The config without the GUI section and NO_RESTART_SETTINGS (GUI-only
    keys such as distance_unit are not used by the modem)."""
    return {
        section: {key: value for key, value in settings.items() if (section, key) not in NO_RESTART_SETTINGS}
        for section, settings in cfg.items()
        if section != "GUI"
    }


@router.get(
    "/",
    summary="Get Modem Configuration",
    tags=["Configuration"],
    responses={
        200: {
            "description": "Current modem configuration settings.",
            "content": {
                "application/json": {
                    "example": {
                        "AUDIO": {
                            "input_device": "2fc0",
                            "output_device": "3655",
                            "rx_audio_level": 0,
                            "tx_audio_level": 2,
                        },
                        "MESSAGES": {"enable_auto_repeat": True},
                        "MODEM": {
                            "enable_morse_identifier": False,
                            "enable_socket_interface": False,
                            "maximum_bandwidth": 2438,
                            "tx_delay": 200,
                        },
                        "NETWORK": {"modemaddress": "", "modemport": 5000},
                        "RADIO": {
                            "control": "rigctld",
                            "data_bits": 8,
                            "model_id": 1001,
                            "ptt_port": "ignore",
                            "ptt_type": "RIG",
                            "serial_dcd": "NONE",
                            "serial_dtr": "OFF",
                            "serial_handshake": "ignore",
                            "serial_port": "/dev/cu.Bluetooth-Incoming-Port",
                            "serial_speed": 38400,
                            "stop_bits": 1,
                        },
                        "RIGCTLD": {
                            "arguments": "",
                            "command": "",
                            "ip": "127.0.0.1",
                            "path": "",
                            "port": 4532,
                        },
                        "SOCKET_INTERFACE": {
                            "cmd_port": 0,
                            "data_port": 0,
                            "enable": False,
                            "host": "",
                        },
                        "STATION": {
                            "enable_explorer": True,
                            "enable_stats": True,
                            "mycall": "LA3QMA",
                            "mygrid": "JP20ql",
                            "myssid": 0,
                            "ssid_list": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
                            "respond_to_cq": True,
                            "iaru_region": 1,
                        },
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
async def get_config(ctx: AppContext = Depends(get_ctx)):
    """
    Retrieve the current modem configuration.

    Returns:
        dict: The modem configuration settings.
    """
    cfg = ctx.config_manager.config
    if cfg is None:
        api_abort("Configuration not found", 404)
    return cfg


@router.post(
    "/",
    summary="Update Modem Configuration",
    tags=["Configuration"],
    responses={
        200: {
            "description": "Modem configuration updated successfully.",
            "content": {
                "application/json": {
                    "example": {
                        "AUDIO": {
                            "input_device": "2fc0",
                            "output_device": "3655",
                            "rx_audio_level": 0,
                            "tx_audio_level": 2,
                        },
                        # ...
                    }
                }
            },
        },
        400: {
            "description": "Invalid configuration data.",
            "content": {"application/json": {"example": {"detail": {"error": "Invalid config"}}}},
        },
        500: {
            "description": "Error writing configuration.",
            "content": {"application/json": {"example": {"detail": {"error": "Error writing config"}}}},
        },
        404: {
            "description": "The requested resource was not found.",
            "content": {"application/json": {"example": {"detail": {"error": "Resource not found."}}}},
        },
    },
)
async def post_config(
    new_cfg: dict,
    ctx: AppContext = Depends(get_ctx),
):
    """
    Update the modem configuration with new settings.

    Parameters:
        new_cfg (dict): The new configuration payload.
        ctx (AppContext): Injected application context.

    Returns:
        dict: The updated modem configuration.

    Raises:
        HTTPException via api_abort on validation or write errors.
    """
    if not isinstance(new_cfg, dict) or not all(isinstance(settings, dict) for settings in new_cfg.values()):
        api_abort("Invalid configuration", 400)

    # The frequency presets are saved through POST /radio/frequencies only: a
    # client sending the whole config back would otherwise overwrite them
    # with the copy it read earlier
    new_cfg.pop(frequency_list.SECTION, None)

    # A client may send only the settings it changed: they are merged into the
    # stored config, and the checks below run on the result. A client that
    # sends its whole copy overwrites every setting with what it read earlier,
    # including what another client (a second GUI tab) changed meanwhile: on
    # 2026-11-20 a tab opened before the call sign was changed wrote the old
    # call sign back when its user changed the SSID.
    old_cfg = ctx.config_manager.read()
    merged = {section: dict(settings) for section, settings in old_cfg.items() if section != frequency_list.SECTION}
    for section, settings in new_cfg.items():
        merged.setdefault(section, {}).update(settings)

    # Validate (and normalize) the call sign and locator of the result
    if not validations.validate_remote_config(merged):
        api_abort("Invalid configuration", 400)

    # Blacklist entries are regular expressions: refuse one that is not
    # (checked only when the list is sent, so an entry already in a
    # hand-edited config.ini does not block saving other settings)
    if isinstance(new_cfg.get("STATION"), dict) and "callsign_blacklist" in new_cfg["STATION"]:
        bad = callsign_blacklist.invalid_entries(merged["STATION"].get("callsign_blacklist"))
        if bad:
            api_abort(f"Invalid callsign blacklist entry (not a regular expression): {', '.join(bad)}", 400)

    # No Explorer or PSK Reporter reporting while encryption is in use: the
    # common key setting in this config, or encryption on for any station
    if merged.get("MESSAGES", {}).get("enable_common_key") or DatabaseManagerStations(ctx).any_encryption_enabled():
        station = merged.get("STATION", {})
        off = [key for key in EXPLORER_SETTINGS if station.get(key)]
        for key in off:
            station[key] = False
        if off:
            encryption_log.info("[ENCRYPTION] Explorer reporting kept off, encryption is in use", settings=off)
        if ctx.pskreporter.status()["enabled"]:
            ctx.pskreporter.set_enabled(False)
            encryption_log.info("[ENCRYPTION] PSK Reporter switched off, encryption is in use")

    # Nothing changed
    if {section: settings for section, settings in old_cfg.items() if section != frequency_list.SECTION} == merged:
        return old_cfg

    # Write new config
    if not ctx.config_manager.write(merged):
        api_abort("Error writing configuration", 500)

    updated = ctx.config_manager.read()

    common_was_on = bool(old_cfg.get("MESSAGES", {}).get("enable_common_key"))
    common_is_on = bool(updated.get("MESSAGES", {}).get("enable_common_key"))
    if common_is_on != common_was_on:
        encryption_log.info("[ENCRYPTION] Common key setting " + ("on" if common_is_on else "off"))
    # common key switched on: decrypt and send what waited for a key
    if common_is_on and not common_was_on:
        decrypted, requeued = await asyncio.to_thread(common_key_changed, ctx)
        if decrypted or requeued:
            encryption_log.info("[ENCRYPTION] Common key used", decrypted=decrypted, requeued=requeued)

    fsk_was_on = bool(old_cfg.get("MODEM", {}).get("enable_fsk"))
    fsk_is_on = bool(updated.get("MODEM", {}).get("enable_fsk"))
    if fsk_is_on != fsk_was_on:
        modem_log.info("[MODEM] FSK modes " + ("enabled" if fsk_is_on else "disabled"))

    # debug lines in the logs, switched at once
    debug_was_on = bool(old_cfg.get("STATION", {}).get("enable_debug_log"))
    debug_is_on = bool(updated.get("STATION", {}).get("enable_debug_log"))
    if debug_is_on != debug_was_on:
        set_debug_logging(debug_is_on)

    # the temp-directory log file, switched at once
    log_was_on = bool(old_cfg.get("STATION", {}).get("enable_log_to_temp"))
    log_is_on = bool(updated.get("STATION", {}).get("enable_log_to_temp"))
    if log_is_on != log_was_on:
        path = set_temp_logging(log_is_on)
        state = getattr(ctx, "state_manager", None)
        if state is not None:
            state.set("temp_log_file", path)

    # Trigger modem restart, unless only the GUI section or settings applied
    # while running (NO_RESTART_SETTINGS) changed
    if modem_settings(old_cfg) != modem_settings(updated):
        ctx.modem_service.put("restart")

    # let open GUI tabs show the change (they reload the config)
    events = getattr(ctx, "event_manager", None)
    if events is not None:
        events.config_changed()

    # Return updated configuration
    return updated
