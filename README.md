# CNIT 381: Network Automation & Programmability - Fall 2026 Final Project

## Team

- Emmet Quint

## Project Description

This project automates a physical lab pod of three Cisco ISR 4331 routers and two Catalyst 3650 switches from an Ubuntu control node running under WSL on Windows. Six numbered Ansible playbooks take the pod from basic reachability to a working network. They configure hostnames and addressing, EIGRP AS 100 across the router triangle, VLANs with an LACP EtherChannel trunk and HSRP gateways, NTP and logging, and finally back up every device's configuration. RESTCONF is used to read and change a switch through its API. A Dockerized config pipeline, run by GitHub Actions on every push, checks the network intent in `devices.yml` and fails the build on a duplicate or invalid IP address. As extra credit, an MCP-based AI agent with a Streamlit front end audits the live pod in plain English.

## Topology

| Device | Hostname | Model | Management IP |
|--------|----------|-------|---------------|
| R1 | R1 | ISR 4331 | 192.168.0.11 |
| R2 | R2 | ISR 4331 | 192.168.0.12 |
| R3 | R3 | ISR 4331 | 192.168.0.13 |
| SW1 | SW1 | Catalyst 3650 | 192.168.0.21 |
| SW2 | SW2 | Catalyst 3650 | 192.168.0.22 |

- **Router triangle (EIGRP AS 100):** R1–R2 `10.0.12.0/30`, R2–R3 `10.0.23.0/30`, R1–R3 `10.0.13.0/30` (serial)
- **Loopbacks:** three per router, `10.<router>.{0,1,2}.1/32` (for example, R1 uses 10.1.0.1, 10.1.1.1 and 10.1.2.1)
- **VLANs:** 10 DATA (`192.168.10.0/24`) and 20 VOICE (`192.168.20.0/24`) on both switches
- **Trunks:** SW1 ↔ R1 and SW2 ↔ R3 (router-on-a-stick with HSRP, virtual gateways `.1`), plus SW1 ↔ SW2 over an LACP EtherChannel (Port-channel1, Gi1/0/21–24)

The full diagram is in [`documentation/network_diagram.pdf`](documentation/network_diagram.pdf).

## Repository Layout

```
├── ansible.cfg                  # points at inventory.ini, prompts for the device password
├── inventory.ini                # [routers] R1–R3, [switches] SW1–SW2
├── playbooks/                   # 01–06, run in order
├── backups/                     # running configs saved by playbook 06
├── restconf/restconf-get.py     # RESTCONF GET of the switch's interfaces
├── config-pipeline/             # devices.yml intent, template.j2, generate.py, Dockerfile
├── .github/workflows/network-ci.yml
├── agent/                       # bonus: MCP server + Streamlit app
└── documentation/               # white paper, network diagram, testing results
```

## Bootstrapping the Devices

Ansible connects over SSH, so each of the five devices must first be bootstrapped by hand through a console cable. On each device, enter the following. Replace `<hostname>` with the device's name from `inventory.ini` (`R1`, `R2`, `R3`, `SW1` or `SW2`), and `<password>` with the device password. Use the same password on all five devices, because Ansible asks for it once per run.

```
enable
configure terminal
hostname <hostname>
ip domain-name automation.local
username admin privilege 15 secret <password>
interface <management interface>
 ip address <management ip> 255.255.255.0
 no shutdown
 exit
crypto key generate rsa modulus 2048
ip ssh version 2
line vty 0 15
 login local
 transport input ssh
end
wr
```

