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
/// method is bypassed. Blocks until done. nil = typed; "unknown: ..." = sent
/// with no answer in time (it may have been typed: never send it again);
/// anything else = not typed.
+ (nullable NSString *)typeText:(NSString *)text;
/// The accessibility tree of an app: {type, label, identifier, value, title,
/// placeholder, frame {x,y,width,height}, enabled, selected, focused, children}.
+ (nullable NSDictionary *)treeOf:(NSString *)bundleId error:(NSString *_Nullable *_Nullable)error;
/// The same with a deadline, run on its own thread. An app that has not
/// answered an earlier read is not asked again until it does
/// ("app_unresponsive: ..."). At most 3000 nodes.
+ (nullable NSDictionary *)treeOf:(NSString *)bundleId timeout:(NSTimeInterval)timeout error:(NSString *_Nullable *_Nullable)error;
/// XCUIApplicationState of an app (4 = running in front), -1 on error.
+ (NSInteger)stateOf:(NSString *)bundleId error:(NSString *_Nullable *_Nullable)error;
@end

NS_ASSUME_NONNULL_END
