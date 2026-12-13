import Foundation
import SQLite3

/// SQLite's "copy this text" destructor sentinel (the C macro is not imported).
let SQLITE_TRANSIENT = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

/// A value bound to a `?` placeholder.
enum SQLBinding {
    case null
    case int(Int)
    case text(String)
}

/// One result row, valid only inside the `rows` mapping closure.
struct SQLRow {
    let statement: OpaquePointer

    func isNull(_ column: Int32) -> Bool {
        sqlite3_column_type(statement, column) == SQLITE_NULL
    }

    /// The column's text, byte-exact: an embedded NUL does not end it.
    func text(_ column: Int32) -> String? {
        guard !isNull(column), let bytes = sqlite3_column_text(statement, column) else { return nil }
        // Call `column_bytes` after `column_text`, as SQLite documents, so the length matches the UTF-8.
        let count = Int(sqlite3_column_bytes(statement, column))
        return String(decoding: UnsafeBufferPointer(start: bytes, count: count), as: UTF8.self)
    }

    func string(_ column: Int32) -> String { text(column) ?? "" }

    func int(_ column: Int32) -> Int { Int(sqlite3_column_int64(statement, column)) }
}

/// A thin, read-only wrapper over one `sqlite3` handle.
///
/// Not `Sendable`: the owning actor is its only user. The handle closes in
/// `deinit`, so a failed validation cannot leak it.
final class SQLiteDatabase {
    private var handle: OpaquePointer?

    /// Opens `url` read-only and immutable, so SQLite never creates journal files.
    init(readOnlyAt url: URL) throws {
        let uri = "file:" + Self.percentEncode(url.standardizedFileURL.path) + "?immutable=1"
        var opened: OpaquePointer?
        let code = sqlite3_open_v2(uri, &opened, SQLITE_OPEN_READONLY | SQLITE_OPEN_URI, nil)
        guard code == SQLITE_OK, let opened else {
            let reason = opened.map { String(cString: sqlite3_errmsg($0)) } ?? "SQLite error \(code)"
            sqlite3_close(opened)
            throw SnapshotError.cannotOpen(reason: reason)
        }
        handle = opened
    }

    deinit {
        sqlite3_close(handle)
    }

    private static func percentEncode(_ path: String) -> String {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-._~/")
        return path.addingPercentEncoding(withAllowedCharacters: allowed) ?? path
    }

    /// Prepares `sql`, binds `binds`, steps to completion and maps each row.
    ///
    /// The statement is finalized on every path.
    func rows<T>(_ sql: String, _ binds: [SQLBinding] = [], _ map: (SQLRow) throws -> T) throws -> [T] {
        var statement: OpaquePointer?
        let prepared = sqlite3_prepare_v2(handle, sql, -1, &statement, nil)
        defer { sqlite3_finalize(statement) }
        guard prepared == SQLITE_OK, let statement else { throw error(prepared) }
        for (offset, binding) in binds.enumerated() {
            let index = Int32(offset + 1)
            let code: Int32
            switch binding {
            case .null: code = sqlite3_bind_null(statement, index)
            case .int(let value): code = sqlite3_bind_int64(statement, index, Int64(value))
            case .text(let value): code = Self.bindText(statement, index, value)
            }
            guard code == SQLITE_OK else { throw error(code) }
        }
        var out: [T] = []
        while true {
            let step = sqlite3_step(statement)
            if step == SQLITE_ROW {
                out.append(try map(SQLRow(statement: statement)))
            } else if step == SQLITE_DONE {
                return out
            } else {
                throw error(step)
            }
        }
    }

    /// Binds `value` by its UTF-8 byte length, so an embedded NUL does not truncate it.
    static func bindText(_ statement: OpaquePointer, _ index: Int32, _ value: String) -> Int32 {
        // An empty buffer may have no base address, which SQLite would bind as NULL.
        if value.isEmpty { return sqlite3_bind_text(statement, index, "", 0, SQLITE_TRANSIENT) }
        var value = value
        return value.withUTF8 { bytes in
            bytes.withMemoryRebound(to: CChar.self) {
                sqlite3_bind_text(statement, index, $0.baseAddress, Int32($0.count), SQLITE_TRANSIENT)
            }
        }
    }

    /// The first value of the first row, or `nil` when there are no rows.
    func scalar<T>(_ sql: String, _ binds: [SQLBinding] = [], _ map: (SQLRow) throws -> T) throws -> T? {
        try rows(sql, binds, map).first
    }

    private func error(_ code: Int32) -> SnapshotError {
        let message = handle.map { String(cString: sqlite3_errmsg($0)) } ?? "SQLite error \(code)"
        if code == SQLITE_NOTADB || code == SQLITE_CORRUPT {
            return .notASnapshot(reason: message)
        }
        return .queryFailed(reason: message)
    }
}
