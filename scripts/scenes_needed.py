#!/usr/bin/env python3
"""
Print "true" if a channel's uploads on this run can use AI scene pictures
(the channel switched them on in themes.SCENE_FORMATS, or this is a manual
test run with the workflow's "scenes" input = true). The publish workflows use
it to set up our imagee image repo only when it will be used.

Usage:  python scripts/scenes_needed.py manor      (scripts = the main channel)
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import channel_kit as K  # noqa: E402


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else "scripts"
    path = os.path.join(os.path.dirname(HERE), folder, "themes.py")
    spec = importlib.util.spec_from_file_location(f"{folder}_themes", path)
    T = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(T)
    print("true" if K.scenes_planned(T) else "false")


if __name__ == "__main__":
    main()
