# Contributing to Sprue Tool
Welcome and thank you for your interest in the project! Contributions of all kinds are appreciated.

## Environment Setup
These instructions assume you already have [git](https://git-scm.com/install/) and [Python](https://www.python.org/downloads/) installed on your system. The [Blender Developer documentation](https://developer.blender.org/docs/handbook/extensions/addon_dev_setup/) also has general setup instructions for Add-On development.
### Clone the repository:
```
git clone https://github.com/Chaircoal/Blender_Sprue_Conversion.git sprue_tool
cd sprue_tool
```

### Install Git LFS
The bundled wheels (`.whl`) are stored with Git LFS.
```
git lfs install
git lfs pull
```

### Link your local repo into Blender
Replace `<version>` with your Blender version number and `<path to sprue_tool>` with the location of your local repository.

**Windows** (Command Prompt):
```
mklink /J "%APPDATA%\Blender Foundation\Blender\<version>\extensions\user_default\sprue_tool" "<path to sprue_tool>"
```

**Linux:**
```
ln -s "<path to sprue_tool>" "$HOME/.config/blender/<version>/extensions/user_default/sprue_tool"
```
### Get code completion for the Blender API (optional)
We recommend doing this inside a virtual environment:
```
python -m venv .venv
.venv\Scripts\activate      # Linux: source .venv/bin/activate
pip install fake-bpy-module
```

### Install external modules in virtual environment (optional)
If you want to develop using the modules we include as wheels, you can install them using:
```
pip install scikit-learn pymaxflow pymeshlab scipy
```

## Reporting Bugs
[Open an issue](https://github.com/Chaircoal/Blender_Sprue_Conversion/issues) and include:
- Project version, Blender version, and operating system
- Clear steps to reproduce the issue
- Expected behavior vs. actual result
- Screenshots and/or Blender console output
