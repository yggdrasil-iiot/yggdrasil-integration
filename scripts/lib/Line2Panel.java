import java.io.ByteArrayInputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyFactory;
import java.security.KeyPair;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.security.spec.PKCS8EncodedKeySpec;
import java.time.Instant;
import java.util.List;
import org.eclipse.milo.opcua.sdk.client.OpcUaClient;
import org.eclipse.milo.opcua.sdk.client.identity.X509IdentityProvider;
import org.eclipse.milo.opcua.sdk.core.types.DynamicStructType;
import org.eclipse.milo.opcua.stack.core.security.SecurityPolicy;
import org.eclipse.milo.opcua.stack.core.types.builtin.ExtensionObject;
import org.eclipse.milo.opcua.stack.core.types.builtin.NodeId;
import org.eclipse.milo.opcua.stack.core.types.builtin.Variant;
import org.eclipse.milo.opcua.stack.core.types.builtin.unsigned.Unsigned;
import org.eclipse.milo.opcua.stack.core.types.structured.CallMethodRequest;

/**
 * Stands for a maintenance panel at nutrunner 1 in E21, and for a cell controller in E33: an OPC UA client the server trusts, which selects a joining
 * process by itself. Heimdall is not asked and writes nothing about it.
 *
 * <pre>java -cp &lt;jar with Eclipse Milo&gt; Line2Panel.java &lt;endpoint&gt; &lt;dir with edge-cert.der and edge-key.pkcs8&gt; &lt;applicationUri&gt; &lt;processId&gt; [&lt;tool&gt;]</pre>
 *
 * Prints one JSON line with the times before and after the call. Only Milo is taken from the jar.
 */
public class Line2Panel {
    static final String JOINING = "http://opcfoundation.org/UA/IJT/Base/";

    public static void main(String[] a) throws Exception {
        String management = (a.length > 4 ? a[4] : "Line2/Station1/Nutrunner1") + "/JoiningProcessManagement";
        var certificate = (X509Certificate) CertificateFactory.getInstance("X.509")
                .generateCertificate(new ByteArrayInputStream(Files.readAllBytes(Path.of(a[1], "edge-cert.der"))));
        var key = KeyFactory.getInstance("RSA").generatePrivate(new PKCS8EncodedKeySpec(Files.readAllBytes(Path.of(a[1], "edge-key.pkcs8"))));
        OpcUaClient client = OpcUaClient.create(a[0], all -> all.stream()
                .filter(e -> SecurityPolicy.Basic256Sha256.getUri().equals(e.getSecurityPolicyUri())).findFirst(), transport -> { },
                config -> config.setApplicationUri(a[2]).setCertificate(certificate).setCertificateChain(new X509Certificate[] {certificate})
                        .setKeyPair(new KeyPair(certificate.getPublicKey(), key)).setIdentityProvider(new X509IdentityProvider(certificate, key)));
        client.connect();
        // JoiningProcessIdentificationDataType of OPC 40450-1.
        var type = client.getDataTypeTree().getDataType(new NodeId(client.getNamespaceTable().getIndex(JOINING), Unsigned.uint(3029)));
        DynamicStructType process = DynamicStructType.newInstance(type);
        process.getMembers().put("JoiningProcessId", a[3]);
        var request = new CallMethodRequest(NodeId.parse("ns=2;s=" + management), NodeId.parse("ns=2;s=" + management + ".SelectJoiningProcess"),
                new Variant[] {new Variant(""), new Variant(ExtensionObject.encode(client.getDynamicEncodingContext(), process))});
        Instant before = Instant.now();
        var result = client.call(List.of(request)).getResults()[0];
        Instant after = Instant.now();
        if (!result.getStatusCode().isGood() || !Long.valueOf(0).equals(result.getOutputArguments()[0].getValue())) {
            throw new IllegalStateException("the tool did not select " + a[3] + ": " + result);
        }
        System.out.println("{\"before\":\"" + before + "\",\"after\":\"" + after + "\",\"process\":\"" + a[3] + "\"}");
        client.disconnect();
        System.exit(0);
    }
}
