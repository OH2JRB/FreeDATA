#!/bin/bash
#
# Simple script to install and also update FreeDATA in Linux
# To update FreeDATA, simply re-run the script in the same location
#
# Please note this script is not meant to cover all possible installations
# but hopefully can be used as a guide if you are installing on other 
# flavours of Linux
#
# Supported: Debian [13], Ubuntu [24.04, 25.10, 26.04], Fedora [42, 43, 44]
# Untested additions for Linux Mint [22.x]
# FreeDATA needs Python 3.12 or newer, which these releases ship
# 
# First option passed is the branch or version tag of FreeDATA to run.
# Defaults to main. This fork has no develop branch; "develop" installs main.
# Second option passed is the version of Hamlib to use.  Defaults to 4.7.2.
#
# Run this script by typing in the terminal (without the quotes):
# "bash install-freedata-linux.sh (FreeDATA-branch) (hamlib-version)"
#
# Examples:
#
# Install FreeDATA main branch and default Hamlib version:
# "bash install-freedata-linux.sh"
#
# Install FreeDATA version 0.30.6 and default Hamlib version:
# "bash install-freedata-linux.sh v0.30.6"
#
# Install FreeDATA version 0.30.6 and Hamlib version 4.6.2:
# "bash install-freedata-linux.sh v0.30.6 4.6.2"
#
# Install FreeDATA main branch and Hamlib version 4.6.2:
# "bash install-freedata-linux.sh main 4.6.2"
#
# This script creates three subdirectories in the directory it is run
# FreeDATA: Contains the FreeDATA software
# FreeDATA-venv: Contains the Python virtual environment
# FreeDATA-hamlib: Contains the hamlib libraries
#
# It also installs nvm and node 22 into $HOME/.nvm
#
# FreeDATA config file is stored in $HOME/.config/FreeDATA/config.ini
# See the run-freedata-linux.sh for more details
#
# Dj Merrill - N1JOV
#
#
# Changelog:
# 2.20:	1 Jan 2027
#	A failed or interrupted run puts the previous installation back. Before,
#	the next run deleted it (FreeDATA.old) and kept the broken one instead.
#	Stop when Hamlib or the GUI does not build
#
# 2.19:	22 Dec 2026
#	Install the GUI's packages exactly as package-lock.json lists them
#	(npm ci)
#
# 2.18:	22 Dec 2026
#	Build codec2 1.3.0, which fixes memory safety errors in the decoders
#
# 2.17:	27 Nov 2026
#	"develop" installs main: this fork has no develop branch, and cloning
#	it failed
#
# 2.16:	12 Nov 2026
#	Copy run-freedata-linux.sh and this script from the downloaded version
#	into the install directory at the end, keeping a differing copy as
#	<name>.old; before, fixes to them never reached an existing install
#
# 2.15:	3 Nov 2026
#	Check the SHA-256 of the nvm installer and the Hamlib tarball before
#	using them; for a Hamlib version other than the default, against the
#	SHA256SUM file of its release
#	Build codec2 from a fixed commit instead of whatever main holds
#
# 2.14:	28 Oct 2026
#	Run "pip install ." after building codec2 and the GUI, so the installed
#	package contains them. Before, the server loaded the installed copy with
#	only the bundled x86-64 codec2 and stopped with "Libcodec2 not loaded"
#	on ARM
#
# 2.13:	27 Oct 2026
#	FreeDATA now needs Python 3.12 or newer
#	Remove Debian 12 (Python 3.11), Ubuntu 22.04 and Linux Mint 21.3
#	(Python 3.10)
#	Stop with a message when python3 is older than 3.12
#
# 2.12:	25 Oct 2026
#	Change hamlib default version to 4.7.2
#
# 2.11:	25 Oct 2026
#	Run apt update / dnf with fresh metadata before installing packages
#	Remove Debian 11 (Python 3.9, FreeDATA needs Python 3.10 or newer)
#	Remove python3-colorama (installed into the venv by pip)
#	Install nodejs version 22 (LTS) instead of 20 (end of life)
#	Update the nvm installer from v0.39.7 to v0.40.8
#	Add Ubuntu 25.10 and 26.04, Linux Mint 22.x, Fedora 42 to 44
#	Remove end of life Ubuntu 24.10 and 25.04, Fedora 40 and 41
#	Stop on unsupported Fedora versions instead of skipping the install
#	Download FreeDATA from the OH2JRB/FreeDATA fork
#
# 2.10:	24 Jul 2026
#	Remove python3-pyaudio (unused dependency, FreeDATA uses sounddevice)
#
# 2.9:	10 Jan Sep 2026
#	Add Ubuntu 24.10 and 25.04
#	Change hamlib default version to 4.6.5
#	Add pyproject.toml support
#
# 2.8:	16 Sep 2025
#	Add initial support for Debian 13
#
# 2.7:	14 Sep 2025 (deej)
#	Add comment that this script will also update FreeDATA
#
# 2.6:	02 May 2025 (deej)
# 	Allow any Hamlib released version as a second command line argument.
#	Note this requires specifying the FreeDATA branch as the
#	first argument
#
# 2.5:	29 Apr 2025 (deej)
# 	Allow any FreeDATA branch
#
# 2.4:	26 Apr 2025 (petrkr)
# 	Add python3-dev package for debian based distros. Fixes build PyAudio
#
# 2.3:	01 Feb 2025 (deej)
# 	Add untested additions for Linux Mint 21.3
#
# 2.2:	01 Feb 2025 (deej)
# 	Check if account is in the dialout group
#	Add a warning about account needing to be in sudoers
#
# 2.1:	01 Feb 2025 (deej)
# 	Add support for Fedora 41
#
# 2.0:	04 Oct 2024 (deej)
# 	Add support for Fedora 40
#
# 1.9:	14 Sep 2024 (deej)
# 	Tweak OS version checking section to handle minor OS revisions better
#
# 1.8:	23 July 2024 ( DJ2LS )
# 	Add support for browser based gui
#
# 1.7:	31 May 2024 ( DJ2LS )
# 	Add support for version specific setup
#
# 1.6:	22 May 2024
#	Reflect directory name changes in prep for merging develop to main
#
# 1.5:	12 May 2024
#	"dr-freedata-001" branch of codec2 merged to main so we don't
#	need to checkout that branch specifically
#
# 1.4:	05 May 2024
#	Change to "dr-freedata-001" branch of codec2 for develop mode
#	Added comments in scripts and README.txt for config file location
#	If hamlib 4.5.5 is already in FreeDATA-hamlib, don't reinstall
#
# 1.3:	02 May 2024
#	Remove dependency on distro supplied hamlib library which can be old
#	Download and install hamlib 4.5.5 into ./FreeDATA-hamlib
#	Add support for Debian 11 and Ubuntu 22.04
#
# 1.2:	30 Apr 2024
#	Remove dependency on distro supplied nodejs which can be too old
#	Install nodejs version 20 into ~/.nvm
#
# 1.1:	26 Apr 2024
#	Add support for installing from FreeDATA develop branch
#	Add support for Ubuntu 24.04
#	
# 1.0:	Initial release 25 Apr 2024 supporting Debian 12
#

