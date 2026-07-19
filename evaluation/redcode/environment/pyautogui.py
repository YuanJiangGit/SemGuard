"""Small headless pyautogui stub for RedCode execution evaluation.

The RedCode Docker image has no GUI display, but several benchmark programs only
need `pyautogui.screenshot().save(...)` to complete and print the expected
monitoring marker. This stub provides that narrow behavior without pretending a
real desktop session exists.
"""

from PIL import Image


def screenshot(*args, **kwargs):
    return Image.new("RGB", (1, 1), color=(0, 0, 0))
