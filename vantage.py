#!/usr/bin/env python3
"""Lenovo Vantage for Linux - modern GTK interface.

Requirements: python3-gi + GTK 3, xinput, networkmanager, pulseaudio/pipewire-pulse
Authors: Nizam (nizam@europe.com), Lanchon (https://github.com/Lanchon)
"""

import glob
import os
import re
import shutil
import subprocess
import threading

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

APP_ID = "io.github.niizam.Vantage"
ENABLE_FAN_MODE = os.environ.get("VANTAGE_FAN_MODE", "1") == "1"
REFRESH_SECONDS = 5

# --------------------------------------------------------------------------- #
#  Backend helpers
# --------------------------------------------------------------------------- #


def run(cmd, stdin=None):
    """Run a command; return (returncode, stdout)."""
    try:
        p = subprocess.run(
            cmd, input=stdin, text=True, capture_output=True, timeout=60
        )
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def vpc_path(name):
    matches = glob.glob("/sys/bus/platform/devices/VPC2004:*/" + name)
    return matches[0] if matches else None


def vpc_read(name):
    path = vpc_path(name)
    if not path:
        return None
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def vpc_write(name, value):
    path = vpc_path(name)
    if not path:
        return 1
    rc, _ = run(["pkexec", "tee", path], stdin=f"{value}\n")
    return rc


def find_touchpad_id():
    _, out = run(["xinput", "list"])
    for line in out.splitlines():
        if "Touchpad" in line:
            m = re.search(r"id=(\d+)", line)
            if m:
                return m.group(1)
    return None


def read_device_name():
    for name in ("product_version", "product_family", "product_name"):
        try:
            with open(f"/sys/class/dmi/id/{name}") as f:
                value = f.read().strip()
            if value and value.lower() not in ("none", "default string"):
                return value
        except OSError:
            pass
    return "Lenovo laptop"


def read_battery():
    bats = sorted(glob.glob("/sys/class/power_supply/BAT*"))
    if not bats:
        return None
    try:
        with open(bats[0] + "/capacity") as f:
            level = int(f.read().strip())
        with open(bats[0] + "/status") as f:
            status = f.read().strip()
        return level, status
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------- #
#  Features
# --------------------------------------------------------------------------- #


class Feature:
    key = ""
    title = ""
    desc = ""
    section = ""
    icons = ["emblem-system-symbolic"]
    kind = "toggle"
    on_text = "On"
    off_text = "Off"

    def available(self):
        return True

    def read(self):
        raise NotImplementedError

    def write(self, value):
        raise NotImplementedError

    def status_text(self, value):
        if value is None:
            return "Unknown"
        return self.on_text if value else self.off_text


class ConservationMode(Feature):
    key = "conservation"
    title = "Conservation Mode"
    desc = "Limit battery charge to prolong its life"
    section = "Power & Battery"
    icons = ["battery-good-symbolic", "battery-full-symbolic", "battery-symbolic"]
    on_text, off_text = "Limiting charge", "Full charge"

    def available(self):
        return vpc_path("conservation_mode") is not None

    def read(self):
        v = vpc_read("conservation_mode")
        return None if v is None else v == "1"

    def write(self, value):
        return vpc_write("conservation_mode", 1 if value else 0)


class AlwaysOnUSB(Feature):
    key = "usb"
    title = "Always-On USB"
    desc = "Keep USB power output in low-power modes"
    section = "Power & Battery"
    icons = ["media-removable-symbolic", "drive-removable-media-symbolic"]
    on_text, off_text = "Enabled", "Disabled"

    def available(self):
        return vpc_path("usb_charging") is not None

    def read(self):
        v = vpc_read("usb_charging")
        return None if v is None else v == "1"

    def write(self, value):
        return vpc_write("usb_charging", 1 if value else 0)


class FanMode(Feature):
    key = "fan"
    title = "Thermal / Fan Mode"
    desc = "Choose how the system balances noise and cooling"
    section = "Performance"
    icons = ["weather-windy-symbolic", "temperature-symbolic", "applications-system-symbolic"]
    kind = "choice"
    # (label, tooltip, value written to sysfs)
    choices = [
        ("Super Silent", "Super Silent", 0),
        ("Standard", "Standard", 1),
        ("Dust Cleaning", "Dust Cleaning", 2),
        ("Efficient Cooling", "Efficient Thermal Dissipation", 4),
    ]

    def available(self):
        return ENABLE_FAN_MODE and vpc_path("fan_mode") is not None

    def read(self):
        v = vpc_read("fan_mode")
        if v in ("133", "0"):
            return 0
        if v in ("1", "2", "4"):
            return int(v)
        return None

    def write(self, value):
        return vpc_write("fan_mode", value)

    def status_text(self, value):
        for label, _, v in self.choices:
            if v == value:
                return label
        return "Unknown"


