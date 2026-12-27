import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.BufferedWriter;
import java.io.ByteArrayInputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.security.KeyFactory;
import java.security.KeyPair;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.security.spec.PKCS8EncodedKeySpec;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import org.eclipse.milo.opcua.sdk.client.OpcUaClient;
import org.eclipse.milo.opcua.sdk.client.identity.X509IdentityProvider;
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
import org.eclipse.paho.client.mqttv3.MqttCallbackExtended;
import org.eclipse.paho.client.mqttv3.IMqttDeliveryToken;
import org.eclipse.paho.client.mqttv3.MqttClient;
import org.eclipse.paho.client.mqttv3.MqttConnectOptions;
import org.eclipse.paho.client.mqttv3.MqttMessage;
import org.eclipse.paho.client.mqttv3.persist.MemoryPersistence;
import org.eclipse.tahu.message.SparkplugBPayloadDecoder;

/**
 * The people and machines around Heimdall in E24, for as long as the run lasts.
 *
 * <pre>java -cp &lt;heimdall jar&gt;&lt;separator&gt;&lt;gates jar&gt; LineLoad.java &lt;config.json&gt;</pre>
 *
 * Every {@code periodMs} the next tool has a new unit and gets one command, made and sent by Bifrost's own
 * {@code gates command} code, called in this process because a JVM per command would be the load. Every 10th command has no
 * work permit, every 25th is sent a second time after it was applied, and every 40th tick a maintenance panel selects a
 * joining process at another tool without asking Heimdall. Once every {@code sampleMs} every signal of every machine is
 * read, and one message per machine is written the way Forseti's bridge records what a data edge publishes.
 *
 * Writes commands.jsonl and samples/*.jsonl under {@code out}. It judges nothing.
 */
public class LineLoad {
    static final ObjectMapper JSON = new ObjectMapper();
    static final String JOINING = "http://opcfoundation.org/UA/IJT/Base/";
    static final Map<String, CompletableFuture<Object[]>> waiting = new ConcurrentHashMap<>();
    static JsonNode config;
    static Path out;
    static BufferedWriter commands;
    static OpcUaClient plant, panel;

    public static void main(String[] a) throws Exception {
        config = JSON.readTree(Path.of(a[0]).toFile());
        out = Path.of(text("out"));
        Files.createDirectories(out.resolve("samples"));
        Files.createDirectories(out.resolve("envelopes"));
        commands = Files.newBufferedWriter(out.resolve("commands.jsonl"));
        plant = client(null);
        panel = client(Path.of(text("panelPki")));
        MqttClient answers = answers();

        int tools = config.path("tools").asInt();
        long period = config.path("periodMs").asLong(), begun = System.nanoTime(), end = begun + TimeUnit.SECONDS.toNanos(config.path("seconds").asLong());
        int ahead = (int) (3000 / period) + 1;
        AtomicBoolean stop = new AtomicBoolean();
        Thread recorder = new Thread(() -> record(stop), "recorder");
        recorder.start();
        ExecutorService pool = Executors.newFixedThreadPool(8);
        for (int k = 0; k < ahead; k++) arrive(k, tools);
        Thread.sleep(3000);
        for (int k = 0; ; k++) {
            long due = begun + TimeUnit.MILLISECONDS.toNanos(3000 + k * period);
            if (due >= end) break;
            for (long left; (left = due - System.nanoTime()) > 0; ) TimeUnit.NANOSECONDS.sleep(left);
            arrive(k + ahead, tools);
            int tick = k;
            pool.execute(() -> command(tick, tools));
            if (k % 40 == 39) pool.execute(() -> atThePanel(tick, (tick + tools / 2) % tools + 1));
        }
        pool.shutdown();
        if (!pool.awaitTermination(90, TimeUnit.SECONDS)) throw new IllegalStateException("commands are still open");
        Thread.sleep(2500);
        stop.set(true);
        recorder.join();
        commands.close();
        System.out.println("[LOAD] done");
        System.exit(0);
    }

