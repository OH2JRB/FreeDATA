## FreeDATA Scripts for Apple macOS

### Preface

The installation requires an already working MacPorts or Homebrew installation on your Mac, please follow the corresponding instructions on https://www.macports.org/install.php or https://brew.sh  
The install script supports macOS 14, 15 and 26 (not yet tried on 26) and stops on other versions.\
The scripts run on Apple Silicon. They are not tested on Intel Macs.\
Short instructions for installing MacPorts and Homebrew follow. Please install only one of them!

#### Short MacPorts installation instructions

Install the Apple Command Line Tools\
Open the Terminal, you find it in the Utilities Folder inside the Applications Folder, and execute the following command:

```
% xcode-select --install
```

Download the required MacPorts version from the link above and install it as usual. (Double click the pkg and follow the instructions)
If you have the Terminal open, please close it completely [command+q] to make sure that the MacPorts environment is loaded.

#### Short Homebrew installation instructions

Install the Apple Command Line Tools\
Open the Terminal, you find it in the Utilities Folder inside the Applications Folder, and execute the following command:

```
% xcode-select --install
```

This will take some time, depending on the speed of your mac and internet connections. After successful installation install brew:

```
% /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

brew tells you at the end of the installation, to execute some commands. please don't forget them. Close the Terminal completely [command+q]

### Install FreeDATA

Open the Terminal and execute the following commands:

```
% mkdir ~/freedata
% cd ~/freedata
% curl -o install-freedata-macos.sh https://raw.githubusercontent.com/OH2JRB/FreeDATA/main/tools/macOS/install-freedata-macos.sh
% curl -o run-freedata-macos.sh https://raw.githubusercontent.com/OH2JRB/FreeDATA/main/tools/macOS/run-freedata-macos.sh

% bash install-freedata-macos.sh
```

This installs the main branch. To install a release instead, give its tag:

```
% bash install-freedata-macos.sh v0.30.7
```

To update, run the install script again in the same folder. It does not update the two scripts themselves: download them again with the `curl` commands above to get fixes to them.

### Run FreeDATA

As usual, open the Terminal and execute the following commands:

```
$ cd ~/freedata
$ bash run-freedata-macos.sh
```

Your browser should open the FreeDATA web interface. On macOS it is at `http://127.0.0.1:5050/gui`: the run script sets port 5050 when it creates the config file, because AirPlay uses port 5000. The server log is `FreeDATA-server.log` in the same folder.

Please follow the instructions on https://wiki.freedata.app to configure FreeDATA.
