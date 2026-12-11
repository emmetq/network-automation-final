
import requests
import json
import urllib3
from getpass import getpass

SWITCH_IP = "192.168.0.21"
USERNAME = "admin"

url = (
    f"https://{SWITCH_IP}"
    "/restconf/data/ietf-interfaces:interfaces/interface=Loopback1"
)

headers = {
    "Accept": "application/yang-data+json",
    "Content-Type": "application/yang-data+json"
}

payload = {
    "ietf-interfaces:interface": {
        "name": "Loopback1",
        "description": "RESTCONF Loopback",
        "type": "iana-if-type:softwareLoopback",
        "enabled": True,
        "ietf-ip:ipv4": {
            "address": [
                {
                    "ip": "10.4.1.1",
                    "netmask": "255.255.255.255"
                }
            ]
        }
    }
}

password = getpass("Device password: ")

try:
    response = requests.put(
        url,
        auth=(USERNAME, password),
        headers=headers,
        data=json.dumps(payload),
        verify=False,
        timeout=15
    )

    print(response)
    response.raise_for_status()

    # 201 Created: Loopback1 was created. 204 No Content: it already existed and was replaced.
    print("Loopback1 (10.4.1.1/32) is configured on SW1.")

except requests.exceptions.RequestException as error:
    print(f"RESTCONF request failed: {error}")
    raise SystemExit(1)
