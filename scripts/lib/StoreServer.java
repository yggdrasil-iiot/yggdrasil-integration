import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.Scanner;
import java.util.Set;
import java.util.TreeMap;
import java.util.concurrent.TimeUnit;
import org.eclipse.milo.opcua.sdk.server.EndpointConfig;
import org.eclipse.milo.opcua.sdk.server.ManagedNamespaceWithLifecycle;
import org.eclipse.milo.opcua.sdk.server.OpcUaServer;
import org.eclipse.milo.opcua.sdk.server.OpcUaServerConfig;
import org.eclipse.milo.opcua.sdk.server.identity.AnonymousIdentityValidator;
import org.eclipse.milo.opcua.sdk.server.items.DataItem;
import org.eclipse.milo.opcua.sdk.server.items.MonitoredItem;
import org.eclipse.milo.opcua.sdk.server.nodes.UaFolderNode;
import org.eclipse.milo.opcua.sdk.server.nodes.UaVariableNode;
import org.eclipse.milo.opcua.stack.core.NodeIds;
import org.eclipse.milo.opcua.stack.core.security.DefaultCertificateManager;
import org.eclipse.milo.opcua.stack.core.security.MemoryCertificateQuarantine;
import org.eclipse.milo.opcua.stack.core.security.SecurityPolicy;
import org.eclipse.milo.opcua.stack.core.transport.TransportProfile;
import org.eclipse.milo.opcua.stack.core.types.builtin.DataValue;
import org.eclipse.milo.opcua.stack.core.types.builtin.LocalizedText;
import org.eclipse.milo.opcua.stack.core.types.builtin.Variant;
import org.eclipse.milo.opcua.stack.core.types.enumerated.MessageSecurityMode;
import org.eclipse.milo.opcua.stack.core.types.enumerated.UserTokenType;
import org.eclipse.milo.opcua.stack.core.types.structured.UserTokenPolicy;
import org.eclipse.milo.opcua.stack.transport.server.tcp.OpcTcpServerTransport;
import org.eclipse.milo.opcua.stack.transport.server.tcp.OpcTcpServerTransportConfig;

/**
 * Stands for the controller of the painted body store in E23: an OPC UA server with the nodes the twin reads, all of them
 * read-only for a client.
 *
 * <pre>java -cp &lt;jar with the Eclipse Milo server&gt; StoreServer.java &lt;port&gt; &lt;lane&gt;=&lt;capacity&gt;...</pre>
 *
 * It takes {@code <lane> blocked true|false}, {@code <lane> capacity <n>} and {@code stop} on standard input, and prints one
 * JSON line for every change, with the time it was made. Only Milo is taken from the jar.
 */
public class StoreServer {
    static final String NAMESPACE = "urn:resequencetwin:pbs";

    static final class Nodes extends ManagedNamespaceWithLifecycle {
        final Map<String, UaVariableNode> values = new TreeMap<>();

        Nodes(OpcUaServer server, Map<String, Integer> lanes) {
            super(server, NAMESPACE);
            getLifecycleManager().addStartupTask(() -> {
                UaFolderNode root = new UaFolderNode(getNodeContext(), newNodeId("PBS"), newQualifiedName("PBS"), LocalizedText.english("PBS"));
                getNodeManager().addNode(root);
                lanes.forEach((lane, capacity) -> {
                    add(root, "PBS/lanes/" + lane + "/capacity", capacity);
                    add(root, "PBS/lanes/" + lane + "/blocked", false);
                });
                for (String count : List.of("releases", "colourChanges", "assemblyOut")) add(root, "PBS/kpi/" + count, 0);
            });
        }

        void add(UaFolderNode root, String id, Object value) {
            UaVariableNode node = UaVariableNode.build(getNodeContext(), b -> b.setNodeId(newNodeId(id)).setBrowseName(newQualifiedName(id.substring(id.lastIndexOf('/') + 1)))
                    .setDisplayName(LocalizedText.english(id)).setDataType(value instanceof Boolean ? NodeIds.Boolean : NodeIds.Int32)
                    .setTypeDefinition(NodeIds.BaseDataVariableType).build());
            node.setValue(new DataValue(new Variant(value)));
            getNodeManager().addNode(node);
            root.addOrganizes(node);
            values.put(id, node);
        }

        @Override public void onDataItemsCreated(List<DataItem> items) { }
        @Override public void onDataItemsModified(List<DataItem> items) { }
        @Override public void onDataItemsDeleted(List<DataItem> items) { }
        @Override public void onMonitoringModeChanged(List<MonitoredItem> items) { }
    }

    public static void main(String[] a) throws Exception {
        String host = System.getProperty("store.host", "localhost");
        Map<String, Integer> lanes = new TreeMap<>();
        for (int i = 1; i < a.length; i++) lanes.put(a[i].split("=")[0], Integer.parseInt(a[i].split("=")[1]));
        EndpointConfig endpoint = EndpointConfig.newBuilder().setTransportProfile(TransportProfile.TCP_UASC_UABINARY).setBindAddress(host)
                .setBindPort(Integer.parseInt(a[0])).setHostname(host).setPath("/pbs").setSecurityPolicy(SecurityPolicy.None)
                .setSecurityMode(MessageSecurityMode.None).addTokenPolicies(new UserTokenPolicy("anonymous", UserTokenType.Anonymous, null, null, null)).build();
        OpcUaServer server = new OpcUaServer(OpcUaServerConfig.builder().setApplicationUri("urn:yggdrasil:store-server").setProductUri("urn:yggdrasil:store-server")
                .setApplicationName(LocalizedText.english("Synthetic painted body store")).setEndpoints(Set.of(endpoint))
                .setCertificateManager(new DefaultCertificateManager(new MemoryCertificateQuarantine(), List.of()))
                .setIdentityValidator(AnonymousIdentityValidator.INSTANCE).build(),
                profile -> new OpcTcpServerTransport(OpcTcpServerTransportConfig.newBuilder().build()));
        server.getNamespaceTable().add(NAMESPACE); // the twin reads namespace index 2
        Nodes nodes = new Nodes(server, lanes);
        nodes.startup();
        server.startup().get(30, TimeUnit.SECONDS);
        System.out.println("[STORE] ready");
        try (Scanner in = new Scanner(System.in)) {
            while (in.hasNextLine()) {
                String[] c = in.nextLine().trim().split(" ");
                if (c[0].equals("stop")) break;
                UaVariableNode node = nodes.values.get("PBS/lanes/" + c[0] + "/" + c[1]);
                Object value = c[1].equals("blocked") ? (Object) Boolean.valueOf(c[2]) : (Object) Integer.valueOf(c[2]);
                node.setValue(new DataValue(new Variant(value)));
                System.out.println("{\"at\":\"" + Instant.now() + "\",\"lane\":\"" + c[0] + "\",\"name\":\"" + c[1] + "\",\"value\":" + value + "}");
            }
        }
        System.exit(0);
    }
}