    // ---- the line ---------------------------------------------------------------------------------------------------

    static String unit(int k) { return String.format("UNIT%013d", k); }

    static void arrive(int k, int tools) throws Exception {
        String at = "ns=2;s=Sim/" + member(k % tools + 1) + ".";
        write(List.of(at + "UnitId.Value", at + "VisitId.Value", at + "VisitPresent.Value", at + "Torque.Value"),
                List.of(unit(k), "visit-" + k, true, 20.0 + k % 50 / 10.0));
    }

    static String member(int tool) { return "Line2/Station1/Nutrunner" + tool; }

    static void write(List<String> nodes, List<Object> values) throws Exception {
        List<StatusCode> wrote = plant.writeValues(nodes.stream().map(NodeId::parse).toList(), values.stream().map(v -> new DataValue(new Variant(v))).toList());
        if (!wrote.stream().allMatch(StatusCode::isGood)) throw new IllegalStateException("the plant refused a control: " + wrote);
    }

    /** The joining process this tool has not selected: every accepted selection then changes both tags. */
    static String other(int tool) throws Exception {
        Object now = plant.readValue(0.0, TimestampsToReturn.Neither, NodeId.parse("ns=2;s=" + member(tool) + "/JoiningProcessManagement.SelectedJoiningProcessId")).getValue().getValue();
        String first = tool % 2 == 1 ? "TP-10" : "TP-20", second = tool % 2 == 1 ? "TP-17" : "TP-27";
        return first.equals(now) ? second : first;
    }

    // ---- the commands -----------------------------------------------------------------------------------------------

    static void command(int k, int tools) {
        int tool = k % tools + 1;
        String kind = k % 10 == 9 ? "without-permit" : "ordered";
        Path permit = out.resolve("envelopes/" + k + ".permit.json"), proposal = out.resolve("envelopes/" + k + ".proposal.json"), signed = out.resolve("envelopes/" + k + ".json");
        try {
            String process = other(tool), keys = text("keys");
            ObjectNode event = JSON.createObjectNode().put("specversion", "1.0").put("id", String.format("%08d-1", k)).put("source", text("issuer"))
                    .put("type", "sindri.work-permit.recorded").put("time", Instant.now().toString()).put("dataschema", "urn:bifrost:schema:work-permit:1.0.0")
                    .put("datacontenttype", "application/json");
            event.putObject("data").put("orderId", "WO-" + k).put("unitId", unit(k)).put("equipment", config.path("devices").path(tool - 1).asText())
                    .put("joiningProcessId", process).put("arrivalEventId", "arrival-" + k);
            Files.write(permit, JSON.writeValueAsBytes(event));
            gates("propose-work-order", text("registry"), "--stream", text("stream"), "--method",
                    "nsu=urn:bifrost:opcua:sim;s=" + member(tool) + "/JoiningProcessManagement.SelectJoiningProcess", "--process", process, "--visit", "visit-" + k,
                    "--permit", kind.equals("ordered") ? permit.toString() : "none", "--by", "line-controller", "--by-key", keys + "/line-controller.key",
                    "--approved-by", "sindri", "--valid-for", "30", "--out", proposal.toString());
            yggdrasil.bifrost.gates.ProposalFixture.main(new String[] {"cosign", proposal.toString(), signed.toString(), "--by", "sindri", "--by-key", keys + "/sindri.key"});
            String cmdId = JSON.readTree(Base64.getDecoder().decode(JSON.readTree(signed.toFile()).path("payload").asText())).path("predicate").path("cmdId").asText();
            boolean applied = send(k, tool, kind, cmdId, signed);
            if (applied && k % 25 == 24) send(k, tool, "sent-again", cmdId, signed);
        } catch (Exception e) {
            note(k, tool, kind, null, Instant.now(), null, false, "load: " + e);
        } finally {
            for (Path f : List.of(permit, proposal, signed)) f.toFile().delete();
        }
    }

