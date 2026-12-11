# CNIT 381: Network Programmability & Automation  - Fall 2026 Final Project

## Author

- Emmet Quint

## Project Description

This project automates a physical lab pod of three Cisco ISR 4331 routers and two Catalyst 3650 switches from an Ubuntu control node running under WSL on Windows. A single Ansible playbook, `site.yml`, runs seven roles that take the pod from basic reachability to a working network. They configure hostnames and addressing, EIGRP AS 100 across the router triangle, VLANs with an LACP EtherChannel trunk and HSRP gateways, NTP and logging, and finally back up every device's configuration. RESTCONF is used to read and change a switch through its API. A Dockerized config pipeline, run by GitHub Actions on every push, validates the addressing in the Ansible inventory and fails the build on mistakes such as a duplicate address or a mismatched link. An MCP-based AI agent with a Streamlit front end audits the live pod in plain English.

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

The full diagram is in [`documentation/network_diagram.png`](documentation/network_diagram.png).

## Repository Layout

```
├── ansible.cfg                  # points at inventory/hosts.yml, prompts for the device password
├── site.yml                     # master playbook: runs every role in order
├── inventory/
│   ├── hosts.yml                # routers: R1–R3, switches: SW1–SW2
│   ├── group_vars/              # connection settings, NTP/logging, EIGRP AS, VLANs
│   └── host_vars/               # per-device interfaces, loopbacks, EIGRP networks, HSRP
├── roles/                       # connectivity, base, eigrp, vlan, hsrp, services, backup
├── collections/requirements.yml # cisco.ios, ansible.netcommon
├── backups/                     # running configs saved by the backup role (git-ignored)
├── restconf/                    # RESTCONF GET of SW1's interfaces; PUT and DELETE of its Loopback1
├── config-pipeline/             # generate.py, template.j2, Dockerfile: validates the inventory
├── .dockerignore                # limits the config-pipeline image build to the files it needs
├── .github/workflows/network-ci.yml  # CI: config pipeline (Docker) + ansible-lint
├── .ansible-lint                # lint profile and the paths it covers
├── requirements.txt             # Python packages for the control node (Ansible, agent)
├── agent/                       # MCP server + Streamlit app
└── documentation/               # white paper, network diagram, testing results
```

## Bootstrapping the Devices

Ansible connects over SSH, so each of the five devices must first be bootstrapped by hand through a console cable. On each device, enter the following. Replace `<hostname>` with the device's name from `inventory/hosts.yml` (`R1`, `R2`, `R3`, `SW1` or `SW2`), and `<password>` with the device password. Use the same password on all five devices, because Ansible asks for it once per run.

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

The control node is Ubuntu running under WSL (Windows Subsystem for Linux). From the Ubuntu shell, which must be able to reach the pod's management network (`192.168.0.0/24`):

