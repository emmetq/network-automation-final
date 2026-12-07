import asyncio, os, sys
import streamlit as st
import traceback
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client, get_default_environment
from anthropic import Anthropic
from netmiko import ConnectHandler

MODEL = "claude-haiku-4-5"   # low-cost model

DEVICES = {
    "R1":  {"host": "192.168.0.11"},
    "R2":  {"host": "192.168.0.12"},
    "R3":  {"host": "192.168.0.13"},
    "SW1": {"host": "192.168.0.21"},
    "SW2": {"host": "192.168.0.22"},
}
# The device password comes from the NET_PASSWORD environment variable,
# so it is never stored in the repo.
PASSWORD = os.environ.get("NET_PASSWORD")
if not PASSWORD:
    st.error("NET_PASSWORD is not set. Run `read -s NET_PASSWORD && export "
             "NET_PASSWORD` before starting the app.")
    st.stop()
CREDS = {"device_type": "cisco_ios", "username": "admin",
         "password": PASSWORD, "secret": PASSWORD}

SYSTEM = """\
You inspect and configure a physical Cisco lab pod from plain-English requests.
All five devices run IOS XE. Refer to them by these names in tool calls:

- R1, R2, R3: ISR 4331 routers (mgmt 192.168.0.11, .12, .13)
- SW1, SW2: Catalyst 3650 switches (mgmt 192.168.0.21, .22)

Router triangle, EIGRP AS 100 (every router should have two EIGRP neighbors):
- R1 Gi0/0/0 10.0.12.1/30 <-> R2 Gi0/0/0 10.0.12.2/30
- R2 Gi0/0/1 10.0.23.2/30 <-> R3 Gi0/0/0 10.0.23.1/30
- R1 Serial0/1/0 10.0.13.1/30 <-> R3 Serial0/1/0 10.0.13.2/30
- Each router has Loopback0-2 at 10.<n>.0.1, 10.<n>.1.1, 10.<n>.2.1 /32, where
  n is the router number (R1 = 10.1.x.1). All are advertised into EIGRP.

Switching:
- VLAN 10 DATA (192.168.10.0/24) and VLAN 20 VOICE (192.168.20.0/24) exist on
  both switches.
- SW1 and SW2 are joined by an LACP EtherChannel trunk, Port-channel1
  (members Gi1/0/21-24), allowing VLANs 10 and 20.
- SW1 Gi1/0/1 trunks to R1 Gi0/0/1; SW2 Gi1/0/1 trunks to R3 Gi0/0/1.
- R1 and R3 route between the VLANs with subinterfaces Gi0/0/1.10 and
  Gi0/0/1.20 (R1 .2, R3 .3) and run HSRP with virtual gateways
  192.168.10.1 and 192.168.20.1. R1 is active for VLAN 10 and R3 for VLAN 20.
- SW1 has RESTCONF enabled and a Loopback1 at 10.4.1.1/32.

All devices use NTP server 216.239.35.0 and logging buffered 16384.

To read state, call run_show_command with a 'show' command. To change a
device, call configure(device, config) with the exact IOS commands (no
'configure terminal'), then verify the change with a show command. Be precise
with interface names and subnet masks. When asked to audit the pod, compare
what the devices report against the design above and clearly list anything
that does not match.
"""

# ---------------- Page 1: the agent ----------------
async def run_agent(question):
    """Run the agent once; return (steps, answer). steps = (tool, args, output)."""
    steps = []
    # The MCP server only inherits a few safe variables by default,
    # so pass the device password to it explicitly.
    params = StdioServerParameters(command=sys.executable,
                                   args=["net_mcp_server.py"],
                                   env={**get_default_environment(),
                                        "NET_PASSWORD": PASSWORD})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            mcp_tools = (await session.list_tools()).tools
            tools = [{"name": t.name, "description": t.description or "",
                      "input_schema": t.input_schema} for t in mcp_tools]
            client = Anthropic()
            messages = [{"role": "user", "content": question}]
            answer = ""
            while True:
                resp = client.messages.create(model=MODEL, max_tokens=4096,
                                               system=SYSTEM, messages=messages,
                                               tools=tools)
                if resp.stop_reason != "tool_use":
                    answer = "".join(b.text for b in resp.content
                                     if b.type == "text")
                    break
                messages.append({"role": "assistant", "content": resp.content})
                results = []
                for b in resp.content:
                    if b.type == "tool_use":
                        r = await session.call_tool(b.name, b.input)
                        out = r.content[0].text if r.content else ""
                        steps.append((b.name, b.input, out))
                        results.append({"type": "tool_result",
                                        "tool_use_id": b.id, "content": out})
                messages.append({"role": "user", "content": results})
    return steps, answer

def show_agent():
    st.title("Network Agent")
    st.write("Ask the agent to inspect or configure the pod (R1, R2, R3, SW1, SW2) in plain English.")
    question = st.text_input("What do you want to do?",
                             placeholder="Confirm EIGRP has two neighbors on each of R1, R2, and R3")
    if st.button("Run") and question:
        with st.spinner("The agent is working..."):
            try:
                steps, answer = asyncio.run(run_agent(question))
            except Exception as e:
                st.error(f"Error: {e}")
                traceback.print_exc()
                st.stop()
        if steps:
            st.subheader("What the agent did")
            for name, args, output in steps:
                st.write(f"Called `{name}` with `{args}`")
                with st.expander("Device output"):
                    st.code(output)
        st.subheader("Answer")
        st.write(answer)

# ---------------- Page 2: live dashboard ----------------
def pull_interfaces(device):
    conn = ConnectHandler(host=DEVICES[device]["host"], **CREDS)
    conn.enable()
    data = conn.send_command("show ip interface brief", use_textfsm=True)
    conn.disconnect()
    return data

def show_dashboard():
    st.title("Live Network Dashboard")
    st.write("Live interface status pulled from the real devices. Click Refresh to update.")
    st.button("Refresh")
    for device in DEVICES:
        st.subheader(device)
        try:
            data = pull_interfaces(device)
        except Exception as e:
            st.error(f"{device}: cannot reach device ({e})")
            continue
        if isinstance(data, list) and data:
            up = sum(1 for r in data if str(r.get("proto", "")).lower() == "up")
            st.metric("Interfaces up", f"{up} of {len(data)}")
            st.dataframe(data, use_container_width=True)
        else:
            st.code(data)

# ---------------- navigation ----------------
st.set_page_config(page_title="Network Tools", layout="wide")
page = st.sidebar.radio("Page", ["Network Agent", "Live Dashboard"])
if page == "Network Agent":
    show_agent()
else:
    show_dashboard()