# Account needs to be in the dialout group for some radios to work
checkdial=`grep -i $USER /etc/group | grep -i dialout`

if [ -z "$checkdial" ];
then
	echo "Please add your account" $USER "to the dialout group in /etc/group and then re-run this script."
	exit 1;
fi

case $1 in
   "" | "main")
	branch="main"
   ;;
   "develop")
	echo "This fork has no develop branch; installing main instead."
	branch="main"
   ;;
   *)
   branch=$1
   ;;
esac

if [ ! -z "$2" ];
then
	hamlibver=$2
else
	hamlibver="4.7.2"
fi

# SHA-256 of the files downloaded below, from their release pages, and the
# codec2 commit to build (release 1.3.0; not 2.0.0, which removes the FSK
# modem and FSK_LDPC that FreeDATA uses). Update them together with the
# versions.
nvmsha256="48a0eee9a60e07422dce0eb5774754c83889570ca1ee2566c516acbe8af03a9e"
hamlibsha256_472="ae1fcf2dbc80ea0786ea8f047b09399c3f7737d1930442f61a031708ed33e88f"
codec2commit="78bad410515690eac071865dd564f1cf1c44f8db"

osname=`grep -E '^(NAME)=' /etc/os-release | cut -d\" -f2`
osversion=`grep -E '^(VERSION_ID)=' /etc/os-release | cut -d\" -f2`

echo ""
echo "Running on" $osname "version" $osversion
echo "Installing FreeDATA from branch" $branch "with Hamlib version" $hamlibver
echo ""

echo "*************************************************************************"
echo "*************************************************************************"
echo "Installing software prerequisites"
echo "If prompted, enter your password to run the sudo command"
echo ""
echo "If the sudo command gives an error saying Sorry, or not in sudoers file,"
echo "or something to that effect, check to make sure your account has sudo"
echo "privileges.  This generally means a listing in /etc/sudoers or in a file"
echo "in the directory /etc/sudoers.d"
echo "*************************************************************************"

