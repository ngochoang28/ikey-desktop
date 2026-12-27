// IKTouchSocketServer.inc.m
// Embedded low-latency binary TCP multi-touch server for iKeyDesktop (port 8200).
// Uses ARC-safe Objective-C @protocols (ZERO raw objc_msgSend on init... methods!)
// and dispatches XCTest synthesis safely on the main queue with @try/@catch isolation.

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <XCTest/XCTest.h>
#import <objc/runtime.h>

#include <arpa/inet.h>
#include <errno.h>
#include <mach/mach_time.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Weverything"

@protocol IKXCSynthesizedEventRecordProto <NSObject>
@optional
- (instancetype)initWithName:(NSString *)name interfaceOrientation:(UIInterfaceOrientation)orientation;
- (instancetype)initWithName:(NSString *)name;
- (void)addPointerEventPath:(id)path;
- (BOOL)synthesizeWithError:(NSError **)error;
@end

@protocol IKXCPointerEventPathProto <NSObject>
@optional
- (instancetype)initForTouchAtPoint:(CGPoint)point offset:(double)offset;
- (void)setIndex:(NSUInteger)index;
- (void)moveToPoint:(CGPoint)point atOffset:(double)offset;
- (void)liftUpAtOffset:(double)offset;
@end

@protocol IKXCPointerEventProto <NSObject>
@optional
- (void)setOffset:(double)offset;
@end

@protocol IKXCEventSynthesizerProto <NSObject>
@optional
+ (id)sharedSession;
- (id)eventSynthesizer;
- (void)synthesizeEvent:(id)record completion:(void (^)(NSError *error))completion;
- (void)_XCT_synthesizeEvent:(id)record completion:(void (^)(NSError *error))completion;
@end

@protocol IKFBXCTestDaemonsProxyProto <NSObject>
@optional
+ (BOOL)synthesizeEventWithRecord:(id)record error:(NSError **)error;
+ (id)testRunnerProxy;
@end

static uint32_t ik_read_u32_be(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static uint16_t ik_read_u16_be(const uint8_t *p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static float ik_read_f32_be(const uint8_t *p) {
    uint32_t bits = ik_read_u32_be(p);
    float val = 0.0f;
    memcpy(&val, &bits, sizeof(float));
    return val;
}

static BOOL ik_recv_exact(int fd, uint8_t *buf, size_t len) {
    size_t got = 0;
    while (got < len) {
        ssize_t n = recv(fd, buf + got, len - got, 0);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            return NO;
        }
        got += (size_t)n;
    }
    return YES;
}

static BOOL ik_send_all(int fd, const uint8_t *buf, size_t len) {
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = send(fd, buf + sent, len - sent, 0);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            return NO;
        }
        sent += (size_t)n;
    }
    return YES;
}

static uint64_t ik_now_us(void) {
    static mach_timebase_info_data_t info = {0, 0};
    if (info.denom == 0) {
        mach_timebase_info(&info);
    }
    uint64_t t = mach_absolute_time();
    return (t * info.numer) / (info.denom * 1000ULL);
}

@interface IKTouchSocketServer : NSObject
+ (instancetype)startSharedServerOnPort:(uint16_t)port;
@end

@implementation IKTouchSocketServer {
    uint16_t _port;
    UIInterfaceOrientation _orientation;
    BOOL _statefulSupported;
    NSMutableDictionary<NSNumber *, NSValue *> *_activeFingers;
    dispatch_queue_t _acceptQueue;
    dispatch_queue_t _stateQueue;
}

+ (instancetype)startSharedServerOnPort:(uint16_t)port {
    static IKTouchSocketServer *shared = nil;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        shared = [[IKTouchSocketServer alloc] initWithPort:port];
        [shared start];
    });
    return shared;
}

- (instancetype)initWithPort:(uint16_t)port {
    self = [super init];
    if (self) {
        _port = port;
        _orientation = UIInterfaceOrientationLandscapeLeft;
        _statefulSupported = YES;
        _activeFingers = [NSMutableDictionary dictionary];
        _acceptQueue = dispatch_queue_create("com.ikeydesktop.touch.accept", DISPATCH_QUEUE_SERIAL);
        _stateQueue = dispatch_queue_create("com.ikeydesktop.touch.state", DISPATCH_QUEUE_SERIAL);
    }
    return self;
}

