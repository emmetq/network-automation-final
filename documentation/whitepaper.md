# Automating a Physical Network Pod with Ansible, RESTCONF, CI/CD, and an AI Agent

**CNIT 381: Network Programmability &  Automation — Final Project, Fall 2026**
**Author:** Emmet Quint

## Abstract

This paper describes the automation of a physical lab network of three Cisco ISR 4331 routers and two Catalyst 3650 switches. A single Ansible playbook, built from seven roles, takes the pod from basic SSH reachability to a working routed and switched network. The roles configure addressing, EIGRP, VLANs with a redundant EtherChannel trunk, HSRP first-hop redundancy, and network services, and they back up every device. RESTCONF adds a model-driven API for reading and changing a switch. A containerized config pipeline, run by GitHub Actions on every push, checks the network's intended addressing and lints the Ansible code, blocking bad changes. Finally, an AI agent built on the Model Context Protocol (MCP) independently audits the live network against its design. The paper covers the design, the automation approach, the challenges met, the verification results, and what it would take to run this approach in production.

## 1. Design

### 1.1 Topology

The pod has two layers. Three routers (R1, R2, R3) form a fully meshed triangle, so every router has two paths to every other router. R1 and R2 are joined by Gigabit Ethernet, R2 and R3 by Gigabit Ethernet, and R1 and R3 by a serial link. Two access switches (SW1, SW2) hang off the triangle. SW1 trunks up to R1, SW2 trunks up to R3, and the two switches are joined to each other by a four-port EtherChannel. The full topology is shown in `network_diagram.png`.

All five devices are managed out of band. The dedicated management ports (`GigabitEthernet0` on the routers, `GigabitEthernet0/0` on the switches) sit on `192.168.0.0/24`, which the Ansible control node can reach directly. Keeping management traffic off the production links means that a mistake in the routing or VLAN configuration cannot cut off the automation that would fix it.

### 1.2 Addressing Scheme

The addressing is designed so that an address tells you where it lives:

| Purpose | Scheme | Example |
|---|---|---|
| Management | `192.168.0.0/24`; routers `.1x`, switches `.2x` | R2 = `192.168.0.12`, SW1 = `192.168.0.21` |
| Router-to-router links | `10.0.XY.0/30`, where X and Y are the router numbers | R1–R3 = `10.0.13.0/30` |
| Router loopbacks | `10.N.{0,1,2}.1/32`, where N is the router number | R3 Loopback1 = `10.3.1.1` |
| User VLANs | `192.168.V.0/24`, where V is the VLAN ID | VLAN 20 = `192.168.20.0/24` |

The point-to-point links use /30 masks, which give exactly the two host addresses a link needs. The loopbacks use /32 host routes, so each one appears in the routing table as a single, unambiguous destination. Matching the VLAN subnet to the VLAN ID means an engineer can read the VLAN from an IP address (and the reverse) without looking anything up.

### 1.3 Routing: EIGRP

The routers run EIGRP in autonomous system 100. EIGRP suits this network for several reasons:

- **All-Cisco hardware.** The pod is entirely Cisco IOS XE, so EIGRP's Cisco origin is no drawback here, and it needs less configuration than OSPF's areas and router IDs for a network this small.
- **Fast convergence.** EIGRP's DUAL algorithm precomputes loop-free backup routes (feasible successors). In a triangle, every router has a backup path to every destination, so a failed link can be routed around almost immediately without recomputing the whole topology.
- **Mixed link speeds.** The triangle mixes Gigabit Ethernet with a much slower serial link. EIGRP's metric accounts for bandwidth and delay, so traffic prefers the Gigabit path and uses the serial link only as a backup.

Each router uses `passive-interface default` and turns adjacency on only for its two triangle links. The VLAN subnets and loopbacks are still advertised, but the routers never try to form neighbors across user VLANs, where no router belongs. In addition, the `network` statements for the links and loopbacks use `0.0.0.0` wildcard masks to name exact interface addresses. This prevents a broad statement from accidentally enabling EIGRP on an interface it was never meant to touch.

