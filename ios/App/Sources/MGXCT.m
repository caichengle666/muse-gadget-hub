#import "MGXCT.h"
#import <UIKit/UIKit.h>
#import <dlfcn.h>
#import <notify.h>
#import <unistd.h>
#import <objc/message.h>
#import <objc/runtime.h>

static NSString *describeException(NSException *e) {
    return [NSString stringWithFormat:@"%@: %@", e.name, e.reason ?: @""];
}

static id call0(id target, NSString *sel) {
    SEL s = NSSelectorFromString(sel);
    if (![target respondsToSelector:s]) return nil;
    return ((id (*)(id, SEL))objc_msgSend)(target, s);
}

static NSDictionary *rectDict(CGRect r) {
    return @{@"x": @(r.origin.x), @"y": @(r.origin.y), @"width": @(r.size.width), @"height": @(r.size.height)};
}

static NSDictionary *frameOf(id v) {
    if ([v isKindOfClass:[NSValue class]] && strcmp([(NSValue *)v objCType], @encode(CGRect)) == 0) {
        CGRect r;
        [(NSValue *)v getValue:&r];
        return rectDict(r);
    }
    if ([v isKindOfClass:[NSDictionary class]]) {
        CGRect r;
        if (CGRectMakeWithDictionaryRepresentation((__bridge CFDictionaryRef)v, &r)) return rectDict(r);
        NSDictionary *d = v;
        if (d[@"x"] || d[@"X"]) {
            return @{@"x": d[@"x"] ?: d[@"X"] ?: @0, @"y": d[@"y"] ?: d[@"Y"] ?: @0,
                     @"width": d[@"width"] ?: d[@"Width"] ?: @0, @"height": d[@"height"] ?: d[@"Height"] ?: @0};
        }
    }
    if ([v isKindOfClass:[NSString class]]) {
        CGRect r = CGRectFromString(v);
        return rectDict(r);
    }
    return rectDict(CGRectZero);
}

static NSString *str(id v) {
    if (!v || v == [NSNull null]) return @"";
    if ([v isKindOfClass:[NSString class]]) return v;
    if ([v respondsToSelector:@selector(stringValue)]) return [v stringValue];
    return [v description];
}

/// dictionaryRepresentation (keys are XCUIElementAttributeName strings) -> our
/// shape, at most `*left` nodes and 60 levels (a huge screen stays cheap). A
/// node wholly off `screen` keeps its own entry but not its children, so the
/// node budget goes to what is on screen (a long list's visible rows are not
/// cut off by the rows scrolled away above or below them).
static NSDictionary *convert(NSDictionary *d, int depth, NSInteger *left, CGRect screen) {
    (*left)--;
    NSMutableDictionary *o = [NSMutableDictionary dictionary];
    o[@"type"] = d[@"elementType"] ?: @0;
    o[@"label"] = str(d[@"label"]);
    o[@"identifier"] = str(d[@"identifier"]);
    o[@"value"] = str(d[@"value"]);
    o[@"title"] = str(d[@"title"]);
    o[@"placeholder"] = str(d[@"placeholderValue"]);
    NSDictionary *f = frameOf(d[@"frame"]);
    o[@"frame"] = f;
    o[@"enabled"] = d[@"enabled"] ?: @YES;
    o[@"selected"] = d[@"selected"] ?: @NO;
    // hasFocus is tvOS-style focus; iOS marks the field being typed into with
    // hasKeyboardFocus (WebDriverAgent's wdHasKeyboardFocus).
    o[@"focused"] = @([d[@"hasFocus"] boolValue] || [d[@"hasKeyboardFocus"] boolValue]);
    CGRect r = CGRectMake([f[@"x"] doubleValue], [f[@"y"] doubleValue], [f[@"width"] doubleValue], [f[@"height"] doubleValue]);
    BOOL away = depth > 0 && !CGRectIsEmpty(screen) && r.size.width > 0 && r.size.height > 0 && !CGRectIntersectsRect(r, screen);
    NSMutableArray *kids = [NSMutableArray array];
    NSArray *children = d[@"children"] ?: @[];
    if (away && children.count > 0) {
        o[@"offscreen_pruned"] = @(children.count);
    } else if (depth < 60) {
        for (id c in children) {
            if (*left <= 0) { o[@"truncated"] = @YES; break; }
            if ([c isKindOfClass:[NSDictionary class]]) [kids addObject:convert(c, depth + 1, left, screen)];
        }
    }
    o[@"children"] = kids;
    return o;
}

// XCTest raises an assertion when its daemon session times out; on the thread
// that runs our calls that becomes an exception we catch instead of a crash.
@interface MGXCTAssertions : NSAssertionHandler
@end
@implementation MGXCTAssertions
- (void)handleFailureInMethod:(SEL)selector object:(id)object file:(NSString *)fileName lineNumber:(NSInteger)line description:(NSString *)format, ... {
    [NSException raise:NSInternalInconsistencyException format:@"%@ %@", NSStringFromSelector(selector), format ?: @""];
}
- (void)handleFailureInFunction:(NSString *)functionName file:(NSString *)fileName lineNumber:(NSInteger)line description:(NSString *)format, ... {
    [NSException raise:NSInternalInconsistencyException format:@"%@ %@", functionName, format ?: @""];
}
@end

static void guardAssertions(void) {
    NSMutableDictionary *d = [NSThread currentThread].threadDictionary;
    if (![d[NSAssertionHandlerKey] isKindOfClass:[MGXCTAssertions class]]) d[NSAssertionHandlerKey] = [MGXCTAssertions new];
}

/// Wait for an XCTest completion block, at most `timeout` s.
static NSString *waitFor(NSTimeInterval timeout, void (^start)(void (^done)(NSString *_Nullable))) {
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    __block NSString *result = nil;
    start(^(NSString *e) { result = e; dispatch_semaphore_signal(sem); });
    if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC))) != 0) {
        return [NSString stringWithFormat:@"unknown: no answer within %.0f s", timeout];
    }
    return result;
}

static NSString *onOwnThread(NSTimeInterval timeout, NSString *name, NSString *(^work)(void));
static NSString *onMainThread(NSTimeInterval timeout, NSString *(^work)(void));
static NSString *onMainThreadExpiring(NSTimeInterval timeout, NSString *(^work)(void));

// MARK: failures with no test running (after WebDriverAgent's FBFailureProofTestCase)
//
// XCTest reports a wait that timed out (creating an XCUIApplication, a snapshot)
// as a test failure. With no test case running it raises an exception, and it
// does so from a block on the main run loop, where nothing of ours can catch it:
// the app aborts (seen 2026-12-25, _XCUIHandleIssueInCurrentTest on the main
// thread). Raised from XCUIAutomation on the main thread, it is logged instead;
// on our own threads it still raises, into the @try around each call.

static IMP originalRaise = NULL;
static NSString *lastSwallowed = @"";

static BOOL fromXCUIAutomation(void *ret) {
    Dl_info info;
    if (!ret || !dladdr(ret, &info) || !info.dli_fname) return NO;
    return strstr(info.dli_fname, "XCUIAutomation") != NULL || strstr(info.dli_fname, "XCTest") != NULL;
}

static void mgRaise(id cls, SEL sel, NSString *name, NSString *format, ...) {
    va_list ap;
    va_start(ap, format);
    NSString *reason = format ? [[NSString alloc] initWithFormat:format arguments:ap] : @"";
    va_end(ap);
    if ([NSThread isMainThread] && fromXCUIAutomation(__builtin_return_address(0))) {
        @synchronized ([MGXCT class]) { lastSwallowed = [NSString stringWithFormat:@"%@: %@", name, reason]; }
        NSLog(@"MGXCT: XCTest failure on the main thread not raised: %@: %@", name, reason);
        NSString *line = [NSString stringWithFormat:@"%@: %@", name, reason];
        dispatch_async(dispatch_get_main_queue(), ^{
            [[NSNotificationCenter defaultCenter] postNotificationName:@"MGXCTFailure" object:line];
        });
        return;
    }
    @throw [NSException exceptionWithName:name reason:reason userInfo:nil];
}

static void failureProof(void) {
    Method m = class_getClassMethod([NSException class], @selector(raise:format:));
    if (m && !originalRaise) originalRaise = method_setImplementation(m, (IMP)mgRaise);
}

@interface MGXCT ()
+ (id)daemonSession;
@end

@implementation MGXCT

+ (NSString *)loadFrameworks {
    NSArray<NSString *> *paths = @[
        @"/System/Developer/Library/PrivateFrameworks/XCTAutomationSupport.framework/XCTAutomationSupport",
        @"/System/Developer/Library/PrivateFrameworks/XCTestCore.framework/XCTestCore",
        @"/System/Developer/Library/PrivateFrameworks/XCTestSupport.framework/XCTestSupport",
        @"/System/Developer/Library/PrivateFrameworks/XCUIAutomation.framework/XCUIAutomation",
        @"/System/Developer/Library/Frameworks/XCUIAutomation.framework/XCUIAutomation",
        @"/System/Developer/Library/Frameworks/XCTest.framework/XCTest",
    ];
    NSMutableArray *errors = [NSMutableArray array];
    for (NSString *p in paths) {
        if (![[NSFileManager defaultManager] fileExistsAtPath:p]) continue;
        if (!dlopen(p.fileSystemRepresentation, RTLD_NOW | RTLD_GLOBAL)) {
            const char *e = dlerror();
            [errors addObject:[NSString stringWithFormat:@"%@: %s", p.lastPathComponent, e ? e : "?"]];
        }
    }
    if (!NSClassFromString(@"XCUIApplication")) {
        if (errors.count == 0) [errors addObject:@"no XCTest under /System/Developer (Developer Disk Image mounted?)"];
        return [NSString stringWithFormat:@"XCUIApplication not available: %@", [errors componentsJoinedByString:@"; "]];
    }
    failureProof();
    [self skipIdleWaits];
    [self tuneSnapshots];
    return nil;
}

// MARK: snapshot request parameters (after WebDriverAgent's
// XCAXClient_iOS+FBSnapshotReqParams and FBXCAXClientProxy, BSD-3-Clause)

static int snapshotDepth = 30;
/// runner_mode test_host: the AX timeout waits for XCTest's driver (see tuneSnapshots).
static BOOL deferAX = NO;
static int snapshotMaxChildren = 0;
static IMP originalDefaultParameters = NULL;

+ (void)setSnapshotDepth:(int)depth { snapshotDepth = depth; }
+ (int)snapshotDepth { return snapshotDepth; }
+ (void)setSnapshotMaxChildren:(int)count { snapshotMaxChildren = count; }
+ (int)snapshotMaxChildren { return snapshotMaxChildren; }

static id axClient(void) {
    id device = call0(NSClassFromString(@"XCUIDevice"), @"sharedDevice");
    return device ? call0(device, @"accessibilityInterface") : nil;
}

