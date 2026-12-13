import Foundation
import Testing
@testable import ScrollsCore

@Suite struct SnapshotInstallerTests {
    @Test func validateReadsMetaAndThrowsTypedErrors() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let good = TestSnapshot.make(in: directory)
        let meta = try await SnapshotInstaller.validate(at: good)
        #expect(meta.itemCount == 10)

        var newer = TestSnapshot.Options()
        newer.userVersion = 9
        let future = TestSnapshot.make(in: directory, name: "future.scrollsnap", options: newer)
        await #expect(throws: SnapshotError.newerThanApp(snapshotVersion: 9, supportedVersion: 1)) {
            _ = try await SnapshotInstaller.validate(at: future)
        }
        let junk = directory.appendingPathComponent("junk.scrollsnap")
        try "nope".write(to: junk, atomically: true, encoding: .utf8)
        do { _ = try await SnapshotInstaller.validate(at: junk); Issue.record("accepted junk") } catch let error as SnapshotError {
            guard case .notASnapshot = error else { Issue.record("got \(error)"); return }
        }
    }

    @Test func installCopiesIntoPlaceAndLeavesSourceAlone() async throws {
        let source = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), name: "incoming.scrollsnap")
        let destination = TestSnapshot.scratchDirectory().appendingPathComponent("Library/current.scrollsnap")
        let meta = try await SnapshotInstaller.install(from: source, to: destination)
        #expect(meta.itemCount == 10)
        #expect(try Data(contentsOf: destination) == Data(contentsOf: source))
        #expect(FileManager.default.fileExists(atPath: source.path))
        let leftovers = try FileManager.default.contentsOfDirectory(atPath: destination.deletingLastPathComponent().path)
        #expect(leftovers == ["current.scrollsnap"])
    }

    @Test func installationCannotLeaveALinkToThePickedFile() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let picked = TestSnapshot.make(in: directory)
        let link = directory.appendingPathComponent("link.scrollsnap")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: picked)
        let installed = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), name: "current.scrollsnap")
        let prior = try Data(contentsOf: installed)

        await #expect(throws: SnapshotError.self) {
            try await SnapshotInstaller.install(from: link, to: installed)
        }
        try FileManager.default.removeItem(at: picked)
        #expect(try Data(contentsOf: installed) == prior)
    }

    @Test func installationLeavesADirectoryAtTheDestinationUntouched() async throws {
        let destination = TestSnapshot.scratchDirectory().appendingPathComponent("current.scrollsnap")
        try FileManager.default.createDirectory(at: destination, withIntermediateDirectories: true)
        let notes = destination.appendingPathComponent("notes")
        try Data("keep".utf8).write(to: notes)
        let source = TestSnapshot.make(in: TestSnapshot.scratchDirectory())
        await #expect(throws: SnapshotError.self) {
            try await SnapshotInstaller.install(from: source, to: destination)
        }
        #expect(try Data(contentsOf: notes) == Data("keep".utf8))
    }

    @Test func installationLeavesASymbolicLinkAtTheDestinationUntouched() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let destination = directory.appendingPathComponent("current.scrollsnap")
        let other = TestSnapshot.make(in: directory, name: "other.scrollsnap")
        let prior = try Data(contentsOf: other)
        let manager = FileManager.default
        try manager.createSymbolicLink(at: destination, withDestinationURL: other)

        let source = TestSnapshot.make(in: TestSnapshot.scratchDirectory())
        await #expect(throws: SnapshotError.self) {
            try await SnapshotInstaller.install(from: source, to: destination)
        }
        #expect(try manager.destinationOfSymbolicLink(atPath: destination.path) == other.path)
        #expect(try Data(contentsOf: other) == prior)
    }

    @Test func installReplacesAnExistingSnapshot() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let destination = TestSnapshot.make(in: directory, name: "current.scrollsnap")
        var options = TestSnapshot.Options()
        options.items = Array(TestSnapshot.standardItems.prefix(3))
        options.events = []
        options.meta["item_count"] = "3"
        options.meta["event_count"] = "0"
        let newer = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), name: "new.scrollsnap", options: options)
        let meta = try await SnapshotInstaller.install(from: newer, to: destination)
        #expect(meta.itemCount == 3)
        #expect(try await SnapshotStore(url: destination).count(ItemQuery()) == 3)
        #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path) == ["current.scrollsnap"])
    }

    @Test func badCandidateNeverDestroysTheCurrentSnapshot() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let destination = TestSnapshot.make(in: directory, name: "current.scrollsnap")
        let before = try Data(contentsOf: destination)

        let junk = TestSnapshot.scratchDirectory().appendingPathComponent("junk.scrollsnap")
        try "this is not a database".write(to: junk, atomically: true, encoding: .utf8)
        var newerOptions = TestSnapshot.Options()
        newerOptions.userVersion = 5
        let newer = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), name: "newer.scrollsnap", options: newerOptions)
        let missing = TestSnapshot.scratchDirectory().appendingPathComponent("missing.scrollsnap")

        for candidate in [junk, newer, missing] {
            await #expect(throws: (any Error).self) { _ = try await SnapshotInstaller.install(from: candidate, to: destination) }
            #expect(try Data(contentsOf: destination) == before)
            #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path) == ["current.scrollsnap"])
        }
        #expect(try await SnapshotStore(url: destination).meta().itemCount == 10)
    }

    /// A snapshot with enough long rows that its b-tree has many interior pages.
    private func bulkOptions() -> TestSnapshot.Options {
        var options = TestSnapshot.Options()
        let filler = String(repeating: "lorem ipsum dolor sit amet ", count: 80)
        options.items = (0..<200).map { index in
            TestSnapshot.Item(
                id: String(format: "b%03d", index), url: "https://e.com/\(index)", title: "Row \(index)",
                savedAt: String(format: "2026-03-01T00:%02d:%02d+00:00", index / 60, index % 60), extractedText: filler)
        }
        options.events = []
        options.meta["item_count"] = "200"
        options.meta["event_count"] = "0"
        return options
    }

    @Test func interiorDamageIsRejectedAndTheGoodSnapshotKept() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let destination = TestSnapshot.make(in: directory, name: "current.scrollsnap")
        let before = try Data(contentsOf: destination)
        let sourceDirectory = TestSnapshot.scratchDirectory()
        let damaged = TestSnapshot.make(in: sourceDirectory, name: "damaged.scrollsnap", options: bulkOptions())
        var bytes = try Data(contentsOf: damaged)
        let pageSize = 4096
        #expect(bytes.count > 20 * pageSize)
        // Stamp every other page past the schema pages, whichever b-tree owns them.
        for page in stride(from: 6, to: bytes.count / pageSize, by: 2) {
            let start = page * pageSize
            bytes.replaceSubrange(start..<(start + pageSize), with: Data(repeating: 0xAB, count: pageSize))
        }
        try bytes.write(to: damaged)
        await #expect(throws: SnapshotError.self) { _ = try await SnapshotInstaller.validate(at: damaged) }
        await #expect(throws: SnapshotError.self) { _ = try await SnapshotInstaller.install(from: damaged, to: destination) }
        #expect(try Data(contentsOf: destination) == before)
        #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path) == ["current.scrollsnap"])
    }

    @Test func metaCountsMustMatchTheTables() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let destination = TestSnapshot.make(in: directory, name: "current.scrollsnap")
        let before = try Data(contentsOf: destination)
        var fewerItems = TestSnapshot.Options()
        fewerItems.meta["item_count"] = "11"  // meta claims one more than the file holds
        var fewerEvents = TestSnapshot.Options()
        fewerEvents.meta["event_count"] = "8"
        for options in [fewerItems, fewerEvents] {
            let candidate = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), name: "partial.scrollsnap", options: options)
            do { _ = try await SnapshotInstaller.install(from: candidate, to: destination); Issue.record("accepted a count mismatch") } catch let error as SnapshotError {
                guard case .notASnapshot = error else { Issue.record("got \(error)"); return }
            }
            #expect(try Data(contentsOf: destination) == before)
        }
    }

    @Test func missingRequiredMetaKeysAreRejected() async throws {
        for key in ["format_version", "item_count", "event_count", "exported_at"] {
            var options = TestSnapshot.Options()
            options.meta[key] = nil
            let candidate = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), options: options)
            do { _ = try await SnapshotInstaller.validate(at: candidate); Issue.record("accepted a snapshot without \(key)") } catch let error as SnapshotError {
                guard case .notASnapshot(let reason) = error else { Issue.record("got \(error)"); return }
                #expect(reason.contains(key))
            }
        }
    }

    @Test func structurallyWrongSnapshotIsRejectedAndTheGoodSnapshotKept() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let destination = TestSnapshot.make(in: directory, name: "current.scrollsnap")
        let before = try Data(contentsOf: destination)
        // Right header, right table names, wrong columns and an empty meta.
        let hollow = TestSnapshot.scratchDirectory().appendingPathComponent("hollow.scrollsnap")
        TestSnapshot.makeHollow(at: hollow)
        await #expect(throws: SnapshotError.self) { _ = try await SnapshotInstaller.validate(at: hollow) }
        await #expect(throws: SnapshotError.self) { _ = try await SnapshotInstaller.install(from: hollow, to: destination) }
        #expect(try Data(contentsOf: destination) == before)
        #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path) == ["current.scrollsnap"])
    }

    @Test func staleStagingFilesAreSweptOnInstall() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let destination = directory.appendingPathComponent("current.scrollsnap")
        let orphan = directory.appendingPathComponent(".incoming-\(UUID().uuidString).scrollsnap")
        try Data(repeating: 1, count: 64).write(to: orphan)
        let source = TestSnapshot.make(in: TestSnapshot.scratchDirectory(), name: "incoming.scrollsnap")
        _ = try await SnapshotInstaller.install(from: source, to: destination)
        #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path) == ["current.scrollsnap"])
        // A failed install sweeps them too, and leaves unrelated files alone.
        try Data(repeating: 1, count: 64).write(to: orphan)
        let keep = directory.appendingPathComponent("notes.txt")
        try "keep".write(to: keep, atomically: true, encoding: .utf8)
        let missing = TestSnapshot.scratchDirectory().appendingPathComponent("missing.scrollsnap")
        await #expect(throws: (any Error).self) { _ = try await SnapshotInstaller.install(from: missing, to: destination) }
        #expect(try FileManager.default.contentsOfDirectory(atPath: directory.path).sorted() == ["current.scrollsnap", "notes.txt"])
    }

    @Test func stagingCleanupPreservesUnrelatedFilesAndDirectories() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let destination = directory.appendingPathComponent("current.scrollsnap")
        let notes = directory.appendingPathComponent(".incoming-notes.txt")
        let folder = directory.appendingPathComponent(".incoming-\(UUID().uuidString).scrollsnap")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
        let saved = folder.appendingPathComponent("saved.txt")
        for file in [notes, saved] {
            try Data("keep".utf8).write(to: file)
        }
        let source = TestSnapshot.make(in: TestSnapshot.scratchDirectory())
        try await SnapshotInstaller.install(from: source, to: destination)
        for file in [notes, saved] {
            #expect(try Data(contentsOf: file) == Data("keep".utf8))
        }
    }

    @Test func installingTheDestinationOntoItselfIsANoOp() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let destination = TestSnapshot.make(in: directory, name: "current.scrollsnap")
        let before = try Data(contentsOf: destination)
        _ = try await SnapshotInstaller.install(from: destination, to: destination)
        #expect(try Data(contentsOf: destination) == before)
    }

    @Test func onlyAByteIdenticalCopyCountsAsTheInstalledSnapshot() async throws {
        let directory = TestSnapshot.scratchDirectory()
        let installed = directory.appendingPathComponent("installed.scrollsnap")
        let source = TestSnapshot.make(in: directory, name: "source.scrollsnap")
        try await SnapshotInstaller.install(from: source, to: installed)
        #expect(SnapshotInstaller.isIdenticalCopy(source, of: installed))
        // Same exported_at to the second, different content: not a copy.
        var options = TestSnapshot.Options()
        options.items.removeLast()
        let sibling = TestSnapshot.make(in: directory, name: "sibling.scrollsnap", options: options)
        let installedMeta = try await SnapshotInstaller.validate(at: installed)
        let siblingMeta = try await SnapshotStore(url: sibling).meta()
        #expect(siblingMeta.exportedAt == installedMeta.exportedAt)
        #expect(!SnapshotInstaller.isIdenticalCopy(sibling, of: installed))
        #expect(!SnapshotInstaller.isIdenticalCopy(directory.appendingPathComponent("absent.scrollsnap"), of: installed))
    }

    @Test func newestCandidatePicksTheLatestSnapshotFile() throws {
        let directory = TestSnapshot.scratchDirectory()
        #expect(SnapshotInstaller.newestCandidate(in: directory) == nil)
        let old = TestSnapshot.make(in: directory, name: "old.scrollsnap")
        let new = TestSnapshot.make(in: directory, name: "new.SCROLLSNAP")
        let other = directory.appendingPathComponent("newer.txt")
        try "x".write(to: other, atomically: true, encoding: .utf8)
        try FileManager.default.createDirectory(at: directory.appendingPathComponent("dir.scrollsnap"), withIntermediateDirectories: false)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSince1970: 1_000)], ofItemAtPath: old.path)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSince1970: 2_000)], ofItemAtPath: new.path)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSince1970: 3_000)], ofItemAtPath: other.path)
        #expect(SnapshotInstaller.newestCandidate(in: directory)?.lastPathComponent == "new.SCROLLSNAP")
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSince1970: 4_000)], ofItemAtPath: old.path)
        #expect(SnapshotInstaller.newestCandidate(in: directory)?.lastPathComponent == "old.scrollsnap")
        #expect(SnapshotInstaller.newestCandidate(in: directory.appendingPathComponent("absent")) == nil)
    }
}

@Suite struct JSONValueTests {
    @Test func parsesAndAccessesLeniently() throws {
        let value = try #require(JSONValue(jsonString: "{\"a\":[1,2.5,\"x\",null,true],\"b\":{\"c\":\"d\"}}"))
        #expect(value["a"]?.arrayValue?.count == 5)
        #expect(value["a"]?.arrayValue?[0].intValue == 1)
        #expect(value["a"]?.arrayValue?[1].doubleValue == 2.5)
        #expect(value["b"]?["c"]?.stringValue == "d")
        #expect(value["a"]?.arrayValue?[4].boolValue == true)
        #expect(JSONValue(jsonString: "nope") == nil)
        #expect(JSONValue(jsonString: "\"s\"") == .string("s"))
        let round = try JSONDecoder().decode(JSONValue.self, from: JSONEncoder().encode(value))
        #expect(round == value)
        #expect(value["b"]?.displayText == "c: d")
    }
}
