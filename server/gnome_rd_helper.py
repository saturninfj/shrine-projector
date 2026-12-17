#!/usr/bin/python3
"""
gnome_rd_helper — capture + input untuk host GNOME Wayland (termasuk tanpa monitor).

Kenapa ada: di GNOME Wayland, wf-recorder/kmsgrab gak jalan (bukan wlroots, dan
box headless gak punya plane KMS). Mutter punya API D-Bus privat yang dipakai
gnome-remote-desktop sendiri:
  - org.gnome.Mutter.RemoteDesktop  → sesi input (pointer absolut, tombol, keycode evdev)
  - org.gnome.Mutter.ScreenCast     → RecordVirtual = monitor virtual, stream PipeWire
Dipanggil dari sesi user yang sama, tanpa dialog izin portal.

Jalannya:
  stdout  : aliran JPEG berurutan (format sama kayak ffmpeg -f mjpeg) → dibaca capture.py
  socket  : $XDG_RUNTIME_DIR/shrine-gnome-rd.sock, satu JSON per baris → dari input.py
            {"t":"move","x":..,"y":..} | {"t":"btn","b":272,"s":1}
            {"t":"axis","steps":1} | {"t":"key","code":30,"s":1}
Proses mati (SIGTERM / stdout putus) → sesi Mutter di-Stop → monitor virtual hilang.

Layar terkunci: gnome-shell nolak bikin sesi ("Session creation inhibited") selama
lock screen. Dengan --unlock, helper buka kunci sesi grafis user lewat logind
(`loginctl unlock-session`, hak user sendiri) lalu, kalau tadinya terkunci, ngunci
lagi pas helper berhenti (--relock). Selama jalan, idle di-inhibit biar layar gak
ngunci sendiri (ngunci = Mutter nutup sesi = stream putus).

Harus dijalankan pakai python sistem (/usr/bin/python3) karena butuh gi + dbus.
"""
import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time

import dbus
import dbus.mainloop.glib
from gi.repository import GLib

RD_BUS = "org.gnome.Mutter.RemoteDesktop"
SC_BUS = "org.gnome.Mutter.ScreenCast"


def log(msg):
    print(f"[gnome-rd] {msg}", file=sys.stderr, flush=True)


def socket_path():
    run_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return os.path.join(run_dir, "shrine-gnome-rd.sock")


