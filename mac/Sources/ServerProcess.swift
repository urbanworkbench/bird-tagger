import Foundation

enum ServerError: LocalizedError {
    case pythonMissing
    case resourceMissing(String)
    case exitedEarly(String)

    var errorDescription: String? {
        switch self {
        case .pythonMissing:
            return "Python 3 was not found. Install the Xcode command-line tools (xcode-select --install) or Python 3 from python.org, then reopen Bird Tagger."
        case .resourceMissing(let name):
            return "The app bundle is missing its \(name) files. Rebuild the app with mac/build.sh."
        case .exitedEarly(let detail):
            let tail = detail.trimmingCharacters(in: .whitespacesAndNewlines)
            return "The local Bird Tagger server stopped before it was ready." + (tail.isEmpty ? "" : "\n\n\(tail.suffix(600))")
        }
    }
}

final class ServerProcess {
    private let lock = NSLock()
    private var process: Process?
    private var outPipe: Pipe?
    private var errPipe: Pipe?
    private var outputBuffer = ""
    private var errorBuffer = ""
    private var didStart = false
    private var completion: ((Result<URL, Error>) -> Void)?

    static var supportDirectory: URL {
        let fm = FileManager.default
        if let override = ProcessInfo.processInfo.environment["BIRD_TAGGER_SUPPORT_DIR"], !override.isEmpty {
            let url = URL(fileURLWithPath: override, isDirectory: true)
            try? fm.createDirectory(at: url, withIntermediateDirectories: true)
            return url
        }
        let base = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? fm.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support", isDirectory: true)
        let dir = base.appendingPathComponent("RevyBirdr Bird Tagger", isDirectory: true)
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    init() throws {
        try Self.prepareWorkingDirectory()
    }

    static func prepareWorkingDirectory() throws {
        let fm = FileManager.default
        guard let resources = Bundle.main.resourceURL else {
            throw ServerError.resourceMissing("resources")
        }
        let support = supportDirectory
        for name in ["app", "tools"] {
            let src = resources.appendingPathComponent(name, isDirectory: true)
            let dst = support.appendingPathComponent(name, isDirectory: true)
            guard fm.fileExists(atPath: src.path) else { throw ServerError.resourceMissing(name) }
            if fm.fileExists(atPath: dst.path) {
                try fm.removeItem(at: dst)
            }
            try fm.copyItem(at: src, to: dst)
        }
        let bin = support.appendingPathComponent("tools/bin/birdmeta")
        if fm.fileExists(atPath: bin.path) {
            try? fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: bin.path)
        }
        let config = support.appendingPathComponent("config.json")
        if !fm.fileExists(atPath: config.path) {
            let bundled = resources.appendingPathComponent("config.json")
            if fm.fileExists(atPath: bundled.path) {
                try fm.copyItem(at: bundled, to: config)
            } else {
                let defaults: [String: Any] = [
                    "incomingDir": "~/Pictures",
                    "ebirdDir": "~/Downloads",
                    "port": 8765,
                    "burstGapSeconds": 120,
                    "burstLocationJumpMeters": 800,
                    "checklistWindowMinutes": 240,
                    "gpsRadiusKm": 8,
                    "thumbSize": 480,
                    "previewSize": 1600
                ]
                let data = try JSONSerialization.data(withJSONObject: defaults, options: [.prettyPrinted, .sortedKeys])
                try data.write(to: config)
            }
        }
    }

    static func findPython() -> URL? {
        let fm = FileManager.default
        var candidates: [String] = []
        if let resources = Bundle.main.resourceURL {
            candidates.append(resources.appendingPathComponent("python/bin/python3").path)
        }
        candidates += [
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
            "/usr/bin/python3"
        ]
        for path in candidates where fm.isExecutableFile(atPath: path) {
            return URL(fileURLWithPath: path)
        }
        let envPath = ProcessInfo.processInfo.environment["PATH"] ?? ""
        for dir in envPath.split(separator: ":") {
            let path = "\(dir)/python3"
            if fm.isExecutableFile(atPath: path) { return URL(fileURLWithPath: path) }
        }
        return nil
    }

    func start(completion: @escaping (Result<URL, Error>) -> Void) {
        guard let python = Self.findPython() else {
            completion(.failure(ServerError.pythonMissing))
            return
        }
        let support = Self.supportDirectory
        let proc = Process()
        proc.currentDirectoryURL = support
        proc.executableURL = python
        proc.arguments = ["-B", "tools/serve.py", "--port", "0"]
        var env = ProcessInfo.processInfo.environment
        let extraPath = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PATH"] = extraPath + ":" + (env["PATH"] ?? "")
        env["PYTHONUNBUFFERED"] = "1"
        proc.environment = env

        let out = Pipe()
        let err = Pipe()
        proc.standardOutput = out
        proc.standardError = err

        self.lock.lock()
        self.completion = completion
        self.lock.unlock()

        out.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let text = String(data: data, encoding: .utf8) else { return }
            self?.consume(output: text)
        }
        err.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let text = String(data: data, encoding: .utf8) else { return }
            self?.consume(error: text)
        }
        proc.terminationHandler = { [weak self] _ in
            guard let self = self else { return }
            self.lock.lock()
            let started = self.didStart
            let detail = self.errorBuffer.isEmpty ? self.outputBuffer : self.errorBuffer
            let callback = started ? nil : self.completion
            self.completion = nil
            self.lock.unlock()
            if !started, let callback = callback {
                DispatchQueue.main.async { callback(.failure(ServerError.exitedEarly(detail))) }
            }
        }
        self.process = proc
        self.outPipe = out
        self.errPipe = err
        do {
            try proc.run()
        } catch {
            completion(.failure(error))
        }
    }

    private func consume(output text: String) {
        var readyURL: URL?
        lock.lock()
        outputBuffer += text
        if outputBuffer.count > 8000 { outputBuffer = String(outputBuffer.suffix(8000)) }
        if !didStart {
            for line in outputBuffer.split(separator: "\n", omittingEmptySubsequences: false) {
                let value = String(line).trimmingCharacters(in: .whitespacesAndNewlines)
                if value.hasPrefix("READY "), let url = URL(string: String(value.dropFirst(6))) {
                    didStart = true
                    readyURL = url
                    break
                }
            }
        }
        let callback = readyURL != nil ? completion : nil
        if readyURL != nil { completion = nil }
        lock.unlock()
        if let url = readyURL, let callback = callback {
            DispatchQueue.main.async { callback(.success(url)) }
        }
    }

    private func consume(error text: String) {
        lock.lock()
        errorBuffer += text
        if errorBuffer.count > 8000 { errorBuffer = String(errorBuffer.suffix(8000)) }
        lock.unlock()
    }

    func stop() {
        outPipe?.fileHandleForReading.readabilityHandler = nil
        errPipe?.fileHandleForReading.readabilityHandler = nil
        if let proc = process, proc.isRunning {
            proc.terminate()
        }
        process = nil
    }
}
