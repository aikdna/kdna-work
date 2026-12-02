// Query the Finder handlers for already installed apps without opening a file.
import AppKit
import CryptoKit
import Foundation
import UniformTypeIdentifiers

let readerType = "private.kdna.judgment-asset"
let workspace = NSWorkspace.shared
let files = FileManager.default

struct InvalidInput: Error, CustomStringConvertible {
    let description: String
}

struct Application: Codable {
    let path: String
    let identifier: String
    let registered: Bool

    init(_ path: String) throws {
        let url = URL(fileURLWithPath: path).resolvingSymlinksInPath()
        guard let identifier = Bundle(url: url)?.bundleIdentifier else {
            throw InvalidInput(description: "No app bundle identifier at \(path)")
        }
        self.path = url.path
        self.identifier = identifier
        registered = workspace.urlsForApplications(withBundleIdentifier: identifier)
            .contains { $0.resolvingSymlinksInPath().path == url.path }
    }
}

struct FileHandlers: Codable {
    let contentType: String?
    let defaultApplication: String?
    let workOffered: Bool
    let readerOffered: Bool

    init(_ url: URL, work: Application, reader: Application) throws {
        contentType = try url.resourceValues(forKeys: [.contentTypeKey]).contentType?.identifier
        defaultApplication = workspace.urlForApplication(toOpen: url).flatMap {
            Bundle(url: $0)?.bundleIdentifier
        }
        let paths = workspace.urlsForApplications(toOpen: url).map { $0.resolvingSymlinksInPath().path }
        workOffered = paths.contains(work.path)
        readerOffered = paths.contains(reader.path)
    }
}

struct Asset: Codable {
    let path: String
    let sha256: String
    let original: FileHandlers
    let freshCopy: FileHandlers
}

struct Receipt: Codable {
    let macOS: String
    let work: Application
    let reader: Application
    let assets: [Asset]
}

func capture(work: Application, reader: Application, paths: [String]) throws -> Receipt {
    guard work.identifier != reader.identifier else {
        throw InvalidInput(description: "Supply separate Work and Reader apps.")
    }
    let temp = files.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    try files.createDirectory(at: temp, withIntermediateDirectories: false)
    defer { try? files.removeItem(at: temp) }

    let assets = try paths.enumerated().map { index, path in
        let original = URL(fileURLWithPath: path).resolvingSymlinksInPath()
        guard original.pathExtension.lowercased() == "kdna" else {
            throw InvalidInput(description: "Expected a .kdna asset at \(path)")
        }
        let data = try Data(contentsOf: original)
        let copy = temp.appendingPathComponent("asset-\(index).kdna")
        try data.write(to: copy)
        return Asset(
            path: original.path,
            sha256: SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined(),
            original: try FileHandlers(original, work: work, reader: reader),
            freshCopy: try FileHandlers(copy, work: work, reader: reader)
        )
    }
    return Receipt(macOS: ProcessInfo.processInfo.operatingSystemVersionString, work: work, reader: reader, assets: assets)
}

func verify(_ receipt: Receipt, baseline: Receipt) -> [String] {
    var problems: [String] = []
    if !receipt.work.registered || !receipt.reader.registered {
        problems.append("The supplied Work and Reader paths must both be registered with macOS.")
    }
    if receipt.reader.identifier != baseline.reader.identifier {
        problems.append("Use the same Reader installation for capture and verification.")
    }
    guard receipt.assets.map(\.sha256) == baseline.assets.map(\.sha256) else {
        return problems + ["Use the same .kdna asset bytes in the same order as the baseline."]
    }

    var sawReaderType = false
    for (asset, previous) in zip(receipt.assets, baseline.assets) {
        let pairs = [
            ("original", asset.original, previous.original),
            ("fresh copy", asset.freshCopy, previous.freshCopy),
        ]
        for (label, current, before) in pairs {
            let sample = "\(asset.path) (\(label))"
            if !current.workOffered {
                problems.append("Work is missing from Open With for \(sample).")
            }
            if current.contentType == readerType {
                sawReaderType = true
            }
            if (current.contentType == readerType || before.readerOffered) && !current.readerOffered {
                problems.append("Reader is missing from Open With for \(sample).")
            }
            if current.defaultApplication != before.defaultApplication {
                problems.append("The default application changed for \(sample).")
            }
        }
    }
    if !sawReaderType {
        problems.append("No sample resolved to the Reader's \(readerType) type.")
    }
    return problems
}

do {
    let args = Array(CommandLine.arguments.dropFirst())
    let isCapture = args.first == "--capture"
    let appStart = isCapture ? 1 : 2
    guard (isCapture || args.first == "--verify"), args.count >= appStart + 3 else {
        throw InvalidInput(description: "Usage: swift smoke_macos_kdna_open_with.swift (--capture | --verify BASELINE.json) WORK.app READER.app ASSET.kdna ...")
    }
    let receipt = try capture(
        work: Application(args[appStart]),
        reader: Application(args[appStart + 1]),
        paths: Array(args.dropFirst(appStart + 2))
    )
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
    print(String(decoding: try encoder.encode(receipt), as: UTF8.self))
    if !isCapture {
        let baseline = try JSONDecoder().decode(Receipt.self, from: Data(contentsOf: URL(fileURLWithPath: args[1])))
        let problems = verify(receipt, baseline: baseline)
        if !problems.isEmpty {
            throw InvalidInput(description: problems.joined(separator: "\n"))
        }
    }
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(EXIT_FAILURE)
}