class Helper:
    def __init__(self, args):
        self.args = args
        self.loop = GLib.MainLoop()
        self.bus = dbus.SessionBus()
        self.gst = None
        self.stream_path = None
        self.rd_session = None
        self.srv = None
        self.clients = {}
        self.unlocked_session = None
        self.idle_cookie = None
        self.pressed = set()

    # ── sesi Mutter ──
    def graphical_session_id(self):
        out = subprocess.run(["loginctl", "show-user", str(os.getuid()), "-p", "Display", "--value"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        return out or None

    def create_rd_session(self, rd):
        try:
            return rd.CreateSession()
        except dbus.exceptions.DBusException as ex:
            if "inhibited" not in str(ex) or not self.args.unlock:
                raise
        sid = self.graphical_session_id()
        if not sid:
            raise RuntimeError("layar terkunci & sesi grafis gak ketemu")
        log(f"layar terkunci → unlock sesi {sid}")
        subprocess.run(["loginctl", "unlock-session", sid], timeout=5)
        self.unlocked_session = sid
        deadline = time.time() + 10
        while True:
            try:
                return rd.CreateSession()
            except dbus.exceptions.DBusException as ex:
                if "inhibited" not in str(ex) or time.time() > deadline:
                    raise
                time.sleep(0.5)

    def inhibit_idle(self):
        try:
            sm = dbus.Interface(self.bus.get_object("org.gnome.SessionManager", "/org/gnome/SessionManager"),
                                "org.gnome.SessionManager")
            # flag 8 = idle; dilepas otomatis pas proses/koneksi bus mati
            self.idle_cookie = sm.Inhibit("shrine-projector", dbus.UInt32(0), "Shrine Projector aktif", dbus.UInt32(8))
        except Exception as ex:
            log(f"inhibit idle gagal: {ex}")

    def start(self):
        rd = dbus.Interface(self.bus.get_object(RD_BUS, "/org/gnome/Mutter/RemoteDesktop"),
                            "org.gnome.Mutter.RemoteDesktop")
        rd_path = self.create_rd_session(rd)
        self.inhibit_idle()
        rd_obj = self.bus.get_object(RD_BUS, rd_path)
        self.rd_session = dbus.Interface(rd_obj, "org.gnome.Mutter.RemoteDesktop.Session")
        session_id = dbus.Interface(rd_obj, "org.freedesktop.DBus.Properties").Get(
            "org.gnome.Mutter.RemoteDesktop.Session", "SessionId")
        self.rd_session.connect_to_signal("Closed", self.on_closed)

        sc = dbus.Interface(self.bus.get_object(SC_BUS, "/org/gnome/Mutter/ScreenCast"),
                            "org.gnome.Mutter.ScreenCast")
        sc_path = sc.CreateSession({"remote-desktop-session-id": session_id})
        sc_session = dbus.Interface(self.bus.get_object(SC_BUS, sc_path),
                                    "org.gnome.Mutter.ScreenCast.Session")
        # cursor-mode 1 = embedded (kursor ikut digambar di frame)
        self.stream_path = sc_session.RecordVirtual(
            {"cursor-mode": dbus.UInt32(1), "is-platform": dbus.Boolean(True)})
        stream = dbus.Interface(self.bus.get_object(SC_BUS, self.stream_path),
                                "org.gnome.Mutter.ScreenCast.Stream")
        stream.connect_to_signal("PipeWireStreamAdded", self.on_node)
        self.rd_session.Start()
        log(f"sesi mutter jalan, stream {self.stream_path}")

    def on_node(self, node_id):
        a = self.args
        caps = f"video/x-raw,width={a.width},height={a.height},max-framerate={a.fps}/1"
        cmd = ["gst-launch-1.0", "-q",
               "pipewiresrc", f"path={int(node_id)}", "always-copy=true", "do-timestamp=true",
               "!", caps,
               "!", "videorate", "drop-only=true", "!", f"video/x-raw,framerate={a.fps}/1",
               "!", "videoconvert"]
        if a.out_width and a.out_width < a.width:
            out_h = int(a.height * a.out_width / a.width) // 2 * 2
            cmd += ["!", "videoscale", "method=bilinear", "!", f"video/x-raw,width={a.out_width},height={out_h}"]
        cmd += ["!", "jpegenc", f"quality={a.quality}",
               "!", "fdsink", "fd=1", "sync=false"]
        log(f"node pipewire {node_id}, mulai gst {a.width}x{a.height}@{a.fps}")
        # stdout diwariskan langsung → JPEG ngalir ke capture.py tanpa salinan
        self.gst = subprocess.Popen(cmd, stdout=sys.stdout.fileno(), stderr=subprocess.DEVNULL)
        GLib.timeout_add(1000, self.watch_gst)

    def watch_gst(self):
        if self.gst and self.gst.poll() is not None:
            log(f"gst berhenti (rc={self.gst.returncode}), keluar")
            self.quit()
            return False
        return True

    def on_closed(self):
        log("sesi mutter ditutup")
        self.rd_session = None
        self.quit()

    # ── input lewat socket ──
    def open_socket(self):
        path = socket_path()
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        os.chmod(path, 0o600)
        self.srv.listen(4)
        self.srv.setblocking(False)
        GLib.io_add_watch(self.srv.fileno(), GLib.IO_IN, self.on_accept)

    def on_accept(self, *_):
        try:
            conn, _ = self.srv.accept()
        except BlockingIOError:
            return True
        conn.setblocking(False)
        self.clients[conn.fileno()] = (conn, bytearray())
        GLib.io_add_watch(conn.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, self.on_data)
        return True

    def on_data(self, fd, cond):
        conn, buf = self.clients.get(fd, (None, None))
        if conn is None:
            return False
        try:
            chunk = conn.recv(65536)
        except BlockingIOError:
            return True
        except OSError:
            chunk = b""
        if not chunk:
            conn.close()
            self.clients.pop(fd, None)
            return False
        buf.extend(chunk)
        while b"\n" in buf:
            line, _, rest = bytes(buf).partition(b"\n")
            buf[:] = rest
            try:
                self.handle(json.loads(line))
            except Exception as ex:  # input rusak jangan matiin stream
                log(f"input error: {ex}")
        return True

    def handle(self, m):
        s = self.rd_session
        if s is None or self.stream_path is None:
            return
        t = m.get("t")
        if t == "move":
            s.NotifyPointerMotionAbsolute(self.stream_path, float(m["x"]), float(m["y"]))
        elif t == "btn":
            s.NotifyPointerButton(int(m["b"]), bool(m["s"]))
        elif t == "axis":
            # axis 0 = vertikal; steps positif = scroll ke bawah
            s.NotifyPointerAxisDiscrete(dbus.UInt32(0), int(m["steps"]))
        elif t == "key":
            code, down = int(m["code"]), bool(m["s"])
            # Mutter nolak key-up buat tombol yang gak ditekan ("Invalid key event"),
            # mis. release-all modifier pas WS putus → lacak sendiri
            if down:
                self.pressed.add(code)
            elif code in self.pressed:
                self.pressed.discard(code)
            else:
                return
            s.NotifyKeyboardKeycode(dbus.UInt32(code), down)

    # ── lifecycle ──
    def quit(self, *_):
        if self.gst and self.gst.poll() is None:
            self.gst.terminate()
        if self.rd_session is not None:
            try:
                self.rd_session.Stop()
            except Exception:
                pass
            self.rd_session = None
        if self.unlocked_session and self.args.relock:
            log(f"kunci lagi sesi {self.unlocked_session}")
            subprocess.run(["loginctl", "lock-session", self.unlocked_session], timeout=5)
            self.unlocked_session = None
        try:
            os.unlink(socket_path())
        except Exception:
            pass
        if self.loop.is_running():
            self.loop.quit()
        return False

    def run(self):
        self.open_socket()
        try:
            self.start()
        except Exception:
            self.quit()
            raise
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self.quit)
        self.loop.run()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--fps", type=int, default=20)
    ap.add_argument("--quality", type=int, default=75)
    ap.add_argument("--out-width", type=int, default=0, help="kecilin frame (profil kafe)")
    ap.add_argument("--unlock", action="store_true", help="buka lock screen kalau terkunci")
    ap.add_argument("--relock", action="store_true", help="kunci lagi pas berhenti kalau tadi dibuka")
    args = ap.parse_args()
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    Helper(args).run()


if __name__ == "__main__":
    main()
