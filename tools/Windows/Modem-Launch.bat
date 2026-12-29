REM Place this batch file in FreeData/freedata_server and then run it
REM ie. c:\FD-Src\freedata_server

REM Set environment variable to let modem know where to find config, change if you need to specify a different config
set "FREEDATA_CONFIG=.\config.ini"

REM The server imports the freedata_server package: run it as a module, with the
REM FreeDATA folder (the parent of this one) on the module path
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"

REM launch freedata_server
python -m freedata_server.server

pause