/// XCTest asks XCAXClient_iOS.defaultParameters for every snapshot: add our
/// maxDepth, so the phone stops walking the tree there instead of sending it all.
+ (void)tuneSnapshots {
    Class c = NSClassFromString(@"XCAXClient_iOS");
    Method m = c ? class_getInstanceMethod(c, NSSelectorFromString(@"defaultParameters")) : NULL;
    if (m && !originalDefaultParameters) {
        originalDefaultParameters = method_getImplementation(m);
        method_setImplementation(m, imp_implementationWithBlock(^id(id me) {
            NSDictionary *base = ((id (*)(id, SEL))originalDefaultParameters)(me, NSSelectorFromString(@"defaultParameters"));
            NSMutableDictionary *r = [NSMutableDictionary dictionaryWithDictionary:[base isKindOfClass:[NSDictionary class]] ? base : @{}];
            if (snapshotDepth > 0) r[@"maxDepth"] = @(snapshotDepth);
            // Breadth too (WebDriverAgent's maxChildren / maxArrayCount): a feed scrolled
            // far down no longer sends every row it ever loaded.
            if (snapshotMaxChildren > 0) {
                r[@"maxChildren"] = @(snapshotMaxChildren);
                r[@"maxArrayCount"] = @(snapshotMaxChildren);
            }
            r[@"traverseFromParentsToChildren"] = @YES;
            return r.copy;
        }));
    }
    // Each accessibility request gives up after 5 s instead of XCTest's longer default.
    // (A test host sets it once XCTest's driver has opened the daemon session: asking
    // the accessibility client before that could open it first.)
    if (!deferAX) [self tuneAXTimeout];
}

+ (void)tuneAXTimeout {
    @try {
        id ax = axClient();
        SEL s = NSSelectorFromString(@"_setAXTimeout:error:");
        if ([ax respondsToSelector:s]) {
            NSError *e = nil;
            ((BOOL (*)(id, SEL, double, NSError **))objc_msgSend)(ax, s, 5.0, &e);
        }
    } @catch (NSException *e) {}
}

static pid_t pidOf(id el) {
    SEL ps = NSSelectorFromString(@"processIdentifier");
    if (!el || ![el respondsToSelector:ps]) return 0;
    return ((pid_t (*)(id, SEL))objc_msgSend)(el, ps);
}

/// testmanagerd's bundle id for a pid, nil when it does not answer in `wait` s.
static NSString *bundleForPid(id proxy, pid_t pid, double wait) {
    SEL bs = NSSelectorFromString(@"_XCT_requestBundleIDForPID:reply:");
    if (![proxy respondsToSelector:bs]) return nil;
    __block NSString *bundle = nil;
    dispatch_semaphore_t s = dispatch_semaphore_create(0);
    ((void (*)(id, SEL, int, void (^)(NSString *, NSError *)))objc_msgSend)(proxy, bs, pid, ^(NSString *b, NSError *e) {
        if (!e) bundle = b;
        dispatch_semaphore_signal(s);
    });
    dispatch_semaphore_wait(s, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(wait * NSEC_PER_SEC)));
    return bundle;
}

/// The pid of the element at a point near the top left of the screen (after
/// WebDriverAgent's FBActiveAppDetectionPoint): the app actually drawn there.
static pid_t pidOnScreen(id proxy) {
    SEL s = NSSelectorFromString(@"_XCT_requestElementAtPoint:reply:");
    if (![proxy respondsToSelector:s]) return 0;
    CGSize size = [UIScreen mainScreen].bounds.size;
    CGFloat d = MIN(size.width, size.height) * 0.2;
    __block pid_t pid = 0;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    ((void (*)(id, SEL, CGPoint, void (^)(id, NSError *)))objc_msgSend)(proxy, s, CGPointMake(d, d), ^(id el, NSError *e) {
        if (!e) pid = pidOf(el);
        dispatch_semaphore_signal(sem);
    });
    dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.5 * NSEC_PER_SEC)));
    return pid;
}

+ (NSDictionary *)frontApp:(NSTimeInterval)timeout {
    __block NSDictionary *found = nil;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    NSThread *t = [[NSThread alloc] initWithBlock:^{
        guardAssertions();
        @try {
            // activeApplications lists SpringBoard too (it is always active, and
            // often first): with more than one, the app drawn on screen decides,
            // else the first one that is not SpringBoard.
            NSArray *apps = call0(axClient(), @"activeApplications");
            // Our own process is left out of pids (the caller asks about other apps),
            // but whether XCTest listed it is reported (self_active): with Muse Gadget
            // itself in front the list can hold nothing else.
            pid_t me = getpid();
            BOOL selfListed = NO;
            NSMutableArray<NSNumber *> *pids = [NSMutableArray array];
            for (id el in [apps isKindOfClass:[NSArray class]] ? apps : @[]) {
                pid_t p = pidOf(el);
                if (p == me) selfListed = YES;
                if (p > 0 && p != me && ![pids containsObject:@(p)]) [pids addObject:@(p)];
            }
            if (pids.count == 0) {
                @synchronized ([MGXCT class]) { found = @{@"pids": @[], @"self_active": @(selfListed)}; }
                dispatch_semaphore_signal(sem);
                return;
            }
            // Without the daemon session (reading only) the caller names the pids.
            id proxy = [MGXCT sessionOpened] ? call0([MGXCT daemonSession], @"daemonProxy") : nil;
            if (!proxy) {
                @synchronized ([MGXCT class]) { found = @{@"pids": pids.copy, @"self_active": @(selfListed)}; }
                dispatch_semaphore_signal(sem);
                return;
            }
            NSMutableDictionary<NSNumber *, NSString *> *bundles = [NSMutableDictionary dictionary];
            for (NSNumber *p in pids) {
                NSString *b = bundleForPid(proxy, p.intValue, 1.0);
                if (b.length > 0) bundles[p] = b;
            }
            pid_t pick = 0;
            NSString *how = @"only";
            if (pids.count > 1) {
                pid_t seen = pidOnScreen(proxy);
                if (seen > 0 && [pids containsObject:@(seen)]) { pick = seen; how = @"on_screen"; }
                if (!pick) {
                    for (NSNumber *p in pids) {
                        if (![bundles[p] isEqualToString:@"com.apple.springboard"] && bundles[p].length > 0) { pick = p.intValue; how = @"not_springboard"; break; }
                    }
                }
            }
            if (!pick) pick = pids.firstObject.intValue;
            NSMutableArray *all = [NSMutableArray array];
            for (NSNumber *p in pids) [all addObject:bundles[p] ?: [NSString stringWithFormat:@"pid %@", p]];
            NSString *bundle = bundles[@(pick)];
            @synchronized ([MGXCT class]) {
                found = bundle.length > 0 ? @{@"pid": @(pick), @"bundle_id": bundle, @"how": how, @"active": all, @"pids": pids.copy, @"self_active": @(selfListed)}
                                          : @{@"pids": pids.copy, @"self_active": @(selfListed)};
            }
        } @catch (NSException *e) {}
        dispatch_semaphore_signal(sem);
    }];
    t.name = @"MGXCT.frontApp";
    [t start];
    dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC)));
    @synchronized ([MGXCT class]) { return found; }
}

+ (NSString *)openURL:(NSString *)url timeout:(NSTimeInterval)timeout {
    NSURL *u = [NSURL URLWithString:url];
    if (!u) return [NSString stringWithFormat:@"not a link: %@", url];
    return onOwnThread(timeout, @"MGXCT.openURL", ^NSString *{
        // 1. testmanagerd's own call (what XCUISystem.open uses underneath).
        NSString *first = nil;
        id session = [MGXCT daemonSession];
        SEL s = NSSelectorFromString(@"openDefaultApplicationForURL:completion:");
        if (!session) {
            first = @"daemon session: none";
        } else if (![session respondsToSelector:s]) {
            first = @"daemon session has no openDefaultApplicationForURL:";
        } else {
            first = waitFor(timeout, ^(void (^done)(NSString *)) {
                ((void (*)(id, SEL, id, void (^)(bool, NSError *)))objc_msgSend)(session, s, u, ^(bool ok, NSError *e) {
                    done(e ? e.localizedDescription : (ok ? nil : @"no app opened it"));
                });
            });
            if (!first) return nil;
        }
        // 2. XCUIDevice.shared.system.open(url) (iOS 16.4+, as WebDriverAgent).
        id device = call0(NSClassFromString(@"XCUIDevice"), @"sharedDevice");
        id system = [device respondsToSelector:NSSelectorFromString(@"system")] ? call0(device, @"system") : nil;
        SEL o = NSSelectorFromString(@"openURL:");
        if (!system || ![system respondsToSelector:o]) {
            return [first stringByAppendingString:@"; XCUIDevice.system.openURL: not available"];
        }
        // XCUISystem must be called on the main thread; a failure it raises there
        // is caught by the guard (logged, lastSwallowed) instead of aborting.
        __block NSString *second = nil;
        NSString *before = lastSwallowed;
        dispatch_sync(dispatch_get_main_queue(), ^{
            @try {
                ((void (*)(id, SEL, id))objc_msgSend)(system, o, u);
            } @catch (NSException *x) {
                second = describeException(x);
            }
        });
        if (!second && lastSwallowed != before && lastSwallowed.length) second = lastSwallowed;
        return second ? [NSString stringWithFormat:@"%@; system.openURL: %@", first, second] : nil;
    });
}

+ (NSString *)deviceEventPage:(unsigned int)page usage:(unsigned int)usage duration:(double)duration {
    Class c = NSClassFromString(@"XCDeviceEvent");
    SEL f = NSSelectorFromString(@"deviceEventWithPage:usage:duration:");
    if (!c || ![c respondsToSelector:f]) return @"this iOS has no XCDeviceEvent";
    id ev = ((id (*)(id, SEL, unsigned int, unsigned int, double))objc_msgSend)(c, f, page, usage, duration);
    if (!ev) return @"XCDeviceEvent: none";
    // 1. testmanagerd directly (what XCUIDevice sends underneath): no test
    //    observer, so no main-thread rule, and the reply comes as a completion.
    NSString *first = nil;
    id proxy = [MGXCT sessionOpened] ? call0([MGXCT daemonSession], @"daemonProxy") : nil;
    SEL d = NSSelectorFromString(@"_XCT_performDeviceEvent:completion:");
    if (!proxy) {
        first = @"daemon proxy: none";
    } else if (![proxy respondsToSelector:d]) {
        first = @"daemon has no _XCT_performDeviceEvent:";
    } else {
        first = onOwnThread(duration + 5, @"MGXCT.deviceEvent", ^NSString *{
            return waitFor(duration + 4, ^(void (^done)(NSString *)) {
                ((void (*)(id, SEL, id, void (^)(NSError *)))objc_msgSend)(proxy, d, ev, ^(NSError *e) {
                    done(e ? (e.localizedDescription ?: @"refused") : nil);
                });
            });
        });
        if (!first) return nil;
        // No answer in time: it may still have gone out; do not press it again.
        // Keep the "unknown:" prefix in front so callers can tell it from a refusal.
        if ([first hasPrefix:@"unknown:"]) return [@"unknown: daemon:" stringByAppendingString:[first substringFromIndex:8]];
    }
    // 2. XCUIDevice.performDeviceEvent: registers a test observer, which XCTest
    //    allows on the main thread only (NSInternalInconsistencyException
    //    addTestObserver otherwise, seen 2026-12-29 on iOS 27.2.1).
    NSString *second = onMainThread(duration + 5, ^NSString *{
        id device = call0(NSClassFromString(@"XCUIDevice"), @"sharedDevice");
        SEL p = NSSelectorFromString(@"performDeviceEvent:error:");
        if (![device respondsToSelector:p]) return @"XCUIDevice cannot send device events";
        NSError *e = nil;
        BOOL ok = ((BOOL (*)(id, SEL, id, NSError **))objc_msgSend)(device, p, ev, &e);
        return ok && !e ? nil : (e.localizedDescription ?: @"refused");
    });
    if (second && [second hasPrefix:@"unknown:"])       // may have gone out: say so first
        return [NSString stringWithFormat:@"unknown: XCUIDevice:%@ (daemon: %@)", [second substringFromIndex:8], first];
    return second ? [NSString stringWithFormat:@"daemon: %@; XCUIDevice: %@", first, second] : nil;
}