### 1.4 VLANs and First-Hop Redundancy

Both switches carry two user VLANs: VLAN 10 (DATA) and VLAN 20 (VOICE). Keeping voice and data separate is standard practice. It keeps broadcast domains small and lets each class of traffic get its own policy later, such as QoS for voice. No management VLAN is needed, because management runs on the separate out-of-band network described above.

Inter-VLAN routing uses router-on-a-stick. Both R1 and R3 have 802.1Q subinterfaces (`Gi0/0/1.10` and `Gi0/0/1.20`) for each VLAN. Having two gateway routers only adds redundancy if hosts can fail over between them, so the two routers share virtual gateway addresses (`192.168.10.1` and `192.168.20.1`) using HSRP. The active role is split between them: R1 has the higher priority for VLAN 10 and R3 for VLAN 20. Each router normally forwards one VLAN's traffic and stands by for the other, so both uplinks carry load while still protecting each other. `preempt` ensures that the preferred router takes its role back once it recovers.

### 1.5 Trunking

SW1 and SW2 are joined by an LACP EtherChannel (`Port-channel1`) built from four physical links, `Gi1/0/21–24`. Bundling the links gives four times the bandwidth of a single link, and the trunk survives the loss of any three member links. Spanning tree treats the bundle as one logical link, so the parallel cables do not create loops that would leave three links blocked. LACP (`mode active`) was chosen over a static bundle because it negotiates with the other switch. A miscabled or misconfigured member is kept out of the bundle instead of silently causing a loop.

Every trunk (the inter-switch EtherChannel and both router uplinks) is restricted with `switchport trunk allowed vlan 10,20`. This keeps unused VLANs, including the default VLAN 1, off the trunks, which reduces unneeded broadcast traffic and the room for mistakes.

## 2. Automation Approach

### 2.1 Bootstrapping

Automation needs a foothold. Each device was first configured by hand at the console with a hostname, domain name, local admin user, management IP address, RSA keys, and SSH-only VTY lines. This is the minimum Ansible needs to log in. Everything beyond it is done by Ansible.

### 2.2 Ansible Structure

The Ansible code follows the standard layout of one entry-point playbook, reusable roles, and an inventory that holds all the data:

```
ansible.cfg            # inventory path, roles path, password prompt
site.yml               # the single playbook: one play per stage, in order
inventory/
  hosts.yml            # routers: R1–R3, switches: SW1–SW2
  group_vars/          # connection settings, banner, NTP, logging, EIGRP AS, VLANs
  host_vars/           # per-device interfaces, loopbacks, EIGRP networks, HSRP
roles/                 # connectivity, base, eigrp, vlan, hsrp, services, backup
```

`inventory/hosts.yml` groups the devices into `routers` and `switches`. `ansible.cfg` points at that inventory and prompts for the device password at the start of every run. The devices are reached over SSH with `network_cli`, using the `cisco.ios` collection. Most tasks use `ios_config`, which only sends commands that are not already in the running configuration. Where the running configuration cannot show the desired state, the roles use the collection's resource modules instead: `ios_vlans` for VLANs and `ios_interfaces` for an interface's enabled state (Section 3 explains why). Together these make the playbook safe to run again: a second run reports no changes.

The project started as six numbered playbooks, each with its addresses written directly into its tasks, which had to be run one by one in the right order. These were reorganized into a single playbook, `site.yml`, that runs one role for each stage:

1. **`connectivity`** (all devices) confirms that Ansible can log in to all five devices before anything changes. Its play sets `any_errors_fatal`, so if any device fails this check, the run stops before a single device is left half-configured.
2. **`base`** (all devices) sets hostnames, the login banner, link addresses and descriptions, and enables RESTCONF on SW1.
3. **`eigrp`** (routers) builds the loopbacks and the routing process.
4. **`vlan`** (switches) creates the VLANs, the router trunks, and the EtherChannel.
5. **`hsrp`** (routers) builds the router-on-a-stick subinterfaces with HSRP on R1 and R3. R2 defines no gateways, so the role does nothing there.
6. **`services`** (all devices) configures NTP and buffered logging.
7. **`backup`** (all devices) saves each running configuration to startup and writes a copy to a local `backups/` folder. The folder is kept out of Git, because the configurations contain password hashes.

