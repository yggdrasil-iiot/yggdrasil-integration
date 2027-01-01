import java.util.List;
import org.eclipse.milo.opcua.sdk.client.OpcUaClient;
import org.eclipse.milo.opcua.stack.core.security.SecurityPolicy;
import org.eclipse.milo.opcua.stack.core.types.builtin.DataValue;
import org.eclipse.milo.opcua.stack.core.types.builtin.DateTime;
import org.eclipse.milo.opcua.stack.core.types.builtin.LocalizedText;
import org.eclipse.milo.opcua.stack.core.types.builtin.NodeId;
import org.eclipse.milo.opcua.stack.core.types.enumerated.TimestampsToReturn;

/**
 * Stands for the station where a tool is checked: reads what the tool has counted, OperationCycleCounter of OPC 40001-1, whether it runs,
 * which component counts, its Identification, and what time the server has.
 *
 * <pre>java -cp &lt;jar with Eclipse Milo&gt; ToolCounter.java &lt;endpoint&gt; &lt;tool&gt;</pre>
 *
 * Prints one JSON line of ASCII. All values are read in one request, and each is given as it came, with its status: what a missing node or a
 * strange character means is for the reader of the line. It is anonymous, and only Milo is taken from the jar.
 *
 * <p>It is a tool for the tests: the names and the namespace index 2 are those of the simulator of Bifrost, and it connects without security.
 * At another server the nodes have to be found by their namespace URI first.
 */
public class ToolCounter {
    private static final List<String> OF_THE_TOOL = List.of("/OperationCounters.OperationCycleCounter", ".Running", "/Identification.Manufacturer",
            "/Identification.Model", "/Identification.SerialNumber", "/Identification.ProductInstanceUri");
    private static final List<String> OF_THE_SERVER = List.of("i=2258", "i=2257"); // CurrentTime and StartTime of ServerStatus

    public static void main(String[] a) throws Exception {
        OpcUaClient client = OpcUaClient.create(a[0], all -> all.stream()
                .filter(e -> SecurityPolicy.None.getUri().equals(e.getSecurityPolicyUri())).findFirst(), transport -> { }, config -> { });
        try {
            System.out.println(line(client.connect(), a));
        } finally {
            try {
                client.disconnect();
            } catch (Exception e) {
                System.err.println("the session was not closed: " + e); // what was read is good all the same
            }
        }
        System.exit(0);
    }

    private static String line(OpcUaClient client, String[] a) throws Exception {
        List<String> names = new java.util.ArrayList<>(OF_THE_TOOL.stream().map(n -> a[1] + n).toList());
        names.addAll(OF_THE_SERVER);
        List<DataValue> read = client.readValues(0.0, TimestampsToReturn.Both, names.stream().map(n -> NodeId.parse(n.startsWith("i=") ? n : "ns=2;s=" + n)).toList());
        StringBuilder line = new StringBuilder("{\"endpoint\":").append(text(a[0])).append(",\"values\":{");
        for (int i = 0; i < read.size(); i++) {
            DataValue d = read.get(i);
            line.append(i == 0 ? "" : ",").append(text(names.get(i))).append(":{\"value\":").append(json(d.getValue().getValue()))
                    .append(",\"good\":").append(d.getStatusCode().isGood())
                    .append(",\"status\":").append(text(String.format("0x%08X", d.getStatusCode().getValue())))
                    .append(",\"sourceTime\":").append(json(d.getSourceTime()))
                    .append(",\"serverTime\":").append(json(d.getServerTime())).append('}');
        }
        return line.append("}}").toString();
    }

    private static String json(Object value) {
        if (value == null || value instanceof DateTime t && t.isNull()) {
            return "null";
        }
        if (value instanceof DateTime t) {
            return text(t.getJavaInstant().toString());
        }
        if (value instanceof LocalizedText t) {
            return "{\"text\":" + json(t.getText()) + ",\"locale\":" + json(t.getLocale()) + "}";
        }
        if (value instanceof String s) {
            return text(s);
        }
        boolean plain = value instanceof Boolean || value instanceof Number n && !(n instanceof Float || n instanceof Double);
        return plain ? value.toString() : "{\"type\":" + text(value.getClass().getSimpleName()) + "}"; // none of these nodes may have such a value
    }

    private static String text(String s) {
        StringBuilder out = new StringBuilder("\"");
        for (char c : s.toCharArray()) {
            if (c == '"' || c == '\\') {
                out.append('\\').append(c);
            } else if (c < ' ' || c > '~') {
                out.append(String.format("\\u%04x", (int) c));
            } else {
                out.append(c);
            }
        }
        return out.append('"').toString();
    }
}
