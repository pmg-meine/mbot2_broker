"""Tk owns the main thread. The broker thread owns all live asyncio state."""

import asyncio
import logging
import queue
import threading
import tkinter as tk
from functools import partial
from tkinter import font, messagebox, ttk
from typing import Any

from . import __version__
from .config import Config
from .monitoring import Snapshot
from .protocol import VERSION
from .runtime import monitored_broker, open_link
from .school import Room

NAVY = "#112942"
INK = "#162e48"
MUTED = "#536980"
BG = "#eef3f8"
TEAL = "#00796e"
WHITE = "#ffffff"


def choose_room(rooms: list[Room]) -> str | None:
    """Resolve ambiguity before starting any listeners. There is no default selection."""
    try:
        window = tk.Tk()
    except tk.TclError:
        raise ValueError("Cannot display room selection. Supply --room explicitly.") from None
    window.title("mBot2 Broker · Select classroom")
    ttk.Label(window, text="Multiple local rooms found. Choose one to start the broker.").pack(
        padx=16, pady=16
    )
    choices = tk.Listbox(window, width=88, height=min(len(rooms), 12), exportselection=False)
    for room in rooms:
        choices.insert("end", f"{room.key}   {room.endpoint}   {room.label}")
    choices.pack(fill="both", expand=True, padx=16)
    result = None

    def select() -> None:
        nonlocal result
        if choices.curselection():
            result = rooms[choices.curselection()[0]].key
            window.destroy()

    ttk.Button(window, text="Use selected room", command=select).pack(pady=12)
    window.mainloop()
    return result


class Worker(threading.Thread):
    """Only copy immutable-by-convention snapshots and explicit user actions across threads."""

    def __init__(self, config: Config):
        super().__init__(name="broker")
        self.config = config
        self.commands: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.events: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self.snapshots: queue.Queue[Snapshot] = queue.Queue(maxsize=1)

    def run(self) -> None:
        try:
            asyncio.run(self.serve())
        except Exception as exc:
            self.events.put(
                ("error", f"Startup failed ({type(exc).__name__}). Check configuration and ports.")
            )
        finally:
            self.events.put(("stopped", None))

    async def serve(self) -> None:
        async with monitored_broker(self.config) as dashboard:
            monitor = dashboard.monitor
            previous = None
            while True:
                if monitor.latest and monitor.latest is not previous and not self.snapshots.full():
                    previous = monitor.latest
                    self.snapshots.put_nowait(previous)
                try:
                    command = self.commands.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.05)
                    continue
                if command == "stop" and monitor.broker.sessions.active:
                    self.events.put(("confirm", len(monitor.broker.sessions.active)))
                elif command in ("stop", "confirmed"):
                    return
                elif command == "copy":
                    self.events.put(("clipboard", dashboard.link))
                elif command == "rotate":
                    dashboard.rotate()
                    self.events.put(
                        ("notice", "New secret generated. Earlier links and viewers have been revoked.")
                    )
                elif command == "open":
                    threading.Thread(target=self.open_browser, args=(dashboard.link,), daemon=True).start()

    def open_browser(self, link: str) -> None:
        if not open_link(link):
            self.events.put(("notice", "Unable to open a browser. Use Copy dashboard link."))


def uptime(seconds: int) -> str:
    return f"{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}"


def amount(value: int) -> str:
    if value >= 1_000_000:
        return f"{value/1_000_000:.2f} MB"
    return f"{value/1000:.1f} KB"


