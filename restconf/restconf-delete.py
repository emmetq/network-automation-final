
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

password = getpass("Device password: ")

try:
    response = requests.delete(
        url,
        auth=(USERNAME, password),
        headers=headers,
        verify=False,
        timeout=15
    )

    print(response)
    response.raise_for_status()

    # 204 No Content: Loopback1 was deleted. A 404 means it did not exist.
    print("Loopback1 has been deleted from SW1.")

except requests.exceptions.RequestException as error:
    print(f"RESTCONF request failed: {error}")
    raise SystemExit(1)
