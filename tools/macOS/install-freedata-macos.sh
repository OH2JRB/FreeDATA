#!/bin/bash
#
# Simple script to install FreeDATA in Linux
# Dj Merrill - N1JOV
#
# modified Version for macOS
# All credits to the original creators
# Oliver - HB9HBO
# 
# Run this script by typing in the terminal (without the quotes):
# "bash install-freedata-macos.sh" to install from the main branch 
# "bash install-freedata-macos.sh v0.30.7" to install a release version
# This fork has no develop branch; "develop" installs main.
#
# This script creates three subdirectories in the directory it is run
# FreeDATA: Contains the FreeDATA software
# FreeDATA-venv: Contains the Python virtual environment
# FreeDATA-hamlib: Contains the hamlib libraries
#
# FreeDATA config file is stored in $HOME/Library/Application Support/FreeDATA/config.ini
# See the run-freedata-macos.sh for more details
#
#
#
# Changelog:
# 2.10:	1 Jan 2027
#	A failed or interrupted run puts the previous installation back. Before,
#	the next run deleted it (FreeDATA.old) and kept the broken one instead.
#	Stop when Hamlib, a Python package or the GUI does not install
#
# 2.9:	29 Dec 2026
#	Accept macOS 26 (not yet tried there)
#
# 2.8:	22 Dec 2026
#	Hamlib 4.7.2 instead of 4.5.5, as on Linux, Windows and Docker
#	Install the GUI's packages exactly as package-lock.json lists them
#	(npm ci)
#
# 2.7:	22 Dec 2026
#	Build codec2 1.3.0
#
# 2.6:	27 Nov 2026
#	"develop" installs main: this fork has no develop branch, and cloning
#	it failed
#
# 2.5:	3 Nov 2026
#	Download FreeDATA from the OH2JRB/FreeDATA fork
#	Check the SHA-256 of the Hamlib tarball before using it
#	Build codec2 from a fixed commit instead of whatever main holds
#
# 2.4:	29 Jan 2025 (hb9hbo)
#	OS version handling and further macports refinement
#
# 2.3:  26 Jan 2025 (vk1kcm)
#	clean up macport install
#
# 2.2:	24 Jan 2025 (hb9hbo)
#	install with brew and macports
#
# 2.1:	23 Jan 2025 (hb9hbo)
#	Initial macOS version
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

case $1 in
   "" | "main")
	args="main"
   ;;
   "develop")
	echo "This fork has no develop branch; installing main instead."
	args="main"
   ;;
  v*)
  args=$1
  ;;
  *)
	echo "Argument" $1 "not valid.  Exiting."
	exit 1
   ;;
esac




#///////////////////////////////////////////////////////////////////////////////
# find macos and version	
# 
osname=`sw_vers -productName`
osversion=`sw_vers -productVersion | cut -d"." -f1`


#////////////////////////////////////////////////////////////////////////////////
# find installed additional Package Manager
#	
port=`which port`
brew=`which brew`

if [[ -x $port && -x $brew ]];
then
	echo "MacPorts and homebrew installed!"
	echo "selecting MacPorts for installation"
	pkgmgr='macports'
	brew=''
fi

if [[ -x $port  ]];
then
	pkgmgr='macports'
	pkgmgrversion=`port version | cut -d" " -f2 | awk -F. '{print $1 "." $2}'`
elif [[ -x $brew ]];
then
	pkgmgr='homebrew'
else
	echo "Neither MacPorts nor homebrew installed"
	echo "please install one!"
	exit 1
fi


echo "Running on $osname version $osversion with $pkgmgr"


echo "*************************************************************************"
echo "Installing software prerequisites"
echo "If prompted, enter your password to run the sudo command"
echo "*************************************************************************"



#////////////////////////////////////////////////////////////////////////////////
# Variables for MacPorts install
# we don't want break an already installed and working python3
#
mp_pkgs="wget cmake portaudio nvm nodejs22 npm10"
mp_path="/opt/local/bin"
mp_py_version="313"
mp_pkg_python="python$mp_py_version"
mp_pkg_pip="py$mp_py_version-pip"
mp_pkg_virtualenv="py$mp_py_version-virtualenv"
mp_path_python="$mp_path/python3"
mp_path_pip="$mp_path/pip3"
mp_path_virtualenv="$mp_path/virtualenv"
mp_select_python=0
mp_select_pip=0
mp_select_virtualenv=0

