import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Arrays;
import java.util.List;
import org.eclipse.milo.opcua.sdk.client.OpcUaClient;
import org.eclipse.milo.opcua.stack.core.security.SecurityPolicy;
import org.eclipse.milo.opcua.stack.core.types.builtin.DataValue;
import org.eclipse.milo.opcua.stack.core.types.builtin.ExpandedNodeId;
import org.eclipse.milo.opcua.stack.core.types.builtin.NodeId;
import org.eclipse.milo.opcua.stack.core.types.enumerated.TimestampsToReturn;

/**
 * The reading side of an acceptance test: an anonymous OPC UA client that reads the nodes it is told and writes nothing.
 *
 * <pre>java -cp &lt;jar with Eclipse Milo&gt; AcceptanceProbe.java &lt;endpoint&gt;</pre>
 *
 * Standard input, one command per line: {@code connect}, {@code disconnect}, {@code stop}, and {@code read} with the nodes after it, all separated by tabs.
 * Each is answered with one JSON line. Only Milo is taken from the jar.
 */
public class AcceptanceProbe {
    public static void main(String[] a) throws Exception {
        PrintStream answers = System.out;
        System.setOut(System.err);  // whatever the jar logs is not an answer
        OpcUaClient client = null;
        var in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        for (String line = in.readLine(); line != null && !line.equals("stop"); line = in.readLine()) {
            String[] w = line.split("\t");
            switch (w[0]) {
                case "connect" -> {
                    client = OpcUaClient.create(a[0], all -> all.stream()
                            .filter(e -> SecurityPolicy.None.getUri().equals(e.getSecurityPolicyUri())).findFirst(), transport -> { }, config -> { });
                    client.connect();
                    answers.println("{\"connected\":true}");
                }
                case "disconnect" -> {
                    client.disconnect();
                    client = null;
                    answers.println("{\"connected\":false}");
                }
                case "read" -> answers.println(read(client, Arrays.asList(w).subList(1, w.length)));
                default -> throw new IllegalArgumentException(line);
            }
        }
        if (client != null) client.disconnect();
        System.exit(0);
    }

    private static String read(OpcUaClient client, List<String> names) throws Exception {
        var table = client.getNamespaceTable();
        List<NodeId> nodes = names.stream().map(n -> ExpandedNodeId.parse(n).toNodeId(table).orElse(NodeId.NULL_VALUE)).toList();
        List<DataValue> values = client.readValues(0.0, TimestampsToReturn.Both, nodes);
        StringBuilder out = new StringBuilder("{\"at\":\"").append(Instant.now()).append("\",\"values\":[");
        for (int i = 0; i < values.size(); i++) {
            DataValue d = values.get(i);
            Object v = d.getValue() == null ? null : d.getValue().getValue();
            if (v instanceof Object[] all) v = all.length == 0 ? null : all[0];  // ServerArray: the server itself comes first
            out.append(i == 0 ? "" : ",").append("{\"value\":")
                    .append(v == null || v instanceof Number || v instanceof Boolean ? String.valueOf(v) : quoted(String.valueOf(v)))
                    .append(",\"good\":").append(d.getStatusCode().isGood()).append('}');
        }
        return out.append("]}").toString();
    }

    private static String quoted(String s) {
        StringBuilder out = new StringBuilder("\"");
        for (char c : s.toCharArray()) out.append(c < 32 || c > 126 || c == '"' || c == '\\' ? String.format("\\u%04x", (int) c) : c);
        return out.append('"').toString();
    }
}
