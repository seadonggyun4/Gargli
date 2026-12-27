"""Forward a scoped challenge to a separately provided in-app host evidence source."""

import json
import os
from pathlib import Path
import socket
import stat
import struct
import time

from . import design_states, inputs


def public_request(request, parent, child):
    """Reveal only state identity and expected measurement scope to the producer."""
    if "host_challenge" not in request:
        raise ValueError("The frozen design contract did not select host evidence.")
    _, case = design_states._selection(request, parent, child)
    target = (request["snapshot"] if "service_routes" in request
              else request["entries"][case["target"]])
    return {"version": 1, "binding": design_states._binding(request, parent, child),
            "viewport": case["viewport"], "inputs": {"reference": request["entries"][case["reference"]],
                                                     "target": target}}


def collect(request, exchange):
    """Write the producer's original paired evidence once. Core verifies it when scoring."""
    rows = []
    disconnected = False
    for group in request["requirements"]:
        parent = group["id"]
        row = {"id": parent, "status": "OBSERVED", "states": []}
        rows.append(row)
        for state in group["states"]:
            child = state["case"]
            if disconnected:
                continue
            challenge = public_request(request, parent, child)
            try:
                packet = exchange(challenge)
                if packet is None:
                    continue
                inputs.fields(packet, ("reference", "current"), ("repeat_reference", "repeat_current"))
                receipt = design_states.record_state(request, parent, child, **packet)
            except OSError:
                # Retain already received evidence. Do not reconnect after transport failure.
                disconnected = True
                continue
            except (ValueError, TypeError, AttributeError, RecursionError):
                # A malformed child cannot erase evidence for independently observed states.
                continue
            row["states"].append(receipt)
    return {"cases": rows}


def _read(stream, size, deadline):
    data = bytearray()
    while len(data) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("In-app evidence producer timed out.")
        stream.settimeout(remaining)
        part = stream.recv(min(size - len(data), 65_536))
        if not part:
            raise ValueError("Incomplete host packet.")
        data.extend(part)
    return data


def socket_exchange(path, *, timeout=30):
    """One request and one response on a private Unix socket, with no connection retry."""
    path = Path(path)
    if not path.is_absolute() or not 0 < timeout <= 300:
        raise ValueError("Expected an absolute local socket path and a bounded timeout.")
    directory = path.parent.stat()
    endpoint = path.lstat()
    if (directory.st_uid != os.getuid() or directory.st_mode & 0o077
            or endpoint.st_uid != os.getuid() or not stat.S_ISSOCK(endpoint.st_mode)):
        raise ValueError("Use a user-owned socket in a private directory.")

    def exchange(challenge):
        data = json.dumps(challenge, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            deadline = time.monotonic() + timeout
            client.settimeout(timeout)
            client.connect(str(path))
            client.sendall(struct.pack(">I", len(data)) + data)
            length, = struct.unpack(">I", _read(client, 4, deadline))
            if not 0 < length <= design_states.PACKET_LIMIT:
                raise ValueError("Oversize or empty host packet.")
            raw = _read(client, length, deadline)
        return json.loads(raw, object_pairs_hook=inputs._unique, parse_constant=inputs.invalid_constant)
    return exchange


def run(path, *, timeout=30):
    """Entry point for a reviewed checker with an operator-selected private socket."""
    request = inputs.load(Path(os.environ["GARGLI_DESIGN_STATE_REQUEST"]))
    report = collect(request, socket_exchange(path, timeout=timeout))
    print(json.dumps(report, separators=(",", ":")))
