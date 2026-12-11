"""Effective settings: defaults.py, overridden by the local config.py.

Every script imports its values from here (`from settings import ...`).

config.py sits next to this file, is not committed and is optional. It holds
only the values of this machine that differ from defaults.py (on the Pi:
INITIAL_VALUE and INITIAL_VALUE_TIMESTAMP), never parameters of the method,
so the test bench measures what runs in production. Without it the defaults
apply, e.g. for the test bench on a development machine. An error inside
config.py is raised, not swallowed.

Only names that defaults.py knows are taken over. Other upper-case names in
config.py (a typo, a constant that no longer exists) are reported on stderr
and ignored. check_config.py lists what config.py changes.

Only the standard library may be imported here: the dashboard runs with the
system Python.
"""
import importlib.util as _importlib_util
import sys as _sys
from pathlib import Path as _Path

import defaults as _defaults
from defaults import *  # noqa: F401,F403

local_config_path = _Path(__file__).resolve().parent / "config.py"


def _load_local_config():
    """config.py next to this file as a module, or None if there is none.
    Loaded by path, so no other module named config can stand in for it."""
    if not local_config_path.is_file():
        return None
    spec = _importlib_util.spec_from_file_location("config", local_config_path)
    module = _importlib_util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _setting_names(module):
    return {name for name in vars(module) if name.isupper() and not name.startswith("_")}


local_config = _load_local_config()

# Names in config.py that defaults.py does not know: ignored.
unknown_names = []
# (name, default, local value) for every value config.py changes.
deviations = []

if local_config is not None:
    _known = _setting_names(_defaults)
    _local = _setting_names(local_config)
    unknown_names = sorted(_local - _known)
    for _name in sorted(_local & _known):
        _value = getattr(local_config, _name)
        if _value != getattr(_defaults, _name):
            deviations.append((_name, getattr(_defaults, _name), _value))
            globals()[_name] = _value
    if unknown_names:
        print(f"warning: {local_config_path}: not in defaults.py, ignored: "
              f"{', '.join(unknown_names)}", file=_sys.stderr)
