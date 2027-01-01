// MuseGadgetRunner.xctest: the test bundle of runner_mode test_host (iOS < 27, or
// when testmanagerd refuses the in-process runner). It is embedded in the app's
// PlugIns and loaded by XCTest's own driver inside Muse Gadget (MGXCT
// startTestHost, _XCTestMain), so that this process is a real UI test runner: it
// has joined the IDE's test session (the bridge) and a test is running. The one
// test never ends on its own: it spins the main run loop, so the app keeps working
// (SwiftUI, the Muse link, commands) while XCTest treats it as the current test.
// XCTest loads this bundle against the Developer Disk Image's XCTest, which the
// app has already loaded (LD_RUNPATH_SEARCH_PATHS points @rpath at /System/Developer).
#import <XCTest/XCTest.h>

@interface MGRunnerTests : XCTestCase
@end

@implementation MGRunnerTests

- (void)setUp {
    [super setUp];
    // A failed query or a refused action is not a reason to end the one test.
    self.continueAfterFailure = YES;
}

// Failures are logged, never recorded (after WebDriverAgent's FBFailureProofTestCase,
// BSD-3-Clause): a recorded failure can interrupt the test, and an ended test
// plan makes XCTest end the app.
- (void)recordIssue:(XCTIssue *)issue {
    NSString *line = [NSString stringWithFormat:@"test host: %@", issue.compactDescription ?: @"?"];
    NSLog(@"MuseGadgetRunner: %@", line);
    [[NSNotificationCenter defaultCenter] postNotificationName:@"MGXCTFailure" object:line];
}

- (void)testRunner {
    [[NSNotificationCenter defaultCenter] postNotificationName:@"MGTestHostRunning" object:nil];
    // Never returns: the test plan ending would end the app.
    for (;;) {
        @autoreleasepool {
            @try {
                [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.5]];
            } @catch (NSException *e) {
                NSLog(@"MuseGadgetRunner: exception in the run loop: %@ %@", e.name, e.reason);
            }
        }
    }
}

@end
