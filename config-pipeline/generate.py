"""Validate the Ansible inventory and render a config preview for each device.

The Ansible inventory is the single source of truth for the network's
addressing. This script reads it through `ansible-inventory`, so group_vars
and host_vars are merged exactly as they are when site.yml runs, then checks
the design for mistakes before anything reaches a device.
"""
import ipaddress
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from jinja2 import Template

HERE = Path(__file__).resolve().parent
INVENTORY = Path(os.environ.get("INVENTORY", HERE.parent / "inventory" / "hosts.yml"))
TEMPLATE = HERE / "template.j2"
OUT = HERE / "configs"


def load_hostvars():
    """Return {hostname: merged variables} for every host in the inventory."""
    result = subprocess.run(
        ["ansible-inventory", "-i", str(INVENTORY), "--list"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        print(f"Could not read inventory {INVENTORY}:\n{result.stderr}")
        sys.exit(1)
    return json.loads(result.stdout)["_meta"]["hostvars"]


def split_ipv4(value):
    """'10.0.12.1 255.255.255.252' -> ('10.0.12.1', '255.255.255.252')."""
    parts = str(value).split()
    return (parts[0], parts[1]) if len(parts) == 2 else (str(value), "")


def build_devices(hostvars):
    """Collect every address Ansible configures into one list per device.

    The descriptions match what the roles push. SW1's Loopback1 is created
    through RESTCONF, not Ansible, so it is deliberately not included.
    """
    devices = []
    for host in sorted(hostvars):
        v = hostvars[host]
        interfaces = [{
            "name": v["mgmt_interface"],
            "description": "Management Interface",
            "ip": v["ansible_host"],
            "mask": v["mgmt_netmask"],
        }]
        for intf in v.get("base_interfaces", []):
            if "ipv4" in intf:
                interfaces.append({"name": intf["name"], "description": intf["description"],
                                   "ipv4": intf["ipv4"]})
        for loopback in v.get("eigrp_loopbacks", []):
            interfaces.append({"name": loopback["name"], "description": "EIGRP loopback",
                               "ipv4": loopback["ipv4"]})
        for gateway in v.get("hsrp_gateways", []):
            interfaces.append({"name": f"{v['hsrp_trunk_interface']}.{gateway['vlan']}",
                               "description": f"VLAN {gateway['vlan']} gateway",
                               "ipv4": gateway["ipv4"]})
        for intf in interfaces:
            if "ipv4" in intf:
                intf["ip"], intf["mask"] = split_ipv4(intf.pop("ipv4"))
        devices.append({"hostname": host, "interfaces": interfaces})
    return devices


def wildcard_network(address, wildcard):
    """EIGRP 'network <address> [<wildcard>]' -> ip_network, or None if malformed.

    With no wildcard, IOS uses the classful mask (and omits the wildcard when
    displaying a statement whose wildcard equals it).
    """
    try:
        if not wildcard:
            first_octet = int(ipaddress.IPv4Address(address)) >> 24
            prefix = 8 if first_octet < 128 else 16 if first_octet < 192 else 24 if first_octet < 224 else None
            return ipaddress.ip_network(f"{address}/{prefix}") if prefix else None
        bits = int(ipaddress.IPv4Address(wildcard))
        prefix = 32 - bits.bit_length()
        if bits != (1 << (32 - prefix)) - 1:  # wildcard must be contiguous
            return None
        return ipaddress.ip_network(f"{address}/{prefix}", strict=False)
    except ValueError:
        return None


def validate(devices, hostvars):
    errors = []
    seen = {}                          # ip -> "HOST interface"
    addresses = defaultdict(list)      # host -> [ip_interface]
    links = defaultdict(list)          # point-to-point subnet -> [host]

    # Every address is valid and used only once.
    for dev in devices:
        for intf in dev["interfaces"]:
            where = f"{dev['hostname']} {intf['name']}"
            try:
                address = ipaddress.ip_interface(f"{intf['ip']}/{intf['mask']}")
            except ValueError:
                errors.append(f"{where}: invalid address {intf['ip']} {intf['mask']}")
                continue
            if intf["ip"] in seen:
                errors.append(f"duplicate IP {intf['ip']} on {where} and {seen[intf['ip']]}")
            else:
                seen[intf["ip"]] = where
            addresses[dev["hostname"]].append(address)
            if address.network.prefixlen in (30, 31):
                links[address.network].append(dev["hostname"])

    # Both ends of every point-to-point link exist, on two different devices.
    for network, hosts in links.items():
        if len(hosts) != 2 or hosts[0] == hosts[1]:
            errors.append(f"link {network} has endpoints {hosts}; expected two different devices")

    vlan_ids = {vlan["vlan_id"] for v in hostvars.values() for vlan in v.get("vlan_definitions", [])}
    hsrp_peers = defaultdict(list)     # vlan -> [(host, virtual_ip, priority)]

    for host, v in sorted(hostvars.items()):
        mine = addresses[host]

        # Every EIGRP network statement covers an address on this router.
        for statement in v.get("eigrp_networks", []):
            network = wildcard_network(*split_ipv4(statement))
            if network is None:
                errors.append(f"{host}: invalid EIGRP network '{statement}'")
            elif not any(a.ip in network for a in mine):
                errors.append(f"{host}: EIGRP network '{statement}' matches no address on this router")

        # Every EIGRP neighbor interface is an addressed interface on this router.
        addressed = {i["name"] for i in v.get("base_interfaces", []) if "ipv4" in i}
        for name in v.get("eigrp_active_interfaces", []):
            if name not in addressed:
                errors.append(f"{host}: EIGRP active interface {name} has no address")

        # Each HSRP virtual IP is in its gateway's subnet and is not a real address.
        for gateway in v.get("hsrp_gateways", []):
            where = f"{host} VLAN {gateway['vlan']}"
            if vlan_ids and gateway["vlan"] not in vlan_ids:
                errors.append(f"{where}: HSRP VLAN is not defined on the switches")
            try:
                ip, mask = split_ipv4(gateway["ipv4"])
                subnet = ipaddress.ip_interface(f"{ip}/{mask}").network
                virtual_ip = ipaddress.ip_address(gateway["virtual_ip"])
            except ValueError:
                continue  # already reported as an invalid address
            if virtual_ip not in subnet:
                errors.append(f"{where}: virtual IP {virtual_ip} is outside {subnet}")
            if str(virtual_ip) in seen:
                errors.append(f"{where}: virtual IP {virtual_ip} is also assigned to {seen[str(virtual_ip)]}")
            hsrp_peers[gateway["vlan"]].append((host, str(virtual_ip), gateway["priority"]))

    # HSRP peers share one virtual IP, and their priorities decide a clear active router.
    for vlan, peers in sorted(hsrp_peers.items()):
        if len({vip for _, vip, _ in peers}) > 1:
            errors.append(f"VLAN {vlan}: HSRP peers disagree on the virtual IP: {peers}")
        if len(peers) > 1 and len({prio for _, _, prio in peers}) == 1:
            errors.append(f"VLAN {vlan}: HSRP peers have the same priority {peers[0][2]}")

    return errors


def main():
    hostvars = load_hostvars()
    try:
        devices = build_devices(hostvars)
    except KeyError as missing:
        print(f"VALIDATION FAILED:\n - inventory is missing required variable {missing}")
        sys.exit(1)

    errors = validate(devices, hostvars)
    if errors:
        print("VALIDATION FAILED:")
        for e in errors:
            print(" -", e)
        sys.exit(1)

    template = Template(TEMPLATE.read_text())
    OUT.mkdir(exist_ok=True)

    for dev in devices:
        cfg = template.render(device=dev)
        (OUT / f"{dev['hostname']}.cfg").write_text(cfg)

        print(f"--- configs/{dev['hostname']}.cfg ---")
        print(cfg)

    print(f"OK - validated the inventory and generated {len(devices)} device config(s)")


if __name__ == "__main__":
    main()
