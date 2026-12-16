// reels-vision: looks at the user's own (already staged) footage with Apple's on-device Vision
// framework. Nothing is generated and nothing leaves the Mac.
//
//   reels-vision hands <video>             hand landmarks per frame, JSON on stdout
//   reels-vision matte <video> <out.gray>  person mask per frame as raw 8-bit grey frames in
//                                          <out.gray>; {"width","height","frames"} on stdout
//   reels-vision people <video> <a> <b>    where people are in frames a..<b: boxes with the colours of the
//                                          torso, body-pose head points, and how far the whole picture moved
//                                          since the frame before, JSON on stdout (positions only: no
//                                          faces are compared and nobody is identified)
//
// Built on demand by scripts/reels/vision.py (swiftc). Coordinates are 0..1 from the top-left.

import AVFoundation
import CoreVideo
import Foundation
import Vision

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
    exit(1)
}

func eachFrame(_ path: String, _ body: (Int, CVPixelBuffer) throws -> Void) async throws -> (Int, Int, Int) {
    let asset = AVURLAsset(url: URL(fileURLWithPath: path))
    guard let track = try await asset.loadTracks(withMediaType: .video).first else { fail("no video track in \(path)") }
    let size = try await track.load(.naturalSize)
    let reader = try AVAssetReader(asset: asset)
    let out = AVAssetReaderTrackOutput(
        track: track, outputSettings: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA])
    out.alwaysCopiesSampleData = false
    reader.add(out)
    guard reader.startReading() else { fail("can't read \(path): \(reader.error?.localizedDescription ?? "unknown error")") }
    var i = 0
    while let sample = out.copyNextSampleBuffer() {
        if let pb = CMSampleBufferGetImageBuffer(sample) {
            try autoreleasepool { try body(i, pb) }
            i += 1
        }
    }
    if reader.status == .failed { fail("reading \(path) failed: \(reader.error?.localizedDescription ?? "unknown error")") }
    return (Int(size.width), Int(size.height), i)
}

let joints: [(String, VNHumanHandPoseObservation.JointName)] = [
    ("tip", .indexTip), ("dip", .indexDIP), ("pip", .indexPIP), ("mcp", .indexMCP), ("wrist", .wrist),
    ("middleTip", .middleTip), ("middlePip", .middlePIP), ("ringTip", .ringTip), ("ringPip", .ringPIP),
    ("littleTip", .littleTip), ("littlePip", .littlePIP), ("thumbTip", .thumbTip),
]

func hands(_ path: String) async throws {
    var rows: [[String: Any]] = []
    let req = VNDetectHumanHandPoseRequest()
    req.maximumHandCount = 2
    let (w, h, n) = try await eachFrame(path) { i, pb in
        try VNImageRequestHandler(cvPixelBuffer: pb, options: [:]).perform([req])
        var found: [[String: Any]] = []
        for obs in req.results ?? [] {
            let pts = try obs.recognizedPoints(.all)
            var hand: [String: Any] = ["side": obs.chirality == .left ? "left" : obs.chirality == .right ? "right" : "unknown"]
            for (name, joint) in joints {
                if let p = pts[joint] {
                    // Vision's origin is bottom-left
                    hand[name] = [Double(p.location.x), 1 - Double(p.location.y), Double(p.confidence)]
                }
            }
            found.append(hand)
        }
        rows.append(["i": i, "hands": found])
    }
    let data = try JSONSerialization.data(withJSONObject: ["width": w, "height": h, "frames": n, "rows": rows])
    FileHandle.standardOutput.write(data)
}

func matte(_ path: String, _ outPath: String) async throws {
    FileManager.default.createFile(atPath: outPath, contents: nil)
    guard let out = FileHandle(forWritingAtPath: outPath) else { fail("can't write \(outPath)") }
    let req = VNGeneratePersonSegmentationRequest()
    req.qualityLevel = .accurate
    req.outputPixelFormat = kCVPixelFormatType_OneComponent8
    let seq = VNSequenceRequestHandler()  // one handler for the whole clip: the mask is smoothed over time
    var mw = 0
    var mh = 0
    let (_, _, n) = try await eachFrame(path) { _, pb in
        try seq.perform([req], on: pb)
        guard let mask = req.results?.first?.pixelBuffer else { fail("no mask returned") }
        CVPixelBufferLockBaseAddress(mask, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(mask, .readOnly) }
        let w = CVPixelBufferGetWidth(mask)
        let h = CVPixelBufferGetHeight(mask)
        if mw == 0 {
            mw = w
            mh = h
        } else if w != mw || h != mh {
            fail("mask size changed mid-clip")
        }
        let stride = CVPixelBufferGetBytesPerRow(mask)
        guard let base = CVPixelBufferGetBaseAddress(mask) else { fail("mask has no pixels") }
        var frame = Data(capacity: w * h)
        for y in 0..<h {
            frame.append(base.advanced(by: y * stride).assumingMemoryBound(to: UInt8.self), count: w)
        }
        out.write(frame)
    }
    try out.close()
    let data = try JSONSerialization.data(withJSONObject: ["width": mw, "height": mh, "frames": n])
    FileHandle.standardOutput.write(data)
}