The order follows the dependencies. Routing needs addressed links, inter-VLAN gateways need routing to reach the rest of the network, and backups are only meaningful once the configuration is final. The old VLAN playbook configured both switches and routers. It became two roles, `vlan` and `hsrp`, so that each role works on one kind of device.

The roles contain no addresses. Every value that differs between devices, such as interface addresses, loopbacks, EIGRP networks, and HSRP priorities, lives in `inventory/host_vars/`, and shared values live in `inventory/group_vars/`. Each role's `defaults/main.yml` documents the variables it expects. Changing the network now means editing data rather than tasks, and the same roles could configure a different pod given a different inventory.

The whole pod is built with one command, `ansible-playbook site.yml`. Each role has a tag, so one stage can still be run on its own (for example, `--tags eigrp`), and the connectivity check is tagged to run every time. Because each role has one job, a failure still points straight at the layer of the network that caused it.

### 2.3 What RESTCONF Added

Ansible's `network_cli` connection drives the device the way a person would, by sending CLI text and reading text back. RESTCONF exposes the device's configuration and state as structured data defined by YANG models, over HTTPS. The project used it in two ways on SW1:

- **Read:** `restconf/restconf-get.py` sends a GET for the `ietf-interfaces` model and receives the interfaces as JSON. Software can use that data directly, with no need to parse `show` output, which can change between IOS versions.
- **Write:** `restconf/restconf-put.py` creates Loopback1 and `restconf/restconf-delete.py` removes it. Like the GET script, both prompt for the password instead of storing it.

Loopback1 is managed only through RESTCONF. It is deliberately left out of the Ansible inventory, so Ansible never configures it and the config pipeline does not check it.

RESTCONF shows a model-driven alternative to screen-scraping. The data is self-describing and validated against a schema, and the same request works on any device that supports the standard `ietf-interfaces` model.

### 2.4 What the CI Pipeline Guards Against

The config pipeline validates the same data that Ansible deploys. The Ansible inventory is the single source of truth for the network's addressing. `generate.py` reads it with `ansible-inventory --list`, so `group_vars` and `host_vars` are merged exactly as they are when `site.yml` runs. It collects every address Ansible configures: the management addresses, the router links, the loopbacks, and the HSRP gateway subinterfaces. It then checks that:

- every address is a valid IP with a valid mask, and no address is assigned to two interfaces;
- both ends of every point-to-point link exist, in the same subnet, on two different devices;
- every EIGRP `network` statement covers an address on that router, and every interface EIGRP forms neighbors on has an address;
- each HSRP virtual IP is in its gateway's subnet and is not also a real interface address, HSRP peers agree on the virtual IP, and their priorities differ so one router is clearly active.

If every check passes, a Jinja2 template renders a preview of each device's addressing.

The pipeline originally read a separate intent file, `devices.yml`, which Ansible never used. The two files had already drifted apart: their interface descriptions differed, and `devices.yml` had a typo that no check could catch. Pointing the pipeline at the inventory removed that file and the drift with it. The inventory also holds design data that `devices.yml` never had, such as EIGRP networks and HSRP settings, which allowed the deeper checks above. Because the checks compare related values, a single typo is often reported more than once. For example, giving R1's link to R2 the address `10.0.12.2` is reported as a duplicate IP, and also as an EIGRP `network` statement that no longer matches any address on R1.

The generator runs in a Docker container, so it behaves the same on a laptop as on a build server, without anyone installing Python packages by hand. A GitHub Actions workflow builds the image and runs the generator in it on every push and pull request, so CI runs exactly what a developer runs locally, and a broken Dockerfile fails the build. A valid inventory passes and publishes the generated configurations as a downloadable build artifact. An invalid one makes the generator exit with an error, which fails the run and marks the commit as broken before it can be relied on. The mistakes it catches, such as duplicate addresses or the two ends of a link in different subnets, are easy to make by hand and can be costly on a live network. A duplicate address can take down a link or an EIGRP adjacency in ways that are slow to diagnose.

