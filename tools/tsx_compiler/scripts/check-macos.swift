// Validate the scaled images and eight-frame cut in preview/export.test.mjs
// with the system decoders, independently of Skia and FFmpeg.
import AVFoundation
import Foundation
import ImageIO
import UniformTypeIdentifiers

struct PlaybackError: Error, CustomStringConvertible {
    let description: String
    init(_ message: String) { description = message }
}

func decode(_ asset: AVAsset, _ track: AVAssetTrack, _ settings: [String: Any],
            visit: (CMSampleBuffer) throws -> Void) async throws {
    let reader = try AVAssetReader(asset: asset)
    let output = AVAssetReaderTrackOutput(track: track, outputSettings: settings)
    guard reader.canAdd(output) else { throw PlaybackError("Unsupported decoder output") }
    #if compiler(>=6.2)
    if #available(macOS 26, *) {
        let provider = reader.outputProvider(for: output)
        try reader.start()
        while let sample = try await provider.next() {
            try sample.withUnsafeSampleBuffer { try visit($0) }
        }
    } else {
        try legacyDecode(reader, output, visit)
    }
    #else
    try legacyDecode(reader, output, visit)
    #endif
}

@available(macOS, deprecated: 27)
func legacyDecode(_ reader: AVAssetReader, _ output: AVAssetReaderTrackOutput,
                  _ visit: (CMSampleBuffer) throws -> Void) throws {
    reader.add(output)
    guard reader.startReading() else { throw reader.error ?? PlaybackError("Cannot start decoder") }
    while let sample = output.copyNextSampleBuffer() { try visit(sample) }
    guard reader.status == .completed else { throw reader.error ?? PlaybackError("Decoder stopped early") }
}

func checkImage(_ url: URL, type: UTType) throws {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let identifier = CGImageSourceGetType(source), identifier as String == type.identifier,
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
          image.width == 80, image.height == 48,
          let context = CGContext(data: nil, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else {
        throw PlaybackError("Expected an 80×48 \(type.identifier) image")
    }
    context.draw(image, in: CGRect(x: 0, y: 0, width: 1, height: 1))
    guard let rgba = context.data?.assumingMemoryBound(to: UInt8.self),
          Int(rgba[2]) - Int(rgba[0]) > 120, rgba[3] == 255 else {
        throw PlaybackError("Unexpected still image color")
    }
    print("ImageIO decoded \(type.identifier) at 80×48")
}

func checkMovie(_ url: URL) async throws {
    let asset = AVURLAsset(url: url)
    guard try await asset.load(.isPlayable),
          let video = try await asset.loadTracks(withMediaType: .video).first,
          let audio = try await asset.loadTracks(withMediaType: .audio).first else {
        throw PlaybackError("Expected a playable movie with both tracks")
    }

    var frames = 0
    try await decode(asset, video, [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA
    ]) { sample in
        guard let image = sample.imageBuffer, CVPixelBufferGetWidth(image) == 120,
              CVPixelBufferGetHeight(image) == 72,
              abs(sample.presentationTimeStamp.seconds - Double(frames) / 24) < 0.002 else {
            throw PlaybackError("Wrong dimensions or presentation time at frame \(frames)")
        }
        guard CVPixelBufferLockBaseAddress(image, .readOnly) == kCVReturnSuccess else {
            throw PlaybackError("Cannot lock decoded pixels")
        }
        defer { CVPixelBufferUnlockBaseAddress(image, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddress(image) else { throw PlaybackError("No pixel data") }
        let center = base.advanced(by: 36 * CVPixelBufferGetBytesPerRow(image) + 60 * 4)
            .assumingMemoryBound(to: UInt8.self)
        let redMinusBlue = Int(center[2]) - Int(center[0])
        guard frames < 4 ? redMinusBlue > 120 : redMinusBlue < -120 else {
            throw PlaybackError("Unexpected color at frame \(frames)")
        }
        frames += 1
    }
    guard frames == 8 else { throw PlaybackError("Decoded \(frames) of 8 frames") }

    var samples = 0
    var peaks = [0, 0]
    try await decode(asset, audio, [
        AVFormatIDKey: kAudioFormatLinearPCM, AVLinearPCMBitDepthKey: 16,
        AVLinearPCMIsFloatKey: false, AVLinearPCMIsNonInterleaved: false
    ]) { sample in
        guard let data = sample.dataBuffer, let description = sample.formatDescription,
              let format = CMAudioFormatDescriptionGetStreamBasicDescription(description),
              format.pointee.mChannelsPerFrame == 2, format.pointee.mSampleRate == 44100,
              sample.numSamples > 0, data.dataLength == 4 * sample.numSamples else {
            throw PlaybackError("Expected 44.1 kHz stereo PCM")
        }
        var pcm = [Int16](repeating: 0, count: data.dataLength / 2)
        let status = pcm.withUnsafeMutableBytes { bytes in
            CMBlockBufferCopyDataBytes(data, atOffset: 0, dataLength: data.dataLength, destination: bytes.baseAddress!)
        }
        guard status == noErr else { throw PlaybackError("Unable to read audio") }
        for (i, value) in pcm.enumerated() { peaks[i % 2] = max(peaks[i % 2], abs(Int(value))) }
        samples += sample.numSamples
    }
    guard abs(samples - 14700) <= 1 && peaks.allSatisfy({ $0 > 1000 }) else {
        throw PlaybackError("Wrong sample count or silent channel: \(samples) samples, peaks \(peaks)")
    }
    print("AVFoundation decoded \(frames) frames at 24 fps and \(samples) stereo samples")
}

do {
    guard CommandLine.arguments.count > 1 else { throw PlaybackError("Expected export fixtures") }
    for file in CommandLine.arguments.dropFirst() {
        let url = URL(fileURLWithPath: file)
        if let type = UTType(filenameExtension: url.pathExtension), type.conforms(to: .image) {
            try checkImage(url, type: type)
        } else {
            try await checkMovie(url)
        }
    }
} catch {
    FileHandle.standardError.write(Data("Mac playback failed: \(error)\n".utf8))
    exit(1)
}
