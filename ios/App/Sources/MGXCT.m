#import "MGXCT.h"
#import <UIKit/UIKit.h>
#import <dlfcn.h>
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
/// shape, at most `*left` nodes and 60 levels (a huge screen stays cheap).
static NSDictionary *convert(NSDictionary *d, int depth, NSInteger *left) {
    (*left)--;
    NSMutableDictionary *o = [NSMutableDictionary dictionary];
    o[@"type"] = d[@"elementType"] ?: @0;
    o[@"label"] = str(d[@"label"]);
    o[@"identifier"] = str(d[@"identifier"]);
    o[@"value"] = str(d[@"value"]);
    o[@"title"] = str(d[@"title"]);
    o[@"placeholder"] = str(d[@"placeholderValue"]);
    o[@"frame"] = frameOf(d[@"frame"]);
    o[@"enabled"] = d[@"enabled"] ?: @YES;
    o[@"selected"] = d[@"selected"] ?: @NO;
    o[@"focused"] = d[@"hasFocus"] ?: @NO;
    NSMutableArray *kids = [NSMutableArray array];
    if (depth < 60) {
        for (id c in d[@"children"] ?: @[]) {
            if (*left <= 0) { o[@"truncated"] = @YES; break; }
            if ([c isKindOfClass:[NSDictionary class]]) [kids addObject:convert(c, depth + 1, left)];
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
    [self skipIdleWaits];
    return nil;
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
    Class app = NSClassFromString(@"XCUIApplication");
    n += replaceMethod(app, @"_waitForQuiescence", ^(id me) {});
    n += replaceMethod(app, @"_waitForQuiescenceIncludingAnimationsIdle:", ^(id me, BOOL a) {});
    n += replaceMethod(app, @"_waitForQuiescenceIncludingAnimationsIdle:isPreEvent:", ^(id me, BOOL a, BOOL b) {});
    idleWaitsSkipped = n;
}

+ (int)idleWaitsSkipped { return idleWaitsSkipped; }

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

+ (id)app:(NSString *)bundleId {
    Class c = NSClassFromString(@"XCUIApplication");
    if (!c) return nil;
    return ((id (*)(id, SEL, id))objc_msgSend)([c alloc], NSSelectorFromString(@"initWithBundleIdentifier:"), bundleId);
}

+ (NSDictionary *)treeOf:(NSString *)bundleId error:(NSString **)error {
    @try {
        id app = [self app:bundleId];
        if (!app) { if (error) *error = @"XCUIApplication not loaded"; return nil; }
        NSError *err = nil;
        SEL snapSel = NSSelectorFromString(@"snapshotWithError:");
        if (![app respondsToSelector:snapSel]) { if (error) *error = @"snapshotWithError: missing"; return nil; }
        id snap = ((id (*)(id, SEL, NSError **))objc_msgSend)(app, snapSel, &err);
        if (!snap) { if (error) *error = err.localizedDescription ?: @"no snapshot"; return nil; }
        id dict = call0(snap, @"dictionaryRepresentation");
        if (![dict isKindOfClass:[NSDictionary class]]) { if (error) *error = @"snapshot has no dictionaryRepresentation"; return nil; }
        NSInteger left = 3000;
        return convert(dict, 0, &left);
    } @catch (NSException *e) {
        if (error) *error = describeException(e);
        return nil;
    }
}

+ (NSInteger)stateOf:(NSString *)bundleId error:(NSString **)error {
    @try {
        id app = [self app:bundleId];
        if (!app) { if (error) *error = @"XCUIApplication not loaded"; return -1; }
        SEL s = NSSelectorFromString(@"state");
        if (![app respondsToSelector:s]) { if (error) *error = @"state missing"; return -1; }
        return ((NSInteger (*)(id, SEL))objc_msgSend)(app, s);
    } @catch (NSException *e) {
        if (error) *error = describeException(e);
        return -1;
    }
}

+ (void)useSession:(NSString *)sessionId {
    // Read by XCTest when it starts its daemon session (as testmanagerd would
    // have set them for a runner it launched).
    setenv("XCTestSessionIdentifier", sessionId.UTF8String, 1);
    setenv("XCTestManagerVariant", "DDI", 1);
}

+ (id)daemonSession {
    Class c = NSClassFromString(@"XCTRunnerDaemonSession");
    return c ? call0(c, @"sharedSession") : nil;
}

static BOOL sharedOpened = NO;

+ (BOOL)sessionOpened { return sharedOpened; }

+ (NSString *)startAutomation:(NSTimeInterval)timeout {
    guardAssertions();
    @try {
        Class c = NSClassFromString(@"XCTRunnerDaemonSession");
        if (!c) return @"XCTRunnerDaemonSession not found";
        // XCTest opens its shared daemon session once per process; a second
        // initiate raises "Cannot initiate shared session more than once". Later
        // starts (after a failed type, a stop) only turn automation mode on again.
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
        }
        id session = [self daemonSession];
        if (!session) return @"daemon session: none";
        // Only this call: XCTest's other set-up calls end automation mode again.
        SEL enable = NSSelectorFromString(@"enableAutomationModeWithError:");
        if (![session respondsToSelector:enable]) return @"automation mode: this iOS has no enableAutomationModeWithError:";
        NSError *err = nil;
        BOOL ok = ((BOOL (*)(id, SEL, NSError **))objc_msgSend)(session, enable, &err);
        if (!ok) return [@"automation mode: " stringByAppendingString:err.localizedDescription ?: @"refused (Settings › Developer › Enable UI Automation?)"];
        [self noEventConfirmationDelay];
        return nil;
    } @catch (NSException *e) {
        return describeException(e);
    }
}

+ (NSString *)frontOf:(NSArray<NSString *> *)bundleIds timeout:(NSTimeInterval)timeout {
    if (bundleIds.count == 0) return nil;
    __block NSString *found = nil;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    NSThread *t = [[NSThread alloc] initWithBlock:^{
        guardAssertions();
        for (NSString *b in bundleIds) {
            NSString *err = nil;
            if ([MGXCT stateOf:b error:&err] == 4) { @synchronized ([MGXCT class]) { found = b; } break; }
        }
        dispatch_semaphore_signal(sem);
    }];
    t.name = @"MGXCT.front";
    [t start];
    dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC)));
    @synchronized ([MGXCT class]) { return found; }
}

