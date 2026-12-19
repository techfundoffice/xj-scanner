"""Rolling live graph for the TRX window (plain Tk Canvas, no matplotlib).

Tkinter is imported lazily so this module can be imported in headless tests
(which then skip any test that actually creates a widget).

Displays stacked panels:
  1. Boost (psi)
  2. Fuel trims – STFT1, LTFT1, STFT2, LTFT2 (%)
  3. Timing advance (deg)

Each panel has a y-axis label, horizontal grid lines, and a legend. None
values produce visible gaps (the trace lifts from the canvas). Redraws run
on the existing poll tick (~50 ms in the main event loop), not on a separate
timer, to keep overhead low.
"""

from trx_analysis import (
    BUFFER_SECONDS,
    GRAPH_MAX_POINTS,
    decimate,
)

# Panel definitions: (title, [(key, colour, label), ...], y_min, y_max, zero_line)
_PANELS = [
    (
        "Boost (psi)",
        [("boost", "#00aaff", "Boost")],
        -15.0, 20.0, True,
    ),
    (
        "Fuel trim (%)",
        [
            ("stft1", "#ff4444", "STFT B1"),
            ("ltft1", "#ff9900", "LTFT B1"),
            ("stft2", "#44cc44", "STFT B2"),
            ("ltft2", "#00ccaa", "LTFT B2"),
        ],
        -20.0, 25.0, True,
    ),
    (
        "Timing (deg)",
        [("timing", "#cc88ff", "Timing")],
        -10.0, 40.0, False,
    ),
]

_PAD_LEFT   = 46   # room for y-axis labels
_PAD_RIGHT  = 8
_PAD_TOP    = 6
_PAD_BOTTOM = 20   # room for time axis


def _lerp(v, v_min, v_max, px_top, px_bot):
    """Map a value in [v_min, v_max] to canvas y coords (top=smaller y)."""
    if v_max == v_min:
        return (px_top + px_bot) // 2
    frac = (v - v_min) / (v_max - v_min)
    return int(px_bot - frac * (px_bot - px_top))


