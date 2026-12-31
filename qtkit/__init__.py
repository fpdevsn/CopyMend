# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit: UI "behavior" parts for PySide6 (Qt Widgets).

The appearance (colors, fonts, corner radius, density, animation time...) is decided entirely by the program's theme
(qtkit.theme.Theme, set in ui/look.py). The package only provides behavior: adaptive layout, in-window popup layers, reliable
double-click, input method handling, high-DPI icons, a log area and small widgets.

This file deliberately imports no submodule: a program imports only the part it needs (for example
`from qtkit import overlay`), and the other modules are not loaded.
"""

__version__ = "1.0"
