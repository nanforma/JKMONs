#!/usr/bin/env python3
"""
JKMONs - GTK3 desktop monitor for JK BMS (connection and monitor in one window).
Interface languages: English (default), Ukrainian, Russian - dropdown on the connection tab.

    python3 jkmon_gtk.py              # normal start
    python3 jkmon_gtk.py --selftest   # check that all libraries are installed

Needs system packages:  sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 bluez
and Python packages:    bleak, dbus-fast
"""
import json
import logging
import re
import sys
import threading
from pathlib import Path


def selftest() -> int:
    problems = []
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk  # noqa: F401
        import cairo  # noqa: F401
    except Exception as e:  # noqa: BLE001
        problems.append(f"GTK3 / python3-gi / python3-gi-cairo: {e!r}\n"
                        "  -> sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0")
    for mod in ("bleak", "dbus_fast", "jkcore", "blepair", "i18n"):
        try:
            __import__(mod)
        except Exception as e:  # noqa: BLE001
            problems.append(f"{mod}: {e!r}")
    if problems:
        print("SELFTEST FAILED:\n" + "\n".join(problems))
        return 1
    print("SELFTEST OK")
    return 0


if "--selftest" in sys.argv:
    sys.exit(selftest())

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gio, Gtk, Pango  # noqa: E402

try:
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf  # noqa: E402
except Exception:  # noqa: BLE001
    GdkPixbuf = None

import i18n  # noqa: E402
import jkcore  # noqa: E402
from i18n import tr  # noqa: E402

VERSION = "1.4.0"
WEBSITE = "https://github.com/nanforma/JKMONs"
CONFIG = Path.home() / ".config" / "jkmon" / "config.json"
log = logging.getLogger("jkmon.gui")
LOGFILE = Path.home() / ".cache" / "jkmon" / "jkmon.log"

CSS = b"""
.card { background-color: alpha(@theme_fg_color, 0.06); border-radius: 12px; padding: 12px 14px; }
.card.drop-card { box-shadow: inset 0 0 0 2px #4da3ff; }
.card.dragging { box-shadow: inset 0 0 0 2px alpha(@theme_fg_color, 0.4); }
.grip { font-size: 18px; opacity: 0.22; padding: 0 2px; }
.cardtitle { font-size: 9pt; font-weight: 600; opacity: 0.6; }
.big { font-size: 26pt; font-weight: 700; }
.sub { opacity: 0.65; font-size: 9.5pt; }
.cellcard { background-color: alpha(@theme_fg_color, 0.07); border-radius: 10px; padding: 8px 10px; }
.cellv { font-size: 15pt; font-weight: 600; }
.cell-max { box-shadow: inset 0 0 0 1px #f5a524; }
.cell-min { box-shadow: inset 0 0 0 1px #4da3ff; }
levelbar block { min-height: 6px; border-radius: 3px; }
levelbar block.filled { background-color: #3ecf8e; }
levelbar block.empty { background-color: alpha(@theme_fg_color, 0.12); }
.cell-max levelbar block.filled { background-color: #f5a524; }
.cell-min levelbar block.filled { background-color: #4da3ff; }
.soc-mid levelbar block.filled { background-color: #f5a524; }
.soc-low levelbar block.filled { background-color: #f4564a; }
.errbox { border-radius: 12px; padding: 8px 14px; }
.errbox.ok { background-color: alpha(#3ecf8e, 0.18); }
.errbox.bad { background-color: alpha(#f4564a, 0.25); }
.errbox.warn { background-color: alpha(#f5a524, 0.25); }
.errbox.info { background-color: alpha(#4da3ff, 0.18); }
.chip { border-radius: 8px; padding: 3px 10px; background-color: alpha(@theme_fg_color, 0.08); }
.chip.on { background-color: alpha(#3ecf8e, 0.25); }
.chip.warn { background-color: alpha(#f5a524, 0.30); }
.chip.off { background-color: alpha(#f4564a, 0.25); }
flowboxchild, flowboxchild:focus, flowboxchild:selected { outline: none; outline-width: 0; box-shadow: none; background: none; }
.pos { color: #2fa36f; }
.neg { color: #d98a0b; }
"""

def load_icon_list():
    """The app icon in several sizes (rendered from jkmon.svg): panels pick the size they need from the window's icon list."""
    if GdkPixbuf is None:
        return []
    here = Path(__file__).resolve().parent
    sizes = (16, 22, 24, 32, 48, 64, 128, 256, 512)
    icons = []
    svg = here / "jkmon.svg"
    if svg.exists():
        for size in sizes:
            try:
                icons.append(GdkPixbuf.Pixbuf.new_from_file_at_scale(str(svg), size, size, True))
            except GLib.Error:  # no SVG loader (librsvg) installed: use the PNG below
                icons = []
                break
    if icons:
        return icons
    for p in (here / "jkmon.png", Path("/usr/share/pixmaps/jkmons.png")):
        if p.exists():
            try:
                base = GdkPixbuf.Pixbuf.new_from_file(str(p))
            except GLib.Error:
                continue
            return [base.scale_simple(s, s, GdkPixbuf.InterpType.BILINEAR) for s in (16, 24, 32, 48, 64, 128, 256)] + [base]
    return []


ICONS = load_icon_list()
GREY, AMBER, GREEN, RED = "#999999", "#f5a524", "#3ecf8e", "#f4564a"


def cairo_gradient(x0, x1, charging):
    import cairo
    g = cairo.LinearGradient(x0, 0, x1, 0)
    cols = ((0.12, 0.64, 1.0), (0.24, 0.81, 0.56)) if charging else ((0.96, 0.65, 0.14), (0.96, 0.34, 0.29))
    if not charging:
        cols = cols[::-1]  # the intense colour is at the far (left) end
    g.add_color_stop_rgb(0, *cols[0])
    g.add_color_stop_rgb(1, *cols[1])
    return g


def status_info(status: str):
    """(translated text, dot colour) for a worker status; evaluated at call time so it follows the language."""
    table = {
        "starting": (tr("Starting…"), GREY),
        "scanning": (tr("Searching for BMS…"), AMBER),
        "pairing": (tr("Pairing…"), AMBER),
        "connecting": (tr("Connecting…"), AMBER),
        "connected": (tr("Connected"), GREEN),
        "offline": (tr("No connection, retrying…"), RED),
        "pin_error": (tr("PIN rejected"), RED),
    }
    return table.get(status, (status, GREY))


def load_config() -> dict:
    try:
        return json.loads(CONFIG.read_text())
    except Exception:  # noqa: BLE001
        return {}


def save_config(cfg: dict):
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps(cfg))
    except Exception:  # noqa: BLE001
        pass


def dur(s: int) -> str:
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    if d:
        return tr("{d} d {h} h {m} min").format(d=d, h=h, m=m)
    return tr("{h} h {m} min").format(h=h, m=m)