+ (NSString *)deviceEventViaXCUIDevicePage:(unsigned int)page usage:(unsigned int)usage duration:(double)duration timeout:(double)timeout {
    Class c = NSClassFromString(@"XCDeviceEvent");
    SEL f = NSSelectorFromString(@"deviceEventWithPage:usage:duration:");
    if (!c || ![c respondsToSelector:f]) return @"this iOS has no XCDeviceEvent";
    id ev = ((id (*)(id, SEL, unsigned int, unsigned int, double))objc_msgSend)(c, f, page, usage, duration);
    if (!ev) return @"XCDeviceEvent: none";
    // iPadOS 26.7.3 (6a1a55a device run): testmanagerd's _XCT_performDeviceEvent: over
    // the raw daemon proxy never answered (13 of 13 in 4 s), while XCUIDevice's
    // pressLockButton on the main thread locked the same iPad. WebDriverAgent sends every
    // IOHID event as [XCUIDevice.sharedDevice performDeviceEvent:error:]
    // (XCUIDevice+FBHelpers.m fb_performIOHIDEventWithPage), which lets XCTest pick its
    // own event interface for the session; XCTest allows it on the main thread only.
    // Expiring (audit item 5): a press that reaches the main thread after the caller
    // gave up is dropped, never sent late.
    return onMainThreadExpiring(timeout, ^NSString *{
        id device = call0(NSClassFromString(@"XCUIDevice"), @"sharedDevice");
        SEL p = NSSelectorFromString(@"performDeviceEvent:error:");
        if (![device respondsToSelector:p]) return @"XCUIDevice cannot send device events";
        NSError *e = nil;
        BOOL ok = ((BOOL (*)(id, SEL, id, NSError **))objc_msgSend)(device, p, ev, &e);
        return ok && !e ? nil : (e.localizedDescription ?: @"refused");
    });
}

+ (NSString *)pressLockButton {
    // XCUIDevice registers a test observer for the press, which XCTest allows on
    // the main thread only (WebDriverAgent calls it from the main queue).
    return onMainThread(6, ^NSString *{
        id device = call0(NSClassFromString(@"XCUIDevice"), @"sharedDevice");
        // WebDriverAgent's fb_lockScreen: XCUIDevice's private pressLockButton.
        for (NSString *name in @[@"pressLockButton", @"_pressLockButton"]) {
            SEL sel = NSSelectorFromString(name);
            if ([device respondsToSelector:sel]) {
                ((void (*)(id, SEL))objc_msgSend)(device, sel);
                return nil;
            }
        }
        return @"XCUIDevice has no pressLockButton";
    });
}

+ (int)lockState {
    static int token = -1;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        if (notify_register_check("com.apple.springboard.lockstate", &token) != NOTIFY_STATUS_OK) token = -1;
    });
    if (token < 0) return -1;
    uint64_t state = UINT64_MAX;
    if (notify_get_state(token, &state) != NOTIFY_STATUS_OK || state == UINT64_MAX) return -1;
    return state != 0 ? 1 : 0;
}

// Replace a method's implementation; YES when the class had it.
static BOOL replaceMethod(Class c, NSString *sel, id block) {
    if (!c) return NO;
    Method m = class_getInstanceMethod(c, NSSelectorFromString(sel));
    if (!m) return NO;
    method_setImplementation(m, imp_implementationWithBlock(block));
    return YES;
}

static int idleWaitsSkipped = 0;

/// This process is both the test runner and a busy app (SwiftUI, the Muse link,
/// keep-alive). XCTest waits for "the runner's main run loop is idle" and for
/// the front app to settle before and after each event, up to about a minute
/// each time, and some of that waiting sits on our main thread: the call then
/// hangs and the link drops. Answer every idle question with "idle now", as
/// WebDriverAgent-style runners do for their quiescence waits.
+ (void)skipIdleWaits {
    int n = 0;
    void (^runNow)(id, id) = ^(id me, id block) { if (block) ((void (^)(void))block)(); };
    for (NSString *cls in @[@"XCTRunnerAutomationSession", @"XCTAutomationSession"]) {
        Class c = NSClassFromString(cls);
        n += replaceMethod(c, @"notifyWhenMainRunLoopIsIdle:", runNow);
        n += replaceMethod(c, @"notifyWhenAnimationsAreIdle:", runNow);
    }
    Class auto2 = NSClassFromString(@"XCTAutomationSession");
    n += replaceMethod(auto2, @"_XCT_notifyWhenMainRunLoopIsIdle", ^(id me) {});
    n += replaceMethod(auto2, @"_XCT_notifyWhenAnimationsAreIdle", ^(id me) {});
    Class ax = NSClassFromString(@"XCAXClient_iOS");
    n += replaceMethod(ax, @"waitForQuiescenceOnAllForegroundApplicationsAsPreEvent:", ^(id me, BOOL pre) {});
    n += replaceMethod(ax, @"notifyWhenEventLoopIsIdleForApplication:reply:", ^(id me, id app, id reply) {
        if (reply) ((void (^)(void))reply)();
    });
    Class proc = NSClassFromString(@"XCUIApplicationProcess");
    BOOL (^yes)(id) = ^BOOL(id me) { return YES; };
    for (NSString *sel in @[@"shouldSkipPreEventQuiescence", @"shouldSkipPostEventQuiescence", @"isQuiescent", @"eventLoopHasIdled"]) {
        n += replaceMethod(proc, sel, yes);
    }
    // The process-level waits WebDriverAgent also switches off.
    n += replaceMethod(proc, @"waitForQuiescenceIncludingAnimationsIdle:", ^(id me, BOOL a) {});
    n += replaceMethod(proc, @"waitForQuiescenceIncludingAnimationsIdle:isPreEvent:", ^(id me, BOOL a, BOOL b) {});
    Class app = NSClassFromString(@"XCUIApplication");
    n += replaceMethod(app, @"_waitForQuiescence", ^(id me) {});
    n += replaceMethod(app, @"_waitForQuiescenceIncludingAnimationsIdle:", ^(id me, BOOL a) {});
    n += replaceMethod(app, @"_waitForQuiescenceIncludingAnimationsIdle:isPreEvent:", ^(id me, BOOL a, BOOL b) {});
    idleWaitsSkipped = n;
}

+ (int)idleWaitsSkipped { return idleWaitsSkipped; }

+ (NSString *)lastSwallowedFailure { @synchronized ([MGXCT class]) { return lastSwallowed; } }

/// Events are confirmed right away instead of after XCTest's settle interval.
+ (void)noEventConfirmationDelay {
    @try {
        id session = [self daemonSession];
        for (NSString *sel in @[@"setImplicitEventConfirmationIntervalForCurrentContextWithoutSideEffects:",
                                @"setImplicitEventConfirmationIntervalForCurrentContext:"]) {
            SEL s = NSSelectorFromString(sel);
            if ([session respondsToSelector:s]) ((void (*)(id, SEL, double))objc_msgSend)(session, s, 0.0);
        }
    } @catch (NSException *e) {}
}

/// Run `work` on a thread of its own; give up waiting after `timeout` s
/// ("unknown: ..."). The thread keeps the XCTest assertion guard.
static NSString *onOwnThread(NSTimeInterval timeout, NSString *name, NSString *(^work)(void)) {
    __block NSString *result = nil;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    NSThread *t = [[NSThread alloc] initWithBlock:^{
        guardAssertions();
        NSString *r = nil;
        @try { r = work(); } @catch (NSException *e) { r = describeException(e); }
        @synchronized ([MGXCT class]) { result = r; }
        dispatch_semaphore_signal(sem);
    }];
    t.name = name;
    [t start];
    if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC))) != 0) {
        return [NSString stringWithFormat:@"unknown: no answer within %.0f s", timeout];
    }
    @synchronized ([MGXCT class]) { return result; }
}

/// Run `work` on the main thread (XCTest calls that register test observers must),
/// waiting at most `timeout` s. A failure XCTest raises there is swallowed by
/// mgRaise (lastSwallowed) instead of aborting: it comes back as the error.
static NSString *onMainThread(NSTimeInterval timeout, NSString *(^work)(void)) {
    __block NSString *result = nil;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    void (^run)(void) = ^{
        guardAssertions();
        NSString *before;
        @synchronized ([MGXCT class]) { before = lastSwallowed; }
        NSString *r = nil;
        @try { r = work(); } @catch (NSException *e) { r = describeException(e); }
        if (!r) {
            @synchronized ([MGXCT class]) {
                if (lastSwallowed != before && lastSwallowed.length) r = lastSwallowed;
            }
        }
        @synchronized ([MGXCT class]) { result = r; }
        dispatch_semaphore_signal(sem);
    };
    if ([NSThread isMainThread]) {
        run();
    } else {
        dispatch_async(dispatch_get_main_queue(), run);
        if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC))) != 0) {
            return [NSString stringWithFormat:@"unknown: no answer within %.0f s (main thread)", timeout];
        }
    }
    @synchronized ([MGXCT class]) { return result; }
}

/// Like onMainThread, for XCUIDevice presses below 27: the block is queued on the main
/// thread, and once the caller stopped waiting (`timeout`) the block is expired: a block
/// that only reaches the main thread after that sends nothing ("expired") instead of a
/// late key press nobody counts any more (audit of b5adc89, item 5). While a block runs,
/// mainEventSince says since when (selftest / keep_awake report a held main thread).
static NSDate *mainEventSince = nil;
static NSString *onMainThreadExpiring(NSTimeInterval timeout, NSString *(^work)(void)) {
    if ([NSThread isMainThread]) return onMainThread(timeout, work);
    __block NSString *result = nil;
    __block BOOL expired = NO;
    __block BOOL started = NO;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_main_queue(), ^{
        @synchronized ([MGXCT class]) {
            if (expired) return;              // the caller gave up: send nothing
            started = YES;
            mainEventSince = [NSDate date];
        }
        guardAssertions();
        NSString *before;
        @synchronized ([MGXCT class]) { before = lastSwallowed; }
        NSString *r = nil;
        @try { r = work(); } @catch (NSException *e) { r = describeException(e); }
        if (!r) {
            @synchronized ([MGXCT class]) {
                if (lastSwallowed != before && lastSwallowed.length) r = lastSwallowed;
            }
        }
        @synchronized ([MGXCT class]) { result = r; mainEventSince = nil; }
        dispatch_semaphore_signal(sem);
    });
    if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC))) != 0) {
        @synchronized ([MGXCT class]) {
            if (!started) {
                expired = YES;
                return [NSString stringWithFormat:@"expired: the main thread did not take the event within %.1f s, so it was not sent", timeout];
            }
        }
        return [NSString stringWithFormat:@"unknown: no answer within %.1f s (main thread, XCUIDevice still waiting)", timeout];
    }
    @synchronized ([MGXCT class]) { return result; }
}

