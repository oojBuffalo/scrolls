import Foundation
import SQLite3

/// Placeholder until the snapshot reader lands.
public enum ScrollsCore {
    public static var sqliteVersion: String { String(cString: sqlite3_libversion()) }
}