def label(text="", xalign=0.0, css=None, markup=False, **kw):
    lb = Gtk.Label(xalign=xalign, **kw)
    if markup:
        lb.set_markup(text)
    else:
        lb.set_text(text)
    if css:
        for c in css.split():
            lb.get_style_context().add_class(c)
    return lb


def system_monospace_font():
    """(family, size in pt) of the desktop's monospace font setting (GNOME / Cinnamon / MATE), or None."""
    source = Gio.SettingsSchemaSource.get_default()
    for schema in ("org.gnome.desktop.interface", "org.cinnamon.desktop.interface", "org.mate.interface"):
        try:
            found = source.lookup(schema, True) if source else None
            if found is None or not found.has_key("monospace-font-name"):
                continue
            name = Gio.Settings.new(schema).get_string("monospace-font-name")
            desc = Pango.FontDescription.from_string(name)
            family = (desc.get_family() or "").split(",")[0].strip()
            if family:
                return family, (desc.get_size() / Pango.SCALE) or 10
        except Exception:  # noqa: BLE001 - fall back to the generic monospace font
            continue
    return None


def card(title: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    box.get_style_context().add_class("card")
    box.pack_start(label(title.upper(), css="cardtitle"), False, False, 0)
    return box


def set_class(widget, name: str, on: bool):
    ctx = widget.get_style_context()
    if on:
        ctx.add_class(name)
    else:
        ctx.remove_class(name)


class KV(Gtk.Grid):
    """Two-column table 'name ... value' that updates in place."""

    def __init__(self):
        super().__init__(column_spacing=14, row_spacing=4)
        self.items = []

    def set_rows(self, rows):
        if len(rows) != len(self.items):
            for ch in self.get_children():
                self.remove(ch)
            self.items = []
            for i in range(len(rows)):
                k = label(css="sub")
                v = label(xalign=1.0, hexpand=True)
                self.attach(k, 0, i, 1, 1)
                self.attach(v, 1, i, 1, 1)
                self.items.append((k, v))
            self.show_all()
        for (k, v), (a, b) in zip(self.items, rows):
            k.set_text(a)
            v.set_text(str(b))


class CellWidget(Gtk.Box):
    def __init__(self, n: int):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.get_style_context().add_class("cellcard")
        self.set_size_request(92, -1)  # stable card width, independent of the digits shown
        top = Gtk.Box(spacing=6)
        top.pack_start(label(tr("#{n}").format(n=n), css="sub"), False, False, 0)
        self.res = label(css="sub", xalign=1.0, hexpand=True)
        top.pack_start(self.res, True, True, 0)
        self.pack_start(top, False, False, 0)
        self.volt = label(css="cellv")
        self.pack_start(self.volt, False, False, 0)
        self.bar = Gtk.LevelBar()
        for name in ("low", "high", "full"):
            self.bar.remove_offset_value(name)
        self.bar.set_min_value(0)
        self.bar.set_max_value(1)
        self.pack_start(self.bar, False, False, 0)


# Battery chemistry: nominal cell voltage (for the load bar scale) and the cell voltage -> bar fill curve.
# The curve points are (cell volts, fill 0..1). LiFePO4 is flat, so a linear scale would leave a healthy cell
# at about 70%. LiFePO4: empty 2.5 V, plateau 3.2-3.3 V, rest voltage after charging 3.35-3.45 V, full 3.6-3.65 V.
# LTO: empty 1.5 V, plateau 2.2-2.4 V, full 2.8 V. NMC/NCA: empty 3.0 V, nominal 3.6-3.7 V, full 4.2 V.
# Above the last point the bar stays full.
CHEMISTRIES = {
    "lifepo4": ("LiFePO4", 3.2, ((2.50, 0.00), (3.00, 0.05), (3.20, 0.20), (3.30, 0.50), (3.40, 0.80),
                                 (3.50, 0.90), (3.65, 1.00))),
    "lto": ("LTO", 2.3, ((1.50, 0.00), (1.90, 0.05), (2.10, 0.20), (2.25, 0.50), (2.35, 0.75),
                         (2.50, 0.90), (2.80, 1.00))),
    "nmc": ("NMC/NCA", 3.6, ((3.00, 0.00), (3.30, 0.05), (3.50, 0.20), (3.60, 0.35), (3.70, 0.50),
                             (3.80, 0.65), (3.90, 0.78), (4.00, 0.88), (4.10, 0.95), (4.20, 1.00))),
}
DEFAULT_CHEM = "lifepo4"


def nominal_pack_volts(d: dict, chem: str) -> float:
    """Nominal pack voltage for the chosen chemistry (cells x nominal cell volts, e.g. 4S LiFePO4 = 12.8 V).
    If the cells are far outside that chemistry's voltage range, the measured pack voltage is used."""
    _name, nominal, curve = CHEMISTRIES.get(chem, CHEMISTRIES[DEFAULT_CHEM])
    avg_cell = d["pack_v"] / max(1, d["cell_count"])
    if curve[0][0] - 0.1 <= avg_cell <= curve[-1][0] + 0.05:
        return d["cell_count"] * nominal
    return d["pack_v"]


def cell_fill(v: float, chem: str) -> float:
    curve = CHEMISTRIES.get(chem, CHEMISTRIES[DEFAULT_CHEM])[2]
    if v <= curve[0][0]:
        return 0.0
    for (v0, f0), (v1, f1) in zip(curve, curve[1:]):
        if v <= v1:
            return f0 + (f1 - f0) * (v - v0) / (v1 - v0)
    return 1.0


class GtkLogHandler(logging.Handler):
    def __init__(self, buffer: Gtk.TextBuffer):
        super().__init__()
        self.buffer = buffer
        self.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))

    def emit(self, record):
        GLib.idle_add(self._append, self.format(record) + "\n")

    def _append(self, text):
        self.buffer.insert(self.buffer.get_end_iter(), text)
        lines = self.buffer.get_line_count()
        if lines > 300:
            self.buffer.delete(self.buffer.get_start_iter(), self.buffer.get_iter_at_line(lines - 300))
        return False


# Cards below the error plaque can be rearranged by dragging. Rows keep their cards (a card can only swap
# with another card of its own row), but the rows themselves can swap places.
DEFAULT_LAYOUT = [["cells", "state"], ["capacity", "lifetime", "device"], ["load"]]
WIDE_CARDS = {"cells"}  # takes two of the three equal columns
DND_TARGET = "application/x-jkmons-card"


def valid_layout(layout) -> bool:
    try:
        return sorted(sorted(r) for r in layout) == sorted(sorted(r) for r in DEFAULT_LAYOUT)
    except TypeError:
        return False