+ (double)mainThreadEventSeconds {
    @synchronized ([MGXCT class]) { return mainEventSince ? -[mainEventSince timeIntervalSinceNow] : 0; }
}

+ (NSString *)pressHomeViaXCUIDevice:(double)timeout {
    // WebDriverAgent's fb_unlockScreen (XCUIDevice+FBHelpers.m): [XCUIDevice.sharedDevice
    // pressButton:XCUIDeviceButtonHome] (1), 1 s, the same again, then wait for the lock
    // state. XCUIDevice presses register a test observer: main thread only.
    return onMainThreadExpiring(timeout, ^NSString *{
        id device = call0(NSClassFromString(@"XCUIDevice"), @"sharedDevice");
        SEL p = NSSelectorFromString(@"pressButton:");
        if (![device respondsToSelector:p]) return @"XCUIDevice has no pressButton:";
        ((void (*)(id, SEL, NSInteger))objc_msgSend)(device, p, 1);
        return nil;
    });
}

+ (NSString *)prepare {
    @try {
        Class cfgClass = NSClassFromString(@"XCTestConfiguration");
        if (!cfgClass) return @"XCTestConfiguration not found";
        id cfg = call0(cfgClass, @"activeTestConfiguration");
        if (!cfg) {
            cfg = [[cfgClass alloc] init];
            SEL setActive = NSSelectorFromString(@"setActiveTestConfiguration:");
            if ([cfgClass respondsToSelector:setActive]) {
                ((void (*)(id, SEL, id))objc_msgSend)(cfgClass, setActive, cfg);
            }
        }
        SEL setUI = NSSelectorFromString(@"setInitializeForUITesting:");
        if ([cfg respondsToSelector:setUI]) ((void (*)(id, SEL, BOOL))objc_msgSend)(cfg, setUI, YES);
        SEL setDisable = NSSelectorFromString(@"setDisablePerformanceMetrics:");
        if ([cfg respondsToSelector:setDisable]) ((void (*)(id, SEL, BOOL))objc_msgSend)(cfg, setDisable, YES);
        return nil;
    } @catch (NSException *e) {
        return describeException(e);
    }
}

+ (void)useSession:(NSString *)sessionId {
    // Read by XCTest when it starts its daemon session (as testmanagerd would
    // have set them for a runner it launched).
    setenv("XCTestSessionIdentifier", sessionId.UTF8String, 1);
    setenv("XCTestManagerVariant", "DDI", 1);
    @try {
        id cfg = call0(NSClassFromString(@"XCTestConfiguration"), @"activeTestConfiguration");
        SEL set = NSSelectorFromString(@"setSessionIdentifier:");
        NSUUID *u = [[NSUUID alloc] initWithUUIDString:sessionId];
        if (cfg && u && [cfg respondsToSelector:set]) ((void (*)(id, SEL, id))objc_msgSend)(cfg, set, u);
    } @catch (NSException *x) {}
}

static BOOL sharedOpened = NO;

/// A session made by rebuildSession: once set, XCTest's sharedSession returns it.
static id freshSession = nil;
static IMP originalShared = NULL, originalSharedIfInitiated = NULL;
static int rebuilds = 0;
static BOOL retiring = NO;   // a session was retired: its invalidation is ignored

+ (id)daemonSession {
    if (freshSession) return freshSession;
    Class c = NSClassFromString(@"XCTRunnerDaemonSession");
    return c ? call0(c, @"sharedSession") : nil;
}

+ (int)rebuilds { return rebuilds; }

/// Point XCTest's own sharedSession / sharedSessionIfInitiated at freshSession,
/// so everything inside XCTest (typing, device events, the accessibility client)
/// uses the new session too.
static void redirectShared(Class c) {
    Method m = class_getClassMethod(c, NSSelectorFromString(@"sharedSession"));
    if (m && !originalShared) {
        originalShared = method_getImplementation(m);
        method_setImplementation(m, imp_implementationWithBlock(^id(id me) {
            return freshSession ?: ((id (*)(id, SEL))originalShared)(me, NSSelectorFromString(@"sharedSession"));
        }));
    }
    Method i = class_getClassMethod(c, NSSelectorFromString(@"sharedSessionIfInitiated"));
    if (i && !originalSharedIfInitiated) {
        originalSharedIfInitiated = method_getImplementation(i);
        method_setImplementation(i, imp_implementationWithBlock(^id(id me) {
            return freshSession ?: ((id (*)(id, SEL))originalSharedIfInitiated)(me, NSSelectorFromString(@"sharedSessionIfInitiated"));
        }));
    }
}

/// XCTest opens its shared daemon session only once per process. After the
/// sessions were released (automation off), retire the old one and start a
/// new, unshared one with
/// +initiateSessionWithCompletion: for the session id now named by useSession:.
+ (NSString *)rebuildSession:(NSTimeInterval)timeout {
    guardAssertions();
    @try {
        Class c = NSClassFromString(@"XCTRunnerDaemonSession");
        if (!c) return @"XCTRunnerDaemonSession not found";
        SEL initSel = NSSelectorFromString(@"initiateSessionWithCompletion:");
        if (![c respondsToSelector:initSel]) return @"this iOS has no initiateSessionWithCompletion:";
        // The old session was already ended on testmanagerd's side when the
        // sessions were released. Invalidating its connection here most likely
        // crashed the app on device (2026-12-25, tapping 开启 again): XCTest's
        // invalidation handlers abort. So
        // silence its invalidation report and just stop using it.
        retiring = YES;
        static IMP originalReport = NULL;
        Method rm = class_getInstanceMethod(c, NSSelectorFromString(@"_reportInvalidation"));
        if (rm && !originalReport) {
            originalReport = method_getImplementation(rm);
            method_setImplementation(rm, imp_implementationWithBlock(^(id me) {
                if (retiring && me != freshSession) return;   // a retired session: ignore
                ((void (*)(id, SEL))originalReport)(me, NSSelectorFromString(@"_reportInvalidation"));
            }));
        }
        __block id made = nil;
        NSString *e = waitFor(timeout, ^(void (^done)(NSString *)) {
            ((void (*)(id, SEL, void (^)(id)))objc_msgSend)(c, initSel, ^(id sessionOrError) {
                if ([sessionOrError isKindOfClass:[NSError class]]) { done([(NSError *)sessionOrError localizedDescription]); return; }
                made = sessionOrError;
                done(nil);
            });
        });
        if (e) return [@"rebuild: " stringByAppendingString:e];
        if (!made) return @"rebuild: no session";
        freshSession = made;
        @synchronized ([MGXCT class]) { enableLate = NO; enableLateResult = nil; }
        redirectShared(c);
        sharedOpened = YES;
        rebuilds++;
        return nil;
    } @catch (NSException *e) {
        return describeException(e);
    }
}

+ (BOOL)sessionOpened { return sharedOpened; }

+ (NSString *)openSession:(NSTimeInterval)timeout {
    guardAssertions();
    @try {
        Class c = NSClassFromString(@"XCTRunnerDaemonSession");
        if (!c) return @"XCTRunnerDaemonSession not found";
        SEL initSel = NSSelectorFromString(@"initiateSharedSessionWithCompletion:");
        if (!sharedOpened && [c respondsToSelector:initSel]) {
            NSString *e = nil;
            @try {
                e = waitFor(timeout, ^(void (^done)(NSString *)) {
                    ((void (*)(id, SEL, void (^)(id)))objc_msgSend)(c, initSel, ^(id sessionOrError) {
                        done([sessionOrError isKindOfClass:[NSError class]] ? [(NSError *)sessionOrError localizedDescription] : nil);
                    });
                });
            } @catch (NSException *x) {
                if (![x.reason containsString:@"more than once"]) @throw;
                e = nil;        // opened earlier in this process: use it
            }
            if (e) return [@"daemon session: " stringByAppendingString:e];
            sharedOpened = YES;
            if (deferAX) { deferAX = NO; [self tuneAXTimeout]; }
        }
        return [self daemonSession] ? nil : @"daemon session: none";
    } @catch (NSException *e) {
        return describeException(e);
    }
}

/// iOS/iPadOS 27+ (XCTSession.path modern): startAutomation and synthesize behave
/// exactly as device-tested on iOS 27 (7d12a01 / 7bf36ac): every start really calls
/// enable on its own thread (no "late answer" shortcut), events go direct first and
/// through the daemon only when direct refuses (no swallowed-failure rerouting, no
/// event_path setting).
static BOOL modernPath = NO;
+ (void)setModernPath:(BOOL)on { modernPath = on; }
+ (BOOL)modernPath { return modernPath; }

/// An automation enable still waiting for iOS (a passcode prompt): not asked again.
static BOOL enablePending = NO;
/// We stopped waiting for it; its answer, when it comes, is kept for the next start.
static BOOL enableGaveUp = NO;
static BOOL enableLate = NO;
static NSString *enableLateResult = nil;

+ (BOOL)automationPending { @synchronized ([MGXCT class]) { return enablePending; } }

+ (NSString *)startAutomation:(NSTimeInterval)timeout {
    guardAssertions();
    @try {
        // XCTest opens its shared daemon session once per process; later starts
        // (after a failed type, a stop) only turn automation mode on again.
        NSString *opened = [self openSession:timeout];
        if (opened) return opened;
        id session = [self daemonSession];
        if (!session) return @"daemon session: none";
        // Only this call: XCTest's other set-up calls end automation mode again.
        SEL enable = NSSelectorFromString(@"enableAutomationModeWithError:");
        if (![session respondsToSelector:enable]) return @"automation mode: this iOS has no enableAutomationModeWithError:";
        // enableAutomationModeWithError: blocks until iOS answers, which can be
        // never (a passcode prompt nobody sees): wait on a thread of its own. An
        // enable still waiting is never asked a second time ("needs_user: ..."),
        // and one that answered after we stopped waiting is used by the next start.
        @synchronized ([MGXCT class]) {
            if (enablePending) return @"needs_user: turning automation mode on is still waiting for the phone (passcode prompt?)";
            if (enableLate && !modernPath) {
                enableLate = NO;
                NSString *late = enableLateResult;
                enableLateResult = nil;
                if (late) return late;
                [self noEventConfirmationDelay];
                return nil;
            }
            enablePending = YES;
            enableGaveUp = NO;
        }
        __block NSString *r = nil;
        dispatch_semaphore_t sem = dispatch_semaphore_create(0);
        NSThread *t = [[NSThread alloc] initWithBlock:^{
            guardAssertions();
            NSString *e = nil;
            @try {
                NSError *err = nil;
                BOOL ok = ((BOOL (*)(id, SEL, NSError **))objc_msgSend)(session, enable, &err);
                if (!ok) e = [@"automation mode: " stringByAppendingString:err.localizedDescription ?: @"refused (Settings › Developer › Enable UI Automation?)"];
            } @catch (NSException *x) { e = describeException(x); }
            @synchronized ([MGXCT class]) {
                enablePending = NO;
                // 27+: a late answer is only noted; the next start calls enable again.
                if (enableGaveUp && !modernPath) { enableLate = YES; enableLateResult = e; }
                r = e;
            }
            dispatch_semaphore_signal(sem);
        }];
        t.name = @"MGXCT.automation";
        [t start];
        NSTimeInterval wait = MAX(5.0, MIN(timeout, 45.0));
        if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(wait * NSEC_PER_SEC))) != 0) {
            @synchronized ([MGXCT class]) {
                if (enablePending) {
                    enableGaveUp = YES;
                    return [NSString stringWithFormat:@"needs_user: no answer within %.0f s turning automation mode on (passcode prompt?)", wait];
                }
            }
        }
        @synchronized ([MGXCT class]) { if (r) return r; }
        [self noEventConfirmationDelay];
        return nil;
    } @catch (NSException *e) {
        return describeException(e);
    }
}