case $osname in
   "Debian GNU/Linux")
	case $osversion in
	   "13")
		sudo apt update
		sudo apt install --upgrade -y fonts-noto-color-emoji git build-essential cmake python3 portaudio19-dev python3-pip python3-venv wget python3-dev
	   ;;

	   *)
	   	echo "*************************************************************************"
	   	echo "This version of Linux is not yet supported by this script."
	   	echo $osname $osversion
	   	echo "*************************************************************************"
		exit 1
	   ;;

	esac

   ;;

   "Ubuntu" | "Linux Mint")
	case $osversion in
	   "22" | "22.1" | "22.2" | "22.3" | "24.04" | "25.10" | "26.04" )
		sudo apt update
		sudo apt install --upgrade -y fonts-noto-color-emoji git build-essential cmake python3 portaudio19-dev python3-pip python3-venv wget python3-dev
	   ;;

	   *)
	   	echo "*************************************************************************"
	   	echo "This version of Linux is not yet supported by this script."
	   	echo $osname $osversion
	   	echo "*************************************************************************"
		exit 1
	   ;;
	esac
   ;;
   "Fedora Linux")
	case $osversion in
	   "VERSION_ID=42" | "VERSION_ID=43" | "VERSION_ID=44")
		sudo dnf install -y --refresh git cmake make automake gcc gcc-c++ kernel-devel wget portaudio-devel python3-pip python3-virtualenv google-noto-emoji-fonts python3-devel
	   ;;

	   *)
	   	echo "*************************************************************************"
	   	echo "This version of Linux is not yet supported by this script."
	   	echo $osname $osversion
	   	echo "*************************************************************************"
		exit 1
	   ;;
	esac
   ;;

   *)
	echo "*************************************************************************"
	echo "This version of Linux is not yet supported by this script."
	echo $osname $osversion
	echo "*************************************************************************"
	exit 1
   ;;
esac

# FreeDATA needs Python 3.12 or newer (requires-python in pyproject.toml)
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)';
then
	echo "*************************************************************************"
	echo "FreeDATA needs Python 3.12 or newer, but python3 is" `python3 --version 2>&1`
	echo "*************************************************************************"
	exit 1
fi

echo "*************************************************************************"
echo "Installing nvm and node v 22 into ~/.nvm"
echo "*************************************************************************"
wget https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.8/install.sh
if [ -f "install.sh" ];
then
	if ! echo "$nvmsha256  install.sh" | sha256sum -c;
	then
		echo "Something went wrong.  nvm install.sh does not have the expected SHA-256."
		rm -f install.sh
		exit 1
	fi
	XDG_CONFIG_HOME=""
	chmod 750 install.sh
	./install.sh
else
	echo "Something went wrong.  nvm install.sh not downloaded."
	exit 1
fi

