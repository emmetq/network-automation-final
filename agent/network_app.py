import asyncio, os, sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import streamlit as st
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client, get_default_environment
from anthropic import Anthropic
from netmiko import ConnectHandler

st.set_page_config(page_title="Pod Console", page_icon=":material/hub:",
                   layout="wide")

MODEL = "claude-haiku-4-5"   # low-cost model

DEVICES = {
    "R1":  {"host": "192.168.0.11"},
    "R2":  {"host": "192.168.0.12"},
    "R3":  {"host": "192.168.0.13"},
    "SW1": {"host": "192.168.0.21"},
    "SW2": {"host": "192.168.0.22"},
}
ROLES = {"R1": "ISR 4331 router", "R2": "ISR 4331 router",
         "R3": "ISR 4331 router", "SW1": "Catalyst 3650 switch",
         "SW2": "Catalyst 3650 switch"}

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

# Ready-made requests shown as buttons on the agent page.
QUICK_ACTIONS = [
    ("EIGRP neighbors", ":material/route:",
     "Confirm EIGRP has two neighbors on each of R1, R2, and R3."),
    ("VLANs and trunks", ":material/lan:",
     "Check that VLANs 10 and 20 exist on both switches and that the "
     "Port-channel1 trunk and both router trunks are up."),
    ("Loopback reachability", ":material/network_ping:",
     "From R1, ping every loopback on R2 and R3 and report which are reachable."),
    ("Full pod audit", ":material/fact_check:",
     "Audit the whole pod against its design and list anything that does "
     "not match."),
]

# ---------------- look and feel ----------------
# Only styles the page's own elements (the classes below), not Streamlit's
# internal markup, so it keeps working across Streamlit versions.
CSS = """
<style>
.hero {
  padding: 1.4rem 1.6rem 1.2rem;
  margin-bottom: 0.5rem;
  border: 1px solid #24324d;
  border-radius: 0.9rem;
  background:
    radial-gradient(circle at 100% 0%, rgba(34,211,238,0.16), transparent 55%),
    linear-gradient(135deg, #111a2e 0%, #0b1220 100%);
}
.hero-kicker {
  font-family: monospace;
  font-size: 0.75rem;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: #22d3ee;
}
.hero-title {
  font-size: 2rem;
  font-weight: 700;
  color: #f1f5f9;
  margin: 0.15rem 0 0.3rem;
}
.hero-sub { color: #94a3b8; font-size: 0.95rem; }
.hero-sub code { color: #cbd5e1; }
.chip {
  display: inline-block;
  margin: 0.7rem 0.4rem 0 0;
  padding: 0.15rem 0.6rem;
  border: 1px solid #24324d;
  border-radius: 999px;
  background: #0f172a;
  color: #cbd5e1;
  font-family: monospace;
  font-size: 0.75rem;
}
.dev-name { font-family: monospace; font-size: 1.35rem; font-weight: 700;
            color: #f1f5f9; }
.dev-meta { color: #94a3b8; font-size: 0.8rem; line-height: 1.4; }
.dev-meta code { color: #cbd5e1; background: none; padding: 0; }
.side-row { display: flex; justify-content: space-between;
            font-family: monospace; font-size: 0.8rem; color: #94a3b8;
            padding: 0.12rem 0; }
.side-row b { color: #e2e8f0; font-weight: 600; }
</style>
"""

def hero(kicker, title, subtitle, chips=()):
    chip_html = "".join(f'<span class="chip">{c}</span>' for c in chips)
    st.html(f'<div class="hero"><div class="hero-kicker">{kicker}</div>'
            f'<div class="hero-title">{title}</div>'
            f'<div class="hero-sub">{subtitle}</div>{chip_html}</div>')

# ---------------- Page 1: the agent ----------------
async def run_agent(question, history=(), on_step=None):
    """Run the agent once; return (steps, answer). steps = (tool, args, output).

    history holds earlier questions and answers as plain text, so follow-up
    questions have context. on_step, if given, is called with each tool call
    as soon as it finishes."""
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
            messages = list(history) + [{"role": "user", "content": question}]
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
                        step = (b.name, b.input, out)
                        steps.append(step)
                        if on_step:
                            on_step(step)
                        results.append({"type": "tool_result",
                                        "tool_use_id": b.id, "content": out})
                messages.append({"role": "user", "content": results})
    return steps, answer

def render_step(step):
    """Show one tool call: which device, what was run, and what came back."""
    name, args, output = step
    device = args.get("device", "")
    if name == "run_show_command":
        st.markdown(f":material/terminal: **{device}** &nbsp;`{args.get('command', '')}`")
    elif name == "configure":
        st.markdown(f":material/edit_note: **{device}** &nbsp;configuration change")
        st.code(args.get("config", ""), language=None)
    elif name == "save_config":
        st.markdown(f":material/save: **{device}** &nbsp;`write memory`")
    else:
        st.markdown(f":material/build: `{name}`")
    st.code(output or "(no output)", language=None, height=220)

