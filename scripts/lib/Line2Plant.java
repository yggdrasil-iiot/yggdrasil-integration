import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;
import org.eclipse.milo.opcua.sdk.client.OpcUaClient;
import org.eclipse.milo.opcua.stack.core.security.SecurityPolicy;
import org.eclipse.milo.opcua.stack.core.types.builtin.DataValue;
import org.eclipse.milo.opcua.stack.core.types.builtin.NodeId;
import org.eclipse.milo.opcua.stack.core.types.builtin.StatusCode;
import org.eclipse.milo.opcua.stack.core.types.builtin.Variant;
import org.eclipse.milo.opcua.stack.core.types.enumerated.TimestampsToReturn;

/**
 * Stands for nutrunner 1 of line 2 and its controller in E15: it turns the tool on the simulator's Sim/ controls and
 * writes down, once a second, what an anonymous OPC UA client reads from the tool. It never calls a Method.
 *
 * <pre>java -cp &lt;jar with Eclipse Milo&gt; Line2Plant.java &lt;endpoint&gt; &lt;samples.jsonl&gt;</pre>
 *
 * Standard input: {@code stand <unitId> <visitId>}, {@code leave}, {@code stop}. Only Milo is taken from the jar.
 */
public class Line2Plant {
    static final String TOOL = "Line2/Station1/Nutrunner1", MANAGEMENT = TOOL + "/JoiningProcessManagement";
    static final List<String> NODES = List.of(TOOL + ".Running", TOOL + ".Torque", TOOL + ".UnitId", TOOL + ".VisitId", TOOL + ".VisitPresent",
            MANAGEMENT + ".SelectedJoiningProcessId", MANAGEMENT + ".SelectionCount");
    static final double[] TIGHTENING = {4.0, 12.5, 27.0, 39.5, 45.0};

    record Visit(String unit, String id, boolean present) {}

    public static void main(String[] a) throws Exception {
        OpcUaClient client = OpcUaClient.create(a[0], all -> all.stream()
                .filter(e -> SecurityPolicy.None.getUri().equals(e.getSecurityPolicyUri())).findFirst(), transport -> { }, config -> { });
        client.connect();
        Path out = Path.of(a[1]);
        AtomicReference<Visit> visit = new AtomicReference<>(new Visit("", "", false));
        Thread commands = new Thread(() -> listen(visit));
        commands.setDaemon(true);
        commands.start();
        List<NodeId> nodes = NODES.stream().map(n -> NodeId.parse("ns=2;s=" + n)).toList();
        long next = System.currentTimeMillis();
        for (int tick = 0; visit.get() != null; tick++) {
            Visit v = visit.get();
            Map<String, Object> controls = Map.of("UnitId", v.unit(), "VisitId", v.id(), "VisitPresent", v.present(),
                    "Running", v.present(), "Torque", v.present() ? TIGHTENING[tick % TIGHTENING.length] : 0.0);
            List<NodeId> to = new ArrayList<>();
            List<DataValue> values = new ArrayList<>();
            controls.forEach((name, value) -> {
                to.add(NodeId.parse("ns=2;s=Sim/" + TOOL + "." + name + ".Value"));
                values.add(new DataValue(new Variant(value)));
            });
            if (!client.writeValues(to, values).stream().allMatch(StatusCode::isGood)) throw new IllegalStateException("the simulator refused a control");
            StringBuilder line = new StringBuilder("{\"at\":\"").append(java.time.Instant.now()).append("\",\"values\":{");
            List<DataValue> read = client.readValues(0.0, TimestampsToReturn.Both, nodes);
            for (int i = 0; i < read.size(); i++) {
                DataValue d = read.get(i);
                Object value = d.getValue().getValue();
                line.append(i == 0 ? "" : ",").append('"').append(NODES.get(i)).append("\":{\"value\":")
                        .append(value instanceof String s ? '"' + s.replace("\\", "\\\\").replace("\"", "\\\"") + '"' : String.valueOf(value))
                        .append(",\"good\":").append(d.getStatusCode().isGood())
                        .append(",\"sourceTime\":\"").append(d.getSourceTime().getJavaInstant()).append("\"}");
            }
            Files.writeString(out, line.append("}}\n"), StandardCharsets.UTF_8, StandardOpenOption.CREATE, StandardOpenOption.APPEND);
            if (tick == 0) System.out.println("[PLANT] ready");
            next += 1000;
            Thread.sleep(Math.max(0, next - System.currentTimeMillis()));
        }
        client.disconnect();
        System.exit(0);
    }

    private static void listen(AtomicReference<Visit> visit) {
        try (var in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8))) {
            for (String line = in.readLine(); line != null; line = in.readLine()) {
                String[] w = line.trim().split(" ");
                Visit now = visit.get();
                switch (w[0]) {
                    case "stand" -> visit.set(new Visit(w[1], w[2], true));
                    case "leave" -> visit.set(new Visit(now.unit(), now.id(), false));  // a controller keeps the last unit
                    case "stop" -> { visit.set(null); return; }
                    default -> System.out.println("[PLANT] unknown command " + w[0]);
                }
            }
        } catch (java.io.IOException e) {
            System.out.println("[PLANT] " + e);
        }
        visit.set(null);
    }
}
