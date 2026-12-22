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

/// dictionaryRepresentation (keys are XCUIElementAttributeName strings) -> our shape.
static NSDictionary *convert(NSDictionary *d, int depth) {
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
    if (depth < 80) {
        for (id c in d[@"children"] ?: @[]) {
            if ([c isKindOfClass:[NSDictionary class]]) [kids addObject:convert(c, depth + 1)];
        }
    }
    o[@"children"] = kids;
    return o;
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
    return nil;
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
        return convert(dict, 0);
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

@end