- (void)start {
    dispatch_async(_acceptQueue, ^{
        [self runAcceptLoop];
    });
}

- (void)runAcceptLoop {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        NSLog(@"[IKTouch] Failed to create socket: %d", errno);
        return;
    }
    int yes = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof(yes));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_len = sizeof(addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons(_port);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);

    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        NSLog(@"[IKTouch] bind(:%u) failed: %d", _port, errno);
        close(fd);
        return;
    }
    if (listen(fd, 4) != 0) {
        NSLog(@"[IKTouch] listen(:%u) failed: %d", _port, errno);
        close(fd);
        return;
    }
    NSLog(@"[IKTouch] Binary touch socket server listening on port %u", _port);

    while (YES) {
        struct sockaddr_in caddr;
        socklen_t clen = sizeof(caddr);
        int cfd = accept(fd, (struct sockaddr *)&caddr, &clen);
        if (cfd < 0) {
            if (errno == EINTR) continue;
            break;
        }
        int nodelay = 1;
        setsockopt(cfd, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));
        setsockopt(cfd, SOL_SOCKET, SO_NOSIGPIPE, &nodelay, sizeof(nodelay));
        [self serveClientFd:cfd];
        close(cfd);
        [self releaseAllActiveFingers];
    }
}

#pragma mark - ARC-Safe XCTest Synthesis Helpers

- (id)createEventRecordNamed:(NSString *)name {
    Class recCls = NSClassFromString(@"XCSynthesizedEventRecord");
    if (!recCls) return nil;
    id<IKXCSynthesizedEventRecordProto> allocRec = [recCls alloc];
    if ([allocRec respondsToSelector:@selector(initWithName:interfaceOrientation:)]) {
        return [allocRec initWithName:name interfaceOrientation:_orientation];
    }
    if ([allocRec respondsToSelector:@selector(initWithName:)]) {
        return [allocRec initWithName:name];
    }
    return nil;
}

- (void)addPath:(id)path toRecord:(id)record {
    if (!path || !record) return;
    id<IKXCSynthesizedEventRecordProto> rec = record;
    if ([rec respondsToSelector:@selector(addPointerEventPath:)]) {
        [rec addPointerEventPath:path];
    }
}

- (id)createTouchPathAt:(CGPoint)pt index:(NSUInteger)fingerIndex {
    Class pathCls = NSClassFromString(@"XCPointerEventPath");
    if (!pathCls) return nil;
    id<IKXCPointerEventPathProto> allocPath = [pathCls alloc];
    if (![allocPath respondsToSelector:@selector(initForTouchAtPoint:offset:)]) return nil;
    id<IKXCPointerEventPathProto> path = [allocPath initForTouchAtPoint:pt offset:0.0];
    if (path && [path respondsToSelector:@selector(setIndex:)]) {
        [path setIndex:fingerIndex];
    }
    return path;
}

- (void)movePath:(id)path toPoint:(CGPoint)pt offset:(double)offset {
    id<IKXCPointerEventPathProto> p = path;
    if ([p respondsToSelector:@selector(moveToPoint:atOffset:)]) {
        [p moveToPoint:pt atOffset:offset];
    }
}

- (void)liftPath:(id)path offset:(double)offset {
    id<IKXCPointerEventPathProto> p = path;
    if ([p respondsToSelector:@selector(liftUpAtOffset:)]) {
        [p liftUpAtOffset:offset];
    }
}

- (void)stripInitialDownEventFromPath:(id)path {
    if (!path) return;
    Ivar ivar = class_getInstanceVariable([path class], "_pointerEvents");
    if (!ivar) return;
    id eventsObj = object_getIvar(path, ivar);
    if ([eventsObj isKindOfClass:[NSMutableArray class]]) {
        NSMutableArray *arr = (NSMutableArray *)eventsObj;
        if (arr.count >= 2) {
            [arr removeObjectAtIndex:0];
            id<IKXCPointerEventProto> ev = arr.firstObject;
            if (ev && [ev respondsToSelector:@selector(setOffset:)]) {
                [ev setOffset:0.0];
            }
        }
    }
}