// MARK: orientation (after WebDriverAgent's FBW3CActionsSynthesizer: the record is
// built with the app's interfaceOrientation and points in that orientation)

static long eventUIOrientation = 1;
static CGSize eventPortrait = {0, 0};
static BOOL eventConvert = NO;

+ (void)setOrientation:(NSInteger)orientation portraitSize:(CGSize)size convertToPortrait:(BOOL)convert {
    @synchronized ([MGXCT class]) {
        eventUIOrientation = orientation >= 1 && orientation <= 4 ? (long)orientation : 1;
        eventPortrait = size;
        eventConvert = convert;
    }
}

/// XCTRunnerDaemonSession.useLegacyEventCoordinateTransformationPath, read locally
/// (a property of the session object; nothing is sent to testmanagerd). WebDriverAgent
/// v2-v4 built records with the app's orientation only when it is YES. nil = no session
/// or no such property.
+ (NSNumber *)legacyEventTransform {
    @try {
        id session = [self daemonSession];
        SEL s = NSSelectorFromString(@"useLegacyEventCoordinateTransformationPath");
        if (!session || ![session respondsToSelector:s]) return nil;
        return @(((BOOL (*)(id, SEL))objc_msgSend)(session, s));
    } @catch (NSException *e) {
        return nil;
    }
}

+ (NSDictionary *)eventSpace {
    @synchronized ([MGXCT class]) {
        return @{@"orientation": @(eventConvert ? 1 : eventUIOrientation), @"ui": @(eventUIOrientation), @"convert": @(eventConvert)};
    }
}

/// The orientation the next record is built with.
static long recordOrientation(void) {
    @synchronized ([MGXCT class]) { return eventConvert ? 1 : eventUIOrientation; }
}

/// A point in UI points as the record takes it: unchanged, or in portrait points
/// when converting (the same mapping as WebDriverAgent's FBRectFromPortraitCoordinates,
/// inverted).
static CGPoint eventPoint(CGPoint p) {
    long o; CGSize s; BOOL c;
    @synchronized ([MGXCT class]) { o = eventUIOrientation; s = eventPortrait; c = eventConvert; }
    if (!c || o == 1 || s.width <= 0 || s.height <= 0) return p;
    CGFloat w = MIN(s.width, s.height), h = MAX(s.width, s.height);
    switch (o) {
        case 2: return CGPointMake(w - p.x, h - p.y);
        case 3: return CGPointMake(w - p.y, p.x);     // landscape right: home button right
        case 4: return CGPointMake(p.y, h - p.x);     // landscape left: home button left
        default: return p;
    }
}

+ (NSDictionary *)interfaceOrientation:(NSTimeInterval)timeout {
    id proxy = [MGXCT sessionOpened] ? call0([MGXCT daemonSession], @"daemonProxy") : nil;
    if (!proxy) return nil;
    NSMutableDictionary *box = [NSMutableDictionary dictionary];
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    NSThread *t = [[NSThread alloc] initWithBlock:^{
        guardAssertions();
        // The interface orientation first (what XCUIApplication.interfaceOrientation
        // reports); the device's only when that is not there (it can differ: rotation
        // lock, an app that stays portrait). UIDeviceOrientation 1-4 have the same
        // numbers as UIInterfaceOrientation (LandscapeLeft = device LandscapeRight = 4).
        NSArray *asks = @[@[@"_XCT_getInterfaceOrientationWithCompletion:", @"interface"],
                          @[@"_XCT_getDeviceOrientationWithCompletion:", @"device"]];
        NSTimeInterval each = MAX(0.2, timeout / 2);
        for (NSArray *ask in asks) {
            @try {
                SEL s = NSSelectorFromString(ask[0]);
                if (![proxy respondsToSelector:s]) continue;
                NSMutableDictionary *got = [NSMutableDictionary dictionary];
                dispatch_semaphore_t answered = dispatch_semaphore_create(0);
                ((void (*)(id, SEL, void (^)(long long, NSError *)))objc_msgSend)(proxy, s, ^(long long o, NSError *e) {
                    @synchronized (got) { if (!e) got[@"o"] = @(o); }
                    dispatch_semaphore_signal(answered);
                });
                if (dispatch_semaphore_wait(answered, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(each * NSEC_PER_SEC))) != 0) continue;
                long long o = 0;
                @synchronized (got) { o = [got[@"o"] longLongValue]; }
                if (o >= 1 && o <= 4) {
                    @synchronized (box) { box[@"orientation"] = @(o); box[@"source"] = ask[1]; }
                    break;
                }
            } @catch (NSException *x) {}
        }
        dispatch_semaphore_signal(sem);
    }];
    t.name = @"MGXCT.orientation";
    [t start];
    dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)((timeout + 0.3) * NSEC_PER_SEC)));
    @synchronized (box) { return box[@"orientation"] ? box.copy : nil; }
}

/// Send a synthesized event record through XCTest; nil = delivered.
static NSString *lastPath = @"";
/// Event records still being synthesized on their own threads (one that timed
/// out keeps its thread until XCTest lets go of it).
static int inflight = 0;

+ (BOOL)synthesizing {
    @synchronized ([MGXCT class]) { return inflight > 0; }
}

+ (NSString *)lastPath { return lastPath; }

/// An NSError as one line with its domain and code (an empty description still says something).
static NSString *errorLine(NSError *e) {
    if (!e) return nil;
    NSString *d = e.localizedDescription.length ? e.localizedDescription : @"refused";
    return [NSString stringWithFormat:@"%@ (%@ %ld)", d, e.domain ?: @"?", (long)e.code];
}

static NSString *eventPathSetting(void) {
    if (modernPath) return @"auto";   // 27+: the device-tested order only
    NSString *v = [[NSUserDefaults standardUserDefaults] stringForKey:@"xct_event_path"];
    return [v isEqualToString:@"direct"] || [v isEqualToString:@"daemon"] ? v : @"auto";
}

+ (NSString *)eventPathSetting { return eventPathSetting(); }

/// 27+: 7bf36ac's synthesize (device-tested on iOS 27): the record synthesizes
/// itself first; only a refusal goes to XCTest's daemon. Errors now carry their
/// domain and code (reporting only; the order is unchanged).
+ (NSString *)synthesizeModern:(id)record timeout:(NSTimeInterval)timeout {
    SEL direct = NSSelectorFromString(@"synthesizeWithError:");
    if ([record respondsToSelector:direct]) {
        @synchronized ([MGXCT class]) { inflight++; }
        NSString *r = onOwnThread(timeout, @"MGXCT.synthesize", ^NSString *{
            NSError *err = nil;
            BOOL ok = NO;
            @try { ok = ((BOOL (*)(id, SEL, NSError **))objc_msgSend)(record, direct, &err); }
            @finally { @synchronized ([MGXCT class]) { inflight--; } }
            return ok && !err ? nil : [@"direct: " stringByAppendingString:errorLine(err) ?: @"refused"];
        });
        if (!r) { lastPath = @"direct"; return nil; }
        if ([r hasPrefix:@"unknown:"]) { lastPath = @"direct"; return r; }   // may have typed: never resend
        // Refused before anything was sent: try XCTest's daemon below.
    }
    lastPath = @"daemon";
    id device = call0(NSClassFromString(@"XCUIDevice"), @"sharedDevice");
    id synth = device ? call0(device, @"eventSynthesizer") : nil;
    SEL sel = NSSelectorFromString(@"synthesizeEvent:completion:");
    id target = synth;
    if (![target respondsToSelector:sel]) {
        target = call0([self daemonSession], @"daemonProxy");
        sel = NSSelectorFromString(@"_XCT_synthesizeEvent:completion:");
        if (![target respondsToSelector:sel]) return @"no XCTest event synthesizer (automation not started)";
        lastPath = @"daemon_proxy";
    }
    return waitFor(timeout, ^(void (^done)(NSString *)) {
        ((void (*)(id, SEL, id, void (^)(NSError *)))objc_msgSend)(target, sel, record, ^(NSError *error) {
            done(error ? [@"daemon: " stringByAppendingString:errorLine(error)] : nil);
        });
    });
}

+ (NSString *)synthesize:(id)record timeout:(NSTimeInterval)timeout {
    if (modernPath) return [self synthesizeModern:record timeout:timeout];
    // Every way out checks what XCTest answered: a refusal (NSError from
    // synthesizeWithError: or the completion of synthesizeEvent:completion: /
    // _XCT_synthesizeEvent:completion:) and an XCTest failure swallowed on the main
    // thread during the call both come back as the error, never as "sent".
    NSString *swallowedBefore;
    @synchronized ([MGXCT class]) { swallowedBefore = lastSwallowed; }
    NSString *(^swallowedSince)(void) = ^NSString *{
        @synchronized ([MGXCT class]) {
            return lastSwallowed != swallowedBefore && lastSwallowed.length ? [@"xctest_failure: " stringByAppendingString:lastSwallowed] : nil;
        }
    };
    NSString *mode = eventPathSetting();
    // 1. The record synthesizes itself in this process: no daemon round trip and
    //    no idle waits. Run on its own thread so a stuck call cannot hold us.
    SEL direct = NSSelectorFromString(@"synthesizeWithError:");
    if (![mode isEqualToString:@"daemon"] && [record respondsToSelector:direct]) {
        @synchronized ([MGXCT class]) { inflight++; }
        NSString *r = onOwnThread(timeout, @"MGXCT.synthesize", ^NSString *{
            NSError *err = nil;
            BOOL ok = NO;
            @try { ok = ((BOOL (*)(id, SEL, NSError **))objc_msgSend)(record, direct, &err); }
            @finally { @synchronized ([MGXCT class]) { inflight--; } }
            return ok && !err ? nil : [@"direct: " stringByAppendingString:errorLine(err) ?: @"refused"];
        });
        if (!r) r = swallowedSince();
        if (!r) { lastPath = @"direct"; return nil; }
        if ([r hasPrefix:@"unknown:"]) { lastPath = @"direct"; return r; }   // may have typed: never resend
        if ([mode isEqualToString:@"direct"]) { lastPath = @"direct"; return r; }
        // Refused before anything was sent: try XCTest's daemon below.
    }
    lastPath = @"daemon";
    id device = call0(NSClassFromString(@"XCUIDevice"), @"sharedDevice");
    id synth = device ? call0(device, @"eventSynthesizer") : nil;
    SEL sel = NSSelectorFromString(@"synthesizeEvent:completion:");
    id target = synth;
    if (![target respondsToSelector:sel]) {
        target = call0([self daemonSession], @"daemonProxy");
        sel = NSSelectorFromString(@"_XCT_synthesizeEvent:completion:");
        if (![target respondsToSelector:sel]) return @"no XCTest event synthesizer (automation not started)";
        lastPath = @"daemon_proxy";
    }
    NSString *r = waitFor(timeout, ^(void (^done)(NSString *)) {
        ((void (*)(id, SEL, id, void (^)(NSError *)))objc_msgSend)(target, sel, record, ^(NSError *error) {
            done(error ? [@"daemon: " stringByAppendingString:errorLine(error)] : nil);
        });
    });
    return r ?: swallowedSince();
}

