// birdmeta — local metadata / thumbnail / XMP-embed helper for Bird Photo Review.
// Uses only macOS ImageIO/Foundation (no exiftool, no third-party packages).
//
// Subcommands:
//   birdmeta scan                 read paths from stdin (one per line), print JSON lines
//   birdmeta thumb <src> <dst> <maxPx> [--metrics]
//                                 write JPEG thumbnail/preview; with --metrics print JSON metrics
//   birdmeta tag <src> <dst> <xmpFile>
//                                 lossless copy of JPEG with embedded XMP APP1 packet
//                                 (other formats / oversized XMP are straight byte copies)

import Foundation
import ImageIO
import CoreGraphics
import UniformTypeIdentifiers
import Vision

func jsonLine(_ obj: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]),
       let s = String(data: data, encoding: .utf8) {
        print(s)
    }
}

func fourCC(_ v: Any?) -> String? {
    guard let v = v else { return nil }
    return "\(v)"
}

func jsonSafe(_ v: Any?) -> Any? {
    if let d = v as? Double { return d.isFinite ? d : nil }
    if let arr = v as? [Any] {
        return arr.map { jsonSafe($0) ?? NSNull() }
    }
    if let dict = v as? [String: Any] {
        var out: [String: Any] = [:]
        for (k, val) in dict { out[k] = jsonSafe(val) ?? NSNull() }
        return out
    }
    return v
}

func cmdScan() {
    while let line = readLine(strippingNewline: true) {
        let path = line.trimmingCharacters(in: .whitespaces)
        if path.isEmpty { continue }
        let url = URL(fileURLWithPath: path)
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
              let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any] else {
            jsonLine(["path": path, "ok": false, "error": "cannot read image"])
            continue
        }
        let exif = props[kCGImagePropertyExifDictionary] as? [CFString: Any] ?? [:]
        let tiff = props[kCGImagePropertyTIFFDictionary] as? [CFString: Any] ?? [:]
        let gps = props[kCGImagePropertyGPSDictionary] as? [CFString: Any] ?? [:]
        let iptc = props[kCGImagePropertyIPTCDictionary] as? [CFString: Any] ?? [:]

        var out: [String: Any] = ["path": path, "ok": true]
        if let w = props[kCGImagePropertyPixelWidth] as? NSNumber { out["width"] = w.intValue }
        if let h = props[kCGImagePropertyPixelHeight] as? NSNumber { out["height"] = h.intValue }
        if let o = props[kCGImagePropertyOrientation] as? NSNumber { out["orientation"] = o.intValue }
        if let v = fourCC(tiff[kCGImagePropertyTIFFMake]) { out["make"] = v }
        if let v = fourCC(tiff[kCGImagePropertyTIFFModel]) { out["model"] = v }
        if let v = fourCC(exif[kCGImagePropertyExifDateTimeOriginal]) { out["dateTimeOriginal"] = v }
        if let v = fourCC(exif[kCGImagePropertyExifOffsetTimeOriginal]) { out["offsetTimeOriginal"] = v }
        if let v = fourCC(exif[kCGImagePropertyExifDateTimeDigitized]) { out["dateTimeDigitized"] = v }
        if let v = fourCC(exif[kCGImagePropertyExifLensModel]) { out["lens"] = v }
        if let v = fourCC(exif[kCGImagePropertyExifFNumber]) { out["fNumber"] = v }
        if let v = fourCC(exif[kCGImagePropertyExifExposureTime]) { out["exposureTime"] = v }
        if let v = fourCC(exif[kCGImagePropertyExifISOSpeedRatings]) { out["iso"] = v }
        if let v = fourCC(exif[kCGImagePropertyExifFocalLength]) { out["focalLength"] = v }

        if let lat = gps[kCGImagePropertyGPSLatitude] as? NSNumber,
           let lon = gps[kCGImagePropertyGPSLongitude] as? NSNumber {
            let latRef = (gps[kCGImagePropertyGPSLatitudeRef] as? String) ?? "N"
            let lonRef = (gps[kCGImagePropertyGPSLongitudeRef] as? String) ?? "E"
            let la = abs(lat.doubleValue) * (latRef.uppercased().hasPrefix("S") ? -1 : 1)
            let lo = abs(lon.doubleValue) * (lonRef.uppercased().hasPrefix("W") ? -1 : 1)
            out["gps"] = [la, lo]
        }
        if let kw = iptc[kCGImagePropertyIPTCKeywords] {
            if let arr = kw as? [String] {
                out["keywords"] = arr
            } else if let s = kw as? String {
                out["keywords"] = s.split(separator: ";").map { $0.trimmingCharacters(in: .whitespaces) }
            }
        }
        if let cap = fourCC(iptc[kCGImagePropertyIPTCCaptionAbstract]) { out["caption"] = cap }
        if let headline = fourCC(iptc[kCGImagePropertyIPTCObjectName]) { out["headline"] = headline }

        jsonLine(out)
    }
}