/// Send a synthesized event record through XCTest; nil = delivered.
static NSString *lastPath = @"";

+ (NSString *)lastPath { return lastPath; }

+ (NSString *)synthesize:(id)record timeout:(NSTimeInterval)timeout {
    // 1. The record synthesizes itself in this process: no daemon round trip and
    //    no idle waits. Run on its own thread so a stuck call cannot hold us.
    SEL direct = NSSelectorFromString(@"synthesizeWithError:");
    if ([record respondsToSelector:direct]) {
        NSString *r = onOwnThread(timeout, @"MGXCT.synthesize", ^NSString *{
            NSError *err = nil;
            BOOL ok = ((BOOL (*)(id, SEL, NSError **))objc_msgSend)(record, direct, &err);
            return ok && !err ? nil : [@"direct: " stringByAppendingString:err.localizedDescription ?: @"refused"];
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
    }
    return waitFor(timeout, ^(void (^done)(NSString *)) {
        ((void (*)(id, SEL, id, void (^)(NSError *)))objc_msgSend)(target, sel, record, ^(NSError *error) {
            done(error.localizedDescription);
        });
    });
}

+ (NSString *)typeText:(NSString *)text {
    guardAssertions();
    @try {
        Class recordClass = NSClassFromString(@"XCSynthesizedEventRecord");
        Class pathClass = NSClassFromString(@"XCPointerEventPath");
        if (!recordClass || !pathClass) return @"XCTest event classes not loaded";
        id record = ((id (*)(id, SEL, id, long))objc_msgSend)([recordClass alloc], NSSelectorFromString(@"initWithName:interfaceOrientation:"), @"type", 1);
        id path = ((id (*)(id, SEL))objc_msgSend)([pathClass alloc], NSSelectorFromString(@"initForTextInput"));
        if (!record || !path) return @"could not build the typing event";
        // typingSpeed in characters per second, as XCUIElement.typeText uses.
        ((void (*)(id, SEL, id, double, long, BOOL))objc_msgSend)(path, NSSelectorFromString(@"typeText:atOffset:typingSpeed:shouldRedact:"), text, 0.0, 60, NO);
        ((void (*)(id, SEL, id))objc_msgSend)(record, NSSelectorFromString(@"addPointerEventPath:"), path);
        return [self synthesize:record timeout:10 + text.length / 10.0];
    } @catch (NSException *e) {
        return describeException(e);
    }
}

static NSMutableSet<NSString *> *busyApps;

+ (NSDictionary *)treeOf:(NSString *)bundleId timeout:(NSTimeInterval)timeout error:(NSString **)error {
    @synchronized ([MGXCT class]) {
        if (!busyApps) busyApps = [NSMutableSet set];
        if ([busyApps containsObject:bundleId]) {
            if (error) *error = [NSString stringWithFormat:@"app_unresponsive: %@ has not answered an earlier read yet; a screenshot and taps still work", bundleId];
            return nil;
        }
        [busyApps addObject:bundleId];
    }
    // The read runs on its own thread: an app whose main thread is stuck never
    // answers, and that must not hold up every later call.
    NSMutableDictionary *box = [NSMutableDictionary dictionary];
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        guardAssertions();
        NSString *e = nil;
        NSDictionary *t = [MGXCT treeOf:bundleId error:&e];
        @synchronized (box) {
            if (t) box[@"tree"] = t;
            if (e) box[@"error"] = e;
        }
        @synchronized ([MGXCT class]) { [busyApps removeObject:bundleId]; }
        dispatch_semaphore_signal(sem);
    });
    if (dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(timeout * NSEC_PER_SEC))) != 0) {
        if (error) *error = [NSString stringWithFormat:@"app_unresponsive: %@ did not answer within %.0f s; a screenshot and taps still work", bundleId, timeout];
        return nil;
    }
    @synchronized (box) {
        if (error) *error = box[@"error"];
        return box[@"tree"];
    }
}

@end
