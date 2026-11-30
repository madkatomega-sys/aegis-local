"""Keep the gateway's container off private networks, whatever its code does.

Runs once, at startup, as the container's root with CAP_NET_ADMIN: it adds "unreachable" routes for
every private range, and for the addresses the host has on this container's own networks. Then it
becomes an ordinary user with no capabilities, for good (the container sets no-new-privileges), and
checks that the routes work. If any step fails, the gateway doesn't start.

Networks this container is on keep their more specific routes, so it still answers the web reader.
Linux only. Standard library only.
"""

from __future__ import annotations

import errno
import ipaddress
import os
import socket
import struct
from pathlib import Path

PRIVATE4 = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
            "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4")  # fmt: skip
PRIVATE6 = ("fc00::/7", "fec0::/10", "64:ff9b::/96", "2002::/16")
USER = 10001

# linux/rtnetlink.h and linux/netlink.h
RTM_NEWROUTE, NLM_F_REQUEST, NLM_F_ACK, NLM_F_CREATE, NLM_F_REPLACE = 24, 0x1, 0x4, 0x400, 0x100
RT_TABLE_MAIN, RTPROT_STATIC, RT_SCOPE_UNIVERSE, RTN_UNREACHABLE, RTA_DST, NLMSG_ERROR = 254, 4, 0, 7, 1, 2


class BlockError(RuntimeError):
    pass


def route_message(network: str) -> bytes:
    """A netlink request to make `network` unreachable."""
    net = ipaddress.ip_network(network)
    family = socket.AF_INET if net.version == 4 else socket.AF_INET6
    address = net.network_address.packed
    body = struct.pack("BBBBBBBBI", family, net.prefixlen, 0, 0, RT_TABLE_MAIN, RTPROT_STATIC, RT_SCOPE_UNIVERSE,
                       RTN_UNREACHABLE, 0)  # fmt: skip
    body += struct.pack("HH", 4 + len(address), RTA_DST) + address
    flags = NLM_F_REQUEST | NLM_F_ACK | NLM_F_CREATE | NLM_F_REPLACE
    return struct.pack("IHHII", 16 + len(body), RTM_NEWROUTE, flags, 1, 0) + body


def add_route(network: str) -> None:
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0) as sock:
        sock.bind((0, 0))
        sock.send(route_message(network))
        reply = sock.recv(4096)
    kind, code = struct.unpack_from("H", reply, 4)[0], struct.unpack_from("i", reply, 16)[0]
    if kind != NLMSG_ERROR or code != 0:
        raise BlockError(f"{network}: {os.strerror(-code) if code < 0 else 'no acknowledgement'}")


def routes(table: str) -> tuple[list[str], list[ipaddress.IPv4Network]]:
    """The gateways and the directly connected networks in /proc/net/route."""
    gateways, connected = [], []
    for line in table.splitlines()[1:]:
        _, dest, gateway, _, _, _, _, mask, *_ = line.split()
        dest4, gateway4, mask4 = (ipaddress.IPv4Address(struct.pack("<I", int(x, 16))) for x in (dest, gateway, mask))
        if int(gateway4):
            gateways.append(str(gateway4))
        elif int(mask4) and int(dest4):
            connected.append(ipaddress.IPv4Network(f"{dest4}/{mask4}"))
    return gateways, [n for n in connected if n.num_addresses > 2]


def host_addresses(table: str) -> list[str]:
    """Where the host is on this container's networks: each route's gateway, and the first address of
    each network, which is the bridge's."""
    gateways, connected = routes(table)
    return sorted({*gateways, *(str(n.network_address + 1) for n in connected)})


def own_addresses() -> set[str]:
    return {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}


def unreachable(address: str) -> bool:
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.connect((address, 9))  # no packet is sent: this only looks up the route
    except OSError as exc:
        return exc.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL)
    return False


def capabilities(status: str) -> set[str]:
    """The capability sets that aren't empty, from /proc/self/status, leaving out the bounding set."""
    lines = (line.split(":") for line in status.splitlines() if line.startswith("Cap"))
    return {name for name, value in lines if name != "CapBnd" and int(value, 16)}


def apply() -> None:
    """Block, drop privileges, and check both. Raises BlockError, and then the gateway must not serve."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise BlockError("start as the container's root, so that private networks can be blocked")
    table = Path("/proc/net/route").read_text()
    own, connected = own_addresses(), routes(table)[1]
    hosts = [a for a in host_addresses(table) if a not in own]
    for network in (*PRIVATE4, *(f"{a}/32" for a in hosts)):
        add_route(network)
    if Path("/proc/net/if_inet6").exists():
        for network in PRIVATE6:
            add_route(network)
    os.setgroups([])
    os.setresgid(USER, USER, USER)
    os.setresuid(USER, USER, USER)

    status = Path("/proc/self/status").read_text()
    if left := capabilities(status):
        raise BlockError(f"capabilities were not dropped: {sorted(left)}")
    if "NoNewPrivs:\t1" not in status:
        raise BlockError("no-new-privileges isn't set")
    try:
        os.setuid(0)
    except PermissionError:
        pass
    else:
        raise BlockError("root could be regained")
    # An address inside one of this container's own networks is a container there, or nothing: Docker
    # may number them from a range a home network also uses, but they aren't connected to it.
    probes = ["10.0.0.1", "100.64.0.1", "169.254.169.254", "172.16.0.1", "192.168.65.254", "192.168.1.1", "198.18.0.1"]
    probes = [a for a in probes if not any(ipaddress.ip_address(a) in n for n in connected)]
    if len(probes) < 4:
        raise BlockError("this container's own networks cover too much to check the block")
    if still := [a for a in (*probes, "fd00::1", *hosts) if not unreachable(a)]:
        raise BlockError(f"still reachable: {still}")
    print(f"blocked: private ranges and {', '.join(hosts) or 'no host addresses'}; now uid {os.geteuid()}", flush=True)
