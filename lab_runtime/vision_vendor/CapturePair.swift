// AVFoundation identifies physical cameras by uniqueID, independent of their enumeration order.
import AVFoundation
import CoreImage
import Foundation

struct CameraError: LocalizedError {
    let message: String
    init(_ text: String) { message = text }
    var errorDescription: String? { message }
}

func devices() -> [AVCaptureDevice] {
    return AVCaptureDevice.DiscoverySession(
        deviceTypes: [.builtInWideAngleCamera, .externalUnknown],
        mediaType: .video, position: .unspecified
    ).devices
}

func emit(_ value: Any) throws {
    FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: value))
}

typealias Frame = (buffer: CVPixelBuffer, time: Double)
final class Stream: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let session = AVCaptureSession()
    let queue: DispatchQueue
    let lock = NSLock()
    var frame: Frame?
    var sampleCount = 0
    let live: Bool
    init(_ device: AVCaptureDevice, live: Bool) throws {
        self.live = live
        queue = DispatchQueue(label: "lab.capture." + device.uniqueID)
        super.init()
        session.beginConfiguration()
        let input = try AVCaptureDeviceInput(device: device)
        let output = AVCaptureVideoDataOutput()
        output.alwaysDiscardsLateVideoFrames = true
        output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
        guard session.canAddInput(input) else { throw CameraError("Camera input unavailable") }
        session.addInput(input)
        guard session.canAddOutput(output) else { throw CameraError("Camera output unavailable") }
        if live {
            if session.canSetSessionPreset(.hd1280x720) { session.sessionPreset = .hd1280x720 }
        } else {
            guard session.canSetSessionPreset(.hd1920x1080) else {
                throw CameraError("Camera cannot supply registered 1920x1080 frames")
            }
            session.sessionPreset = .hd1920x1080
        }
        session.addOutput(output)
        output.setSampleBufferDelegate(self, queue: queue)
        session.commitConfiguration()
    }
    func captureOutput(_ output: AVCaptureOutput, didOutput sample: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard let buffer = CMSampleBufferGetImageBuffer(sample) else { return }
        let t = CMSampleBufferGetPresentationTimeStamp(sample)
        guard let clock = session.masterClock, t.isValid else { return }
        let hostTime = CMSyncConvertTime(t, from: clock, to: CMClockGetHostTimeClock()).seconds
        let now = CMClockGetTime(CMClockGetHostTimeClock()).seconds
        guard now - hostTime >= -0.02, now - hostTime < 0.5,
              live || (CVPixelBufferGetWidth(buffer) == 1920 && CVPixelBufferGetHeight(buffer) == 1080) else { return }
        lock.lock()
        sampleCount += 1
        if sampleCount >= 4 { frame = (buffer, hostTime) }
        lock.unlock()
    }
    func current() -> Frame? {
        lock.lock()
        defer { lock.unlock() }
        return frame
    }
}

func main() throws {
    let args = Array(CommandLine.arguments.dropFirst())
    if args == ["list"] {
        try emit(devices().map { ["id": $0.uniqueID, "name": $0.localizedName] })
        return
    }
    let live = args.count == 3 && args[0] == "live"
    guard live || (args.count == 4 && args[0] == "capture"), args[1] != args[2] else {
        throw CameraError("Use list, capture with two camera IDs and a directory, or live with two camera IDs")
    }
    if AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined {
        let done = DispatchSemaphore(value: 0)
        AVCaptureDevice.requestAccess(for: .video) { _ in done.signal() }
        _ = done.wait(timeout: .now() + 20)
    }
    guard AVCaptureDevice.authorizationStatus(for: .video) == .authorized else { throw CameraError("Camera access unavailable") }
    let available = devices()
    let streams = try args[1...2].map { id -> Stream in
        guard let camera = available.first(where: { $0.uniqueID == id }) else { throw CameraError("Registered camera missing: " + id) }
        return try Stream(camera, live: live)
    }
    defer { streams.forEach { $0.session.stopRunning() } }
    streams.forEach { $0.session.startRunning() }
    if live {
        let context = CIContext()
        let rgb = CGColorSpaceCreateDeviceRGB()
        var last = [Double](repeating: 0, count: 2)
        var until = ProcessInfo.processInfo.systemUptime + 8
        while ProcessInfo.processInfo.systemUptime < until {
            let frames = streams.compactMap { $0.current() }
            if frames.count == 2 && frames[0].time > last[0] && frames[1].time > last[1] {
                for (index, frame) in frames.enumerated() {
                    let image = CIImage(cvPixelBuffer: frame.buffer)
                    guard let jpeg = context.jpegRepresentation(of: image, colorSpace: rgb, options: [:])
                        else { throw CameraError("Video encoding failed") }
                    var count = UInt32(jpeg.count).littleEndian
                    FileHandle.standardOutput.write(Data(bytes: &count, count: 4))
                    FileHandle.standardOutput.write(jpeg)
                    last[index] = frame.time
                }
                until = ProcessInfo.processInfo.systemUptime + 8
            } else {
                Thread.sleep(forTimeInterval: 0.002)
            }
        }
        throw CameraError("No new frames from both cameras")
    }
    let deadline = ProcessInfo.processInfo.systemUptime + 5
    while ProcessInfo.processInfo.systemUptime < deadline {
        let frames = streams.compactMap { $0.current() }
        let now = CMClockGetTime(CMClockGetHostTimeClock()).seconds
        if frames.count == 2, abs(frames[0].time - frames[1].time) <= 0.1,
           frames.allSatisfy({ now - $0.time < 0.5 }) {
            let epochOffset = Date().timeIntervalSince1970 - now
            let context = CIContext()
            for (i, frame) in frames.enumerated() {
                let url = URL(fileURLWithPath: args[3]).appendingPathComponent("camera-\(i + 1).png")
                try context.writePNGRepresentation(of: CIImage(cvPixelBuffer: frame.buffer), to: url,
                    format: .RGBA8, colorSpace: CGColorSpaceCreateDeviceRGB())
            }
            try emit(["frame_times": frames.map { $0.time + epochOffset }])
            return
        }
        Thread.sleep(forTimeInterval: 0.01)
    }
    throw CameraError("Failed to obtain a fresh synchronized Full HD pair")
}

do { try main() } catch {
    FileHandle.standardError.write(Data(error.localizedDescription.utf8))
    exit(1)
}