/// What the runner side of XCTest says about itself, for the log and device.health:
/// the daemon session's class, the properties it answers among a few known names,
/// and its method names about automation / authorization / events (names only).
+ (NSDictionary *)sessionDiagnostics {
    NSMutableDictionary *d = [NSMutableDictionary dictionary];
    @try {
        id session = [self daemonSession];
        d[@"session_opened"] = @(sharedOpened);
        if (!session) { d[@"session"] = @"none"; return d.copy; }
        d[@"session_class"] = NSStringFromClass([session class]);
        NSMutableDictionary *props = [NSMutableDictionary dictionary];
        for (NSString *k in @[@"daemonProtocolVersion", @"daemonCapabilities", @"isAutomationModeEnabled", @"automationModeEnabled",
                              @"supportsAutomationMode", @"useLegacyEventCoordinateTransformationPath",
                              @"usePointTransformationsForOrientation", @"supportsHIDEventSynthesis", @"isInvalidated", @"invalidated"]) {
            SEL s = NSSelectorFromString(k);
            if (![session respondsToSelector:s]) continue;
            @try {
                id v = [session valueForKey:k];
                if (v) props[k] = [v isKindOfClass:[NSNumber class]] || [v isKindOfClass:[NSString class]] ? v : [[v description] substringToIndex:MIN((NSUInteger)300, [[v description] length])];
            } @catch (NSException *x) {}
        }
        d[@"session_properties"] = props;
        NSMutableArray *names = [NSMutableArray array];
        for (Class c = [session class]; c && c != [NSObject class]; c = class_getSuperclass(c)) {
            unsigned int n = 0;
            Method *ms = class_copyMethodList(c, &n);
            for (unsigned int i = 0; i < n; i++) {
                NSString *name = NSStringFromSelector(method_getName(ms[i]));
                NSString *l = name.lowercaseString;
                if (([l containsString:@"automation"] || [l containsString:@"authoriz"] || [l containsString:@"synthesize"]) && ![names containsObject:name]) [names addObject:name];
            }
            free(ms);
        }
        d[@"session_methods"] = [names sortedArrayUsingSelector:@selector(compare:)];
        id proxy = call0(session, @"daemonProxy");
        if (proxy) d[@"proxy_class"] = NSStringFromClass([proxy class]);
        id ax = axClient();
        d[@"ax_client"] = ax ? NSStringFromClass([ax class]) : @"none";
        d[@"event_path_setting"] = eventPathSetting();
        d[@"last_event_path"] = lastPath ?: @"";
        d[@"enable_pending"] = @([self automationPending]);
    } @catch (NSException *e) {
        d[@"error"] = describeException(e);
    }
    return d.copy;
}

+ (NSString *)typeText:(NSString *)text speed:(NSInteger)speed {
    return [self typeText:text speed:speed timeout:10 + 1.5 * text.length / (double)MAX(speed, (NSInteger)1)];
}

+ (NSString *)tapAt:(CGPoint)point {
    return [self tapAt:point orientation:recordOrientation() convert:YES];
}

+ (NSString *)tapAt:(CGPoint)point recordOrientation:(NSInteger)orientation {
    return [self tapAt:point orientation:(long)orientation convert:NO];
}

/// convert = YES: `point` is in UI points and eventPoint() turns it (the 27+ path, as
/// device-tested); NO: `point` is already in the event's space (Orient.eventPoint,
/// below 27) and the record gets `orientation` as given.
+ (NSString *)tapAt:(CGPoint)point orientation:(long)orientation convert:(BOOL)convert {
    guardAssertions();
    if ([self synthesizing]) return @"busy: an earlier XCTest event has not returned yet";
    @try {
        Class recordClass = NSClassFromString(@"XCSynthesizedEventRecord");
        Class pathClass = NSClassFromString(@"XCPointerEventPath");
        if (!recordClass || !pathClass) return @"XCTest event classes not loaded";
        id record = ((id (*)(id, SEL, id, long))objc_msgSend)([recordClass alloc], NSSelectorFromString(@"initWithName:interfaceOrientation:"), @"tap", orientation);
        SEL initTouch = NSSelectorFromString(@"initForTouchAtPoint:offset:");
        id path = [pathClass alloc];
        if (!record || ![path respondsToSelector:initTouch]) return @"no XCPointerEventPath initForTouchAtPoint:offset:";
        path = ((id (*)(id, SEL, CGPoint, double))objc_msgSend)(path, initTouch, convert ? eventPoint(point) : point, 0.0);
        SEL lift = NSSelectorFromString(@"liftUpAtOffset:");
        if (![path respondsToSelector:lift]) return @"no XCPointerEventPath liftUpAtOffset:";
        ((void (*)(id, SEL, double))objc_msgSend)(path, lift, 0.05);
        ((void (*)(id, SEL, id))objc_msgSend)(record, NSSelectorFromString(@"addPointerEventPath:"), path);
        return [self synthesize:record timeout:5];
    } @catch (NSException *e) {
        return describeException(e);
    }
}

static NSArray *snapshotAttributes(void);

+ (NSString *)gesture:(NSArray<NSArray<NSArray<NSNumber *> *> *> *)fingers name:(NSString *)name {
    return [self gesture:fingers name:name orientation:recordOrientation() convert:YES];
}

+ (NSString *)gesture:(NSArray<NSArray<NSArray<NSNumber *> *> *> *)fingers name:(NSString *)name recordOrientation:(NSInteger)orientation {
    return [self gesture:fingers name:name orientation:(long)orientation convert:NO];
}

/// convert as in tapAt:orientation:convert:.
+ (NSString *)gesture:(NSArray<NSArray<NSArray<NSNumber *> *> *> *)fingers name:(NSString *)name orientation:(long)orientation convert:(BOOL)convert {
    guardAssertions();
    if ([self synthesizing]) return @"busy: an earlier XCTest event has not returned yet";
    if (fingers.count == 0) return @"no fingers";
    @try {
        Class recordClass = NSClassFromString(@"XCSynthesizedEventRecord");
        Class pathClass = NSClassFromString(@"XCPointerEventPath");
        if (!recordClass || !pathClass) return @"XCTest event classes not loaded";
        id record = ((id (*)(id, SEL, id, long))objc_msgSend)([recordClass alloc], NSSelectorFromString(@"initWithName:interfaceOrientation:"), name, orientation);
        SEL initTouch = NSSelectorFromString(@"initForTouchAtPoint:offset:");
        SEL move = NSSelectorFromString(@"moveToPoint:atOffset:");
        SEL lift = NSSelectorFromString(@"liftUpAtOffset:");
        double last = 0;
        for (NSArray<NSArray<NSNumber *> *> *finger in fingers) {
            if (finger.count == 0) continue;
            NSArray<NSNumber *> *first = finger.firstObject;
            if (first.count < 3) return @"each point is [x, y, t]";
            id path = [pathClass alloc];
            if (![path respondsToSelector:initTouch] || ![path respondsToSelector:lift]) return @"no XCPointerEventPath touch selectors";
            CGPoint raw0 = CGPointMake(first[0].doubleValue, first[1].doubleValue);
            CGPoint p0 = convert ? eventPoint(raw0) : raw0;
            path = ((id (*)(id, SEL, CGPoint, double))objc_msgSend)(path, initTouch, p0, first[2].doubleValue);
            double t = first[2].doubleValue;
            for (NSUInteger i = 1; i < finger.count; i++) {
                NSArray<NSNumber *> *pt = finger[i];
                if (pt.count < 3) return @"each point is [x, y, t]";
                t = MAX(t, pt[2].doubleValue);
                if (![path respondsToSelector:move]) return @"no XCPointerEventPath moveToPoint:atOffset:";
                CGPoint raw = CGPointMake(pt[0].doubleValue, pt[1].doubleValue);
                ((void (*)(id, SEL, CGPoint, double))objc_msgSend)(path, move, convert ? eventPoint(raw) : raw, t);
            }
            // A finger with one point is a tap: it lifts 50 ms later.
            double up = finger.count == 1 ? t + 0.05 : t;
            ((void (*)(id, SEL, double))objc_msgSend)(path, lift, up);
            last = MAX(last, up);
            ((void (*)(id, SEL, id))objc_msgSend)(record, NSSelectorFromString(@"addPointerEventPath:"), path);
        }
        return [self synthesize:record timeout:last + 5];
    } @catch (NSException *e) {
        return describeException(e);
    }
}

static NSString *lastHitError = @"";

+ (NSString *)lastHitError { @synchronized ([MGXCT class]) { return lastHitError; } }

static void setHitError(NSString *e) { @synchronized ([MGXCT class]) { lastHitError = e ?: @""; } }

