// Experiment: UI automation inside this app with XCTest from the Developer
// Disk Image (no WebDriverAgent). Everything is looked up at run time, and
// every call catches Objective-C exceptions so a failure is an error string.
#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

@interface MGXCT : NSObject
/// Load XCTest and its automation frameworks from /System/Developer. nil = OK.
+ (nullable NSString *)loadFrameworks;
/// Mark this process as a UI testing process. nil = OK.
+ (nullable NSString *)prepare;
/// The accessibility tree of an app: {type, label, identifier, value, title,
/// placeholder, frame {x,y,width,height}, enabled, selected, focused, children}.
+ (nullable NSDictionary *)treeOf:(NSString *)bundleId error:(NSString *_Nullable *_Nullable)error;
/// XCUIApplicationState of an app (4 = running in front), -1 on error.
+ (NSInteger)stateOf:(NSString *)bundleId error:(NSString *_Nullable *_Nullable)error;
@end

NS_ASSUME_NONNULL_END