- (NSError *)dispatchEventRecord:(id)record {
    if (!record) {
        return [NSError errorWithDomain:@"IKTouch"
                                   code:-1
                               userInfo:@{NSLocalizedDescriptionKey: @"Nil XCSynthesizedEventRecord"}];
    }

    __block NSError *resultErr = nil;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);

    // Invoke XCTest synthesis from the MAIN THREAD (never blocks main runloop -> zero deadlock!)
    dispatch_async(dispatch_get_main_queue(), ^{
        @try {
            // 1. Preferred: Appium WDA's own FBXCTestDaemonsProxy.testRunnerProxy -> _XCT_synthesizeEvent:completion:
            Class wdaProxyCls = NSClassFromString(@"FBXCTestDaemonsProxy");
            if (wdaProxyCls && [wdaProxyCls respondsToSelector:@selector(testRunnerProxy)]) {
                id<IKXCEventSynthesizerProto> proxy = [(id)wdaProxyCls testRunnerProxy];
                if (proxy && [proxy respondsToSelector:@selector(_XCT_synthesizeEvent:completion:)]) {
                    [proxy _XCT_synthesizeEvent:record completion:^(NSError *err) {
                        resultErr = err;
                        dispatch_semaphore_signal(sem);
                    }];
                    return;
                }
            }

            // 2. Fallback: XCTRunnerDaemonSession.sharedSession -> synthesizeEvent:completion:
            Class sessionCls = NSClassFromString(@"XCTRunnerDaemonSession");
            if (sessionCls && [sessionCls respondsToSelector:@selector(sharedSession)]) {
                id<IKXCEventSynthesizerProto> session = [(id)sessionCls sharedSession];
                if (session && [session respondsToSelector:@selector(synthesizeEvent:completion:)]) {
                    [session synthesizeEvent:record completion:^(NSError *err) {
                        resultErr = err;
                        dispatch_semaphore_signal(sem);
                    }];
                    return;
                }
            }

            // 3. Fallback: [XCUIDevice sharedDevice].eventSynthesizer -> synthesizeEvent:completion:
            id<IKXCEventSynthesizerProto> dev = (id)[XCUIDevice sharedDevice];
            if (dev && [dev respondsToSelector:@selector(eventSynthesizer)]) {
                id<IKXCEventSynthesizerProto> synth = [dev eventSynthesizer];
                if (synth && [synth respondsToSelector:@selector(synthesizeEvent:completion:)]) {
                    [synth synthesizeEvent:record completion:^(NSError *err) {
                        resultErr = err;
                        dispatch_semaphore_signal(sem);
                    }];
                    return;
                }
            }

            // 4. Fallback: [record synthesizeWithError:&err]
            id<IKXCSynthesizedEventRecordProto> rec = record;
            if ([rec respondsToSelector:@selector(synthesizeWithError:)]) {
                NSError *syncErr = nil;
                [rec synthesizeWithError:&syncErr];
                resultErr = syncErr;
                dispatch_semaphore_signal(sem);
                return;
            }

            resultErr = [NSError errorWithDomain:@"IKTouch"
                                            code:-2
                                        userInfo:@{NSLocalizedDescriptionKey: @"No XCTest synthesizer available"}];
            dispatch_semaphore_signal(sem);
        } @catch (NSException *ex) {
            NSString *msg = [NSString stringWithFormat:@"NSException %@: %@", ex.name, ex.reason];
            resultErr = [NSError errorWithDomain:@"IKTouch"
                                            code:-3
                                        userInfo:@{NSLocalizedDescriptionKey: msg}];
            dispatch_semaphore_signal(sem);
        }
    });

    long timedOut = dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.0 * NSEC_PER_SEC)));
    if (timedOut != 0 && resultErr == nil) {
        return [NSError errorWithDomain:@"IKTouch"
                                   code:-4
                               userInfo:@{NSLocalizedDescriptionKey: @"synthesizeEvent timeout (2s)"}];
    }
    return resultErr;
}