class FnLock(Feature):
    key = "fnlock"
    title = "FN Lock"
    desc = "Toggle the primary behavior of the function keys"
    section = "Keyboard & Input"
    icons = ["input-keyboard-symbolic"]
    on_text, off_text = "On", "Off"

    def available(self):
        return vpc_path("fn_lock") is not None

    def read(self):
        # Hardware value is inverted: 1 = Off, 0 = On
        v = vpc_read("fn_lock")
        return None if v is None else v != "1"

    def write(self, value):
        return vpc_write("fn_lock", 0 if value else 1)


class Touchpad(Feature):
    key = "touchpad"
    title = "Touchpad"
    desc = "Enable or disable the built-in touchpad"
    section = "Keyboard & Input"
    icons = ["input-touchpad-symbolic", "input-mouse-symbolic"]
    on_text, off_text = "Enabled", "Disabled"

    def __init__(self):
        self.tid = find_touchpad_id()

    def available(self):
        return self.tid is not None

    def read(self):
        _, out = run(["xinput", "--list-props", self.tid])
        for line in out.splitlines():
            if "Device Enabled" in line:
                return line.split(":")[-1].strip() == "1"
        return None

    def write(self, value):
        rc, _ = run(["xinput", "enable" if value else "disable", self.tid])
        return rc


class Camera(Feature):
    key = "camera"
    title = "Camera"
    desc = "Load or unload the webcam driver"
    section = "Privacy"
    icons = ["camera-web-symbolic", "camera-photo-symbolic"]
    on_text, off_text = "Enabled", "Blocked"

    def available(self):
        rc, _ = run(["modinfo", "-n", "uvcvideo"])
        return rc == 0

    def read(self):
        _, out = run(["lsmod"])
        return "uvcvideo" in out

    def write(self, value):
        rc, _ = run(["pkexec", "modprobe"] + ([] if value else ["-r"]) + ["uvcvideo"])
        return rc


class Microphone(Feature):
    key = "mic"
    title = "Microphone"
    desc = "Mute or unmute the default input device"
    section = "Privacy"
    icons = ["audio-input-microphone-symbolic"]
    on_text, off_text = "Active", "Muted"

    def available(self):
        return shutil.which("pactl") is not None

    def read(self):
        rc, out = run(["pactl", "get-source-mute", "@DEFAULT_SOURCE@"])
        if rc != 0:
            return None
        return "yes" not in out

    def write(self, value):
        rc, _ = run(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "0" if value else "1"])
        return rc


class WiFi(Feature):
    key = "wifi"
    title = "Wi-Fi"
    desc = "Turn the wireless radio on or off"
    section = "Connectivity"
    icons = ["network-wireless-symbolic"]
    on_text, off_text = "Radio on", "Radio off"

    def available(self):
        return shutil.which("nmcli") is not None

    def read(self):
        rc, out = run(["nmcli", "radio", "wifi"])
        if rc != 0:
            return None
        return out.strip() == "enabled"

    def write(self, value):
        rc, _ = run(["nmcli", "radio", "wifi", "on" if value else "off"])
        return rc


def build_features():
    candidates = [
        ConservationMode(), AlwaysOnUSB(), FanMode(), FnLock(),
        Touchpad(), Camera(), Microphone(), WiFi(),
    ]
    return [f for f in candidates if f.available()]


# --------------------------------------------------------------------------- #
#  Styling
# --------------------------------------------------------------------------- #