def steps_label(steps):
    n = len(steps)
    return f"Ran {n} tool call{'s' if n != 1 else ''} on the pod"

def show_agent():
    hero("Pod console · AI agent", "Network Agent",
         "Ask about the pod or request a change in plain English. The agent "
         "reads the live devices through MCP tools and shows every command "
         "it runs.",
         chips=[MODEL, "5 devices", "MCP · Netmiko"])

    if "chat" not in st.session_state:
        st.session_state.chat = []

    with st.sidebar:
        if st.button("Clear conversation", icon=":material/delete_sweep:",
                     width="stretch", disabled=not st.session_state.chat):
            st.session_state.chat = []
            st.rerun()

    picked = None
    cols = st.columns(len(QUICK_ACTIONS))
    for col, (label, icon, prompt) in zip(cols, QUICK_ACTIONS):
        if col.button(label, icon=icon, width="stretch", help=prompt):
            picked = prompt

    for msg in st.session_state.chat:
        user = msg["role"] == "user"
        with st.chat_message(msg["role"], avatar=":material/person:" if user
                             else ":material/smart_toy:"):
            if msg.get("steps"):
                with st.status(steps_label(msg["steps"]), state="complete"):
                    for step in msg["steps"]:
                        render_step(step)
            st.markdown(msg["content"])

    typed = st.chat_input("Ask about the pod, or request a change…")
    question = typed or picked
    if not question:
        if not st.session_state.chat:
            st.caption("Pick a check above, or type your own request below.")
        return

    # Earlier turns go to the model as plain text, without tool transcripts.
    history = [{"role": m["role"], "content": m["content"]}
               for m in st.session_state.chat]
    st.session_state.chat.append({"role": "user", "content": question})
    with st.chat_message("user", avatar=":material/person:"):
        st.markdown(question)

    with st.chat_message("assistant", avatar=":material/smart_toy:"):
        status = st.status("Working on the pod…", expanded=True)
        def on_step(step):
            with status:
                render_step(step)
        try:
            steps, answer = asyncio.run(run_agent(question, history, on_step))
        except Exception as e:
            traceback.print_exc()
            status.update(label="The agent hit an error", state="error")
            steps, answer = [], f"**Error:** {e}"
        else:
            status.update(label=steps_label(steps), state="complete",
                          expanded=False)
        st.markdown(answer)
    st.session_state.chat.append({"role": "assistant", "content": answer,
                                  "steps": steps})

# ---------------- Page 2: live dashboard ----------------
STATE_LABELS = {"up": "🟢 Up", "down": "🔴 Down", "admin": "⚪ Admin down"}

def pull_interfaces(device):
    conn = ConnectHandler(host=DEVICES[device]["host"], conn_timeout=8, **CREDS)
    conn.enable()
    data = conn.send_command("show ip interface brief", use_textfsm=True)
    conn.disconnect()
    return data

def interface_state(row):
    status = str(row.get("status", "")).lower()
    proto = str(row.get("proto", "")).lower()
    if "administratively" in status:
        return "admin"
    return "up" if status == "up" and proto == "up" else "down"

def poll_device(device):
    """Return {"ok", "rows", "error"} for one device. Never raises."""
    try:
        data = pull_interfaces(device)
    except Exception as e:
        return {"ok": False, "rows": [], "error": str(e)}
    if not isinstance(data, list):
        return {"ok": True, "rows": [], "error": f"Unparsed output:\n{data}"}
    rows = [{"Interface": r.get("interface", ""),
             "IP address": r.get("ip_address", ""),
             "Status": r.get("status", ""),
             "Protocol": r.get("proto", ""),
             "State": STATE_LABELS[interface_state(r)],
             "_state": interface_state(r)} for r in data]
    return {"ok": True, "rows": rows, "error": None}

def poll_all():
    # Poll all five devices at once, so a refresh takes as long as the
    # slowest device instead of the sum of all of them.
    with ThreadPoolExecutor(max_workers=len(DEVICES)) as pool:
        return dict(zip(DEVICES, pool.map(poll_device, DEVICES)))

def topology_dot(results):
    """The pod as a Graphviz diagram, with each device outlined by its state."""
    def node(name):
        ok = results[name]["ok"]
        color = "#0aac23" if ok else "#dc3c3d"
        state = "● online" if ok else "✕ unreachable"
        host = DEVICES[name]["host"]
        return f'{name} [label="{name}\\n{host}\\n{state}", color="{color}"];'
    nodes = "\n  ".join(node(n) for n in DEVICES)
    return f"""
graph pod {{
  graph [bgcolor="transparent", pad="0.3", nodesep="0.9", ranksep="0.6"];
  node [shape=box, style="rounded,filled", fillcolor="#131c2e",
        fontcolor="#e2e8f0", fontname="Helvetica", fontsize=11, penwidth=2,
        margin="0.2,0.08"];
  edge [color="#475569", fontcolor="#94a3b8", fontname="Helvetica",
        fontsize=9, penwidth=1.5];
  {nodes}
  {{rank=same; R1; R3;}}
  {{rank=same; SW1; SW2;}}
  R2 -- R1 [label=" 10.0.12.0/30 "];
  R2 -- R3 [label=" 10.0.23.0/30 "];
  R1 -- R3 [label=" 10.0.13.0/30 serial ", style=dashed];
  R1 -- SW1 [label=" trunk 10,20 "];
  R3 -- SW2 [label=" trunk 10,20 "];
  SW1 -- SW2 [label=" Po1 LACP ×4 ", penwidth=3.5];
}}
"""