func loadThumbnail(_ src: CGImageSource, maxPx: Int) -> CGImage? {
    let opts: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceThumbnailMaxPixelSize: maxPx,
        kCGImageSourceShouldCacheImmediately: true,
    ]
    return CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary)
}

func computeMetrics(_ img: CGImage) -> [String: Any] {
    let maxDim = 256
    let w0 = img.width, h0 = img.height
    if w0 == 0 || h0 == 0 { return [:] }
    let scale = min(1.0, Double(maxDim) / Double(max(w0, h0)))
    let w = max(1, Int(Double(w0) * scale))
    let h = max(1, Int(Double(h0) * scale))
    var buf = [UInt8](repeating: 0, count: w * h)
    let cs = CGColorSpaceCreateDeviceGray()
    guard let ctx = CGContext(data: &buf, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                              space: cs, bitmapInfo: CGImageAlphaInfo.none.rawValue) else { return [:] }
    ctx.interpolationQuality = .high
    ctx.draw(img, in: CGRect(x: 0, y: 0, width: w, height: h))

    var sum = 0.0, sumSq = 0.0, clipHi = 0, clipLo = 0
    for v in buf {
        let d = Double(v)
        sum += d; sumSq += d * d
        if v >= 250 { clipHi += 1 }
        if v <= 4 { clipLo += 1 }
    }
    let n = Double(w * h)
    let mean = sum / n
    let variance = max(0, sumSq / n - mean * mean)
    let std = sqrt(variance)

    var lapSq = 0.0, gradSum = 0.0
    var lapCount = 0
    if w > 2 && h > 2 {
        for y in 1..<(h - 1) {
            let row = y * w
            for x in 1..<(w - 1) {
                let c = Double(buf[row + x])
                let up = Double(buf[row - w + x])
                let dn = Double(buf[row + w + x])
                let lf = Double(buf[row + x - 1])
                let rt = Double(buf[row + x + 1])
                let lap = 4 * c - up - dn - lf - rt
                lapSq += lap * lap
                gradSum += abs(rt - lf) + abs(dn - up)
                lapCount += 1
            }
        }
    }
    let lapRms = lapCount > 0 ? sqrt(lapSq / Double(lapCount)) : 0
    let gradMean = lapCount > 0 ? gradSum / Double(lapCount) : 0
    return [
        "sharpness": lapRms,
        "gradient": gradMean,
        "meanLuma": mean / 255.0,
        "contrast": std / 255.0,
        "clipHi": Double(clipHi) / n,
        "clipLo": Double(clipLo) / n,
        "analysisW": w,
        "analysisH": h,
    ]
}