A second job in the same workflow checks the Ansible code. It installs the same Ansible versions as the control node and runs `ansible-playbook site.yml --syntax-check`. It then runs `ansible-lint` with its strictest (`production`) profile. The linter enforces Ansible best practices, such as fully qualified module names, named tasks, and role-prefixed variable names, and it also applies YAML formatting rules. A `.ansible-lint` file limits it to the Ansible content, so the Python, Docker, and agent code are not linted as Ansible. Neither check connects to a device, so the job needs no credentials.

### 2.5 AI Agent Audit

As a final, independent check, an AI agent inspects the live network. `agent/net_mcp_server.py` is an MCP server that gives the model tools to list devices, run `show` commands, apply configuration, and save it, all through Netmiko. `agent/network_app.py` is a Streamlit web app that sends a plain-English request to Claude along with those tools. The app's system prompt contains the intended design: the links, loopbacks, VLANs, trunks, and HSRP roles. Asked to audit the pod, the agent gathers its own evidence with `show` commands and reports anything that differs from the design. The app shows every tool call and its output, so each conclusion can be traced to the device output behind it. A second page in the app is a live dashboard of interface status on all five devices.

### 2.6 Why Automate

Configuring five devices by hand means typing several hundred commands, and every one is a chance for a typo. Automation turns the configuration into reviewed, version-controlled files that produce the same result every time they run. Every change is recorded in Git history, and the CI pipeline catches a class of addressing errors before they reach the network. The same playbook rebuilds the whole pod after a reset in minutes. Bootstrapped devices can be brought to the full configuration with one command instead of an afternoon at the console.

## 3. Challenges

**Using WSL as the control node.** The course assumes the DEVASC VM as the Ansible control node, but this project ran from Ubuntu on WSL on a Windows laptop. The control node needs direct reach to the `192.168.0.0/24` management network. Making the decision to run the control node from WSL on Windows rather than from the course DEVASC VM meant installing and configuring several packages that were set up by default in the VM.

**Bootstrapping order.** The hand-entered bootstrap has to happen in the right order. The hostname is a global configuration command, and RSA key generation fails unless both a hostname and a domain name are set. The management interface also needs an address, a mask, and `no shutdown` before SSH can reach it. These steps are written down in the README, so the pod can be rebuilt from scratch.

**Handling credentials.** Several parts of the project need the device password, and an early version of the AI agent had it hardcoded in its source. The fix was to read it from an environment variable at runtime. A less obvious problem followed. The MCP server runs as a separate process, and the MCP client library deliberately passes only a short list of safe environment variables to it. The password therefore had to be handed to the server process explicitly. On the Ansible side, Ansible Vault was replaced with a password prompt. Ansible Vault is the secure way to handle secrets within Ansible but I found it unnecessary for a project at this scale.

**Restructuring the Ansible code.** Converting the inventory from INI to YAML silently dropped the `[all:vars]` block. That block held the connection settings (`network_cli`, the `ios` network OS, the `admin` user, and the `paramiko` SSH client). Without them, Ansible would have treated the switches and routers as ordinary Linux hosts. The settings were restored in `inventory/group_vars/all.yml`, which is also where Ansible best practice puts them. A second problem reached CI: an INI-format copy of the old inventory was committed as `inventory.yml` by mistake. The new `ansible-lint` job failed because the file was not valid YAML. Removing the stray file fixed it. This showed that the lint job catches broken files, not just style problems.

**Idempotency on a second run.** Running `site.yml` a second time reported changes on every device, along with an `ios_config` warning. The warning said the input lines should look the way they appear in the running configuration. `ios_config` decides what to send by comparing each line, as text, against `show running-config`, so a line that IOS stores or displays differently never matches and is sent again on every run. Comparing the roles' lines against the device backups found 25 such tasks with seven causes:

- `no shutdown` is never displayed, because an enabled interface simply has no `shutdown` line.
- `interface range GigabitEthernet1/0/21 - 24` is expanded by IOS into four separate interfaces.
- `no auto-summary` is the default on IOS XE 16 and is not displayed.
- `network 192.168.10.0 0.0.0.255` is displayed as `network 192.168.10.0`, because IOS drops a wildcard that equals the classful mask.
- `switchport` is the default on Catalyst 3650 ports and is not displayed.
- `standby 20 priority 100` sets the HSRP default and is not displayed.
- The VLANs are not in the running configuration at all. With the switches in VTP server mode, they are stored in `vlan.dat`.

The fixes follow the warning's advice. The roles now write lines exactly as IOS displays them: the EtherChannel members are listed one by one, classful `network` statements omit the wildcard, the priority line is sent only when it is not 100, and the default-only lines are gone. Where no line can describe the desired state, the roles use resource modules, which read the device's actual state: `ios_vlans` reads `show vlan`, and `ios_interfaces` sets `enabled: true`, which sends `no shutdown` only to an interface that is shut down. The problems came from the original six playbooks, which the restructured roles reproduced command for command. They went unnoticed because the playbooks had never been run twice in a row.

One task still reported a change on the switches after these fixes: NTP and logging, whose lines matched the running configuration exactly. The change came from saving, not from the lines. The task used `save_when: modified`, which saves whenever `show running-config` and `show startup-config` differ, and `ios_config` attaches the same warning to any changed task that has `lines`. Only the switches hold certificates: the smart-licensing CA and the self-signed certificate created for RESTCONF's HTTPS server. IOS XE prints a certificate as hex in the running configuration but stores it as a reference to an NVRAM file in the startup configuration. The two configurations could therefore never match, and every run saved again. The services task now uses `save_when: changed`, so it saves only when its own lines change. The backup role's final save still compares the full configurations, but it ignores certificate lines through `diff_ignore_lines`, so it saves only when something else is unsaved.

**Containerizing the pipeline around the inventory.** Once the generator read the Ansible inventory, it needed `ansible-core` inside its container. The image had been built on `python:3.11-slim`, but `ansible-core` 2.22 requires Python 3.13 or newer, so the base image moved to `python:3.14-slim`. The image also had to be built from the repository root rather than from `config-pipeline/`, because the inventory lives outside that folder. A build from the root would send everything in the repository to Docker, including the local virtual environment and the `.anthropic_key` file. A `.dockerignore` that admits only the inventory and the pipeline's own files keeps the build context to a few hundred bytes. It also keeps secrets out of the build.

**Adapting the agent to the real pod.** The agent came from a lab built on a simulated three-device network with different interface names. Its system prompt and tool descriptions still described that lab, which would have led the model to look for devices and interfaces that do not exist. Rewriting the prompt to hold the pod's actual design both fixed this and turned the agent into a real auditor, because it now has a design to compare the live network against.

## 4. Results

All seven tests passed. The full evidence for each one (commands, expected results, device output, and screenshots) is in [`testing_results.md`](testing_results.md). The raw output is in `documentation/evidence/`.