class App(Gtk.Window):
    def __init__(self):
        super().__init__(title="JKMONs")
        if ICONS:
            self.set_icon_list(ICONS)
        self.cfg = load_config()
        w, h = self.cfg.get("win_size", [1000, 780])
        self.set_default_size(max(600, min(int(w), 4000)), max(400, min(int(h), 3000)))
        if self.cfg.get("win_max"):
            self.maximize()
        i18n.set_lang(self.cfg.get("lang", i18n.DEFAULT))
        self.worker = None
        self.devices = {}
        saved_layout = self.cfg.get("layout")
        self.layout = [list(r) for r in (saved_layout if valid_layout(saved_layout) else DEFAULT_LAYOUT)]
        self.drag_name = None
        self.chem = self.cfg.get("chem", DEFAULT_CHEM)
        if self.chem not in CHEMISTRIES:
            self.chem = DEFAULT_CHEM
        self.bar_scale = None  # watts that fill the load bar (100%): 1C power, set from the first reading
        self.bar_value = 0.0
        self.err_msgs = []      # status messages shown one at a time in the plaque
        self.err_idx = 0
        self.err_warn = False
        self.err_logged = frozenset()
        self.last_data = None
        self.cell_widgets = []
        self.chips_key = None
        self.scanning = False
        self.status = (None, None)  # (worker status or None, optional text override)
        self.body = None
        self.closing = set()  # worker threads that are shutting down in the background
        self.exit_workers = []
        self.auto_switched = False

        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), prov,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.log_buffer = Gtk.TextBuffer()
        self.log_handler = GtkLogHandler(self.log_buffer)
        self.log_buffer.connect("changed", self.scroll_log)

        self.build_header()
        self.build_body()

        saved = self.cfg.get("address")
        if saved:
            self.devices[saved] = {"name": self.cfg.get("name", ""), "rssi": None, "ffe0": False}
            self.render_devices(select=saved)

        self.connect("delete-event", self.on_delete)
        self.connect("destroy", self.on_destroy)
        GLib.timeout_add(500, self.tick)
        GLib.timeout_add_seconds(3, self.rotate_err)

    # ------------------------------------------------------------ header / language
    def build_header(self):
        hb = Gtk.HeaderBar()
        hb.set_show_close_button(True)
        hb.set_title("JKMONs")
        self.stop_btn = Gtk.Button()
        self.stop_btn.connect("clicked", lambda *_: self.stop_worker())
        self.stop_btn.set_no_show_all(True)
        hb.pack_start(self.stop_btn)
        self.status_lbl = label("")
        self.status_lbl.set_margin_end(14)
        hb.pack_end(self.status_lbl)
        self.set_titlebar(hb)
        self.set_status(*self.status)

    def on_chem_changed(self, combo):
        cid = combo.get_active_id()
        if cid in CHEMISTRIES and cid != self.chem:
            self.chem = cid
            self.cfg["chem"] = cid
            save_config(self.cfg)
            self.bar_scale = None  # the load bar scale depends on the nominal cell voltage; recalculated on the next reading

    def on_about(self, *_):
        dlg = Gtk.AboutDialog(transient_for=self, modal=True)
        dlg.set_program_name("JKMONs")
        dlg.set_version(VERSION)
        dlg.set_comments(tr("Bluetooth monitor for JK BMS (read-only)") + "\n" + tr("Tested with JK_B2A8S20P"))
        dlg.set_license_type(Gtk.License.GPL_3_0_ONLY)
        dlg.set_website(WEBSITE)
        dlg.set_website_label(tr("Project page on GitHub"))
        if ICONS:
            dlg.set_logo(min(ICONS, key=lambda p: abs(p.get_width() - 128)))  # about 128 px
        dlg.run()
        dlg.destroy()

    def on_lang_changed(self, combo):
        code = combo.get_active_id()
        if not code or code == i18n.get_lang():
            return
        i18n.set_lang(code)
        self.cfg["lang"] = code
        save_config(self.cfg)
        # rebuild after this handler returns: the rebuild destroys the combo box that fired the signal
        GLib.idle_add(self.relocalize)

    def relocalize(self):
        """Rebuild the window body in the new language, keeping what the user typed and the current tab."""
        tab = self.stack.get_visible_child_name()
        addr, pin = self.addr_entry.get_text(), self.pin_entry.get_text()
        model, it = self.tree.get_selection().get_selected()
        selected = model[it][1] if it else None

        self.remove(self.body)
        self.body.destroy()
        self.cell_widgets = []
        self.chips_key = None
        self.build_body()

        self.addr_entry.set_text(addr)
        self.pin_entry.set_text(pin)
        self.render_devices(select=selected)
        if self.scanning:
            self.spinner.start()
            self.scan_info.set_text(tr("scanning for 8 seconds…"))
        self.show_all()
        self.stack.set_visible_child_name(tab)
        self.set_status(*self.status)
        self.update_toolbar()
        if self.last_data is not None:
            self.update_monitor(self.last_data, record=False)
        else:
            self.refresh_placeholder()
        return False

    def build_body(self):
        """Tabs are a plain Gtk.StackSwitcher without custom CSS: every GTK theme draws them in its own style."""
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.body = outer
        self.add(outer)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_titled(self.build_connect_page(), "connect", tr("Connection"))
        self.stack.add_titled(self.build_monitor_page(), "monitor", tr("Monitor"))

        self.log_view = Gtk.TextView(buffer=self.log_buffer, editable=False, monospace=True,
                                     wrap_mode=Gtk.WrapMode.WORD_CHAR)
        mono = system_monospace_font()  # the log uses the desktop's own monospace font
        if mono:
            fprov = Gtk.CssProvider()
            fprov.load_from_data(('textview { font-family: "%s"; font-size: %spt; }'
                                  % (mono[0].replace('"', ""), mono[1])).encode())
            self.log_view.get_style_context().add_provider(fprov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.log_view.set_left_margin(8)
        self.log_view.set_top_margin(6)
        sw = Gtk.ScrolledWindow()
        sw.set_shadow_type(Gtk.ShadowType.IN)
        sw.add(self.log_view)
        logpage = Gtk.Box()
        logpage.set_margin_start(16)
        logpage.set_margin_end(16)
        logpage.set_margin_top(10)
        logpage.set_margin_bottom(16)
        logpage.pack_start(sw, True, True, 0)
        self.stack.add_titled(logpage, "log", tr("Log"))

        switcher = Gtk.StackSwitcher()
        switcher.set_stack(self.stack)
        switcher.set_homogeneous(True)
        switcher.set_halign(Gtk.Align.CENTER)
        switcher.set_margin_top(12)
        switcher.set_margin_bottom(6)
        outer.pack_start(switcher, False, False, 0)
        outer.pack_start(self.stack, True, True, 0)

    def update_toolbar(self):
        running = self.worker is not None
        # the previous session may still be closing in the background; a new one can be started meanwhile
        closing = bool(self.closing)
        self.stop_btn.set_label(tr("Disconnect"))
        self.stop_btn.set_sensitive(running)
        if running or closing:
            self.stop_btn.show()
        else:
            self.stop_btn.hide()
        self.connect_btn.set_sensitive(not running)
        self.demo_btn.set_sensitive(not running)
        self.scan_btn.set_sensitive(not running and not self.scanning)

    def scroll_log(self, buf):
        view = getattr(self, "log_view", None)
        if view is not None:
            view.scroll_to_iter(buf.get_end_iter(), 0.0, False, 0, 0)

    # ------------------------------------------------------------ connect page
    def build_connect_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("start", "end"):
            getattr(page, f"set_margin_{side}")(28)
        page.set_margin_top(20)
        page.set_margin_bottom(28)

        title = GLib.markup_escape_text(tr("Connect to JK BMS"))
        head = Gtk.Box(spacing=10)
        head.pack_start(label(f'<span size="x-large" weight="bold">{title}</span>', markup=True, hexpand=True),
                        True, True, 0)
        self.lang_combo = Gtk.ComboBoxText()
        for code, name in i18n.LANGS:
            self.lang_combo.append(code, name)
        self.lang_combo.set_active_id(i18n.get_lang())
        self.lang_combo.set_tooltip_text(tr("Language"))
        self.lang_combo.set_valign(Gtk.Align.CENTER)
        self.lang_combo.connect("changed", self.on_lang_changed)
        head.pack_end(self.lang_combo, False, False, 0)
        about_btn = Gtk.Button()
        about_btn.set_image(Gtk.Image.new_from_icon_name("dialog-information-symbolic", Gtk.IconSize.BUTTON))
        about_btn.set_size_request(34, 34)  # square, as high as the language box
        about_btn.set_valign(Gtk.Align.CENTER)
        about_btn.set_tooltip_text(tr("About"))
        about_btn.connect("clicked", self.on_about)
        head.pack_end(about_btn, False, False, 0)
        self.chem_combo = Gtk.ComboBoxText()
        for cid, (name, _v, _c) in CHEMISTRIES.items():
            self.chem_combo.append(cid, name)
        self.chem_combo.set_active_id(self.chem)
        self.chem_combo.set_tooltip_text(tr("Battery type"))
        self.chem_combo.set_valign(Gtk.Align.CENTER)
        self.chem_combo.connect("changed", self.on_chem_changed)
        head.pack_end(self.chem_combo, False, False, 0)
        page.pack_start(head, False, False, 0)
        page.pack_start(label(tr("Before connecting, close the JK app on your phone and turn off Bluetooth on it: "
                                 "the BMS accepts only one connection."), css="sub", wrap=True), False, False, 0)

        srow = Gtk.Box(spacing=8)
        self.scan_btn = Gtk.Button(label=tr("Find devices"))
        self.scan_btn.set_image(Gtk.Image.new_from_icon_name("system-search-symbolic", Gtk.IconSize.BUTTON))
        self.scan_btn.set_always_show_image(True)
        self.scan_btn.connect("clicked", self.on_scan)
        srow.pack_start(self.scan_btn, False, False, 0)
        self.connect_btn = Gtk.Button(label=tr("Connect"))
        self.connect_btn.get_style_context().add_class("suggested-action")
        self.connect_btn.connect("clicked", lambda *_: self.on_connect())
        srow.pack_start(self.connect_btn, False, False, 0)
        self.demo_btn = Gtk.Button(label=tr("Demo"))
        self.demo_btn.connect("clicked", lambda *_: self.start_worker(demo=True))
        srow.pack_end(self.demo_btn, False, False, 0)
        self.spinner = Gtk.Spinner()
        srow.pack_start(self.spinner, False, False, 4)
        self.scan_info = label(css="sub")
        srow.pack_start(self.scan_info, False, False, 0)
        page.pack_start(srow, False, False, 2)

        self.store = Gtk.ListStore(str, str, str)
        self.tree = Gtk.TreeView(model=self.store)
        for i, (title, width) in enumerate(((tr("Name"), 260), (tr("Address"), 180), (tr("Signal"), 90))):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i)
            col.set_min_width(width)
            self.tree.append_column(col)
        sw = Gtk.ScrolledWindow()
        self.tree.connect("row-activated", lambda *_: self.on_connect())
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.set_min_content_height(300)  # about 10 rows, more rows scroll
        sw.set_max_content_height(300)
        sw.set_shadow_type(Gtk.ShadowType.IN)
        sw.add(self.tree)
        page.pack_start(sw, False, False, 0)
        page.pack_start(label(tr("★ marks devices that look like a JK BMS. The name can be anything "
                                 "(for example, JK-B2A8S20P)."), css="sub"), False, False, 0)

        arow = Gtk.Box(spacing=10)
        arow.pack_start(label(tr("Enter the address manually:")), False, False, 0)
        self.addr_entry = Gtk.Entry()
        self.addr_entry.set_width_chars(20)
        self.addr_entry.set_placeholder_text("AA:BB:CC:DD:EE:FF")
        self.addr_entry.set_text(self.cfg.get("address", ""))
        arow.pack_start(self.addr_entry, False, False, 0)
        arow.pack_start(label(tr("(if an address is entered, the list above is ignored)"), css="sub"),
                        False, False, 0)
        page.pack_start(arow, False, False, 0)

        page.pack_start(label("<b>" + GLib.markup_escape_text(tr("PIN (optional)")) + "</b>", markup=True),
                        False, False, 6)
        prow = Gtk.Box(spacing=10)
        self.pin_entry = Gtk.Entry()
        self.pin_entry.set_visibility(False)
        self.pin_entry.set_width_chars(10)
        self.pin_entry.set_text(self.cfg.get("pin_v2", ""))
        prow.pack_start(self.pin_entry, False, False, 0)
        prow.pack_start(label(tr("Usually leave empty. Needed only if the BMS asks for a PIN during pairing."),
                              css="sub"), False, False, 0)
        page.pack_start(prow, False, False, 0)

        return page

    def render_devices(self, select=None):
        keep = select
        if keep is None:
            model, it = self.tree.get_selection().get_selected()
            keep = model[it][1] if it else None
        self.store.clear()
        items = sorted(self.devices.items(), key=lambda kv: (not kv[1]["ffe0"], -(kv[1]["rssi"] or -999)))
        sel_iter = None
        for addr, d in items:
            name = ("★ " if d["ffe0"] else "") + (d["name"] or tr("(no name)"))
            rssi = tr("{v} dBm").format(v=d["rssi"]) if d["rssi"] is not None else "—"
            it = self.store.append([name, addr, rssi])
            if addr == keep:
                sel_iter = it
        if sel_iter is not None:
            self.tree.get_selection().select_iter(sel_iter)

    def on_scan(self, *_):
        if self.scanning:
            return
        self.scanning = True
        self.update_toolbar()
        self.spinner.start()
        self.scan_info.set_text(tr("scanning for 8 seconds…"))

        def work():
            try:
                res, err = jkcore.scan_devices(8.0), None
            except Exception as e:  # noqa: BLE001
                res, err = {}, e
            GLib.idle_add(self.scan_done, res, err)

        threading.Thread(target=work, daemon=True).start()

    def scan_done(self, res, err):
        self.scanning = False
        self.update_toolbar()
        self.spinner.stop()
        if err:
            self.scan_info.set_text("")
            self.message(tr("Search failed: {err}\n\nCheck that Bluetooth is on "
                            "(in a terminal: bluetoothctl power on).").format(err=repr(err)))
        else:
            self.scan_info.set_text(tr("found: {n}").format(n=len(res)))
            self.devices.update(res)
            self.render_devices()
        return False

    def message(self, text, kind=Gtk.MessageType.ERROR):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=kind,
                                buttons=Gtk.ButtonsType.OK, text=text)
        dlg.run()
        dlg.destroy()

    def on_connect(self, *_):
        manual = self.addr_entry.get_text().strip().upper().replace("-", ":")
        model, it = self.tree.get_selection().get_selected()
        if manual:
            if not re.fullmatch(r"([0-9A-F]{2}:){5}[0-9A-F]{2}", manual):
                self.stack.set_visible_child_name("connect")
                self.message(tr("The address must look like this: AA:BB:CC:DD:EE:FF"))
                return
            address = manual
        elif it is not None:
            address = model[it][1]
        else:
            self.stack.set_visible_child_name("connect")
            self.message(tr("Press “Find devices” and pick the BMS in the list, or enter the address manually."),
                         Gtk.MessageType.INFO)
            return
        pin = self.pin_entry.get_text().strip()
        if pin and not pin.isdigit():
            self.stack.set_visible_child_name("connect")
            self.message(tr("The PIN must contain digits only."))
            return
        self.cfg.update(address=address, pin_v2=pin, name=self.devices.get(address, {}).get("name", ""))
        save_config(self.cfg)
        self.start_worker(address=address, pin=pin or None)

    # ------------------------------------------------------------ monitor page
    def build_monitor_page(self):
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for side in ("start", "end", "top", "bottom"):
            getattr(root, f"set_margin_{side}")(16)
        sw.add(root)

        self.mon_stack = Gtk.Stack()
        self.wait_lbl = label("", css="sub", xalign=0.5)
        self.mon_stack.add_named(self.wait_lbl, "empty")
        self.mon_stack.add_named(sw, "data")

        hero = Gtk.Grid(column_spacing=12, column_homogeneous=True)
        root.pack_start(hero, False, False, 0)

        c = card(tr("State of charge (SOC)"))
        self.soc_big = label(css="big", markup=True)
        self.soc_bar = Gtk.LevelBar()
        for name in ("low", "high", "full"):
            self.soc_bar.remove_offset_value(name)
        self.soc_bar.set_min_value(0)
        self.soc_bar.set_max_value(100)
        self.soh_lbl = label(css="sub")
        for w in (self.soc_big, self.soc_bar, self.soh_lbl):
            c.pack_start(w, False, False, 0)
        self.soc_card = c
        hero.attach(c, 0, 0, 1, 1)

        c = card(tr("Voltage"))
        self.volt_big = label(css="big", markup=True)
        self.cellsum_lbl = label(css="sub")
        c.pack_start(self.volt_big, False, False, 0)
        c.pack_start(self.cellsum_lbl, False, False, 0)
        hero.attach(c, 1, 0, 1, 1)

        c = card(tr("Current"))
        self.cur_big = label(css="big", markup=True)
        self.curdir_lbl = label(css="sub")
        c.pack_start(self.cur_big, False, False, 0)
        c.pack_start(self.curdir_lbl, False, False, 0)
        hero.attach(c, 2, 0, 1, 1)

        c = card(tr("Power"))
        self.pow_big = label(css="big", markup=True)
        self.powsub_lbl = label(css="sub")
        c.pack_start(self.pow_big, False, False, 0)
        c.pack_start(self.powsub_lbl, False, False, 0)
        hero.attach(c, 3, 0, 1, 1)

        self.err_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.err_box.get_style_context().add_class("errbox")
        self.err_lbl = label(tr("No errors"), wrap=True)
        self.err_box.pack_start(self.err_lbl, False, False, 0)
        set_class(self.err_box, "ok", True)
        root.pack_start(self.err_box, False, False, 0)

        cards = {}
        c = card(tr("Cells"))
        self.cells_title = c.get_children()[0]
        self.cells_flow = Gtk.FlowBox()
        self.cells_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.cells_flow.set_can_focus(False)
        self.cells_flow.set_homogeneous(True)
        self.cells_flow.set_min_children_per_line(2)
        self.cells_flow.set_max_children_per_line(4)
        self.cells_flow.set_column_spacing(8)
        self.cells_flow.set_row_spacing(8)
        c.pack_start(self.cells_flow, False, False, 4)
        self.delta_lbl = label(markup=True)
        c.pack_start(self.delta_lbl, False, False, 2)
        self.cellstats_lbl = label(css="sub", wrap=True)
        c.pack_start(self.cellstats_lbl, False, False, 0)
        c.set_hexpand(True)
        cards["cells"] = c

        c = card(tr("State"))
        self.chips = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)  # one chip per line, always
        c.pack_start(self.chips, False, False, 0)
        temps_title = label(tr("Temperatures").upper(), css="cardtitle")
        temps_title.set_margin_top(12)  # extra space above, so the title does not stick to the chips
        c.pack_start(temps_title, False, False, 6)
        self.temps_kv = KV()
        c.pack_start(self.temps_kv, False, False, 0)
        cards["state"] = c

        self.cap_kv, self.life_kv, self.dev_kv = KV(), KV(), KV()
        for name, title, kv in (("capacity", tr("Capacity"), self.cap_kv), ("lifetime", tr("Lifetime"), self.life_kv),
                                ("device", tr("Device"), self.dev_kv)):
            c = card(title)
            c.pack_start(kv, False, False, 0)
            cards[name] = c

        c = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        c.get_style_context().add_class("card")
        top = Gtk.Grid(column_homogeneous=True)
        self.load_cur_lbl = label(markup=True)
        self.load_pow_lbl = label(markup=True)
        top.attach(self.load_cur_lbl, 0, 0, 1, 1)
        top.attach(self.load_pow_lbl, 1, 0, 1, 1)
        c.pack_start(top, False, False, 0)
        self.load_bar = Gtk.DrawingArea()
        self.load_bar.set_size_request(-1, 14)
        self.load_bar.connect("draw", self.draw_load_bar)
        c.pack_start(self.load_bar, False, False, 2)
        bot = Gtk.Grid(column_homogeneous=True)
        self.load_state_lbl = label(markup=True)
        self.load_time_lbl = label(markup=True)
        bot.attach(self.load_state_lbl, 0, 0, 1, 1)
        bot.attach(self.load_time_lbl, 1, 0, 1, 1)
        c.pack_start(bot, False, False, 0)
        cards["load"] = c

        # the cards live in draggable event boxes, laid out in rows according to self.layout
        self.cards = cards
        self.card_boxes = {name: self.make_draggable(name, w) for name, w in cards.items()}
        self.rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.pack_start(self.rows_box, False, False, 0)
        self.apply_layout()
        self.refresh_placeholder()
        return self.mon_stack

    # ------------------------------------------------------------ rearranging cards (drag and drop)
    def apply_layout(self):
        for row in self.rows_box.get_children():
            for eb in row.get_children():
                row.remove(eb)
            self.rows_box.remove(row)
        for names in self.layout:
            grid = Gtk.Grid(column_spacing=12, column_homogeneous=True)  # the same 3 equal columns in every row
            col = 0
            for name in names:
                span = 3 if len(names) == 1 else (2 if name in WIDE_CARDS else 1)
                grid.attach(self.card_boxes[name], col, 0, span, 1)
                self.card_boxes[name].show()
                col += span
            self.rows_box.pack_start(grid, False, False, 0)
            grid.show()

    def make_draggable(self, name, widget):
        """The whole card is a drop target; it is picked up only by the grip (≡) at the right of its header."""
        targets = [Gtk.TargetEntry.new(DND_TARGET, Gtk.TargetFlags.SAME_APP, 0)]

        grip = Gtk.EventBox()
        grip.set_visible_window(False)
        grip.add(label("≡", css="grip"))
        grip.set_tooltip_text(tr("Drag to rearrange"))
        grip.drag_source_set(Gdk.ModifierType.BUTTON1_MASK, targets, Gdk.DragAction.MOVE)
        grip.connect("drag-begin", self.on_drag_begin, name)
        grip.connect("drag-data-get", self.on_drag_data_get, name)
        grip.connect("drag-end", self.on_drag_end, name)
        grip.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        grip.connect("enter-notify-event", self.on_grip_cursor, True)
        grip.connect("leave-notify-event", self.on_grip_cursor, False)

        # header row = the card's first line (title, or the current/power line) + the grip on its right
        first = widget.get_children()[0]
        widget.remove(first)
        header = Gtk.Box(spacing=6)
        header.pack_start(first, True, True, 0)
        header.pack_end(grip, False, False, 0)
        widget.pack_start(header, False, False, 0)
        widget.reorder_child(header, 0)

        eb = Gtk.EventBox()
        eb.set_visible_window(False)
        eb.add(widget)
        eb.drag_dest_set(0, targets, Gdk.DragAction.MOVE)
        eb.connect("drag-motion", self.on_drag_motion, name)
        eb.connect("drag-leave", self.on_drag_leave)
        eb.connect("drag-drop", self.on_drag_drop)
        eb.connect("drag-data-received", self.on_drag_received, name)
        return eb

    def on_grip_cursor(self, grip, event, inside):
        """Grab cursor only while the pointer is over a grip. (An event box without its own window shares the
        window of the whole form, so the cursor is switched on enter/leave instead of being set once.)"""
        win = self.get_window()
        if win is not None:
            win.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), "grab") if inside else None)
        return False

    def row_of(self, name):
        for i, names in enumerate(self.layout):
            if name in names:
                return i
        return -1

    def clear_drop_marks(self):
        for w in self.cards.values():
            set_class(w, "drop-card", False)

    def on_drag_begin(self, grip, ctx, name):
        self.drag_name = name
        set_class(self.cards[name], "dragging", True)  # grey frame on the card itself
        try:  # no floating picture: the drag icon is fully transparent
            import cairo
            Gtk.drag_set_icon_surface(ctx, cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1))
        except Exception:  # noqa: BLE001 - the default icon is acceptable
            pass

    def on_drag_data_get(self, eb, ctx, data, info, time, name):
        data.set(Gdk.Atom.intern(DND_TARGET, False), 8, name.encode())

    def on_drag_end(self, grip, ctx, name):
        self.drag_name = None
        set_class(self.cards[name], "dragging", False)
        self.clear_drop_marks()

    def on_drag_motion(self, eb, ctx, x, y, time, name):
        src = self.drag_name
        if src is None:
            return False
        self.clear_drop_marks()
        if src == name:  # dropping a card on itself does nothing
            return False
        if self.row_of(src) == self.row_of(name):  # swap two cards of a row: mark the target card
            set_class(self.cards[name], "drop-card", True)
        else:  # swap two rows: mark the whole target row
            for n in self.layout[self.row_of(name)]:
                set_class(self.cards[n], "drop-card", True)
        Gdk.drag_status(ctx, Gdk.DragAction.MOVE, time)
        return True

    def on_drag_leave(self, eb, ctx, time):
        self.clear_drop_marks()

    def on_drag_drop(self, eb, ctx, x, y, time):
        eb.drag_get_data(ctx, Gdk.Atom.intern(DND_TARGET, False), time)
        return True

    def on_drag_received(self, eb, ctx, x, y, data, info, time, name):
        src = self.drag_name
        ok = bool(src) and src != name
        Gtk.drag_finish(ctx, ok, False, time)
        self.clear_drop_marks()
        if ok:
            GLib.idle_add(self.move_card, src, name)  # rearrange after the drag has fully ended

    def move_card(self, src, dst):
        rs, rd = self.row_of(src), self.row_of(dst)
        if rs < 0 or rd < 0:
            return False
        if rs == rd:
            row = self.layout[rs]
            i, j = row.index(src), row.index(dst)
            row[i], row[j] = row[j], row[i]
        else:
            self.layout[rs], self.layout[rd] = self.layout[rd], self.layout[rs]
        self.apply_layout()
        self.cfg["layout"] = [list(r) for r in self.layout]
        save_config(self.cfg)
        return False

    def refresh_placeholder(self):
        self.wait_lbl.set_text(tr("Waiting for data from the BMS…") if self.worker else tr("Not connected"))
        self.mon_stack.set_visible_child_name("empty")

    def draw_load_bar(self, area, cr):
        """Bidirectional load bar: zero in the middle, charge to the right (blue to green), discharge to the left."""
        w, h = area.get_allocated_width(), area.get_allocated_height()
        fg = area.get_style_context().get_color(Gtk.StateFlags.NORMAL)
        r = h / 2
        mid = w / 2

        def pill(x0, x1):
            cr.new_sub_path()
            cr.arc(x1 - r, r, r, -1.5708, 1.5708)
            cr.arc(x0 + r, r, r, 1.5708, 4.7124)
            cr.close_path()

        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.18)
        pill(0, w)
        cr.fill()
        frac = max(-1.0, min(1.0, self.bar_value / (self.bar_scale or 1.0)))
        if abs(frac) > 0.005:
            x0, x1 = (mid, mid + frac * mid) if frac > 0 else (mid + frac * mid, mid)
            cr.save()
            cr.rectangle(x0, 0, x1 - x0, h)
            cr.clip()
            grad = cairo_gradient(x0, x1, frac > 0)
            cr.set_source(grad)
            pill(0, w)
            cr.fill()
            cr.restore()
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.45)
        cr.set_line_width(1)
        cr.move_to(mid, 0)
        cr.line_to(mid, h)
        cr.stroke()
        return False

    # ------------------------------------------------------------ worker control
    # Rule: nothing on the GTK thread waits for BLE. A worker is stopped with stop_async(); its thread
    # finishes on its own and reports back through worker_done_cb -> on_worker_done (GLib.idle_add).
    def begin_close(self, worker):
        self.closing.add(worker)
        worker.stop_async()

    def worker_done_cb(self, worker):
        GLib.idle_add(self.on_worker_done, worker)  # called from the worker thread

    def on_worker_done(self, worker):
        self.closing.discard(worker)
        if not self.closing and self.worker is None:
            self.set_status(None)
        self.update_toolbar()
        return False

    def start_worker(self, address=None, pin=None, demo=False):
        prev = self.worker
        if prev is not None:
            self.begin_close(prev)
        self.last_data = None
        self.auto_switched = False
        self.bar_scale = None
        self.bar_value = 0.0
        self.worker = jkcore.BmsWorker(address=address, pin=pin, demo=demo, prev=prev,
                                       on_done=self.worker_done_cb)
        self.worker.start()
        self.refresh_placeholder()
        self.update_toolbar()

    def stop_worker(self):
        worker = self.worker
        if worker is None:
            return
        log.info("[TIMING] Disconnect pressed")
        self.worker = None
        self.begin_close(worker)
        self.last_data = None
        self.stack.set_visible_child_name("connect")  # the connection page shows at once
        self.refresh_placeholder()
        self.set_status("starting", "Disconnecting…")
        self.update_toolbar()
        log.info("[TIMING] connection page shown")

    def save_window_state(self, *_):
        """Remember the window size (and maximized state) for the next start."""
        try:
            maximized = self.is_maximized()
            if not maximized:
                self.cfg["win_size"] = list(self.get_size())
            self.cfg["win_max"] = maximized
            save_config(self.cfg)
        except Exception:  # noqa: BLE001
            pass
        return False

    def on_delete(self, *_):
        """Window close button: hide at once, stop sessions in the background, never wait for BLE here."""
        log.info("[TIMING] window close requested")
        self.save_window_state()
        self.hide()
        workers = list(self.closing) + ([self.worker] if self.worker else [])
        self.worker = None
        self.closing.clear()
        for w in workers:
            w.stop_async()
        self.exit_workers = workers
        log.info("[TIMING] window hidden, sessions stopping in background: %d", len(workers))
        return False  # let GTK destroy the window and leave the main loop

    def on_destroy(self, *_):
        Gtk.main_quit()

    # ------------------------------------------------------------ periodic update
    def set_status(self, status, text=None):
        """text is an English message key (translated here) that overrides the standard status text."""
        self.status = (status, text)
        if status is None:
            self.status_lbl.set_text(tr("Not connected"))
            return
        t, color = status_info(status)
        if text == "Disconnecting…":
            t = tr("Disconnecting…")
        self.status_lbl.set_markup(f'<span foreground="{color}">●</span> {GLib.markup_escape_text(t)}')

    def tick(self):
        if not self.worker:
            return True
        snap = self.worker.mon.snapshot()
        self.set_status(snap["status"])
        if snap["status"] == "connected" and not self.auto_switched:
            self.auto_switched = True
            self.stack.set_visible_child_name("monitor")
        dv = snap["device"] or {}
        self.dev_kv.set_rows([(tr("Model"), dv.get("vendor") or "–"), (tr("Hardware"), dv.get("hw") or "–"),
                              (tr("Firmware"), dv.get("sw") or "–"), (tr("Power-ons"), dv.get("power_on", "–")),
                              (tr("Uptime"), dur(dv["uptime_s"]) if dv.get("uptime_s") else "–")])
        d = snap["data"]
        if d is not None and d is not self.last_data:
            self.last_data = d
            self.update_monitor(d)
        return True

    def show_err(self):
        """Show the current message of the status plaque (one line) and colour the plaque."""
        msgs = self.err_msgs
        if msgs:
            self.err_lbl.set_markup(msgs[self.err_idx % len(msgs)])
        else:
            self.err_lbl.set_text(tr("No errors"))
        set_class(self.err_box, "warn", bool(msgs) and self.err_warn)
        set_class(self.err_box, "info", bool(msgs) and not self.err_warn)
        set_class(self.err_box, "ok", not msgs)

    def rotate_err(self):
        if len(self.err_msgs) > 1:
            self.err_idx = (self.err_idx + 1) % len(self.err_msgs)
            self.show_err()
        return True

    def update_monitor(self, d, record=True):
        self.mon_stack.set_visible_child_name("data")
        unit = lambda u: f'<span alpha="60%"> {u}</span>'  # noqa: E731

        self.soc_big.set_markup(f'{d["soc"]}{unit("%")}')
        self.soc_bar.set_value(d["soc"])
        set_class(self.soc_card, "soc-low", d["soc"] < 15)
        set_class(self.soc_card, "soc-mid", 15 <= d["soc"] < 30)
        self.soh_lbl.set_text(f'SOH {d["soh"]}%')

        self.volt_big.set_markup(f'{d["pack_v"]:.2f}{unit(tr("V"))}')
        self.cellsum_lbl.set_text(tr("sum of cells {v:.2f} V").format(v=sum(c["v"] for c in d["cells"])))

        cur = d["current"]
        self.cur_big.set_markup(f'{cur:.2f}{unit(tr("A"))}')
        set_class(self.cur_big, "pos", cur > 0.05)
        set_class(self.cur_big, "neg", cur < -0.05)
        self.curdir_lbl.set_text(tr("charging") if cur > 0.05 else tr("discharging") if cur < -0.05 else tr("idle"))
        self.pow_big.set_markup(f'{d["power"]:.0f}{unit(tr("W"))}')
        self.powsub_lbl.set_text(tr("{v:.1f} / {n:.1f} Ah").format(v=d["cap_remaining"], n=d["cap_nominal"]))

        # Status plaque: the known flags are shown one at a time (rotating every 3 s) so that they take one line.
        # Flags with an unknown meaning are not shown, they are written to the log instead.
        bits = d["error_bits"]
        bitset = frozenset(bits)
        if bitset != self.err_logged:
            if bits:
                names = ", ".join(f"bit {b}: {jkcore.ERROR_NAMES.get(b, 'unknown meaning')}" for b in bits)
                log.info("BMS flags %s (%s)", d["errors_raw"], names)
            else:
                log.info("BMS flags cleared")
            self.err_logged = bitset
        msgs = []
        for bit in bits:
            known = jkcore.ERROR_NAMES.get(bit)
            if known:
                prefix = "ℹ " if bit in jkcore.INFO_BITS else "• "
                msgs.append(prefix + GLib.markup_escape_text(tr(known)))
        self.err_warn = any(b in jkcore.ERROR_NAMES and b not in jkcore.INFO_BITS for b in bits)

        # cells
        cells, st = d["cells"], d["cell_stats"]
        if len(self.cell_widgets) != len(cells):
            for ch in self.cells_flow.get_children():
                self.cells_flow.remove(ch)
            self.cell_widgets = [CellWidget(c["n"]) for c in cells]
            # fixed number of columns: the cards never re-flow into another row when the window is narrowed
            cols = max(1, min(len(cells), 4))
            self.cells_flow.set_min_children_per_line(cols)
            self.cells_flow.set_max_children_per_line(cols)
            for cw in self.cell_widgets:
                self.cells_flow.add(cw)
                cw.get_parent().set_can_focus(False)
            self.cells_flow.show_all()
        for cw, c in zip(self.cell_widgets, cells):
            cw.volt.set_text(tr("{v:.3f} V").format(v=c["v"]))
            cw.res.set_text(tr("{x:.0f} mΩ").format(x=c["r"] * 1000))
            cw.bar.set_value(cell_fill(c["v"], self.chem))
            set_class(cw, "cell-max", c["n"] == st["max_cell"])
            set_class(cw, "cell-min", c["n"] == st["min_cell"] and st["min_cell"] != st["max_cell"])
        self.cells_title.set_text(f'{tr("Cells").upper()} · {d["cell_count"]}S')
        self.delta_lbl.set_markup(
            f'<span alpha="65%">{GLib.markup_escape_text(tr("Voltage difference"))}</span>  '
            f'<span size="large" weight="bold">{GLib.markup_escape_text(tr("{v:.0f} mV").format(v=st["delta"] * 1000))}</span>')
        self.cellstats_lbl.set_text(tr(
            "average {avg:.3f} V · min {min:.3f} V (#{min_cell}) · max {max:.3f} V (#{max_cell})"
        ).format(avg=st["avg"], min=st["min"], min_cell=st["min_cell"], max=st["max"], max_cell=st["max_cell"]))

        # chips
        bal = d["balance_mode"]
        on_off = lambda b: "ON" if b else "OFF"  # noqa: E731
        chips = [(tr("Charge {state}").format(state=on_off(d["chg_mos"])), "on" if d["chg_mos"] else "off"),
                 (tr("Discharge {state}").format(state=on_off(d["dsg_mos"])), "on" if d["dsg_mos"] else "off")]
        if bal:
            key = "Balance: charging {a:.2f} A" if bal == 1 else "Balance: discharging {a:.2f} A"
            chips.append((tr(key).format(a=abs(d["balance_current"])), "warn"))
        else:
            chips.append((tr("Balance: off"), ""))
        if d["heating"]:
            chips.append((tr("Heating {a:.2f} A").format(a=d["heating_current"]), "warn"))
        if d["precharge"]:
            chips.append((tr("Precharge"), "warn"))
        if chips != self.chips_key:
            self.chips_key = chips
            for ch in self.chips.get_children():
                self.chips.remove(ch)
            for text, kind in chips:
                self.chips.pack_start(label(text, css="chip " + kind if kind else "chip"), False, False, 0)
            self.chips.show_all()

        rows = []
        for k, v in d["temps"].items():
            name = "MOSFET" if k == "mos" else tr("Sensor {n}").format(n=k[1:])
            rows.append((name, f"{v:.1f} °C"))
        self.temps_kv.set_rows(rows)

        self.cap_kv.set_rows([(tr("Remaining"), tr("{v:.2f} Ah").format(v=d["cap_remaining"])),
                              (tr("Nominal"), tr("{v:.2f} Ah").format(v=d["cap_nominal"])),
                              (tr("Stored energy"), tr("{v:.2f} kWh").format(v=d["cap_remaining"] * nominal_pack_volts(d, self.chem) / 1000))])
        self.life_kv.set_rows([(tr("Cycles"), d["cycles"]),
                               (tr("Total throughput"), tr("{v:.0f} Ah").format(v=d["cycle_capacity"])),
                               (tr("Run time"), dur(d["runtime_s"]))])

        if not d["sane"]:
            msgs.append("<i>" + GLib.markup_escape_text(tr(
                "Pack voltage does not match the sum of the cells: your firmware may use different field offsets. "
                "Send a screenshot of the JK app.")) + "</i>")
            self.err_warn = True
        self.err_msgs = msgs
        self.show_err()

        # load bar: current, power, status and the estimated time to full / empty
        green, amber = "#3ecf8e", "#f5a524"
        col = green if cur >= -0.05 else amber
        val = lambda t: f'<span size="large" weight="bold" foreground="{col}">{GLib.markup_escape_text(t)}</span>'  # noqa: E731
        self.load_cur_lbl.set_markup(GLib.markup_escape_text(tr("Current (A):")) + " " + val(f"{cur:.2f}"))
        self.load_pow_lbl.set_markup(GLib.markup_escape_text(tr("Power (W):")) + " " + val(f"{d['power']:.1f}"))
        state = tr("Charging") if cur > 0.05 else tr("Discharging") if cur < -0.05 else tr("Idle")
        self.load_state_lbl.set_markup(GLib.markup_escape_text(tr("Status:")) + " " + val(state))
        secs = None
        if cur > 0.05:
            secs = (d["cap_nominal"] - d["cap_remaining"]) / cur * 3600
        elif cur < -0.05:
            secs = d["cap_remaining"] / -cur * 3600
        if secs is not None and 0 <= secs < 100 * 3600:
            t = f"{int(secs) // 3600:02d}:{int(secs) % 3600 // 60:02d}:{int(secs) % 60:02d}"
        else:
            t = "--:--:--"
        self.load_time_lbl.set_markup(GLib.markup_escape_text(tr("Time left:")) + " " + val(t))
        if self.bar_scale is None:  # 100% of the bar = capacity (Ah) x nominal voltage (V) = the 1C power in W
            # Nominal cell voltage of the chosen battery type (LiFePO4 3.2 V: 4S = 12.8 V); the cell count and
            # capacity come from the BMS. If the cells are far outside the type's voltage range, the measured
            # pack voltage is used instead.
            self.bar_scale = (d["cap_nominal"] * nominal_pack_volts(d, self.chem)) or 1000.0
        self.bar_value = d["power"]
        self.load_bar.queue_draw()


def main():
    GLib.set_prgname("jkmons")
    GLib.set_application_name("JKMONs")
    if ICONS:
        Gtk.Window.set_default_icon_list(ICONS)
    app = App()
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(app.log_handler)
    try:
        LOGFILE.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(LOGFILE, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        root.addHandler(fh)
    except Exception:  # noqa: BLE001
        pass
    app.show_all()
    Gtk.main()
    # The window is gone. Give the BLE threads a moment to close the link, then exit.
    for w in app.exit_workers:
        w.join(timeout=1.0)
    log.info("[TIMING] application exit")


if __name__ == "__main__":
    main()
