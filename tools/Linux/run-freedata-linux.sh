#!/bin/bash
#
# Simple script to run FreeDATA in Linux
# Dj Merrill - N1JOV
#
# Run this script in the directory that contains the "FreeDATA", 
# "FreeDATA-venv", and "FreeDATA-hamlib" directories 
# created by the install-freedata-linux.sh script
#
# A log file is created in this directory:
# FreeDATA-server.log: debug output from the server process
# To view live, "tail -f FreeDATA-server.log"
#
# We expect the config.ini file to be at $HOME/.config/FreeDATA/config.ini
# If it isn't found, we copy config.ini.example there
#
# 1.11: 01 Jan 2027
#	Closing the terminal window (or SIGTERM) stops the server too; in its
#	own session it kept running unseen. On exit, stop only the rigctld the
#	server started, not the first one found
# 1.10: 12 Nov 2026
#	Start the server in its own session (setsid): Ctrl-C in the terminal
#	reached the server and the rigctld it started directly, and the trap
#	below sent the server a second SIGINT, which made it skip its own
#	shutdown; rigctld died before FreeDATA could release PTT
# 1.9:  09 May 2025 (deej)
#	Add a check to make sure the FD server terminated properly
# 1.8:  22 May 2024 (DJ2LS)
#	add support for browser based gui
# 1.7:  22 May 2024
#	Slightly change the way we shutdown the server
# 1.6:  05 May 2024
#	Don't stop rigctld if it was started separate from FreeDATA
#	We only want to clean up FreeDATA initiated processes
# 1.5:  05 May 2024
#	Check for rigctld at exit and stop it if needed
# 1.4:  05 May 2024
#	Added comments on how to view log outputs in realtime
# 1.3:  02 May 2024
#	Add support for hamlib installed by FreeDATA install script
# 1.2:  30 Apr 2024
# 1.1:  26 Apr 2024
# 1.0:	25 Apr 2024 Initial release
#

# Set path to find our hamlib install
export PATH=./FreeDATA-hamlib/bin:$PATH
export LD_LIBRARY_PATH=./FreeDATA-hamlib/lib:$LD_LIBRARY_PATH

if [ ! -f "FreeDATA-hamlib/bin/rigctl" ];
then
	echo "Something went wrong.  FreeDATA-hamlib/bin/rigctl not found."
	exit 1
fi

# Activate the Python Virtual Environment
source ./FreeDATA-venv/bin/activate

# Check to see if there is an old server running, and stop it if there is
checkoldserver=`ps auxw | grep FreeDATA | grep server.py`

if [ ! -z "$checkoldserver" ];
then
	oldserverpid=`echo $checkoldserver | cut -d" " -f2`
	echo "*************************************************************************"
	echo "Found old FreeDATA server at PID" $oldserverpid "- stopping it"
	echo "*************************************************************************"
	kill $oldserverpid
	sleep 7s
fi

echo "*************************************************************************"
echo "Running the FreeDATA server processes"
echo "*************************************************************************"

# New versions use freedata_server, old version use modem
if [ -d "FreeDATA/freedata_server" ];
then
	serverdir="FreeDATA/freedata_server"
else
	serverdir="FreeDATA/modem"
fi

if [ ! -d "$HOME/.config/FreeDATA" ];
then
	mkdir -p $HOME/.config/FreeDATA
fi
if [ ! -f "$HOME/.config/FreeDATA/config.ini" ];
then
	echo "*************************************************************************"
	echo "No config file found.  Copying example config file to"
	echo $HOME/.config/FreeDATA/config.ini
	echo "*************************************************************************"
	cp $serverdir/config.ini.example $HOME/.config/FreeDATA/config.ini
fi

# In its own session, so a Ctrl-C in this terminal reaches only this script,
# whose trap (ctrl_c) sends the server one SIGINT; the server then stops its
# sessions, the modem and the rigctld it started, in that order. setsid does
# not fork here (the server is not a process group leader), so $! is the
# server's PID.
FREEDATA_CONFIG=$HOME/.config/FreeDATA/config.ini FREEDATA_DATABASE=$HOME/.config/FreeDATA/freedata-messages.db setsid python3 $serverdir/server.py > FreeDATA-server.log 2>&1 &
serverpid=$!
echo "Process ID of FreeDATA server is" $serverpid




# Function to handle Ctrl-C
function ctrl_c() {
    # A closing terminal can send more than one of these: finish the first
    trap '' SIGHUP SIGTERM

    echo "*************************************************************************"
    echo "Stopping the server processes"
    echo "*************************************************************************"
    kill -INT $serverpid

    # Give time for the server to clean up rigctld if needed
    sleep 5s

    # The server stops the rigctld it started when it exits. If that one is
    # still there, stop it; any other rigctld is left alone
    if [ -n "$rigpid" ] && ps -p $rigpid -o comm= | grep -q rigctld; then
        echo "*************************************************************************"
        echo "Stopping rigctld"
        echo "*************************************************************************"
        kill $rigpid
    fi

    # Check to make sure the server stopped, and terminate if needed
    checkfdserver=`ps auxw | grep $serverpid | grep -i FreeDATA | grep -v grep`
    if [ ! -z "$checkfdserver" ]; then
        echo "*************************************************************************"
        echo "Stopping FreeDATA server"
        echo "*************************************************************************"
        kill $serverpid
    fi

    # Return to the directory we started in
    cd ..

    # Exit the script
    exit 0
}


# Ctrl-C (SIGINT), a closing terminal (SIGHUP) and SIGTERM call ctrl_c
trap ctrl_c SIGINT SIGHUP SIGTERM

# Wait indefinitely for Ctrl-C, noting which rigctld is the server's own
rigpid=""
echo "Server started with PID $serverpid. Press Ctrl-C to stop."
while true; do
    child=$(pgrep -P $serverpid -x rigctld | head -n 1)
    if [ -n "$child" ]; then rigpid=$child; fi
    sleep 1
done