func cmdThumb(_ args: [String]) {
    guard args.count >= 3, let maxPx = Int(args[2]) else {
        fputs("usage: birdmeta thumb <src> <dst> <maxPx> [--metrics]\n", stderr)
        exit(2)
    }
    let srcPath = args[0], dstPath = args[1]
    let wantMetrics = args.contains("--metrics")
    let srcURL = URL(fileURLWithPath: srcPath)
    let dstURL = URL(fileURLWithPath: dstPath)
    guard let src = CGImageSourceCreateWithURL(srcURL as CFURL, nil),
          let thumb = loadThumbnail(src, maxPx: maxPx) else {
        if wantMetrics { jsonLine(["ok": false, "error": "cannot decode"]) } else {
            fputs("cannot decode \(srcPath)\n", stderr)
        }
        exit(1)
    }
    try? FileManager.default.createDirectory(at: dstURL.deletingLastPathComponent(),
                                             withIntermediateDirectories: true)
    guard let dest = CGImageDestinationCreateWithURL(dstURL as CFURL, UTType.jpeg.identifier as CFString, 1, nil) else {
        if wantMetrics { jsonLine(["ok": false, "error": "cannot create dest"]) }
        exit(1)
    }
    let props: [CFString: Any] = [
        kCGImageDestinationLossyCompressionQuality: 0.72,
        kCGImagePropertyOrientation: 1,
    ]
    CGImageDestinationAddImage(dest, thumb, props as CFDictionary)
    if !CGImageDestinationFinalize(dest) {
        if wantMetrics { jsonLine(["ok": false, "error": "write failed"]) }
        exit(1)
    }
    if wantMetrics {
        var m = computeMetrics(thumb)
        m["ok"] = true
        m["width"] = thumb.width
        m["height"] = thumb.height
        jsonLine(m)
    }
}

func jpegWithXMP(_ data: Data, xmp: Data) -> Data? {
    let bytes = [UInt8](data)
    guard bytes.count > 4, bytes[0] == 0xFF, bytes[1] == 0xD8 else { return nil }
    let header = Array("http://ns.adobe.com/xap/1.0/\u{0}".utf8)
    let payloadLen = header.count + xmp.count
    guard payloadLen + 2 <= 65535 else { return nil }
    var out = Data([0xFF, 0xD8])
    out.append(contentsOf: [0xFF, 0xE1, UInt8((payloadLen + 2) >> 8), UInt8((payloadLen + 2) & 0xFF)])
    out.append(contentsOf: header)
    out.append(xmp)
    var i = 2
    while i + 1 < bytes.count {
        if bytes[i] != 0xFF { return nil }
        let marker = bytes[i + 1]
        if marker == 0xDA { // start of scan: append rest untouched
            out.append(contentsOf: bytes[i...])
            return out
        }
        if marker == 0xFF { i += 1; continue } // fill byte
        if marker == 0xD8 || marker == 0x01 || (marker >= 0xD0 && marker <= 0xD7) {
            out.append(contentsOf: bytes[i...i + 2]); i += 2; continue
        }
        guard i + 3 < bytes.count else { return nil }
        let segLen = Int(bytes[i + 2]) << 8 | Int(bytes[i + 3])
        guard segLen >= 2 else { return nil }
        let segEnd = i + 2 + segLen
        guard segEnd <= bytes.count else { return nil }
        var isXMP = false
        if marker == 0xE1, segLen >= 2 + header.count {
            let start = i + 4
            if Array(bytes[start..<(start + header.count)]) == header { isXMP = true }
        }
        if !isXMP { out.append(contentsOf: bytes[i..<segEnd]) }
        i = segEnd
    }
    out.append(contentsOf: bytes[i...])
    return out
}

