// Experiment: UI automation inside this app with XCTest from the Developer
// Disk Image (no WebDriverAgent). Everything is looked up at run time, and
// every call catches Objective-C exceptions so a failure is an error string.
#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>

NS_ASSUME_NONNULL_BEGIN

@interface MGXCT : NSObject
/// Load XCTest and its automation frameworks from /System/Developer. nil = OK.
+ (nullable NSString *)loadFrameworks;
/// Name the testmanagerd test session this process joins (the IDE side,
/// opened by the bridge). Call before loadFrameworks.
+ (void)useSession:(NSString *)sessionId;
/// Mark this process as a UI testing process. nil = OK.
+ (nullable NSString *)prepare;
/// Connect XCTest's daemon session only (no automation mode, no banner): the
/// accessibility client's requests (active apps, trees) need it, or testmanagerd
/// answers "Not authorized for performing UI testing actions". nil = OK.
+ (nullable NSString *)openSession:(NSTimeInterval)timeout;
/// Connect XCTest's daemon session and turn on automation mode (the phone
/// shows "Automation Running"). Blocks up to `timeout` s; call off the main
/// thread. nil = OK.
+ (nullable NSString *)startAutomation:(NSTimeInterval)timeout;
/// An enable is still waiting for iOS (most likely the passcode prompt).
+ (BOOL)automationPending;
/// Type text into the focused field as XCTest does: any script, the input
/// method is bypassed, `speed` characters per second (XCTest's own 60 drops
/// characters in some apps). Blocks until done. nil = typed; "unknown: ..." =
/// sent with no answer in time (it may have been typed: never send it again);
/// anything else = not typed.
+ (nullable NSString *)typeText:(NSString *)text speed:(NSInteger)speed;
/// The same, giving up waiting after `timeout` s ("unknown: ..."). Refused at
/// once ("busy: ...") while an earlier event is still on its way.
+ (nullable NSString *)typeText:(NSString *)text speed:(NSInteger)speed timeout:(NSTimeInterval)timeout NS_SWIFT_NAME(typeText(_:speed:timeout:));
/// A tap at `point` (screen points) through XCTest, works while this app is in
/// the background. Needs automation started. nil = sent.
+ (nullable NSString *)tapAt:(CGPoint)point NS_SWIFT_NAME(tap(at:));
/// Below 27: `point` already in the event's space (Orient.eventPoint), the record built
/// with `orientation` (Orient.recordOrientation). No conversion here.
+ (nullable NSString *)tapAt:(CGPoint)point recordOrientation:(NSInteger)orientation NS_SWIFT_NAME(tap(at:recordOrientation:));
/// A whole gesture through XCTest in one event record (iCTRL's synthesized touches,
/// no idle waits): `fingers` is one array per finger of [x, y, t] (screen points,
/// t in seconds from the start); a finger presses at its first point, moves through
/// the others and lifts at its last. Fingers may overlap in time (pinch, multi) or
/// follow each other (double tap). Needs automation started. nil = sent;
/// "unknown: ..." = it may have gone out (never resend); else not sent.
+ (nullable NSString *)gesture:(NSArray<NSArray<NSArray<NSNumber *> *> *> *)fingers name:(NSString *)name NS_SWIFT_NAME(gesture(_:name:));
/// Below 27: points already in the event's space, record built with `orientation`.
+ (nullable NSString *)gesture:(NSArray<NSArray<NSArray<NSNumber *> *> *> *)fingers name:(NSString *)name recordOrientation:(NSInteger)orientation NS_SWIFT_NAME(gesture(_:name:recordOrientation:));
/// The element at a screen point as the accessibility client sees it (what a tap
/// there will hit): {type, label, identifier, value, frame, pid}; nil when nothing
/// answered within `timeout` s. Needs the daemon session.
+ (nullable NSDictionary *)elementAtPoint:(CGPoint)point timeout:(NSTimeInterval)timeout NS_SWIFT_NAME(element(at:timeout:));
/// The most children per element the next tree reads keep (0 = no limit). The phone
/// stops there, so a long list costs as much as its first screenful.
+ (void)setSnapshotMaxChildren:(int)count;
+ (int)snapshotMaxChildren;
/// An earlier event record is still being synthesized (it timed out and XCTest
/// has not let go of its thread).
+ (BOOL)synthesizing;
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
/// Below 27, keep_awake: the same device event through XCUIDevice.performDeviceEvent:error:
/// only, on the main thread (WebDriverAgent's fb_performIOHIDEventWithPage, XCTest's own
/// route), never the raw daemon proxy. nil = sent; "unknown: ..." = no answer in `timeout` s.
+ (nullable NSString *)deviceEventViaXCUIDevicePage:(unsigned int)page usage:(unsigned int)usage duration:(double)duration timeout:(double)timeout
    NS_SWIFT_NAME(deviceEventViaXCUIDevicePage(_:usage:duration:timeout:));
