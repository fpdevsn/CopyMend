# SPDX-License-Identifier: GPL-3.0-or-later
"""
qt_testing: verification tools (tests only; do not import them from the application, so they are not packed into the exe)
================================================================
  render       Offscreen rendering: real Windows platform and real fonts, WA_DontShowOnScreen, grab() screenshots,
               chosen scaling
               (TARGETS, prepare_scale, RenderSession, run_targets, show_offscreen, grab, pump, hard_exit)
  layoutcheck  Automatic layout check: overflow, overlap, truncation (layout_problems)
  offscreen    Helpers for logic tests on the offscreen platform: multi-screen and scaling config files,
               auto-answering dialogs that wait for a click
  realcheck    Real-machine checks: session state, capturing its own window with PrintWindow, watchdog,
               placing it on each screen in turn
  mouse        Simulated mouse through PostMessage (the user's cursor does not move) and three double-click scenarios
  scan         Forbidden widget scan

This subpackage may write screenshots and reports, but the caller always chooses the path.
This file imports no submodule (import the one you need).
"""