    static void gates(String... argv) {
        if (yggdrasil.bifrost.gates.CommandGate.run(argv) != 0) throw new IllegalStateException("gates command " + argv[0] + " failed");
    }

    /** Sends one envelope and waits for Heimdall's answer. Without one the command is noted as unanswered. */
    static boolean send(int k, int tool, String kind, String cmdId, Path signed) throws Exception {
        CompletableFuture<Object[]> answer = new CompletableFuture<>();
        waiting.put(cmdId, answer);
        Instant at = Instant.now();
        long sent = System.nanoTime();
        try {
            gates("publish", signed.toString(), "--broker", text("broker"));
        } catch (IllegalStateException down) {
            waiting.remove(cmdId);
            note(k, tool, kind, cmdId, at, null, false, "not sent");
            return false;
        }
        try {
            Object[] got = answer.get(40, TimeUnit.SECONDS);
            note(k, tool, kind, cmdId, at, ((Long) got[0] - sent) / 1e6, (Boolean) got[1], (String) got[2]);
            return (Boolean) got[1];
        } catch (TimeoutException none) {
            note(k, tool, kind, cmdId, at, null, false, "no answer");
            return false;
        } finally {
            waiting.remove(cmdId);
        }
    }

    static synchronized void note(int k, int tool, String kind, String cmdId, Instant at, Double ms, boolean ok, String detail) {
        try {
            ObjectNode n = JSON.createObjectNode().put("tick", k).put("tool", tool).put("kind", kind).put("cmdId", cmdId).put("at", at.toString()).put("ms", ms).put("ok", ok).put("detail", detail);
            commands.write(n + "\n");
            commands.flush();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    static MqttClient answers() throws Exception {
        MqttClient mqtt = new MqttClient(text("broker"), "e24-answers", new MemoryPersistence());
        MqttConnectOptions options = new MqttConnectOptions();
        options.setAutomaticReconnect(true);
        options.setMaxReconnectDelay(2000);
        String topic = "bifrost/" + text("group") + "/RESULT/" + text("edge");
        mqtt.setCallback(new MqttCallbackExtended() {
            @Override public void connectComplete(boolean again, String uri) {
                // Not from this thread: the client waits for an answer only this thread can deliver.
                if (again) new Thread(() -> { try { mqtt.subscribe(topic, 1); } catch (Exception e) { System.out.println("[LOAD] subscribe: " + e); } }).start();
            }
            @Override public void connectionLost(Throwable cause) { System.out.println("[LOAD] broker lost"); }
            @Override public void deliveryComplete(IMqttDeliveryToken token) { }
            @Override public void messageArrived(String t, MqttMessage m) throws Exception {
                long now = System.nanoTime();
                var payload = new SparkplugBPayloadDecoder().buildFromByteArray(m.getPayload(), null);
                var answer = waiting.get(payload.getUuid());
                if (answer == null) return;
                boolean ok = false;
                String detail = null;
                for (var metric : payload.getMetrics()) {
                    if (metric.getName().equals("ok")) ok = Boolean.TRUE.equals(metric.getValue());
                    if (metric.getName().equals("detail")) detail = String.valueOf(metric.getValue());
                }
                answer.complete(new Object[] {now, ok, detail});
            }
        });
        mqtt.connect(options);
        mqtt.subscribe(topic, 1);
        return mqtt;
    }

    // ---- the panel --------------------------------------------------------------------------------------------------

    static void atThePanel(int k, int tool) {
        try {
            String management = "ns=2;s=" + member(tool) + "/JoiningProcessManagement", process = other(tool);
            var type = panel.getDataTypeTree().getDataType(new NodeId(panel.getNamespaceTable().getIndex(JOINING), Unsigned.uint(3029)));
            DynamicStructType id = DynamicStructType.newInstance(type);
            id.getMembers().put("JoiningProcessId", process);
            Instant at = Instant.now();
            var result = panel.call(List.of(new CallMethodRequest(NodeId.parse(management), NodeId.parse(management + ".SelectJoiningProcess"),
                    new Variant[] {new Variant(""), new Variant(ExtensionObject.encode(panel.getDynamicEncodingContext(), id))}))).getResults()[0];
            boolean ok = result.getStatusCode().isGood() && Long.valueOf(0).equals(result.getOutputArguments()[0].getValue());
            note(k, tool, "panel", null, at, null, ok, process);
        } catch (Exception e) {
            note(k, tool, "panel", null, Instant.now(), null, false, "load: " + e);
        }
    }

    // ---- the recorder -----------------------------------------------------------------------------------------------

    static void record(AtomicBoolean stop) {
        List<NodeId> nodes = new ArrayList<>();
        for (JsonNode m : config.path("machines")) for (JsonNode n : m.path("nodes")) nodes.add(NodeId.parse("ns=2;s=" + n.asText()));
        long every = TimeUnit.MILLISECONDS.toNanos(config.path("sampleMs").asLong()), next = System.nanoTime();
        try {
            for (long seq = 0; !stop.get(); seq++) {
                List<DataValue> read = plant.readValues(0.0, TimestampsToReturn.Both, nodes);
                StringBuilder lines = new StringBuilder();
                int at = 0;
                long now = System.currentTimeMillis();
                for (JsonNode m : config.path("machines")) {
                    ObjectNode message = JSON.createObjectNode().put("device", m.path("device").asText()).put("sampleStream", "e24").put("sampleSeq", seq).put("publishTs", now);
                    var members = message.putArray("members");
                    for (JsonNode n : m.path("nodes")) {
                        DataValue v = read.get(at++);
                        members.addObject().put("metric", n.asText().substring(n.asText().lastIndexOf('.') + 1)).put("uaStatusCode", v.getStatusCode().getValue())
                                .put("sourceTs", v.getSourceTime().getJavaTime()).put("serverTs", v.getServerTime().getJavaTime())
                                .set("value", JSON.valueToTree(plain(v.getValue().getValue())));
                    }
                    lines.append(message).append('\n');
                }
                Path file = out.resolve(String.format("samples/%05d.jsonl", seq * config.path("sampleMs").asLong() / 600_000));
                Files.writeString(file, lines, StandardOpenOption.CREATE, StandardOpenOption.APPEND);
                for (long left; (left = next + (seq + 1) * every - System.nanoTime()) > 0; ) TimeUnit.NANOSECONDS.sleep(left);
            }
        } catch (Exception e) {
            e.printStackTrace();
            System.exit(1);
        }
    }

    static Object plain(Object v) { return v instanceof Number n && !(v instanceof Double) ? n.longValue() : v; }

    // ---- OPC UA -----------------------------------------------------------------------------------------------------

    static OpcUaClient client(Path pki) throws Exception {
        SecurityPolicy policy = pki == null ? SecurityPolicy.None : SecurityPolicy.Basic256Sha256;
        X509Certificate certificate = pki == null ? null : (X509Certificate) CertificateFactory.getInstance("X.509")
                .generateCertificate(new ByteArrayInputStream(Files.readAllBytes(pki.resolve("edge-cert.der"))));
        var key = pki == null ? null : KeyFactory.getInstance("RSA").generatePrivate(new PKCS8EncodedKeySpec(Files.readAllBytes(pki.resolve("edge-key.pkcs8"))));
        OpcUaClient c = OpcUaClient.create(text("opcua"), all -> all.stream().filter(e -> policy.getUri().equals(e.getSecurityPolicyUri())).findFirst(), transport -> { }, b -> {
            if (pki != null) {
                b.setApplicationUri(text("panelUri")).setCertificate(certificate).setCertificateChain(new X509Certificate[] {certificate})
                        .setKeyPair(new KeyPair(certificate.getPublicKey(), key)).setIdentityProvider(new X509IdentityProvider(certificate, key));
            }
        });
        c.connect();
        return c;
    }

    static String text(String field) { return config.path(field).asText(); }
}
