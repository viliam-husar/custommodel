package com.sivimed.customspeed;

import com.graphhopper.GraphHopper;
import com.graphhopper.GraphHopperConfig;
import com.graphhopper.config.Profile;
import com.graphhopper.jackson.Jackson;
import com.graphhopper.matching.EdgeMatch;
import com.graphhopper.matching.MapMatching;
import com.graphhopper.matching.MatchResult;
import com.graphhopper.matching.Observation;
import com.graphhopper.matching.State;
import com.graphhopper.routing.ev.BooleanEncodedValue;
import com.graphhopper.routing.ev.DecimalEncodedValue;
import com.graphhopper.routing.ev.EncodingManager;
import com.graphhopper.routing.ev.EnumEncodedValue;
import com.graphhopper.routing.ev.RoadClass;
import com.graphhopper.routing.ev.RoadEnvironment;
import com.graphhopper.routing.ev.Surface;
import com.graphhopper.util.CustomModel;
import com.graphhopper.util.EdgeIteratorState;
import com.graphhopper.util.PMap;
import com.graphhopper.util.shapes.GHPoint;
import com.graphhopper.util.shapes.GHPoint3D;

import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import org.w3c.dom.NodeList;

import javax.xml.parsers.DocumentBuilderFactory;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/**
 * Map-matches GPX rides against an OSM graph using GraphHopper 12's map-matching
 * module and writes one CSV row per matched GPS observation, carrying the OSM
 * encoded values of the edge it snapped to plus the original GPX timestamp.
 *
 * GraphHopper's {@link Observation} does not retain the GPX time (it matches on
 * geometry only), so we parse the GPX ourselves, keep the per-observation time
 * and original index in identity maps, and recover them after matching via the
 * fact that {@link State#getEntry()} returns the very Observation instance we
 * passed in.
 *
 * Output columns:
 *   gpx,seq,time_ms,lat,lon,edge,road_class,surface,road_env,avg_slope,
 *   edge_dist_m,get_off_bike
 *
 * `seq` is the observation's ORIGINAL index in its track, so the Python side
 * can detect (and discard) segments that span an observation map-matching
 * dropped as an outlier.
 */
public class GpxEdgeExtractor {

    public static void main(String[] args) throws Exception {
        String pbf = null, cache = "graph-cache", out = "matched.csv", profile = "bike";
        boolean elevation = false;
        List<String> gpxArgs = new ArrayList<>();
        for (int i = 0; i < args.length; i++) {
            switch (args[i]) {
                case "--pbf" -> pbf = args[++i];
                case "--cache" -> cache = args[++i];
                case "--out" -> out = args[++i];
                case "--profile" -> profile = args[++i];
                case "--elevation" -> elevation = true;
                default -> gpxArgs.add(args[i]);
            }
        }
        if (pbf == null || gpxArgs.isEmpty()) {
            System.err.println("usage: GpxEdgeExtractor --pbf region.osm.pbf "
                    + "[--cache dir] [--out matched.csv] [--profile bike] "
                    + "[--elevation] <gpx-file-or-dir> ...");
            System.exit(1);
        }

        GraphHopper hopper = boot(pbf, cache, profile, elevation);
        try {
            EvReader ev = new EvReader(hopper.getEncodingManager());
            PMap hints = new PMap().putObject("profile", profile);
            MapMatching matching = MapMatching.fromGraphHopper(hopper, hints);

            List<Path> files = expand(gpxArgs);
            System.out.println("Matching " + files.size() + " GPX file(s)...");
            try (BufferedWriter w = Files.newBufferedWriter(Path.of(out), StandardCharsets.UTF_8)) {
                w.write("gpx,seq,time_ms,lat,lon,edge,road_class,surface,road_env,"
                        + "avg_slope,edge_dist_m,get_off_bike\n");
                int ok = 0, fail = 0;
                long rows = 0;
                for (Path f : files) {
                    try {
                        rows += matchOne(matching, ev, f, w);
                        ok++;
                    } catch (Exception e) {
                        fail++;
                        System.err.println("  skip " + f.getFileName() + ": " + e.getMessage());
                    }
                }
                System.out.println("Matched " + ok + " ok, " + fail + " failed, "
                        + rows + " observation rows -> " + out);
            }
        } finally {
            hopper.close();
        }
    }

    /** Build (import or load) the routing graph with the encoded values we read. */
    private static GraphHopper boot(String pbf, String cache, String profile,
                                    boolean elevation) throws IOException {
        CustomModel bikeModel = Jackson.newObjectMapper()
                .readValue(resource("bike.json"), CustomModel.class);

        GraphHopperConfig cfg = new GraphHopperConfig();
        cfg.putObject("datareader.file", pbf);
        cfg.putObject("graph.location", cache);
        cfg.putObject("graph.encoded_values", String.join(",",
                "road_class", "surface", "road_environment", "average_slope",
                "get_off_bike", "bike_access", "bike_priority", "bike_average_speed",
                "bike_road_access", "bike_network", "mtb_rating", "hike_rating",
                "roundabout", "ferry_speed"));
        if (elevation) {
            cfg.putObject("graph.elevation.provider", "srtm");
            cfg.putObject("graph.elevation.cache_dir", cache + "/elevation");
        }
        cfg.setProfiles(List.of(new Profile(profile).setCustomModel(bikeModel)));

        GraphHopper hopper = new GraphHopper();
        hopper.init(cfg);
        hopper.importOrLoad();
        return hopper;
    }