+ (NSDictionary *)elementAtPoint:(CGPoint)point timeout:(NSTimeInterval)timeout {
    id proxy = [MGXCT sessionOpened] ? call0([MGXCT daemonSession], @"daemonProxy") : nil;
    SEL s = NSSelectorFromString(@"_XCT_requestElementAtPoint:reply:");
    if (!proxy || ![proxy respondsToSelector:s]) { setHitError(@"no daemon proxy (XCTest session not open)"); return nil; }
    setHitError(@"no_reply");
    __block NSDictionary *found = nil;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    NSThread *t = [[NSThread alloc] initWithBlock:^{
        guardAssertions();
        @try {
            __block id element = nil;
            __block NSString *refusal = nil;
            dispatch_semaphore_t got = dispatch_semaphore_create(0);
            ((void (*)(id, SEL, CGPoint, void (^)(id, NSError *)))objc_msgSend)(proxy, s, point, ^(id el, NSError *e) {
                // The error is kept (it used to be dropped, so a refusal read as "no answer").
                if (e) refusal = [@"refused: " stringByAppendingString:errorLine(e)];
                else element = el;
                dispatch_semaphore_signal(got);
            });
            if (dispatch_semaphore_wait(got, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC))) != 0) {
                setHitError(@"no_reply");
                dispatch_semaphore_signal(sem);
                return;
            }
            if (!element) { setHitError(refusal ?: @"empty"); dispatch_semaphore_signal(sem); return; }
            setHitError(@"");
            id ax = axClient();
            SEL rs = NSSelectorFromString(@"requestSnapshotForElement:attributes:parameters:error:");
            NSMutableDictionary *params = [NSMutableDictionary dictionary];
            id base = call0(ax, @"defaultParameters");
            if ([base isKindOfClass:[NSDictionary class]]) [params addEntriesFromDictionary:base];
            params[@"maxDepth"] = @2;          // the element and what it holds (a cell's text)
            params[@"maxChildren"] = @8;
            NSMutableDictionary *o = [NSMutableDictionary dictionaryWithDictionary:@{@"pid": @(pidOf(element))}];
            if ([ax respondsToSelector:rs]) {
                NSError *err = nil;
                id result = ((id (*)(id, SEL, id, id, id, NSError **))objc_msgSend)(ax, rs, element, snapshotAttributes(), params, &err);
                id snap = nil;
                @try { snap = [result valueForKey:@"_rootElementSnapshot"]; } @catch (NSException *x) {}
                if (!snap) snap = result;
                id dict = snap ? call0(snap, @"dictionaryRepresentation") : nil;
                if ([dict isKindOfClass:[NSDictionary class]]) {
                    NSInteger left = 12;
                    [o addEntriesFromDictionary:convert(dict, 0, &left, CGRectZero)];
                }
            }
            @synchronized ([MGXCT class]) { found = o.copy; }
        } @catch (NSException *e) {}
        dispatch_semaphore_signal(sem);
    }];
    t.name = @"MGXCT.elementAtPoint";
    [t start];
    dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)((timeout + 0.5) * NSEC_PER_SEC)));
    @synchronized ([MGXCT class]) { return found; }
}

+ (NSString *)typeText:(NSString *)text speed:(NSInteger)speed timeout:(NSTimeInterval)timeout {
    if (speed < 1) speed = 1;
    guardAssertions();
    // An earlier type that timed out may still be going: sending more now
    // would stack up behind it (and could double the text).
    if ([self synthesizing]) return @"busy: the previous typing has not returned from XCTest yet";
    @try {
        Class recordClass = NSClassFromString(@"XCSynthesizedEventRecord");
        Class pathClass = NSClassFromString(@"XCPointerEventPath");
        if (!recordClass || !pathClass) return @"XCTest event classes not loaded";
        id record = ((id (*)(id, SEL, id, long))objc_msgSend)([recordClass alloc], NSSelectorFromString(@"initWithName:interfaceOrientation:"), @"type", recordOrientation());
        id path = ((id (*)(id, SEL))objc_msgSend)([pathClass alloc], NSSelectorFromString(@"initForTextInput"));
        if (!record || !path) return @"could not build the typing event";
        // typingSpeed in characters per second, as XCUIElement.typeText uses.
        ((void (*)(id, SEL, id, double, long, BOOL))objc_msgSend)(path, NSSelectorFromString(@"typeText:atOffset:typingSpeed:shouldRedact:"), text, 0.0, (long)speed, NO);
        ((void (*)(id, SEL, id))objc_msgSend)(record, NSSelectorFromString(@"addPointerEventPath:"), path);
        return [self synthesize:record timeout:timeout];
    } @catch (NSException *e) {
        return describeException(e);
    }
}

// MARK: the tree, read straight from the accessibility client (WebDriverAgent's
// FBXCAXClientProxy snapshotForElement:attributes:inDepth:). No XCUIApplication:
// creating one makes XCTest wait for the app and report a timeout as a test
// failure, which with no test running ends the app (crash 2026-12-25 05:59).

static NSArray *snapshotAttributes(void) {
    static NSArray *names;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        Class c = NSClassFromString(@"XCElementSnapshot");
        SEL s = NSSelectorFromString(@"sanitizedElementSnapshotHierarchyAttributesForAttributes:isMacOS:");
        if ([c respondsToSelector:s]) names = ((id (*)(id, SEL, id, BOOL))objc_msgSend)(c, s, nil, NO);
    });
    return names;
}

/// The accessibility element of an active app: by pid, or SpringBoard (the
/// system application) for pid 0.
static id elementFor(int pid, NSString **error) {
    id ax = axClient();
    if (!ax) { *error = @"XCTest accessibility client not loaded"; return nil; }
    if (pid <= 0) {
        id sys = call0(ax, @"systemApplication");
        if (!sys) *error = @"no system application element";
        return sys;
    }
    NSArray *apps = call0(ax, @"activeApplications");
    for (id el in [apps isKindOfClass:[NSArray class]] ? apps : @[]) {
        if (pidOf(el) == pid) return el;
    }
    *error = [NSString stringWithFormat:@"not_active: pid %d is no longer an active app", pid];
    return nil;
}

static NSDictionary *keyboardFocusIn(id snap, int depth) {
    if (!snap || depth > 80) return nil;
    @try {
        if ([[snap valueForKey:@"hasKeyboardFocus"] boolValue]) {
            return @{@"type": [snap valueForKey:@"elementType"] ?: @0,
                     @"value": str([snap valueForKey:@"value"]),
                     @"label": str([snap valueForKey:@"label"])};
        }
    } @catch (NSException *x) { return nil; }
    NSArray *kids = nil;
    @try { kids = [snap valueForKey:@"children"]; } @catch (NSException *x) {}
    for (id c in [kids isKindOfClass:[NSArray class]] ? kids : @[]) {
        NSDictionary *f = keyboardFocusIn(c, depth + 1);
        if (f) return f;
    }
    return nil;
}

+ (NSDictionary *)treeOfPid:(int)pid error:(NSString **)error {
    return [MGXCT treeOfPid:pid depth:-1 maxChildren:-1 error:error];
}

/// This read's limits over the swizzled defaults (which carry the global ones).
static id withLimits(id params, int depth, int maxChildren) {
    if (depth < 0 && maxChildren < 0) return params;
    NSMutableDictionary *m = [NSMutableDictionary dictionaryWithDictionary:[params isKindOfClass:[NSDictionary class]] ? params : @{}];
    if (depth > 0) m[@"maxDepth"] = @(depth);
    else if (depth == 0) [m removeObjectForKey:@"maxDepth"];
    if (maxChildren > 0) {
        m[@"maxChildren"] = @(maxChildren);
        m[@"maxArrayCount"] = @(maxChildren);
    } else if (maxChildren == 0) {
        [m removeObjectForKey:@"maxChildren"];
        [m removeObjectForKey:@"maxArrayCount"];
    }
    return m.copy;
}

+ (NSDictionary *)treeOfPid:(int)pid depth:(int)depth maxChildren:(int)maxChildren error:(NSString **)error {
    NSString *e = nil;
    @try {
        id el = elementFor(pid, &e);
        if (!el) { if (error) *error = e; return nil; }
        id ax = axClient();
        SEL rs = NSSelectorFromString(@"requestSnapshotForElement:attributes:parameters:error:");
        if (![ax respondsToSelector:rs]) { if (error) *error = @"requestSnapshotForElement: missing"; return nil; }
        id params = withLimits(call0(ax, @"defaultParameters"), depth, maxChildren);
        NSError *err = nil;
        id result = ((id (*)(id, SEL, id, id, id, NSError **))objc_msgSend)(ax, rs, el, snapshotAttributes(), params, &err);
        if (!result) { if (error) *error = err.localizedDescription ?: @"no snapshot"; return nil; }
        id snap = nil;
        @try { snap = [result valueForKey:@"_rootElementSnapshot"]; } @catch (NSException *x) {}
        if (!snap) snap = result;
        id dict = call0(snap, @"dictionaryRepresentation");
        if (![dict isKindOfClass:[NSDictionary class]]) { if (error) *error = @"snapshot has no dictionaryRepresentation"; return nil; }
        NSInteger left = 3000;
        NSDictionary *rf = frameOf(((NSDictionary *)dict)[@"frame"]);
        // Square, the longer side both ways: XCTest can report a landscape app's own
        // frame with portrait sizes (WebDriverAgent's FBAdjustDimensionsForApplication),
        // and pruning by it would drop what sits right of the portrait width.
        CGFloat side = MAX([rf[@"width"] doubleValue], [rf[@"height"] doubleValue]);
        CGRect screen = CGRectMake([rf[@"x"] doubleValue], [rf[@"y"] doubleValue], side, side);
        NSMutableDictionary *tree = [convert(dict, 0, &left, screen) mutableCopy];
        // The field being typed into, read from the snapshot objects themselves
        // (WebDriverAgent's fb_hasKeyboardFocus): dictionaryRepresentation may
        // leave hasKeyboardFocus out.
        NSDictionary *focus = keyboardFocusIn(snap, 0);
        if (focus) tree[@"keyboard_focus"] = focus;
        return tree;
    } @catch (NSException *x) {
        if (error) *error = describeException(x);
        return nil;
    }
}

static NSMutableSet<NSNumber *> *busyApps;

+ (NSDictionary *)treeOfPid:(int)pid timeout:(NSTimeInterval)timeout error:(NSString **)error {
    return [MGXCT treeOfPid:pid timeout:timeout depth:-1 maxChildren:-1 error:error];
}

+ (NSDictionary *)treeOfPid:(int)pid timeout:(NSTimeInterval)timeout depth:(int)depth maxChildren:(int)maxChildren error:(NSString **)error {
    NSNumber *key = @(pid);
    @synchronized ([MGXCT class]) {
        if (!busyApps) busyApps = [NSMutableSet set];
        if ([busyApps containsObject:key]) {
            if (error) *error = [NSString stringWithFormat:@"app_unresponsive: pid %d has not answered an earlier read yet; a screenshot and taps still work", pid];
            return nil;
        }
        [busyApps addObject:key];
    }
    // The read runs on its own thread: an app whose main thread is stuck never
    // answers, and that must not hold up every later call.
    NSMutableDictionary *box = [NSMutableDictionary dictionary];
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    NSThread *t = [[NSThread alloc] initWithBlock:^{
        guardAssertions();
        NSString *e = nil;
        NSDictionary *tree = [MGXCT treeOfPid:pid depth:depth maxChildren:maxChildren error:&e];
        @synchronized (box) {
            if (tree) box[@"tree"] = tree;
            if (e) box[@"error"] = e;
        }
        @synchronized ([MGXCT class]) { [busyApps removeObject:key]; }
        dispatch_semaphore_signal(sem);
    }];
    t.name = @"MGXCT.tree";
    [t start];
    if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC))) != 0) {
        if (error) *error = [NSString stringWithFormat:@"app_unresponsive: pid %d did not answer within %.0f s; a screenshot and taps still work", pid, timeout];
        return nil;
    }
    @synchronized (box) {
        if (error) *error = box[@"error"];
        return box[@"tree"];
    }
}

