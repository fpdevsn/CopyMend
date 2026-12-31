# SPDX-License-Identifier: GPL-3.0-or-later
"""Shrink the block from 32 MiB to 1 MiB so tests run fast. Must be imported before helpers and other engine modules.

The program flow is exactly the same, only one constant differs; other test files cover the real 32 MiB case.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine import common as C                              # noqa: E402

assert "engine.check" not in sys.modules, "small must be imported first"
C.BLOCK = C.MiB
C.Buffer.__init__.__defaults__ = (C.BLOCK,)
B = C.BLOCK