- **Ansible deployment and idempotency** ([details](testing_results.md#1-ansible-deployment-and-idempotency)). The first run of `site.yml` configured all five devices with no failed or unreachable hosts, reporting between 6 and 9 changes per device. A second run reported `changed=0` on every device, so the playbook is idempotent. Getting there took the fixes described in Section 3. The playbook also passes `ansible-playbook --syntax-check` and `ansible-lint` at the `production` profile, in CI and locally.
- **EIGRP routing** ([details](testing_results.md#2-eigrp-routing)). `show ip eigrp neighbors` showed exactly two neighbors on each router, on the expected interfaces, so all three triangle links formed adjacencies. Each router learned the other routers' loopbacks and the triangle link it is not attached to, and R2 learned both VLAN subnets through R1 and R3. All six loopback-to-loopback pings, from each router's Loopback0 to the other two, succeeded 5/5.
- **HSRP gateways** ([details](testing_results.md#3-hsrp-gateways)). `show standby brief` showed the active role split as designed: R1 active for VLAN 10 at priority 110, and R3 active for VLAN 20 at priority 110. Each router was the standby for the other VLAN, and preemption was enabled on every group.
- **VLANs, trunks and EtherChannel** ([details](testing_results.md#4-vlans-trunks-and-etherchannel)). Both switches showed VLAN 10 (DATA) and VLAN 20 (VOICE) as active. The router uplink (Gi1/0/1) and Port-channel1 were trunking with only VLANs 10 and 20 allowed. `show etherchannel summary` showed `Po1(SU)` running LACP on both switches, with all four members (Gi1/0/21–24) bundled.
- **RESTCONF** ([details](testing_results.md#5-restconf)). The GET script returned `<Response [200]>` and SW1's interfaces as JSON. The PUT script returned `<Response [201]>`, and `show ip interface brief` then listed Loopback1 at `10.4.1.1`, up/up. The DELETE script returned `<Response [204]>`, removing Loopback1.
- **CI pipeline** ([details](testing_results.md#6-ci-pipeline)). A test commit gave R1's link to R2 the address `10.0.12.2`, which already belongs to R2. The `generate` job, running the containerized pipeline against the Ansible inventory, failed with two errors: the duplicate IP, and R1's EIGRP `network 10.0.12.1 0.0.0.0` statement, which no longer matched any address on R1. Reverting the change produced a passing run in which both jobs succeeded and the generated configurations were published as an artifact. The same test had also failed when the pipeline still read `devices.yml`.
- **AI agent audit** ([details](testing_results.md#7-ai-agent-audit)). Asked to audit the whole pod against its design, the agent gathered its own evidence with `show` commands on all five devices. It reported the interfaces, loopbacks, EIGRP topology, VLANs, EtherChannel, subinterfaces, HSRP, trunks, and RESTCONF as compliant, with zero discrepancies. These conclusions agree with the device output above, which was captured separately.

## 5. Lessons Learned and Production Notes

**One source of truth.** The addressing used to live in two places: written into the playbooks, and in the pipeline's `devices.yml`. Nothing kept the two in step, so CI validated an intent that Ansible did not actually push. Now every address is defined once, in the Ansible inventory, and both Ansible and the pipeline read it from there. A change that fails validation fails CI before anyone runs it against the devices. In production, the next step would be to make deployment depend on that check, so `site.yml` runs only from a commit whose pipeline has passed.

**Deeper validation.** The pipeline now checks link endpoints, EIGRP networks, and HSRP consistency as well as addresses, and it syntax-checks and lints the Ansible code. Production could go further and check the switching design: for example, that each trunk carries every VLAN that has a gateway, and that the EtherChannel members match on both switches. Production should add a check-mode (`ansible-playbook site.yml --check --diff`) dry run against the devices, which shows exactly what would change before anything is applied.

**Credentials and access.** A shared local `admin` account is fine for a lab, but production should use per-user accounts through TACACS+ or RADIUS, with command logging. Automation secrets belong in a secrets manager, not in a prompt or an environment variable. RESTCONF should validate the device's certificate instead of skipping verification. Configuration backups contain password hashes, so this project keeps them out of the repository; production should store them in a private, access-controlled location. The type 5 (MD5) secrets should be replaced with type 9 (scrypt) hashes. EIGRP and HSRP should be authenticated so that a rogue device cannot join the routing domain or take over a gateway.

**Guardrails for the AI agent.** The agent's `show`-command tool is limited to read-only commands, but its `configure` tool can apply any configuration. In production, the agent should be read-only by default. Any change it proposes should need a human's approval and pass through the same validation pipeline as other changes, and every tool call should be logged. Used this way, as an independent auditor rather than an operator, the agent adds a useful second check without adding risk.