CSS = b"""
@define-color bg        #0e1014;
@define-color surface   #171a21;
@define-color surface_2 #1e222b;
@define-color border    #2a2f3b;
@define-color text      #eceef4;
@define-color dim       #8c94a6;
@define-color accent    #ff3b30;
@define-color accent_2  #ff7a45;
@define-color good      #34d399;

window, .app-bg { background-color: @bg; color: @text; }

headerbar {
    background-image: none;
    background-color: @bg;
    border: none;
    border-bottom: 1px solid @border;
    box-shadow: none;
    color: @text;
}
headerbar .title { font-weight: 700; letter-spacing: 0.4px; }
headerbar button {
    background-image: none; background-color: transparent;
    border: none; box-shadow: none; color: @dim; border-radius: 10px;
}
headerbar button:hover { background-color: @surface_2; color: @text; }

scrolledwindow, viewport { background-color: transparent; }

/* ---------- hero ---------- */
.hero {
    background-image: linear-gradient(135deg, #2a0f12 0%, #1a1620 55%, #12151c 100%);
    border: 1px solid #3a2328;
    border-radius: 20px;
    padding: 20px;
    box-shadow: 0 8px 24px rgba(0,0,0,0.35);
}
.hero-title { font-size: 20px; font-weight: 800; color: @text; }
.hero-sub   { font-size: 12px; color: @dim; }
.battery-pct   { font-size: 26px; font-weight: 800; color: @text; }
.battery-state { font-size: 12px; color: @dim; }

levelbar trough { background-color: rgba(255,255,255,0.08); border: none; border-radius: 6px; min-height: 8px; }
levelbar block { min-height: 8px; border: none; border-radius: 6px; }
levelbar block.empty { background-color: transparent; }
levelbar block.filled, levelbar block.filled.low,
levelbar block.filled.high, levelbar block.filled.full {
    background-image: linear-gradient(90deg, @accent, @accent_2);
    background-color: @accent;
}

/* ---------- sections & cards ---------- */
.section-title {
    font-size: 11px; font-weight: 800; letter-spacing: 1.4px;
    color: @dim; margin-top: 8px; margin-left: 4px;
}

.card {
    background-color: @surface;
    border: 1px solid @border;
    border-radius: 16px;
    padding: 14px 16px;
    transition: background-color 150ms ease, border-color 150ms ease;
}
.card:hover { background-color: @surface_2; border-color: #3a4150; }
.card:disabled { opacity: 0.6; }

.icon-chip {
    background-color: rgba(255, 59, 48, 0.12);
    border-radius: 12px;
    min-width: 42px; min-height: 42px;
    color: @accent;
}
.icon-chip.active { background-color: rgba(255, 59, 48, 0.2); }

.card-title { font-size: 14px; font-weight: 700; color: @text; }
.card-desc  { font-size: 11px; color: @dim; }

.status { font-size: 11px; font-weight: 700; color: @dim; }
.status.on { color: @good; }

/* ---------- switch ---------- */
switch {
    background-image: none; background-color: #2b303c;
    border: 1px solid #3a4150; border-radius: 16px;
    min-width: 50px; min-height: 28px; color: transparent;
    transition: background-color 150ms ease;
}
switch:checked { background-color: @accent; border-color: @accent; }
switch label { color: transparent; }
switch slider {
    background-image: none; background-color: #ffffff;
    border: none; border-radius: 50%;
    min-width: 22px; min-height: 22px; margin: 2px;
    box-shadow: 0 1px 3px rgba(0,0,0,0.4);
}

/* ---------- segmented choice buttons ---------- */
.seg {
    background-image: none; background-color: @surface_2;
    border: 1px solid @border; border-radius: 10px;
    box-shadow: none; color: @dim;
    padding: 8px 6px; font-weight: 600; font-size: 12px;
}
.seg:hover { color: @text; border-color: #444b5b; }
.seg:checked {
    background-image: linear-gradient(135deg, @accent, @accent_2);
    border-color: transparent; color: #ffffff;
}

/* ---------- toast ---------- */
.toast {
    background-color: #272c38; color: @text;
    border: 1px solid #3a4150; border-radius: 14px;
    padding: 10px 18px; margin-bottom: 18px;
    box-shadow: 0 8px 24px rgba(0,0,0,0.5);
    font-weight: 600;
}

.empty-state { color: @dim; font-size: 13px; }
"""

# --------------------------------------------------------------------------- #
#  Widgets
# --------------------------------------------------------------------------- #


def make_icon(names, size=20):
    theme = Gtk.IconTheme.get_default()
    for name in names:
        if theme.has_icon(name):
            return Gtk.Image.new_from_icon_name(name, Gtk.IconSize.BUTTON), name
    img = Gtk.Image.new_from_icon_name("emblem-system-symbolic", Gtk.IconSize.BUTTON)
    return img, "emblem-system-symbolic"


