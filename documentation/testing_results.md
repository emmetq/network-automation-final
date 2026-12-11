# Testing Results

This file holds the evidence behind Section 4 of the [white paper](whitepaper.md). Each test lists what it shows, how the evidence was captured, the expected result, and the actual output.

Device output comes from read-only `show` commands and pings, so capturing it changed nothing on the devices. Each command's full output is saved as `evidence/<device>/<command>.txt` (for example, [`evidence/R1/show_ip_eigrp_neighbors.txt`](evidence/R1/show_ip_eigrp_neighbors.txt)). The outputs below are trimmed copies of those files. Screenshots are in `images/`.

## Summary

| # | Test | Evidence | Result |
|---|------|----------|--------|
| 1 | [Ansible deployment and idempotency](#1-ansible-deployment-and-idempotency) | `evidence/site-run-*.txt` | PASS |
| 2 | [EIGRP routing](#2-eigrp-routing) | `evidence/R*/` | PASS |
| 3 | [HSRP gateways](#3-hsrp-gateways) | `evidence/R1/`, `evidence/R3/` | PASS |
| 4 | [VLANs, trunks and EtherChannel](#4-vlans-trunks-and-etherchannel) | `evidence/SW*/` | PASS |
| 5 | [RESTCONF](#5-restconf) | `evidence/restconf-*.txt` | PASS |
| 6 | [CI pipeline](#6-ci-pipeline) | GitHub Actions runs, `images/` | PASS |
| 7 | [AI agent audit](#7-ai-agent-audit) | `images/` | PASS |

---

## 1. Ansible deployment and idempotency

**Shows:** `site.yml` configures all five devices without failures, and a second run changes nothing.

**Capture:**

```bash
ansible-playbook site.yml | tee documentation/evidence/site-run-1.txt
ansible-playbook site.yml | tee documentation/evidence/site-run-2.txt
```

**Expected:** Both runs finish with `failed=0` and `unreachable=0` on every device. The second run shows `changed=0` on all five devices.

**Actual**:

```
PLAY RECAP *********************************************************************
R1                         : ok=12   changed=7    unreachable=0    failed=0    skipped=1    rescued=0    ignored=0   
R2                         : ok=11   changed=6    unreachable=0    failed=0    skipped=2    rescued=0    ignored=0   
R3                         : ok=12   changed=8    unreachable=0    failed=0    skipped=1    rescued=0    ignored=0   
SW1                        : ok=14   changed=9    unreachable=0    failed=0    skipped=1    rescued=0    ignored=0   
SW2                        : ok=13   changed=8    unreachable=0    failed=0    skipped=2    rescued=0    ignored=0  
 
...

PLAY RECAP *********************************************************************
R1                         : ok=12   changed=0    unreachable=0    failed=0    skipped=1    rescued=0    ignored=0   
R2                         : ok=11   changed=0    unreachable=0    failed=0    skipped=2    rescued=0    ignored=0   
R3                         : ok=12   changed=0    unreachable=0    failed=0    skipped=1    rescued=0    ignored=0   
SW1                        : ok=14   changed=0    unreachable=0    failed=0    skipped=1    rescued=0    ignored=0   
SW2                        : ok=13   changed=0    unreachable=0    failed=0    skipped=2    rescued=0    ignored=0      
```

---

## 2. EIGRP routing

**Shows:** All three triangle links form EIGRP adjacencies, every router learns the others' routes, and the loopbacks reach each other.

**Capture:** `show ip eigrp neighbors` and `show ip route eigrp` on R1, R2 and R3, and a ping from each router's Loopback0 to the other two routers' Loopback0 (for example, `ping 10.3.0.1 source Loopback0 repeat 5` on R1). Saved in `evidence/R1/`, `evidence/R2/` and `evidence/R3/`.

**Expected:**

| Router | Neighbors (address, interface) |
|---|---|
| R1 | 10.0.12.2 on Gi0/0/0, 10.0.13.2 on Se0/1/0 |
| R2 | 10.0.12.1 on Gi0/0/0, 10.0.23.1 on Gi0/0/1 |
| R3 | 10.0.23.2 on Gi0/0/0, 10.0.13.1 on Se0/1/0 |

- `show ip route eigrp` on each router lists the other routers' loopbacks (`10.N.{0,1,2}.1/32`) and the link it is not on.
- Each ping succeeds 5/5 (`!!!!!`, `Success rate is 100 percent`).

**Actual:**

```
R1# show ip eigrp neighbors
EIGRP-IPv4 Neighbors for AS(100)
H   Address                 Interface              Hold Uptime   SRTT   RTO  Q  Seq
                                                   (sec)         (ms)       Cnt Num
1   10.0.13.2               Se0/1/0                  11 02:54:02    1   100  0  19
0   10.0.12.2               Gi0/0/0                  12 02:54:02    1   100  0  17
```

```
R2# show ip eigrp neighbors
EIGRP-IPv4 Neighbors for AS(100)
H   Address                 Interface              Hold Uptime   SRTT   RTO  Q  Seq
                                                   (sec)         (ms)       Cnt Num
1   10.0.23.1               Gi0/0/1                  11 02:54:02    1   100  0  18
0   10.0.12.1               Gi0/0/0                  14 02:54:02    1   100  0  29
```

```
R3# show ip eigrp neighbors
EIGRP-IPv4 Neighbors for AS(100)
H   Address                 Interface              Hold Uptime   SRTT   RTO  Q  Seq
                                                   (sec)         (ms)       Cnt Num
1   10.0.13.1               Se0/1/0                  14 02:54:02    1   100  0  30
0   10.0.23.2               Gi0/0/0                  12 02:54:02    1   100  0  18
```

```
R1# ping 10.2.0.1 source Loopback0 repeat 5
Type escape sequence to abort.
Sending 5, 100-byte ICMP Echos to 10.2.0.1, timeout is 2 seconds:
Packet sent with a source address of 10.1.0.1 
!!!!!
Success rate is 100 percent (5/5), round-trip min/avg/max = 1/1/1 ms
```

---

## 3. HSRP gateways

**Shows:** R1 and R3 share the VLAN gateways, with the active role split between them.

**Capture:** `show standby brief` on R1 and R3. Saved in `evidence/R1/` and `evidence/R3/`.

**Expected:**

| VLAN | Virtual IP | Active | Standby |
|---|---|---|---|
| 10 | 192.168.10.1 | R1 (priority 110) | R3 (priority 100) |
| 20 | 192.168.20.1 | R3 (priority 110) | R1 (priority 100) |

**Actual:**

```
R1# show standby brief
P indicates configured to preempt.
                     |
Interface   Grp  Pri P State   Active          Standby         Virtual IP
Gi0/0/1.10  10   110 P Active  local           192.168.10.3    192.168.10.1
Gi0/0/1.20  20   100 P Standby 192.168.20.3    local           192.168.20.1
```

```
R3# show standby brief
P indicates configured to preempt.
                     |
Interface   Grp  Pri P State   Active          Standby         Virtual IP
Gi0/0/1.10  10   100 P Standby 192.168.10.2    local           192.168.10.1
Gi0/0/1.20  20   110 P Active  local           192.168.20.2    192.168.20.1
```
---

## 4. VLANs, trunks and EtherChannel

**Shows:** Both switches carry VLANs 10 and 20, the router uplinks and the inter-switch link trunk only those VLANs, and all four EtherChannel members are bundled.

**Capture:** `show vlan brief`, `show interfaces trunk` and `show etherchannel summary` on SW1 and SW2. Saved in `evidence/SW1/` and `evidence/SW2/`.

**Expected:**

- `show vlan brief`: VLAN 10 `DATA` and VLAN 20 `VOICE`, both `active`.
- `show interfaces trunk`: Gi1/0/1 and Po1 trunking, with `Vlans allowed on trunk` = `10,20`.
- `show etherchannel summary`: `Po1(SU)` using `LACP`, with Gi1/0/21, Gi1/0/22, Gi1/0/23 and Gi1/0/24 all `(P)`.

**Actual:**

```
SW1# show vlan brief
VLAN Name                             Status    Ports
---- -------------------------------- --------- -------------------------------
1    default                          active    Gi1/0/2, Gi1/0/3, Gi1/0/4, Gi1/0/5, Gi1/0/6, Gi1/0/7, Gi1/0/8, Gi1/0/9, Gi1/0/10, Gi1/0/11, Gi1/0/12, Gi1/0/13, Gi1/0/14, Gi1/0/15, Gi1/0/16, Gi1/0/17, Gi1/0/18, Gi1/0/19, Gi1/0/20, Gi1/1/1, Gi1/1/2, Gi1/1/3, Gi1/1/4
10   DATA                             active    
20   VOICE                            active    
```

```
SW1# show interfaces trunk
Port        Mode             Encapsulation  Status        Native vlan  
Gi1/0/1     on               802.1q         trunking      1
Po1         on               802.1q         trunking      1

Port        Vlans allowed on trunk
Gi1/0/1     10,20
Po1         10,20

Port        Vlans allowed and active in management domain
Gi1/0/1     10,20
Po1         10,20

Port        Vlans in spanning tree forwarding state and not pruned
Gi1/0/1     10,20
Po1         10,20
```

```
SW1# show etherchannel summary
Flags:  D - down        P - bundled in port-channel
        I - stand-alone s - suspended
        H - Hot-standby (LACP only)
        R - Layer3      S - Layer2
        U - in use      f - failed to allocate aggregator

        M - not in use, minimum links not met
        u - unsuitable for bundling
        w - waiting to be aggregated
        d - default port

        A - formed by Auto LAG


Number of channel-groups in use: 1
Number of aggregators:           1

Group  Port-channel  Protocol    Ports
------+-------------+-----------+-----------------------------------------------
1      Po1(SU)         LACP        Gi1/0/21(P)   Gi1/0/22(P)   Gi1/0/23(P)   
                                   Gi1/0/24(P)
```

```
SW2# show etherchannel summary
Flags:  D - down        P - bundled in port-channel
        I - stand-alone s - suspended
        H - Hot-standby (LACP only)
        R - Layer3      S - Layer2
        U - in use      f - failed to allocate aggregator

        M - not in use, minimum links not met
        u - unsuitable for bundling
        w - waiting to be aggregated
        d - default port

        A - formed by Auto LAG


Number of channel-groups in use: 1
Number of aggregators:           1

Group  Port-channel  Protocol    Ports
------+-------------+-----------+-----------------------------------------------
1      Po1(SU)         LACP        Gi1/0/21(P)   Gi1/0/22(P)   Gi1/0/23(P)   
                                   Gi1/0/24(P)
```

---

## 5. RESTCONF

**Shows:** SW1's interfaces can be read, and Loopback1 can be created and deleted, through the RESTCONF API.

**Capture:**

```bash
python3 restconf/restconf-get.py    | tee documentation/evidence/restconf-get.txt
python3 restconf/restconf-put.py    | tee documentation/evidence/restconf-put.txt
python3 restconf/restconf-delete.py | tee documentation/evidence/restconf-delete.txt
```

After the PUT and again after the DELETE, run `show ip interface brief | include Loopback1` on SW1.

**Expected:**

| Script | Response | On SW1 afterwards |
|---|---|---|
| `restconf-get.py` | `<Response [200]>` and the interfaces as JSON | (no change) |
| `restconf-put.py` | `<Response [201]>` | Loopback1 up, `10.4.1.1` |
| `restconf-delete.py` | `<Response [204]>` | Loopback1 gone |

**Actual:**

```
<Response [200]>
{
  "ietf-interfaces:interfaces": {
    "interface": [
      {
        "name": "GigabitEthernet0/0",
        "type": "iana-if-type:ethernetCsmacd",
        "enabled": true,
        "ietf-ip:ipv4": {
          "address": [
            {
              "ip": "192.168.0.21",
              "netmask": "255.255.255.0"
            }
          ]
        },
        "ietf-ip:ipv6": {}
      },  
... (output omitted)
```

```  
<Response [201]>
Loopback1 (10.4.1.1/32) is configured on SW1.
```

```
SW1#sh ip interface brief | include Loopback1
Loopback1              10.4.1.1        YES other  up                    up      
```

```
<Response [204]>
Loopback1 has been deleted from SW1.
```

---

## 6. CI pipeline

**Shows:** The GitHub Actions workflow passes on a valid commit and fails on a broken one.

| Run | What it shows | Expected | Link | Screenshot |
|---|---|---|---|---|
| Passing run | Both jobs green; `device-configs` artifact published | Pass | https://github.com/emmetq/network-automation-final/actions/runs/48701566551 | [ci-pass.png](images/ci-pass.png) |
| Duplicate IP test | R1's link to R2 given `10.0.12.2` | `generate` fails | https://github.com/emmetq/network-automation-final/actions/runs/48701269990 | [ci-duplicate-ip.png](images/ci-duplicate-ip.png) |

---

## 7. AI agent audit

**Shows:** The agent independently checks the live network against its design using its own `show` commands.

**Capture:** in the Streamlit app, ask the agent to audit the pod. Save a screenshot with the tool calls expanded, and paste the agent's summary below.

**Expected:** The agent reports the EIGRP adjacencies, VLANs, trunks and HSRP roles as matching the design, and cites the `show` commands it ran.

**Actual:**

![Agent audit](images/agent-audit.png)

```
COMPREHENSIVE POD AUDIT REPORT
SUMMARY: ALL SYSTEMS OPERATIONAL AND COMPLIANT
After a detailed review of all five devices (R1, R2, R3, SW1, SW2) against the design specification, the pod is correctly configured with no discrepancies found.

DETAILED AUDIT RESULTS:  
  
... (output omitted) 
  
CONCLUSION
✅ POD AUDIT: PASSED - ALL SYSTEMS COMPLIANT WITH DESIGN SPECIFICATION

The entire network pod has been thoroughly audited against the design specification. All 13 major components (router interfaces, loopback addressing, EIGRP topology, VLAN configuration, EtherChannel setup, subinterface routing, HSRP redundancy, NTP, logging, RESTCONF, trunk connections, and hostname configuration) are correctly implemented and operational.

Zero discrepancies found.
```