- (NSError *)releaseAllActiveFingers {
    __block id rec = nil;
    dispatch_sync(_stateQueue, ^{
        if (self->_activeFingers.count > 0) {
            @try {
                rec = [self createEventRecordNamed:@"IKReleaseAll"];
                for (NSNumber *fid in [self->_activeFingers allKeys]) {
                    CGPoint pt = [self->_activeFingers[fid] CGPointValue];
                    id path = [self createTouchPathAt:pt index:fid.unsignedIntegerValue];
                    [self liftPath:path offset:0.001];
                    [self stripInitialDownEventFromPath:path];
                    [self addPath:path toRecord:rec];
                }
                [self->_activeFingers removeAllObjects];
            } @catch (NSException *ex) {
                [self->_activeFingers removeAllObjects];
                rec = nil;
            }
        }
    });
    if (rec != nil) {
        return [self dispatchEventRecord:rec];
    }
    return nil;
}

#pragma mark - Binary Protocol Handler

- (void)sendAckToFd:(int)fd ok:(BOOL)ok mode:(uint8_t)mode synthUs:(uint32_t)synthUs errorMsg:(NSString *)errMsg {
    NSData *errData = errMsg ? [errMsg dataUsingEncoding:NSUTF8StringEncoding] : nil;
    uint8_t errLen = (uint8_t)MIN((NSUInteger)220, errData.length);
    uint8_t hdr[8];
    hdr[0] = ok ? 'O' : 'E';
    hdr[1] = ok ? 'K' : 'R';
    hdr[2] = mode;
    hdr[3] = errLen;
    hdr[4] = (uint8_t)((synthUs >> 24) & 0xFF);
    hdr[5] = (uint8_t)((synthUs >> 16) & 0xFF);
    hdr[6] = (uint8_t)((synthUs >> 8) & 0xFF);
    hdr[7] = (uint8_t)(synthUs & 0xFF);
    ik_send_all(fd, hdr, 8);
    if (errLen > 0 && errData) {
        ik_send_all(fd, (const uint8_t *)errData.bytes, errLen);
    }
}

