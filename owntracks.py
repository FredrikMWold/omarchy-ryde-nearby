import ipaddress
import json
import os
import socket
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

MAX_AGE = 300
PORT = 8083


def fix_path():
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    return runtime / "fredrik.ryde-nearby.owntracks.json"


def location(report):
    if not isinstance(report, dict) or report.get("_type") != "location":
        return None
    lat, lon, accuracy, timestamp = (report.get(key) for key in ("lat", "lon", "acc", "tst"))
    if not all(type(value) in (float, int) for value in (lat, lon, accuracy, timestamp)):
        return None
    now = time.time()
    if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 0 < accuracy <= 1000
            and now - MAX_AGE <= timestamp <= now + 30):
        return None
    return {
        "lat": lat, "lon": lon, "accuracy": accuracy, "tst": timestamp,
        "source": "OwnTracks", "label": "Phone", "isManual": False,
    }


def latest():
    try:
        return location(json.loads(fix_path().read_text()))
    except (OSError, ValueError, RecursionError):
        return None


def accept(report):
    fix = location(report)
    if not fix:
        return
    previous = latest()
    if previous and previous["tst"] >= fix["tst"]:
        return
    path = fix_path()
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({
        "_type": "location", "lat": fix["lat"], "lon": fix["lon"],
        "acc": fix["accuracy"], "tst": fix["tst"],
    }))
    temporary.replace(path)


class Receiver(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/location":
            return self.send_error(404)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 65536 or "Transfer-Encoding" in self.headers:
                return self.send_error(413)
            if size:
                accept(json.loads(self.rfile.read(size)))
        except (ValueError, RecursionError):
            return self.send_error(400)
        # Acknowledge stale queued reports and non-location events too.
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"[]")


class PhoneServer(HTTPServer):
    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"tailscale0")
        super().server_bind()

    def verify_request(self, request, client_address):
        return client_address[0] == self.phone


def listen():
    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    config = state / "fredrik.ryde-nearby/owntracks.json"
    if not config.exists():
        return
    settings = json.loads(config.read_text())
    computer, phone = (ipaddress.IPv4Address(settings[key]) for key in ("computer", "phone"))
    network = ipaddress.IPv4Network("100.64.0.0/10")
    if computer not in network or phone not in network or computer == phone:
        raise ValueError("Expected two different Tailscale addresses")
    with PhoneServer((str(computer), PORT), Receiver) as server:
        server.phone = str(phone)
        server.serve_forever()


if __name__ == "__main__":
    listen()
