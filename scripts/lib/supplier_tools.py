"""Two nutrunners as a supplier delivers them: an OPC UA server with none of our code, and the person who works its tools.

    python scripts/lib/supplier_tools.py serve   --port 48440 --control 48540 [--software 2.1.0] [--serial 0815] [--defect no-counter=2 ...]
    python scripts/lib/supplier_tools.py operate --control 48540

The server is asyncua (opcua-asyncio), another implementation in another language than Bifrost's simulator. It has the addresses that the release
names. A defect is something a delivery may get wrong while everything else is as agreed; the number after it is the tool:

  no-counter       the tool has no OperationCycleCounter
  counts-good-only the counter leaves out a run that ended not ok
  silent-program   selecting the program that is selected already is not counted
  odd-state        the running tool reports a state code nobody was told about
  idle-as-broken   the tool says OutOfService while it stands ready
  no-unit          the tool never shows which car stands there, its unit is an empty text
  crossed          the two tools have each other's addresses (whatever the number)
  old-clock        the values carry times of ten minutes ago (whatever the number)
"""

import argparse
import asyncio
import datetime
import socket
import sys

DEFECTS = ("no-counter", "counts-good-only", "silent-program", "odd-state", "idle-as-broken", "no-unit", "crossed", "old-clock")
NAMESPACES = ("urn:bifrost:opcua:sim", "http://opcfoundation.org/UA/DI/", "http://opcfoundation.org/UA/Machinery/")
EXECUTING, NOT_EXECUTING, OUT_OF_SERVICE, ODD = 3, 2, 1, 12


class Tool:
    def __init__(self, number, defects):
        self.number, self.defects = number, {d for d, n in defects if n in (number, 0)}
        self.shown = {"Torque": 0.0, "Running": False, "UnitId": "", "VisitId": "", "VisitPresent": False}
        self.process, self.selections, self.cycles = ("TP-10", "TP-20")[number - 1], 0, 0

    def do(self, verb, *rest):
        if verb == "stand":
            self.shown.update(UnitId="" if "no-unit" in self.defects else rest[0], VisitId=rest[1], VisitPresent=True)
        elif verb == "leave":
            self.shown["VisitPresent"] = False
        elif verb == "select":
            if rest[0] != self.process or "silent-program" not in self.defects:
                self.selections += 1
            self.process = rest[0]
        elif verb == "start":
            self.shown.update(Running=True, Torque=45.0 if rest[0] == "ok" else 9.0)
            if rest[0] == "ok" or "counts-good-only" not in self.defects:
                self.cycles += 1
        elif verb == "finish":
            self.shown.update(Running=False, Torque=0.0)
        else:
            raise ValueError(verb)

    def values(self, ua):
        state = (ODD if "odd-state" in self.defects else EXECUTING) if self.shown["Running"] else OUT_OF_SERVICE if "idle-as-broken" in self.defects else NOT_EXECUTING
        out = {f".{m}": (v, {float: ua.VariantType.Double, bool: ua.VariantType.Boolean, str: ua.VariantType.String}[type(v)]) for m, v in self.shown.items()}
        out |= {"/JoiningProcessManagement.SelectedJoiningProcessId": (self.process, ua.VariantType.String),
                "/JoiningProcessManagement.SelectionCount": (self.selections, ua.VariantType.UInt32), "/MachineryItemState.CurrentState.Number": (state, ua.VariantType.UInt32)}
        if "no-counter" not in self.defects:
            out["/OperationCounters.OperationCycleCounter"] = (self.cycles, ua.VariantType.UInt32)
        return out


async def serve(a):
    from asyncua import Server, ua
    defects = [(d.partition("=")[0], int(d.partition("=")[2] or 0)) for d in a.defect]
    if any(d not in DEFECTS for d, _ in defects):
        raise SystemExit(f"a defect is one of {', '.join(DEFECTS)}")
    names, tools = {d for d, _ in defects}, {n: Tool(n, defects) for n in (1, 2)}
    server = Server()
    await server.init()
    server.set_endpoint(f"opc.tcp://localhost:{a.port}")
    server.set_server_name("Supplier tool controller")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    await server.set_application_uri(f"urn:supplier:tool-controller:{a.serial}")
    await server.set_build_info("urn:supplier:tool-controller", "Example supplier", "Tool controller", a.software, "1", datetime.datetime(2026, 11, 2))
    index = [await server.register_namespace(n) for n in NAMESPACES][0]
    nodes = {}

    async def show():
        now = datetime.datetime.now(datetime.UTC)
        at = now - datetime.timedelta(minutes=10) if "old-clock" in names else now
        for n, tool in tools.items():
            for suffix, (value, kind) in tool.values(ua).items():
                where = f"Line2/Station1/Nutrunner{3 - n if 'crossed' in names else n}{suffix}"
                if where not in nodes:
                    nodes[where] = await server.nodes.objects.add_variable(ua.NodeId(where, index), ua.QualifiedName(suffix.rpartition(".")[2], index), value, kind)
                await server.write_attribute_value(nodes[where].nodeid, ua.DataValue(ua.Variant(value, kind), SourceTimestamp=at, ServerTimestamp=now))

    async def control(reader, writer):
        while line := (await reader.readline()).decode().split():
            tools[int(line[1].rpartition("n")[2])].do(line[0], *line[2:])
            await show()
            writer.write(b"done\n")
            await writer.drain()
        writer.close()

    await show()
    async with server, await asyncio.start_server(control, "127.0.0.1", a.control):
        print("listening", flush=True)
        while True:
            await asyncio.sleep(0.2)
            await show()


def operate(a):
    with socket.create_connection(("127.0.0.1", a.control)) as s, s.makefile("rw", encoding="utf-8", newline="\n") as machine:
        print("ready", flush=True)
        for line in sys.stdin:
            if line.strip() == "stop":
                break
            machine.write(line)
            machine.flush()
            print(machine.readline().strip(), flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("verb", choices=("serve", "operate"))
    p.add_argument("--port", type=int)
    p.add_argument("--control", type=int, required=True)
    p.add_argument("--software", default="2.1.0")
    p.add_argument("--serial", default="0815")
    p.add_argument("--defect", action="append", default=[])
    a = p.parse_args()
    operate(a) if a.verb == "operate" else asyncio.run(serve(a))


if __name__ == "__main__":
    main()
