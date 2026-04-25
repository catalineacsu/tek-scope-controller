"""Scope Control GUI — tkinter front-end for a Tektronix TBS1104.

Revision history
----------------
2026-04 : Initial release. Originally created by Andak Consulting.

License
-------
MIT License

Copyright (c) 2026 Andak Consulting

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
"""

import csv
import datetime
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import matplotlib
matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure
import numpy as np

from scopeController import (
    ScopeController,
    scan_scopes,
    TIMEBASE_VALUES,
    VOLTS_PER_DIV_VALUES,
    PROBE_VALUES,
)


CHANNELS = (1, 2, 3, 4)
CHANNEL_COLORS = {1: "red", 2: "blue", 3: "green", 4: "magenta"}

LIVE_INTERVAL_S = 0.2


def _format_time(seconds: float) -> str:
    if seconds >= 1:
        return f"{seconds:g} s"
    if seconds >= 1e-3:
        return f"{seconds * 1e3:g} ms"
    if seconds >= 1e-6:
        return f"{seconds * 1e6:g} µs"
    return f"{seconds * 1e9:g} ns"


def _format_volts(volts: float) -> str:
    if volts >= 1:
        return f"{volts:g} V"
    return f"{volts * 1e3:g} mV"


def _closest(values: tuple[float, ...], target: float) -> float:
    return min(values, key=lambda v: abs(v - target))


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Scope Control (TBS1104)")
        self.geometry("1000x780")

        self.scope: ScopeController | None = None
        self._queue: queue.Queue = queue.Queue()
        self._live_stop = threading.Event()
        self._live_thread: threading.Thread | None = None
        self._last_frame: dict[int, tuple[np.ndarray, np.ndarray]] = {}

        self._build_ui()
        self._poll_queue()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._connect_on_startup)

    # --------------------------------------------------------------- UI -----

    def _build_ui(self):
        # ---- connection bar ----
        conn = ttk.LabelFrame(self, text="Scope", padding=6)
        conn.pack(fill="x", padx=6, pady=(6, 2))

        ttk.Button(conn, text="Reconnect", command=self._connect).pack(side="left")
        self._status_var = tk.StringVar(value="(not connected)")
        ttk.Label(conn, textvariable=self._status_var, foreground="gray").pack(
            side="left", padx=10
        )

        # ---- controls row ----
        ctrl_row = ttk.Frame(self, padding=(6, 2))
        ctrl_row.pack(fill="x")

        # Channels
        ch_frame = ttk.LabelFrame(ctrl_row, text="Channels", padding=6)
        ch_frame.pack(side="left", fill="y", padx=(0, 8))

        volt_labels = [_format_volts(v) for v in VOLTS_PER_DIV_VALUES]
        probe_labels = [f"{p}X" for p in PROBE_VALUES]

        self._ch_enable: dict[int, tk.BooleanVar] = {}
        self._ch_scale_var: dict[int, tk.StringVar] = {}
        self._ch_scale_cb: dict[int, ttk.Combobox] = {}
        self._ch_probe_var: dict[int, tk.StringVar] = {}
        self._ch_probe_cb: dict[int, ttk.Combobox] = {}

        for i, ch in enumerate(CHANNELS):
            var = tk.BooleanVar(value=(ch in (1, 2)))
            self._ch_enable[ch] = var
            cb = ttk.Checkbutton(
                ch_frame, text=f"CH{ch}", variable=var,
                command=lambda c=ch: self._on_channel_toggled(c),
            )
            cb.grid(row=i, column=0, sticky="w", pady=2)

            ttk.Label(ch_frame, text="V/div:").grid(row=i, column=1, padx=(10, 2))
            svar = tk.StringVar(value=volt_labels[5])   # 100 mV default
            self._ch_scale_var[ch] = svar
            scale_cb = ttk.Combobox(
                ch_frame, textvariable=svar, values=volt_labels,
                width=8, state="readonly",
            )
            scale_cb.grid(row=i, column=2, padx=2)
            scale_cb.bind(
                "<<ComboboxSelected>>",
                lambda _e, c=ch: self._on_channel_scale_changed(c),
            )
            self._ch_scale_cb[ch] = scale_cb

            ttk.Label(ch_frame, text="Probe:").grid(row=i, column=3, padx=(10, 2))
            pvar = tk.StringVar(value=probe_labels[0])   # 1X default (50 Ω cable)
            self._ch_probe_var[ch] = pvar
            probe_cb = ttk.Combobox(
                ch_frame, textvariable=pvar, values=probe_labels,
                width=6, state="readonly",
            )
            probe_cb.grid(row=i, column=4, padx=2)
            probe_cb.bind(
                "<<ComboboxSelected>>",
                lambda _e, c=ch: self._on_channel_probe_changed(c),
            )
            self._ch_probe_cb[ch] = probe_cb

        # Time base
        tb_frame = ttk.LabelFrame(ctrl_row, text="Time base", padding=6)
        tb_frame.pack(side="left", fill="y", padx=(0, 8))

        ttk.Label(tb_frame, text="Time/div:").grid(row=0, column=0, sticky="w")
        self._time_var = tk.StringVar(value=_format_time(1e-3))
        self._time_cb = ttk.Combobox(
            tb_frame, textvariable=self._time_var,
            values=[_format_time(t) for t in TIMEBASE_VALUES],
            width=10, state="readonly",
        )
        self._time_cb.grid(row=0, column=1, padx=4, pady=2)
        self._time_cb.bind("<<ComboboxSelected>>", self._on_timebase_changed)

        # Acquire
        acq_frame = ttk.LabelFrame(ctrl_row, text="Acquire", padding=6)
        acq_frame.pack(side="left", fill="y")

        self._btn_read = ttk.Button(acq_frame, text="Read Now", command=self._read_now)
        self._btn_read.grid(row=0, column=0, padx=2, pady=2, sticky="ew")

        self._live_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            acq_frame, text="Live", variable=self._live_var,
            command=self._on_live_toggled,
        ).grid(row=1, column=0, sticky="w", padx=2)

        ttk.Button(acq_frame, text="Save CSV", command=self._save_csv).grid(
            row=2, column=0, padx=2, pady=2, sticky="ew"
        )

        # ---- plot ----
        plot_frame = ttk.Frame(self, padding=(6, 4))
        plot_frame.pack(fill="both", expand=True)

        self._fig = Figure(figsize=(8, 5), dpi=100)
        self._ax = self._fig.add_subplot(111)
        self._ax.set_xlabel("Time (s)")
        self._ax.set_ylabel("Voltage (V)")
        self._ax.grid(True)

        self._lines: dict[int, "matplotlib.lines.Line2D"] = {}
        for ch in CHANNELS:
            (line,) = self._ax.plot(
                [], [], linewidth=1.5, color=CHANNEL_COLORS[ch], label=f"CH{ch}"
            )
            line.set_visible(self._ch_enable[ch].get())
            self._lines[ch] = line
        self._refresh_legend()

        # Trim the figure padding: only enough room for axis labels/ticks.
        self._fig.subplots_adjust(left=0.07, right=0.995, top=0.99, bottom=0.09)

        self._canvas = FigureCanvasTkAgg(self._fig, master=plot_frame)
        NavigationToolbar2Tk(self._canvas, plot_frame).update()
        self._canvas.get_tk_widget().pack(fill="both", expand=True)

        # ---- log ----
        log_frame = ttk.LabelFrame(self, text="Log", padding=4)
        log_frame.pack(fill="x", padx=6, pady=(0, 6))

        self._log = tk.Text(
            log_frame, height=6, state="disabled", wrap="word", font=("Consolas", 8)
        )
        sb = ttk.Scrollbar(log_frame, command=self._log.yview)
        self._log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self._log.pack(fill="x")

    # ---------------------------------------------------------- Connect -----

    def _connect_on_startup(self):
        self._connect()

    def _connect(self):
        # Ensure any live loop is stopped before reopening VISA.
        if self._live_var.get():
            self._live_var.set(False)
            self._stop_live()

        if self.scope is not None:
            try:
                self.scope.close()
            except Exception:
                pass
            self.scope = None

        self._log_msg("Scanning for Tektronix scopes...")
        found = scan_scopes()
        if not found:
            self._status_var.set("No Tektronix scope found")
            self._log_msg("No Tektronix scope found on VISA bus.")
            self._set_controls_state(False)
            return

        resource, idn = found[0]
        if len(found) > 1:
            self._log_msg(f"Multiple scopes found ({len(found)}); using first: {resource}")

        self.scope = ScopeController()
        try:
            idn = self.scope.connect(resource)
        except Exception as e:
            self._status_var.set(f"Connect failed: {e}")
            self._log_msg(f"Connect failed: {e}")
            self.scope = None
            self._set_controls_state(False)
            return

        self._status_var.set(idn)
        self._log_msg(f"Connected: {idn}")
        self._set_controls_state(True)
        self._sync_controls_from_scope()

    def _sync_controls_from_scope(self):
        """Read current scope state and update dropdowns to match."""
        try:
            tb = self.scope.get_timebase()
            self._time_var.set(_format_time(_closest(TIMEBASE_VALUES, tb)))
        except Exception as e:
            self._log_msg(f"Could not read time base: {e}")
        for ch in CHANNELS:
            try:
                v = self.scope.get_channel_scale(ch)
                self._ch_scale_var[ch].set(_format_volts(_closest(VOLTS_PER_DIV_VALUES, v)))
            except Exception as e:
                self._log_msg(f"Could not read CH{ch} scale: {e}")
            try:
                p = self.scope.get_channel_probe(ch)
                closest_probe = min(PROBE_VALUES, key=lambda x: abs(x - p))
                self._ch_probe_var[ch].set(f"{closest_probe}X")
            except Exception as e:
                self._log_msg(f"Could not read CH{ch} probe: {e}")
            try:
                on = self.scope.get_channel_display(ch)
                self._ch_enable[ch].set(on)
                self._lines[ch].set_visible(on)
            except Exception as e:
                self._log_msg(f"Could not read CH{ch} display state: {e}")
        self._refresh_legend()
        self._canvas.draw_idle()

    def _set_controls_state(self, enabled: bool):
        state = "normal" if enabled else "disabled"
        ro_state = "readonly" if enabled else "disabled"
        self._btn_read.config(state=state)
        self._time_cb.config(state=ro_state)
        for ch in CHANNELS:
            self._ch_scale_cb[ch].config(state=ro_state)
            self._ch_probe_cb[ch].config(state=ro_state)

    # ----------------------------------------------------- Control events ---

    def _on_timebase_changed(self, _event=None):
        if self.scope is None:
            return
        label = self._time_var.get()
        idx = [_format_time(t) for t in TIMEBASE_VALUES].index(label)
        try:
            self.scope.set_timebase(TIMEBASE_VALUES[idx])
            self._log_msg(f"Time/div set to {label}")
        except Exception as e:
            self._log_msg(f"set_timebase failed: {e}")

    def _on_channel_scale_changed(self, channel: int):
        if self.scope is None:
            return
        label = self._ch_scale_var[channel].get()
        idx = [_format_volts(v) for v in VOLTS_PER_DIV_VALUES].index(label)
        try:
            self.scope.set_channel_scale(channel, VOLTS_PER_DIV_VALUES[idx])
            self._log_msg(f"CH{channel} V/div set to {label}")
        except Exception as e:
            self._log_msg(f"set_channel_scale CH{channel} failed: {e}")

    def _on_channel_probe_changed(self, channel: int):
        if self.scope is None:
            return
        label = self._ch_probe_var[channel].get()
        factor = PROBE_VALUES[[f"{p}X" for p in PROBE_VALUES].index(label)]
        try:
            self.scope.set_channel_probe(channel, factor)
            self._log_msg(f"CH{channel} probe set to {label}")
        except Exception as e:
            self._log_msg(f"set_channel_probe CH{channel} failed: {e}")
        # V/div readback typically changes after a probe change (scope rescales
        # the displayed V/div to the new attenuation). Refresh the dropdown.
        try:
            v = self.scope.get_channel_scale(channel)
            self._ch_scale_var[channel].set(
                _format_volts(_closest(VOLTS_PER_DIV_VALUES, v))
            )
        except Exception:
            pass

    def _on_channel_toggled(self, channel: int):
        enabled = self._ch_enable[channel].get()
        self._lines[channel].set_visible(enabled)
        self._refresh_legend()
        self._canvas.draw_idle()
        if self.scope is None:
            return
        try:
            self.scope.set_channel_display(channel, enabled)
            self._log_msg(f"CH{channel} display {'on' if enabled else 'off'}")
        except Exception as e:
            self._log_msg(f"set_channel_display CH{channel} failed: {e}")

    # --------------------------------------------------------- Acquisition --

    def _enabled_channels(self) -> list[int]:
        return [ch for ch in CHANNELS if self._ch_enable[ch].get()]

    def _read_now(self):
        if self.scope is None:
            return
        if self._live_var.get():
            self._log_msg("Read Now ignored while Live is on.")
            return
        channels = self._enabled_channels()
        if not channels:
            self._log_msg("No channels enabled.")
            return
        self._btn_read.config(state="disabled")
        threading.Thread(
            target=self._read_worker, args=(channels,), daemon=True
        ).start()

    def _read_worker(self, channels: list[int]):
        frame: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        try:
            # Let the scope keep running — free-running acquires then CURVE? returns
            # the most recent buffered trace. No single-sequence gymnastics needed
            # for a simple on-demand read.
            self.scope.start_continuous()
            for ch in channels:
                frame[ch] = self.scope.get_waveform(ch)
            self._queue.put(("frame", frame))
        except Exception as e:
            self._queue.put(("error", f"Read failed: {e}"))
        finally:
            self._queue.put(("read_done", None))

    def _on_live_toggled(self):
        if self._live_var.get():
            if self.scope is None:
                self._live_var.set(False)
                return
            self._start_live()
        else:
            self._stop_live()

    def _start_live(self):
        self._live_stop.clear()
        self._btn_read.config(state="disabled")
        self._live_thread = threading.Thread(target=self._live_worker, daemon=True)
        self._live_thread.start()
        self._log_msg("Live acquisition started.")

    def _stop_live(self):
        self._live_stop.set()
        if self._live_thread is not None:
            self._live_thread.join(timeout=2.0)
            self._live_thread = None
        self._btn_read.config(state="normal" if self.scope is not None else "disabled")
        self._log_msg("Live acquisition stopped.")

    def _live_worker(self):
        try:
            self.scope.start_continuous()
        except Exception as e:
            self._queue.put(("error", f"Live start failed: {e}"))
            self._queue.put(("live_died", None))
            return
        while not self._live_stop.is_set():
            channels = self._enabled_channels()
            if not channels:
                if self._live_stop.wait(LIVE_INTERVAL_S):
                    break
                continue
            frame: dict[int, tuple[np.ndarray, np.ndarray]] = {}
            try:
                for ch in channels:
                    if self._live_stop.is_set():
                        break
                    frame[ch] = self.scope.get_waveform(ch)
            except Exception as e:
                self._queue.put(("log", f"Live read error: {e}"))
                if self._live_stop.wait(LIVE_INTERVAL_S):
                    break
                continue
            if frame:
                self._queue.put(("frame", frame))
            if self._live_stop.wait(LIVE_INTERVAL_S):
                break

    # ------------------------------------------------------------- Queue ----

    def _poll_queue(self):
        try:
            while True:
                msg_type, payload = self._queue.get_nowait()
                if msg_type == "frame":
                    self._update_plot(payload)
                elif msg_type == "read_done":
                    if not self._live_var.get():
                        self._btn_read.config(
                            state="normal" if self.scope is not None else "disabled"
                        )
                elif msg_type == "log":
                    self._log_msg(payload)
                elif msg_type == "live_died":
                    self._live_var.set(False)
                    self._live_thread = None
                    self._btn_read.config(
                        state="normal" if self.scope is not None else "disabled"
                    )
                elif msg_type == "error":
                    self._log_msg(f"ERROR: {payload}")
                    messagebox.showerror("Scope error", payload)
                    if not self._live_var.get():
                        self._btn_read.config(
                            state="normal" if self.scope is not None else "disabled"
                        )
        except queue.Empty:
            pass
        self.after(50, self._poll_queue)

    # -------------------------------------------------------------- Plot ----

    def _refresh_legend(self):
        """Rebuild the legend to show only enabled channels."""
        visible = [(self._lines[ch], f"CH{ch}")
                   for ch in CHANNELS if self._ch_enable[ch].get()]
        leg = self._ax.get_legend()
        if visible:
            lines, labels = zip(*visible)
            self._ax.legend(lines, labels, loc="upper right")
        elif leg is not None:
            leg.remove()

    def _update_plot(self, frame: dict[int, tuple[np.ndarray, np.ndarray]]):
        self._last_frame = frame
        for ch in CHANNELS:
            if ch in frame and self._ch_enable[ch].get():
                t, v = frame[ch]
                self._lines[ch].set_data(t, v)
                self._lines[ch].set_visible(True)
            else:
                self._lines[ch].set_visible(self._ch_enable[ch].get())

        # Rescale axes from whatever data is visible.
        any_data = False
        t_min = t_max = 0.0
        v_min = v_max = 0.0
        for ch, (t, v) in frame.items():
            if not self._ch_enable[ch].get() or len(t) == 0:
                continue
            if not any_data:
                t_min, t_max = float(t.min()), float(t.max())
                v_min, v_max = float(v.min()), float(v.max())
                any_data = True
            else:
                t_min = min(t_min, float(t.min()))
                t_max = max(t_max, float(t.max()))
                v_min = min(v_min, float(v.min()))
                v_max = max(v_max, float(v.max()))
        if any_data:
            if t_max > t_min:
                self._ax.set_xlim(t_min, t_max)
            v_span = v_max - v_min
            if v_span <= 0:
                v_span = 1.0
            margin = 0.02 * v_span
            self._ax.set_ylim(v_min - margin, v_max + margin)

        self._canvas.draw_idle()

    # -------------------------------------------------------------- Save ----

    def _save_csv(self):
        if not self._last_frame:
            messagebox.showinfo("No data", "No captured waveform to save yet.")
            return
        channels = [ch for ch in CHANNELS
                    if ch in self._last_frame and self._ch_enable[ch].get()]
        if not channels:
            messagebox.showinfo("No data", "No enabled channels with data.")
            return

        ts = datetime.datetime.now().strftime("%y%m%d_%H%M%S")
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            initialfile=f"scope_{ts}.csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return

        # Use the time axis from the first enabled channel; all channels on this
        # scope share the same time base and sample count.
        t_ref = self._last_frame[channels[0]][0]
        n = len(t_ref)
        with open(path, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["time_s"] + [f"CH{ch}_V" for ch in channels])
            for i in range(n):
                row = [f"{t_ref[i]:.9e}"]
                for ch in channels:
                    _, v = self._last_frame[ch]
                    row.append(f"{v[i]:.6e}" if i < len(v) else "")
                writer.writerow(row)
        self._log_msg(f"Saved → {path}")

    # --------------------------------------------------------------- Log ----

    def _log_msg(self, msg: str):
        self._log.config(state="normal")
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self._log.insert("end", f"[{ts}] {msg}\n")
        self._log.see("end")
        self._log.config(state="disabled")

    # -------------------------------------------------------------- Exit ----

    def _on_close(self):
        if self._live_var.get():
            self._live_stop.set()
            if self._live_thread is not None:
                self._live_thread.join(timeout=2.0)
        if self.scope is not None:
            try:
                self.scope.close()
            except Exception:
                pass
        self.destroy()
