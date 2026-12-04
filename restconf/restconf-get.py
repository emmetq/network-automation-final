
import requests
import json
import urllib3
from getpass import getpass

SWITCH_IP = "192.168.0.21"
USERNAME = "admin"

url = (
    f"https://{SWITCH_IP}"
    "/restconf/data/ietf-interfaces:interfaces"
)

headers = {
    "Accept": "application/yang-data+json",
    "Content-Type": "application/yang-data+json"
}

password = getpass("Device password: ")

try:
    response = requests.get(
        url,
        auth=(USERNAME, password),
        headers=headers,
        verify=False,
        timeout=15
    )

    print(response)
    response.raise_for_status()

    print(json.dumps(response.json(), indent=2))

except requests.exceptions.RequestException as error:
    print(f"RESTCONF request failed: {error}")
    raise SystemExit(1)
