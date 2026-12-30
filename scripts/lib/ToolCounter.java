import java.util.List;
import org.eclipse.milo.opcua.sdk.client.OpcUaClient;
import org.eclipse.milo.opcua.stack.core.security.SecurityPolicy;
import org.eclipse.milo.opcua.stack.core.types.builtin.DataValue;
import org.eclipse.milo.opcua.stack.core.types.builtin.NodeId;
import org.eclipse.milo.opcua.stack.core.types.enumerated.TimestampsToReturn;

/**
 * Stands for the station where a tool is checked: reads what the tool has counted, OperationCycleCounter of OPC 40001-1, and whether it runs.
 *
 * <pre>java -cp &lt;jar with Eclipse Milo&gt; ToolCounter.java &lt;endpoint&gt; &lt;tool&gt;</pre>
 *
 * Prints one JSON line. Both values are read in one request. It is anonymous, and only Milo is taken from the jar.
 */
public class ToolCounter {
    public static void main(String[] a) throws Exception {
        OpcUaClient client = OpcUaClient.create(a[0], all -> all.stream()
                .filter(e -> SecurityPolicy.None.getUri().equals(e.getSecurityPolicyUri())).findFirst(), transport -> { }, config -> { });
        client.connect();
        List<String> names = List.of(a[1] + "/OperationCounters.OperationCycleCounter", a[1] + ".Running");
        List<DataValue> read = client.readValues(0.0, TimestampsToReturn.Both, names.stream().map(n -> NodeId.parse("ns=2;s=" + n)).toList());
        StringBuilder line = new StringBuilder("{\"endpoint\":\"").append(a[0]).append("\",\"values\":{");
        for (int i = 0; i < read.size(); i++) {
            DataValue d = read.get(i);
            line.append(i == 0 ? "" : ",").append('"').append(names.get(i)).append("\":{\"value\":").append(d.getValue().getValue())
                    .append(",\"good\":").append(d.getStatusCode().isGood())
                    .append(",\"sourceTime\":\"").append(d.getSourceTime().getJavaInstant())
                    .append("\",\"serverTime\":\"").append(d.getServerTime().getJavaInstant()).append("\"}");
        }
        System.out.println(line.append("}}"));
        client.disconnect();
        System.exit(0);
    }
}