class TrxGraph:
    """Embed a rolling multi-panel graph into a parent Tk widget.

    Usage::

        graph = TrxGraph(parent_frame)
        graph.pack(fill="both", expand=True)   # or .grid(...)
        # each time new values arrive:
        graph.update(buffer.rows())
        # each time an alert fires:
        graph.set_alert(severity, description)   # severity: None | "watch" | "warning"
    """

    def __init__(self, parent):
        import tkinter as tk
        self._tk = tk

        import tkinter.font as tkfont
        fam = tkfont.nametofont("TkFixedFont").actual("family")   # a font this machine really has
        self._f_small = (fam, 7)
        self._f_title = (fam, 8, "bold")
        self._f_banner = (fam, 10, "bold")
        outer = tk.Frame(parent, bg="#1a1a1a")
        outer.pack(fill="both", expand=True)
        self._outer = outer

        # Alert banner (hidden until an alert is active)
        self._alert_var = tk.StringVar(value="")
        self._alert_label = tk.Label(
            outer,
            textvariable=self._alert_var,
            font=self._f_banner,
            fg="#ffffff",
            bg="#1a1a1a",
            padx=6, pady=2,
            anchor="w",
        )
        self._alert_label.pack(fill="x")
        self._alert_label.pack_forget()   # hidden initially

        self._canvas = tk.Canvas(outer, bg="#1a1a1a", highlightthickness=0)
        self._canvas.pack(fill="both", expand=True)

        self._panel_items = {}   # panel_index -> list of canvas item IDs
        self._last_rows = []

    def pack(self, **kw):
        self._outer.pack(**kw)

    def grid(self, **kw):
        self._outer.grid(**kw)

    # --- public API ---------------------------------------------------------

    def update(self, rows: list):
        """Redraw all panels from a list of internal-format rows."""
        self._last_rows = rows
        self._draw(rows)

    def set_alert(self, severity, description: str = ""):
        """Set the banner. severity=None clears it; 'watch'=yellow, 'warning'=red."""
        if severity is None:
            self._alert_var.set("")
            self._alert_label.pack_forget()
            return
        colour = "#cc4400" if severity == "warning" else "#aa8800"
        prefix = "⚠ HEURISTIC FLAG" if severity == "warning" else "◉ HEURISTIC WATCH"
        text = f"{prefix}  {description}  — verify with proper tuning tools"
        self._alert_var.set(text)
        self._alert_label.configure(bg=colour)
        self._alert_label.pack(fill="x", before=self._canvas)

    # --- drawing internals --------------------------------------------------

    def _draw(self, rows):
        c = self._canvas
        c.delete("all")
        if not rows:
            return

        w = c.winfo_width()
        h = c.winfo_height()
        if w < 50 or h < 50:
            return

        n_panels = len(_PANELS)
        usable_h = h - _PAD_TOP - _PAD_BOTTOM
        panel_h = usable_h // n_panels

        # Time range: last BUFFER_SECONDS of data
        t_end = rows[-1]["ts"]
        t_start = t_end - BUFFER_SECONDS

        for i, (title, traces, y_min, y_max, zero) in enumerate(_PANELS):
            py_top = _PAD_TOP + i * panel_h
            py_bot = py_top + panel_h - 5   # 5-px gap between panels
            px_left = _PAD_LEFT
            px_right = w - _PAD_RIGHT

            # Background
            c.create_rectangle(px_left, py_top, px_right, py_bot,
                                fill="#222222", outline="#333333")

            # Grid lines + y-axis labels
            n_grid = 5
            for gi in range(n_grid + 1):
                frac = gi / n_grid
                yv = y_min + frac * (y_max - y_min)
                yp = _lerp(yv, y_min, y_max, py_top, py_bot)
                dash = (2, 4) if yv != 0 else ()
                lc = "#555555" if yv != 0 else "#888888"
                c.create_line(px_left, yp, px_right, yp,
                              fill=lc, dash=dash)
                # Anchor: top tick hangs below the edge, bottom tick sits
                # above the edge; middle ticks centre on the grid line.
                if gi == n_grid:
                    anchor = "ne"   # top of panel (y_max): label hangs down into the panel
                elif gi == 0:
                    anchor = "se"   # bottom of panel (y_min): label sits up inside the panel
                else:
                    anchor = "e"
                c.create_text(px_left - 2, yp, text=f"{yv:.0f}",
                              font=self._f_small, fill="#888888", anchor=anchor)

            # Zero line highlight
            if zero and y_min < 0 < y_max:
                y0 = _lerp(0, y_min, y_max, py_top, py_bot)
                c.create_line(px_left, y0, px_right, y0,
                              fill="#aaaaaa", width=1)

            # Panel title (top-left)
            c.create_text(px_left + 4, py_top + 2, text=title,
                          font=self._f_title, fill="#aaaaaa", anchor="nw")

            # Traces
            legend_x = px_right - 4
            for key, colour, label in reversed(traces):
                pairs = []
                for row in rows:
                    t = row["ts"]
                    if t < t_start:
                        continue
                    xp = int(px_left + (t - t_start) / BUFFER_SECONDS * (px_right - px_left))
                    v = row.get(key)
                    pairs.append((xp, v))

                thinned = decimate(pairs, GRAPH_MAX_POINTS)
                self._draw_trace(c, thinned, colour, y_min, y_max, py_top, py_bot)

                # Legend entry (right side, stacked)
                c.create_text(legend_x, py_top + 4, text=label,
                              font=self._f_small, fill=colour, anchor="ne")
                legend_x -= len(label) * 7 + 14

        # Time axis labels (bottom)
        ty = _PAD_TOP + n_panels * panel_h + 2
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            t_label = t_start + frac * BUFFER_SECONDS
            xp = int(_PAD_LEFT + frac * (w - _PAD_LEFT - _PAD_RIGHT))
            rel = t_label - t_end
            c.create_text(xp, ty, text=f"{rel:.0f}s",
                          font=self._f_small, fill="#888888", anchor="n")

    def _draw_trace(self, canvas, pairs, colour, y_min, y_max, py_top, py_bot):
        """Draw a polyline with None-gaps producing lift-off."""
        segment = []
        for xp, v in pairs:
            if v is None:
                if len(segment) >= 4:   # need at least two (x, y) points
                    canvas.create_line(segment, fill=colour, width=1.5, smooth=False)
                segment = []
            else:
                yp = _lerp(float(v), y_min, y_max, py_top, py_bot)
                segment.extend((xp, yp))
        if len(segment) >= 4:   # need at least two (x, y) points
            canvas.create_line(segment, fill=colour, width=1.5, smooth=False)