func existingXMPString(_ data: Data) -> String? {
    let bytes = [UInt8](data)
    guard bytes.count > 4, bytes[0] == 0xFF, bytes[1] == 0xD8 else { return nil }
    let header = Array("http://ns.adobe.com/xap/1.0/\u{0}".utf8)
    var i = 2
    while i + 3 < bytes.count {
        if bytes[i] != 0xFF { return nil }
        let marker = bytes[i + 1]
        if marker == 0xDA { return nil }
        if marker == 0xFF { i += 1; continue }
        if marker == 0xD8 || marker == 0x01 || (marker >= 0xD0 && marker <= 0xD7) {
            i += 2; continue
        }
        let segLen = Int(bytes[i + 2]) << 8 | Int(bytes[i + 3])
        guard segLen >= 2 else { return nil }
        let segStart = i + 4
        let segEnd = i + 2 + segLen
        guard segEnd <= bytes.count else { return nil }
        if marker == 0xE1, segLen >= 2 + header.count,
           Array(bytes[segStart..<(segStart + header.count)]) == header {
            let start = segStart + header.count
            if let s = String(bytes: bytes[start..<segEnd], encoding: .utf8) {
                return s
            }
        }
        i = segEnd
    }
    return nil
}

func extractDescription(_ packet: String) -> String? {
    guard let s = packet.range(of: "<rdf:Description"),
          let e = packet.range(of: "</rdf:Description>", options: .backwards),
          s.lowerBound < e.upperBound else { return nil }
    return String(packet[s.lowerBound..<e.upperBound])
}

func regexBlock(_ tag: String, in text: String) -> String? {
    let pattern = "(?s)<\(tag)>.*?</\(tag)>"
    guard let re = try? NSRegularExpression(pattern: pattern),
          let m = re.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)),
          let r = Range(m.range, in: text) else { return nil }
    return String(text[r])
}

func rdfLis(in xml: String) -> [String] {
    guard let re = try? NSRegularExpression(pattern: "(?s)<rdf:li>(.*?)</rdf:li>") else { return [] }
    let ns = xml as NSString
    var out: [String] = []
    for m in re.matches(in: xml, range: NSRange(location: 0, length: ns.length)) {
        if m.numberOfRanges > 1 { out.append(ns.substring(with: m.range(at: 1))) }
    }
    return out
}

func replaceRegex(_ pattern: String, in text: String, with replacement: String) -> String {
    return text.replacingOccurrences(of: pattern, with: replacement, options: .regularExpression)
}

func mergeXMP(existing: String, ours: String) -> String {
    guard let ourDesc = extractDescription(ours),
          let rdfEnd = existing.range(of: "</rdf:RDF>", options: .backwards) else { return ours }
    // Merge keyword lists: our generated keywords first, then any existing XMP keywords.
    let ourKw = rdfLis(in: regexBlock("dc:subject", in: ourDesc) ?? "")
    let existingKw = rdfLis(in: regexBlock("dc:subject", in: existing) ?? "")
    var merged = ourKw
    for k in existingKw where !merged.contains(k) { merged.append(k) }
    let bag = "<rdf:Bag>\n" + merged.map { "     <rdf:li>\($0)</rdf:li>" }.joined(separator: "\n") + "\n   </rdf:Bag>"
    var ourDescMerged = replaceRegex("(?s)<dc:subject>.*?</dc:subject>", in: ourDesc,
                                     with: "<dc:subject>\(bag)</dc:subject>")
    ourDescMerged = replaceRegex("(?s)<lr:hierarchicalSubject>.*?</lr:hierarchicalSubject>", in: ourDescMerged,
                                 with: "<lr:hierarchicalSubject>\(bag)</lr:hierarchicalSubject>")

    var ex = existing
    for tag in ["dc:subject", "lr:hierarchicalSubject", "dc:description"] {
        if ourDescMerged.contains("<\(tag)>") {
            ex = replaceRegex("(?s)<\(tag)>.*?</\(tag)>", in: ex, with: "")
        }
    }
    for attr in ["xmp:Rating", "xmp:Label", "photoshop:Headline"] {
        if ourDescMerged.contains(attr + "=") {
            ex = replaceRegex("\\s*\\(attr)=\"[^\"]*\"", in: ex, with: "")
        }
    }
    let insertAt = ex.range(of: "</rdf:RDF>", options: .backwards)!.lowerBound
    ex.insert(contentsOf: "\n  " + ourDescMerged + "\n ", at: insertAt)
    return "<?xpacket begin=\"\u{FEFF}\" id=\"W5M0MpCehiHzreSzNTczkc9d\"?>\n"
        + ex.trimmingCharacters(in: .whitespacesAndNewlines)
        + "\n<?xpacket end=\"w\"?>\n"
}