    private static long matchOne(MapMatching matching, EvReader ev, Path gpx,
                                 BufferedWriter w) throws Exception {
        List<TimedPoint> pts = parseGpx(gpx);
        if (pts.size() < 2) throw new IllegalArgumentException("too few points");

        List<Observation> observations = new ArrayList<>(pts.size());
        IdentityHashMap<Observation, TimedPoint> meta = new IdentityHashMap<>();
        for (TimedPoint p : pts) {
            Observation o = new Observation(new GHPoint(p.lat, p.lon));
            observations.add(o);
            meta.put(o, p);
        }

        MatchResult mr = matching.match(observations);
        String name = gpx.getFileName().toString();
        long count = 0;
        for (EdgeMatch em : mr.getEdgeMatches()) {
            EdgeIteratorState edge = em.getEdgeState();
            EvReader.Values v = ev.read(edge);
            double edgeDist = edge.getDistance();
            int edgeId = edge.getEdge();
            for (State s : em.getStates()) {
                TimedPoint p = meta.get(s.getEntry());
                if (p == null) continue;
                GHPoint3D snap = s.getSnap().getSnappedPoint();
                w.write(String.format(java.util.Locale.ROOT,
                        "%s,%d,%s,%.7f,%.7f,%d,%s,%s,%s,%.3f,%.2f,%s%n",
                        name, p.seq,
                        p.timeMs == null ? "" : String.valueOf(p.timeMs),
                        snap.lat, snap.lon, edgeId,
                        v.roadClass, v.surface, v.roadEnv, v.avgSlope,
                        edgeDist, v.getOffBike));
                count++;
            }
        }
        return count;
    }

    // --- encoded value reader ----------------------------------------------
    static final class EvReader {
        private final EnumEncodedValue<RoadClass> rc;
        private final EnumEncodedValue<Surface> surf;
        private final EnumEncodedValue<RoadEnvironment> env;
        private final DecimalEncodedValue slope;   // may be null if no elevation
        private final BooleanEncodedValue offBike;  // may be null

        EvReader(EncodingManager em) {
            this.rc = em.getEnumEncodedValue(RoadClass.KEY, RoadClass.class);
            this.surf = em.getEnumEncodedValue(Surface.KEY, Surface.class);
            this.env = em.getEnumEncodedValue(RoadEnvironment.KEY, RoadEnvironment.class);
            this.slope = em.hasEncodedValue("average_slope")
                    ? em.getDecimalEncodedValue("average_slope") : null;
            this.offBike = em.hasEncodedValue("get_off_bike")
                    ? em.getBooleanEncodedValue("get_off_bike") : null;
        }

        Values read(EdgeIteratorState e) {
            Values v = new Values();
            v.roadClass = e.get(rc).name();
            v.surface = e.get(surf).name();
            v.roadEnv = e.get(env).name();
            v.avgSlope = slope == null ? 0.0 : e.get(slope);
            v.getOffBike = offBike != null && e.get(offBike);
            return v;
        }

        static final class Values {
            String roadClass, surface, roadEnv;
            double avgSlope;
            boolean getOffBike;
        }
    }

    // --- minimal GPX parsing (lat/lon + ISO-8601 time) ---------------------
    record TimedPoint(double lat, double lon, Long timeMs, int seq) { }

    static List<TimedPoint> parseGpx(Path gpx) throws Exception {
        DocumentBuilderFactory dbf = DocumentBuilderFactory.newInstance();
        dbf.setNamespaceAware(true);
        Document doc = dbf.newDocumentBuilder().parse(gpx.toFile());
        NodeList trkpts = doc.getElementsByTagNameNS("*", "trkpt");
        List<TimedPoint> out = new ArrayList<>(trkpts.getLength());
        for (int i = 0; i < trkpts.getLength(); i++) {
            Element pt = (Element) trkpts.item(i);
            double lat = Double.parseDouble(pt.getAttribute("lat"));
            double lon = Double.parseDouble(pt.getAttribute("lon"));
            Long t = parseTime(childText(pt, "time"));
            out.add(new TimedPoint(lat, lon, t, i));
        }
        return out;
    }

    private static String childText(Element parent, String localName) {
        NodeList ns = parent.getElementsByTagNameNS("*", localName);
        for (int i = 0; i < ns.getLength(); i++) {
            Node n = ns.item(i);
            if (n.getParentNode() == parent) return n.getTextContent().trim();
        }
        return null;
    }

    private static Long parseTime(String s) {
        if (s == null || s.isEmpty()) return null;
        try {
            return Instant.parse(s).toEpochMilli();
        } catch (Exception ignore) {
            try {
                return OffsetDateTime.parse(s).toInstant().toEpochMilli();
            } catch (Exception ignore2) {
                return null;
            }
        }
    }

    // --- helpers -----------------------------------------------------------
    private static List<Path> expand(List<String> args) throws IOException {
        List<Path> files = new ArrayList<>();
        for (String a : args) {
            Path p = Path.of(a);
            if (Files.isDirectory(p)) {
                try (Stream<Path> s = Files.walk(p)) {
                    files.addAll(s.filter(Files::isRegularFile)
                            .filter(f -> f.toString().toLowerCase().endsWith(".gpx"))
                            .collect(Collectors.toList()));
                }
            } else {
                files.add(p);
            }
        }
        files.sort(Path::compareTo);
        return files;
    }

    private static InputStream resource(String name) {
        InputStream in = GpxEdgeExtractor.class.getClassLoader().getResourceAsStream(name);
        if (in == null) throw new IllegalStateException("missing resource: " + name);
        return in;
    }
}
