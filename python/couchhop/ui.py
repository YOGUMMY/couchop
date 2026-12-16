"""A small control window (tkinter, stdlib only)."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import font as tkfont

from . import config, service, util, warp

BG = "#101214"
CARD = "#191c20"
BORDER = "#262b31"
FG = "#e9e7e1"
MUTED = "#8b929c"
COLORS = {"green": "#4ade80", "amber": "#fbbf24", "red": "#f87171"}


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.busy = False
        self.snap: dict = {}

        root.title("couchhop")
        root.configure(bg=BG)
        self._icon_image = None
        try:
            ico = config.asset_path("couchhop.ico")
            if ico.is_file():
                root.iconbitmap(default=str(ico))
            png = config.asset_path("couchhop.png")
            if png.is_file():
                self._icon_image = tk.PhotoImage(file=str(png))
                root.iconphoto(True, self._icon_image)
        except tk.TclError:
            pass
        root.geometry("460x320")
        root.minsize(460, 320)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", root.destroy)

        small = tkfont.Font(family="Segoe UI", size=9)
        body = tkfont.Font(family="Segoe UI", size=10)
        title = tkfont.Font(family="Segoe UI", size=16, weight="bold")
        state_font = tkfont.Font(family="Segoe UI", size=13, weight="bold")

        header = tk.Frame(root, bg=BG)
        header.pack(fill="x", padx=22, pady=(18, 10))
        tk.Label(header, text="couchhop", font=title, bg=BG, fg=FG).pack(side="left")
        tk.Label(header, text=f"v{config.VERSION}", font=small, bg=BG, fg=MUTED).pack(side="right", anchor="s", pady=(0, 4))

        card = tk.Frame(root, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="x", padx=22)
        status_row = tk.Frame(card, bg=CARD)
        status_row.pack(fill="x", padx=16, pady=(14, 6))
        self.dot = tk.Canvas(status_row, width=18, height=18, bg=CARD, highlightthickness=0)
        self.dot_item = self.dot.create_oval(3, 3, 15, 15, fill=COLORS["red"], outline="")
        self.dot.pack(side="left")
        self.state_label = tk.Label(status_row, text="starting…", font=state_font, bg=CARD, fg=FG)
        self.state_label.pack(side="left", padx=(8, 0))

        self.lines = []
        for _ in range(4):
            label = tk.Label(card, text="—", font=body, bg=CARD, fg=MUTED, anchor="w", justify="left")
            label.pack(fill="x", padx=16, pady=1)
            self.lines.append(label)
        tk.Frame(card, bg=CARD, height=8).pack()

        self.note = tk.Label(root, text="", font=small, bg=BG, fg=MUTED, anchor="w")
        self.note.pack(fill="x", padx=24, pady=(10, 4))

        buttons = tk.Frame(root, bg=BG)
        buttons.pack(fill="x", padx=22, pady=(2, 16))
        self.buttons: list[tk.Button] = []
        specs = (
            ("New IP", self._new_ip),
            ("Fix", self._fix),
            ("Wire OpenCode", self._wire),
            ("Quit", self._quit),
        )
        for text, action in specs:
            btn = tk.Button(
                buttons, text=text, command=action, font=body, bg="#22262b", fg=FG,
                activebackground="#2c3238", activeforeground=FG, relief="flat", bd=0,
                highlightthickness=0, padx=12, pady=6, cursor="hand2",
            )
            btn.pack(side="left", padx=(0, 8))
            self.buttons.append(btn)
        self._set_busy(False)

        self._start_fix_if_needed()
        threading.Thread(target=self._poll_loop, daemon=True).start()
        self.root.after(100, self._drain)

    # --- background polling --------------------------------------------------------

    def _poll_loop(self) -> None:
        while True:
            try:
                self.events.put(("snap", service.snapshot()))
            except Exception:
                pass
            threading.Event().wait(2.0)

    def _start_fix_if_needed(self) -> None:
        if util.is_running():
            return
        self.note.configure(text="starting the service…")

        def worker() -> None:
            ok = service.spawn_background()
            self.events.put(("msg", "service started" if ok else "could not start the service — see logs", ok))

        threading.Thread(target=worker, daemon=True).start()

    # --- UI thread -----------------------------------------------------------------

    def _drain(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "snap":
                    self._apply(event[1])
                elif event[0] == "msg":
                    self._done(event[1], bool(event[2]))
                elif event[0] == "close":
                    self.root.destroy()
                    return
        except queue.Empty:
            pass
        self.root.after(100, self._drain)

    def _apply(self, snap: dict) -> None:
        self.snap = snap
        color, label = service.protection_state(snap)
        self.dot.itemconfigure(self.dot_item, fill=COLORS[color])
        self.state_label.configure(text=label)
        self.root.title(f"couchhop — {label}")
        port = snap.get("port")
        warp_line = f"WARP  {snap.get('warp_status', '?')}"
        if snap.get("warp_connected"):
            warp_line += f"  ·  {snap.get('operation_mode', '?')}/{snap.get('tunnel_protocol', '?')} :{snap.get('warp_proxy_port', '?')}"
        exit_line = (f"Exit  {snap['exit_ip']}  ·  /64 {warp.normalize_prefix(snap['exit_ip'])}  ·  warp={snap.get('warp_flag') or '?'}"
                     if snap.get("exit_ip") else "Exit  —")
        age = snap.get("last_hop_age")
        guard_line = (f"Guard  {snap.get('day_hops', 0)} hops today ({snap.get('hops', 0)} total)"
                      f"  ·  last hop {util.fmt_age(age) if age is not None else 'never'}"
                      f"  ·  waiting {snap.get('pending', 0)}")
        if snap.get("backoff_remaining", 0) > 0:
            guard_line += f"  ·  paused {max(1, int(snap['backoff_remaining'] // 60) + 1)}m"
        elif snap.get("waiting_for_back"):
            guard_line += f"  ·  waiting for free messages {int(snap.get('wait_back_remaining', 0))}s"
        wired = snap.get("wired_to") == snap.get("expected_proxy")
        proxy_line = (f"Proxy  127.0.0.1:{port} {'up' if snap.get('proxy_up') else 'down'}"
                      f"  ·  OpenCode service {'wired' if wired else 'not wired'}")
        for label_widget, text in zip(self.lines, (warp_line, exit_line, guard_line, proxy_line)):
            label_widget.configure(text=text)

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for btn in self.buttons:
            btn.configure(state=state)

    def _run_action(self, label: str, work) -> None:
        if self.busy:
            return
        self.busy = True
        self._set_busy(True)
        self.note.configure(text=f"{label}…", fg=MUTED)

        def worker() -> None:
            try:
                text, ok = work()
            except Exception as exc:
                text, ok = f"{label} failed: {exc}", False
            self.events.put(("msg", text, ok))

        threading.Thread(target=worker, daemon=True).start()

    def _done(self, text: str, ok: bool) -> None:
        self.busy = False
        self._set_busy(False)
        self.note.configure(text=text, fg=FG if ok else COLORS["red"])

    # --- actions -------------------------------------------------------------------

    def _new_ip(self) -> None:
        def work() -> tuple[str, bool]:
            _, new = service.manual_hop()
            return (f"new address: {new}" if new else "no fresh address — see logs"), bool(new)

        self._run_action("getting a new address (this takes a few seconds)", work)

    def _fix(self) -> None:
        def work() -> tuple[str, bool]:
            if not util.is_running() and not service.spawn_background():
                return "could not start the service — see logs", False
            if util.is_paused():
                return "a hop is already in progress — hold on", True
            ok = warp.ensure_connected()
            return ("service running, WARP connected" if ok else "WARP did not reconnect — see logs"), ok

        self._run_action("fixing", work)

    def _wire(self) -> None:
        def work() -> tuple[str, bool]:
            ok, message = service.wire(config.PROXY_PORT)
            return message, ok

        self._run_action("wiring OpenCode", work)

    def _quit(self) -> None:
        if self.busy:
            return
        self.busy = True
        self._set_busy(True)
        self.note.configure(text="stopping…", fg=MUTED)

        def worker() -> None:
            try:
                ok = service.stop()
            except Exception as exc:
                ok = False
                self.events.put(("msg", f"could not stop the service: {exc}", False))
                return
            if ok:
                self.events.put(("close",))
            else:
                self.events.put((
                    "msg",
                    "could not stop — OpenCode wiring could not be removed; service kept running — see logs",
                    False,
                ))

        threading.Thread(target=worker, daemon=True).start()


def main() -> int:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"couchhop: could not open the window: {exc}")
        return 1
    App(root)
    root.mainloop()
    return 0