// MARK: runner_mode test_host
//
// A real UI test runner differs from the in-process XCTest above in two ways that
// iPadOS 26 may check (2027-01-02: authorize "true", automation on, reads fine,
// every action "Not authorized for performing UI testing actions"): XCTest's own
// driver joins the IDE's test session (testRunnerReady -> configuration ->
// startExecutingTestPlan), and a test is running. Here XCTest's driver runs in
// this app as in a host app with an injected test bundle (what
// libXCTestBundleInject / idb's FBXCTestMain do): _XCTestMain on the main run
// loop, with the app's own PlugIns/MuseGadgetRunner.xctest, whose one test spins
// the main run loop for as long as the app runs, so the app stays responsive.

static BOOL hostScheduled = NO, hostRunning = NO, hostBundleLoaded = NO, hostMainFound = NO, hostLocal = NO;
static NSDate *hostStartedAt = nil;
static NSString *hostFailure = nil;
static NSString *const hostExitKey = @"xct_test_host_exit";

static void hostAtExit(void) {
    if (!hostScheduled) return;
    // XCTest ends its process when its test plan ends or its IDE goes away: say so next launch.
    NSUserDefaults *d = [NSUserDefaults standardUserDefaults];
    [d setObject:@{@"at": @([[NSDate date] timeIntervalSince1970]), @"running": @(hostRunning),
                   @"age_s": @(hostStartedAt ? -[hostStartedAt timeIntervalSinceNow] : 0)} forKey:hostExitKey];
    [d synchronize];
}

+ (NSDictionary *)takeTestHostExit {
    NSUserDefaults *d = [NSUserDefaults standardUserDefaults];
    NSDictionary *e = [d dictionaryForKey:hostExitKey];
    if (e) [d removeObjectForKey:hostExitKey];
    return e;
}

+ (BOOL)testHostRunning { @synchronized ([MGXCT class]) { return hostRunning; } }

+ (NSDictionary *)testHostState {
    @synchronized ([MGXCT class]) {
        return @{@"scheduled": @(hostScheduled), @"running": @(hostRunning), @"bundle_loaded": @(hostBundleLoaded),
                 @"xctest_main": @(hostMainFound), @"config": hostLocal ? @"local" : @"ide",
                 @"started_s_ago": @(hostStartedAt ? (int)-[hostStartedAt timeIntervalSinceNow] : -1),
                 @"failure": hostFailure ?: @""};
    }
}

+ (void)markSessionOpenedByXCTest {
    sharedOpened = YES;
    if (deferAX) { deferAX = NO; [self tuneAXTimeout]; }
}

+ (void)deferSessionUse { deferAX = YES; }

+ (NSString *)startTestHost:(NSString *)bundlePath sessionId:(NSString *)sessionId localConfig:(BOOL)localConfig {
    @synchronized ([MGXCT class]) {
        if (hostScheduled) return nil;      // once per process: XCTest's driver cannot start twice
    }
    if (sharedOpened) return @"XCTest's daemon session is already open in this process (in-process runner): the test host needs a fresh process";
    NSUUID *uuid = [[NSUUID alloc] initWithUUIDString:sessionId];
    if (!uuid) return [NSString stringWithFormat:@"bad session id %@", sessionId];
    if (![[NSFileManager defaultManager] fileExistsAtPath:bundlePath]) {
        return [NSString stringWithFormat:@"runner_bundle_missing: %@ is not in the app (the signing tool may have removed PlugIns)", bundlePath.lastPathComponent];
    }
    // What a test host is launched with (Xcode / idevice for iOS 17+): the
    // configuration comes from the IDE over testmanagerd, hence the empty path.
    setenv("XCTestSessionIdentifier", sessionId.uppercaseString.UTF8String, 1);
    setenv("XCTestManagerVariant", "DDI", 1);
    setenv("XCTestBundlePath", bundlePath.fileSystemRepresentation, 1);
    setenv("XCTestConfigurationFilePath", "", 1);
    NSBundle *bundle = [NSBundle bundleWithPath:bundlePath];
    NSError *err = nil;
    if (!bundle || ![bundle loadAndReturnError:&err]) {
        @synchronized ([MGXCT class]) { hostFailure = [NSString stringWithFormat:@"load bundle: %@", err.localizedDescription ?: @"?"]; }
        return [NSString stringWithFormat:@"runner bundle did not load: %@", errorLine(err) ?: @"?"];
    }
    hostBundleLoaded = YES;
    void (*xctMain)(id) = (void (*)(id))dlsym(RTLD_DEFAULT, "_XCTestMain");
    if (!xctMain) return @"_XCTestMain not found in the Developer Disk Image's XCTest";
    hostMainFound = YES;
    id config = nil;
    @try {
        Class cfgClass = NSClassFromString(@"XCTestConfiguration");
        // A configuration left active by the in-process runner would be taken
        // instead of the IDE's: clear it (the IDE's, or ours below, becomes active).
        SEL setActive = NSSelectorFromString(@"setActiveTestConfiguration:");
        if ([cfgClass respondsToSelector:setActive]) ((void (*)(id, SEL, id))objc_msgSend)(cfgClass, setActive, nil);
        if (localConfig && cfgClass) {
            config = [cfgClass new];
            [config setValue:[NSURL fileURLWithPath:bundlePath] forKey:@"testBundleURL"];
            [config setValue:uuid forKey:@"sessionIdentifier"];
            [config setValue:@"MuseGadgetRunner" forKey:@"productModuleName"];
            [config setValue:@"/System/Developer/Library/PrivateFrameworks/XCTAutomationSupport.framework" forKey:@"automationFrameworkPath"];
            for (NSString *k in @[@"initializeForUITesting", @"reportResultsToIDE", @"testsMustRunOnMainThread", @"reportActivities"]) [config setValue:@YES forKey:k];
            for (NSString *k in @[@"testsDrivenByIDE", @"disablePerformanceMetrics"]) [config setValue:@NO forKey:k];
        }
    } @catch (NSException *x) {
        return [@"configuration: " stringByAppendingString:describeException(x)];
    }
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        atexit(hostAtExit);
        [[NSNotificationCenter defaultCenter] addObserverForName:@"MGTestHostRunning" object:nil queue:nil usingBlock:^(NSNotification *n) {
            @synchronized ([MGXCT class]) { hostRunning = YES; }
            sharedOpened = YES;         // XCTest's driver opened the shared daemon session
        }];
    });
    @synchronized ([MGXCT class]) {
        hostScheduled = YES;
        hostLocal = localConfig;
        hostStartedAt = [NSDate date];
    }
    // On the main run loop, as after a host app's launch. It does not return while
    // the test runs (the test spins the run loop itself).
    CFRunLoopRef main = CFRunLoopGetMain();
    CFRunLoopPerformBlock(main, kCFRunLoopCommonModes, ^{
        guardAssertions();
        @try {
            xctMain(config);
        } @catch (NSException *x) {
            @synchronized ([MGXCT class]) { hostFailure = describeException(x); }
            NSLog(@"MGXCT: _XCTestMain raised %@", describeException(x));
        }
        @synchronized ([MGXCT class]) { if (!hostFailure) hostFailure = @"_XCTestMain returned (the test plan ended)"; hostRunning = NO; }
    });
    CFRunLoopWakeUp(main);
    return nil;
}

// MARK: stage 1 for the in-process runner

/// Wait for a reply block on its own thread, at most `timeout` s.
static NSString *replyWithin(NSTimeInterval timeout, void (^start)(void (^done)(NSString *))) {
    NSString *r = onOwnThread(timeout + 0.5, @"MGXCT.stage1", ^NSString *{
        return waitFor(timeout, start) ?: @"ok";
    });
    return r ?: @"ok";
}

+ (NSDictionary *)finishUIAutomationInit:(NSString *)sessionId {
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    id session = [self daemonSession];
    if (!session) return @{@"error": @"daemon session: none"};
    // 1. The configuration names the IDE's session (useSession: ran before
    //    XCTest loaded, so the class was not there to take it).
    @try {
        id cfg = call0(NSClassFromString(@"XCTestConfiguration"), @"activeTestConfiguration");
        NSUUID *u = [[NSUUID alloc] initWithUUIDString:sessionId];
        if (cfg && u) {
            [cfg setValue:u forKey:@"sessionIdentifier"];
            [cfg setValue:@YES forKey:@"initializeForUITesting"];
            [cfg setValue:@YES forKey:@"testsMustRunOnMainThread"];
            out[@"config_session"] = @"ok";
        } else {
            out[@"config_session"] = cfg ? @"bad session id" : @"none (no active configuration)";
        }
    } @catch (NSException *x) { out[@"config_session"] = describeException(x); }
    // 2. finishInitializationForUIAutomation (a runner calls it once UI testing is set up).
    SEL fc = NSSelectorFromString(@"finishInitializationForUIAutomationWithCompletion:");
    SEL f0 = NSSelectorFromString(@"finishInitializationForUIAutomation");
    if ([session respondsToSelector:fc]) {
        out[@"finish_init"] = replyWithin(4, ^(void (^done)(NSString *)) {
            ((void (*)(id, SEL, void (^)(NSError *)))objc_msgSend)(session, fc, ^(NSError *e) { done(e ? errorLine(e) : nil); });
        });
    } else if ([session respondsToSelector:f0]) {
        out[@"finish_init"] = onOwnThread(4, @"MGXCT.finishInit", ^NSString *{
            ((void (*)(id, SEL))objc_msgSend)(session, f0);
            return nil;
        }) ?: @"ok (returned)";
    } else {
        out[@"finish_init"] = @"not available";
    }
    // 3. requestAutomationSessionForTestTargetWithPID: for this pid (the reply's
    //    arguments are only looked at for being there: their types are not known).
    SEL ra = NSSelectorFromString(@"requestAutomationSessionForTestTargetWithPID:preferredBackendPath:reply:");
    if ([session respondsToSelector:ra]) {
        out[@"automation_session"] = replyWithin(4, ^(void (^done)(NSString *)) {
            ((void (*)(id, SEL, int, id, void (^)(void *, void *)))objc_msgSend)(session, ra, getpid(), nil, ^(void *a, void *b) {
                done([NSString stringWithFormat:@"replied (first %@, second %@)", a ? @"set" : @"nil", b ? @"set" : @"nil"]);
            });
        });
    } else {
        out[@"automation_session"] = @"not available";
    }
    // 4. The daemon's socket to the IDE session (what XCTest's driver asks for):
    //    testmanagerd ties this runner to the IDE's session when it answers.
    id proxy = call0(session, @"daemonProxy");
    SEL rs = NSSelectorFromString(@"_XCT_requestSocketForSessionIdentifier:reply:");
    NSUUID *u = [[NSUUID alloc] initWithUUIDString:sessionId];
    if (proxy && u && [proxy respondsToSelector:rs]) {
        out[@"ide_socket"] = replyWithin(4, ^(void (^done)(NSString *)) {
            ((void (*)(id, SEL, id, void (^)(NSFileHandle *)))objc_msgSend)(proxy, rs, u, ^(NSFileHandle *h) {
                done(h ? [NSString stringWithFormat:@"got (fd %d)", h.fileDescriptor] : @"none");
            });
        });
    } else {
        out[@"ide_socket"] = @"not available";
    }
    return out.copy;
}

@end
