"""Advertise SmartDoor's current LAN addresses and authenticate discovery probes."""
import asyncio
import hmac
import ipaddress
import logging
import re

import ifaddr
from zeroconf import IPVersion, ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

import config

SERVICE_TYPE = "_smartdoor._tcp.local."
PROBE_PATH = "/api/device-discovery"
LAN_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))
logger = logging.getLogger("uvicorn.error")


def lan_addresses():
    return sorted({
        addr.ip for adapter in ifaddr.get_adapters() for addr in adapter.ips
        if isinstance(addr.ip, str)
        and any(ipaddress.IPv4Address(addr.ip) in network for network in LAN_NETWORKS)
        and config.HOST in ("0.0.0.0", addr.ip)
    })


def discovery_proof(server, nonce, key):
    if not key or not server or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        return None
    try:
        ip = ipaddress.IPv4Address(server[0])
    except ipaddress.AddressValueError:
        return None
    if not any(ip in network for network in LAN_NETWORKS):
        return None
    message = f"smartdoor-discovery-v1:{ip}:{server[1]}:{nonce}"
    return hmac.digest(key.encode(), message.encode("ascii"), "sha256").hex()


async def advertise():
    zeroconf = None
    advertised = []
    try:
        while True:
            addresses = lan_addresses()
            if addresses != advertised:
                if zeroconf is not None:
                    await zeroconf.async_close()
                    zeroconf = None
                advertised = []
                if addresses:
                    try:
                        zeroconf = AsyncZeroconf(interfaces=addresses, ip_version=IPVersion.V4Only)
                        for address in addresses:
                            label = "smartdoor-" + address.replace(".", "-")
                            service = ServiceInfo(
                                SERVICE_TYPE, f"{label}.{SERVICE_TYPE}",
                                addresses=[ipaddress.IPv4Address(address).packed],
                                port=config.PORT, server=f"{label}.local.",
                            )
                            await zeroconf.async_register_service(service)
                        advertised = addresses
                        logger.info("SmartDoor mDNS on %s, port %s", ", ".join(addresses), config.PORT)
                    except Exception:
                        logger.warning("SmartDoor mDNS could not announce its address", exc_info=True)
            await asyncio.sleep(5)
    finally:
        if zeroconf is not None:
            await zeroconf.async_close()
