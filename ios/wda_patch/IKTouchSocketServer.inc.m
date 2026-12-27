// IKTouchSocketServer.inc.m
// Embedded low-latency binary TCP multi-touch server for iKeyDesktop (port 8200).
// Injected directly into WebDriverAgentRunner/UITestingUITests.m at build time so no
// .pbxproj edits or private XCTest link-time headers are required.

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <XCTest/XCTest.h>
#import <objc/message.h>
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
    dispatch_queue_t _synthQueue;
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
        _synthQueue = dispatch_queue_create("com.ikeydesktop.touch.synth", DISPATCH_QUEUE_SERIAL);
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
        // Safety: always lift any active stateful fingers if PC disconnects unexpectedly
        dispatch_sync(_synthQueue, ^{
            if (self->_activeFingers.count > 0) {
                id rec = [self createEventRecordNamed:@"IKDisconnectRelease"];
                for (NSNumber *fid in [self->_activeFingers allKeys]) {
                    CGPoint pt = [self->_activeFingers[fid] CGPointValue];
                    id path = [self createTouchPathAt:pt index:fid.unsignedIntegerValue];
                    [self liftPath:path offset:0.001];
                    [self stripInitialDownEventFromPath:path];
                    [self addPath:path toRecord:rec];
                }
                [self->_activeFingers removeAllObjects];
                [self dispatchEventRecord:rec];
            }
        });
    }
}

#pragma mark - XCTest Runtime Synthesis Helpers

- (id)createEventRecordNamed:(NSString *)name {
    Class recCls = NSClassFromString(@"XCSynthesizedEventRecord");
    if (!recCls) return nil;
    id allocRec = [recCls alloc];
    SEL selOri = NSSelectorFromString(@"initWithName:interfaceOrientation:");
    if ([allocRec respondsToSelector:selOri]) {
        return ((id (*)(id, SEL, NSString *, UIInterfaceOrientation))objc_msgSend)(
            allocRec, selOri, name, _orientation);
    }
    SEL selName = NSSelectorFromString(@"initWithName:");
    if ([allocRec respondsToSelector:selName]) {
        return ((id (*)(id, SEL, NSString *))objc_msgSend)(allocRec, selName, name);
    }
    return nil;
}

- (void)addPath:(id)path toRecord:(id)record {
    if (!path || !record) return;
    SEL addSel = NSSelectorFromString(@"addPointerEventPath:");
    if ([record respondsToSelector:addSel]) {
        ((void (*)(id, SEL, id))objc_msgSend)(record, addSel, path);
    }
}

- (id)createTouchPathAt:(CGPoint)pt index:(NSUInteger)fingerIndex {
    Class pathCls = NSClassFromString(@"XCPointerEventPath");
    if (!pathCls) return nil;
    id allocPath = [pathCls alloc];
    SEL initSel = NSSelectorFromString(@"initForTouchAtPoint:offset:");
    if (![allocPath respondsToSelector:initSel]) return nil;
    id path = ((id (*)(id, SEL, CGPoint, double))objc_msgSend)(allocPath, initSel, pt, 0.0);
    SEL setIdxSel = NSSelectorFromString(@"setIndex:");
    if (path && [path respondsToSelector:setIdxSel]) {
        ((void (*)(id, SEL, NSUInteger))objc_msgSend)(path, setIdxSel, fingerIndex);
    }
    return path;
}

- (void)movePath:(id)path toPoint:(CGPoint)pt offset:(double)offset {
    SEL moveSel = NSSelectorFromString(@"moveToPoint:atOffset:");
    if ([path respondsToSelector:moveSel]) {
        ((void (*)(id, SEL, CGPoint, double))objc_msgSend)(path, moveSel, pt, offset);
    }
}

- (void)liftPath:(id)path offset:(double)offset {
    SEL liftSel = NSSelectorFromString(@"liftUpAtOffset:");
    if ([path respondsToSelector:liftSel]) {
        ((void (*)(id, SEL, double))objc_msgSend)(path, liftSel, offset);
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
            id ev = arr.firstObject;
            SEL setOff = NSSelectorFromString(@"setOffset:");
            if (ev && [ev respondsToSelector:setOff]) {
                ((void (*)(id, SEL, double))objc_msgSend)(ev, setOff, 0.0);
            }
        }
    }
}

