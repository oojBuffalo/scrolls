// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "ScrollsCore",
    platforms: [.iOS(.v18), .macOS(.v15)],
    products: [
        .library(name: "ScrollsCore", targets: ["ScrollsCore"]),
    ],
    targets: [
        .target(name: "ScrollsCore"),
        .testTarget(
            name: "ScrollsCoreTests",
            dependencies: ["ScrollsCore"],
            resources: [.copy("Fixtures")]
        ),
    ]
)