- (void)serveClientFd:(int)fd {
    uint8_t hdr[4];
    while (ik_recv_exact(fd, hdr, 4)) {
        if (hdr[0] != 'I' || hdr[1] != 'K') {
            break;
        }
        uint8_t cmd = hdr[2];
        uint8_t count = hdr[3];

        if (cmd == 4) {
            [self sendAckToFd:fd ok:YES mode:(_statefulSupported ? 1 : 2) synthUs:0 errorMsg:nil];
            continue;
        }

        if (cmd == 5) {
            if (count >= 1 && count <= 4) {
                _orientation = (UIInterfaceOrientation)count;
            }
            [self sendAckToFd:fd ok:YES mode:(_statefulSupported ? 1 : 2) synthUs:0 errorMsg:nil];
            continue;
        }

        if (cmd == 3) {
            uint64_t t0 = ik_now_us();
            NSError *err = [self releaseAllActiveFingers];
            uint32_t dt = (uint32_t)(ik_now_us() - t0);
            [self sendAckToFd:fd ok:(err == nil) mode:(_statefulSupported ? 1 : 2) synthUs:dt errorMsg:err.localizedDescription];
            continue;
        }

        if (cmd == 1) {
            if (count == 0 || count > 10) {
                [self sendAckToFd:fd ok:NO mode:2 synthUs:0 errorMsg:@"Invalid finger count"];
                continue;
            }
            uint8_t payload[120];
            if (!ik_recv_exact(fd, payload, (size_t)count * 12)) break;
            const uint8_t *payloadPtr = payload;

            uint64_t t0 = ik_now_us();
            __block id rec = nil;
            __block NSString *buildErr = nil;
            dispatch_sync(_stateQueue, ^{
                @try {
                    rec = [self createEventRecordNamed:@"IKStateful"];
                    for (uint8_t i = 0; i < count; i++) {
                        const uint8_t *e = payloadPtr + (size_t)i * 12;
                        uint8_t fid = e[0];
                        uint8_t phase = e[1];
                        float x = ik_read_f32_be(e + 2);
                        float y = ik_read_f32_be(e + 6);
                        CGPoint pt = CGPointMake((CGFloat)x, (CGFloat)y);

                        id path = [self createTouchPathAt:pt index:(NSUInteger)fid];
                        if (phase == 0) {
                            self->_activeFingers[@(fid)] = [NSValue valueWithCGPoint:pt];
                        } else if (phase == 1) {
                            [self movePath:path toPoint:pt offset:0.001];
                            [self stripInitialDownEventFromPath:path];
                            self->_activeFingers[@(fid)] = [NSValue valueWithCGPoint:pt];
                        } else {
                            [self liftPath:path offset:0.001];
                            [self stripInitialDownEventFromPath:path];
                            [self->_activeFingers removeObjectForKey:@(fid)];
                        }
                        [self addPath:path toRecord:rec];
                    }
                } @catch (NSException *ex) {
                    buildErr = [NSString stringWithFormat:@"Build NSException %@: %@", ex.name, ex.reason];
                    rec = nil;
                }
            });

            NSError *err = buildErr ? [NSError errorWithDomain:@"IKTouch" code:-5 userInfo:@{NSLocalizedDescriptionKey: buildErr}] : [self dispatchEventRecord:rec];
            if (err != nil) {
                dispatch_sync(_stateQueue, ^{
                    self->_statefulSupported = NO;
                    [self->_activeFingers removeAllObjects];
                });
            }
            uint32_t dt = (uint32_t)(ik_now_us() - t0);
            [self sendAckToFd:fd ok:(err == nil) mode:(_statefulSupported ? 1 : 2) synthUs:dt errorMsg:err.localizedDescription];
            continue;
        }

        if (cmd == 2) {
            if (count == 0 || count > 10) {
                [self sendAckToFd:fd ok:NO mode:2 synthUs:0 errorMsg:@"Invalid stroke count"];
                continue;
            }
            uint8_t payload[200];
            if (!ik_recv_exact(fd, payload, (size_t)count * 20)) break;
            const uint8_t *payloadPtr = payload;

            uint64_t t0 = ik_now_us();
            __block id rec = nil;
            __block NSString *buildErr = nil;
            dispatch_sync(_stateQueue, ^{
                @try {
                    rec = [self createEventRecordNamed:@"IKBatch"];
                    for (uint8_t i = 0; i < count; i++) {
                        const uint8_t *e = payloadPtr + (size_t)i * 20;
                        uint8_t fid = e[0];
                        float sx = ik_read_f32_be(e + 2);
                        float sy = ik_read_f32_be(e + 6);
                        float ex = ik_read_f32_be(e + 10);
                        float ey = ik_read_f32_be(e + 14);
                        uint16_t durMs = ik_read_u16_be(e + 18);
                        double durSec = MAX(0.006, (double)durMs / 1000.0);

                        id path = [self createTouchPathAt:CGPointMake(sx, sy) index:(NSUInteger)fid];
                        if (fabsf(ex - sx) > 0.5f || fabsf(ey - sy) > 0.5f) {
                            [self movePath:path toPoint:CGPointMake(ex, ey) offset:durSec];
                            [self liftPath:path offset:durSec + 0.002];
                        } else {
                            [self liftPath:path offset:durSec];
                        }
                        [self addPath:path toRecord:rec];
                    }
                } @catch (NSException *ex) {
                    buildErr = [NSString stringWithFormat:@"Batch NSException %@: %@", ex.name, ex.reason];
                    rec = nil;
                }
            });

            NSError *err = buildErr ? [NSError errorWithDomain:@"IKTouch" code:-6 userInfo:@{NSLocalizedDescriptionKey: buildErr}] : [self dispatchEventRecord:rec];
            uint32_t dt = (uint32_t)(ik_now_us() - t0);
            [self sendAckToFd:fd ok:(err == nil) mode:(_statefulSupported ? 1 : 2) synthUs:dt errorMsg:err.localizedDescription];
            continue;
        }

        [self sendAckToFd:fd ok:NO mode:2 synthUs:0 errorMsg:@"Unknown cmd"];
    }
}

@end

#pragma clang diagnostic pop