def device_card(name, result):
    with st.container(border=True):
        host = DEVICES[name]["host"]
        st.html(f'<div class="dev-name">{name}</div>'
                f'<div class="dev-meta">{ROLES[name]}<br><code>{host}</code></div>')
        if not result["ok"]:
            st.badge("Unreachable", icon=":material/error:", color="red")
            return
        st.badge("Online", icon=":material/check_circle:", color="green")
        enabled = [r for r in result["rows"] if r["_state"] != "admin"]
        up = sum(1 for r in enabled if r["_state"] == "up")
        st.progress(up / len(enabled) if enabled else 0.0,
                    text=f"{up} of {len(enabled)} enabled interfaces up")

def render_dashboard():
    with st.spinner("Polling all five devices…"):
        results = poll_all()
    st.caption(f":material/schedule: Updated {datetime.now():%H:%M:%S}")

    all_rows = [dict(r, Device=d) for d, res in results.items()
                for r in res["rows"]]
    reachable = sum(1 for r in results.values() if r["ok"])
    up = sum(1 for r in all_rows if r["_state"] == "up")
    down = [r for r in all_rows if r["_state"] == "down"]
    admin = sum(1 for r in all_rows if r["_state"] == "admin")

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Devices reachable", f"{reachable} of {len(DEVICES)}",
              icon=":material/dns:", border=True)
    m2.metric("Interfaces up", up, icon=":material/check_circle:", border=True)
    m3.metric("Interfaces down", len(down), icon=":material/error:", border=True,
              help="Enabled interfaces whose line or protocol is down.")
    m4.metric("Admin down", admin, icon=":material/block:", border=True,
              help="Interfaces shut down on purpose.")

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.subheader("Topology", divider="gray")
        st.graphviz_chart(topology_dot(results), width="stretch")
    with right:
        st.subheader("Needs attention", divider="gray")
        unreachable = [d for d, r in results.items() if not r["ok"]]
        if not unreachable and not down:
            st.success("Every device is reachable and every enabled "
                       "interface is up.", icon=":material/verified:")
        for d in unreachable:
            st.error(f"**{d}** ({DEVICES[d]['host']}) is unreachable: "
                     f"{results[d]['error'][:150]}", icon=":material/error:")
        if down:
            st.dataframe([{k: r[k] for k in ("Device", "Interface", "Status",
                                              "Protocol")} for r in down],
                         hide_index=True)

    st.subheader("Devices", divider="gray")
    for col, name in zip(st.columns(len(DEVICES)), DEVICES):
        with col:
            device_card(name, results[name])

    for tab, name in zip(st.tabs(list(DEVICES)), DEVICES):
        with tab:
            res = results[name]
            if res["rows"]:
                st.dataframe([{k: v for k, v in r.items() if k != "_state"}
                              for r in res["rows"]],
                             hide_index=True,
                             column_order=["State", "Interface", "IP address",
                                           "Status", "Protocol"])
            elif res["ok"]:
                st.code(res["error"] or "No interfaces returned.", language=None)
            else:
                st.error(f"Cannot reach {name}: {res['error']}")

def show_dashboard():
    hero("Pod console · live view", "Live Dashboard",
         "Interface status read straight from the five devices with "
         "<code>show ip interface brief</code>.",
         chips=["EIGRP AS 100", "VLAN 10 DATA", "VLAN 20 VOICE", "HSRP"])
    c1, c2 = st.columns([1, 4], vertical_alignment="center")
    with c1:
        auto = st.toggle("Auto-refresh (30 s)", value=False)
    with c2:
        st.button("Refresh now", icon=":material/refresh:")
    st.fragment(render_dashboard, run_every=30 if auto else None)()

# ---------------- navigation ----------------
st.html(CSS)
# st.logo puts the brand above the page links; the icon shows when the
# sidebar is collapsed.
HERE = Path(__file__).parent
st.logo(str(HERE / "logo.svg"), size="large",
        icon_image=str(HERE / "logo_icon.svg"))
nav = st.navigation([
    st.Page(show_agent, title="Network Agent", icon=":material/smart_toy:",
            url_path="agent", default=True),
    st.Page(show_dashboard, title="Live Dashboard", icon=":material/monitoring:",
            url_path="dashboard"),
])
with st.sidebar:
    st.divider()
    st.caption("DEVICES")
    st.html("".join(f'<div class="side-row"><b>{d}</b><span>{v["host"]}</span></div>'
                    for d, v in DEVICES.items()))
nav.run()
