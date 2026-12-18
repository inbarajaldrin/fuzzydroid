"""fuzzydroid isaacsim plugin — detect / setup / doctor for NVIDIA Isaac Sim.

Linux: records the chosen Isaac Sim install (pip / binary / source) and its
omni.kit.mcp bridge registration, with an optional persistent ROS 2 bridge
enable. macOS: records the Isaac Connect app install. All install knowledge
lives in the upstream repos' live docs — this package only detects, records,
and verifies.
"""

PLUGIN_NAME = "isaacsim"
__version__ = "0.3.0"
# The version setup records in the state file (plugin_version).
PLUGIN_VERSION = __version__
PYTHON_VERSION = "3.11"