- (NSError *)dispatchEventRecord:(id)record {
    if (!record) {
        return [NSError errorWithDomain:@"IKTouch" code:-1 userInfo:@{NSLocalizedDescriptionKey: @"Nil XCSynthesizedEventRecord"}];
    }

    __block NSError *resultErr = nil;
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    void (^completion)(NSError *) = ^(NSError *err) {
        resultErr = err;
        dispatch_semaphore_signal(sem);
    };

    // Preferred: XCTRunnerDaemonSession sharedSession -> synthesizeEvent:completion:
    Class sessionCls = NSClassFromString(@"XCTRunnerDaemonSession");
    SEL sharedSel = NSSelectorFromString(@"sharedSession");
    SEL synthCompSel = NSSelectorFromString(@"synthesizeEvent:completion:");
    if (sessionCls && [sessionCls respondsToSelector:sharedSel]) {
        id session = ((id (*)(id, SEL))objc_msgSend)(sessionCls, sharedSel);
        if (session && [session respondsToSelector:synthCompSel]) {
            ((void (*)(id, SEL, id, void (^)(NSError *)))objc_msgSend)(
                session, synthCompSel, record, completion);
            dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.0 * NSEC_PER_SEC)));
            return resultErr;
        }
    }

    // Fallback 1: [XCUIDevice sharedDevice].eventSynthesizer
    id dev = [XCUIDevice sharedDevice];
    SEL synthObjSel = NSSelectorFromString(@"eventSynthesizer");
    if (dev && [dev respondsToSelector:synthObjSel]) {
        id synth = ((id (*)(id, SEL))objc_msgSend)(dev, synthObjSel);
        if (synth && [synth respondsToSelector:synthCompSel]) {
            ((void (*)(id, SEL, id, void (^)(NSError *)))objc_msgSend)(
                synth, synthCompSel, record, completion);
            dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.0 * NSEC_PER_SEC)));
            return resultErr;
        }
    }

    // Fallback 2: [record synthesizeWithError:&err]
    SEL syncSel = NSSelectorFromString(@"synthesizeWithError:");
    if ([record respondsToSelector:syncSel]) {
        NSError *__autoreleasing syncErr = nil;
        ((BOOL (*)(id, SEL, NSError *__autoreleasing *))objc_msgSend)(record, syncSel, &syncErr);
        return syncErr;
    }

    return [NSError errorWithDomain:@"IKTouch" code:-2 userInfo:@{NSLocalizedDescriptionKey: @"No XCTest synthesizer available"}];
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
            // PING
            [self sendAckToFd:fd ok:YES mode:(_statefulSupported ? 1 : 2) synthUs:0 errorMsg:nil];
            continue;
        }

        if (cmd == 5) {
            // SET_ORIENTATION (count = UIInterfaceOrientation 1..4)
            if (count >= 1 && count <= 4) {
                _orientation = (UIInterfaceOrientation)count;
            }
            [self sendAckToFd:fd ok:YES mode:(_statefulSupported ? 1 : 2) synthUs:0 errorMsg:nil];
            continue;
        }

        if (cmd == 3) {
            // RELEASE_ALL active stateful fingers
            uint64_t t0 = ik_now_us();
            __block NSError *err = nil;
            dispatch_sync(_synthQueue, ^{
                if (self->_activeFingers.count > 0) {
                    id rec = [self createEventRecordNamed:@"IKReleaseAll"];
                    for (NSNumber *fid in [self->_activeFingers allKeys]) {
                        CGPoint pt = [self->_activeFingers[fid] CGPointValue];
                        id path = [self createTouchPathAt:pt index:fid.unsignedIntegerValue];
                        [self liftPath:path offset:0.001];
                        [self stripInitialDownEventFromPath:path];
                        [self addPath:path toRecord:rec];
                    }
                    [self->_activeFingers removeAllObjects];
                    err = [self dispatchEventRecord:rec];
                }
            });
            uint32_t dt = (uint32_t)(ik_now_us() - t0);
            [self sendAckToFd:fd ok:(err == nil) mode:(_statefulSupported ? 1 : 2) synthUs:dt errorMsg:err.localizedDescription];
            continue;
        }

        if (cmd == 1) {
            // STATEFUL_EVENTS: count * 12 bytes [u8 fid, u8 phase(0=D,1=M,2=U), f32 x, f32 y, u16 dur_ms]
            if (count == 0 || count > 10) {
                [self sendAckToFd:fd ok:NO mode:2 synthUs:0 errorMsg:@"Invalid finger count"];
                continue;
            }
            uint8_t payload[120];
            if (!ik_recv_exact(fd, payload, (size_t)count * 12)) break;
            const uint8_t *payloadPtr = payload;

            uint64_t t0 = ik_now_us();
            __block NSError *err = nil;
            dispatch_sync(_synthQueue, ^{
                id rec = [self createEventRecordNamed:@"IKStateful"];
                for (uint8_t i = 0; i < count; i++) {
                    const uint8_t *e = payloadPtr + (size_t)i * 12;
                    uint8_t fid = e[0];
                    uint8_t phase = e[1];
                    float x = ik_read_f32_be(e + 2);
                    float y = ik_read_f32_be(e + 6);
                    CGPoint pt = CGPointMake((CGFloat)x, (CGFloat)y);

                    id path = [self createTouchPathAt:pt index:(NSUInteger)fid];
                    if (phase == 0) {
                        // DOWN without liftUp -> finger remains continuously pressed!
                        self->_activeFingers[@(fid)] = [NSValue valueWithCGPoint:pt];
                    } else if (phase == 1) {
                        // MOVE existing held finger without lifting!
                        [self movePath:path toPoint:pt offset:0.001];
                        [self stripInitialDownEventFromPath:path];
                        self->_activeFingers[@(fid)] = [NSValue valueWithCGPoint:pt];
                    } else {
                        // UP: lift only this finger
                        [self liftPath:path offset:0.001];
                        [self stripInitialDownEventFromPath:path];
                        [self->_activeFingers removeObjectForKey:@(fid)];
                    }
                    [self addPath:path toRecord:rec];
                }
                err = [self dispatchEventRecord:rec];
                if (err != nil) {
                    self->_statefulSupported = NO;
                    [self->_activeFingers removeAllObjects];
                }
            });
            uint32_t dt = (uint32_t)(ik_now_us() - t0);
            [self sendAckToFd:fd
                           ok:(err == nil)
                         mode:(_statefulSupported ? 1 : 2)
                      synthUs:dt
                     errorMsg:err.localizedDescription];
            continue;
        }

        if (cmd == 2) {
            // BATCH_STROKES: count * 20 bytes [u8 fid, u8 flags, f32 sx, f32 sy, f32 ex, f32 ey, u16 dur_ms]
            if (count == 0 || count > 10) {
                [self sendAckToFd:fd ok:NO mode:2 synthUs:0 errorMsg:@"Invalid stroke count"];
                continue;
            }
            uint8_t payload[200];
            if (!ik_recv_exact(fd, payload, (size_t)count * 20)) break;
            const uint8_t *payloadPtr = payload;

            uint64_t t0 = ik_now_us();
            __block NSError *err = nil;
            dispatch_sync(_synthQueue, ^{
                id rec = [self createEventRecordNamed:@"IKBatch"];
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
                err = [self dispatchEventRecord:rec];
            });
            uint32_t dt = (uint32_t)(ik_now_us() - t0);
            [self sendAckToFd:fd
                           ok:(err == nil)
                         mode:(_statefulSupported ? 1 : 2)
                      synthUs:dt
                     errorMsg:err.localizedDescription];
            continue;
        }

        // Unknown command
        [self sendAckToFd:fd ok:NO mode:2 synthUs:0 errorMsg:@"Unknown cmd"];
    }
}

@end

#pragma clang diagnostic pop
