"""Shared GUI theme, scaled fonts, and window-state persistence.

Single source of truth for:
- The dark-theme color palette (replaces the per-window duplicates).
- ``scaled_font``: builds a font tuple respecting the user's font_scale pref.
- ``WindowState``: persists Toplevel geometry under a per-window key in
  ``~/.ada_fixer_prefs.json``.
- ``load_prefs`` / ``save_prefs``: backing store for both font scale and
  per-window geometry. Lives here (rather than in ``fix_accessibility``) so
  every GUI module can reach it without circular imports.
"""
import json
import os
import re
import sys
import tkinter as tk

# ── Preferences I/O ────────────────────────────────────────────────
_PREFS_PATH = os.path.join(os.path.expanduser('~'), '.ada_fixer_prefs.json')


def load_prefs():
    try:
        with open(_PREFS_PATH, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_prefs(prefs):
    try:
        with open(_PREFS_PATH, 'w', encoding='utf-8') as f:
            json.dump(prefs, f, indent=2)
    except OSError:
        pass


def migrate_legacy_prefs():
    """Move the old top-level alt_dialog_geometry into windows.alt_text.

    Idempotent — safe to call on every startup.
    """
    prefs = load_prefs()
    legacy = prefs.pop('alt_dialog_geometry', None)
    if legacy is None:
        return
    windows = prefs.get('windows')
    if not isinstance(windows, dict):
        windows = {}
        prefs['windows'] = windows
    windows.setdefault('alt_text', legacy)
    save_prefs(prefs)


# ── Theme ──────────────────────────────────────────────────────────
BG  = '#1e1e2e'  # window background
BG2 = '#2a2a3d'  # raised surface
FG  = '#cdd6f4'  # primary text
DIM = '#b0b8d1'  # secondary text
ACC = '#89b4fa'  # accent / interactive
GRN = '#a6e3a1'  # success
RED = '#f38ba8'  # error
YEL = '#f9e2af'  # warning
BDR = '#45475a'  # borders

COLORS = dict(BG=BG, BG2=BG2, FG=FG, DIM=DIM, ACC=ACC, GRN=GRN, RED=RED, YEL=YEL, BDR=BDR)

_BASE = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
_ICO_PATH = os.path.join(_BASE, 'icon.ico')


def apply_icon(window):
    """Set the taskbar/title-bar icon on a Tk or Toplevel window."""
    if os.path.isfile(_ICO_PATH):
        try:
            window.iconbitmap(_ICO_PATH)
        except tk.TclError:
            pass


# ── Scaled fonts ───────────────────────────────────────────────────

def get_scale():
    """Read the user's font_scale preference (default 1.0)."""
    try:
        return float(load_prefs().get('font_scale', 1.0) or 1.0)
    except (TypeError, ValueError):
        return 1.0


def scaled_font(base, family='Segoe UI', weight=None, scale=None):
    """Return a (family, size[, weight]) tuple with size scaled by font_scale.

    If ``scale`` is omitted the current pref is read on the fly so editor
    windows don't need a reference back to the App instance.
    """
    if scale is None:
        scale = get_scale()
    sz = max(7, int(round(base * scale)))
    return (family, sz, weight) if weight else (family, sz)


# ── Window-state persistence ───────────────────────────────────────
_GEOM_RE = re.compile(r'^(\d+)x(\d+)([+-]\d+[+-]\d+)?$')


class WindowState:
    """Loads and persists a Toplevel's geometry under prefs['windows'][key].

    Usage:
        ws = WindowState('main', min_w=600, min_h=520, default_w=680, default_h=600)
        ws.apply(toplevel)   # after Toplevel() and before mainloop / wait_*
        ...
        ws.save()            # call before destroying the window

    Saved values smaller than (min_w, min_h) get bumped up to defaults while
    preserving the on-screen position.
    """

    def __init__(self, key, min_w=400, min_h=300, default_w=640, default_h=480,
                 default_zoomed=False):
        self.key = key
        self.min_w = int(min_w)
        self.min_h = int(min_h)
        self.default_w = int(default_w)
        self.default_h = int(default_h)
        self._default_zoomed = default_zoomed
        self._latest = None

    def _normalize(self, g):
        if not g:
            return f'{self.default_w}x{self.default_h}'
        m = _GEOM_RE.match(g)
        if not m:
            return f'{self.default_w}x{self.default_h}'
        sw, sh = int(m.group(1)), int(m.group(2))
        pos = m.group(3) or ''
        if sw < self.min_w:
            sw = self.default_w
        if sh < self.min_h:
            sh = self.default_h
        return f'{sw}x{sh}{pos}'

    def apply(self, toplevel):
        """Set minsize, restore geometry, and bind <Configure> for live tracking.

        Also binds <Destroy> as a backstop so geometry persists even if the
        window is torn down externally (e.g. parent window rebuild) without
        the explicit close handler getting a chance to call ``save()``.
        """
        toplevel.minsize(self.min_w, self.min_h)
        prefs = load_prefs()
        windows = prefs.get('windows') or {}
        saved = windows.get(self.key)
        geom = self._normalize(saved)
        try:
            toplevel.geometry(geom)
        except tk.TclError:
            pass
        zoomed = windows.get(f'{self.key}_zoomed', self._default_zoomed)
        if zoomed:
            try:
                toplevel.state('zoomed')
            except tk.TclError:
                pass
        self._latest = geom
        self._zoomed = zoomed
        self._saved_on_destroy = False

        def _on_configure(e, w=toplevel):
            if e.widget is not w:
                return
            try:
                self._zoomed = (w.state() == 'zoomed')
                if not self._zoomed:
                    self._latest = w.geometry()
            except tk.TclError:
                pass

        def _on_destroy(e, w=toplevel):
            if e.widget is not w or self._saved_on_destroy:
                return
            self._saved_on_destroy = True
            self.save()

        toplevel.bind('<Configure>', _on_configure)
        toplevel.bind('<Destroy>', _on_destroy)
        return geom

    def save(self):
        if not self._latest:
            return
        prefs = load_prefs()
        windows = prefs.get('windows')
        if not isinstance(windows, dict):
            windows = {}
            prefs['windows'] = windows
        windows[self.key] = self._latest
        windows[f'{self.key}_zoomed'] = self._zoomed
        save_prefs(prefs)