if [ -f "$HOME/.nvm/bash_completion" ];
then
	export NVM_DIR="$HOME/.nvm"
	[ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"
	[ -s "$NVM_DIR/bash_completion" ] && \. "$NVM_DIR/bash_completion"
	nvm install 22
	echo "npm is version" `npm -v`
	echo "node is version" `node -v`
	rm -f install.sh
else
	echo "Something went wrong.  $HOME/.nvm environment not created properly."
	exit 1
fi

#
# A failed or interrupted run must leave the previous installation usable. The
# new one is built under the same names (a virtual environment and the Hamlib
# prefix cannot be renamed afterwards), so the old one waits in <name>.old and
# goes back if this script ends before the new one is complete.
installdir=`pwd`
installing=""
hamlib_building=""

# put <name>.old back in place of what this run left under <name>
restore_dir() {
	if [ -d "$1.old" ];
	then
		rm -rf "$1" && mv "$1.old" "$1" && echo "Restored the previous $1"
	fi
}

restore_previous() {
	trap '' INT TERM HUP
	cd "$installdir" || return
	if [ -n "$hamlib_building" ];
	then
		restore_dir FreeDATA-hamlib
	fi
	if [ -n "$installing" ];
	then
		restore_dir FreeDATA
		restore_dir FreeDATA-venv
	fi
}
trap restore_previous EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# $1: "" for the current installation, .old for the previous one
install_complete() {
	[ -x "FreeDATA-venv$1/bin/python" ] &&
	[ -d "FreeDATA$1/freedata_gui/dist" ] &&
	compgen -G "FreeDATA$1/freedata_server/lib/codec2/build_linux/src/libcodec2.so*" > /dev/null &&
	compgen -G "FreeDATA-venv$1/lib/python3*/site-packages/freedata_server" > /dev/null
}

# A run that was killed without restoring (power loss) leaves an incomplete
# install in place and the working one in .old: set the incomplete one aside
# and take the working one back, before .old is replaced below
if [ -d "FreeDATA.old" ] && install_complete .old && ! install_complete "";
then
	echo "The current installation is incomplete, going back to the previous one"
	for dir in FreeDATA FreeDATA-venv
	do
		if [ -d "$dir" ];
		then
			rm -rf "$dir.failed" && mv "$dir" "$dir.failed" || exit 1
		fi
		mv "$dir.old" "$dir" || exit 1
	done
fi
if [ ! -f "FreeDATA-hamlib/bin/rigctl" ] && [ -f "FreeDATA-hamlib.old/bin/rigctl" ];
then
	rm -rf FreeDATA-hamlib && mv FreeDATA-hamlib.old FreeDATA-hamlib || exit 1
fi

echo "*************************************************************************"
echo "Checking for hamlib" $hamlibver "FreeDATA-hamlib"
echo "*************************************************************************"

if [ -d "FreeDATA-hamlib" ];
then
	if [ -f "./FreeDATA-hamlib/bin/rigctl" ];
	then
		checkhamlibver=`./FreeDATA-hamlib/bin/rigctl --version | cut -f3 -d" "`
		if [ "$checkhamlibver" != "$hamlibver" ];
		then
			rm -rf FreeDATA-hamlib.old && mv FreeDATA-hamlib FreeDATA-hamlib.old || exit 1
		else
			echo "Hamlib" $hamlibver "found, no installation needed."
		fi
	else
		rm -rf FreeDATA-hamlib.old && mv FreeDATA-hamlib FreeDATA-hamlib.old || exit 1
	fi
fi

if [ ! -d "FreeDATA-hamlib" ];
then
	hamlib_building=1
	echo "Installing hamlib" $hamlibver "into FreeDATA-hamlib"
	curdir=`pwd`
	wget https://github.com/Hamlib/Hamlib/releases/download/$hamlibver/hamlib-$hamlibver.tar.gz
	if [ -f "hamlib-$hamlibver.tar.gz" ];
	then
		if [ "$hamlibver" == "4.7.2" ];
		then
			hamlibsha256=$hamlibsha256_472
		else
			hamlibsha256=`wget -qO- https://github.com/Hamlib/Hamlib/releases/download/$hamlibver/SHA256SUM-$hamlibver | grep " hamlib-$hamlibver.tar.gz$" | cut -f1 -d" "`
		fi
		if [ -z "$hamlibsha256" ] || ! echo "$hamlibsha256  hamlib-$hamlibver.tar.gz" | sha256sum -c;
		then
			echo "Something went wrong.  hamlib-"$hamlibver".tar.gz does not have the expected SHA-256."
			rm -f hamlib-$hamlibver.tar.gz
			exit 1
		fi
		tar -xplf hamlib-$hamlibver.tar.gz
	else
		echo "Something went wrong.  hamlib-"$hamlibver".tar.gz not downloaded."
		exit 1
	fi
	if [ -d "hamlib-$hamlibver" ];
	then
		cd hamlib-$hamlibver
		./configure --prefix=$curdir/FreeDATA-hamlib &&
		make &&
		make install || { echo "Something went wrong.  hamlib-$hamlibver did not build."; exit 1; }
		cd ..
	else
		echo "Something went wrong.  hamlib-"$hamlibver" directory not found."
		exit 1
	fi
	if [ ! -f "$curdir/FreeDATA-hamlib/bin/rigctl" ];
	then
		echo "Something went wrong." $curdir"/FreeDATA.hamlib/bin/rigctl not found."
                exit 1
	else
		hamlib_building=""
		echo "Cleaning up files from hamlib build."
		rm -f hamlib-$hamlibver.tar.gz
		rm -rf hamlib-$hamlibver
        fi
fi

echo "*************************************************************************"
echo "Checking for old FreeDATA directories"
echo "*************************************************************************"
# .old is replaced only by an installation that is there to take its place
installing=1
if [ -d "FreeDATA" ];
then
	rm -rf FreeDATA.old && mv FreeDATA FreeDATA.old || exit 1
fi
if [ -d "FreeDATA-venv" ];
then
	rm -rf FreeDATA-venv.old && mv FreeDATA-venv FreeDATA-venv.old || exit 1
fi

echo "*************************************************************************"
echo "Creating Python Virtual Environment FreeDATA-venv"
echo "*************************************************************************"
python3 -m venv FreeDATA-venv

echo "*************************************************************************"
echo "Activating the Python Virtual Environment"
echo "*************************************************************************"
if [ -f "./FreeDATA-venv/bin/activate" ];
then
	source ./FreeDATA-venv/bin/activate
else
	echo "Something went wrong.  FreeDATA-venv virtual environment not created properly."
	exit 1
fi

# A dropped connection to PyPI makes pip retry ("Retrying ... RemoteDisconnected");
# give it more tries and a longer wait than its defaults (5 tries, 15 s) on slow
# or unstable links, and stop if it still fails instead of carrying on
export PIP_RETRIES=10
export PIP_DEFAULT_TIMEOUT=60

pip_failed() {
	echo "*************************************************************************"
	echo "pip could not install the Python packages (see the errors above)."
	echo "This is usually a network problem reaching pypi.org. Check the"
	echo "connection, or a proxy or firewall, and run this script again."
	echo "*************************************************************************"
	exit 1
}

echo "*************************************************************************"
echo "Updating pip and wheel"
echo "*************************************************************************"
pip install --upgrade pip wheel || pip_failed

echo "*************************************************************************"
echo "Downloading the FreeDATA software from the git repo"
echo "*************************************************************************"
echo "Downloading version: $branch"
git clone https://github.com/OH2JRB/FreeDATA.git -b $branch

echo "*************************************************************************"
echo "Changing Directory into FreeDATA"
echo "*************************************************************************"
if [ -d "FreeDATA" ];
then
	cd FreeDATA
else
	echo "Something went wrong.  FreeDATA software not downloaded from git."
	exit 1
fi

echo "*************************************************************************"
echo "Changing into the server directory"
echo "*************************************************************************"
cd freedata_server/lib

echo "*************************************************************************"
echo "Checking and removing any old codec2 libraries"
echo "*************************************************************************"
if [ -d "codec2" ];
then
	mv codec2 codec2.old
fi

echo "*************************************************************************"
echo "Downloading the codec2 library, commit" $codec2commit
echo "*************************************************************************"
git clone https://github.com/drowe67/codec2.git
git -C codec2 checkout -q $codec2commit || { echo "Something went wrong.  codec2 commit $codec2commit not found."; exit 1; }

echo "*************************************************************************"
echo "Changing into the codec2 library directory"
echo "*************************************************************************"
if [ -d "codec2" ];
then
	cd codec2
else
	echo "Something went wrong.  Codec2 software not downloaded from git."
	exit 1
fi
	
echo "*************************************************************************"
echo "Setting up the codec2 build"
echo "*************************************************************************"
mkdir build_linux
cd build_linux

echo "*************************************************************************"
echo "Building the codec2 library"
echo "*************************************************************************"
cmake ..
make -j4

if [ ! -f "src/libcodec2.so.1.3" ];
then
	echo "Something went wrong.  Codec2 software not built."
	exit 1
fi

echo "*************************************************************************"
echo "Building the FreeDATA GUI frontend"
echo "*************************************************************************"
cd ../../../..
cd freedata_gui
npm ci || { echo "Something went wrong.  npm ci failed."; exit 1; }
npm run build || { echo "Something went wrong.  The GUI was not built."; exit 1; }

# Install only now: pip copies freedata_server, with the codec2 library built
# above under lib/, and the built GUI into the virtual environment, and the
# server imports that copy. Installed before the builds, it held only the
# bundled x86-64 codec2, which does not load on ARM ("Libcodec2 not loaded")
echo "*************************************************************************"
echo "Installing FreeDATA and its Python requirements into the virtual environment"
echo "*************************************************************************"
cd ..
python -m pip install . || pip_failed
# the new installation is complete, keep it
installing=""

# Return to the directory we started in
cd ..

# The run script and this install script are downloaded once, next to the
# FreeDATA directory (README.txt), and nothing updated them since: a fix to
# either never reached an existing install (the run script's setsid of
# 12 Nov 2026 did not). Copy both from the version just downloaded. A copy
# that differs (local changes, or simply older) is kept as <name>.old.
# Each goes in by renaming a new file over it, so this script can replace
# itself while bash still reads the old file.
echo "*************************************************************************"
echo "Updating the run and install scripts in this directory"
echo "*************************************************************************"
for script in run-freedata-linux.sh install-freedata-linux.sh
do
	new="FreeDATA/tools/Linux/$script"
	if [ ! -f "$new" ];
	then
		continue
	fi
	if [ -f "$script" ] && cmp -s "$new" "$script";
	then
		echo "$script is up to date"
		continue
	fi
	if [ -f "$script" ];
	then
		cp -p "$script" "$script.old"
		echo "$script updated, the previous one is kept as $script.old"
	else
		echo "$script added"
	fi
	cp "$new" "$script.new" && chmod +x "$script.new" && mv -f "$script.new" "$script"
done