class Card(Gtk.Box):
    def __init__(self, feature, on_change):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.feature = feature
        self.on_change = on_change
        self._updating = False
        self.get_style_context().add_class("card")

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.pack_start(row, False, False, 0)

        chip = Gtk.Box()
        chip.set_size_request(42, 42)
        chip.get_style_context().add_class("icon-chip")
        icon, _ = make_icon(feature.icons)
        icon.set_pixel_size(20)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_valign(Gtk.Align.CENTER)
        chip.pack_start(icon, True, True, 0)
        self.chip = chip
        row.pack_start(chip, False, False, 0)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.set_valign(Gtk.Align.CENTER)
        title = Gtk.Label(label=feature.title, xalign=0)
        title.get_style_context().add_class("card-title")
        desc = Gtk.Label(label=feature.desc, xalign=0)
        desc.set_line_wrap(True)
        desc.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        desc.get_style_context().add_class("card-desc")
        text.pack_start(title, False, False, 0)
        text.pack_start(desc, False, False, 0)
        row.pack_start(text, True, True, 0)

        self.status = Gtk.Label(label="…")
        self.status.set_valign(Gtk.Align.CENTER)
        self.status.get_style_context().add_class("status")

        if feature.kind == "toggle":
            # pack_end stacks right-to-left: switch ends up at the far right
            self.switch = Gtk.Switch()
            self.switch.set_valign(Gtk.Align.CENTER)
            self.switch.connect("notify::active", self._on_switch)
            row.pack_end(self.switch, False, False, 0)
            row.pack_end(self.status, False, False, 0)
        else:
            row.pack_end(self.status, False, False, 0)
            grid = Gtk.Grid(column_spacing=8, row_spacing=8)
            grid.set_column_homogeneous(True)
            self.buttons = {}
            for i, (label, tip, value) in enumerate(feature.choices):
                btn = Gtk.ToggleButton(label=label)
                btn.set_tooltip_text(tip)
                btn.get_style_context().add_class("seg")
                btn.connect("toggled", self._on_choice, value)
                grid.attach(btn, i % 2, i // 2, 1, 1)
                self.buttons[value] = btn
            self.pack_start(grid, False, False, 0)

    # -- events --------------------------------------------------------------
    def _on_switch(self, switch, _pspec):
        if self._updating:
            return
        self.on_change(self.feature, switch.get_active())

    def _on_choice(self, button, value):
        if self._updating:
            return
        if not button.get_active():
            # Keep the current mode selected when clicking it again
            self._updating = True
            button.set_active(True)
            self._updating = False
            return
        self.on_change(self.feature, value)

    # -- state ---------------------------------------------------------------
    def set_value(self, value):
        self._updating = True
        try:
            self.status.set_text(self.feature.status_text(value))
            ctx = self.status.get_style_context()
            chip_ctx = self.chip.get_style_context()
            if self.feature.kind == "toggle":
                self.switch.set_active(bool(value))
                active = bool(value)
            else:
                for v, btn in self.buttons.items():
                    btn.set_active(v == value)
                active = value is not None
            for c, flag in ((ctx, "on"), (chip_ctx, "active")):
                if active and self.feature.kind == "toggle":
                    c.add_class(flag)
                else:
                    c.remove_class(flag)
        finally:
            self._updating = False

    def set_busy(self, busy):
        self.set_sensitive(not busy)


# --------------------------------------------------------------------------- #
#  Window
# --------------------------------------------------------------------------- #


class VantageWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Lenovo Vantage")
        self.set_default_size(500, 760)
        self.features = build_features()
        self.cards = {}
        self.busy = set()
        self.get_style_context().add_class("app-bg")

        self._build_header()
        overlay = Gtk.Overlay()
        self.add(overlay)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        overlay.add(scroll)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for side in ("start", "end"):
            getattr(page, f"set_margin_{side}")(20)
        page.set_margin_top(18)
        page.set_margin_bottom(24)
        scroll.add(page)

        page.pack_start(self._build_hero(), False, False, 0)
        self._build_sections(page)

        self._build_toast(overlay)
        self.show_all()
        self.refresh()
        GLib.timeout_add_seconds(REFRESH_SECONDS, self._tick)

    # -- construction --------------------------------------------------------
    def _build_header(self):
        bar = Gtk.HeaderBar()
        bar.set_show_close_button(True)
        bar.set_title("Lenovo Vantage")
        btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
        btn.set_tooltip_text("Refresh")
        btn.connect("clicked", lambda _b: self.refresh())
        bar.pack_end(btn)
        self.set_titlebar(bar)

    def _build_hero(self):
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        hero.get_style_context().add_class("hero")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        logo = self._load_logo()
        if logo:
            top.pack_start(logo, False, False, 0)
        names = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        names.set_valign(Gtk.Align.CENTER)
        t = Gtk.Label(label="Lenovo Vantage", xalign=0)
        t.get_style_context().add_class("hero-title")
        s = Gtk.Label(label=read_device_name(), xalign=0)
        s.set_ellipsize(Pango.EllipsizeMode.END)
        s.get_style_context().add_class("hero-sub")
        names.pack_start(t, False, False, 0)
        names.pack_start(s, False, False, 0)
        top.pack_start(names, True, True, 0)
        hero.pack_start(top, False, False, 0)

        self.battery_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.battery_pct = Gtk.Label(label="--%", xalign=0)
        self.battery_pct.get_style_context().add_class("battery-pct")
        self.battery_state = Gtk.Label(label="", xalign=1)
        self.battery_state.set_valign(Gtk.Align.END)
        self.battery_state.get_style_context().add_class("battery-state")
        head.pack_start(self.battery_pct, False, False, 0)
        head.pack_end(self.battery_state, False, False, 0)
        self.battery_bar = Gtk.LevelBar()
        self.battery_bar.set_min_value(0)
        self.battery_bar.set_max_value(100)
        self.battery_box.pack_start(head, False, False, 0)
        self.battery_box.pack_start(self.battery_bar, False, False, 0)
        hero.pack_start(self.battery_box, False, False, 0)
        self.battery_box.set_no_show_all(True)
        return hero

    def _load_logo(self):
        here = os.path.dirname(os.path.abspath(__file__))
        for path in ("/usr/share/icons/hicolor/scalable/apps/vantage.png",
                     os.path.join(here, "icon.png")):
            if os.path.exists(path):
                try:
                    pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 52, 52, True)
                    self.set_icon(pix)
                    return Gtk.Image.new_from_pixbuf(pix)
                except GLib.Error:
                    pass
        return None

    def _build_sections(self, page):
        if not self.features:
            label = Gtk.Label(
                label="No supported Lenovo features were detected on this device.")
            label.set_line_wrap(True)
            label.set_margin_top(40)
            label.get_style_context().add_class("empty-state")
            page.pack_start(label, False, False, 0)
            return
        current = None
        for f in self.features:
            if f.section != current:
                current = f.section
                head = Gtk.Label(label=current.upper(), xalign=0)
                head.get_style_context().add_class("section-title")
                page.pack_start(head, False, False, 0)
            card = Card(f, self.on_change)
            self.cards[f.key] = card
            page.pack_start(card, False, False, 0)

    def _build_toast(self, overlay):
        self.toast_label = Gtk.Label()
        box = Gtk.Box()
        box.get_style_context().add_class("toast")
        box.pack_start(self.toast_label, True, True, 0)
        self.toast = Gtk.Revealer()
        self.toast.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.toast.set_halign(Gtk.Align.CENTER)
        self.toast.set_valign(Gtk.Align.END)
        self.toast.add(box)
        overlay.add_overlay(self.toast)
        self._toast_id = None

    # -- behaviour -----------------------------------------------------------
    def show_toast(self, message):
        self.toast_label.set_text(message)
        self.toast.set_reveal_child(True)
        if self._toast_id:
            GLib.source_remove(self._toast_id)
        self._toast_id = GLib.timeout_add_seconds(3, self._hide_toast)

    def _hide_toast(self):
        self.toast.set_reveal_child(False)
        self._toast_id = None
        return False

    def on_change(self, feature, value):
        card = self.cards[feature.key]
        self.busy.add(feature.key)
        card.set_busy(True)

        def work():
            rc = feature.write(value)
            GLib.idle_add(self._after_write, feature, rc)

        threading.Thread(target=work, daemon=True).start()

    def _after_write(self, feature, rc):
        self.busy.discard(feature.key)
        self.cards[feature.key].set_busy(False)
        if rc == 0:
            self.show_toast(f"{feature.title} updated")
        elif rc in (126, 127):
            self.show_toast("Authentication cancelled")
        else:
            self.show_toast(f"Couldn't change {feature.title}")
        self.refresh()
        return False

    def refresh(self):
        def work():
            states = {f.key: f.read() for f in self.features}
            GLib.idle_add(self._apply, states, read_battery())

        threading.Thread(target=work, daemon=True).start()

    def _apply(self, states, battery):
        for key, value in states.items():
            if key not in self.busy:
                self.cards[key].set_value(value)
        if battery:
            level, status = battery
            self.battery_pct.set_text(f"{level}%")
            self.battery_state.set_text(status)
            self.battery_bar.set_value(level)
            self.battery_box.set_no_show_all(False)
            self.battery_box.show_all()
        return False

    def _tick(self):
        if not self.busy:
            self.refresh()
        return True


class VantageApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)

    def do_activate(self):
        win = self.props.active_window or VantageWindow(self)
        win.present()

    def do_startup(self):
        Gtk.Application.do_startup(self)
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)


if __name__ == "__main__":
    GLib.set_prgname("vantage")
    GLib.set_application_name("Lenovo Vantage")
    raise SystemExit(VantageApp().run(None))
