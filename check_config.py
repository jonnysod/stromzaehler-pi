#!/usr/bin/env python3
"""Shows which local config.py is loaded and what it changes against defaults.py.

    python3 check_config.py

Exit code 1 if config.py has names that defaults.py does not know (they are
ignored). Use it to check a machine's state before writing it down.
"""
import sys

import settings


def main():
    if settings.local_config is None:
        print("local config: none, defaults only")
        return 0
    print(f"local config: {settings.local_config_path}")
    if settings.deviations:
        print("deviations from defaults.py:")
        width = max(len(name) for name, _default, _value in settings.deviations)
        for name, default, value in settings.deviations:
            print(f"  {name:<{width}}  {default!r}  ->  {value!r}")
    else:
        print("deviations from defaults.py: none")
    if settings.unknown_names:
        print(f"unknown names in config.py (ignored): {', '.join(settings.unknown_names)}")
        return 1
    print("unknown names in config.py: none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