case $osname in
	"macOS")
	case $osversion in
		"14" | "15" | "26")
			case $pkgmgr in
				"macports")

					#////////////////////////////////////////////////////////////////////////////////
					# update the MacPorts package cache
					#
					echo "Installing FreeDATA on top of MacPorts"
					sudo port selfupdate


					#////////////////////////////////////////////////////////////////////////////////
					# Check for working python3 in macports
					#
					if [ ! -f "$mp_path_python" ] && [ ! -x "$mp_path_python" ];
					then
						echo "Python3 not installed, add $mp_pkg_python"
						mp_pkgs="$mp_pkg_python $mp_pkgs"
						mp_select_python=1
					fi
	
	
					#////////////////////////////////////////////////////////////////////////////////
					# Check for working pip in macports
					#
					if [ ! -f "$mp_path_pip" ] && [ ! -x "$mp_path_pip" ];
					then
						echo "Python pip not installed, add $mp_pkg_pip"
						mp_pkgs="$mp_pkg_pip $mp_pkgs"
						mp_select_pip=1
					fi
	

					#////////////////////////////////////////////////////////////////////////////////
					# Check for installed virtualenv  in macports
					#
					if [ ! -f "$mp_path_virtualenv" ] && [ ! -x "$mp_path_virtualenv" ];
					then
						echo "Python pip not installed, add $mp_pkg_virtualenv"
						mp_pkgs="$mp_pkg_virtualenv $mp_pkgs"
						mp_select_virtualenv=1
					fi
	
	
					#////////////////////////////////////////////////////////////////////////////////
					# install required packages
					#
					echo "Installing required Packages."			
					sudo port -N install $mp_pkgs
	
	
					#////////////////////////////////////////////////////////////////////////////////
					# select python3.10 and/or pip313 as the default version, if not installed
					#
					if [ "$mp_select_python" -eq 1 ];
					then
						echo "Selecting $mp_pkg_python"
						sudo port select --set python3 "python$mp_py_version"
					fi
					if [ "$mp_select_pip" -eq 1 ];
					then
						echo "Selecting $mp_pkg_pip"
						sudo port select --set pip3 "pip$mp_py_version"
					fi
					if [ "$mp_select_virtualenv" -eq 1 ];
					then
						echo "Selecting $mp_pkg_virtualenv"
						sudo port select --set virtualenv "virtualenv$mp_py_version"
					fi

					#////////////////////////////////////////////////////////////////////////////////
					# adding macports Path to $PATH
					#
					if [[ ! $PATH =~ "$mp_path" ]];
					then
						echo "Adding $mp_path to \$PATH"
						export PATH="$mp_path":$PATH
					fi
					;;
	
				"homebrew")
					#/////////////////////////////////////////////////////////////////////////
					# more testing needed
					echo "Installing FreeDATA on top of homebrew"
					brew update
					brew install wget cmake portaudio python pyenv-virtualenv nvm node@22 npm
					export PATH="/opt/homebrew/opt/node@22/bin:/opt/homebrew/bin:$PATH"
					;;
	
				*)
					echo "*************************************************************************"
					echo "$osname $osversion $pkgmgr"
					echo "This installation is not compatible, please install macports or homebrew"
					echo "*************************************************************************"
					exit 1
			   		;;
			esac
			;;

		*)
			echo "*************************************************************************"
			echo "This version of MacOS is not yet supported by this script."
			echo $osname $osversion
			echo "*************************************************************************"
			exit 1
			;;
	esac
	;;

	*)
		echo "*************************************************************************"
		echo "This Operating System is not supported"
		echo $osname $osversion
		echo "*************************************************************************"
		exit 1
		;;

esac



#///////////////////////////////////////////////////////////////////////////////
# find No CPU's and use half of them for compiling (make -j $ncpu)
#
ncpu=`sysctl hw.ncpu | awk '{print $2}'`
ncpu=$(($ncpu / 2))
if [ $ncpu -lt 1 ];
then
	ncpu=1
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
	compgen -G "FreeDATA$1/freedata_server/lib/codec2/build_macos/src/libcodec2*.dylib" > /dev/null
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
echo "Checking for hamlib 4.7.2 in FreeDATA-hamlib"
echo "*************************************************************************"

