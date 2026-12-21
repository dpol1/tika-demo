package e2e;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import java.io.FileWriter;
import java.io.PrintWriter;
import java.util.Iterator;
import java.util.concurrent.TimeUnit;
import org.apache.tika.grpc.v2.Document;
import org.apache.tika.grpc.v2.EmbeddedDocument;
import org.apache.tika.grpc.v2.FetchAndParseStreamRequest;
import org.apache.tika.grpc.v2.FetchAndParseStreamResponse;
import org.apache.tika.grpc.v2.MetadataField;
import org.apache.tika.grpc.v2.TikaV2ServiceGrpc;

/**
 * Asks Tika to fetch one object by key and parse it, and writes one JSON line per message of
 * the reply: one for each embedded document, such as a record of a WARC, then one for the
 * object itself.
 *
 * <p>Usage: {@code FetchByKey <target> <fetcher id> <key> <output file>}
 */
public class FetchByKey {

    private static final ObjectMapper JSON = new ObjectMapper();
    private static final int DEADLINE_SECONDS = 120;

    public static void main(String[] args) throws Exception {
        String target = args[0];
        FetchAndParseStreamRequest request =
                FetchAndParseStreamRequest.newBuilder().setFetcherId(args[1]).setFetchKey(args[2]).build();
        ManagedChannel channel = ManagedChannelBuilder.forTarget(target).usePlaintext().build();
        int embedded = 0;
        long start = System.nanoTime();
        try (PrintWriter out = new PrintWriter(new FileWriter(args[3]), true)) {
            Iterator<FetchAndParseStreamResponse> replies =
                    TikaV2ServiceGrpc.newBlockingStub(channel)
                            .withDeadlineAfter(DEADLINE_SECONDS, TimeUnit.SECONDS)
                            .fetchAndParseStream(request);
            while (replies.hasNext()) {
                FetchAndParseStreamResponse reply = replies.next();
                ObjectNode line =
                        JSON.createObjectNode().put("elapsed_ms", (System.nanoTime() - start) / 1_000_000);
                if (reply.hasEmbedded()) {
                    embedded++;
                    describe(reply.getEmbedded(), line);
                } else {
                    describe(reply.getDocument(), line);
                }
                out.println(line);
            }
        } finally {
            channel.shutdownNow();
        }
        System.out.println(">>> fetch by key " + args[2] + ": " + embedded + " embedded documents");
        System.exit(0);
    }

    private static void describe(EmbeddedDocument doc, ObjectNode line) {
        line.put("part", "embedded")
                .put("path", doc.getPath())
                .put("content_type", doc.getContentType())
                .put("status", doc.getStatus().getStatus().name())
                .put("errors", String.join(" | ", doc.getStatus().getErrorsList()))
                .put("title", doc.getMetadata().getTitle())
                .put("origin_sha256", doc.getOrigin().getSha256());
        ObjectNode extra = line.putObject("extra");
        for (MetadataField field : doc.getExtraList()) {
            if (field.getValue().hasStrings() && field.getValue().getStrings().getValuesCount() > 0) {
                extra.put(field.getKey(), field.getValue().getStrings().getValues(0));
            }
        }
    }

    private static void describe(Document doc, ObjectNode line) {
        line.put("part", "document")
                .put("content_type", doc.getContentType())
                .put("status", doc.getStatus().getStatus().name())
                .put("errors", String.join(" | ", doc.getStatus().getErrorsList()))
                .put("pipes_status", doc.getStatus().getPipesStatus())
                .put("embedded_in_document", doc.getEmbeddedCount());
    }

    private FetchByKey() {}
}