class Desktop:
    def __init__(self, root: tk.Tk, config: Config):
        self.root = root
        self.config = config
        self.worker: Worker | None = None
        self.closing = False
        self.qr_window: tk.Toplevel | None = None
        self.stopping = False
        self.values: dict[str, tk.StringVar] = {}
        root.title("mBot2 Broker")
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.family = next(
            (name for name in ("Segoe UI", "Lato", "Helvetica", "DejaVu Sans") if name in font.families()),
            "TkDefaultFont",
        )
        style = ttk.Style(root)
        style.theme_use("clam")
        for name, bg, fg, hover in (
            ("Main", TEAL, WHITE, "#00635d"),
            ("Light", "#e9eff6", INK, "#dbe6f2"),
            ("Stop", "#ffeded", "#9a363b", "#ffdddd"),
        ):
            key = name + ".TButton"
            style.configure(
                key,
                background=bg,
                foreground=fg,
                font=(self.family, 10, "bold"),
                padding=(13, 10),
                borderwidth=0,
                focuscolor=bg,
            )
            style.map(
                key,
                background=[("disabled", "#edf1f5"), ("active", hover)],
                foreground=[("disabled", "#8896a5")],
            )

        compact = root.winfo_screenheight() < 900
        header = tk.Frame(root, bg=NAVY, padx=22, pady=6 if compact else 16)
        header.pack(fill="x")
        mark = tk.Canvas(header, width=42, height=42, highlightthickness=0, bg=NAVY)
        mark.pack(side="left", padx=(0, 12))
        for x, y in ((1, 1), (23, 1), (1, 23), (23, 23)):
            mark.create_rectangle(x, y, x + 17, y + 17, width=0, fill=WHITE if x == y else "#56d9c4")
        title = tk.Frame(header, bg=NAVY)
        title.pack(side="left")
        self.label(title, "mBot2 Broker", 17, WHITE, NAVY, True).pack(anchor="w")
        self.label(title, f"Version {__version__}    /    Protocol {VERSION}", 10, "#b6cade", NAVY).pack(
            anchor="w"
        )
        self.status = self.metric(header, "status", 12, NAVY)
        self.status.pack(side="right")
        self.metric(header, "uptime", 11, NAVY).pack(side="right", padx=20)
        body = tk.Frame(root, bg=BG, padx=18, pady=6 if compact else 16)
        body.pack(fill="both", expand=True)

        location = tk.Frame(body, bg=WHITE, padx=14, pady=4 if compact else 10)
        location.pack(fill="x", pady=(0, 5 if compact else 12))
        if config.room:
            ttk.Button(
                location, text="Show school QR code", style="Light.TButton", command=self.show_qr
            ).pack(side="right")
        name = self.label(location, config.classroom_status, 11, INK, WHITE, True)
        name.configure(wraplength=460, justify="left")
        name.pack(anchor="w")
        if config.mode == "disabled":
            self.label(location, "Unencrypted WS · trusted LAN only", 10, "#9c4600").pack(anchor="w")

        groups = (
            ("Connections", [("browsers", "Browsers"), ("bridges", "iPad bridges"), ("viewers", "Viewers")]),
            (
                "Sessions",
                [
                    ("active", "Active"),
                    ("paired", "Paired"),
                    ("waiting", "Waiting"),
                    ("disconnected", "Reconnecting"),
                ],
            ),
            ("Process", [("cpu", "CPU"), ("memory", "Memory")]),
            (
                "Application traffic",
                [
                    ("rx", "In · KB/s"),
                    ("tx", "Out · KB/s"),
                    ("bytes", "Transferred"),
                    ("messages", "Messages"),
                ],
            ),
        )
        grid = tk.Frame(body, bg=BG)
        grid.pack(fill="x")
        for i, (heading, fields) in enumerate(groups):
            box = tk.Frame(grid, bg=WHITE, padx=14, pady=5 if compact else 12)
            box.grid(
                row=i // 2,
                column=i % 2,
                sticky="nsew",
                padx=(0, 6) if i % 2 == 0 else (6, 0),
                pady=(0, 5 if compact else 12),
            )
            grid.columnconfigure(i % 2, weight=1 if not i % 2 else 2)
            self.label(box, heading, 11, INK, WHITE, True).grid(
                row=0, column=0, columnspan=len(fields), sticky="w", pady=(0, 8)
            )
            for col, (key, name) in enumerate(fields):
                box.columnconfigure(col, weight=1)
                self.metric(box, key, 14).grid(row=1, column=col, sticky="w", padx=(0, 12))
                self.label(box, name, 10, MUTED).grid(row=2, column=col, sticky="w", padx=(0, 12))

        roster = tk.Frame(body, bg=WHITE, padx=14, pady=4 if compact else 10)
        roster.pack(fill="both", expand=True, pady=(0, 5 if compact else 12))
        self.metric(roster, "registered", 10).pack(anchor="w", pady=(0, 8))
        columns = ("Entry", "Status", "Browser", "iPad", "Age", "Messages", "Data")
        style.configure(
            "Roster.Treeview",
            background=WHITE,
            foreground=INK,
            borderwidth=0,
            font=(self.family, 10),
            rowheight=25,
        )
        style.configure(
            "Roster.Treeview.Heading",
            background=BG,
            foreground=MUTED,
            borderwidth=0,
            font=(self.family, 10, "bold"),
        )
        style.map("Roster.Treeview", background=[("selected", TEAL)], foreground=[("selected", WHITE)])
        self.roster = ttk.Treeview(
            roster, columns=columns, show="headings", height=5, selectmode="browse", style="Roster.Treeview"
        )
        for column, width in zip(columns, (105, 114, 75, 65, 75, 88, 84)):
            self.roster.heading(column, text=column, anchor="w")
            self.roster.column(column, width=width)
        scroll = ttk.Scrollbar(roster, command=self.roster.yview)
        scroll.pack(side="right", fill="y")
        self.roster.configure(yscrollcommand=scroll.set)
        self.roster.pack(fill="both", expand=True)
        network = tk.Frame(body, bg=WHITE, padx=14, pady=5 if compact else 12)
        network.pack(fill="both", expand=True)
        for key, label, value in (
            ("browser", "Browser", config.browser.url),
            ("bridge", "Bridge", config.bridge.url),
            ("advertised", "Advertised bridge", config.advertised),
            ("dashboard", "Dashboard", config.dashboard.advertised),
        ):
            row = tk.Frame(network, bg=WHITE)
            row.pack(fill="x", pady=3)
            self.label(row, label, 10, MUTED).pack(side="left")
            field = self.metric(row, key, 10)
            field.configure(wraplength=490, justify="right")
            field.pack(side="right")
            self.values[key].set(value)
        buttons = tk.Frame(body, bg=WHITE, padx=14, pady=5 if compact else 12)
        buttons.pack(fill="x", pady=(1, 0))
        self.actions = []
        for action, label in (
            ("open", "Open dashboard"),
            ("copy", "Copy dashboard link"),
            ("rotate", "Regenerate secret"),
        ):
            button = ttk.Button(
                buttons,
                text=label,
                style="Main.TButton" if action == "open" else "Light.TButton",
                command=partial(self.command, action),
            )
            button.pack(side="left", padx=(0, 8))
            self.actions.append(button)
        self.toggle = ttk.Button(
            buttons, text="Stop broker", style="Stop.TButton", command=self.toggle_running
        )
        self.toggle.pack(side="right", padx=(16, 0))
        self.notice = self.label(body, "", 10, MUTED, BG)
        self.notice.pack(anchor="w", pady=(10, 0))
        self.start()
        self.root.after(70, self.poll)
        root.update_idletasks()
        # Leave space for the taskbar and title bar on small terminal desktops.
        excess = root.winfo_reqheight() + 85 - root.winfo_screenheight()
        if excess > 0:
            self.roster.configure(height=max(1, 5 - (excess + 24) // 25))
            root.update_idletasks()
        root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())

    def show_qr(self) -> None:
        room = self.config.room
        if not room:
            return
        if self.qr_window and self.qr_window.winfo_exists():
            self.qr_window.lift()
            return
        popup = tk.Toplevel(self.root, bg=WHITE, padx=16, pady=12)
        self.qr_window = popup
        popup.title("Schulprofil · " + room.school_name)
        self.label(popup, "Schule einrichten", 16, INK, WHITE, True).pack()
        limit = min(700, popup.winfo_screenheight() - 225, popup.winfo_screenwidth() - 60)
        image = tk.PhotoImage(master=popup, data=room.qr_png(limit))
        code = tk.Label(popup, image=image, bg=WHITE)
        self.qr_image = image
        code.pack()
        explanation = (
            "Mit der iPad-App scannen. Schule, WLAN-Namen und alle Räume prüfen. "
            "Erst danach das Profil speichern oder ersetzen und den Raum auswählen. "
            "Dieser Code koppelt keinen Roboter."
        )
        if self.config.mode == "disabled":
            explanation += " Unverschlüsselt – nur im vertrauenswürdigen Netz verwenden."
        text = self.label(popup, explanation, 11, INK)
        text.configure(wraplength=max(340, image.width()))
        text.pack()
        ttk.Button(popup, text="Schließen", command=popup.destroy).pack(pady=(12, 0))

    def update_roster(self, snapshot: Snapshot) -> None:
        self.values["registered"].set(
            f"Classroom only     {snapshot['registered_browsers']} registered browsers     "
            f"{snapshot['registered_ipads']} registered iPads"
        )
        removed = set(self.roster.get_children())
        for item in snapshot["sessions"] + snapshot["presence"]:
            key = item["name"]
            values = (
                key,
                item["status"].title(),
                item["browser"].title(),
                item["bridge"].title(),
                uptime(item["age"]),
                item["messages"],
                amount(item["bytes"]),
            )
            if key in removed:
                removed.remove(key)
                self.roster.item(key, values=values)
            else:
                self.roster.insert("", "end", iid=key, values=values)
        self.roster.delete(*removed)

    def label(self, parent, text, size, color, bg=WHITE, bold=False):
        return tk.Label(
            parent,
            text=text,
            font=(self.family, size, "bold" if bold else "normal"),
            fg=color,
            bg=bg,
            padx=0,
            pady=0,
        )

    def metric(self, parent, key, size, bg=WHITE):
        self.values[key] = tk.StringVar(value="—")
        widget = self.label(parent, "", size, INK if bg == WHITE else WHITE, bg, True)
        widget.configure(textvariable=self.values[key])
        return widget

    def state(self, name: str, available: bool = False) -> None:
        self.values["status"].set("●  " + name)
        self.status.configure(fg="#69e4c9" if name == "Running" else "#ffca7e")
        for button in self.actions:
            button.configure(state="normal" if available else "disabled")
        self.toggle.configure(
            text="Start broker" if name == "Stopped" else "Stop broker",
            style="Main.TButton" if name == "Stopped" else "Stop.TButton",
            state="disabled" if self.stopping else "normal",
        )

    def start(self) -> None:
        self.notice.configure(text="Starting listeners…")
        self.state("Starting")
        self.worker = Worker(self.config)
        self.worker.start()

    def command(self, action: str) -> None:
        if not self.worker:
            return
        if action == "rotate" and not messagebox.askyesno(
            "Regenerate secret",
            "Revoke all dashboard viewers and links? Student sessions will continue.",
            parent=self.root,
        ):
            return
        self.worker.commands.put(action)

    def toggle_running(self) -> None:
        if not self.worker:
            self.start()
        elif not self.stopping:
            self.stopping = True
            self.state("Stopping")
            self.command("stop")

    def close(self) -> None:
        if self.worker:
            self.closing = True
            self.toggle_running()
        else:
            self.root.destroy()

    def update(self, snapshot: Snapshot) -> None:
        self.update_roster(snapshot)
        for key in (
            "active",
            "paired",
            "waiting",
            "disconnected",
            "browsers",
            "bridges",
            "viewers",
            "messages",
        ):
            self.values[key].set(f"{snapshot[key]:,}")
        self.values["uptime"].set(uptime(snapshot["uptime"]))
        for key in ("rx", "tx"):
            self.values[key].set(f"{snapshot[key]:.2f}")
        self.values["bytes"].set(amount(snapshot["bytes"]))
        self.values["memory"].set(amount(snapshot["memory"]) if snapshot["memory"] is not None else "—")
        self.values["cpu"].set(f'{snapshot["cpu"]:.1f}%' if snapshot["cpu"] is not None else "—")
        if not self.stopping:
            self.state("Running", bool(snapshot["dashboard_url"]))
        if not snapshot["dashboard_url"]:
            self.values["dashboard"].set("Unavailable")
            self.notice.configure(
                text="Dashboard unavailable. Check the bind address and port. Broker is running."
            )
        elif self.notice.cget("text") == "Starting listeners…":
            self.values["dashboard"].set(snapshot["dashboard_url"])
            self.notice.configure(
                text="Dashboard links grant read-only access. Share only with authorized viewers."
            )

    def poll(self) -> None:
        if self.worker and not self.worker.snapshots.empty():
            self.update(self.worker.snapshots.get_nowait())
        while self.worker and not self.worker.events.empty():
            kind, data = self.worker.events.get_nowait()
            if kind == "confirm":
                if messagebox.askyesno(
                    "Stop broker", f"End all active sessions ({data}) and stop the broker?", parent=self.root
                ):
                    self.command("confirmed")
                else:
                    self.closing = self.stopping = False
                    self.state("Running", self.values["dashboard"].get() != "Unavailable")
            elif kind == "clipboard":
                self.root.clipboard_clear()
                self.root.clipboard_append(data)
                self.notice.configure(text="Dashboard link copied. Treat the clipboard contents as a secret.")
            elif kind in ("notice", "error"):
                self.notice.configure(text=data)
            elif kind == "stopped":
                self.worker = None
                if self.closing:
                    self.root.destroy()
                    return
                self.stopping = False
                self.state("Stopped")
                self.roster.delete(*self.roster.get_children())
                for key in self.values.keys() - {"browser", "bridge", "advertised", "dashboard", "status"}:
                    self.values[key].set("—")
                if not str(self.notice.cget("text")).startswith("Startup failed"):
                    self.notice.configure(
                        text="Broker stopped. Starting again creates a new dashboard secret."
                    )
        self.root.after(70, self.poll)


def launch(config: Config) -> int:
    try:
        root = tk.Tk()
    except tk.TclError:
        logging.getLogger(__name__).error("Cannot open a desktop display. Use 'run' for headless operation.")
        return 2
    desktop = Desktop(root, config)
    while True:
        try:
            root.mainloop()
            break
        except KeyboardInterrupt:
            desktop.close()
    return 0