The management interface is `GigabitEthernet0` on the ISR 4331 routers and `GigabitEthernet0/0` on the Catalyst 3650 switches. Management IP addresses can be found in the [Topology](#topology) table.

## Setup

The control node is Ubuntu running under WSL (Windows Subsystem for Linux), not the course DEVASC VM. From the Ubuntu shell, which must be able to reach the pod's management network (`192.168.0.0/24`):

```bash
git clone https://github.com/emmetq/network-automation-final.git && cd network-automation-final
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

The device password is not stored in the repo. `ansible.cfg` sets `ask_pass = true`, so each playbook run starts with an `SSH password:` prompt. Enter the password for the `admin` user, and Ansible uses it for all five devices.

## Running the Playbooks

Run these from the repository root, in this order:

```bash
ansible-playbook playbooks/01_verify_connectivity.yml
ansible-playbook playbooks/02_base_config.yml
ansible-playbook playbooks/03_eigrp_config.yml
ansible-playbook playbooks/04_vlan_config.yml
ansible-playbook playbooks/05_services_config.yml
ansible-playbook playbooks/06_backup_config.yml
```

### What Each Playbook Does

1. **`01_verify_connectivity.yml`** runs `show version` on all five devices to confirm Ansible can reach and log in to each one before anything changes.
2. **`02_base_config.yml`** sets hostnames and a login banner, addresses and describes the router-triangle links, labels the switch uplinks and EtherChannel members, and enables RESTCONF on SW1.
3. **`03_eigrp_config.yml`** creates three loopbacks on each router and configures EIGRP AS 100 (passive by default) to advertise the transit links, loopbacks, and VLAN subnets.
4. **`04_vlan_config.yml`** creates VLAN 10 (DATA) and VLAN 20 (VOICE) on both switches, builds the router trunks and the SW1–SW2 LACP EtherChannel trunk, and configures router-on-a-stick subinterfaces with HSRP on R1 and R3.
5. **`05_services_config.yml`** points every device at NTP server `216.239.35.0` (time.google.com), sets `logging buffered 16384`, and saves the config if anything changed.
6. **`06_backup_config.yml`** saves the running config to startup, then writes each device's running config to `backups/<hostname>.cfg`.

## RESTCONF

**`restconf/restconf-get.py`** sends a RESTCONF GET to `https://192.168.0.21/restconf/data/ietf-interfaces:interfaces` on SW1, then prints `<Response [200]>` and the interface JSON. It prompts for the device password.

```bash
python3 restconf/restconf-get.py
```

The script asks for the password at runtime with `getpass`, so the password is never stored in the file.

The write side was done in Postman: a `PUT .../ietf-interfaces:interfaces/interface=Loopback1` created Loopback1 (`10.4.1.1/32`) on SW1 and returned `201 Created`. You can check it with `show ip interface brief | include Loopback1`.

## Config Pipeline (Git + Docker + CI/CD)

**`config-pipeline/generate.py`** reads the network intent in `devices.yml` and rejects invalid or duplicate IP addresses, exiting non-zero if it finds any. If the intent is valid, it renders a config for each device from `template.j2` into `configs/`. The GitHub Actions workflow in `.github/workflows/network-ci.yml` runs the generator on every push and pull request and uploads the generated configs as the `device-configs` artifact. A bad intent fails the run.

Run it locally with Docker:

```bash
cd config-pipeline
docker build -t config-pipeline .
docker run --rm config-pipeline
```

Or without Docker:

```bash
cd config-pipeline
pip install -r requirements.txt
python3 generate.py
```

## AI Agent with MCP

`agent/net_mcp_server.py` is an MCP server whose tools reach the five pod devices through Netmiko. `agent/network_app.py` is a Streamlit app with two pages: an Agent page, where Claude answers plain-English requests by calling those tools, and a Live Dashboard of all five devices.

> [!IMPORTANT]
> The Anthropic API key is not stored in this repo. Before you start the app, you must save your key to a file named `.anthropic_key` in the root of the project folder and export it as the `ANTHROPIC_API_KEY` environment variable, using the first command below. Environment variables only last for the current terminal session, so run the `export` commands again in every new terminal. If `ANTHROPIC_API_KEY` is not set, the Agent page fails when it calls Claude.

The scripts read the device password from the `NET_PASSWORD` environment variable rather than storing it in the code. `read -s` prompts for it without echoing it to the screen or saving it in your shell history:

Run these from the root of the project folder:

```bash
export ANTHROPIC_API_KEY=$(cat .anthropic_key)
read -s -p "Device password: " NET_PASSWORD && export NET_PASSWORD
cd agent
python3 -m streamlit run network_app.py --server.address 0.0.0.0 --server.headless true
```

`.anthropic_key` is listed in `.gitignore`, so the key is never committed.

## Documentation

- [White paper](documentation/whitepaper.md)
- [Network diagram](documentation/network_diagram.pdf)
- [Testing results](documentation/testing_results.md)
