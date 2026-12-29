@echo off
REM Place this batch file in FreeData/freedata_server and then run it to list the
REM audio devices; the first column is the ID for input_device / output_device in config.ini
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"

python -c "from freedata_server.audio import fetch_audio_devices as f; i, o = [], []; f(i, o); print('Input devices:'); [print(d['id'], d['name'], d['api'], sep='  ') for d in i]; print('Output devices:'); [print(d['id'], d['name'], d['api'], sep='  ') for d in o]"

pause