if [ -d "FreeDATA-hamlib" ];
then
	if [ -f "./FreeDATA-hamlib/bin/rigctl" ];
	then
		checkhamlibver=`./FreeDATA-hamlib/bin/rigctl --version | cut -f3 -d" "`
		if [ "$checkhamlibver" != "4.7.2" ];
		then
			rm -rf FreeDATA-hamlib.old && mv FreeDATA-hamlib FreeDATA-hamlib.old || exit 1
		else
			echo "Hamlib 4.7.2 found, no installation needed."
		fi
	else
		rm -rf FreeDATA-hamlib.old && mv FreeDATA-hamlib FreeDATA-hamlib.old || exit 1
	fi
fi

if [ ! -d "FreeDATA-hamlib" ];
then
	hamlib_building=1
	echo "Installing hamlib 4.7.2 into FreeDATA-hamlib"
	curdir=`pwd`
	wget https://github.com/Hamlib/Hamlib/releases/download/4.7.2/hamlib-4.7.2.tar.gz
	if [ -f "hamlib-4.7.2.tar.gz" ];
	then
		# SHA-256 from the release's SHA256SUM-4.7.2
		if ! echo "ae1fcf2dbc80ea0786ea8f047b09399c3f7737d1930442f61a031708ed33e88f  hamlib-4.7.2.tar.gz" | shasum -a 256 -c;
		then
			echo "Something went wrong.  hamlib-4.7.2.tar.gz does not have the expected SHA-256."
			rm -f hamlib-4.7.2.tar.gz
			exit 1
		fi
		tar -xf hamlib-4.7.2.tar.gz
	else
		echo "Something went wrong.  hamlib-4.7.2.tar.gz not downloaded."
		exit 1
	fi
	if [ -d "hamlib-4.7.2" ];
	then
		cd hamlib-4.7.2


		#///////////////////////////////////////////////////////////////////////////////
		# make sure the Libraries and Includes where found, no need for libusb
		#
		./configure --prefix=$curdir/FreeDATA-hamlib CPPFLAGS="-I/opt/local/include" LDFLAGS="-L/opt/local/lib/" --without-libusb &&
		make -j $ncpu &&
		make install || { echo "Something went wrong.  hamlib-4.7.2 did not build."; exit 1; }
		cd ..
	else
		echo "Something went wrong.  hamlib-4.7.2 directory not found."
		exit 1
	fi
	if [ ! -f "$curdir/FreeDATA-hamlib/bin/rigctl" ];
	then
		echo "Something went wrong." $curdir"/FreeDATA.hamlib/bin/rigctl not found."
                exit 1
	else
		hamlib_building=""
		echo "Cleaning up files from hamlib build."
		rm -f hamlib-4.7.2.tar.gz
		rm -rf hamlib-4.7.2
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

echo "*************************************************************************"
echo "Updating pip and wheel"
echo "*************************************************************************"
pip3 install --upgrade pip wheel || { echo "Something went wrong.  pip could not install the Python packages."; exit 1; }

echo "*************************************************************************"
echo "Downloading the FreeDATA software from the git repo"
echo "*************************************************************************"
if [[ $args == v* ]];
then
    echo "Downloading specific version: $args"
    git clone https://github.com/OH2JRB/FreeDATA.git -b $args
else
    echo "Downloading regular version"
	git clone https://github.com/OH2JRB/FreeDATA.git
fi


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
echo "Installing required Python programs into the virtual environment"
echo "*************************************************************************"

#///////////////////////////////////////////////////////////////////////////////
# Compiler can't find the Includes and Libraries
#	
if [ $pkgmgr == "macports" ];
then
	CFLAGS="-I/opt/local/include" LDFLAGS="-L/opt/local/lib" pip3 install --upgrade -r requirements.txt || { echo "Something went wrong.  pip could not install the Python packages."; exit 1; }
fi
if [ $pkgmgr == "homebrew" ];
then
	CFLAGS="-I/opt/homebrew/include" LDFLAGS="-L/opt/homebrew/lib" pip3 install --upgrade -r requirements.txt || { echo "Something went wrong.  pip could not install the Python packages."; exit 1; }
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
# a fixed commit: release 1.3.0 (not 2.0.0, which removes the FSK modem)
codec2commit="78bad410515690eac071865dd564f1cf1c44f8db"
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
mkdir build_macos
cd build_macos

echo "*************************************************************************"
echo "Building the codec2 library"
echo "*************************************************************************"
cmake ..
make -j $ncpu

if [ ! -f "src/libcodec2.1.3.dylib" ];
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
# the new installation is complete, keep it
installing=""

# Return to the directory we started in
cd ../..

echo ""
echo "*************************************************************************"
echo "FreeDATA is installed, run with 'bash run-freedata-macos.sh'"
echo "*************************************************************************"
echo ""