/// Below 27, device.unlock's wake: [XCUIDevice.sharedDevice pressButton:Home] on the main
/// thread (WebDriverAgent fb_unlockScreen). nil = sent; "expired: ..." = not sent (the main
/// thread did not take it in time); "unknown: ..." = no answer in `timeout` s.
+ (nullable NSString *)pressHomeViaXCUIDevice:(double)timeout NS_SWIFT_NAME(pressHomeViaXCUIDevice(_:));
/// Seconds an XCUIDevice event (keep_awake pulse, unlock wake) has held the main thread; 0 = none.
+ (double)mainThreadEventSeconds;
/// XCUIDevice's private pressLockButton (WebDriverAgent's lock). nil = sent.
+ (nullable NSString *)pressLockButton;
/// SpringBoard's lock state: 1 locked, 0 unlocked, -1 unknown. Works with no
/// passcode set (WebDriverAgent reads the same notification).
+ (int)lockState;
/// The accessibility tree of an active app (pid from frontApp; 0 = SpringBoard),
/// read from XCTest's accessibility client without an XCUIApplication:
/// {type, label, identifier, value, title, placeholder, frame {x,y,width,height},
/// enabled, selected, focused, children}. Run on its own thread with a deadline;
/// an app that has not answered an earlier read is not asked again until it
/// does ("app_unresponsive: ..."). At most 3000 nodes.
+ (nullable NSDictionary *)treeOfPid:(int)pid timeout:(NSTimeInterval)timeout error:(NSString *_Nullable *_Nullable)error;
/// The same with this read's own depth and children limits (-1 = the global
/// setSnapshotDepth / setSnapshotMaxChildren, 0 = no limit), so a ui.tree with
/// depth= never changes what a read running at the same time gets.
+ (nullable NSDictionary *)treeOfPid:(int)pid timeout:(NSTimeInterval)timeout depth:(int)depth maxChildren:(int)maxChildren error:(NSString *_Nullable *_Nullable)error NS_SWIFT_NAME(tree(ofPid:timeout:depth:maxChildren:error:));
/// The interface orientation event records are built with and the portrait screen
/// size in points (UIScreen nativeBounds / nativeScale). Every tap, gesture and
/// typing record takes its points in the current interface orientation ("UI
/// points": what an upright screenshot of the app shows). convert = NO (the
/// default, as WebDriverAgent does) passes those points with `orientation` to
/// XCSynthesizedEventRecord; convert = YES turns them into portrait points here and
/// builds the record as portrait (1), for a system where the first way is off.
+ (void)setOrientation:(NSInteger)orientation portraitSize:(CGSize)size convertToPortrait:(BOOL)convert NS_SWIFT_NAME(setOrientation(_:portraitSize:convertToPortrait:));
/// What the next record is built with: {"orientation": n (the record's), "ui": n, "convert": bool}.
+ (NSDictionary *)eventSpace;
/// XCTRunnerDaemonSession.useLegacyEventCoordinateTransformationPath (local property read), nil = unknown.
+ (nullable NSNumber *)legacyEventTransform;
/// The interface orientation of the screen now (the app in front), asked from
/// testmanagerd: {"orientation": 1 portrait / 2 upside down / 3 landscape right
/// (home button right) / 4 landscape left, "source": "interface" | "device"};
/// nil when the daemon session is not open or nothing answered within `timeout` s.
+ (nullable NSDictionary *)interfaceOrientation:(NSTimeInterval)timeout NS_SWIFT_NAME(interfaceOrientation(_:));
/// iOS/iPadOS 27+: startAutomation and event synthesis as device-tested on iOS 27
/// (7d12a01 / 7bf36ac). Set once at launch from XCTSession.path.
+ (void)setModernPath:(BOOL)on;
+ (BOOL)modernPath;
/// How the last event went out: "direct" (the record synthesized itself in
/// this process) or "daemon" (through testmanagerd).
+ (NSString *)lastPath;
/// How events go out: "auto" (in-process synthesizeWithError:, then the daemon when
/// that refuses), "direct" or "daemon" only; UserDefaults xct_event_path, set with
/// input.xctest event_path=.
+ (NSString *)eventPathSetting;
/// The runner side's own view of its XCTest daemon session (class, known
/// properties it answers, automation/authorization/synthesize method names).
+ (NSDictionary *)sessionDiagnostics;
/// The last XCTest failure raised on the main thread that was logged instead of
/// ending the app ("" = none); each one is also posted as notification
/// "MGXCTFailure" (object: the text) for the event log.
+ (NSString *)lastSwallowedFailure;
/// How many of XCTest's idle waits were switched off when it loaded.
+ (int)idleWaitsSkipped;
/// Whether XCTest's shared daemon session was opened in this process (it can
/// be opened only once per process).
+ (BOOL)sessionOpened;
/// Destroy the old daemon session and start a new one (after a release); nil = done.
+ (nullable NSString *)rebuildSession:(NSTimeInterval)timeout;
+ (int)rebuilds;