// Colours of a box's upper body as 16 shares: 12 hues, then 4 greys (dark to light). Tells a blue
// jersey from a red one between frames; it can't tell two riders in the same kit apart.
func torsoColours(_ pb: CVPixelBuffer, _ box: CGRect) -> [Double] {
    let w = CVPixelBufferGetWidth(pb)
    let h = CVPixelBufferGetHeight(pb)
    let stride = CVPixelBufferGetBytesPerRow(pb)
    guard let base = CVPixelBufferGetBaseAddress(pb)?.assumingMemoryBound(to: UInt8.self) else { return [] }
    var bins = [Double](repeating: 0, count: 16)
    let n = 28
    for row in 0..<n {
        for col in 0..<n {
            let fx = box.minX + box.width * (0.2 + 0.6 * (Double(col) + 0.5) / Double(n))
            let fy = box.minY + box.height * (0.12 + 0.38 * (Double(row) + 0.5) / Double(n))
            let x = Int(fx * Double(w))
            let y = Int(fy * Double(h))
            if x < 0 || y < 0 || x >= w || y >= h { continue }
            let p = base + y * stride + x * 4
            let b = Double(p[0]) / 255
            let g = Double(p[1]) / 255
            let r = Double(p[2]) / 255
            let hi = max(r, g, b)
            let d = hi - min(r, g, b)
            if hi < 0.12 || d / max(hi, 1e-6) < 0.25 {
                bins[12 + min(3, Int(hi * 4))] += 1
                continue
            }
            var hue = hi == r ? (g - b) / d : hi == g ? 2 + (b - r) / d : 4 + (r - g) / d
            if hue < 0 { hue += 6 }
            bins[min(11, Int(hue * 2))] += 1
        }
    }
    let total = bins.reduce(0, +)
    return total > 0 ? bins.map { (($0 / total) * 1000).rounded() / 1000 } : []
}

func people(_ path: String, _ first: Int, _ end: Int) async throws {
    var rows: [[String: Any]] = []
    let boxes = VNDetectHumanRectanglesRequest()
    boxes.upperBodyOnly = false
    let pose = VNDetectHumanBodyPoseRequest()
    func short(_ v: Double) -> Double { (v * 100000).rounded() / 100000 }
    var before: CVPixelBuffer?
    let (w, h, n) = try await eachFrame(path) { i, pb in
        if i < first - 1 || i >= end { return }
        if i == first - 1 { before = pb; return }
        // the camera's own movement: a bump or a swing of the 360 view moves every rider at once
        var shift = [0.0, 0.0]
        var requests: [VNRequest] = [boxes, pose]
        var moved: VNTranslationalImageRegistrationRequest?
        if let before {
            moved = VNTranslationalImageRegistrationRequest(targetedCVPixelBuffer: before, options: [:])
            requests.append(moved!)
        }
        try VNImageRequestHandler(cvPixelBuffer: pb, options: [:]).perform(requests)
        if let t = moved?.results?.first?.alignmentTransform {
            shift = [short(Double(t.tx) / Double(CVPixelBufferGetWidth(pb))), short(-Double(t.ty) / Double(CVPixelBufferGetHeight(pb)))]
        }
        before = pb
        CVPixelBufferLockBaseAddress(pb, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
        let found: [[String: Any]] = (boxes.results ?? []).map { obs in
            // Vision's origin is bottom-left
            let b = obs.boundingBox
            let top = CGRect(x: b.minX, y: 1 - b.maxY, width: b.width, height: b.height)
            return ["box": [short(top.minX), short(top.minY), short(top.width), short(top.height)],
                    "conf": short(Double(obs.confidence)), "colours": torsoColours(pb, top)]
        }
        var heads: [[String: Any]] = []
        for obs in pose.results ?? [] {
            let pts = try obs.recognizedPoints(.all)
            let face: [VNHumanBodyPoseObservation.JointName] = [.nose, .leftEye, .rightEye, .leftEar, .rightEar]
            let seen = face.compactMap { pts[$0] }.filter { $0.confidence > 0.3 }
            guard !seen.isEmpty, let neck = pts[.neck], neck.confidence > 0.2 else { continue }
            let k = Double(seen.count)
            heads.append(["x": short(seen.reduce(0.0) { $0 + Double($1.location.x) } / k),
                          "y": short(1 - seen.reduce(0.0) { $0 + Double($1.location.y) } / k),
                          "neck": [short(Double(neck.location.x)), short(1 - Double(neck.location.y))]])
        }
        rows.append(["i": i, "shift": shift, "people": found, "heads": heads])
    }
    let data = try JSONSerialization.data(withJSONObject: ["width": w, "height": h, "frames": n, "rows": rows])
    FileHandle.standardOutput.write(data)
}

let args = CommandLine.arguments
do {
    if args.count == 3 && args[1] == "hands" {
        try await hands(args[2])
    } else if args.count == 4 && args[1] == "matte" {
        try await matte(args[2], args[3])
    } else if args.count == 5 && args[1] == "people", let a = Int(args[3]), let b = Int(args[4]) {
        try await people(args[2], a, b)
    } else {
        fail("usage: reels-vision hands <video> | reels-vision matte <video> <out.gray> | reels-vision people <video> <a> <b>")
    }
} catch {
    fail("reels-vision: \(error.localizedDescription)")
}
