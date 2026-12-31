import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.eclipse.milo.opcua.sdk.client.OpcUaClient;
import org.eclipse.milo.opcua.sdk.core.types.DynamicStructType;
import org.eclipse.milo.opcua.stack.core.security.SecurityPolicy;
import org.eclipse.milo.opcua.stack.core.types.builtin.DataValue;
import org.eclipse.milo.opcua.stack.core.types.builtin.ExtensionObject;
import org.eclipse.milo.opcua.stack.core.types.builtin.NodeId;
import org.eclipse.milo.opcua.stack.core.types.builtin.StatusCode;
import org.eclipse.milo.opcua.stack.core.types.builtin.Variant;
import org.eclipse.milo.opcua.stack.core.types.builtin.unsigned.Unsigned;
import org.eclipse.milo.opcua.stack.core.types.enumerated.TimestampsToReturn;
import org.eclipse.milo.opcua.stack.core.types.structured.CallMethodRequest;

/**
 * Stands for the person who works the virtual tools in an acceptance test: turns nutrunners of Bifrost's simulator on its Sim/ controls and selects
 * their joining process.
 *
 * <pre>java -cp &lt;jar with Eclipse Milo&gt; VirtualTools.java &lt;endpoint&gt;</pre>
 *
 * Standard input, one command per line: {@code stand <tool> <unit> <visit>}, {@code leave <tool>}, {@code select <tool> <process>},
 * {@code start <tool> ok|nok}, {@code finish <tool>}, {@code stop}. Each is answered with {@code done} once the simulator has it. Only Milo is taken from the jar.
 */
public class VirtualTools {
    static final String JOINING = "http://opcfoundation.org/UA/IJT/Base/";

    public static void main(String[] a) throws Exception {
        PrintStream answers = System.out;
        System.setOut(System.err);  // whatever the jar logs is not an answer
        OpcUaClient client = OpcUaClient.create(a[0], all -> all.stream()
                .filter(e -> SecurityPolicy.None.getUri().equals(e.getSecurityPolicyUri())).findFirst(), transport -> { }, config -> { });
        client.connect();
        answers.println("ready");
        var in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        for (String line = in.readLine(); line != null && !line.equals("stop"); line = in.readLine()) {
            String[] w = line.split(" ");
            String tool = "Line2/Station1/Nutrunner" + w[1].substring(w[1].lastIndexOf('n') + 1);  // l5-n2 is Nutrunner2
            Map<String, Object> controls = new LinkedHashMap<>();
            switch (w[0]) {
                case "stand" -> { controls.put("UnitId", w[2]); controls.put("VisitId", w[3]); controls.put("VisitPresent", true); }
                case "leave" -> controls.put("VisitPresent", false);
                case "start" -> { controls.put("Torque", w[2].equals("ok") ? 45.0 : 9.0); controls.put("Running", true); }
                case "finish" -> { controls.put("Torque", 0.0); controls.put("Running", false); }
                case "select" -> select(client, tool, w[2]);
                default -> throw new IllegalArgumentException(line);
            }
            List<NodeId> to = new ArrayList<>();
            List<DataValue> values = new ArrayList<>();
            controls.forEach((name, value) -> {
                to.add(NodeId.parse("ns=2;s=Sim/" + tool + "." + name + ".Value"));
                values.add(new DataValue(new Variant(value)));
            });
            if (!to.isEmpty() && !client.writeValues(to, values).stream().allMatch(StatusCode::isGood)) throw new IllegalStateException("the simulator refused " + line);
            // The simulator takes over controls at its scan. Two commands within one scan would be seen as the second alone.
            for (long end = System.nanoTime() + 20_000_000_000L; !shows(client, tool, controls); Thread.sleep(10))
                if (System.nanoTime() > end) throw new IllegalStateException("the simulator did not take over " + line);
            answers.println("done");
        }
        client.disconnect();
        System.exit(0);
    }

    private static boolean shows(OpcUaClient client, String tool, Map<String, Object> controls) throws Exception {
        for (var c : controls.entrySet())
            if (!c.getValue().equals(client.readValue(0.0, TimestampsToReturn.Neither, NodeId.parse("ns=2;s=" + tool + "." + c.getKey())).getValue().getValue())) return false;
        return true;
    }

    private static void select(OpcUaClient client, String tool, String id) throws Exception {
        String management = "ns=2;s=" + tool + "/JoiningProcessManagement";
        // JoiningProcessIdentificationDataType of OPC 40450-1.
        var type = client.getDataTypeTree().getDataType(new NodeId(client.getNamespaceTable().getIndex(JOINING), Unsigned.uint(3029)));
        DynamicStructType process = DynamicStructType.newInstance(type);
        process.getMembers().put("JoiningProcessId", id);
        var result = client.call(List.of(new CallMethodRequest(NodeId.parse(management), NodeId.parse(management + ".SelectJoiningProcess"),
                new Variant[] {new Variant(""), new Variant(ExtensionObject.encode(client.getDynamicEncodingContext(), process))}))).getResults()[0];
        if (!result.getStatusCode().isGood() || !Long.valueOf(0).equals(result.getOutputArguments()[0].getValue()))
            throw new IllegalStateException("the tool did not select " + id + ": " + result);
    }
}
