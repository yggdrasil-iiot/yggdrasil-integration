import java.nio.file.Files;
import java.nio.file.Path;
import yggdrasil.forseti.cli.live.Placement;

/**
 * Writes over which Kafka partitions Forseti spreads the devices of a published release.
 *
 * <pre>java -cp &lt;forseti-loop.jar&gt; Routing.java &lt;registry&gt; &lt;stream&gt; &lt;out.json&gt;</pre>
 */
public class Routing {
    public static void main(String[] a) throws Exception {
        Files.writeString(Path.of(a[2]), Placement.routing(Placement.read(Path.of(a[0]), a[1])).toPrettyString() + "\n");
    }
}