func cmdOcr(_ args: [String]) {
    guard let path = args.first else {
        fputs("usage: birdmeta ocr <image>\n", stderr)
        exit(2)
    }
    let url = URL(fileURLWithPath: path)
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
          let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
        jsonLine(["ok": false, "path": path, "error": "cannot decode image"])
        exit(1)
    }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    request.recognitionLanguages = ["en-US"]
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    do {
        try handler.perform([request])
    } catch {
        jsonLine(["ok": false, "path": path, "error": "OCR failed: \(error)"])
        exit(1)
    }
    var lines: [[String: Any]] = []
    for obs in (request.results ?? []) {
        guard let cand = obs.topCandidates(1).first else { continue }
        let bb = obs.boundingBox
        lines.append([
            "text": cand.string,
            "confidence": Double(cand.confidence),
            "x": Double(bb.origin.x),
            "yTop": Double(1.0 - bb.origin.y - bb.height),
            "w": Double(bb.width),
            "h": Double(bb.height),
        ])
    }
    lines.sort { a, b in
        let ya = (a["yTop"] as? Double) ?? 0, yb = (b["yTop"] as? Double) ?? 0
        if abs(ya - yb) > 0.012 { return ya < yb }
        let xa = (a["x"] as? Double) ?? 0, xb = (b["x"] as? Double) ?? 0
        return xa < xb
    }
    jsonLine([
        "ok": true,
        "path": path,
        "width": cg.width,
        "height": cg.height,
        "lines": lines,
    ])
}

func cmdTag(_ args: [String]) {
    guard args.count >= 3 else {
        fputs("usage: birdmeta tag <src> <dst> <xmpFile>\n", stderr)
        exit(2)
    }
    let srcPath = args[0], dstPath = args[1], xmpPath = args[2]
    guard let srcData = FileManager.default.contents(atPath: srcPath) else {
        fputs("cannot read \(srcPath)\n", stderr); exit(1)
    }
    let dstURL = URL(fileURLWithPath: dstPath)
    try? FileManager.default.createDirectory(at: dstURL.deletingLastPathComponent(),
                                             withIntermediateDirectories: true)
    let isJPEG = srcData.count > 3 && srcData[0] == 0xFF && srcData[1] == 0xD8
    var mode = "copied"
    var outData = srcData
    if isJPEG, let xmp = FileManager.default.contents(atPath: xmpPath), !xmp.isEmpty {
        var packetData = xmp
        if let existing = existingXMPString(srcData), existing.contains("</rdf:RDF>"),
           let ours = String(data: xmp, encoding: .utf8) {
            packetData = Data(mergeXMP(existing: existing, ours: ours).utf8)
        }
        if let tagged = jpegWithXMP(srcData, xmp: packetData) {
            outData = tagged
            mode = "embedded-xmp"
        }
    }
    do {
        try outData.write(to: dstURL, options: .atomic)
        jsonLine(["ok": true, "dst": dstPath, "mode": mode, "bytes": outData.count])
    } catch {
        jsonLine(["ok": false, "dst": dstPath, "error": "\(error)"])
        exit(1)
    }
}

let args = Array(CommandLine.arguments.dropFirst())
guard let cmd = args.first else {
    fputs("usage: birdmeta <scan|thumb|tag> ...\n", stderr)
    exit(2)
}
switch cmd {
case "scan": cmdScan()
case "thumb": cmdThumb(Array(args.dropFirst()))
case "ocr": cmdOcr(Array(args.dropFirst()))
case "tag": cmdTag(Array(args.dropFirst()))
default:
    fputs("unknown command: \(cmd)\n", stderr)
    exit(2)
}
