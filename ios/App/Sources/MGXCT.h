// Experiment: UI automation inside this app with XCTest from the Developer
// Disk Image (no WebDriverAgent). Everything is looked up at run time, and
// every call catches Objective-C exceptions so a failure is an error string.
#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

@interface MGXCT : NSObject
/// Load XCTest and its automation frameworks from /System/Developer. nil = OK.
+ (nullable NSString *)loadFrameworks;
/// Name the testmanagerd test session this process joins (the IDE side,
/// opened by the bridge). Call before loadFrameworks.
+ (void)useSession:(NSString *)sessionId;
/// Mark this process as a UI testing process. nil = OK.
+ (nullable NSString *)prepare;
/// Connect XCTest's daemon session and turn on automation mode (the phone
/// shows "Automation Running"). Blocks up to `timeout` s; call off the main
/// thread. nil = OK.
+ (nullable NSString *)startAutomation:(NSTimeInterval)timeout;
/// Type text into the focused field as XCTest does: any script, the input
/// method is bypassed, `speed` characters per second (XCTest's own 60 drops
/// characters in some apps). Blocks until done. nil = typed; "unknown: ..." =
/// sent with no answer in time (it may have been typed: never send it again);
/// anything else = not typed.
+ (nullable NSString *)typeText:(NSString *)text speed:(NSInteger)speed;
/// How deep the next tree reads go (0 = XCTest's default, unlimited). The phone
/// stops there, so a shallow read is also a faster one.
+ (void)setSnapshotDepth:(int)depth;
+ (int)snapshotDepth;
/// The app in front as XCTest's accessibility client sees it, in one ask:
/// {"pid": n, "bundle_id": "...", "how": ..., "active": [...], "pids": [...]} (this
/// app left out); only {"pids": [...]} (most recent first) when the daemon
/// session is not open to name them; nil when no answer in time.
+ (nullable NSDictionary *)frontApp:(NSTimeInterval)timeout;
/// Open a link with its default app through testmanagerd (works while this app
/// is in the background, iOS 16.4+). nil = opened.
+ (nullable NSString *)openURL:(NSString *)url timeout:(NSTimeInterval)timeout;
/// One hardware button press through XCTest (XCDeviceEvent: HID usage page,
/// usage, held `duration` s), as WebDriverAgent locks iOS 27 (page 0x0C usage
/// 0x30, 0.5 s). Needs automation started. nil = sent.
+ (nullable NSString *)deviceEventPage:(unsigned int)page usage:(unsigned int)usage duration:(double)duration;
/// SpringBoard's lock state: 1 locked, 0 unlocked, -1 unknown. Works with no
/// passcode set (WebDriverAgent reads the same notification).
+ (int)lockState;
/// The accessibility tree of an app: {type, label, identifier, value, title,
/// placeholder, frame {x,y,width,height}, enabled, selected, focused, children}.
+ (nullable NSDictionary *)treeOf:(NSString *)bundleId error:(NSString *_Nullable *_Nullable)error;
/// The same with a deadline, run on its own thread. An app that has not
/// answered an earlier read is not asked again until it does
/// ("app_unresponsive: ..."). At most 3000 nodes.
+ (nullable NSDictionary *)treeOf:(NSString *)bundleId timeout:(NSTimeInterval)timeout error:(NSString *_Nullable *_Nullable)error;
/// The first of `bundleIds` whose XCUIApplicationState is 4 (in front), asked on
/// a thread of its own with an overall deadline, so a slow answer never blocks
/// the caller (never call XCTest on the main thread: its replies need it).
/// nil = none in front or no answer in time.
+ (nullable NSString *)frontOf:(NSArray<NSString *> *)bundleIds timeout:(NSTimeInterval)timeout;
/// How the last event went out: "direct" (the record synthesized itself in
/// this process) or "daemon" (through testmanagerd).
+ (NSString *)lastPath;
/// The last XCTest failure raised on the main thread that was logged instead of
/// ending the app ("" = none).
+ (NSString *)lastSwallowedFailure;
/// How many of XCTest's idle waits were switched off when it loaded.
+ (int)idleWaitsSkipped;
/// Whether XCTest's shared daemon session was opened in this process (it can
/// be opened only once per process).
+ (BOOL)sessionOpened;
/// XCUIApplicationState of an app (4 = running in front), -1 on error.
+ (NSInteger)stateOf:(NSString *)bundleId error:(NSString *_Nullable *_Nullable)error;
@end

NS_ASSUME_NONNULL_END
