/**
 * expr_probe.jsx - After Effects ground truth for expression evaluation.
 *
 * Builds one comp with a few layers (static, keyframed, 3-D), sets each
 * probe expression on a property, records valueAtTime(t, false) (post
 * expression) and valueAtTime(t, true) (pre expression) over a time grid,
 * then clears the expression so the next case starts clean.
 *
 * Numbers are written with 17 significant digits (round-trip exact), as raw
 * JSON tokens; NaN / Infinity become strings.
 *
 * Config: scripts/_tmp_expr/config.txt, line 1 = expression engine
 * ("extendscript" | "javascript-1.0"), line 2 = output folder.
 *
 * Usage (headless): run_probe.ps1 writes the config and runs this script.
 */

(function () {
    var scriptFile = new File($.fileName);
    var repoRoot = scriptFile.parent.parent.parent;
    var cfgFile = new File(repoRoot.fsName + "/scripts/_tmp_expr/config.txt");
    cfgFile.open("r");
    var engine = cfgFile.readln();
    var outDir = cfgFile.readln();
    // Optional line 3: an external case list (fuzzing), run instead of the
    // built-in cases on the same fixture.
    var extCasesPath = cfgFile.eof ? "" : cfgFile.readln();
    // Optional line 4: a base project this AE version can open.
    var baseOverride = cfgFile.eof ? "" : cfgFile.readln();
    cfgFile.close();
    var tag = engine === "javascript-1.0" ? "js" : "es";

    var outFolder = new Folder(outDir);
    if (!outFolder.exists) outFolder.create();
    var logFile = new File(outDir + "/probe_" + tag + "_log.txt");
    logFile.open("w");
    logFile.writeln("expr_probe " + engine + " - " + new Date().toString() + " - AE " + app.version);
    logFile.close();
    function log(m) { logFile.open("a"); logFile.writeln(m); logFile.close(); }

    // ---------------------------------------------------------------- JSON
    // ExtendScript prints at most ~15 significant digits, so a double is
    // written exactly as "#<sign><hi>:<lo>:<e>": the 53-bit integer mantissa
    // split into two small integers (hi * 2^27 + lo) and a power of two.
    function fnum(n) {
        if (n !== n) return '"NaN"';
        if (n === Infinity) return '"Infinity"';
        if (n === -Infinity) return '"-Infinity"';
        if (n === 0) return (1 / n < 0) ? "-0.0" : "0";
        var neg = n < 0;
        var a = neg ? -n : n;
        var e = 0;
        while (a < 4503599627370496) { a *= 2; e--; }
        while (a >= 9007199254740992) { a /= 2; e++; }
        var hi = Math.floor(a / 134217728);
        var lo = a - hi * 134217728;
        return '"#' + (neg ? "-" : "") + hi + ":" + lo + ":" + e + '"';
    }
    function jstr(s) {
        return '"' + String(s).replace(/\\/g, "\\\\").replace(/"/g, '\\"')
            .replace(/\n/g, "\\n").replace(/\r/g, "\\r").replace(/\t/g, "\\t") + '"';
    }
    function js(v) {
        if (v === null || v === undefined) return "null";
        if (typeof v === "number") return fnum(v);
        if (typeof v === "boolean") return v ? "true" : "false";
        if (typeof v === "string") return jstr(v);
        if (v instanceof Array) {
            var parts = [];
            for (var i = 0; i < v.length; i++) parts.push(js(v[i]));
            return "[" + parts.join(",") + "]";
        }
        var keys = [];
        for (var k in v) {
            if (v.hasOwnProperty(k)) keys.push(jstr(k) + ":" + js(v[k]));
        }
        return "{" + keys.join(",") + "}";
    }
    function toPlain(val) {
        if (val instanceof TextDocument) return "S:" + val.text;
        if (val instanceof Shape) {
            return { shape: true, closed: val.closed, vertices: val.vertices, inTangents: val.inTangents, outTangents: val.outTangents };
        }
        if (val instanceof Array) {
            var arr = [];
            for (var i = 0; i < val.length; i++) arr.push(val[i]);
            return arr;
        }
        return val;
    }

    // ---------------------------------------------------------------- setup
    var baseAep = baseOverride || repoRoot.fsName + "/samples/models/property/keyframe_1D.aep";
    if (app.project) app.project.close(CloseOptions.DO_NOT_SAVE_CHANGES);
    app.open(new File(baseAep));
    var proj = app.project;
    for (var i = proj.numItems; i >= 1; i--) {
        var it = proj.item(i);
        if (it instanceof CompItem) it.remove();
    }
    // AE before 16.0 has the legacy engine only, and no expressionEngine.
    try {
        proj.expressionEngine = engine;
    } catch (e) {
        log("no expressionEngine: " + e);
    }
    log("engine now " + proj.expressionEngine);

    var FPS = 24;
    var comp = proj.items.addComp("M", 1920, 1080, 1, 3, FPS);
    // Added bottom-up so the final indices are A=1, B=2, C=3, D=4, E=5.
    var E = comp.layers.addSolid([0.6, 0.2, 0.2], "E", 100, 100, 1);
    var D = comp.layers.addSolid([0.2, 0.6, 0.2], "D", 300, 200, 1);
    var C = comp.layers.addSolid([0.2, 0.4, 0.6], "C", 200, 150, 1);
    var B = comp.layers.addSolid([0.5, 0.5, 0.5], "B", 100, 100, 1);
    var A = comp.layers.addSolid([1, 0, 0], "A", 100, 100, 1);
    var layers = { A: A, B: B, C: C, D: D };

    function tf(l) { return l.property("ADBE Transform Group"); }
    function setKeys(prop, times, values) {
        for (var i = 0; i < times.length; i++) prop.setValueAtTime(times[i], values[i]);
    }
    // B: keyframed layer.
    setKeys(tf(B).property("ADBE Position"), [0.25, 0.75, 1.0], [[100, 100], [500, 300], [200, 600]]);
    setKeys(tf(B).property("ADBE Rotate Z"), [1.0, 1.5, 2.0], [0, 90, 45]);
    var bOpa = tf(B).property("ADBE Opacity");
    setKeys(bOpa, [0.5, 1.0, 1.5], [100, 20, 80]);
    bOpa.setInterpolationTypeAtKey(1, KeyframeInterpolationType.HOLD, KeyframeInterpolationType.HOLD);
    setKeys(tf(B).property("ADBE Scale"), [0.5, 1.0], [[100, 100, 100], [50, 150, 100]]);
    var slider = B.property("ADBE Effect Parade").addProperty("ADBE Slider Control");
    setKeys(slider.property("ADBE Slider Control-0001"), [0.25, 1.0, 1.75], [0, 100, 50]);
    // C: 3-D layer with a transform; D: 2-D child of C.
    C.threeDLayer = true;
    tf(C).property("ADBE Position").setValue([800, 400, 200]);
    tf(C).property("ADBE Rotate Y").setValue(30);
    tf(C).property("ADBE Scale").setValue([120, 80, 100]);
    D.parent = C;
    tf(D).property("ADBE Position").setValue([50, 20]);
    tf(A).property("ADBE Position").setValue([960, 540]);
    // A: three effects (stream-id probes) and one mask.
    A.property("ADBE Effect Parade").addProperty("ADBE Gaussian Blur 2");
    A.property("ADBE Effect Parade").addProperty("ADBE Point Control");
    A.property("ADBE Effect Parade").addProperty("ADBE Drop Shadow");
    var maskA = A.property("ADBE Mask Parade").addProperty("ADBE Mask Atom");
    var maskShape = new Shape();
    maskShape.vertices = [[10, 10], [90, 10], [90, 90], [10, 90]];
    maskShape.closed = true;
    maskA.property("ADBE Mask Shape").setValue(maskShape);
    // Second batch: eased keys (1-D and a curved motion path), a stream
    // driven by an expression, a second slider on B.
    var ePos = tf(E).property("ADBE Position");
    setKeys(ePos, [0.25, 1.0, 1.75], [[100, 500], [600, 300], [300, 900]]);
    ePos.setSpatialTangentsAtKey(1, [0, 0, 0], [150, -80, 0]);
    ePos.setSpatialTangentsAtKey(2, [-60, -120, 0], [60, 120, 0]);
    ePos.setSpatialTangentsAtKey(3, [-200, 50, 0], [0, 0, 0]);
    ePos.setTemporalEaseAtKey(1, [new KeyframeEase(0, 33)], [new KeyframeEase(0, 75)]);
    ePos.setTemporalEaseAtKey(2, [new KeyframeEase(400, 50)], [new KeyframeEase(400, 50)]);
    ePos.setTemporalEaseAtKey(3, [new KeyframeEase(0, 60)], [new KeyframeEase(0, 60)]);
    tf(E).property("ADBE Rotate Z").expression = "time * 10";
    var sl2 = B.property("ADBE Effect Parade").addProperty("ADBE Slider Control");
    var sl2p = sl2.property("ADBE Slider Control-0001");
    setKeys(sl2p, [0.25, 1.0, 1.75], [0, 100, 50]);
    sl2p.setTemporalEaseAtKey(1, [new KeyframeEase(0, 33)], [new KeyframeEase(0, 75)]);
    sl2p.setTemporalEaseAtKey(2, [new KeyframeEase(20, 50)], [new KeyframeEase(-30, 40)]);
    sl2p.setTemporalEaseAtKey(3, [new KeyframeEase(0, 60)], [new KeyframeEase(0, 60)]);

    // Third batch: comp N (25 fps, camera, light, 3-D parent chain, a
    // scaled 2-D layer, stretched layers, a time-remapped precomp, markers,
    // text) and comp W (non-square pixels). Each creation is shielded so a
    // refusal only loses its own cases.
    var layerComp = {};
    function shield(label, fn) {
        try { fn(); } catch (e) { log("SETUP FAILED " + label + ": " + e.toString()); }
    }
    var compN = proj.items.addComp("N", 1000, 500, 1, 3, 25);
    function addN(name, w, h) {
        var l = compN.layers.addSolid([0.5, 0.5, 0.5], name, w, h, 1);
        layers[name] = l; layerComp[name] = "N";
        return l;
    }
    var S2 = addN("S2", 100, 100);
    var S = addN("S", 100, 100);
    var R = addN("R", 200, 100);
    var Q = addN("Q", 80, 60);
    var P = addN("P", 200, 150);
    P.threeDLayer = true;
    tf(P).property("ADBE Position").setValue([300, 200, 100]);
    tf(P).property("ADBE Rotate X").setValue(20);
    tf(P).property("ADBE Rotate Z").setValue(15);
    tf(P).property("ADBE Scale").setValue([50, 150, 100]);
    Q.threeDLayer = true;
    Q.parent = P;
    tf(Q).property("ADBE Position").setValue([40, 30, -20]);
    tf(Q).property("ADBE Rotate Y").setValue(25);
    tf(R).property("ADBE Position").setValue([400, 250]);
    tf(R).property("ADBE Rotate Z").setValue(30);
    tf(R).property("ADBE Scale").setValue([200, 50]);
    setKeys(tf(S).property("ADBE Rotate Z"), [0.4, 0.8, 1.2], [0, 90, 30]);
    S.startTime = 0.5;
    S.stretch = 200;
    setKeys(tf(S2).property("ADBE Rotate Z"), [0.4, 0.8, 1.2], [0, 90, 30]);
    shield("S2 stretch", function () { S2.stretch = -100; });
    shield("markers", function () {
        var mv = new MarkerValue("hello");
        mv.duration = 0.2;
        R.property("ADBE Marker").setValueAtTime(0.5, mv);
        R.property("ADBE Marker").setValueAtTime(1.25, new MarkerValue("b"));
        compN.markerProperty.setValueAtTime(0.3, new MarkerValue("c1"));
        compN.markerProperty.setValueAtTime(1.0, new MarkerValue("c2"));
    });
    shield("precomp", function () {
        var PRE = compN.layers.add(comp);
        PRE.name = "PRE";
        layers.PRE = PRE; layerComp.PRE = "N";
        PRE.timeRemapEnabled = true;
        var tr = PRE.property("ADBE Time Remapping");
        tr.setValueAtTime(1.0, 0.2);
        tr.setValueAtTime(2.0, 1.4);
    });
    shield("text", function () {
        var TX = compN.layers.addText("Hello World");
        TX.name = "T";
        layers.T = TX; layerComp.T = "N";
    });
    shield("camera", function () {
        var CAM = compN.layers.addCamera("CAM", [500, 250]);
        layers.CAM = CAM; layerComp.CAM = "N";
        tf(CAM).property("ADBE Position").setValue([600, 200, -900]);
    });
    shield("light", function () {
        var LGT = compN.layers.addLight("LGT", [500, 250]);
        layers.LGT = LGT; layerComp.LGT = "N";
    });
    layers.E = E;
    // Batch 3b: a start-offset layer and a 50 % layer in comp N, and small
    // comps of several sizes, with and without a camera, for the zoom rule.
    var S3 = addN("S3", 100, 100);
    setKeys(tf(S3).property("ADBE Rotate Z"), [0.4, 0.8, 1.2], [0, 90, 30]);
    S3.startTime = 0.13;
    var S4 = addN("S4", 100, 100);
    setKeys(tf(S4).property("ADBE Rotate Z"), [0.4, 0.8, 1.2], [0, 90, 30]);
    S4.stretch = 50;
    var zoomSizes = [[1000, 500, 1], [1280, 720, 1], [3840, 2160, 1], [720, 576, 1.0940], [500, 1000, 1], [1921, 1080, 1]];
    for (var zi = 0; zi < zoomSizes.length; zi++) {
        (function (zi) {
            var zs = zoomSizes[zi];
            var cz = proj.items.addComp("Z" + zi, zs[0], zs[1], zs[2], 3, 24);
            var lz = cz.layers.addSolid([0.5, 0.5, 0.5], "ZL" + zi, 100, 100, 1);
            lz.threeDLayer = true;
            tf(lz).property("ADBE Position").setValue([zs[0] / 2 + 40, zs[1] / 2 - 30, 120]);
            layers["ZL" + zi] = lz; layerComp["ZL" + zi] = "Z" + zi;
            var cc = proj.items.addComp("ZC" + zi, zs[0], zs[1], zs[2], 3, 24);
            var lc = cc.layers.addSolid([0.5, 0.5, 0.5], "ZM" + zi, 100, 100, 1);
            layers["ZM" + zi] = lc; layerComp["ZM" + zi] = "ZC" + zi;
            shield("zoom camera " + zi, function () { cc.layers.addCamera("CAM", [zs[0] / 2, zs[1] / 2]); });
        })(zi);
    }
    var compW = proj.items.addComp("W", 720, 480, 0.9091, 3, 24);
    var WB = compW.layers.addSolid([0.5, 0.5, 0.5], "WB", 100, 100, 1);
    var WA = compW.layers.addSolid([0.5, 0.5, 0.5], "WA", 100, 100, 1);
    layers.WA = WA; layerComp.WA = "W";
    layers.WB = WB; layerComp.WB = "W";
    WA.threeDLayer = true;
    tf(WA).property("ADBE Position").setValue([300, 200, 150]);
    tf(WA).property("ADBE Rotate Y").setValue(40);
    tf(WB).property("ADBE Position").setValue([200, 100]);
    tf(WB).property("ADBE Rotate Z").setValue(20);

    var TIMES = [];
    for (var fr = 0; fr < 48; fr++) TIMES.push(fr / FPS);
    TIMES.push(0.1234);
    TIMES.push(1.98765);

    // ---------------------------------------------------------------- cases
    var T = ["ADBE Transform Group"];
    var OPA = T.concat(["ADBE Opacity"]);
    var ROT = T.concat(["ADBE Rotate Z"]);
    var POS = T.concat(["ADBE Position"]);
    var SCL = T.concat(["ADBE Scale"]);
    var ANC = T.concat(["ADBE Anchor Point"]);
    var SLD = ["ADBE Effect Parade", "ADBE Slider Control", "ADBE Slider Control-0001"];

    var cases = [];
    function c(name, layer, path, expr) { cases.push({ name: name, layer: layer, path: path, expr: expr }); }

    // Basics / time / value
    c("time", "A", OPA, "time");
    c("time_x36", "A", ROT, "time * 36");
    c("value", "A", OPA, "value");
    c("value_plus_10", "A", OPA, "value + 10");
    c("value_pos", "A", POS, "value");
    c("value_pos_index", "A", POS, "[value[0] + 10, value[1] - 5]");
    c("pi", "A", OPA, "Math.PI");
    c("third", "A", OPA, "1/3");
    c("sin_time", "A", OPA, "Math.sin(time * Math.PI) * 50 + 50");
    c("frame_duration", "A", OPA, "thisComp.frameDuration * 100");
    c("comp_width", "A", OPA, "thisComp.width");
    c("comp_height", "A", OPA, "thisComp.height");
    c("comp_duration", "A", OPA, "thisComp.duration");
    c("comp_numlayers", "A", OPA, "thisComp.numLayers");
    c("comp_pixel_aspect", "A", OPA, "thisComp.pixelAspect");
    c("layer_index", "A", OPA, "thisLayer.index");
    c("layer_index_b", "B", OPA, "index");
    c("layer_width", "A", OPA, "thisLayer.width");
    c("layer_height", "A", OPA, "height");
    c("layer_inpoint", "A", OPA, "inPoint");
    c("layer_outpoint", "A", OPA, "outPoint");
    c("layer_starttime", "A", OPA, "startTime");
    c("layer_name", "A", OPA, "thisLayer.name.length");

    // Vector maths (engine-dependent)
    c("vec_value_plus_arr", "A", POS, "value + [10, 20]");
    c("vec_arr_plus_arr", "A", POS, "[1, 2] + [3, 4]");
    c("vec_arr_minus_arr", "A", POS, "[1, 2] - [3, 4]");
    c("vec_arr_times_num", "A", POS, "[1, 2] * 2");
    c("vec_num_times_arr", "A", POS, "2 * [1, 2]");
    c("vec_arr_div_num", "A", POS, "[1, 2] / 2");
    c("vec_arr_times_arr", "A", POS, "[1, 2] * [3, 4]");
    c("vec_neg_arr", "A", POS, "-[1, 2]");
    c("vec_arr_plus_num", "A", POS, "[1, 2] + 5");
    c("vec_len_mismatch", "A", POS, "[1, 2, 3] + [10, 20]");
    c("vec_len_mismatch2", "A", SCL, "[1, 2] + [10, 20, 30]");
    c("vec_add", "A", POS, "add([1, 2], [3, 4])");
    c("vec_sub", "A", POS, "sub([1, 2], [3, 4])");
    c("vec_mul", "A", POS, "mul([1, 2], 3)");
    c("vec_div", "A", POS, "div([2, 4], 2)");
    c("vec_dot", "A", OPA, "dot([1, 2], [3, 4])");
    c("vec_cross", "A", SCL, "cross([1, 0, 0], [0, 1, 0])");
    c("vec_length", "A", OPA, "length([3, 4])");
    c("vec_length2", "A", OPA, "length([1, 1], [4, 5])");
    c("vec_normalize", "A", POS, "normalize([3, 4])");
    c("vec_normalize0", "A", POS, "normalize([0, 0])");
    c("clamp", "A", OPA, "clamp(time * 100, 20, 60)");
    c("clamp_arr", "A", POS, "clamp([time * 100, 50], [10, 0], [60, 30])");
    c("str_plus_num", "A", OPA, "\"5\" + 1");
    c("num_plus_str", "A", OPA, "1 + \"5\"");
    c("str_num", "A", OPA, "\"42.5\"");
    c("str_bad", "A", OPA, "\"abc\"");
    c("bool_true", "A", OPA, "true");
    c("null_val", "A", OPA, "null");
    c("undefined_val", "A", OPA, "undefined");
    c("arr_on_1d", "A", OPA, "[7, 8, 9]");
    c("num_on_2d", "A", POS, "5");
    c("short_arr_on_2d", "A", POS, "[5]");
    c("long_arr_on_2d", "A", POS, "[1, 2, 3]");
    c("long_arr_on_3d", "A", SCL, "[1, 2, 3, 4]");
    c("tofixed", "A", OPA, "time.toFixed(2)");
    c("tostring", "A", OPA, "(time * 10).toString()");

    // Interpolation family
    c("linear", "A", OPA, "linear(time, 0, 2, 10, 50)");
    c("linear_clamp", "A", OPA, "linear(time, 0.5, 1.5, 10, 50)");
    c("linear_rev_t", "A", OPA, "linear(time, 1.5, 0.5, 10, 50)");
    c("linear_rev_v", "A", OPA, "linear(time, 0, 2, 50, 10)");
    c("linear_zero_range", "A", OPA, "linear(time, 1, 1, 10, 50)");
    c("linear_arr", "A", POS, "linear(time, 0, 2, [0, 0], [100, 50])");
    c("linear_1arg", "A", OPA, "linear(time / 2)");
    c("linear_3arg", "A", OPA, "linear(time / 2, 10, 50)");
    c("linear_neg", "A", OPA, "linear(time, 0, 2, -10, 10)");
    c("ease", "A", OPA, "ease(time, 0, 2, 10, 50)");
    c("ease_1arg", "A", OPA, "ease(time / 2)");
    c("ease_3arg", "A", OPA, "ease(time / 2, 10, 50)");
    c("ease_arr", "A", POS, "ease(time, 0, 2, [0, 0], [100, 50])");
    c("ease_rev_t", "A", OPA, "ease(time, 2, 0, 10, 50)");
    c("ease_rev_v", "A", OPA, "ease(time, 0, 2, 50, 10)");
    c("ease_clamp", "A", OPA, "ease(time, 0.5, 1.5, 10, 50)");
    c("easein", "A", OPA, "easeIn(time, 0, 2, 10, 50)");
    c("easein_1arg", "A", OPA, "easeIn(time / 2)");
    c("easein_clamp", "A", OPA, "easeIn(time, 0.5, 1.5, 10, 50)");
    c("easeout", "A", OPA, "easeOut(time, 0, 2, 10, 50)");
    c("easeout_1arg", "A", OPA, "easeOut(time / 2)");
    c("easeout_clamp", "A", OPA, "easeOut(time, 0.5, 1.5, 10, 50)");

    // Time conversion / misc globals
    c("time_to_frames", "A", OPA, "timeToFrames(time)");
    c("time_to_frames_30", "A", OPA, "timeToFrames(time, 30)");
    c("time_to_frames_frac", "A", OPA, "timeToFrames(time + 0.02)");
    c("frames_to_time", "A", OPA, "framesToTime(10)");
    c("frames_to_time_30", "A", OPA, "framesToTime(10, 30)");
    c("frames_to_time_t", "A", OPA, "framesToTime(time * 100)");
    c("deg_to_rad", "A", OPA, "degreesToRadians(90)");
    c("rad_to_deg", "A", OPA, "radiansToDegrees(1)");
    c("rgb_to_hsl", "A", SCL, "var h = rgbToHsl([1, 0.5, 0, 1]); [h[0] * 100, h[1] * 100, h[2] * 100]");
    c("hsl_to_rgb", "A", SCL, "var r = hslToRgb([0.3, 0.8, 0.4, 1]); [r[0] * 100, r[1] * 100, r[2] * 100]");
    c("hex_to_rgb", "A", SCL, "var r = hexToRgb(\"FF8040\"); [r[0] * 100, r[1] * 100, r[2] * 100]");
    c("posterize_time", "A", OPA, "posterizeTime(4); time * 100");
    c("posterize_time_3", "A", OPA, "posterizeTime(3); time * 100");
    c("source_rect_w", "A", OPA, "thisLayer.sourceRectAtTime().width");
    c("source_rect_top", "A", OPA, "sourceRectAtTime(time, false).top + 50");
    c("to_comp", "A", POS, "toComp([0, 0])");
    c("to_world", "C", POS, "toWorld([0, 0, 0])");
    c("to_comp_3d", "C", POS, "toComp([0, 0, 0])");
    c("to_comp_child", "D", POS, "toComp([0, 0])");
    c("from_comp", "A", POS, "fromComp([0, 0])");
    c("to_comp_vec", "A", POS, "toCompVec([1, 0])");
    c("other_pos", "A", POS, "thisComp.layer(\"B\").transform.position");
    c("other_pos_x", "A", OPA, "thisComp.layer(\"B\").transform.position[0] / 10");
    c("other_rot", "A", ROT, "thisComp.layer(\"B\").transform.rotation");
    c("other_opa_at", "A", OPA, "thisComp.layer(\"B\").transform.opacity.valueAtTime(time + 0.5)");
    c("other_slider", "A", OPA, "thisComp.layer(\"B\").effect(\"Slider Control\")(\"Slider\")");
    c("other_slider_mn", "A", OPA, "thisComp.layer(\"B\").effect(\"ADBE Slider Control\")(1)");
    c("other_by_index", "A", OPA, "thisComp.layer(2).transform.opacity");
    c("other_scale", "A", SCL, "thisComp.layer(\"B\").transform.scale");
    c("other_c_pos", "A", POS, "thisComp.layer(\"C\").position");

    // Keyframe helpers on the keyframed layer B
    c("k_loopout", "B", POS, "loopOut()");
    c("k_loopout_cycle", "B", POS, "loopOut(\"cycle\")");
    c("k_loopout_pingpong", "B", POS, "loopOut(\"pingpong\")");
    c("k_loopout_offset", "B", POS, "loopOut(\"offset\")");
    c("k_loopout_continue", "B", POS, "loopOut(\"continue\")");
    c("k_loopout_cycle_1", "B", POS, "loopOut(\"cycle\", 1)");
    c("k_loopout_pingpong_1", "B", POS, "loopOut(\"pingpong\", 1)");
    c("k_loopout_offset_1", "B", POS, "loopOut(\"offset\", 1)");
    c("k_loopout_1d", "B", SLD, "loopOut(\"cycle\")");
    c("k_loopout_1d_pp", "B", SLD, "loopOut(\"pingpong\")");
    c("k_loopout_1d_off", "B", SLD, "loopOut(\"offset\")");
    c("k_loopout_1d_cont", "B", SLD, "loopOut(\"continue\")");
    c("k_loopout_hold", "B", OPA, "loopOut(\"cycle\")");
    c("k_loopout_hold_cont", "B", OPA, "loopOut(\"continue\")");
    c("k_loopout_dur", "B", POS, "loopOutDuration(\"cycle\", 0.5)");
    c("k_loopout_dur_pp", "B", POS, "loopOutDuration(\"pingpong\", 0.5)");
    c("k_loopin", "B", ROT, "loopIn()");
    c("k_loopin_cycle", "B", ROT, "loopIn(\"cycle\")");
    c("k_loopin_pingpong", "B", ROT, "loopIn(\"pingpong\")");
    c("k_loopin_offset", "B", ROT, "loopIn(\"offset\")");
    c("k_loopin_continue", "B", ROT, "loopIn(\"continue\")");
    c("k_loopin_cycle_1", "B", ROT, "loopIn(\"cycle\", 1)");
    c("k_loopin_dur", "B", ROT, "loopInDuration(\"cycle\", 0.25)");
    c("k_loopin_pos", "B", POS, "loopIn(\"cycle\")");
    c("k_loopout_scale", "B", SCL, "loopOut(\"pingpong\")");
    c("k_value_at_time", "B", POS, "valueAtTime(time - 0.25)");
    c("k_value_at_fixed", "B", POS, "valueAtTime(0.5)");
    c("k_velocity_at_time", "B", POS, "velocityAtTime(time)");
    c("k_velocity", "B", POS, "velocity");
    c("k_speed_at_time", "B", POS, "speedAtTime(time)");
    c("k_speed", "B", POS, "speed");
    c("k_velocity_1d", "B", ROT, "velocityAtTime(time)");
    c("k_speed_1d", "B", ROT, "speedAtTime(time)");
    c("k_key1_value", "B", POS, "key(1).value");
    c("k_key2_time", "B", OPA, "key(2).time * 100");
    c("k_numkeys", "B", OPA, "numKeys");
    c("k_nearest_index", "B", OPA, "nearestKey(time).index");
    c("k_nearest_time", "B", OPA, "nearestKey(time).time * 100");
    c("k_smooth", "B", POS, "smooth()");
    c("k_smooth_args", "B", POS, "smooth(0.5, 10)");
    c("k_smooth_1d", "B", ROT, "smooth(0.2, 5, time)");
    c("k_smooth_1d_args", "B", OPA, "smooth(0.4, 7)");
    c("k_temporal_wiggle", "B", ROT, "temporalWiggle(2, 0.3)");
    c("k_temporal_wiggle_pos", "B", POS, "temporalWiggle(1, 0.2, 2, 0.5)");
    c("k_wiggle_keyed", "B", POS, "wiggle(2, 50)");
    c("k_value_plus_wiggle", "B", ROT, "value + wiggle(1, 10) - value");

    // Second batch: analytic velocity of streams without an expression,
    // eased keys, tick-snapped times, effect units, colours, 3-D points.
    var DSO = ["ADBE Effect Parade", "ADBE Drop Shadow", "ADBE Drop Shadow-0002"];
    c("p2_vel_other_rot", "A", OPA, "thisComp.layer(\"B\").rotation.velocityAtTime(time)");
    c("p2_vel_other_rot_fixed", "A", OPA, "thisComp.layer(\"B\").rotation.velocityAtTime(1.2) / 10");
    c("p2_speed_other_rot", "A", ROT, "thisComp.layer(\"B\").rotation.speedAtTime(time)");
    c("p2_vel_other_opa", "A", OPA, "thisComp.layer(\"B\").opacity.velocityAtTime(time) / 10");
    c("p2_vel_other_pos", "A", POS, "thisComp.layer(\"B\").position.velocityAtTime(time)");
    c("p2_speed_other_pos", "A", OPA, "thisComp.layer(\"B\").position.speedAtTime(time) / 100");
    c("p2_vel_other_scale", "C", SCL, "thisComp.layer(\"B\").scale.velocityAtTime(time)");
    c("p2_speed_other_scale", "C", SCL, "thisComp.layer(\"B\").scale.speedAtTime(time)");
    c("p2_speed_other_scale_1", "A", OPA, "thisComp.layer(\"B\").scale.speedAtTime(time)");
    c("p2_val_eased_1d", "A", OPA, "thisComp.layer(\"B\").effect(2)(1).value");
    c("p2_val_eased_1d_tick", "A", OPA, "thisComp.layer(\"B\").effect(2)(1).valueAtTime(time + 7 / 24576)");
    c("p2_vel_eased_1d", "A", ROT, "thisComp.layer(\"B\").effect(2)(1).velocityAtTime(time)");
    c("p2_val_eased_pos", "A", POS, "thisComp.layer(\"E\").position");
    c("p2_vel_eased_pos", "A", POS, "thisComp.layer(\"E\").position.velocityAtTime(time)");
    c("p2_speed_eased_pos", "A", OPA, "thisComp.layer(\"E\").position.speedAtTime(time) / 100");
    c("p2_vel_expr_rot", "A", ROT, "thisComp.layer(\"E\").rotation.velocityAtTime(time)");
    c("p2_val_expr_rot", "A", ROT, "thisComp.layer(\"E\").rotation.valueAtTime(time + 0.5)");
    c("p2_vel_static", "A", OPA, "thisComp.layer(\"C\").opacity.velocityAtTime(time) + 7");
    c("p2_cont_other_pos", "A", POS, "thisComp.layer(\"B\").position.loopOut(\"continue\")");
    c("p2_cont_other_rot", "A", ROT, "thisComp.layer(\"B\").rotation.loopOut(\"continue\")");
    c("p2_pos_tick_before_last", "A", POS, "thisComp.layer(\"B\").position.valueAtTime(1 - 1 / 24576)");
    c("p2_pos_2ticks_before_last", "A", POS, "thisComp.layer(\"B\").position.valueAtTime(1 - 2 / 24576)");
    c("p2_pos_tick_after_first", "A", POS, "thisComp.layer(\"B\").position.valueAtTime(0.25 + 1 / 24576)");
    c("p2_pos_tick_before_mid", "A", POS, "thisComp.layer(\"B\").position.valueAtTime(0.75 - 1 / 24576)");
    c("p2_pos_tick_after_mid", "A", POS, "thisComp.layer(\"B\").position.valueAtTime(0.75 + 1 / 24576)");
    c("p2_ds_value", "A", DSO, "value");
    c("p2_ds_value_x2", "A", DSO, "value * 2");
    c("p2_ds_read", "A", OPA, "effect(\"Drop Shadow\")(\"Opacity\").value");
    c("p2_ds_read_vel", "A", OPA, "effect(\"Drop Shadow\")(\"Opacity\").velocityAtTime(time) + 3");
    c("p2_ds_over", "A", DSO, "seedRandom(1, true); random(200)");
    c("p2_ds_under", "A", DSO, "-5");
    c("p2_ds_exact", "A", DSO, "37.5");
    var cols = [[0.2, 0.4, 0.6, 1], [0.9, 0.1, 0.5, 1], [0.5, 0.5, 0.5, 1], [0, 0, 1, 1], [1, 1, 0, 0.5], [0.123, 0.456, 0.789, 1], [1, 0.5, 0, 1]];
    for (var ci = 0; ci < cols.length; ci++) {
        c("p2_rgb_to_hsl_" + ci, "C", POS, "var h = rgbToHsl([" + cols[ci].join(",") + "]); [h[0] * 1000, h[1] * 1000, h[2] * 1000]");
    }
    var hsls = [[0, 0.5, 0.5, 1], [0.75, 1, 0.25, 1], [0.5, 0.3, 0.8, 1], [0.95, 0.6, 0.6, 1], [0.3, 0.8, 0.4, 1], [0.1, 0, 0.3, 1], [0.6667, 0.5, 0.5, 1]];
    for (var hi2 = 0; hi2 < hsls.length; hi2++) {
        c("p2_hsl_to_rgb_" + hi2, "C", POS, "var r = hslToRgb([" + hsls[hi2].join(",") + "]); [r[0] * 1000, r[1] * 1000, r[2] * 1000]");
    }
    c("p2_rgb_to_hsl_alpha", "A", OPA, "rgbToHsl([0.2, 0.4, 0.6, 0.37])[3] * 100");
    c("p2_hsl_to_rgb_alpha", "A", OPA, "hslToRgb([0.2, 0.4, 0.6, 0.37])[3] * 100");
    c("p2_to_comp_3d_z", "C", POS, "toComp([10, 20, 30])");
    c("p2_to_comp_3d_t", "C", POS, "toComp([0, 0, 0], 0.5)");
    c("p2_from_comp_3d", "C", POS, "fromComp([500, 300])");
    c("p2_to_world_3d", "C", POS, "toWorld([10, 20, 30])");
    c("p2_to_comp_vec_3d", "C", POS, "toCompVec([1, 0, 0])");

    // Third batch.
    var ORI = T.concat(["ADBE Orientation"]);
    var TXT = ["ADBE Text Properties", "ADBE Text Document"];
    var SLD2 = ["ADBE Effect Parade", 2, "ADBE Slider Control-0001"];
    function many(prefix, layer, path, exprs) {
        for (var i = 0; i < exprs.length; i++) c(prefix + "_" + i, layer, path, exprs[i]);
    }
    // 3-D conversions: comp N has a camera, comp M has none, comp W has
    // non-square pixels.
    var conv3 = [
        "toComp([0, 0, 0])", "toComp([10, 20, 30])", "fromComp([400, 250])", "fromComp([400, 250, 100])",
        "toWorld([10, 20, 30])", "fromWorld([300, 200, 100])",
        "toCompVec([1, 0, 0])", "toCompVec([0, 1, 0])", "toCompVec([0, 0, 1])",
        "fromCompVec([1, 0, 0])", "fromCompVec([0, 0, 1])",
        "toWorldVec([1, 0, 0])", "toWorldVec([0, 0, 1])",
        "fromWorldVec([1, 0, 0])", "fromWorldVec([0, 1, 1])"
    ];
    many("p3_conv_P", "P", POS, conv3);
    many("p3_conv_Q", "Q", POS, conv3);
    many("p3_conv_C", "C", POS, conv3);
    many("p3_conv_WA", "WA", POS, conv3);
    var conv2 = [
        "toComp([10, 20])", "fromComp([400, 250])", "toCompVec([1, 0])", "toCompVec([0, 1])",
        "fromCompVec([1, 0])", "fromCompVec([0, 1])", "toWorld([10, 20])", "fromWorld([400, 250])",
        "toWorldVec([1, 0])", "fromWorldVec([1, 0])"
    ];
    many("p3_conv_R", "R", POS, conv2);
    many("p3_conv_D", "D", POS, conv2);
    many("p3_conv_WB", "WB", POS, conv2);
    many("p3_convlen_R", "R", OPA, [
        "toComp([10, 20]).length", "fromComp([400, 250]).length", "toCompVec([1, 0]).length",
        "fromCompVec([1, 0]).length", "toWorld([10, 20]).length", "fromWorld([400, 250]).length",
        "toWorldVec([1, 0]).length", "fromWorldVec([1, 0]).length", "toWorld([10, 20])[2]",
        "toWorldVec([1, 0, 0])[2] * 100"
    ]);
    many("p3_convlen_P", "P", OPA, [
        "toComp([0, 0, 0]).length", "fromComp([400, 250]).length", "toCompVec([1, 0, 0]).length",
        "toComp([0, 0]).length", "toWorld([0, 0]).length"
    ]);
    many("p3_cam", "R", POS, [
        "thisComp.layer(\"CAM\").toWorld([0, 0, 0])", "thisComp.layer(\"CAM\").position",
        "thisComp.layer(\"CAM\").toComp([0, 0, 0])", "thisComp.layer(\"LGT\").toWorld([0, 0, 0])",
        "thisComp.layer(\"CAM\").pointOfInterest", "thisComp.layer(\"P\").toComp([0, 0, 0])"
    ]);
    many("p3_cam1", "R", OPA, [
        "thisComp.layer(\"CAM\").cameraOption.zoom / 100", "thisComp.layer(\"CAM\").zoom / 100",
        "thisComp.activeCamera.index", "thisComp.layer(\"LGT\").lightOption.intensity",
        "thisComp.layer(\"LGT\").intensity", "thisComp.layer(\"CAM\").width / 100",
        "thisComp.layer(\"CAM\").hasVideo ? 1 : 0", "thisComp.layer(\"P\").hasVideo ? 1 : 0"
    ]);
    many("p3_lookat", "P", ORI, [
        "lookAt([0, 0, 0], [100, 50, 200])", "lookAt(position, [500, 250, 0])",
        "lookAt([0, 0, 0], [0, 0, 100])", "lookAt([10, 20, 30], [10, 80, 30])",
        "lookAt([0, 0, 0], [-100, -50, -200])"
    ]);
    // Layer time: stretch, start offset, negative stretch, time remap.
    many("p3_time_R", "R", ROT, [
        "thisComp.layer(\"S\").rotation", "thisComp.layer(\"S\").rotation.valueAtTime(time * 0.7)",
        "thisComp.layer(\"S\").rotation.velocityAtTime(time)", "thisComp.layer(\"S\").inPoint * 10",
        "thisComp.layer(\"S\").outPoint * 10", "thisComp.layer(\"S\").startTime * 10",
        "thisComp.layer(\"S\").rotation.key(2).time * 10", "thisComp.layer(\"S\").rotation.nearestKey(time).index",
        "thisComp.layer(\"S2\").rotation", "thisComp.layer(\"S2\").rotation.key(1).time * 10",
        "thisComp.layer(\"S2\").inPoint * 10", "thisComp.layer(\"S2\").outPoint * 10",
        "thisComp.layer(\"S2\").startTime * 10", "thisComp.layer(\"S2\").rotation.velocityAtTime(time)",
        "thisComp.layer(\"PRE\").timeRemap * 10", "thisComp.layer(\"PRE\").timeRemap.velocityAtTime(time) * 10",
        "thisComp.layer(\"S\").sourceTime(time) * 10", "thisComp.layer(\"PRE\").sourceTime(time) * 10",
        "thisComp.layer(\"S2\").sourceTime(time) * 10", "thisComp.layer(\"R\").sourceTime(time) * 10"
    ]);
    many("p3_time_S", "S", ROT, [
        "time * 10", "value", "valueAtTime(time)", "key(1).time * 10", "loopOut()", "loopOut(\"continue\")",
        "wiggle(1, 10)", "velocityAtTime(time)", "seedRandom(2); random(100)", "smooth(0.3, 5)",
        "inPoint * 10", "sourceTime(time) * 10", "timeToFrames(time)", "thisComp.frameDuration * 1000"
    ]);
    many("p3_time_S2", "S2", ROT, ["time * 10", "value", "key(1).time * 10", "loopOut()", "wiggle(1, 10)"]);
    // Other comps, layer navigation.
    many("p3_nav", "R", POS, [
        "comp(\"M\").layer(\"B\").position", "comp(\"M\").layer(\"B\").position.valueAtTime(time / 2)",
        "comp(\"M\").layer(\"B\").toComp([0, 0])", "thisComp.layer(\"PRE\").source.layer(\"B\").position",
        "comp(\"M\").layer(\"E\").position.velocityAtTime(time)"
    ]);
    many("p3_nav1", "R", OPA, [
        "comp(\"M\").numLayers", "thisComp.layer(\"PRE\").source.numLayers", "thisComp.layer(\"PRE\").source.width / 100",
        "thisComp.layer(\"PRE\").source.duration * 10", "thisComp.layer(\"PRE\").width / 100",
        "thisComp.layer(\"PRE\").source.frameDuration * 1000", "comp(\"M\").layer(\"B\").opacity",
        "thisComp.layer(thisLayer, 1).index", "thisComp.layer(thisLayer, -1).index", "thisComp.layer(\"P\", 1).index",
        "thisComp.layer(index + 1).index", "thisComp.layer(\"Q\").parent.index", "thisComp.layer(\"Q\").hasParent ? 1 : 0",
        "thisComp.layer(\"R\").hasParent ? 1 : 0", "thisComp.layer(\"S\").active ? 1 : 0",
        "thisComp.layer(\"PRE\").source.pixelAspect * 10", "comp(\"W\").pixelAspect * 10",
        "thisComp.duration * 10", "thisComp.displayStartTime + 5", "thisComp.numLayers",
        "comp(\"M\").layer(\"E\").rotation", "comp(\"M\").layer(\"B\").effect(2)(1)"
    ]);
    // Keys and property navigation (comp M).
    many("p3_key", "A", OPA, [
        "thisComp.layer(\"B\").position.key(2).value[0] / 10", "thisComp.layer(\"B\").position.key(2).time * 10",
        "thisComp.layer(\"B\").position.key(2)[1] / 10", "thisComp.layer(\"B\").position.nearestKey(0.5).index",
        "thisComp.layer(\"B\").position.nearestKey(0.875).index", "thisComp.layer(\"B\").rotation.key(3).value",
        "thisComp.layer(\"B\").rotation.key(2).index", "thisComp.layer(\"B\").opacity.key(1).value",
        "thisComp.layer(\"B\").effect(2)(1).key(2).value", "thisComp.layer(\"B\").scale.key(2).value[1] / 10",
        "thisComp.layer(\"B\").position.numKeys", "thisComp.layer(\"C\").position.numKeys",
        "thisProperty.propertyIndex", "thisProperty.propertyGroup(1).numProperties",
        "thisProperty.propertyGroup(1).name.length", "thisProperty.propertyGroup(2).name.length",
        "thisProperty.name.length", "propertyGroup(1).propertyIndex", "thisLayer.effect(1).name.length",
        "thisLayer.effect(1).propertyIndex", "thisLayer.effect(1)(1).propertyGroup(1).name.length",
        "thisLayer.effect(2).numProperties", "thisLayer.transform.numProperties", "thisLayer.mask(1).name.length",
        "thisLayer.mask(1).maskOpacity", "thisLayer.mask(\"Mask 1\").maskFeather[0]",
        "thisLayer.effect(\"Gaussian Blur\")(1)", "thisLayer.transform.opacity.name.length",
        "thisLayer(\"ADBE Transform Group\")(\"ADBE Opacity\").value", "thisLayer(2).name.length"
    ]);
    // Markers.
    many("p3_marker", "R", OPA, [
        "marker.numKeys", "marker.key(1).time * 100", "marker.key(1).comment.length", "marker.key(1).duration * 100",
        "marker.nearestKey(time).index", "marker.key(\"b\").time * 10", "marker.key(2).index",
        "thisComp.marker.numKeys", "thisComp.marker.key(1).time * 100", "thisComp.marker.nearestKey(time).index",
        "thisComp.marker.key(\"c2\").time * 10", "thisComp.layer(\"S\").marker.numKeys",
        "marker.nearestKey(time).time * 10", "marker.key(1).chapter.length", "marker.key(2).duration + 3"
    ]);
    // Strings, through a text layer's Source Text.
    many("p3_str", "T", TXT, [
        "\"abc\"", "time.toFixed(2)", "value", "text.sourceText", "value + \"!\"", "value.length + \"\"",
        "timeToTimecode()", "timeToTimecode(time)", "timeToTimecode(1.5, 30)", "timeToTimecode(time + 0.01, 25, true)",
        "timeToTimecode(-0.5)", "timeToTimecode(3725.5, 24)",
        "timeToFeetAndFrames()", "timeToFeetAndFrames(time, 24, 16)", "timeToFeetAndFrames(1.5, 24, 40, true)",
        "timeToNTSCTimecode()", "timeToNTSCTimecode(time, true)", "timeToNTSCTimecode(61.5, false, true)",
        "timeToCurrentFormat()", "timeToCurrentFormat(time, 30)", "timeToCurrentFormat(1.5, 24, true)",
        "timeToFrames() + \"\"", "timeToFrames(time, 30) + \"\"", "timeToFrames(1.99, 25, true) + \"\"",
        "framesToTime(10) + \"\"", "thisComp.name", "thisLayer.name", "\"\" + [1, 2]",
        "(0.1 + 0.2).toString()", "String(1e21)", "(1 / 3).toFixed(4)", "Math.round(2.5) + \",\" + Math.round(-2.5)",
        "[1, 2, 3].join(\"-\")", "\"a,b\".split(\",\").length + \"\"", "typeof thisLayer", "typeof value",
        "typeof time", "1 / 0 + \"\"", "thisComp.layer(\"R\").marker.key(1).comment", "(123.456).toFixed(1)",
        "(0.000001234).toString()", "(1e-7).toString()", "(255).toString(16)", "\"x\".charCodeAt(0) + \"\"",
        "String(true) + null + undefined", "[1, [2, 3]].toString()", "parseInt(\"42px\") + parseFloat(\"1.5e1\") + \"\"",
        "text.sourceText.style.fontSize + \"\"", "text.sourceText.style.font.length + \"\"",
        "thisComp.layer(\"R\").name + thisComp.layer(\"R\").index", "\"t=\" + time", "\"v=\" + thisComp.layer(\"R\").opacity",
        "\"p=\" + thisComp.layer(\"R\").position", "JSON.stringify([1, \"a\", null])", "\"abc\".toUpperCase().substr(1)",
        "\"a-b\".replace(\"-\", \"+\")", "Number(\"12.5\") * 2 + \"\"", "isNaN(\"x\") + \"\"", "(-0).toString()",
        "(1234.5678).toPrecision(6)", "5", "[1, 2]", "true", "null", "thisComp", "thisLayer"
    ]);
    many("p3_text1", "R", OPA, [
        "thisComp.layer(\"T\").text.sourceText.length", "thisComp.layer(\"T\").text.sourceText.value.length",
        "thisComp.layer(\"T\").sourceRectAtTime().width", "thisComp.layer(\"T\").sourceRectAtTime().height",
        "thisComp.layer(\"T\").sourceRectAtTime().left", "thisComp.layer(\"T\").sourceRectAtTime().top",
        "thisComp.layer(\"T\").text.sourceText.charCodeAt(0)"
    ]);
    // Errors: the message AE reports is recorded with each case.
    many("p3_err", "R", OPA, [
        "foo", "thisComp.layer(\"nope\")", "thisComp.layer(99)", "effect(\"nope\")", "1 +", "[1, 2]", "value.foo.bar",
        "null.x", "throw \"boom\"", "throw new Error(\"boom\")", "undefinedFn()", "thisLayer.mask(1)", "key(5)",
        "wiggle()", "linear(1)", "\"abc\"", "NaN", "1 / 0", "undefined", "comp(\"nope\")", "time.foo()", "",
        "thisComp.layer(0)", "valueAtTime()", "thisComp.layer(\"T\").text.sourceText", "marker.key(9)",
        "marker.key(\"zz\")", "position", "var x = 5;", "{}", "x = 3; x * 2", "nearestKey(time).index",
        "thisProperty", "thisLayer", "function f() { return 7; } f()", "if (time > 1) 50"
    ]);
    // Loops over eased keys and a curved path.
    many("p3_loop_E", "E", POS, [
        "loopOut(\"continue\")", "loopIn(\"continue\")", "loopOut(\"cycle\", 1)", "loopOut(\"offset\", 1)",
        "loopIn(\"pingpong\", 1)", "loopOutDuration(\"offset\", 0.4)", "loopInDuration(\"continue\", 0.3)",
        "loopOutDuration(\"continue\", 0.3)", "loopIn(\"offset\")", "loopOut(\"pingpong\")"
    ]);
    many("p3_loop_Eo", "A", POS, [
        "thisComp.layer(\"E\").position.loopOut(\"continue\")", "thisComp.layer(\"E\").position.loopIn(\"continue\")",
        "thisComp.layer(\"E\").position.loopOut(\"offset\", 1)", "thisComp.layer(\"B\").position.loopIn(\"continue\")"
    ]);
    many("p3_loop_sl", "B", SLD2, [
        "loopOut(\"continue\")", "loopIn(\"continue\")", "loopOut(\"cycle\", 1)", "loopIn(\"offset\", 1)",
        "loopOut(\"pingpong\", 1)", "loopOutDuration(\"cycle\", 0.3)"
    ]);
    // Batch 3b.
    for (var zj = 0; zj < 6; zj++) {
        c("p3b_zoom_def_" + zj, "ZL" + zj, POS, "toComp([0, 0, 0])");
        c("p3b_zoom_cam_" + zj, "ZM" + zj, OPA, "thisComp.layer(\"CAM\").cameraOption.zoom / 100");
        c("p3b_zoom_camz_" + zj, "ZM" + zj, POS, "thisComp.layer(\"CAM\").position");
    }
    var timeExprs = ["time * 10", "value", "key(2).time * 10", "sourceTime(time) * 10", "wiggle(1, 10)",
        "seedRandom(2); random(100)", "loopOut()", "velocityAtTime(time)", "inPoint * 10", "startTime * 10"];
    many("p3b_time_S3", "S3", ROT, timeExprs);
    many("p3b_time_S4", "S4", ROT, timeExprs);
    many("p3b_time_o", "R", ROT, [
        "thisComp.layer(\"S3\").rotation", "thisComp.layer(\"S4\").rotation",
        "thisComp.layer(\"S3\").sourceTime(time) * 10", "thisComp.layer(\"S4\").sourceTime(time) * 10",
        "thisComp.layer(\"S3\").rotation.velocityAtTime(time)", "thisComp.layer(\"S4\").rotation.velocityAtTime(time)"
    ]);
    many("p3b_str", "T", TXT, [
        "\"s=\" + thisComp.layer(\"R\").scale", "\"a=\" + thisComp.layer(\"R\").anchorPoint",
        "\"v=\" + thisComp.layer(\"R\").position.velocity", "\"P=\" + thisComp.layer(\"P\").position",
        "\"S=\" + thisComp.layer(\"P\").scale", "thisComp.layer(\"R\").position.value.length + \"\"",
        "thisComp.layer(\"R\").scale.value.length + \"\"", "typeof thisComp", "typeof thisProperty",
        "typeof thisComp.layer(\"R\").position", "typeof thisComp.layer(\"R\").transform",
        "thisComp.layer(\"R\").position.value + \"\"", "thisProperty.name", "thisComp.layer(\"R\").toComp([0,0]) + \"\""
    ]);
    // Batch 3c: semantics the real-world corpus raised.
    var MSK = ["ADBE Mask Parade", 1, "ADBE Mask Shape"];
    shield("3c setup", function () {
        // Two properties whose expressions read each other, and one that
        // reads an expression-driven property and keeps computing.
        tf(S3).property("ADBE Opacity").expression = "thisComp.layer(\"S4\").opacity / 2";
        tf(S4).property("ADBE Opacity").expression = "thisComp.layer(\"S3\").opacity + 10";
        var m2 = B.property("ADBE Mask Parade").addProperty("ADBE Mask Atom");
        var sh2 = new Shape();
        sh2.vertices = [[0, 0], [50, 0], [50, 50]];
        sh2.closed = true;
        m2.property("ADBE Mask Shape").setValue(sh2);
    });
    many("p3c_num", "R", OPA, [
        "[5]", "0.01 + [0.5]", "[5, 6]", "[time * 10]", "if (time < 1) { 5 }; if (time >= 1) { 50 }",
        "if (time < 1) { 5 } if (time >= 1) { 50 }", "5; if (time >= 1) { 50 }", "5; if (false) { 50 }",
        "var a = 7; if (time > 9) { a = 1 }", "7; for (var i = 0; i < 0; i++) { 9 }", "7; var b = 3;",
        "7; function g() {}", "7; ;", "var comp = comp(\"M\").layer(\"B\"); comp.opacity",
        "var index = index + 10; index", "var thisComp = 5; thisComp", "time2 = time * 2; time2",
        "var value = 33; value", "thisComp.layer(\"S3\").opacity", "thisComp.layer(\"S4\").opacity",
        "thisComp.layer(\"E\").rotation + thisComp.layer(\"E\").rotation + index",
        "var r = thisComp.layer(\"E\").rotation; r.value + thisComp.layer(\"R\").index",
        "comp(\"M\").layer(\"A\").effect(1).compositingOption.effectOpacity",
        "comp(\"M\").layer(\"A\").effect(1)(\"Compositing Options\")(\"Effect Opacity\")",
        "\"e203_s030\".match(/e(\\d{3})/)[1] / 10", "\"abc\".replace(/b/g, \"X\").length", "/a/.test(\"cat\") ? 1 : 0",
        "\"a1b22\".split(/\\d+/).length", "\"x-y\".search(/-/)", "new RegExp(\"c(.)t\").exec(\"cat\")[1].charCodeAt(0)",
        "loopOutDuration(type = \"cycle\")", "comp(\"M\").layer(\"A\").mask(1).maskPath.points().length",
        "comp(\"M\").layer(\"A\").mask(1).maskPath.points()[1][0]", "comp(\"M\").layer(\"A\").mask(1).maskPath.isClosed() ? 1 : 0",
        "transform.opacityy", "thisComp.layer(\"R\").transform.position", "thisComp.layer(\"P\").transform.position"
    ]);
    many("p3c_str", "T", TXT, [
        "if (time < 1) { \"Preview \" }; if (time >= 1) { time * 24 }", "\"e203_s030_p490\".match(/(e\\d{3}_s\\d{3})/)[1]",
        "\"a,b;c\".split(/[,;]/).join(\"|\")", "\"Hello\".replace(/l/g, \"L\")", "\"x\" + /ab+c/i",
        "String(\"aXbxc\".match(/x/gi))"
    ]);
    many("p3c_mask", "A", MSK, [
        "thisComp.layer(\"B\").mask(1).maskPath", "value", "thisComp.layer(\"B\").mask(\"Mask 1\").maskPath",
        "createPath([[0,0],[20,0],[20,20]], [], [], true)", "5"
    ]);
    many("p3_loop_slo", "A", OPA, [
        "thisComp.layer(\"B\").effect(2)(1).loopOut(\"continue\")", "thisComp.layer(\"B\").effect(2)(1).loopIn(\"continue\")"
    ]);

    // Random family: layer / property dependence
    var seedProps = [["A", OPA], ["A", ROT], ["A", POS], ["A", SCL], ["A", ANC], ["B", OPA], ["B", POS], ["C", OPA], ["D", OPA], ["B", SLD]];
    var seedExprs = [
        ["random", "random()"],
        ["random_1", "random(10)"],
        ["random_2", "random(5, 10)"],
        ["seed3_random", "seedRandom(3); random()"],
        ["seed3t_random", "seedRandom(3, true); random()"],
        ["gauss", "gaussRandom()"],
        ["wiggle", "wiggle(2, 50)"],
        ["noise_t", "noise(time) * 100"]
    ];
    for (var si = 0; si < seedProps.length; si++) {
        for (var ei = 0; ei < seedExprs.length; ei++) {
            c("r_" + seedExprs[ei][0] + "_" + seedProps[si][0] + "_" + seedProps[si][1][seedProps[si][1].length - 1].replace(/[^A-Za-z0-9]/g, ""),
              seedProps[si][0], seedProps[si][1], seedExprs[ei][1]);
        }
    }
    // Random family: argument forms
    c("r_seed0", "A", OPA, "seedRandom(0); random()");
    c("r_seed0t", "A", OPA, "seedRandom(0, true); random()");
    c("r_seed_neg", "A", OPA, "seedRandom(-1.5); random()");
    c("r_seed_frac", "A", OPA, "seedRandom(2.75, true); random()");
    c("r_seed_big", "A", OPA, "seedRandom(123456789, true); random()");
    c("r_seed_t_range", "A", OPA, "seedRandom(12345, true); random(10, 20)");
    c("r_seed_t_arr", "A", POS, "seedRandom(1, true); random([1, 2], [3, 4])");
    c("r_seed_t_arr1", "A", POS, "seedRandom(1, true); random([10, 20])");
    c("r_seed_t_arr_mixed", "A", POS, "seedRandom(1, true); random(5, [10, 20])");
    c("r_seed_t_arr_short", "A", SCL, "seedRandom(1, true); random([1, 2], [3, 4, 5])");
    c("r_seed_t_seq3", "A", SCL, "seedRandom(1, true); [random(), random(), random()]");
    c("r_seed_t_seq2_x100", "A", POS, "seedRandom(1, true); var a = random(); var b = random(); [a * 100, b * 100]");
    c("r_seed_t_seq", "A", OPA, "seedRandom(1, true); random(); random(); random() * 100");
    c("r_seed_gauss", "A", OPA, "seedRandom(1, true); gaussRandom() * 100");
    c("r_seed_gauss_range", "A", OPA, "seedRandom(1, true); gaussRandom(5, 10)");
    c("r_seed_gauss_arr", "A", POS, "seedRandom(1, true); gaussRandom([0, 0], [10, 20])");
    c("r_seed_gauss_seq", "A", SCL, "seedRandom(1, true); [gaussRandom(), gaussRandom(), gaussRandom()]");
    c("r_seed_mix", "A", POS, "seedRandom(1, true); [random() * 100, gaussRandom() * 100]");
    c("r_seed_mix2", "A", POS, "seedRandom(1, true); [gaussRandom() * 100, random() * 100]");
    c("r_seed_reseed", "A", POS, "seedRandom(1, true); var a = random(); seedRandom(2, true); [a * 100, random() * 100]");
    c("r_seed_timeful_t", "A", OPA, "seedRandom(5, false); random()");
    c("r_seed_only_t", "A", OPA, "seedRandom(5); random()");
    c("r_random_time", "A", OPA, "random() + time * 0");
    c("r_posterize_random", "A", OPA, "posterizeTime(4); random()");
    c("r_posterize_seed_random", "A", OPA, "posterizeTime(4); seedRandom(2); random()");
    c("r_posterize_wiggle", "A", OPA, "posterizeTime(4); wiggle(3, 20)");
    c("r_random_in_fn", "A", OPA, "function f() { return random(); } seedRandom(9, true); f()");

    // Noise argument forms
    c("n_noise_0", "A", OPA, "noise(0) * 100");
    c("n_noise_1", "A", OPA, "noise(1) * 100");
    c("n_noise_t10", "A", OPA, "noise(time * 10) * 100");
    c("n_noise_neg", "A", OPA, "noise(-time * 3) * 100");
    c("n_noise_arr1", "A", OPA, "noise([time * 2]) * 100");
    c("n_noise_arr2", "A", OPA, "noise([time * 2, 0.5]) * 100");
    c("n_noise_arr3", "A", OPA, "noise([time * 2, time, 1]) * 100");
    c("n_noise_arr4", "A", OPA, "noise([1, 2, 3, 4]) * 100");
    c("n_noise_big", "A", OPA, "noise(time * 1000) * 100");

    // Wiggle argument forms
    c("w_wiggle_t", "A", OPA, "wiggle(3, 10, 1, 0.5, time)");
    c("w_wiggle_oct2", "A", OPA, "wiggle(3, 10, 2)");
    c("w_wiggle_oct3_mult", "A", OPA, "wiggle(3, 10, 3, 0.7)");
    c("w_wiggle_oct_frac", "A", OPA, "wiggle(3, 10, 2.5)");
    c("w_wiggle_oct_15", "A", OPA, "wiggle(3, 10, 15)");
    c("w_wiggle_oct0", "A", OPA, "wiggle(3, 10, 0)");
    c("w_wiggle_fixed_t", "A", OPA, "wiggle(0.5, 100, 1, 0.5, 0.75)");
    c("w_wiggle_tshift", "A", OPA, "wiggle(3, 10, 1, 0.5, time + 0.5)");
    c("w_wiggle_freq0", "A", OPA, "wiggle(0, 10)");
    c("w_wiggle_neg_amp", "A", OPA, "wiggle(2, -10)");
    c("w_wiggle_pos", "A", POS, "wiggle(2, 50, 2, 0.5)");
    c("w_wiggle_scale", "A", SCL, "wiggle(2, 10)");
    c("w_wiggle_seed7", "A", POS, "seedRandom(7); wiggle(2, 50)");
    c("w_wiggle_seed7t", "A", POS, "seedRandom(7, true); wiggle(2, 50)");
    c("w_wiggle_seed_frac", "A", OPA, "seedRandom(2.5); wiggle(2, 50)");
    c("w_wiggle_twice", "A", POS, "wiggle(2, 50) + wiggle(2, 50) - value");
    c("w_wiggle_thisprop", "A", OPA, "thisProperty.wiggle(2, 50)");
    c("w_wiggle_other", "A", OPA, "thisComp.layer(\"B\").transform.opacity.wiggle(2, 50)");
    c("w_wiggle_other_pos", "A", POS, "thisComp.layer(\"B\").transform.position.wiggle(2, 50)");
    c("w_wiggle_index_dep", "A", OPA, "wiggle(2, 50, 1, 0.5, 0.5)");
    c("w_wiggle_index_dep_b", "B", OPA, "wiggle(2, 50, 1, 0.5, 0.5)");
    c("w_wiggle_index_dep_c", "C", OPA, "wiggle(2, 50, 1, 0.5, 0.5)");

    // Control flow / syntax
    c("s_if", "A", OPA, "if (time > 1) 100; else 0;");
    c("s_if_braces", "A", OPA, "if (time > 1) { 100 } else { 0 }");
    c("s_ternary", "A", OPA, "(time > 1) ? 100 : 0");
    c("s_var", "A", OPA, "var x = 10; x * time");
    c("s_var_last", "A", OPA, "var x = 10");
    c("s_function", "A", OPA, "function f(a) { return a * 2; } f(time)");
    c("s_for", "A", OPA, "var s = 0; for (var i = 0; i < 10; i++) s += i; s");
    c("s_while", "A", OPA, "var n = 0; while (n < 5) n++; n * 10");
    c("s_const", "A", OPA, "const a = 5; a");
    c("s_let", "A", OPA, "let b = 2; b * time");
    c("s_arrow", "A", OPA, "var f = x => x * 2; f(time)");
    c("s_map", "A", POS, "[time, time * 2].map(function (x) { return x + 1; })");
    c("s_template", "A", OPA, "`${time}`");
    c("s_math_round", "A", OPA, "Math.round(time * 10)");
    c("s_math_floor_neg", "A", OPA, "Math.floor(-time * 10)");
    c("s_mod", "A", OPA, "(time * 10) % 3");
    c("s_bitor", "A", OPA, "(time * 10) | 0");
    c("s_pow", "A", OPA, "Math.pow(time, 2)");
    c("s_exp", "A", OPA, "Math.exp(time)");
    c("s_atan2", "A", OPA, "Math.atan2(time, 1)");
    c("s_comment", "A", OPA, "// comment\n42 /* block */");
    c("s_semicolons", "A", OPA, ";;; 7 ;;;");
    c("s_empty", "A", OPA, "");
    c("s_value_then", "A", OPA, "value; 42");
    c("s_this_comp_name", "A", OPA, "thisComp.name.length");
    c("s_object_literal", "A", OPA, "var o = {a: 3}; o.a");
    c("s_array_length", "A", OPA, "[1, 2, 3].length");
    c("s_typeof", "A", OPA, "typeof value === \"number\" ? 1 : 0");
    c("s_typeof_pos", "A", OPA, "typeof thisComp.layer(\"B\").transform.position");
    c("s_value_is_array", "A", POS, "value instanceof Array ? [1, 1] : [0, 0]");
    c("s_pos_length", "A", OPA, "thisComp.layer(\"B\").transform.position.length");
    c("s_pos_numkeys", "A", OPA, "thisComp.layer(\"B\").transform.position.numKeys");

    // Error behaviour
    c("e_undefined_ref", "A", OPA, "foo");
    c("e_wiggle_noargs", "A", OPA, "wiggle()");
    c("e_member_of_number", "A", OPA, "value.x");
    c("e_div_zero", "A", OPA, "1 / 0");
    c("e_neg_div_zero", "A", OPA, "-1 / 0");
    c("e_nan", "A", OPA, "0 / 0");
    c("e_throw", "A", OPA, "throw new Error(\"boom\")");
    c("e_syntax", "A", OPA, "time +");
    c("e_no_layer", "A", OPA, "thisComp.layer(\"nope\").transform.opacity");
    c("e_no_effect", "A", OPA, "effect(\"nope\")(1)");
    c("e_random_4args", "A", OPA, "random(1, 2, 3, 4)");
    c("e_noise_2args", "A", OPA, "noise(1, 2)");

    // Batch 2: array arithmetic rules
    c("v2_arr3_plus_arr2", "A", SCL, "[1, 2, 3] + [10, 20]");
    c("v2_arr2_plus_arr3", "A", SCL, "[10, 20] + [1, 2, 3]");
    c("v2_num_plus_arr", "A", POS, "5 + [1, 2]");
    c("v2_arr_minus_num", "A", POS, "[1, 2] - 5");
    c("v2_num_minus_arr", "A", POS, "5 - [1, 2]");
    c("v2_arr_div_arr", "A", POS, "[4, 6] / [2, 3]");
    c("v2_arr_div_arr1", "A", POS, "[4, 6] / [2]");
    c("v2_arr_times_arr1", "A", POS, "[1, 2] * [3]");
    c("v2_arr1_times_arr", "A", POS, "[3] * [1, 2]");
    c("v2_num_div_arr", "A", POS, "12 / [2, 3]");
    c("v2_arr_plus_str", "A", POS, "[1, 2] + \"a\"");
    c("v2_arr_plus_bool", "A", POS, "[1, 2] + true");
    c("v2_value_plus_num", "A", POS, "value + 1");
    c("v2_value_times_num", "A", POS, "value * 2");
    c("v2_num_times_value", "A", POS, "2 * value");
    c("v2_value_div_num", "A", POS, "value / 2");
    c("v2_neg_value", "A", POS, "-value");
    c("v2_arr_plus_empty", "A", POS, "[1, 2] + []");
    c("v2_empty_plus_arr", "A", POS, "[] + [1, 2]");
    c("v2_arr_eq", "A", OPA, "([1, 2] == [1, 2]) ? 1 : 0");
    c("v2_arr3_times_num", "A", SCL, "[1, 2, 3] * 2");
    c("v2_arr_mod", "A", POS, "[5, 7] % 3");
    c("v2_arr_plus_arr_3d", "A", SCL, "[1, 2, 3] + [10, 20, 30]");
    c("v2_scale_value", "A", SCL, "value");
    c("v2_scale_value_at", "A", SCL, "valueAtTime(time)");
    c("v2_other_pos_at_idx", "A", OPA, "thisComp.layer(\"B\").transform.position.valueAtTime(0.5)[1]");
    c("v2_compound_assign", "A", POS, "var v = [1, 2]; v += [10, 20]; v");
    c("v2_elem_assign", "A", POS, "var v = value; v[0] += 10; v");
    c("v2_unary_plus_arr", "A", POS, "+[1, 2]");
    c("v2_arr_in_cond", "A", OPA, "[1, 2] ? 1 : 0");
    c("v2_dot_mismatch", "A", OPA, "dot([1, 2, 3], [4, 5])");
    c("v2_length_3d", "A", OPA, "length([1, 2, 2])");
    c("v2_length_pt", "A", OPA, "length([0, 0], [3, 4, 12])");
    c("v2_clamp_scalar_arr", "A", POS, "clamp([5, 50], 10, 40)");
    c("v2_normalize_3d", "A", SCL, "normalize([1, 2, 2]) * 100");
    c("v2_add_mismatch", "A", SCL, "add([1, 2], [10, 20, 30])");
    c("v2_mul_arr_arr", "A", POS, "mul([1, 2], [3, 4])");
    c("v2_div_num_arr", "A", POS, "div(12, [2, 3])");
    c("v2_sub_num_arr", "A", POS, "sub(5, [1, 2])");
    c("v2_str_concat_arr", "A", OPA, "(\"\" + [1, 2]).length");
    c("v2_pos_plus_pos", "A", POS, "thisComp.layer(\"B\").transform.position + thisComp.layer(\"C\").transform.position");
    c("v2_wiggle_plus_arr", "A", POS, "wiggle(2, 50) + [10, 10]");
    c("v2_wiggle_sum", "A", OPA, "var w = thisComp.layer(\"B\").transform.position.wiggle(2, 50); w[0] + w[1]");
    c("v2_wiggle_3d", "C", POS, "wiggle(2, 50)");
    c("v2_wiggle_3d_scale", "C", SCL, "wiggle(2, 50)");
    c("v2_wiggle_time_arg_snap", "A", OPA, "wiggle(3, 10, 1, 0.5, 0.1234) + 0");
    c("v2_wiggle_neg_t", "A", OPA, "wiggle(3, 10, 1, 0.5, -0.3) + 0");
    c("v2_random_neg_t", "A", OPA, "random() + 0");
    // Batch 2: timeToFrames rounding
    c("t2_ttf_0417", "A", OPA, "timeToFrames(0.0417)");
    c("t2_ttf_0416", "A", OPA, "timeToFrames(0.0416)");
    c("t2_ttf_half_down", "A", OPA, "timeToFrames(0.5208333)");
    c("t2_ttf_half_up", "A", OPA, "timeToFrames(0.52084)");
    c("t2_ttf_neg", "A", OPA, "timeToFrames(-0.1)");
    c("t2_ttf_tiny", "A", OPA, "timeToFrames(0.0001)");
    c("t2_ttf_fps30_frac", "A", OPA, "timeToFrames(0.0334, 30)");
    c("t2_ttf_3args", "A", OPA, "timeToFrames(1.0, 24, true)");
    c("t2_ftt_frac", "A", OPA, "framesToTime(2.5)");
    c("t2_ftt_neg", "A", OPA, "framesToTime(-3)");
    c("t2_time_mod", "A", OPA, "(time * 1000000) % 1000");
    c("t2_posterize_frac", "A", OPA, "posterizeTime(2.5); time * 100");
    c("t2_posterize_time_arg", "A", OPA, "posterizeTime(4); wiggle(3, 10, 1, 0.5, time) + 0");
    // Batch 2: stream ids of other property kinds (seeded random, timeless)
    var GB1 = ["ADBE Effect Parade", "ADBE Gaussian Blur 2", "ADBE Gaussian Blur 2-0001"];
    var PC1 = ["ADBE Effect Parade", "ADBE Point Control", "ADBE Point Control-0001"];
    var DS2 = ["ADBE Effect Parade", "ADBE Drop Shadow", "ADBE Drop Shadow-0002"];
    var DS4 = ["ADBE Effect Parade", "ADBE Drop Shadow", "ADBE Drop Shadow-0004"];
    var DS5 = ["ADBE Effect Parade", "ADBE Drop Shadow", "ADBE Drop Shadow-0005"];
    var MO = ["ADBE Mask Parade", "ADBE Mask Atom", "ADBE Mask Opacity"];
    var MF = ["ADBE Mask Parade", "ADBE Mask Atom", "ADBE Mask Feather"];
    var MX = ["ADBE Mask Parade", "ADBE Mask Atom", "ADBE Mask Offset"];
    c("id_gb_blur", "A", GB1, "seedRandom(3, true); random()");
    c("id_pc_point", "A", PC1, "seedRandom(3, true); [random(), random()]");
    c("id_ds_opacity", "A", DS2, "seedRandom(3, true); random()");
    c("id_ds_distance", "A", DS4, "seedRandom(3, true); random()");
    c("id_ds_softness", "A", DS5, "seedRandom(3, true); random()");
    c("id_mask_opacity", "A", MO, "seedRandom(3, true); random()");
    c("id_mask_feather", "A", MF, "seedRandom(3, true); [random(), random()]");
    c("id_mask_expansion", "A", MX, "seedRandom(3, true); random()");
    c("id_anchor", "A", ANC, "seedRandom(3, true); [random(), random()]");
    c("id_scale", "A", SCL, "seedRandom(3, true); [random(), random(), random()]");
    c("id_position", "A", POS, "seedRandom(3, true); [random(), random()]");
    c("id_rot_x", "C", T.concat(["ADBE Rotate X"]), "seedRandom(3, true); random()");
    c("id_rot_y", "C", T.concat(["ADBE Rotate Y"]), "seedRandom(3, true); random()");
    c("id_orient", "C", T.concat(["ADBE Orientation"]), "seedRandom(3, true); [random(), random(), random()]");
    c("id_pos_c", "C", POS, "seedRandom(3, true); [random(), random(), random()]");
    c("id_wiggle_gb", "A", GB1, "wiggle(2, 50, 1, 0.5, 0.5)");
    c("id_wiggle_ds", "A", DS4, "wiggle(2, 50, 1, 0.5, 0.5)");
    c("id_wiggle_mask", "A", MO, "wiggle(2, 50, 1, 0.5, 0.5)");
    c("id_wiggle_pc", "A", PC1, "wiggle(2, 50, 1, 0.5, 0.5)");

    // ---------------------------------------------------------------- batch 4
    // Loops in layer ticks (comp L), result coercion, property objects as
    // arguments and parameter-type rounding (comp X). Cases may carry their
    // own times.
    function c4(name, layer, path, expr, times) {
        cases.push({ name: name, layer: layer, path: path, expr: expr, times: times });
    }
    var LT = [];
    for (var li = 0; li < 60; li++) LT.push(li * 0.137 + 0.003);
    LT.push(12.3456);
    LT.push(23.71);
    LT.push(29.95);
    var compL = proj.items.addComp("L", 1920, 1080, 1, 30, 24);
    var LP = ["ADBE Effect Parade", "ADBE Point Control", "ADBE Point Control-0001"];
    var LS = ["ADBE Effect Parade", "ADBE Slider Control", "ADBE Slider Control-0001"];
    var LM = ["ADBE Mask Parade", 1, "ADBE Mask Shape"];
    function keyLoopLayer(name, setup) {
        var l = compL.layers.addSolid([0.5, 0.5, 0.5], name, 100, 100, 1);
        layers[name] = l; layerComp[name] = "L";
        setup(l);
        setKeys(tf(l).property("ADBE Rotate Z"), [1.0, 1.5, 2.2], [0, 90, 45]);
        var pos = tf(l).property("ADBE Position");
        setKeys(pos, [1.0, 1.7, 2.4], [[100, 500], [600, 300], [300, 900]]);
        pos.setSpatialTangentsAtKey(1, [0, 0, 0], [150, -80, 0]);
        pos.setSpatialTangentsAtKey(2, [-60, -120, 0], [60, 120, 0]);
        pos.setSpatialTangentsAtKey(3, [-200, 50, 0], [0, 0, 0]);
        pos.setTemporalEaseAtKey(2, [new KeyframeEase(400, 50)], [new KeyframeEase(400, 50)]);
        var sl = l.property("ADBE Effect Parade").addProperty("ADBE Slider Control").property(1);
        setKeys(sl, [1.0, 1.25, 2.5], [0, 100, 50]);
        for (var k = 1; k <= 3; k++) sl.setInterpolationTypeAtKey(k, KeyframeInterpolationType.BEZIER, KeyframeInterpolationType.BEZIER);
        sl.setTemporalEaseAtKey(2, [new KeyframeEase(20, 50)], [new KeyframeEase(-30, 40)]);
        return l;
    }
    var L0 = keyLoopLayer("L0", function () {});
    shield("L0 extra keys", function () {
        var op = tf(L0).property("ADBE Opacity");
        setKeys(op, [1.0, 1.6, 2.0], [100, 20, 80]);
        for (var k = 1; k <= 3; k++) op.setInterpolationTypeAtKey(k, KeyframeInterpolationType.BEZIER, KeyframeInterpolationType.BEZIER);
        op.setTemporalEaseAtKey(2, [new KeyframeEase(-50, 40)], [new KeyframeEase(30, 60)]);
        var sc = tf(L0).property("ADBE Scale");
        setKeys(sc, [1.0, 2.0], [[100, 100, 100], [50, 150, 100]]);
        sc.setInterpolationTypeAtKey(1, KeyframeInterpolationType.LINEAR, KeyframeInterpolationType.HOLD);
        var pc = L0.property("ADBE Effect Parade").addProperty("ADBE Point Control").property(1);
        setKeys(pc, [1.0, 2.0], [[100, 100], [400, 250]]);
        var m = L0.property("ADBE Mask Parade").addProperty("ADBE Mask Atom");
        var s1 = new Shape();
        s1.vertices = [[10, 10], [90, 10], [90, 90], [10, 90]];
        s1.closed = true;
        var s2 = new Shape();
        s2.vertices = [[0, 30], [70, 0], [100, 60], [40, 100]];
        s2.closed = true;
        m.property("ADBE Mask Shape").setValueAtTime(1.0, s1);
        m.property("ADBE Mask Shape").setValueAtTime(2.0, s2);
    });
    shield("L1", function () { keyLoopLayer("L1", function (l) { l.startTime = 0.37; l.stretch = 78; }); });
    shield("L2", function () { keyLoopLayer("L2", function (l) { l.stretch = -100; }); });
    shield("L3", function () { keyLoopLayer("L3", function (l) { l.startTime = -0.3; l.stretch = 200; }); });
    shield("L4", function () {
        var l4 = keyLoopLayer("L4", function (l) { l.startTime = 0.42; });
        l4.outPoint = 2.0;
    });
    var LOOP_TYPES = ["cycle", "pingpong", "offset", "continue"];
    var loopsFull = [];
    var loopsShort = [];
    for (var lt = 0; lt < LOOP_TYPES.length; lt++) {
        var ty = "\"" + LOOP_TYPES[lt] + "\"";
        loopsFull.push("loopOut(" + ty + ")", "loopIn(" + ty + ")", "loopOut(" + ty + ", 1)",
            "loopIn(" + ty + ", 1)", "loopOut(" + ty + ", 2)", "loopIn(" + ty + ", 7)");
        loopsShort.push("loopOut(" + ty + ")", "loopIn(" + ty + ")", "loopOut(" + ty + ", 1)");
        if (LOOP_TYPES[lt] !== "continue") {
            loopsFull.push("loopOutDuration(" + ty + ", 0)", "loopOutDuration(" + ty + ", 0.3)",
                "loopOutDuration(" + ty + ", 0.77)", "loopOutDuration(" + ty + ", 9)",
                "loopInDuration(" + ty + ", 0.3)", "loopInDuration(" + ty + ", 0.77)");
            loopsShort.push("loopOutDuration(" + ty + ", 0.77)", "loopInDuration(" + ty + ", 0.3)");
        }
    }
    var loopTargets = [
        ["L0", ROT, loopsFull], ["L0", OPA, loopsFull], ["L0", POS, loopsFull], ["L0", LS, loopsFull],
        ["L0", LP, loopsFull], ["L0", SCL, loopsFull], ["L0", LM, loopsFull],
        ["L1", ROT, loopsShort], ["L1", POS, loopsShort], ["L1", LS, loopsShort],
        ["L2", ROT, loopsShort], ["L2", POS, loopsShort],
        ["L3", ROT, loopsShort], ["L3", POS, loopsShort],
        ["L4", ROT, loopsShort], ["L4", POS, loopsShort]
    ];
    for (var tg = 0; tg < loopTargets.length; tg++) {
        var tgt = loopTargets[tg];
        if (!layers[tgt[0]]) continue;
        for (var le = 0; le < tgt[2].length; le++) {
            c4("p4_loop_" + tgt[0] + "_" + tg + "_" + le, tgt[0], tgt[1], tgt[2][le], LT);
        }
    }
    var crossLoops = [
        "thisComp.layer(\"L1\").rotation.loopOut(\"pingpong\")", "thisComp.layer(\"L1\").rotation.loopOut(\"cycle\")",
        "thisComp.layer(\"L1\").rotation.loopIn(\"offset\")", "thisComp.layer(\"L4\").rotation.loopOut(\"continue\")",
        "thisComp.layer(\"L3\").rotation.loopOut(\"continue\")", "thisComp.layer(\"L2\").rotation.loopOut(\"pingpong\")"
    ];
    for (var cl = 0; cl < crossLoops.length; cl++) c4("p4_xloop_" + cl, "L0", ROT, crossLoops[cl], LT);
    var crossPos = [
        "thisComp.layer(\"L4\").position.loopOut(\"continue\")", "thisComp.layer(\"L1\").position.loopOut(\"continue\")",
        "thisComp.layer(\"L1\").position.loopIn(\"continue\")"
    ];
    for (var cp = 0; cp < crossPos.length; cp++) c4("p4_xloopp_" + cp, "L0", POS, crossPos[cp], LT);

    // Comp X: result coercion and property objects as arguments.
    var compX = proj.items.addComp("X", 1920, 1080, 1, 3, 24);
    function addX(name) {
        var l = compX.layers.addSolid([0.5, 0.5, 0.5], name, 200, 100, 1);
        layers[name] = l; layerComp[name] = "X";
        return l;
    }
    var XC = addX("XC");
    XC.threeDLayer = true;
    var MP = addX("MP");
    var FX = addX("FX");
    var XA = addX("XA");
    var XP = ["ADBE Effect Parade", "ADBE Point Control", "ADBE Point Control-0001"];
    var XCOL = ["ADBE Effect Parade", "ADBE Color Control", "ADBE Color Control-0001"];
    var XS = ["ADBE Effect Parade", "ADBE Slider Control", "ADBE Slider Control-0001"];
    shield("X setup", function () {
        XA.property("ADBE Effect Parade").addProperty("ADBE Point Control");
        XA.property("ADBE Effect Parade").addProperty("ADBE Color Control");
        XA.property("ADBE Effect Parade").addProperty("ADBE Slider Control");
        var xm = XA.property("ADBE Mask Parade").addProperty("ADBE Mask Atom");
        var xs = new Shape();
        xs.vertices = [[10, 10], [90, 10], [90, 90]];
        xs.closed = true;
        xm.property("ADBE Mask Shape").setValue(xs);
        var mm = MP.property("ADBE Mask Parade").addProperty("ADBE Mask Atom");
        mm.property("ADBE Mask Shape").setValue(xs);
        mm.property("ADBE Mask Shape").expression = "comp(\"M\").layer(\"B\").mask(1).maskPath";
        var s6 = FX.property("ADBE Effect Parade").addProperty("ADBE Slider Control");
        s6.name = "SL6";
        s6.property(1).setValue(6);
        var cc = FX.property("ADBE Effect Parade").addProperty("ADBE Color Control");
        cc.name = "COL";
        cc.property(1).setValue([0.8, 0.4, 0.2, 1]);
    });
    var XT = [0, 0.5, 1.0];
    var nested = ["[[0], 5]", "[[1, 2], 5]", "[[], 5]", "[\"7\", 5]", "[true, 5]", "[null, 5]", "[[[3]], 5]",
        "[1, 2, 3]", "[1, 2, 3, 4]", "[1]", "5", "[\"a\", 5]", "[undefined, 5]", "[\"\", 5]", "[\" 12 \", 5]",
        "[\"0x10\", 5]", "thisComp.layer(\"XC\").transform.position", "comp(\"M\").layer(\"B\").transform.position",
        "[time * 100, time * 50, 9]"];
    for (var ni = 0; ni < nested.length; ni++) c4("p4_coerce_pt_" + ni, "XA", XP, nested[ni], XT);
    var scalars = ["[[0]]", "[[\"5\"]]", "\"7\"", "[\"7\"]", "true", "[true]", "[[1, 2]]", "[[]]", "[\"0x1A\"]",
        "\" 3 \"", "[null]", "[[[4]]]", "\"\"", "[undefined]", "false"];
    for (var si = 0; si < scalars.length; si++) c4("p4_coerce_1d_" + si, "XA", OPA, scalars[si], XT);
    var pos2 = ["[1, 2, 3, 4]", "[[0], 5, 6]", "[1, 2, 3]", "[[7], [8]]"];
    for (var p2 = 0; p2 < pos2.length; p2++) c4("p4_coerce_pos2_" + p2, "XA", POS, pos2[p2], XT);
    var pos3 = ["[1, 2]", "[1, 2, 3, 4]", "[[1], [2], [3]]", "[1]"];
    for (var p3 = 0; p3 < pos3.length; p3++) c4("p4_coerce_pos3_" + p3, "XC", POS, pos3[p3], XT);
    var scl2 = ["[1, 2, 3, 4]", "[50, 60, 70]", "[[50], 60]"];
    for (var s2i = 0; s2i < scl2.length; s2i++) c4("p4_coerce_scl_" + s2i, "XA", SCL, scl2[s2i], XT);
    var colRes = ["[1, 0, 0]", "[1, 0, 0, 1, 5]", "[[1], 0, 0, 1]", "[0.5, 0.5]", "[2, -1, 0.5, 1]"];
    for (var c5 = 0; c5 < colRes.length; c5++) c4("p4_coerce_col_" + c5, "XA", XCOL, colRes[c5], XT);
    var slds = ["[5]", "[[5]]", "\"5\"", "[5, 6]", "1e300", "-1e300"];
    for (var c6 = 0; c6 < slds.length; c6++) c4("p4_coerce_sl_" + c6, "XA", XS, slds[c6], XT);
    // A property object where host functions and operators expect a number.
    var S6 = "thisComp.layer(\"FX\").effect(\"SL6\")(1)";
    var argExprs = [
        "posterizeTime(" + S6 + "); time * 10", "linear(" + S6 + ", 0, 10, 0, 100)", "ease(time, 0, " + S6 + ", 0, 100)",
        "clamp(" + S6 + ", 0, 4)", "random(" + S6 + ")", "Math.sin(" + S6 + ")", "Math.max(" + S6 + ", 2)",
        "degreesToRadians(" + S6 + ")", "timeToFrames(" + S6 + ")", "framesToTime(" + S6 + ")", "wiggle(" + S6 + ", 10)",
        "seedRandom(" + S6 + ", true); random()", "valueAtTime(" + S6 + " / 10)", S6 + " * 2", S6 + " + 1", S6 + " - 1",
        "parseInt(" + S6 + ")", "String(" + S6 + ").length", S6 + " == 6 ? 1 : 0", S6 + " === 6 ? 1 : 0",
        "isNaN(" + S6 + ") ? 1 : 0", "Number(" + S6 + ")", "-" + S6, S6 + " > 5 ? 1 : 0", "framesToTime(" + S6 + ", " + S6 + ")",
        "thisComp.layer(" + S6 + " - 4).index", "rgbToHsl(thisComp.layer(\"FX\").effect(\"COL\")(1))[0]",
        "hslToRgb(thisComp.layer(\"FX\").effect(\"COL\")(1))[1]", "length(comp(\"M\").layer(\"B\").transform.position, [0, 0])",
        "normalize(comp(\"M\").layer(\"B\").transform.position)[0]", "dot(comp(\"M\").layer(\"B\").transform.position, [1, 1])",
        "add(comp(\"M\").layer(\"B\").transform.position, 5)[0]", "comp(\"M\").layer(\"B\").transform.position[0]",
        "Math.round(" + S6 + " * 1.4)", "noise(" + S6 + ") * 100", "gaussRandom(" + S6 + ")", S6,
        "thisComp.layer(\"FX\").effect(\"SL6\")", "thisComp.layer(\"FX\").transform", "[" + S6 + "][0]",
        "Math.min.apply(null, [" + S6 + ", 9])"
    ];
    for (var ai = 0; ai < argExprs.length; ai++) c4("p4_arg_" + ai, "XA", OPA, argExprs[ai], TIMES);
    var mpExprs = ["thisComp.layer(\"MP\").mask(1).maskPath", "createPath(thisComp.layer(\"MP\").mask(1).maskPath.points(), [], [], true)"];
    for (var mi = 0; mi < mpExprs.length; mi++) c4("p4_mp_" + mi, "XA", MSK, mpExprs[mi], XT);
    var mpNum = ["thisComp.layer(\"MP\").mask(1).maskPath.points().length", "thisComp.layer(\"MP\").mask(1).maskPath.points()[1][0]"];
    for (var mn = 0; mn < mpNum.length; mn++) c4("p4_mpn_" + mn, "XA", OPA, mpNum[mn], XT);

    // Parameter types: every 1-D parameter of a few effects, fractional
    // and out-of-range results.
    var typeEffects = ["ADBE Checkbox Control", "ADBE Angle Control", "ADBE Dropdown Control", "ADBE Layer Control",
        "ADBE Fractal Noise", "ADBE Mosaic", "ADBE Posterize", "S_Shake"];
    var RVALS = ["0.3", "0.5", "0.7", "1.5", "2.5", "-0.5", "-1.5", "7.49", "99", "1e9", "-1e9"];
    var fxIndex = FX.property("ADBE Effect Parade").numProperties;
    for (var te = 0; te < typeEffects.length; te++) {
        (function (matchName) {
            shield("type effect " + matchName, function () {
                var eff = FX.property("ADBE Effect Parade").addProperty(matchName);
                fxIndex += 1;
                var ei = fxIndex;
                for (var pi = 1; pi <= eff.numProperties; pi++) {
                    var p = eff.property(pi);
                    if (p.propertyType !== PropertyType.PROPERTY) continue;
                    if (p.propertyValueType !== PropertyValueType.OneD
                            && p.propertyValueType !== PropertyValueType.LAYER_INDEX) continue;
                    if (!p.canSetExpression) continue;
                    for (var rv = 0; rv < RVALS.length; rv++) {
                        c4("p4_par_" + ei + "_" + pi + "_" + rv, "FX", ["ADBE Effect Parade", ei, pi], RVALS[rv], [0]);
                    }
                }
            });
        })(typeEffects[te]);
    }
    log("batch 4 cases, total now " + cases.length);

    // ---------------------------------------------------------------- batch 5
    // Fuzz fixture: comp F holds one of each kind of layer and control the
    // expression reference documents; comp D is drop-frame 29.97.
    var compF = proj.items.addComp("F", 1920, 1080, 1, 10, 24);
    function regF(name, l) { l.name = name; layers[name] = l; layerComp[name] = "F"; return l; }
    function solidF(name, w, h) { return regF(name, compF.layers.addSolid([0.4, 0.5, 0.6], name, w, h, 1)); }
    shield("F comp settings", function () {
        compF.bgColor = [0.1, 0.2, 0.3];
        compF.shutterAngle = 120;
        compF.shutterPhase = -30;
        compF.displayStartTime = 0;
    });
    shield("F footage", function () {
        var png = proj.importFile(new ImportOptions(new File(repoRoot.fsName + "/samples/assets/image_with_alpha.png")));
        png.name = "fz_still.png";
        regF("FIMG", compF.layers.add(png));
    });
    shield("F json", function () {
        var js = proj.importFile(new ImportOptions(new File(scriptFile.parent.fsName + "/fuzz_data.json")));
        js.name = "fuzz_data.json";
    });
    var FZ = solidF("FZ", 200, 100);
    shield("FZ targets", function () {
        FZ.property("ADBE Effect Parade").addProperty("ADBE Point Control");
        FZ.property("ADBE Effect Parade").addProperty("ADBE Color Control");
        FZ.property("ADBE Effect Parade").addProperty("ADBE Slider Control");
    });
    var FZ3 = solidF("FZ3", 100, 100);
    FZ3.threeDLayer = true;
    shield("FZT", function () { regF("FZT", compF.layers.addText("x")); });
    shield("FT", function () {
        var t = regF("FT", compF.layers.addText("Fuzz Text"));
        var src = t.property("ADBE Text Properties").property("ADBE Text Document");
        var doc = src.value;
        doc.fontSize = 60;
        doc.applyFill = true;
        doc.fillColor = [1, 0, 0];
        doc.applyStroke = true;
        doc.strokeColor = [0, 0, 1];
        doc.strokeWidth = 3;
        doc.tracking = 25;
        src.setValueAtTime(0, doc);
        doc.text = "Second line";
        doc.fontSize = 30;
        src.setValueAtTime(2, doc);
    });
    shield("FTP", function () { regF("FTP", compF.layers.addBoxText([400, 200], "Paragraph text in a box")); });
    shield("FSH", function () {
        var sh = regF("FSH", compF.layers.addShape());
        var g = sh.property("ADBE Root Vectors Group").addProperty("ADBE Vector Group");
        var pg = g.property("ADBE Vectors Group").addProperty("ADBE Vector Shape - Group");
        var a = new Shape();
        a.vertices = [[0, 0], [100, 0], [100, 80], [0, 80]];
        a.inTangents = [[0, 0], [0, 0], [10, 0], [0, 0]];
        a.outTangents = [[20, 0], [0, 0], [0, 0], [0, -10]];
        a.closed = true;
        var b = new Shape();
        b.vertices = [[10, 10], [150, -20], [90, 120], [-30, 60]];
        b.closed = true;
        pg.property("ADBE Vector Shape").setValueAtTime(0.5, a);
        pg.property("ADBE Vector Shape").setValueAtTime(2.0, b);
        g.property("ADBE Vectors Group").addProperty("ADBE Vector Graphic - Fill");
    });
    shield("FN", function () {
        var n = regF("FN", compF.layers.addNull());
        setKeys(tf(n).property("ADBE Position"), [0.5, 1.5, 3.0], [[300, 200], [900, 600], [1500, 300]]);
        setKeys(tf(n).property("ADBE Rotate Z"), [0.5, 2.0], [0, 180]);
        var m1 = new MarkerValue("m1", "chap1", "http://example.com", "frameT", "cue1", { "k1": "v1", "background color": "red" });
        m1.duration = 0.5;
        m1.eventCuePoint = true;
        n.property("ADBE Marker").setValueAtTime(1.0, m1);
        n.property("ADBE Marker").setValueAtTime(2.5, new MarkerValue("m2"));
        n.property("ADBE Marker").setValueAtTime(4.0, new MarkerValue("m1"));
        n.comment = "fuzz comment";
    });
    shield("F comp markers", function () {
        var c1 = new MarkerValue("c1");
        c1.duration = 1;
        compF.markerProperty.setValueAtTime(0.7, c1);
        var c2 = new MarkerValue("c2");
        try { c2.protectedRegion = true; } catch (e) {}
        compF.markerProperty.setValueAtTime(3.3, c2);
    });
    shield("FC3", function () {
        var c3 = solidF("FC3", 120, 80);
        c3.threeDLayer = true;
        if (layers.FN) c3.parent = layers.FN;
        tf(c3).property("ADBE Position").setValue([50, 40, 300]);
        setKeys(tf(c3).property("ADBE Orientation"), [0.5, 2.5], [[0, 0, 0], [30, 60, 90]]);
        tf(c3).property("ADBE Rotate X").setValue(15);
        tf(c3).property("ADBE Rotate Y").setValue(-25);
        var mo = c3.property("ADBE Material Options Group");
        try { mo.property("ADBE Casts Shadows").setValue(1); } catch (e1) {}
        try { mo.property("ADBE Accept Shadows").setValue(2); } catch (e2) {}
        try { mo.property("ADBE Ambient Coefficient").setValue(40); } catch (e3) {}
        try { mo.property("ADBE Specular Coefficient").setValue(70); } catch (e4) {}
    });
    shield("FCAM", function () {
        var cam = regF("FCAM", compF.layers.addCamera("FCAM", [960, 540]));
        tf(cam).property("ADBE Position").setValue([800, 400, -1500]);
        var co = cam.property("ADBE Camera Options Group");
        setKeys(co.property("ADBE Camera Zoom"), [0, 3], [2000, 3000]);
        try { co.property("ADBE Camera Depth of Field").setValue(1); } catch (e1) {}
        try { co.property("ADBE Camera Focus Distance").setValue(1800); } catch (e2) {}
        try { co.property("ADBE Camera Aperture").setValue(40); } catch (e3) {}
    });
    shield("FLGT", function () {
        var lg = regF("FLGT", compF.layers.addLight("FLGT", [960, 540]));
        try { lg.lightType = LightType.SPOT; } catch (e0) {}
        tf(lg).property("ADBE Position").setValue([500, 300, -600]);
        var lo = lg.property("ADBE Light Options Group");
        setKeys(lo.property("ADBE Light Intensity"), [0, 2], [100, 250]);
        try { lo.property("ADBE Light Cone Angle").setValue(70); } catch (e1) {}
        try { lo.property("ADBE Light Cone Feather 2").setValue(30); } catch (e2) {}
        try { lo.property("ADBE Casts Shadows").setValue(1); } catch (e3) {}
    });
    shield("FPRE", function () {
        var pre = regF("FPRE", compF.layers.add(comp));
        pre.timeRemapEnabled = true;
        var tr = pre.property("ADBE Time Remapping");
        tr.setValueAtTime(0.5, 0.25);
        tr.setValueAtTime(2.5, 2.0);
    });
    shield("FPRE2", function () {
        var p2 = regF("FPRE2", compF.layers.add(comp));
        p2.startTime = 0.37;
        p2.stretch = 150;
    });
    shield("FMSK", function () {
        var ms = solidF("FMSK", 300, 200);
        var mp = ms.property("ADBE Mask Parade");
        var s1 = new Shape();
        s1.vertices = [[10, 10], [200, 20], [180, 150], [20, 170]];
        s1.inTangents = [[0, 0], [0, -30], [0, 0], [-15, 0]];
        s1.outTangents = [[40, 0], [0, 0], [0, 0], [0, 0]];
        s1.closed = true;
        var s2 = new Shape();
        s2.vertices = [[50, 50], [250, 60], [220, 190], [40, 150]];
        s2.closed = true;
        var m1 = mp.addProperty("ADBE Mask Atom");
        m1.property("ADBE Mask Shape").setValueAtTime(0.5, s1);
        m1.property("ADBE Mask Shape").setValueAtTime(2.5, s2);
        setKeys(m1.property("ADBE Mask Feather"), [0.5, 2.5], [[0, 0], [20, 40]]);
        var m2 = mp.addProperty("ADBE Mask Atom");
        var s3 = new Shape();
        s3.vertices = [[0, 0], [100, 0], [100, 100]];
        s3.closed = false;
        m2.property("ADBE Mask Shape").setValue(s3);
        m2.inverted = true;
        m2.property("ADBE Mask Offset").setValue(10);
        m2.property("ADBE Mask Opacity").setValue(50);
    });
    shield("FFX", function () {
        var fx = solidF("FFX", 400, 300);
        var ep = fx.property("ADBE Effect Parade");
        var sl = ep.addProperty("ADBE Slider Control").property(1);
        setKeys(sl, [0.5, 1.5, 3.0], [0, 100, 40]);
        for (var k = 1; k <= 3; k++) sl.setInterpolationTypeAtKey(k, KeyframeInterpolationType.BEZIER, KeyframeInterpolationType.BEZIER);
        sl.setTemporalEaseAtKey(2, [new KeyframeEase(10, 50)], [new KeyframeEase(-20, 40)]);
        setKeys(ep.addProperty("ADBE Point Control").property(1), [0.5, 2.0], [[50, 50], [350, 250]]);
        try { setKeys(ep.addProperty("ADBE Point3D Control").property(1), [0.5, 2.0], [[10, 20, 30], [100, 200, -300]]); } catch (e1) {}
        ep.addProperty("ADBE Angle Control").property(1).setValue(30);
        ep.addProperty("ADBE Checkbox Control").property(1).setValue(1);
        setKeys(ep.addProperty("ADBE Color Control").property(1), [0.5, 2.0], [[1, 0, 0, 1], [0, 0.5, 1, 1]]);
        try {
            var dd = ep.addProperty("ADBE Dropdown Control");
            dd.property(1).setPropertyParameters(["alpha", "beta", "gamma"]);
            dd.property(1).setValue(2);
        } catch (e2) {}
        try { ep.addProperty("ADBE Layer Control").property(1).setValue(layers.FN ? layers.FN.index : 1); } catch (e3) {}
        var fn = ep.addProperty("ADBE Fractal Noise");
        fn.enabled = false;
    });
    shield("FSEP", function () {
        var sp = solidF("FSEP", 100, 100);
        var pos = tf(sp).property("ADBE Position");
        pos.dimensionsSeparated = true;
        setKeys(tf(sp).property("ADBE Position_0"), [0.5, 2.0], [100, 900]);
        setKeys(tf(sp).property("ADBE Position_1"), [1.0, 3.0], [100, 500]);
    });
    shield("FTRIM", function () {
        var tr = solidF("FTRIM", 100, 100);
        tr.inPoint = 1.0;
        tr.outPoint = 3.0;
        var off = solidF("FOFF", 100, 100);
        off.enabled = false;
    });
    // Batch 5b: style runs, known colours, a setter target, keyed Scale.
    shield("FTR", function () {
        var tr = regF("FTR", compF.layers.addText("AAAbbbCCC"));
        var src = tr.property("ADBE Text Properties").property("ADBE Text Document");
        var doc = src.value;
        doc.fontSize = 20;
        doc.applyFill = true;
        doc.fillColor = [1, 0, 0];
        src.setValue(doc);
        doc = src.value;
        var r = doc.characterRange(3, 6);
        r.fontSize = 40;
        r.fillColor = [0, 1, 0];
        r.fauxBold = true;
        var r2 = doc.characterRange(6, 9);
        r2.fontSize = 60;
        r2.tracking = 50;
        src.setValue(doc);
    });
    var colours = [[0.92157, 0.92157, 0.92157], [1, 0, 0], [0.1, 0.2, 0.3], [0.5, 0.5, 0.5], [1 / 3, 2 / 3, 0.123456789]];
    for (var ci5 = 0; ci5 < colours.length; ci5++) {
        (function (i) {
            shield("FTC" + i, function () {
                var tc = regF("FTC" + i, compF.layers.addText("c" + i));
                var src = tc.property("ADBE Text Properties").property("ADBE Text Document");
                var doc = src.value;
                doc.applyFill = true;
                doc.fillColor = colours[i];
                doc.applyStroke = true;
                doc.strokeColor = colours[(i + 1) % colours.length];
                doc.strokeWidth = 2;
                src.setValue(doc);
            });
        })(ci5);
    }
    shield("FTS", function () { regF("FTS", compF.layers.addText("abcdefgh")); });
    shield("FN scale keys", function () {
        if (layers.FN) setKeys(tf(layers.FN).property("ADBE Scale"), [0.5, 2.0], [[100, 100], [40, 160]]);
    });
    // Batch 5c, in its own comp G so comp F keeps its layer indices: orientation
    // keys of several shapes, and masks with vertices off the 1/16 grid.
    var compG = proj.items.addComp("G", 500, 500, 1, 6, 24);
    function orientKeys(name, times, values, eased) {
        shield(name, function () {
            var l = compG.layers.addSolid([0.5, 0.5, 0.5], name, 100, 100, 1);
            l.threeDLayer = true;
            var o = tf(l).property("ADBE Orientation");
            setKeys(o, times, values);
            if (eased) {
                var e = new KeyframeEase(0, 33.33);
                for (var k = 1; k <= times.length; k++) {
                    o.setInterpolationTypeAtKey(k, KeyframeInterpolationType.BEZIER, KeyframeInterpolationType.BEZIER);
                    try { o.setTemporalEaseAtKey(k, [e], [e]); } catch (e1) { o.setTemporalEaseAtKey(k, [e, e, e], [e, e, e]); }
                }
            }
        });
    }
    orientKeys("GO1", [0, 2], [[0, 0, 0], [0, 0, 90]], false);
    orientKeys("GO2", [0, 1, 4], [[0, 0, 0], [0, 0, 90], [90, 0, 90]], false);
    orientKeys("GO3", [0, 2], [[0, 0, 0], [0, 0, 120]], true);
    orientKeys("GO4", [0, 1], [[0, 0, 0], [0, 0, 10]], false);
    shield("GM", function () {
        var gm = compG.layers.addSolid([0.5, 0.5, 0.5], "GM", 300, 200, 1);
        var mp = gm.property("ADBE Mask Parade");
        var a = new Shape();
        a.vertices = [[10.03, 20.07], [200.01, 20.5], [180.3, 150.11]];
        a.closed = true;
        var b = new Shape();
        b.vertices = [[30.007, 40.3], [150.2, 60.77], [100.123, 170.9]];
        b.closed = true;
        mp.addProperty("ADBE Mask Atom").property("ADBE Mask Shape").setValue(a);
        var m2 = mp.addProperty("ADBE Mask Atom").property("ADBE Mask Shape");
        m2.setValueAtTime(0, a);
        m2.setValueAtTime(2, b);
    });
    var compD = proj.items.addComp("D", 720, 480, 0.9, 10, 29.97);
    shield("D drop frame", function () { compD.dropFrame = true; });
    var DL = compD.layers.addSolid([0.5, 0.5, 0.5], "DL", 100, 100, 1);
    layers.DL = DL; layerComp.DL = "D";
    shield("DT", function () { var dt = compD.layers.addText("d"); dt.name = "DT"; layers.DT = dt; layerComp.DT = "D"; });
    // Batch p18, in its own comp H, last so every earlier layer keeps its id:
    // a paint stroke (a script cannot set its path), an Essential Properties
    // Source Text override, and a text layer to read them from.
    var compH = proj.items.addComp("H", 500, 500, 1, 4, 24);
    function regH(name, l) { l.name = name; layers[name] = l; layerComp[name] = "H"; return l; }
    shield("HP", function () {
        var hp = regH("HP", compH.layers.addSolid([0.5, 0.5, 0.5], "HP", 200, 200, 1));
        var paint = hp.property("ADBE Effect Parade").addProperty("ADBE Paint");
        paint.property("ADBE Paint Group").addProperty("ADBE Paint Atom");
    });
    shield("HEP", function () {
        var src = proj.items.addComp("HEPSRC", 400, 200, 1, 4, 24);
        var ht = src.layers.addText("Title");
        ht.name = "HT";
        ht.property("ADBE Text Properties").property("ADBE Text Document").addToMotionGraphicsTemplate(src);
        regH("HEP", compH.layers.add(src));
    });
    shield("HTX", function () { regH("HTX", compH.layers.addText("h")); });
    log("batch 5 fixture built");

    if (extCasesPath) {
        // Fuzz mode: the case list comes from a file, tab separated and
        // percent-encoded: name, layer, path ("|" between steps, numbers as
        // indices), times (comma separated), expression.
        cases = [];
        var cf = new File(extCasesPath);
        cf.encoding = "UTF-8";
        cf.open("r");
        while (!cf.eof) {
            var line = cf.readln();
            if (!line) continue;
            var f = line.split("\t");
            var steps = decodeURIComponent(f[2]).split("|");
            for (var si2 = 0; si2 < steps.length; si2++) {
                if (/^\d+$/.test(steps[si2])) steps[si2] = parseInt(steps[si2], 10);
            }
            var tl = f[3].split(",");
            for (var ti2 = 0; ti2 < tl.length; ti2++) tl[ti2] = parseFloat(tl[ti2]);
            cases.push({ name: f[0], layer: decodeURIComponent(f[1]), path: steps, expr: decodeURIComponent(f[4]), times: tl });
        }
        cf.close();
        log("external cases " + cases.length);
    }

    // ---------------------------------------------------------------- run
    function resolveProp(layer, path) {
        var p = layer;
        for (var i = 0; i < path.length; i++) p = p.property(path[i]);
        return p;
    }
    function propChain(prop) {
        var names = [], idx = [];
        var p = prop;
        while (p && p.propertyDepth > 0) {
            names.unshift(p.matchName);
            idx.unshift(p.propertyIndex);
            p = p.parentProperty;
        }
        return { matchNames: names, indices: idx };
    }

    var jsonFile = new File(outDir + "/expr_probe_" + tag + ".json");
    jsonFile.encoding = "UTF-8";
    jsonFile.open("w");
    var layerInfo = {};
    for (var ln in layers) {
        if (!layers.hasOwnProperty(ln)) continue;
        var L = layers[ln];
        var info = { name: L.name, index: L.index, threeD: L.threeDLayer === true, comp: layerComp[ln] || "M" };
        try { info.width = L.width; info.height = L.height; } catch (e0) {}
        try { info.id = L.id; } catch (e) { info.id = null; }
        layerInfo[ln] = info;
    }
    jsonFile.write("{\"engine\":" + jstr(proj.expressionEngine) + ",\"ae\":" + jstr(app.version)
        + ",\"fps\":" + FPS + ",\"times\":" + js(TIMES) + ",\"layers\":" + js(layerInfo) + ",\"cases\":[\n");
    jsonFile.close();

    var first = true;
    for (var ci = 0; ci < cases.length; ci++) {
        var cs = cases[ci];
        var rec = { name: cs.name, layer: cs.layer, path: cs.path, expr: cs.expr, comp: layerComp[cs.layer] || "M" };
        var caseTimes = cs.times ? cs.times : TIMES;
        if (cs.times) rec.times = cs.times;
        var prop = null;
        try {
            prop = resolveProp(layers[cs.layer], cs.path);
            rec.chain = propChain(prop);
            rec.preAll = [];
            rec.post = [];
            prop.expression = cs.expr;
            rec.expressionError = prop.expressionError;
            rec.expressionEnabled = prop.expressionEnabled;
            for (var ti = 0; ti < caseTimes.length; ti++) {
                var t = caseTimes[ti];
                try { rec.post.push(toPlain(prop.valueAtTime(t, false))); }
                catch (e1) { rec.post.push("ERR " + e1.toString()); }
                try { rec.preAll.push(toPlain(prop.valueAtTime(t, true))); }
                catch (e2) { rec.preAll.push("ERR " + e2.toString()); }
            }
            rec.expressionErrorAfter = prop.expressionError;
            prop.expression = "";
        } catch (e) {
            rec.setError = e.toString();
            try { if (prop) prop.expression = ""; } catch (e3) {}
        }
        jsonFile.open("a");
        jsonFile.write((first ? "" : ",\n") + js(rec));
        jsonFile.close();
        first = false;
        if (ci % 25 === 0) log("case " + ci + "/" + cases.length + " " + cs.name);
    }
    jsonFile.open("a");
    jsonFile.write("\n]}\n");
    jsonFile.close();

    var aepOut = new File(outDir + "/expr_probe_" + tag + ".aep");
    proj.save(aepOut);
    log("saved " + aepOut.fsName);
    log("DONE");
})();
