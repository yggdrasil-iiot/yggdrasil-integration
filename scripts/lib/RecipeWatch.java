import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.List;
import org.eclipse.milo.opcua.sdk.client.OpcUaClient;
import org.eclipse.milo.opcua.stack.core.security.SecurityPolicy;
import org.eclipse.milo.opcua.stack.core.types.builtin.DataValue;
import org.eclipse.milo.opcua.stack.core.types.builtin.NodeId;
import org.eclipse.milo.opcua.stack.core.types.enumerated.TimestampsToReturn;

/**
 * Writes down, twice a second, what an anonymous OPC UA client reads from the mixer of line 1 in E27. It never writes to
 * the simulator. Only Eclipse Milo is taken from the jar.
 *
 * <pre>java -cp &lt;jar with Eclipse Milo&gt; RecipeWatch.java &lt;endpoint&gt; &lt;device.jsonl&gt;</pre>
 */
public class RecipeWatch {
    static final List<String> NODES = List.of("Recipe/Rpm", "Recipe/Temp", "Recipe/ApplyRecipe", "Recipe/ApplyDone", "Line1/Mixer1.Rpm", "Line1/Mixer1.Temp");

    public static void main(String[] a) throws Exception {
        OpcUaClient client = OpcUaClient.create(a[0], all -> all.stream()
                .filter(e -> SecurityPolicy.None.getUri().equals(e.getSecurityPolicyUri())).findFirst(), transport -> { }, config -> { });
        client.connect();
        List<NodeId> nodes = NODES.stream().map(n -> NodeId.parse("ns=2;s=" + n)).toList();
        long next = System.currentTimeMillis();
        for (boolean first = true; ; first = false) {
            List<DataValue> read = client.readValues(0.0, TimestampsToReturn.Both, nodes);
            StringBuilder line = new StringBuilder("{\"at\":\"").append(java.time.Instant.now()).append("\",\"values\":{");
            for (int i = 0; i < read.size(); i++) {
                DataValue d = read.get(i);
                if (!d.getStatusCode().isGood()) throw new IllegalStateException(NODES.get(i) + " reads " + d.getStatusCode());
                line.append(i == 0 ? "" : ",").append('"').append(NODES.get(i)).append("\":").append(d.getValue().getValue());
            }
            Files.writeString(Path.of(a[1]), line.append("}}\n"), StandardCharsets.UTF_8, StandardOpenOption.CREATE, StandardOpenOption.APPEND);
            if (first) System.out.println("[WATCH] ready");
            next += 500;
            Thread.sleep(Math.max(0, next - System.currentTimeMillis()));
        }
    }
}