// MARK: runner_mode test_host (this app as its own UI test host; iOS < 27 or refused)

/// Start XCTest's own test driver in this process (_XCTestMain), as a host app's
/// injected XCTest does: the bridge already holds the IDE side under `sessionId`
/// (mg_xct_host_start) and answers the driver with a configuration naming
/// `bundlePath` (PlugIns/MuseGadgetRunner.xctest), whose one test keeps running.
/// `localConfig` = YES hands _XCTestMain a configuration built here instead of
/// asking the IDE for it. Call after loadFrameworks and never after openSession
/// (XCTest opens its daemon session once per process). nil = scheduled on the
/// main run loop; watch testHostRunning.
+ (nullable NSString *)startTestHost:(NSString *)bundlePath sessionId:(NSString *)sessionId localConfig:(BOOL)localConfig NS_SWIFT_NAME(startTestHost(_:sessionId:localConfig:));
/// The runner bundle's test is running (it posted MGTestHostRunning).
+ (BOOL)testHostRunning;
/// What the test host did so far: {scheduled, running, bundle_loaded, xctest_main,
/// config ("ide"/"local"), started_s_ago, failure}.
+ (NSDictionary *)testHostState;
/// XCTest opened its daemon session itself (the test host's driver): use it.
+ (void)markSessionOpenedByXCTest;
/// Call before loadFrameworks in a test host: nothing at load time may ask XCTest's
/// accessibility client (it could open the daemon session before XCTest's driver).
+ (void)deferSessionUse;
/// The test host exited last time (XCTest called exit): {"at", "code"}; cleared when read.
+ (nullable NSDictionary *)takeTestHostExit;

/// Stage 1 for the in-process runner below iOS 27 (or when testmanagerd refused
/// it): finish XCTest's UI-automation initialization the way a runner does and say
/// what each step answered: the configuration's sessionIdentifier, the daemon
/// session's finishInitializationForUIAutomation, requestAutomationSessionForTestTargetWithPID:
/// (this pid), the daemon's IDE socket for `sessionId`. Each key: "ok ..." /
/// "none" / the error. Blocks up to ~12 s; call off the main thread.
+ (NSDictionary *)finishUIAutomationInit:(NSString *)sessionId NS_SWIFT_NAME(finishUIAutomationInit(_:));

/// Why the last elementAtPoint gave no element: "" (it answered), "refused: ...",
/// "no_reply" (nothing within the timeout), "empty" (answered with nothing).
+ (NSString *)lastHitError;
@end

NS_ASSUME_NONNULL_END
