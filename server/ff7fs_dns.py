"""Minimal local DNS proxy for FF7FS preservation testing (UDP port 5353)."""
import socket
import struct
import sys

TARGET_SUFFIXES = ("ffviifs.com", "ate.am")
REDIRECT_IP = "10.0.2.2"
UPSTREAM = ("8.8.8.8", 53)


def parse_qname(data: bytes, offset: int = 12):
    labels = []
    pos = offset
    while pos < len(data):
        ln = data[pos]
        if ln == 0:
            pos += 1
            break
        labels.append(data[pos + 1 : pos + 1 + ln].decode("latin1", "replace"))
        pos += 1 + ln
    qtype, qclass = struct.unpack_from(">HH", data, pos)
    return ".".join(labels).lower(), qtype, qclass, pos + 4


def build_a_reply(req: bytes, qend: int, ip: str) -> bytes:
    txid = req[:2]
    flags = struct.pack(">H", 0x8180)  # standard response, no error
    counts = struct.pack(">HHHH", 1, 1, 0, 0)
    question = req[12:qend]
    answer = struct.pack(">HHHLH", 0xC00C, 1, 1, 30, 4) + socket.inet_aton(ip)
    return txid + flags + counts + question + answer


def build_nodata_reply(req: bytes, qend: int) -> bytes:
    txid = req[:2]
    flags = struct.pack(">H", 0x8180)
    counts = struct.pack(">HHHH", 1, 0, 0, 0)
    return txid + flags + counts + req[12:qend]


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 5353
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if hasattr(socket, "SIO_UDP_CONNRESET"):
        # Windows: stop ICMP port-unreachable from surfacing as WSAECONNRESET on recvfrom
        sock.ioctl(socket.SIO_UDP_CONNRESET, False)
    sock.bind(("127.0.0.1", port))
    print(f"[FF7FS DNS] Listening on 127.0.0.1:{port} -> redirecting {TARGET_SUFFIXES} to {REDIRECT_IP}", flush=True)

    upstream = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    upstream.settimeout(3.0)

    while True:
        try:
            data, addr = sock.recvfrom(4096)
        except OSError:
            continue
        try:
            qname, qtype, qclass, qend = parse_qname(data)
        except Exception:
            continue

        if any(qname == s or qname.endswith("." + s) for s in TARGET_SUFFIXES):
            print(f"[DNS REDIRECT] {qname} (qtype={qtype}) -> {REDIRECT_IP}", flush=True)
            if qtype == 1:  # A
                sock.sendto(build_a_reply(data, qend, REDIRECT_IP), addr)
            else:  # AAAA etc -> NODATA so client uses IPv4 A record!
                sock.sendto(build_nodata_reply(data, qend), addr)
        else:
            if "google" not in qname and "gstatic" not in qname and "android" not in qname:
                print(f"[DNS PASS]     {qname} (qtype={qtype})", flush=True)
            try:
                upstream.sendto(data, UPSTREAM)
                resp, _ = upstream.recvfrom(4096)
                sock.sendto(resp, addr)
            except Exception:
                pass


if __name__ == "__main__":
    main()
