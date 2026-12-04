"""The departures/arrivals board window (tkinter).

Split-flap style: amber on near-black, one tile per character, only changed cells animate.
Polls only while the window is visible. Closes to the tray rather than exiting.
"""
from __future__ import annotations

import json
import logging
import queue
import random
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
import tkinter.font as tkfont
from dataclasses import replace
from pathlib import Path
from tkinter import ttk

from . import flap
from .alerts import board_url
from .errors import AuthError
from .provider import make_board_provider
from .stations import find, label_for, load_stations, select_station, station_choices

log = logging.getLogger("departures_board")

PANEL = "#0e0c08"
TILE = "#1b1710"
TILE_LINE = "#0a0805"
AMBER = "#ffb000"
AMBER_DIM = "#9a6c00"
COLOURS = {flap.NORMAL: AMBER, flap.OK: "#5ee08a", flap.LATE: "#ffb000", flap.CANCELLED: "#ff4d42"}
STATUS_COL = 3
MIN_POLL_S = 15
MOCK_POLL_S = 6     # the mock evolves quickly so the animation can be reviewed
NRE_URL = "https://www.nationalrail.co.uk/"


class BoardWindow:
    def __init__(self, root, cfg, state_path=None, provider=None, on_station_change=None):
        self.root = root
        self.cfg = cfg
        self.state_path = Path(state_path) if state_path else None
        self.provider = provider or make_board_provider(cfg)
        self.stations = load_stations()
        self.on_station_change = on_station_change   # crs -> status text; saves the default
        self.open_url = webbrowser.open     # replaceable in tests
        self.kind = "departures"
        self.dest = cfg.dest_crs
        self.board = None
        self.last_ok = None
        self.failing = False
        self.rng = random.Random()
        self.results = queue.Queue()
        self._poll_gen = 0            # bumped to retire an old polling thread
        self._wake = threading.Event()
        self._visible = False
        self._jobs = []               # pending animation `after` ids
        self._layout_job = None
        self._scroll_x = 0
        self._scroll_text = ""

        self.win = tk.Toplevel(root)
        self.win.title("Departures board")
        self.win.configure(bg=PANEL)
        self.win.minsize(520, 360)
        self.win.geometry(self._saved_geometry() or "860x560")
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Unmap>", self._on_unmap)
        self.win.bind("<Map>", self._on_map)
        self.win.withdraw()
        self._build()

    # --- construction --------------------------------------------------
    def _build(self):
        top = tk.Frame(self.win, bg=PANEL)
        top.pack(fill="x", padx=10, pady=(8, 0))
        self.tabs = {}
        for kind, text in (("departures", "Departures"), ("arrivals", "Arrivals")):
            b = tk.Label(top, text=text, bg=PANEL, fg=AMBER_DIM, font=("Segoe UI", 10, "bold"),
                         padx=10, pady=3, cursor="hand2")
            b.pack(side="left")
            b.bind("<Button-1>", lambda e, k=kind: self.set_kind(k))
            self.tabs[kind] = b
        self.choices = station_choices(self.stations, self.cfg.lat, self.cfg.lon)
        self.station_var = tk.StringVar(value=label_for(self.stations, self.choices, self.cfg.home_crs))
        self.station_box = ttk.Combobox(top, textvariable=self.station_var, width=30,
                                        values=list(self.choices))
        self.station_box.pack(side="left", padx=(10, 0))
        self.station_box.bind("<<ComboboxSelected>>", lambda e: self._station_picked())
        self.station_box.bind("<Return>", lambda e: self._station_picked())
        tk.Label(top, text="  Calling at", bg=PANEL, fg=AMBER_DIM, font=("Segoe UI", 9)).pack(side="left")
        self.dest_var = tk.StringVar(value=self.dest)
        ent = tk.Entry(top, textvariable=self.dest_var, width=5, bg=TILE, fg=AMBER, relief="flat",
                       insertbackground=AMBER, font=("Consolas", 11))
        ent.pack(side="left", padx=6)
        ent.bind("<Return>", lambda e: self.set_dest(self.dest_var.get()))
        ent.bind("<FocusOut>", lambda e: self.set_dest(self.dest_var.get()))
        tk.Label(top, text="  click a service for Realtime Trains", bg=PANEL, fg=AMBER_DIM,
                 font=("Segoe UI", 8)).pack(side="left")
        self.mock_badge = tk.Label(top, text="MOCK DATA", bg=PANEL, fg="#ff4d42",
                                   font=("Segoe UI", 9, "bold"))
        self._refresh_badge()

        self.body = tk.Frame(self.win, bg=PANEL)
        self.body.pack(fill="both", expand=True, padx=10, pady=6)
        self.canvas = tk.Canvas(self.body, bg=PANEL, highlightthickness=0)
        self.tree = None
        self._make_surface()

        self.ticker = tk.Canvas(self.win, bg=PANEL, height=26, highlightthickness=0)
        self.ticker.pack(fill="x", padx=10)
        footer = tk.Frame(self.win, bg=PANEL)
        footer.pack(fill="x", padx=12, pady=(2, 8))
        # Attribution required by the National Rail Enquiries Developer Guidelines (section 4).
        credit = tk.Label(footer, text="Powered by National Rail Enquiries", bg=PANEL, fg=AMBER_DIM,
                          cursor="hand2", font=("Segoe UI", 9))
        credit.pack(side="right")
        credit.bind("<Button-1>", lambda e: self.open_url(NRE_URL))
        self.status = tk.StringVar(value="Waiting for first update...")
        tk.Label(footer, textvariable=self.status, bg=PANEL, fg=AMBER_DIM, anchor="w",
                 font=("Segoe UI", 9)).pack(side="left", fill="x", expand=True)
        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Motion>", self._on_motion)
        self._refresh_tabs()

    def _make_surface(self):
        """Canvas for split-flap, or a Treeview for the plain style."""
        for w in (self.canvas, self.tree):
            if w is not None:
                w.pack_forget()
        if self.cfg.style == "plain":
            if self.tree is None:
                self.tree = ttk.Treeview(self.body, columns=[h for h, _ in flap.COLUMNS],
                                         show="headings", selectmode="browse")
                for h, w in flap.COLUMNS:
                    self.tree.heading(h, text=h.title())
                    self.tree.column(h, width=w * 9, anchor="w")
            self.tree.bind("<Double-1>", self._on_tree_click)
            self.tree.pack(fill="both", expand=True)
        else:
            self.canvas.pack(fill="both", expand=True)

    # --- layout (split-flap) ------------------------------------------
    def _on_configure(self, event):
        if self._layout_job:
            self.root.after_cancel(self._layout_job)
        self._layout_job = self.root.after(60, self._layout)

    def _layout(self):
        """(Re)build every tile for the current canvas size, showing the current text instantly."""
        self._layout_job = None
        self._cancel_anim()
        c = self.canvas
        c.delete("all")
        w, h = max(c.winfo_width(), 300), max(c.winfo_height(), 200)
        gap_cols = len(flap.COLUMNS) - 1
        total_chars = sum(wd for _, wd in flap.COLUMNS)
        # largest font whose tiles fit the width and the rows fit the height
        px = 10
        for cand in range(34, 9, -1):
            f = tkfont.Font(family="Consolas", size=-cand, weight="bold")
            tw = f.measure("0") + 4
            if (total_chars + gap_cols * 1.2) * tw <= w - 8 and (flap.ROWS + 3) * (cand * 1.75) <= h:
                px = cand
                break
        self.font = tkfont.Font(family="Consolas", size=-px, weight="bold")
        self.small = tkfont.Font(family="Consolas", size=-max(9, px - 6), weight="bold")
        self.tw = self.font.measure("0") + 4
        self.th = int(px * 1.6)
        gap = int(self.tw * 1.2)
        self.col_x = []
        x = 4
        for _, wd in flap.COLUMNS:
            self.col_x.append(x)
            x += wd * self.tw + gap
        # header band
        self.title_id = c.create_text(4, 4, anchor="nw", fill=AMBER, font=self.font, text="")
        self.clock_id = c.create_text(x - gap, 4, anchor="ne", fill=AMBER, font=self.font, text="")
        self.head_y = 4 + self.th + 2
        self.col_head_ids = []
        for i, (_, _) in enumerate(flap.COLUMNS):
            self.col_head_ids.append(c.create_text(self.col_x[i], self.head_y, anchor="nw",
                                                   fill=AMBER_DIM, font=self.small, text=""))
        self.row_y0 = self.head_y + int(self.small.metrics("linespace") * 1.4)
        self.cells = {}   # (r, col) -> list of (text_id, rect_id)
        for r in range(flap.ROWS):
            y = self.row_y0 + r * (self.th + 3)
            for ci, (_, wd) in enumerate(flap.COLUMNS):
                items = []
                for k in range(wd):
                    x0 = self.col_x[ci] + k * self.tw
                    rect = c.create_rectangle(x0, y, x0 + self.tw - 2, y + self.th, fill=TILE,
                                              outline=TILE_LINE)
                    c.create_line(x0, y + self.th // 2, x0 + self.tw - 2, y + self.th // 2, fill=TILE_LINE)
                    txt = c.create_text(x0 + (self.tw - 2) / 2, y + self.th / 2, text=" ", fill=AMBER,
                                        font=self.font)
                    items.append((txt, rect))
                self.cells[(r, ci)] = items
        self.shown = flap.board_cells([])      # what is currently displayed per cell
        self.target = None
        self._paint_header()
        if self.board is not None:
            self._render(self.board, animate=False)

    def _paint_header(self):
        if not hasattr(self, "title_id"):
            return
        self.canvas.itemconfigure(self.title_id, text=self.kind.upper())
        for i, hd in enumerate(flap.headers(self.kind)):
            self.canvas.itemconfigure(self.col_head_ids[i], text=hd)

    def _tick_clock(self):
        if self._visible and hasattr(self, "clock_id") and self.canvas.winfo_exists():
            self.canvas.itemconfigure(self.clock_id, text=time.strftime("%H:%M:%S"))
        if self._visible:
            self.root.after(1000, self._tick_clock)

    # --- rendering -----------------------------------------------------
    def _render(self, board, animate=True):
        if self.cfg.style == "plain":
            self._render_plain(board)
            return
        if not hasattr(self, "cells"):
            return
        services = board.services[:flap.ROWS]
        new = flap.board_cells(services)
        classes = [flap.status_class(s) for s in services] + [flap.NORMAL] * (flap.ROWS - len(services))
        diff = flap.changed_cells(self.target, new) if animate and self.target is not None \
            else set()
        self._cancel_anim()
        for r in range(flap.ROWS):
            for ci in range(len(flap.COLUMNS)):
                colour = COLOURS[classes[r]] if ci == STATUS_COL else AMBER
                if (r, ci) in diff:
                    self._animate(r, ci, self.shown[r][ci], new[r][ci], colour, r * flap.ROW_STAGGER_MS)
                else:
                    self._set_cell(r, ci, new[r][ci], colour)
                    self.shown[r][ci] = new[r][ci]
        self.target = new
        self.scroll_set(flap.scroller_text(board.notices))

    def _set_cell(self, r, ci, text, colour):
        for (txt, _), ch in zip(self.cells[(r, ci)], text):
            self.canvas.itemconfigure(txt, text=ch, fill=colour)

    def _animate(self, r, ci, start, target, colour, delay_ms):
        frames = flap.flap_frames(start, target, self.rng)
        for i, text in enumerate(frames):
            self._jobs.append(self.root.after(delay_ms + i * flap.FRAME_MS,
                                              lambda r=r, ci=ci, t=text, col=colour: self._frame(r, ci, t, col)))

    def _frame(self, r, ci, text, colour):
        self._set_cell(r, ci, text, colour)
        self.shown[r][ci] = text

    def _cancel_anim(self):
        for j in self._jobs:
            try:
                self.root.after_cancel(j)
            except Exception:
                pass
        self._jobs = []

    def _render_plain(self, board):
        self.tree.delete(*self.tree.get_children())
        for s in board.services:
            self.tree.insert("", "end", values=[v.strip() for v in flap.service_cells(s)])

    # --- click-through --------------------------------------------------
    def _service_at_y(self, y):
        if not hasattr(self, "row_y0") or self.board is None:
            return None
        r = flap.row_at(y, self.row_y0, self.th + 3)
        services = self.board.services[:flap.ROWS]
        return services[r] if r is not None and r < len(services) else None

    def service_url(self, svc):
        """Realtime Trains board for the station around this service's time (same as alert toasts)."""
        crs = (self.board.crs if self.board and self.board.crs else self.current_crs()) or ""
        return board_url(self.cfg.board_url_template, crs, svc.scheduled, datetime.now())

    def _open_service(self, svc):
        try:
            self.open_url(self.service_url(svc))
        except Exception as e:      # a missing browser must not break the board
            self.status.set(f"Could not open the browser: {e}")

    def _on_click(self, event):
        svc = self._service_at_y(event.y)
        if svc is not None:
            self._open_service(svc)

    def _on_motion(self, event):
        self.canvas.configure(cursor="hand2" if self._service_at_y(event.y) else "")

    def _on_tree_click(self, event):
        iid = self.tree.identify_row(event.y)
        if iid and self.board is not None:
            idx = self.tree.index(iid)
            if idx < len(self.board.services):
                self._open_service(self.board.services[idx])

    # --- notice scroller ----------------------------------------------
    def scroll_set(self, text):
        if text != self._scroll_text:
            self._scroll_text = text
            self.ticker.delete("all")
            self._scroll_id = self.ticker.create_text(self.ticker.winfo_width(), 13, anchor="w",
                                                      text=text, fill=AMBER,
                                                      font=("Consolas", 12, "bold"))
            self._scroll_x = self.ticker.winfo_width()

    def _tick_scroll(self):
        if not self._visible:
            return
        if self._scroll_text and hasattr(self, "_scroll_id"):
            self._scroll_x -= 2
            self.ticker.coords(self._scroll_id, self._scroll_x, 13)
            bbox = self.ticker.bbox(self._scroll_id)
            if bbox and bbox[2] < 0:
                self._scroll_x = self.ticker.winfo_width()
        self.root.after(30, self._tick_scroll)

    # --- state ---------------------------------------------------------
    def _refresh_tabs(self):
        for k, b in self.tabs.items():
            b.configure(fg=AMBER if k == self.kind else AMBER_DIM,
                        font=("Segoe UI", 10, "bold" if k == self.kind else "normal"))

    def set_kind(self, kind):
        if kind == self.kind:
            return
        self.kind, self.board, self.target = kind, None, None
        self._refresh_tabs()
        self._paint_header()
        self._clear_board()
        self._wake.set()

    def set_dest(self, text):
        text = text.strip().upper()
        if text and not (len(text) == 3 and text.isalpha()):
            self.status.set("Calling-at filter must be a 3-letter CRS code, or blank.")
            return
        if text != self.dest:
            self.dest = text
            self._wake.set()

    def _clear_board(self):
        if hasattr(self, "cells"):
            self._cancel_anim()
            for r in range(flap.ROWS):
                for ci in range(len(flap.COLUMNS)):
                    self._set_cell(r, ci, flap.blank_cells()[ci], AMBER)
            self.shown = flap.board_cells([])
        if self.tree is not None:
            self.tree.delete(*self.tree.get_children())

    def _station_picked(self):
        text = self.station_var.get().strip()
        crs = self.choices[text] if text in self.choices else text.upper()
        if crs and not (len(crs) == 3 and crs.isalpha()):
            self.status.set("Station must be a pick from the list or a 3-letter CRS code.")
            self._refresh_station_box()
            return
        self.set_station(crs)

    def set_station(self, crs):
        """Switch the board to `crs` ("" = automatic nearest) and save it as the default."""
        if crs == self.cfg.home_crs:
            self._refresh_station_box()
            return
        cleared = bool(crs) and crs == self.dest
        self.cfg = replace(self.cfg, home_crs=crs,
                           dest_crs="" if cleared else self.cfg.dest_crs)
        if cleared:
            self.dest = ""
            self.dest_var.set("")
        self.board = self.target = None
        self._clear_board()
        self._refresh_station_box()
        self._wake.set()
        note = ""
        if self.on_station_change is not None:
            try:
                note = self.on_station_change(crs) or ""
            except Exception as e:
                log.exception("could not save station")
                note = f"Could not save the default station: {e}"
        if cleared:
            note = (note + " " if note else "") + "Calling-at filter cleared (same station)."
        if note:
            self.status.set(note)

    def _refresh_station_box(self):
        self.choices = station_choices(self.stations, self.cfg.lat, self.cfg.lon)
        self.station_box.configure(values=list(self.choices))
        self.station_var.set(label_for(self.stations, self.choices, self.cfg.home_crs))

    def apply_config(self, cfg):
        """Settings changed: take effect now, no restart."""
        style_changed = cfg.style != self.cfg.style
        self.cfg = cfg
        self.dest = cfg.dest_crs
        self.dest_var.set(self.dest)
        self._refresh_station_box()
        if style_changed:
            self._make_surface()
        self.board = self.target = None
        self._clear_board()
        self._wake.set()

    def current_crs(self):
        sel = select_station(self.stations, self.cfg.lat, self.cfg.lon, self.cfg.home_crs)
        return sel.crs

    # --- open / close / polling ---------------------------------------
    def open(self):
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()
        self._set_visible(True)

    def close(self):
        self._save_geometry()
        self.win.withdraw()
        self._set_visible(False)

    def destroy(self):
        self._set_visible(False)
        self._save_geometry()
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    def _on_unmap(self, event):
        if event.widget is self.win:
            self._set_visible(False)       # minimised or hidden: stop polling

    def _on_map(self, event):
        if event.widget is self.win and self.win.state() == "normal":
            self._set_visible(True)

    def _set_visible(self, visible):
        if visible == self._visible:
            return
        self._visible = visible
        if visible:
            self._layout()
            self._poll_gen += 1
            threading.Thread(target=self._poll_loop, args=(self._poll_gen,), daemon=True,
                             name="board-poll").start()
            self.root.after(100, self._drain)
            self._tick_clock()
            self._tick_scroll()
        else:
            self._poll_gen += 1            # retires the polling thread
            self._wake.set()
            self._cancel_anim()

    def _refresh_badge(self):
        if getattr(self.provider, "is_mock", False):
            self.mock_badge.pack(side="right")
        else:
            self.mock_badge.pack_forget()

    def set_provider(self, provider):
        """Swap the data source (mock <-> live) without reopening the window."""
        self.provider = provider
        self._refresh_badge()
        self.board = self.target = None
        self._clear_board()
        self._wake.set()

    def _interval(self):
        if getattr(self.provider, "is_mock", False):
            return MOCK_POLL_S
        return max(MIN_POLL_S, float(self.cfg.board_poll_interval_s))

    def _poll_loop(self, gen):
        while gen == self._poll_gen:
            crs, kind, dest = self.current_crs(), self.kind, self.dest
            try:
                if not crs:
                    raise LookupError("No station set: choose one in Settings or pass --station.")
                self.results.put((gen, kind, dest, self.provider.fetch(crs, kind, dest), None))
            except Exception as e:  # network failure etc: keep the board, report it
                self.results.put((gen, kind, dest, None, e))
            self._wake.wait(self._interval())
            self._wake.clear()

    def _drain(self):
        try:
            while True:
                gen, kind, dest, board, err = self.results.get_nowait()
                if gen != self._poll_gen or kind != self.kind or dest != self.dest:
                    continue                # stale result for a tab/filter we've left
                self._handle(board, err)
        except queue.Empty:
            pass
        if self._visible:
            self.root.after(150, self._drain)

    def _handle(self, board, err):
        stamp = time.strftime("%H:%M:%S")
        if err is not None:
            self.failing = True
            log.warning("board poll failed: %s", err)
            when = time.strftime("%H:%M:%S", time.localtime(self.last_ok)) if self.last_ok else "never"
            if isinstance(err, AuthError):
                self.status.set("Rail Data key rejected: check it in Settings. " + str(err))
            else:
                self.status.set(f"Last updated {when}, retrying ({err})")
            return
        self.failing = False
        self.last_ok = time.time()
        st = find(self.stations, board.crs)
        name = (board.station_name or (st.name if st else board.crs)).upper()
        self.win.title(f"{self.kind.title()} - {name}")
        if hasattr(self, "title_id"):
            self.canvas.itemconfigure(self.title_id, text=f"{self.kind.upper()}  {name}")
        filt = f", calling at {self.dest}" if self.dest else ""
        self.status.set(f"Last updated {stamp}{filt}")
        self.board = board
        self._render(board, animate=True)

    # --- persistence ---------------------------------------------------
    def _saved_geometry(self):
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8")).get("geometry")
        except Exception:
            return None

    def _save_geometry(self):
        if not self.state_path:
            return
        try:
            geo = self.win.geometry()
            self.state_path.write_text(json.dumps({"geometry": geo}), encoding="utf-8")
        except Exception:
            pass