```bash
git clone https://github.com/emmetq/network-automation-final.git && cd network-automation-final
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Running the config pipeline locally also needs Docker. On WSL, Docker Desktop for Windows with WSL integration enabled works.

The device password is not stored in the repo. `ansible.cfg` sets `ask_pass = true`, so each playbook run starts with an `SSH password:` prompt. Enter the password for the `admin` user, and Ansible uses it for all five devices.

## Running the Playbook

Run this from the repository root:

```bash
ansible-playbook site.yml
```

Each stage is a role with its own tag, so a single stage can still be run on its own. The connectivity check is tagged `always`, so it runs first every time:

```bash
ansible-playbook site.yml --tags eigrp          # one stage
ansible-playbook site.yml --tags base,eigrp     # several stages
ansible-playbook site.yml --check --diff        # dry run: show what would change
ansible-playbook site.yml --limit SW1           # one device
```

The roles hold no addresses. All device data lives in `inventory/group_vars/` and `inventory/host_vars/`, so changing the network means editing variables, not tasks.

### What Each Role Does

`site.yml` runs these roles in order:

1. **`connectivity`** (all devices) runs `show version` on all five devices to confirm Ansible can reach and log in to each one. Its play sets `any_errors_fatal`, so if any device fails this check, the run stops before anything changes.
2. **`base`** (all devices) sets hostnames and a login banner, addresses and describes the router-triangle links, labels the switch uplinks, and enables RESTCONF on SW1 (`base_restconf_enabled`).
3. **`eigrp`** (routers) creates three loopbacks on each router and configures EIGRP AS 100 (passive by default) to advertise the transit links, loopbacks, and VLAN subnets.
4. **`vlan`** (switches) creates VLAN 10 (DATA) and VLAN 20 (VOICE), and builds the router trunk and the SW1–SW2 LACP EtherChannel trunk, labeling each member.
5. **`hsrp`** (routers) configures router-on-a-stick subinterfaces with HSRP on R1 and R3. R2 has no `hsrp_gateways` and is skipped.
6. **`services`** (all devices) points every device at NTP server `216.239.35.0` (time.google.com), sets `logging buffered 16384`, and saves the config if those settings changed.
7. **`backup`** (all devices) saves the running config to startup if they differ, then writes each device's running config to `backups/<hostname>.cfg`. The folder is git-ignored because the configs contain password hashes. The comparison ignores certificate data, which IOS XE stores differently in the two configs (`backup_save_ignore_lines`).

## RESTCONF

**`restconf/restconf-get.py`** sends a RESTCONF GET to `https://192.168.0.21/restconf/data/ietf-interfaces:interfaces` on SW1, then prints `<Response [200]>` and the interface JSON. It prompts for the device password.

```bash
python3 restconf/restconf-get.py
```

The script asks for the password at runtime with `getpass`, so the password is never stored in the file.

**`restconf/restconf-put.py`** sends a RESTCONF PUT to `.../ietf-interfaces:interfaces/interface=Loopback1` on SW1. It creates Loopback1 (`10.4.1.1/32`, description `RESTCONF Loopback`) and prints `<Response [201]>`, or `<Response [204]>` if Loopback1 already existed and was replaced. **`restconf/restconf-delete.py`** sends a DELETE to the same URL, which removes Loopback1 and prints `<Response [204]>`; it returns 404 if the interface doesn't exist. Both prompt for the device password the same way.

```bash
python3 restconf/restconf-put.py
python3 restconf/restconf-delete.py
```

You can check the result on SW1 with `show ip interface brief | include Loopback1`. Loopback1 is managed only through RESTCONF, so it is not in the Ansible inventory and the config pipeline does not check it.

## Config Pipeline (Git + Docker + CI/CD)

**`config-pipeline/generate.py`** validates the Ansible inventory, which is the single source of truth for the network's addressing. It reads the inventory with `ansible-inventory --list`, so `group_vars` and `host_vars` are merged exactly as they are when `site.yml` runs. It then collects every address Ansible configures and checks that:

- every address is valid and used only once;
- both ends of every point-to-point link exist, on two different devices;
- every EIGRP `network` statement covers an address on that router, and every EIGRP neighbor interface has an address;
- each HSRP virtual IP sits in its gateway subnet and isn't a real address, HSRP peers agree on the virtual IP, and their priorities differ.

It exits non-zero if any check fails. Otherwise it renders a preview config for each device from `template.j2` into `configs/`.

The GitHub Actions workflow in `.github/workflows/network-ci.yml` runs two jobs on every push and pull request:

- **`generate`** builds the pipeline's Docker image, runs the generator in it, and uploads the generated configs as the `device-configs` artifact. A bad inventory fails the run.
- **`ansible-lint`** syntax-checks `site.yml` and lints the playbook, roles and inventory with `ansible-lint` (`production` profile, configured in `.ansible-lint`).

To run the pipeline locally the same way CI does, build the image from the repository root, so that it can read the inventory:

```bash
docker build -f config-pipeline/Dockerfile -t config-pipeline .
docker run --rm config-pipeline
```

The container prints each generated config. To also write the files to `config-pipeline/configs/`, mount that folder as CI does:

```bash
docker run --rm -v "$PWD/config-pipeline/configs:/app/config-pipeline/configs" config-pipeline
```

Or without Docker:

```bash
pip install -r config-pipeline/requirements.txt
python3 config-pipeline/generate.py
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
- [Network diagram](documentation/network_diagram.png)
- [Testing results](documentation/testing_results.md)
