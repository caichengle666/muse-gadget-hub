import Foundation

/// Hands out one result: the work's or the deadline's, whichever comes first.
final class DeadlineBox<T>: @unchecked Sendable {
    private let lock = NSLock()
    private var waiter: CheckedContinuation<T?, Never>?

    init(_ waiter: CheckedContinuation<T?, Never>) { self.waiter = waiter }

    func resume(_ value: T?) {
        lock.lock()
        let w = waiter
        waiter = nil
        lock.unlock()
        w?.resume(returning: value)
    }
}

/// Wait for `work` at most `seconds`: nil when it did not finish in time. The
/// work is not stopped (a blocked XCTest call cannot be), only no longer
/// waited for, so the caller can answer Muse and keep the link alive.
func withDeadline<T>(_ seconds: Double, _ work: @escaping @Sendable () async -> T) async -> T? {
    await withCheckedContinuation { (c: CheckedContinuation<T?, Never>) in
        let box = DeadlineBox<T>(c)
        let timer = Task {
            try? await Task.sleep(nanoseconds: UInt64(max(0.1, seconds) * 1_000_000_000))
            box.resume(nil)
        }
        Task {
            let value = await work()
            box.resume(value)
            timer.cancel()
        }
    }
}

/// Command parameters handed to a task (JSON values only, never changed).
final class ParamBox: @unchecked Sendable {
    let params: [String: Any]
    init(_ params: [String: Any]) { self.params = params }
}
