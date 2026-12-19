package e2e;

import crawlercommons.urlfrontier.URLFrontierGrpc;
import crawlercommons.urlfrontier.Urlfrontier.AckMessage;
import crawlercommons.urlfrontier.Urlfrontier.DiscoveredURLItem;
import crawlercommons.urlfrontier.Urlfrontier.URLInfo;
import crawlercommons.urlfrontier.Urlfrontier.URLItem;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import io.grpc.stub.StreamObserver;
import java.io.FileInputStream;
import java.io.InputStream;
import java.net.URI;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.apache.storm.Config;
import org.apache.storm.LocalCluster;
import org.apache.storm.hdfs.bolt.format.FileNameFormat;
import org.apache.storm.topology.TopologyBuilder;
import org.apache.storm.tuple.Fields;
import org.apache.stormcrawler.bolt.FetcherBolt;
import org.apache.stormcrawler.bolt.JSoupParserBolt;
import org.apache.stormcrawler.bolt.URLPartitionerBolt;
import org.apache.stormcrawler.indexing.StdOutIndexer;
import org.apache.stormcrawler.urlfrontier.Spout;
import org.apache.stormcrawler.urlfrontier.StatusUpdaterBolt;
import org.apache.stormcrawler.warc.WARCFileNameFormat;
import org.apache.stormcrawler.warc.WARCHdfsBolt;
import org.yaml.snakeyaml.Yaml;

/**
 * Runs a local crawl: ParseBytesBolt sends the fetched bytes to Tika and adds its results to the
 * metadata, JSoupParserBolt discovers links, and the indexer prints the {@code tika.} fields.
 * The status updater sends discovered URLs back to URLFrontier. The WARC bolt writes every
 * fetched document to one WARC file under {@code out/warc}.
 *
 * <p>Usage: {@code CrawlTopology [minutes] [seeds file] [crawler conf]}
 */
public class CrawlTopology {

    /** Storm config key that holds the file system settings of the WARC bolt. */
    private static final String WARC_CONFIG_KEY = "warc";

    public static void main(String[] args) throws Exception {
        int runMinutes = args.length > 0 ? Integer.parseInt(args[0]) : 2;
        Path seeds = Path.of(args.length > 1 ? args[1] : "testserver/seeds.txt");
        String crawlerConf = args.length > 2 ? args[2] : "crawler-conf.yaml";

        Config conf = new Config();
        conf.putAll(loadConfigSection("/crawler-default.yaml", true));
        conf.putAll(loadConfigSection(crawlerConf, false));
        // RawLocalFileSystem writes each sync to the file; the default checksum one does not.
        conf.put(WARC_CONFIG_KEY, Map.of("fs.file.impl", "org.apache.hadoop.fs.RawLocalFileSystem"));

        injectSeeds(Files.readAllLines(seeds));

        TopologyBuilder builder = new TopologyBuilder();
        builder.setSpout("spout", new Spout(), 1);
        builder.setBolt("partitioner", new URLPartitionerBolt(), 1).shuffleGrouping("spout");
        builder.setBolt("fetcher", new FetcherBolt(), 1)
                .fieldsGrouping("partitioner", new Fields("key"));
        // ParseBytesBolt sits between the fetcher and the HTML parser: it adds Tika's results
        // to each document's metadata, and JSoupParserBolt still discovers links.
        builder.setBolt("parsebytes", new ParseBytesBolt(), 1).localOrShuffleGrouping("fetcher");
        builder.setBolt("warc", warcBolt(), 1).localOrShuffleGrouping("fetcher");
        builder.setBolt("parse", new JSoupParserBolt(), 1).localOrShuffleGrouping("parsebytes");
        builder.setBolt("index", new StdOutIndexer(), 1).localOrShuffleGrouping("parse");
        builder.setBolt("status", new StatusUpdaterBolt(), 1)
                .fieldsGrouping("spout", "status", new Fields("url"))
                .fieldsGrouping("fetcher", "status", new Fields("url"))
                .fieldsGrouping("parse", "status", new Fields("url"))
                .fieldsGrouping("index", "status", new Fields("url"));

        try (LocalCluster cluster = new LocalCluster()) {
            cluster.submitTopology("tika-demo", conf, builder.createTopology());
            System.out.println(">>> topology running for " + runMinutes + " minutes");
            Thread.sleep(runMinutes * 60_000L);
            System.out.println(">>> run window elapsed, shutting down");
        }
        System.exit(0);
    }

    /** Writes each document the fetcher emits as a record of a WARC file under out/warc. */
    private static WARCHdfsBolt warcBolt() {
        FileNameFormat name =
                new WARCFileNameFormat().withPath(Path.of("out", "warc").toAbsolutePath().toString());
        WARCHdfsBolt bolt = (WARCHdfsBolt) new WARCHdfsBolt().withFileNameFormat(name);
        bolt.withConfigKey(WARC_CONFIG_KEY);
        // The bolt adds the file name and date to this map when it opens the file.
        bolt.withHeader(new HashMap<>(Map.of("software", "tika-demo", "format", "WARC File Format 1.0")));
        return bolt;
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> loadConfigSection(String path, boolean classpath)
            throws Exception {
        try (InputStream is =
                classpath
                        ? CrawlTopology.class.getResourceAsStream(path)
                        : new FileInputStream(path)) {
            Map<String, Object> raw = new Yaml().load(is);
            Object section = raw.get("config");
            return section instanceof Map ? (Map<String, Object>) section : raw;
        }
    }

    private static void injectSeeds(List<String> seedUrls) throws Exception {
        ManagedChannel channel =
                ManagedChannelBuilder.forTarget("localhost:7072").usePlaintext().build();
        try {
            URLFrontierGrpc.URLFrontierStub stub = URLFrontierGrpc.newStub(channel);
            CountDownLatch done = new CountDownLatch(1);
            StreamObserver<URLItem> sender =
                    stub.putURLs(
                            new StreamObserver<AckMessage>() {
                                @Override
                                public void onNext(AckMessage value) {}

                                @Override
                                public void onError(Throwable t) {
                                    t.printStackTrace();
                                    done.countDown();
                                }

                                @Override
                                public void onCompleted() {
                                    done.countDown();
                                }
                            });
            int sent = 0;
            for (String url : seedUrls) {
                if (url.isBlank()) {
                    continue;
                }
                String host = URI.create(url).getHost();
                URLInfo info = URLInfo.newBuilder().setUrl(url).setKey(host).build();
                sender.onNext(
                        URLItem.newBuilder()
                                .setDiscovered(DiscoveredURLItem.newBuilder().setInfo(info).build())
                                .build());
                sent++;
            }
            sender.onCompleted();
            if (!done.await(30, TimeUnit.SECONDS)) {
                throw new IllegalStateException("seed injection timed out");
            }
            System.out.println(">>> seeds injected: " + sent + " URLs");
        } finally {
            channel.shutdownNow();
        }
    }

    private CrawlTopology() {}
}
